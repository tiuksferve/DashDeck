# Protocolo

O DashDeck³ fala o protocolo do DashDeck (um objeto JSON por mensagem, campo `t`), com extensões.
Os providers do DashDeck geram telas que o DashDeck³ já entende (`menu`, `list`, `kv`, `text`, `buttons`).

## Transportes

| Transporte | Formato | Uso |
|---|---|---|
| **Wi-Fi** (normal) | WebSocket `ws://<uConsole>:8765/deck?id=<mac>&token=<token>&fw=<versão>`, um JSON por frame de texto | Tudo |
| **Wi-Fi, binário** | Frame binário `A` + PCM 16 bits mono a 16 kHz (100 ms) | Áudio do Rádio e do Tracker de satélites (host → aparelho); vai direto para a fila de áudio, sem passar pela fila de mensagens. Pelo relay não há áudio |
| **USB** (reserva) | USB-Serial-JTAG, uma linha JSON por mensagem; logs do ESP como linhas `# ...` | Configurar (Wi-Fi, token, host) e depurar |

As respostas do aparelho vão pelo transporte de onde chegou a última mensagem do host.
Sem host em nenhum transporte, o aparelho envia `hello` pela USB a cada 3 s.

**Como o aparelho encontra o deckd** (por esta ordem): endereço fixo (`host`, se configurado) → mDNS
`_deck3._tcp` (o avahi do uConsole anuncia-o, `setup/deck3.service.xml`) → último endereço que
funcionou → gateway da rede na porta 8765 (o uConsole em modo hotspot).

**Segurança:** o token (32 hex, `~/.config/deck3/token`) vai no URL. O deckd recusa tokens errados
(403). A ligação não é cifrada: numa rede pública, use o hotspot do próprio uConsole.

## Host → aparelho

