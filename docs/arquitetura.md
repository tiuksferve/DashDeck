# Arquitetura

## Visão geral

O DashDeck é um **cliente fino**. O ESP32-C6 desenha telas genéricas e devolve os toques. Tudo o que
é lógica fica no uConsole, no daemon `dashd`: menus, dados, ações e navegação.

Vantagens:
- Mudar o menu, acrescentar um módulo ou corrigir um texto é só editar Python ou TOML e reiniciar o serviço.
- O firmware só muda para ganhar um template ou um widget novo.
- O ESP não precisa de Wi-Fi, credenciais nem relógio. A USB dá energia e dados.

**Porquê USB e não Bluetooth:** a tela fica presa ao uConsole, então a USB já dá alimentação, tem
latência baixa e não precisa de emparelhamento. Uma bateria no pino VBAT (o carregador ETA6098 já
está na placa) seria o próximo passo se um dia a tela ficar solta.

```
 dashd.py ─┬─ SerialLink         transports/serial_link.py: serial /dev/esp-dash, reconexão, fila de eventos, fila de acks
           ├─ Session            session.py: estado do ecrã ligado (transporte, pilha, páginas, tamanho, o que já foi enviado)
           ├─ App (loop)         pilha de navegação, build() de cada tela, envio só do que mudou
           │                     uma sessão por ecrã; deck.py: DashDeck³ por WebSocket (WsLink, Server, DeckMixin)
           ├─ providers.py       system · gps (NmeaReader) · adsb, ais (+maptiles) · mesh (+meshbridge) · clock (+clockscene) · aio (aiov2_ctl) · sdr · net · console · windows (+wltop)
           ├─ icons.py           ícones (tema GTK, ficheiros, emoji) → RGB565A8 32×32
           ├─ stocks.py          cotações (Yahoo Finance) e logotipos em cache (box Stocks)
           ├─ sonderx.py         receptor RS41 sem janela (serviço --user dashd-sonde): rtl_fm → sox → rs41mod
           │                     do SondeDeck → ~/.cache/dashd/sonde/<série>.jsonl e status.json
           ├─ aprs.py            box APRS: arquivo partilhado (estações, mensagens, trajetos em state.json),
           │                     cliente APRS-IS só de leitura (thread) e leitor do rf.jsonl; aprsparse.py descodifica
           ├─ aprsrx.py          receptor APRS sem janela (serviço --user dashd-aprs): rtl_fm → direwolf (só receção)
           │                     → ~/.cache/dashd/aprs/rf.jsonl e rf-status.json
           ├─ routes.py          rotas dos voos pelo indicativo (adsbdb.com/hexdb.io, thread, cache em disco)
           ├─ wltop.py           janelas abertas (cliente Wayland em Python puro, wlr-foreign-toplevel)
           └─ xdgapps.py         aplicações a partir dos .desktop (cache de 30 s) e o .desktop de cada app_id
```

## Firmware (`firmware/`)

| Arquivo | Papel |
|---|---|
| `main/main.c` | NVS → rotação guardada → `board_init` → `ui_init` → `link_init` |
| `main/board.c` | SPI (80 MHz) e painel JD9853 172×320 (gap 34 px, cores invertidas), I2C e toque AXS5106L, LVGL port (buffer duplo de 40 linhas, DMA, swap de bytes), backlight LEDC, rotação (`lv_display_set_rotation`; o gap passa para Y quando X e Y trocam), botão BOOT (GPIO9) |
| `main/link.c` | Driver USB-Serial-JTAG (RX de 16 KB), uma mensagem JSON por linha (até 8 KB), logs do ESP-IDF reenviados como linhas `# ...`, deteção do host vivo (dados nos últimos 6 s) |
| `main/ui.c` | Templates, toasts, confirmações, páginas e swipe, canvas do plot, fundo 4 ou 8 bpp, ícones na RAM, dock, selos, modo relógio (ecrã inteiro, gestos, hora local) |
| `main/bootanim.c` | Tela de carregamento (Pixels ou Nascer do sol, ao acaso com `esp_random`) com barra de progresso, num canvas próprio na camada de cima. Fica até chegar a primeira tela do host (mínimo 5 s); o buffer de 110 KB é libertado no fim. Sem memória, fica o spinner "Aguardando uConsole" |
| `main/notify.c` | Aviso de mensagem direta ("Ondas LoRa") num canvas 160×96 RGB565A8 (46 KB, transparente) ao centro; o fundo escurecido e a faixa do texto são objetos do LVGL na camada de cima |
| `main/clockface.c` | Mostradores do relógio em pixel art, desenhados direto no buffer RGB565: fontes 5×7 e 3×5, dígitos em blocos, ícone 16×16, chuva, neve e relâmpagos, o cão junto à casa da paisagem |
| `main/fonts/` | Montserrat Medium 12/14/16/20 com ASCII, Latin-1 e `– — … ← → − ≤ ≥`. O fallback para a Montserrat do LVGL dá os símbolos |
| `components/` | Drivers JD9853 e AXS5106 do demo Waveshare. O `i2c_write` do toque não fazia nada e foi corrigido |