| `t` | Campos | Efeito |
|---|---|---|
| `screen` | `id`, `tpl`, `title`, `back`, `pages`, `page`, dados do template, `buttons` | Nova tela |
| `update` | `id` + os campos que mudaram | Junta à tela aberta (se o `id` for o mesmo) e redesenha mantendo o scroll |
| `toast` | `text`, `level` (`ok` `warn` `err` `info`) | Aviso em fila, um de cada vez (2,5 a 7 s, conforme o tamanho do texto); repetidos são ignorados e esperam enquanto houver uma notificação |
| `bg` | `key`, `off`, `d` (base64); no 1.º pedaço `w`, `h`, `pal` (16 ou 256 cores), `bpp` (8; senão 4); no último `last` | Imagem de fundo, como no DashDeck: os tiles dos mapas (4 bpp, usados pelo `plot` com o mesmo `bg`) e a paisagem do relógio (8 bpp, 240×240). Cada pedaço é confirmado com `{"t":"bgack","off":n,"ok":bool}`; fica na PSRAM (uma por profundidade) |
| `emoji` | `cp` (U+100000+i, até 48), `w`, `h` (≤ 32), `d` (base64 RGB565A8) | Imagem de um emoji: no texto, o dashd troca cada emoji pelo código `cp` (imgfont no fallback das fontes `deck_font_*`). Responde `emojiack` (`cp`, `ok`). O cubo recebe imagens de 18 px |
| `wifiui` | `pw` (abre a palavra-passe dessa rede; testes), `saved`, `show` (false fecha) | Ecrã "Redes Wi-Fi" do cubo: procurar, escolher e guardar uma rede sem o uConsole. Responde `{"t":"wifiui","open",...}` (diagnóstico) |
| `relay` | `host`, `port`, `user`, `pass` (credenciais do broker; só pela USB ou pela rede de casa), `force` (testes: usar o relay mesmo em casa; também pelo relay), `enabled` (interruptor do relay; também pelo relay), `keep` (testes: muda sem largar a ligação atual), `clear` | Guarda a configuração do relay. Responde `relay` (`host`, `port`, `user`, `pass`: só se existe, `force`, `up`). O dashd envia as credenciais quando o `hello` mostra que faltam |
| `relay?` | — | Pede o estado do relay |
| `busytest` | — | Mostra o "a pensar" como depois de um toque (testes) |
| `jpg` | `id` (tela), `off`, `d` (base64); no 1.º pedaço `size` (até 64 KB), no último `last` | Quadro da câmara (box Câmara: visor e galeria) desenhado no canvas do `plot` com `live`, centrado (maior que o canvas fica cortado). O dashd só envia o seguinte depois do `jpgack` |
| `clkface` | `v` | Muda a face do relógio (testes e capturas; normalmente é o swipe): 0 paisagem, 1 aurora, 2 cubo, 3 temporizador e alarme, 4 retro |
| `clkpal` | `v` (0 âmbar, 1 verde, 2 ciano, 3 vermelho, 4 branco, 5 violeta) | Cor da face retro do relógio (Config › Ecrã e som). Guardada no cubo; o cubo responde (e avisa quando muda com o toque longo) com `{"t":"clkpal","v":"n"}`, e o `hello` traz `clkpal` |
| `turns` | `r`, `l` (0 nada, 1 Pomodoro, 2 box do dashd) | O que fazer ao girar o cubo em pé para a direita e para a esquerda (Config › Girar; guardado no cubo, enviado em cada `hello`). Com 2, o cubo roda o ecrã inteiro (a tela e a camada de cima) enquanto está de lado; o dashd abre a box ao receber `{"t":"imu","ori":"right"\|"left"}` e volta ao ecrã anterior com `"ori":"up"` |
| `turnrot` | `v` (0 normal, 1 como girado à direita, 2 à esquerda) | Roda o ecrã sem girar o cubo (testes e capturas) |
| `bootanim` | — | Repete a sequência de arranque e volta à tela atual (testes e capturas) |
| `pomo` | `show` (true/false), `box` (true: direito, com ✕), `z` (1 iniciar/pausar, 2 reiniciar, 3 pular), `left` (s) | Ecrã do Pomodoro sem girar o cubo. A box Pomodoro (`type = "pomodoro"`) manda `show` + `box`; sem `box` fica rodado como ao girar o cubo (testes) |
| `clkzone` | `v` (zona `CZ_*` de `anim.h`) | Simula um toque no temporizador ou no alarme do cubo (testes) |
| `varanda` | `wx` (`rain` `storm` `snow` ou ""), `sun` ([nascer, pôr] em minutos), `planes` ([{`id`, `alt` m, `dist` km}]), `boats` ([{`name`, `dist` milhas}]), `sondes` ([{`id`, `alt` m, `dist` km}]; só voos ao vivo); as três listas vão sempre (vazias = deixou de haver), `reload` (imagens novas no cartão); testes: `show` (true/false), `mode` (`day` `dusk` `night` `storm` `auto`), `ev` (`knock` `shake` `clap` `noise` `charge` `pet`) | Varanda do Romeu: abre-se pela box da tela inicial (`type = "varanda"`; o dashd manda `show: true`). `temp`, `tmax`, `tmin`, `icon` (0 limpo, 1 nuvens, 2 chuva, 3 trovoada, 4 neve) para o tempo junto ao relógio; `rx` (`adsb` `ais` `sonde` ou "") e `rxs` (texto) realçam o receptor na barra de rodapé. O cubo pede um receptor com `{"t":"varanda","rx":"adsb"}` (botões da barra); o dashd liga-o e desliga-o quando a varanda fecha. O dashd manda os dados a cada 8 s enquanto está aberta; o cubo avisa com `{"t":"varanda","open":"1"}` (`"need":"1"` se faltarem as imagens) e `"open":"0"` ao fechar |
| `radio` | `show` (true/false); `list` `[[décimas de MHz, nome, estilo, cor, dB]]` (dB -1 = não se ouve), `scanned`, `band` (varrimento: um byte por 100 kHz de 87,5 a 108, dB×4, base64); `state` (`conn` `play` `scan` `busy` `err`), `f` (décimas; com `set` o cubo adota-a), `snr`, `sig` (0..1), `st` (piloto estéreo), `rds`, `ps`, `rt`, `pi`, `spec` (96 bytes, ±512 kHz, base64), `cpu`, `p` (progresso do varrimento), `who` (quem tem o SDR), `msg` (erro); testes: `page`, `tap` (`drag:<décimas>`) | Box Rádio (`type = "radio"`; o dashd manda `show: true`). O áudio vem nos frames binários `A` |
| `game` | `show` (`labirinto` `foguete` `ritmo` `pesca`, ou false); testes: `new` (outra partida), `knock` (batida simulada: 1 topo, 3 esquerda, 4 direita, 2 agitar) | Jogos (`type = "game"`, `game = ...`; o dashd manda `show` com o jogo). Correm todos no cubo (`games.h`: Labirinto, Foguete, Ritmo, Pesca); o cubo avisa com `{"t":"game","open":<jogo>}` e `"0"` ao fechar. Recordes na NVS: `mz_best` (centésimos), `rk_best` (m), `rt_best` (pontos), `fs_mask` e `fs_n` (espécies e total de peixes) |
| `snn` | `show` (true/false), `page` (0 Rede, 1 Dados, 2 Ajustes); testes: `clap`, `shake`, `forget` (true), `knock` (1 topo, 3 lado esquerdo, 4 direito) | Box SNN (`type = "snn"`; o dashd manda `show: true`). A rede corre toda no cubo, em populações (Audição, Tato, Equilíbrio e Internos): parâmetros no NVS (`snn_*`), pesos e a semente da estrutura no cartão (`deck3/snn_pesos3.txt`, gravados ao fechar e a cada 5 min) |
| `perf` | — | Desempenho do ecrã desde o pedido anterior: responde `{"t":"perf","fps","refr_ms","draw_ms","wait_ms","secs"}` (testes) |
| `mem` | — | Memória e stacks: responde `{"t":"mem","int","dma","psram"` (cada um `[livre, maior bloco, mínimo de sempre]`) `"tasks"` (`[nome, folga mínima da stack em bytes, stack na PSRAM]`), `"marks"` (`[fase, ms, livre, mínimo até aí, maior bloco]`: fases do arranque e cada descida do mínimo com o contexto, ex. `screen@13`) e `"fail"` (reservas falhadas: `n`, `size`, `caps`, `fn`); responde mesmo com o LVGL ocupado (diagnóstico) |
| `dbg` | — | Estado dos quadros desenhados em segundo plano e do trinco do `anim.c`; responde mesmo com o LVGL ocupado (diagnóstico) |
| `shot` | | Captura do ecrã: o aparelho redesenha tudo e responde com `shotpx` (`x`, `y`, `w`, `h`, `d` = RGB565 em base64, por faixas) e `shotend` (`w`, `h`); o dashd monta o PNG (`deckctl.py shot [ficheiro]`) |
| `notify` | `from`, `text`; `title`, `kind` (`alarm`, `squawk`), `sprite` (`mail` `clock` `plane`; sem ele, o do tipo), `dur` (s; sem ele, 6 a 20 s conforme o texto), `sound` (false = sem som) | Aviso por cima de tudo: sprite de 8 bits que cai e assenta e depois balança, abana ou pisca; som. Em fila: a seguinte só aparece quando a atual fecha. Um toque responde `{"t":"notify","act":"open"}` |
| `time` | `epoch` (UTC), `tz` (regra POSIX, ex.: `WET0WEST,M3.5.0/1,M10.5.0`) | Acerta o relógio (há também SNTP quando há Internet) |
| `bl` | `v` 0..100 | Brilho (fica guardado no aparelho); 0 desliga o ecrã até um toque, que o acende no brilho anterior e responde `{"t":"bl","v":n}` |
| `idle` | `dim`, `off` (s; 0 = nunca) | Escurece e depois apaga sem toques. Um toque, um botão ou agitar acorda (esse toque não abre nada) |
| `wake` | — | Acende o ecrã |
| `beep` | `f` (Hz), `ms`, `vol` | Tom no altifalante |
| `tones` | `seq` `[[f, ms], ...]` (f = 0 é pausa), `vol` | Sequência de tons |
| `vol` | `v` 0..100, ou `d` (passo relativo, ex. ±10) | Volume (fica guardado no aparelho) |
| `stream` | `on` (true/false), `ms` (fila alvo, 100–800; por omissão 300) | Liga ou desliga a fila do áudio contínuo (frames binários `A`). O Tracker liga-a ao ouvir um satélite e desliga-a ao parar; a box Rádio liga a sua sozinha |
| `bat?` | `n` (pontos do histórico, 120) | Pede `bat` |
| `bat_cfg` | `icc` (mA: 100, 200, 300, 400, 500) | Corrente de carga do AXP2101 (guardada; de fábrica 25 mA). Responde `bat` |
| `reboot` | — | Reinicia o aparelho |
| `about` | `lines` (créditos), `host` (versão do host: commit curto, "+" com alterações), `show` (abre já) | Cena "Sobre o DashDeck³" (toque no título da tela inicial), como no DashDeck alterna a cada toque: aurora boreal (serra à noite, cabana e lago) ou salto no hiperespaço até um planeta com anéis. Os créditos (por CT7BRA, endereço do projeto, versões do firmware e do host e estas linhas) aparecem depois do nome (aurora) ou do salto e somem ao fim de 7 s. O dashd envia-a no `hello` a partir de `[about]` |
| `sd?` | — | Pede `sd` |
| `ls` | `path` (relativo a `deck3/`) | Lista uma pasta do cartão; responde `ls` |
| `file` | `path`, `data` (base64), `append` | Escreve no cartão (`deckctl.py put` parte os ficheiros em pedaços de 3 KB); responde `file` |
| `get` | `path`, `off`, `len` (até 4096) | Lê um pedaço de um ficheiro do cartão; responde `get` (`ok`, `path`, `off`, `size`, `data` em base64, `eof`). O `host/deck3sd.py` usa-o para copiar a pasta `deck3/` |
| `rm` | `path` | Apaga um ficheiro ou pasta vazia; responde `rm` |
| `mic` | `hz` (0 = parar) | Liga o envio do nível do microfone |
| `imu` | `stream` (Hz, 0 = parar), `face?` (true) | IMU ao vivo / pede a face atual |
| `ota` | `url` | Atualiza o firmware por HTTP (o deckd serve `/fw/deck3.bin`) |
| `ping` | — | Responde `pong` |
| `hello?` | — | Pede um `hello` |
| `stats` | — | Pede `stats` |
| `rot` | `v` 0..3 | Rotação do painel (experimental: o toque ainda não acompanha) |
| `offline` | — | Mostra o ecrã de arranque |

### Configuração (USB; `wifi` também pela rede)

| `t` | Campos | Efeito |
|---|---|---|
| `wifi` | `ssid`, `pass`, `now` · `del` · `clear` · `scan` | Acrescenta/atualiza (até 8; sai a mais antiga; `now: true` liga já a essa rede), apaga uma ou todas; `scan: true` procura redes (com o Wi-Fi ligado) e responde `wifi_scan` |
| `token` | `v` | Token do deckd (só USB) |
| `host` | `addr` (`ip:porta`, `""` = automático) | Endereço fixo do deckd (só USB) |
| `cfg?` / `wifi?` | — | Responde `cfg` |

Resposta: `{"t":"cfg","ok":true,"nets":[...],"state":"...","ssid","ip","host","token":true,"id"}`.

### Templates

| `tpl` | Dados |
|---|---|
| `menu` | `items`: `id`, `label`, `sub`, `color` (da placa de reserva), `img` (ícone do cartão: `icons/<id>.bin`, imagem do LVGL ARGB8888 84×84 que o dashd envia uma vez com `file` e o aparelho guarda na PSRAM; ou um PNG/JPG posto à mão; se o ficheiro não existir, usa o modelo), `icon` (nome do DashDeck: o dashd troca-o por um emoji ou, no `mail`, por um envelope de 8 bits na cor da box, `pix:mail:<cor>`), `color` (tinge a cor 1 do modelo), `badge` (selo vermelho no canto, texto ou número: ex. mensagens não lidas), `value`, `value_color`, `sub_color`, `dot`, `mark` (`up`/`down`: seta no canto superior esquerdo, cor `mark_color`), `bg`, `confirm`. Na tela, `icon_size` (24 a 84) encolhe os ícones (ex.: logotipos das Stocks). Boxes 140×164 em 3 colunas |
| `list` | `items`: `id`, `label`, `sub`, `right`, `color`, `bg`, `confirm`; opcionais `border` (contorno de 2 px), `rcolor` (cor do texto da direita), `tag` + `tagc` (etiqueta no canto de cima à direita; o texto da direita desce), `bar` 0..100 + `barc` (barra de progresso no fundo); `empty` |
| `kv` | `rows`: `[chave, valor, cor?]` (cor `#rrggbb`, `ok`, `warn`, `err`, `sub`, `accent`) |
| `text` | `text` |
| `input` | `to`, `to_sub` (card do destino; toque: `tap` com `item:"dest"`), `placeholder`, `max` (caracteres), `text`, `password` (texto escondido, numa linha). Caixa de texto e teclado PT (minúsculas/maiúsculas, números e símbolos, acentos). ✓ envia `input`. O texto escrito fica num rascunho da tela (sobrevive a um `update`, ao seletor do destino e ao voltar) |
| `clock` | `clock`: o do DashDeck (`wx`, `icon`, `bg`, `anim`, `night`, `pet`) e `sky` (o céu de agora, com as contas da paisagem: `l` luz do dia, `g` brilho do nascer/pôr do sol, `cf` nuvens, 0..100; `sun`/`moon` posição no arco 0..100 ou -1; `ph` fase da lua, 50 = cheia). `hz`: linha da água da paisagem (240×240); o dashd desenha a terra com o lago a começar aí e o cubo desenha a água (reflexo animado do céu, como na aurora). Ecrã inteiro com as faces do cubo: paisagem (a cena `bg` com chuva/neve e o cão), aurora boreal (sempre de noite e com aurora; a hora e o tempo em baixo, sobre o lago), o cubo (por baixo da bateria, um letreiro LED com a data, a semana e o tempo), temporizador e alarme. Swipe troca a face (fica no cubo); um toque volta, menos na face do temporizador e alarme (aí só contam os botões). O temporizador e o alarme são só do cubo (guardados na NVS, contados mesmo sem uConsole e tocados na coluna do cubo); os do DashDeck tocam só no C6 e no uConsole |
| `panel` | só os extras abaixo |
| `image` | `src` (ficheiro do cartão, PNG ou JPG, ex. `scenes/praia.jpg`), `h` (altura, 320), `caption` |
| todos | `bg_img`: imagem de fundo do cartão (cobre o corpo da tela). `title` com " · " mostra a parte de depois mais pequena e a cinzento ("Config · Ecrã e som") |
| todos | `buttons`: `id`, `label`, `color`, `confirm` |
| todos | `sliders`: `id`, `label`, `v`, `min`, `max`, `step`, `unit`, `color`, `live` (`"bl"` = aplica o brilho enquanto se arrasta). Ao largar: `slider` |
| todos | `chart`: objeto ou lista de `{title, value, value_color, min, max, h, labels:[esq, dir], series:[{color, points}]}` (linhas; a série mais curta acaba à direita) |