**Pinos da placa** (fiação interna da Waveshare; nada disto liga ao uConsole):

| Função | GPIO |
|---|---|
| LCD JD9853 SPI: SCLK, MOSI, CS, DC, RST, BL | 1, 2, 14, 15, 22, 23 |
| Toque AXS5106L I2C (0x63): SDA, SCL, RST, INT | 18, 19, 20, 21 |
| Cartão SD (SPI partilhado): MISO, CS | 3, 4 |
| Bateria: ADC (VBAT = Vadc × 3) | 0 |
| Botão BOOT | 9 |
| Livres | 7, UART0 16/17 |

**Partições (flash de 8 MB):** `nvs`, `otadata`, `phy`, `ota_0` e `ota_1` (3 MB cada) e `storage`
(littlefs, 1,9 MB). As partições de OTA e de littlefs estão reservadas mas ainda não são usadas.

**Memória:** o LVGL usa o heap do sistema (sem a reserva fixa de 64 KB), o que deixa cerca de 150 KB livres depois do buffer de ecrã. Organização:
- **Buffer de ecrã reservado (110 KB):** reservado no arranque e reutilizado pela animação de arranque, pelo canvas do relógio e pelo dos mapas. Antes era pedido e devolvido a cada tela, o que fragmentava a memória até não haver um bloco contínuo para o relógio.
- **Ícones no cartão SD:** com cartão, cada ícone é gravado em `/sd/dash/xxxxxxxx.bin` (cabeçalho de imagem do LVGL + RGB565A8) e o LVGL lê-o de `S:dash/...` (sistema de ficheiros stdio). Ficam no cartão entre arranques: o dashd pergunta primeiro (`icon` com `probe`) e só envia os que faltam. Os ícones da tela aberta e do dock ficam também com uma cópia na RAM, desenhada sem ler o cartão (que partilha o barramento SPI com o display): ao construir uma tela, cada ícone dela que só esteja no cartão é carregado, libertando primeiro a cache de imagens e as cópias de ícones que já não se veem, enquanto sobrarem pelo menos 36 KB de heap. Os que não couberem desenham-se do cartão através da cache de imagens do LVGL (32 KB). Sem isto, um swipe nas Aplicações (22 ícones) caía para 24 quadros/s com paragens de 390 ms; com isto fica nos 44. O `make_room` esvazia a cache e depois as cópias na RAM quando o relógio precisa de espaço; o dashd volta a perguntar (`iconsfreed`) e as cópias regressam. Há 96 lugares; quando enchem, o ESP substitui por rotação um que não seja do dock e avisa com `{"t":"iconlost","id":..}`. Sem cartão, ficam só na RAM.
- **Fundos:** o do relógio (8 bpp, 55 KB) e o dos mapas (4 bpp, ~20 KB) ficam na RAM. Se não houver RAM, vão para `/sd/dash/bg.bin` e são lidos do cartão a cada quadro (lento: 120+ ms; só como reserva).
- **Emojis:** na RAM (até 48 de 630 B), porque o LVGL procura-os a cada letra desenhada.
- **Aviso de mensagem:** canvas de 160×96 RGB565A8 (46 KB), por esta ordem:
  1. a arena do ecrã, quando nenhum canvas a usa (menus, listas, mensagens): não depende do heap, que ao fim de horas fica fragmentado;
  2. o heap;
  3. com o relógio aberto, a memória do fundo do relógio (o relógio fica parado por baixo; o ESP avisa o host com `bgfreed` para o reenviar depois);
  4. o heap depois de libertar a cache de imagens e os ícones;
  5. a arena do plot desta tela (o canvas fica escondido; no fim o ESP envia `redraw` e o host volta a enviar a tela).

  Se um plot ou o relógio precisar da arena a meio do aviso, a animação sai e fica a faixa. O ESP responde a cada aviso com `ntfack` e o dashd regista no journal se houve animação e de onde veio a memória.
- O `hello` traz `heap`, `largest` (maior bloco contínuo) e `sd` (MB livres no cartão, -1 sem cartão); o dashd regista-os.

**Cartão SD:** no mesmo barramento SPI do display (CS no GPIO4), montado em `/sd` (FAT, nunca formatado pelo DashDeck). Tenta 40 MHz e volta a 20 MHz se o cartão não aguentar.

**Limites:**
- 8 KB por linha JSON;
- 64 itens por tela;
- 8 botões;
- 64 pontos por plot;
- 6 itens no dock;
- 60 linhas no template `log`.

## Protocolo serial

- Porta USB CDC (`/dev/esp-dash`). A velocidade é ignorada: é USB nativa.
- Uma mensagem JSON por linha, em UTF-8.
- O host só deve enviar caracteres que existam na fonte. O `dashd` troca os outros (`lcd_safe`): só o carácter em falta é decomposto ou removido, os acentos do resto ficam.
- **Emojis:** o `dashd` separa cada sequência (símbolo com variação, tom de pele, bandeira, keycap, ZWJ; `host/emojis.py`), desenha-a a cores com 15×14 px a partir da Noto Color Emoji e envia a imagem antes da tela, com confirmação. No texto vai um código privado (U+100000+i). No ESP, uma imgfont do LVGL no fallback das fontes `dash_font_*` desenha esses códigos. Cabem 48; os mais antigos que não estejam na tela são substituídos. O relógio liberta-os junto com os ícones.

### Host → ESP

| `t` | Campos | Efeito |
|---|---|---|
| `screen` | `id`, `tpl`, `title`, `back`, `layout`, `dock`, `pages`, `page` e os dados do template | Desenha uma tela nova |
| `update` | `id` e os dados | Atualiza a tela aberta (só se o `id` for igual). Com o mesmo número de itens, atualiza no lugar; senão refaz o corpo e mantém o scroll |
| `hdr` | `plane` (0, 1 laranja, 2 vermelho) | Avião no cabeçalho (ao centro na horizontal, junto da hora na vertical): monitor de emergências do ADS-B ligado |
| `status` | `text` | Texto da barra (hora e bateria) |
| `toast` | `text`, `level` (`ok`, `warn`, `err`, `info`) | Aviso de 2,5 s |
| `bl` | `v` (0 a 100) | Brilho |
| `ping` | — | O ESP responde `pong` (o host envia a cada 2 s) |
| `hello?` | — | Pede um `hello` |
| `rot` | `v` (0 a 3) | Grava a rotação na NVS e reinicia, se mudou |
| `icon` | `id`, `w`, `h` (até 48), `d` (base64 RGB565A8) | Guarda um ícone. O ESP responde `iconack` |
| `ntfack` (ESP → host) | `anim`, `arena` (0, 1 livre, 2 do plot), `borrowed`, `screen`, `largest0`, `heap`, `largest` | Resposta a cada `notify`: se a animação teve memória e de onde |
| `redraw` (ESP → host) | — | O aviso usou a arena do plot da tela atual; o host volta a enviar a tela |
| `update` (host → ESP) | como `screen` | Atualização da tela aberta. Com o dedo no ecrã ou a tela a rolar (e 1,5 s depois de parar) o ESP guarda só a mais recente e aplica-a depois (0.25.15) |
| `about` (host → ESP) | `host` (versão do host: commit curto, "+" com alterações), `show` (opcional: abre a cena n), `tap` (opcional: `[x, y]`, simula um toque na animação) | Enviado no `hello`; o toque no nome DashDeck da tela inicial abre a animação "Sobre" (`aboutanim.c`) no buffer de ecrã reservado, com os créditos em etiquetas por cima |
| `shot` (host → ESP) | — | Captura do ecrã: o ESP redesenha tudo e envia cada área que vai para o display |
| `shotpx` (ESP → host) | `x`, `y`, `w`, `h`, `d` (RGB565 little-endian em base64) | Um bloco de linhas da captura |
| `shotend` (ESP → host) | `w`, `h` | Fim da captura; o dashd grava o PNG (`kill -USR2` no dashd: `~/Pictures/dashdeck-<data>.png`) |
| `bgfreed` (ESP → host) | — | O aviso de mensagem usou a memória do fundo do relógio; o host volta a enviá-lo |
| `emoji` | `cp` (U+100000 + 0..47), `w`, `h` (até 24), `d` (base64 RGB565A8) | Guarda a imagem do emoji que o texto traz como o código privado `cp`. O ESP responde `emojiack` |
| `bg` | `key`, `off`, `d` (base64), na 1.ª parte `w`, `h`, `pal` (16 cores) ou `bpp:8` com `pal` de 256, na última `last` | Fundo do plot (4 bpp) ou do relógio (8 bpp), em pedaços de 2 KB, cada um confirmado com `bgack` |
| `jpg` | `id` (tela), `off`, `d` (base64), na 1.ª parte `size` (até 24 KB), na última `last` | JPEG desenhado no canvas do plot da tela `id` (centrado; reduzido 1/2 a 1/8 se não couber), descodificado com o TJpgDec da ROM do C6 (~40 ms para 242×136). Pedaços até ~5,4 KB; só a última parte tem resposta: `jpgack` com `ok` e `ms`. Usado pelo visor da câmara |
| `dock` | `items` (`id`, `label`, `icon`, `img`, `color`) | Constrói o dock (só aparece nas telas com `"dock":true`) |
| `idle` | `home` (segundos, 0 = nunca) | Apaga o backlight após N s sem toques na tela `home`. Um painel transparente por cima apanha o toque que acorda |
| `notify` | `from`, `text`; opcionais `kind` (`alarm` despertador dourado, `squawk` avião em emergência vermelho), `title`, `dur` | Aviso de mensagem direta por cima de tudo (acende o ecrã). Um toque responde `{"t":"notify","act":"open"}` |
| `time` | `epoch` (segundos, já em hora local) | Acerta o relógio do ESP, que depois conta sozinho. Enviado no `hello` e a cada 10 min |