Ordem no ecrã: sliders → gráficos → corpo do template → botões.

`plot` com `items` (lista de cartões, como no `list`): no cubo, os cartões ficam por baixo do canvas e dos botões, e vêem-se rolando para cima (Tracker: as frequências do satélite na página Espectro).

`plot` com `sky: true` (céu do GPS e do Tracker): `sats` `[[az, el, snr, rótulo, usado, cor?], ...]`; o cubo desenha o disco, os pontos cardeais, os satélites pela cor do sinal ou pela `cor` dada (cheios = em uso; os rótulos evitam-se) e a legenda (`noleg: true` tira-a); `paths` `[[cor, [[az, el], ...]], ...]` são trajetos secundários (finos, sem pontas, com setas do sentido a 1/3 e 2/3, por baixo); `path` `[[az, el], ...]` com `pathcol` é o trajeto de uma passagem (aro onde aparece, ponto cheio onde se põe, setas do sentido a 1/4, 1/2 e 3/4); `dots` `[az, el, cor, az, el, cor, ...]` (plano, 3 números por ponto, até 1200) com `dotc` `["#rrggbb", ...]` (a `cor` é o índice nesta lista) são muitos pontos pequenos por baixo de tudo (Starlink, 0.24.3); `texts` como no plot normal; `msg` vai num rótulo pequeno. Num canvas mais alto do que largo (GPS no cubo), o disco fica em cima e `info` `[[chave, valor, cor?], ...]` (até 3) vai num cartão por baixo dele; com o `plot` ao lado de `rows`, `legend` `[{"t": título, "row": bool, "items": [[cor, texto, cheio]]}]` põe cartões de legenda na coluna da direita, por baixo dos dados.