### Templates (`tpl`)

| `tpl` | Dados |
|---|---|
| `menu` | `items`: `id`, `label`, `sub`, `icon`, `img`, `color`, `badge`. Com `layout:"grid"` são boxes (fileira com scroll lateral na horizontal, grade na vertical); sem ele, cartões |
| `list` | `items`: `id`, `label`, `sub`, `right`, `color`, `bg` (fundo do card), `confirm` (pede Não/Sim antes de enviar o `tap`); `empty` (texto quando a lista está vazia) |
| `kv` | `rows`: `[chave, valor, cor?]`; a cor pode ser `#RRGGBB`, `ok`, `warn`, `err`, `sub` ou `accent` |
| `log` | `lines`, ou `append` no `update` |
| `text` | `text` |
| `plot` | `plot` (canvas) e `rows` (kv ao lado, se couber, ou por baixo) |
| `clock` | `clock`: `face` (0 paisagem, 1 retro, 2 previsão), `hours` (`[hora ou -1 = agora, ícone, temp, % chuva]`, até 6) e `hicons` (até 6 ícones 16×16) no mostrador 2, `pal` (cor do LCD), `bl` (brilho ao entrar), `dim` e `dim_bl` (escurece após `dim` s sem toques), `bg` (chave do fundo, prefixo `clk`), `night`, `anim` (`rain`, `storm`, `snow` ou vazio), `wx` (`t`, `max`, `min`, `rain`, `wind`) e `icon` (`pal` até 7 cores, `role` 1 forma / 2 sombra, `d` com 256 dígitos 0–7). Ecrã inteiro, sem barra nem dock |
| todos | `buttons`: `id`, `label`, `color`, `confirm` (texto da confirmação) |

`plot`:
- `w`, `h` em px; `cx`, `cy` e `R` (centro e raio, em px);
- `rings` (raios em px) e `rlabels`;
- `cardinal` (N, S, E, W), `cross` (cruz central), `center` (marca do centro);
- `msg` (aviso no centro) e `bg` (chave do fundo);
- `pts`: `[x, y, cor, rótulo, rumo|null, cheio, ícone?]`, com x e y em px do canvas (até 80). O ícone opcional (`"plane"`, `"ship"`, `"balloon"`, 0.25.16; no DashDeck³ 0.26.0 também `"car"`, `"house"`, `"digi"`, `"gate"`, `"wx"`, `"person"`, para o APRS) substitui o ponto: avião, navio e carro rodados pelo rumo, com contorno escuro, escritos direto no buffer depois dos trajetos.
- `drag`: `true` (0.25.17) torna o canvas arrastável: durante o arrasto o ESP desloca a imagem (translate) e, ao soltar, envia `{"t":"btn","btn":"pan:dx,dy"}`; dois toques enviam `btn` `mapinfo`; um toque (sem segundo em 0,4 s, e não junto a um botão) envia `btn` `tap:x,y` em px do canvas, que o host usa para seguir o alvo mais próximo (até 18 px, `map_tap`); um arrasto que começa a menos de 22 px da borda esquerda/direita é um swipe de página. Os providers de mapa (`map_view`) põem o mapa a toda a área sem `rows`, com Centrar/Soltar em `ctrl`.
- `tag`: `[x, y, cor, "linha1\nlinha2.."]` (0.25.16): etiqueta do alvo seguido (até 4 linhas, a 1.ª na cor do alvo), numa caixa ao lado do ponto com um traço até ele. Os providers de mapa dão as linhas em `tag_lines(t)` e o ícone em `shape(t)`.
- `tracks`: `[cor, largura (1 ou 2), pontos]`, desenhados por baixo dos pontos. Cada ponto são 4
  caracteres base64url (`A-Z a-z 0-9 - _`), 2 por coordenada, com o valor `px + 1024` (aceita
  pontos fora do canvas). O firmware escreve as linhas direto no buffer (Bresenham), sem alocar
  objetos do LVGL. O host gasta no máximo cerca de 2,8 KB de trajetos por tela.
- `ctrl`: `[id, posição, rótulo, cor?]`, até 10 botões por cima do canvas. Posições `tl`, `tr`, `bl`,
  `br` (cantos) e `l`, `r`, `t`, `b` (meio das bordas; sem rótulo mostram uma seta). A largura
  acompanha o rótulo (mínimo 30 px) e a cor é opcional. Um toque envia `btn` com o `id`. O firmware
  só refaz os botões quando a lista muda.
- `live`: o canvas mostra imagens `jpg`; num `update` não é redesenhado (fica a última imagem) e só
  mudam os `ctrl` e as `rows`.

### ESP → host

| `t` | Campos | Quando |
|---|---|---|
| `hello` | `fw`, `w`, `h`, `rot`, `heap` | No arranque e a cada 3 s enquanto o host não responde |
| `tap` | `id` (tela), `item` | Toque num item |
| `btn` | `id`, `btn` | Botão (depois da confirmação, se houver) |
| `back` | `id` | Botão ← ou BOOT (no relógio, também dois toques seguidos) |
| `jpgack` | `ok`, `ms` (tempo da descodificação) | Depois da última parte de um `jpg` (ou logo, se um pedaço falhar) |
| `swipe` | `id`, `dir` (`left`, `right`) | Gesto lateral (ignorado nos menus com scroll lateral) |
| `dock` | `item` | Botão do dock |
| `clock` | `face` ou `bl` (texto) | Gesto no relógio, já aplicado pelo ESP; o host guarda a escolha |
| `iconsfreed` | — | O relógio libertou os ícones e o dock; o host volta a enviá-los |
| `stats` | toque, quadros, `lock_max_ms`, `lock_type`, `clk_draws`, `clk_avg_ms`, `clk_max_ms` (desenho do relógio), `heap`, `largest`, `icons_ram`, `icons_sd`, `emojis`, `emoji_kb` | Resposta a `{"t":"stats"}` (o dashd pede-a com SIGUSR1 e escreve-a no log) |
| `bench` | `frames`, `avg_ms`, `max_ms`, `fps` | Resposta a `{"t":"bench"}`: rola a tela atual 2 s (na horizontal ou, se não houver scroll lateral, na vertical) e mede cada quadro |
| `iconlost` | `id` | O ESP precisou do lugar deste ícone (96 ocupados); o host volta a enviá-lo quando for preciso |
| `pong`, `iconack`, `bgack` | — | Respostas |
| linhas `# ...` | — | Logs do ESP-IDF (o dashd mostra-os com `-v`) |