`plot` com `live: true` (câmara): os `update` da mesma tela não apagam a imagem; um `screen` (outra tela ou página) começa limpo.

Ainda não portados do DashDeck: `icon`, `dock`.

**Cartão SD:** montado em `/sdcard`; os ficheiros do DashDeck³ ficam em `deck3/`. Enviar um ficheiro:
`host/deckctl.py put <local> <caminho em deck3/>`.

**Pastas do cartão:** `icons/`, `scenes/` (imagens), `log/bat.bin` (bateria: 8 bytes por
minuto, `epoch` u32, `mV` u16, `%` i8, flags u8; os últimos 720 voltam a carregar no arranque),
`log/pendentes.jsonl` (eventos ainda por entregar).

**Fora de casa:** sem o deckd há 15 s (ou 30 s no arranque), o cubo mostra um relógio em pixel art com a data, a
bateria em blocos e os eventos guardados (a posição desloca-se a cada minuto). Os eventos `key`, `imu` (face e
agitar) e `bat_low` que não tenham quem os ouça ficam no cartão e seguem no `offline_log` quando voltar.

## Aparelho → host

| `t` | Campos | Quando |
|---|---|---|
| `hello` | `dev:"deck3"`, `fw`, `id`, `w`, `h`, `via`, `relay` (ligado pelo relay), `rlhost` (broker guardado, "" sem relay), `rlen` (interruptor do relay), `heap`, `psram`, `bat`, `chg`, `rssi`, `ip`, `bl`, `vol`, `caps` | Ao ligar o WebSocket, a pedido, ou pela USB sem host |
| `tap` | `id` (tela), `item` | Toque num item (depois da confirmação, se houver) |
| `btn` | `id`, `btn` | Botão da tela |
| `slider` | `id`, `item`, `v` | Slider largado |
| `back` | `id` | Botão ← |
| `swipe` | `id`, `dir` (`left`, `right`) | Gesto lateral |
| `key` | `k` (`boot`, `user`, `pwr`), `ev` (`short`, `long`, `double`) | Botões físicos (o deckd mapeia-os no `[keys]`) |
| `imu` | `face` (`+x`..`-z`) · `ev:"shake"` · `ax ay az gx gy gz` | Face do cubo para cima mudou · agitar · stream |
| `mic` | `db`, `peak` (dBFS) | Com `mic` ligado |
| `notify` | `act:"open"` | Toque no aviso |
| `ota` | `pct` · `ok` · `err` | Progresso da atualização |
| `stats` | `heap`, `largest`, `psram`, `uptime`, `rssi`, `bat`, `mv`, `usb`, `aq` (fila do áudio contínuo, ms), `au` (falhas desde que ligou) | A pedido |
| `cfg` | ver acima | Respostas de configuração |
| `bat` | `pct`, `mv`, `chg`, `usb`, `bat`, `stage`, `state` (texto), `vbus`, `vsys` (mV), `temp` (°C do PMU), `icc` (mA), `cv` (mV), `up` (s), `hist` `[[idade s, %, mV, flags], ...]` (1/min, até 12 h; flags: 1 a carregar, 2 USB) | Resposta a `bat?` |
| `offline_log` | `events` (os eventos guardados, cada um com `ts`), `last` | Ao voltar a ligar: o que aconteceu fora de casa (lotes de 40). O deckd grava em `~/.local/state/deck3/eventos-<id>.jsonl` e não executa as ações |
| `bat_low` | `pct` | A bateria desceu a 20%, 10% ou 5% sem carregar (o cubo também avisa com som) |
| `sd` | `ok`, `name`, `total_mb`, `free_mb`, `mhz` · `err` | Resposta a `sd?` |
| `ls` | `ok`, `path`, `items` `[[nome, bytes, pasta?], ...]` | Resposta a `ls` |
| `file` / `rm` | `ok`, `path`, `size` · `err` | Respostas |
| `get` | `ok`, `path`, `off`, `size`, `data`, `eof` · `err` | Resposta a `get` |
| `wifi_scan` | `aps` `[{ssid, rssi, ch, lock, saved}]` · `err` | Resposta a `wifi` `scan` |
| `jpgack` | `ok`, `ms` (tempo a descodificar e desenhar) | Depois do último pedaço de um `jpg` (`deckctl.py last jpgack`) |
| `input` | `id`, `text` | ✓ no teclado de uma tela `input` (o dashd chama `on_input` do provider) |
| `radio` | `open` (`1`/`0`) · `tune` (décimas de MHz) · `free` (`1`: parar quem tem o SDR) | Box Rádio aberta/fechada, sintonia (a arrastar a régua no máximo 4 por segundo), libertar o SDR |
| `pong` | — | — |

## Relay pela Internet (fora de casa)

Sem o dashd na rede local (mDNS, último endereço, gateway), o cubo liga-se a um broker MQTT com TLS (ex.: EMQX
Cloud) e troca as mesmas mensagens JSON, cifradas de ponta a ponta. Tópicos `dashdeck/<id>/u` (cubo → dashd) e
`dashdeck/<id>/d` (dashd → cubo). K = SHA-256(`dashdeck-relay-v1` + token).

| Mensagem | Conteúdo |
|---|---|
| `H` Nc[16] | cubo: começa a sessão |
| `S` Nh[16] HMAC(K, "S" Nc Nh) | dashd: prova que conhece o token; a sessão usa Ks = HMAC(K, "K" Nc Nh) |
| `D` ctr[8] AES-256-GCM(Ks) | as duas pontas; nonce = dir[4] ctr[8] (1 = dashd→cubo, 2 = cubo→dashd); ctr sempre a subir. Pode levar várias mensagens JSON separadas por `\n` (o cubo junta as rajadas: os brokers gratuitos limitam as mensagens por segundo) |
| `R` | dashd: não conhece a sessão (reiniciou); o cubo recomeça |

O cubo só conta como ligado depois da primeira `D` válida. Pelo relay, se não ouvir o dashd 30 s (ele pinga a cada
2 s), o cubo recomeça a sessão. Em casa, o WebSocket tem sempre prioridade: o cubo só tenta o relay depois de não
encontrar o dashd na rede local e, enquanto está no relay, procura-o de minuto a minuto e passa para a ligação local
assim que o encontra. Interruptor na Config › Wi-Fi ("Internet fora de casa"): desligado, o dashd sai do broker e o
cubo não usa o relay (guardado nos dois lados; o dashd acerta o do cubo no `hello`).