**Controle de fluxo:** os dados grandes (ícones e mapa) seguem um pedaço de cada vez, e o
próximo só é enviado depois do `ack`. Antes de existir esta confirmação, o buffer USB transbordava
enquanto o ESP desenhava, e o mapa aparecia pela metade. O fundo só é usado se chegar completo e em ordem.

## Daemon (`host/dashd.py`)

- **Navegação:** pilha de nós do `config.toml`. Os providers podem acrescentar telas de detalhe (`on_tap` devolve uma tela).
- **Atualização:** a cada `refresh` s, a tela aberta é reconstruída e só é enviada se o JSON mudou.
- **Sessão e transporte:** o estado de cada ecrã vive numa `Session` (`host/session.py`); o `App` expõe os campos dela como atributos (`app.stack`, `app.esp_w`, ...). O transporte do DashDeck vem de `App.make_link()` (`SerialLink`, `host/transports/serial_link.py`); o do DashDeck³ é o `WsLink` de `host/deck.py`. Cada transporte põe os eventos na fila marcados com a sua sessão, e o motor muda `app.session` antes de os tratar; os providers são partilhados (ver `docs/deck3/unificacao.md`, fase 4).
- **Ligação:** reabre a porta sozinha, descarta o lixo acumulado e ignora `hello` repetidos (menos de 2 s). Em cada `hello` volta a enviar brilho, estado, dock, ícones e a tela.
- **Rotação:** se o `rot` do `hello` for diferente da rotação pedida (`config.toml` ou, se existir, a escolhida no menu em `~/.config/dashd/state.json`), envia `rot` uma vez e o ESP reinicia. Pelo menu (Sistema > DashDeck), o dashd grava a escolha, envia `rot` e não manda telas até ao `hello` seguinte.
- **Janelas abertas:** `wltop.py` liga-se ao socket do compositor (`$XDG_RUNTIME_DIR/wayland-0`), pede o `zwlr_foreign_toplevel_manager_v1` e junta título, `app_id` e estado de cada janela em duas idas e voltas. Cada ação abre uma ligação nova (os identificadores não passam de uma ligação para outra), procura a janela pelo `app_id` e título (ou posição) e envia `activate` (com o `wl_seat`), `set_minimized` ou `close`.
- **Ações:** `launch` usa `gio launch` (`.desktop`) ou um shell com o ambiente Wayland. `service` usa `sudo -n systemctl` numa thread e respeita os grupos exclusivos.

## GPS

- O GPS da AIO v2 está no `/dev/ttyAMA0`, a 9600 baud. Dois leitores na mesma porta repartem os bytes e corrompem os dados.
- **Regra:**
  - se o MeshDeckWeb tem o GPS ao vivo (`GET /api/local/gps` com `state` `fix` ou `searching`), os dados vêm dele (`MeshDeckGps`, com a mesma interface do `NmeaReader`); com o gpsmux do MeshDeckWeb, o `/dev/ttyAMA0` é do gpsmux, que dá ao meshtasticd uma porta virtual (`/run/meshdeck-gps/meshtasticd`) e publica o NMEA em `tcp://127.0.0.1:10110`;
  - senão, se o meshtasticd está ativo e o `config.yaml` tem `GPS: SerialPath`, a porta é dele e a posição vem do nó, pela ponte;
  - senão, o `NmeaReader` abre a porta, valida o checksum e interpreta as frases GGA, RMC, GSA e GSV, e fecha a porta assim que deixar de ser a fonte.
- O gpsd está instalado, mas sem dispositivo (`DEVICES=""`), e não é usado.

## Ponte Meshtastic

- A API TCP 4403 do meshtasticd aceita **um** cliente. Um cliente novo derruba o anterior ("Force close previous TCP connection"), e esse cliente é o MeshDeckWeb.
- Por isso o dashd não se liga ao nó. Pede os dados ao MeshDeckWeb, numa API acrescentada ao projeto dele (`server/local_api.py`):

| Rota | Função |
|---|---|
| `GET /api/local/dash` | Nó local, posição, contagens, não lidas, canais, 100 nós (sem chaves públicas) e as 30 últimas mensagens (com `transport`: `rf`, `mqtt`, `pki` ou `psk`, e `hops`) |
| `POST /api/local/send` | `{"text", "channel"}` ou `{"text", "dest": "!id"}`; até 200 bytes |
| `POST /api/local/read` | `{"key": "ch:0"}` ou `{"all": true}`: marca como lida, também no navegador |