**"A pensar":** depois de um toque numa box ou botão, se a resposta demorar mais de 0,25 s o cubo mostra um spinner
ao centro até chegar uma tela nova, um aviso (ou, num botão, um `update`), no máximo 6 s. Um 2.º toque no mesmo
item enquanto espera é ignorado.

**Redes Wi-Fi com o cubo ligado:** Config › Wi-Fi procura as redes à volta do cubo; as que o uConsole conhece vão com
a palavra-passe dele; as outras abrem o teclado (`input` com `password`) e o dashd envia `{"t":"wifi","ssid","pass",
"now":true}`: o cubo guarda e liga já a essa rede (se falhar, volta a uma das guardadas). Sem ligação nenhuma, o
ecrã "Redes Wi-Fi" do próprio cubo (toque no ecrã sem ligação).

## Página web (`/web/ws`)

A página web ([../web.md](../web.md)) usa este mesmo protocolo num WebSocket em `/web/ws` (porta do deckd,
cookie `dashdeck_web` em vez do token na ligação). Diferenças:

- No `hello`, `w` e `h` são o tamanho da janela (280 a 4000); a página envia `{"t":"size","w","h"}` quando a
  janela muda e o dashd volta a desenhar a tela nesse tamanho.
- `{"t":"home"}` volta à tela inicial (não há botões físicos).
- Nos itens de menu, `img` é um caminho (`icon/<id>.png`) e não há `iconack`; não há `time`, `dock` nem `header`.
- Uma ligação nova fecha a anterior, que recebe `{"t":"taken"}`.
- O texto não passa pelo filtro do LCD (`lcd_safe`): acentos e emoji chegam como estão.
- Som: os mesmos quadros binários `A` e a mensagem `stream`; `tones` toca no Web Audio.
- Box Rádio: o dashd manda `{"t":"radio","show":true}` e a página responde com `radio` `open`/`tune`/`free`,
  como o cubo. O Rádio fica com o último ecrã que o abriu: o outro recebe `{"t":"radio","show":false}` e um
  `toast`, e as mensagens dele que chegarem depois são ignoradas.
- Box Pomodoro: `{"t":"pomo","show":true}` abre o Pomodoro do navegador (o estado não vai ao dashd).