- A API vem **desligada por padrão** (`run_server.py --local-api on|off`, guardado nas definições). Desligada, as rotas dão 404 e o MeshDeckWeb funciona exatamente como antes.
- Ligada, só responde a `127.0.0.1` e `::1`, sem login: qualquer processo do uConsole pode ler e enviar mensagens pelo nó.
- Os testes estão em `tests/test_local_api.py` do MeshDeckWeb.
- O `meshbridge.py` guarda o resumo em cache por 2 s.
- Cor RF/MQTT de uma mensagem: o `transport`; nas cifradas com PKI (que não dizem a via), o `via_mqtt` do último pacote do remetente.
- Os detalhes abertos por um provider (ex.: o seletor de destino) levam `owner`: os toques voltam a esse provider, que pode devolver uma tela, um aviso ou `("back", aviso)` para fechar o detalhe.

## ADS-B, AIS e o SDR

- `TargetMapProvider` (em `providers.py`) é a base comum: card do serviço, lista, detalhe, mapa, trajetos e alvo seguido. `AdsbProvider` e `AisProvider` só dizem de onde vêm os dados, as cores e as linhas do detalhe. `SondeProvider` usa o mesmo mapa com cinco páginas e um serviço `--user` (os outros são do sistema); o rebentamento é calculado no dashd (`SondeFlight`), que lê o `.jsonl` aos poucos. `AprsProvider` (em `aprs.py`) também: os dados vêm de um arquivo único por processo (`aprs.shared`), alimentado pelo APRS-IS e pelo `rf.jsonl` do `aprsrx.py` desde o arranque do dashd, mesmo com a box fechada; cinco páginas (Controlo, Lista, Mapa, Mensagens, Pacotes) e detalhes dinâmicos (`sta`, `conv`, `write`, `pick`, `call`). O `IsClient` também envia (só com `tx` e indicativo no `aprs.toml` local): mensagens com novas tentativas até ao ack e acks automáticos; o `RfReader` chama a cada 20 s o `hook` da ISS automática. Um processo de um serviço do utilizador com o SDR aberto aparece com o nome do serviço e é parado pelo `systemctl --user`, não morto. Os filhos do próprio dashd (o `rtl_tcp` do Rádio, o `satrxd` do Tracker) são a exceção: `user_unit()` não devolve o `dashd.service` e eles são mortos pelo PID. Até 16/12 ligar o rádio do APRS com o Rádio ou o Tracker a ouvir parava o dashd inteiro, e o systemd não o voltava a arrancar.
- **Quem usa o SDR:** o dashd procura os RTL-SDR em `/sys/bus/usb/devices` (0bda:2832/2838) e corre `sudo -n fuser /dev/bus/usb/BBB/DDD`. Os processos que não são serviços do grupo (por exemplo `rtl_tcp` ou `intercept.py`) são fechados com `sudo -n kill` depois da confirmação; os serviços do grupo são parados pelo `systemctl`.
- **ADS-B:** o readsb só dá a posição atual (`/run/readsb/aircraft.json`). Uma thread lê-o a cada 2 s e guarda o trajeto de cada aeronave (`Tracker`, `track_minutes`), ignorando movimentos de menos de cerca de 20 m.
- **AIS:** o serviço `ais-catcher` corre com `/etc/AIS-catcher/aiscatcher.json` e serve o visualizador web na porta 8119 (o controlo fica na 8118). O dashd lê `/api/ships.json` e os trajetos em `/api/allpath.json` (cache de 5 s).
- **Seguir:** o centro do mapa fica fixo até o alvo passar 30% da largura ou da altura; aí o mapa recentra nele. Assim o fundo (21 KB) não é reenviado a cada atualização.

## Mapas

- `maptiles.py` usa a projeção Web Mercator, a mesma dos tiles, para os aviões caírem exatamente sobre o mapa.
- O zoom é inteiro, para os tiles não serem reescalados.
- Os tiles são baixados por uma thread, guardados em `~/.cache/dashd/tiles/<hash do servidor>/z/x/y.png` e compostos (base mais camadas transparentes, nos estilos Esri).
- A imagem é reduzida a 16 cores e enviada como 4 bpp, cerca de 21 KB para 308×136.
- São pré-carregados os zooms vizinhos do atual, e não mais, para respeitar as políticas de uso.
