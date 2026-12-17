# <img src="host/web/img/logo.svg" width="40" alt="" align="top"> DashDeck: tela auxiliar do uConsole

Um só serviço no uConsole (`dashd`) serve dois ecrãs e uma página web ao mesmo tempo, com os mesmos módulos:

- **DashDeck:** uma tira de 320×172 ligada por USB-C, ao lado do teclado.
- **DashDeck³:** um cubo AMOLED 480×480 (ESP32-S3) com bateria, altifalante, microfones e IMU, ligado por Wi-Fi.
  Tem também funções só dele: rádio FM, tracker de satélites, rede neuronal, varanda animada e mais faces de relógio.
  Ver [docs/deck3/](docs/deck3/README.md).
- **Web:** as mesmas telas do cubo num navegador da rede de casa, adaptadas ao tamanho da janela
  (computador, tablet ou telemóvel). Ver [docs/web.md](docs/web.md).

Apresentação curta com capturas: [English](docs/presentation.md) · [Português](docs/apresentacao.md)

<table>
<tr>
<td><img src="docs/deck3/img/home.png" width="200" alt="DashDeck³: tela inicial"></td>
<td><img src="docs/deck3/img/radio.png" width="200" alt="DashDeck³: rádio FM"></td>
<td><img src="docs/deck3/img/tracker-ceu.png" width="200" alt="DashDeck³: passagem de um satélite no céu"></td>
<td><img src="docs/deck3/img/relogio-aurora.png" width="200" alt="DashDeck³: relógio com aurora boreal"></td>
</tr>
<tr>
<td align="center"><sub>Tela inicial do cubo</sub></td>
<td align="center"><sub>Rádio FM com RDS</sub></td>
<td align="center"><sub>Tracker: passagem no céu</sub></td>
<td align="center"><sub>Relógio: aurora</sub></td>
</tr>
</table>

<img src="docs/img/home.png" width="320" alt="DashDeck: tela inicial"> <sub>O DashDeck (320×172) ao lado do teclado do uConsole.</sub>

O DashDeck transforma uma **Waveshare ESP32-C6-Touch-LCD-1.47** (320×172 na horizontal, com toque) num
painel de controle e informação do **ClockworkPi uConsole** (CM5, Pi OS com Wayland/labwc e placa
AIO v2 com RTL-SDR, LoRa e GPS). A placa está ligada só por **USB-C**, sem fios nos GPIO do uConsole.

Na tela você pode:
- abrir as aplicações do uConsole;
- ligar e parar serviços;
- ver dados ao vivo: Meshtastic, GPS, ADS-B, AIS e o estado do sistema;
- ligar e desligar o readsb e o AIS-catcher a partir da tela, que partilham o RTL-SDR;
- enviar respostas rápidas pela rede Meshtastic.

```
 uConsole                                                    ESP32-C6 (DashDeck, LVGL 9)
 ┌──────────────────────────────┐   JSON, uma linha/msg   ┌───────────────────────────────┐
 │ dashd (Python, systemd user) │ ◀═════ USB-C (CDC) ════▶│ só desenha telas genéricas    │
 │  config.toml → menus, ações  │                         │ menu · list · kv · log · text │
 │  providers → dados ao vivo   │                         │ plot (mapa, céu do GPS)       │
 └──────┬───────────────────────┘                         │ toque, swipe, botão BOOT      │
        │ HTTP 127.0.0.1:8080                             └───────────────────────────────┘
        ▼
 MeshDeckWeb ──TCP 4403──▶ meshtasticd (rádio LoRa)
```

O ESP **não guarda lógica**: menus, dados e ações ficam no daemon `dashd` do uConsole. Para
mudar o menu basta editar `host/config.toml` e reiniciar o serviço, sem regravar o ESP.

## Arranque rápido

```bash
systemctl --user status dashd       # estado (arranca sozinho com a sessão)
systemctl --user restart dashd      # depois de editar host/config.toml
systemctl --user stop dashd         # libertar a porta /dev/esp-dash
systemctl --user status dashd -n 30 --no-pager   # últimas linhas do log
```

- **Para depurar**, rode em primeiro plano: `systemctl --user stop dashd && /usr/bin/python3 host/dashd.py -v`.
  Use o `/usr/bin/python3`: o `python3` do PATH é um venv que não tem as dependências.
- **Para gravar o firmware**, rode `firmware/flash.sh`. Ele para o dashd, grava e volta a ligá-lo.
- **Para instalar noutro uConsole**, siga [docs/instalacao.md](docs/instalacao.md).

## Na tela

- **Menu inicial em boxes com scroll lateral**: AIO, Meshtastic, GPS, ADS-B, AIS, Sondas, SDR, Câmara, Stocks, Rede, Partilhas, Aplicações, Serviços e Sistema.
- **Barra de cima**: botão ←, título, pontos de página, hora, bateria do uConsole e ícone da ligação USB (verde ou vermelho).
- **Dock** (na tela inicial e em Aplicações): Início, Relógio, Captura, Brilho, Som e Bloquear.
- **Ecrã apagado** após 3 min sem toques na tela inicial; um toque liga-o.
- **Swipe para os lados** nas telas com várias páginas (GPS, ADS-B, AIS, Meshtastic, Rede).
- **Para voltar**: o botão ← no topo, o **botão BOOT** da placa ou o Início no dock.

Os detalhes de cada tela estão em [docs/uso.md](docs/uso.md).

## O DashDeck³ em capturas

Capturas tiradas do próprio cubo (`host/deckctl.py shot`).

<table>
<tr>
<td><img src="docs/deck3/img/radio-estacoes.png" width="200" alt="Rádio: estações"></td>
<td><img src="docs/deck3/img/radio-sinal.png" width="200" alt="Rádio: sinal"></td>
<td><img src="docs/deck3/img/tracker-lista.png" width="200" alt="Tracker: lista de passagens"></td>
<td><img src="docs/deck3/img/tracker-satelite.png" width="200" alt="Tracker: dados e frequências do satélite"></td>
</tr>
<tr>
<td align="center"><sub>Rádio: estações de Lisboa</sub></td>
<td align="center"><sub>Rádio: cascata, banda e RDS</sub></td>
<td align="center"><sub>Tracker: passagens</sub></td>
<td align="center"><sub>Tracker: frequências e modos</sub></td>
</tr>
<tr>
<td><img src="docs/deck3/img/tracker-mapa.png" width="200" alt="Tracker: mapa com a área de alcance"></td>
<td><img src="docs/deck3/img/tracker-espectro.png" width="200" alt="Tracker: espectro com Doppler"></td>
<td><img src="docs/deck3/img/snn-rede.png" width="200" alt="SNN: populações de neurónios"></td>
<td><img src="docs/deck3/img/snn-dados.png" width="200" alt="SNN: pesos e impulsos"></td>
</tr>
<tr>
<td align="center"><sub>Tracker: área de alcance e trajeto</sub></td>
<td align="center"><sub>Tracker: espectro, Doppler corrigido</sub></td>
<td align="center"><sub>SNN: sentidos e associações</sub></td>
<td align="center"><sub>SNN: pesos e impulsos</sub></td>
</tr>
<tr>
<td><img src="docs/deck3/img/varanda.png" width="200" alt="Varanda do Romeu"></td>
<td><img src="docs/deck3/img/relogio-paisagem.png" width="200" alt="Relógio: paisagem"></td>
<td><img src="docs/deck3/img/relogio-cubo.png" width="200" alt="Relógio: cubo com letreiro LED"></td>
<td><img src="docs/deck3/img/aio.png" width="200" alt="AIO"></td>
</tr>
<tr>
<td align="center"><sub>Varanda (ADS-B, AIS e sondas)</sub></td>
<td align="center"><sub>Relógio: paisagem com lago</sub></td>
<td align="center"><sub>Relógio: cubo e letreiro LED</sub></td>
<td align="center"><sub>AIO: interruptores da placa</sub></td>
</tr>
</table>

## Estado

| Módulo | O que faz | Estado |
|---|---|---|
| ADS-B (emergências) | Monitor opcional: com ele ligado, aviso animado em qualquer tela quando um avião transmite 7500, 7600 ou 7700, e um avião laranja no cabeçalho | ok |
| ADS-B e AIS (rotas) | Origem, destino e companhia de cada voo (adsbdb.com e hexdb.io, pelo indicativo); destino e chegada prevista de cada navio (do próprio AIS) | ok |
| Aplicações | Os programas de Acessórios do uConsole, lidos dos `.desktop` com o ícone real, mais Terminal, Gqrx, Arquivos e PyCharm; box **Abertas** com os programas abertos (mostrar, minimizar, fechar) | ok |
| Meshtastic | Painel, Nós, Conversas e Mapa dos nós (canais e diretas; cada uma abre as suas mensagens, verdes para RF e lilás para MQTT), com Responder em cada mensagem, Mensagem direta no detalhe do nó e o aviso animado de mensagem direta. As não lidas aparecem como selo vermelho no box. Os dados vêm pela API local do MeshDeckWeb | ok |
| GPS | GPS ao vivo pelo MeshDeckWeb (com o gpsmux, partilhado com o meshtasticd), posição pelo Meshtastic, ou NMEA direto do `/dev/ttyAMA0`. Página com o céu dos satélites. No cubo fica dentro da box Satélites | ok |
| ADS-B | Liga e desliga o readsb. Lista de aeronaves, detalhe e mapa com trajetos, zoom e setas sobre o mapa, e seguir uma aeronave | ok |
| AIS | Liga e desliga o AIS-catcher. Lista de navios, detalhe e o mesmo mapa com trajetos e seguir um navio | ok |
| AIO | Interruptores GPS, LoRa, SDR e USB da placa AIO v2 (pelo `aiov2_ctl`), com informação ao vivo de cada um, perfis de uso num toque (Meshtastic, ADS-B, AIS, Poupança), a energia da bateria e a medição do consumo por recurso | ok |
| SDR | Monitor do RTL-SDR: alimentação, dongle, quem o usa, frequência, histórico e "Libertar SDR" | ok |
| Câmara | Visor ao vivo da câmara do CamDeck (XIAO ESP32-S3 Sense), Foto e Gravar por cima da imagem, galeria (fotos e vídeos, que tocam no ecrã), estado e resolução do vídeo e das fotos | ok |
| Sondas | Radiossondas RS41 com o descodificador do SondeDeck: frequências europeias (Lisboa no topo), mapa com o trajeto, rebentamento e pouso previsto, dados, altitude e estatísticas | novo (testado com a reprodução de um voo real; falta um voo ao vivo) |
| Stocks | Cotações (Yahoo Finance) de Siemens, Tesla, SpaceX, Apple e NVIDIA: logotipo, cotação e variação do dia a cores; gráfico do dia e informações em duas páginas | ok |
| Rede | Wi-Fi (estado, sinal, Internet, IP), redes ao alcance (as guardadas ligam-se com um toque) e VPN (NetworkManager e Tailscale) | ok |
| Som | Volume e brilho do ecrã do uConsole, pelo dock | ok |
| Serviços | Ligar, parar e reiniciar unidades systemd, com o grupo exclusivo `sdr` (um só uso do RTL-SDR) | ok |
| Sistema | CPU, temperatura, RAM, disco, bateria e IPs; página DashDeck com o firmware e a rotação do ecrã (vertical, horizontal, inverter) | ok |
| Relógio | Ecrã inteiro em pixel art com 5 mostradores: paisagem que segue o sol, o tempo e as estações, digital retro (cor por toque longo), previsão por horas na costa, cidade à beira-rio, e temporizador e alarme com aviso animado e bip no uConsole; swipe troca o mostrador e muda o brilho | ok |
| Dock | Comandos fixos configuráveis | ok |

Só no **DashDeck³**:

| Módulo | O que faz | Estado |
|---|---|---|
| Rádio | FM pelo RTL-SDR, som na coluna do cubo: rádios de Lisboa e varrimento da banda, régua de frequências que se arrasta, RDS (nome e texto), espectro, cascata; bater nos lados do cubo muda de estação | ok |
| Tracker de satélites | Passagens das próximas 24 h pela posição do GPS (estações espaciais, rádio amador, CW; dados do CelesTrak e do SatNOGS), frequências e modos, mapa com a área de alcance, céu com o trajeto e o sentido, e Ouvir: o SDR na frequência e no modo do satélite com o Doppler corrigido durante toda a passagem, cascata e calibração do RTL-SDR | novo (falta ouvir uma passagem forte) |
| Starlink | Os Starlink no céu agora, pela cor do estado (em uso, a subir, em queda, inativo; estimado pela órbita e pelo catálogo do CelesTrak), comboios de lançamentos recentes com as passagens e se se veem a olho nu, céu com todos os pontos e dados do escolhido | novo |
| APRS | Estações APRS pela internet (APRS-IS, só leitura) e pelo rádio (RTL-SDR com o direwolf, 144,800 ou 145,825 MHz): lista com filtros, mapa com trajetos e seguir uma estação, dados (Mic-E, meteo, objetos), mensagens e boletins trocados na rede, pacotes crus. Escrever mensagens pela internet com o indicativo (no `aprs.toml` local), ícones dos símbolos no mapa e troca automática para 145,825 nas passagens da ISS. O rádio nunca transmite | novo |
| SNN | Rede neuronal de impulsos que corre no cubo, com populações para a audição (microfone), o tato (ecrã) e o equilíbrio (IMU) e aprendizagem por STDP: associa sentidos estimulados ao mesmo tempo | ok |
| Varanda | Cena animada do cão Romeu na varanda, com o tempo, dia e noite, e aviões, navios e sondas que o uConsole recebe | ok |
| Relógio do cubo | Faces paisagem (com lago), aurora boreal, cubo (letreiro LED com data e tempo), temporizador e alarme guardados no cubo, e retro (o digital do DashDeck, com 6 cores à escolha) | ok |
| Girar o cubo | Config › Girar: a box que abre ao girar o cubo em pé para a direita e para a esquerda, com o ecrã rodado; ao voltar a pô-lo em pé, volta ao que estava | novo |
| Notificações e MeshDeck | Avisos em pixel art por cima de tudo, som das mensagens recebidas (com interruptor) e histórico | ok |
| Relay | O cubo fora de casa, pela Internet (MQTT com TLS) | ok |
| Web | As telas do cubo num navegador da rede local, adaptadas à janela: mapas, céus, cascata e som do Tracker, Rádio, Pomodoro, faces do relógio e avisos em pixel art (o código do cubo em WebAssembly). Pomodoro, temporizador e alarme do navegador, independentes do cubo. Ver [docs/web.md](docs/web.md) | novo |
| Jogos | Quatro jogos de 16 bits no cubo: **Labirinto** (inclinar guia a bola num labirinto de 20×20 gerado ao acaso), **Foguete** (soprar para o microfone liga o motor), **Ritmo** (pancadas nas faces do cubo e toques ao som de chiptune) e **Pesca** (lançar com o cubo, assobiar para atrair, enrolar a rodar o dedo); recordes no cubo | novo |

O que falta e as limitações conhecidas estão em **[docs/pendencias.md](docs/pendencias.md)**.

## Documentação

| Documento | Conteúdo |
|---|---|
| [docs/instalacao.md](docs/instalacao.md) | Instalar do zero: dependências, udev, serviço, ESP-IDF, gravar o firmware e a ponte MeshDeckWeb |
| [docs/uso.md](docs/uso.md) | Navegação, gestos e cada módulo na tela |
| [docs/configuracao.md](docs/configuracao.md) | Referência do `host/config.toml`: tipos de item, providers e dock |
| [docs/arquitetura.md](docs/arquitetura.md) | Como funciona: firmware, daemon, protocolo serial e a ponte Meshtastic |
| [docs/pendencias.md](docs/pendencias.md) | O que falta, ideias e limitações conhecidas |
| [docs/deck3/](docs/deck3/README.md) | O DashDeck³: primeiro arranque, protocolo, arquitetura e a união com o DashDeck |
| [docs/web.md](docs/web.md) | O DashDeck na web: abrir, token, o que tem e a secção `[web]` |

## Estrutura

```
host/                 lado do uConsole (Python 3.11, /usr/bin/python3)
  dashd.py            serviço: navegação, ações, envio de ícones e mapas; uma sessão por ecrã
  session.py          estado de cada ecrã (sessão)
  transports/         serial_link.py: o DashDeck pela USB
  deck.py             o DashDeck³: WebSocket, servidor (/deck, /fw/, /ctl), botões, bateria, OTA
  deckproviders.py    box Config do DashDeck³; deckctl.py (controlo local) e fakedeck.py (cubo falso)
  paths.py            pastas de estado, cache e registos (~/.config/dashd, ...)
  providers.py        dados ao vivo: system, gps, adsb, ais, mesh, clock, aio, sdr; trajetos e uso do SDR
  radio.py, radiod.py box Rádio do cubo: processo, estações, e a desmodulação FM e o RDS (rtl_tcp + numpy/scipy)
  sattrack.py         Tracker de satélites: dados (CelesTrak, SatNOGS), passagens (SGP4), mapa, céu, cascata
  satrxd.py           receptor do Tracker: rtl_sdr, Doppler num oscilador numérico, NFM/USB/LSB/CW, calibração
  starlink.py         box Starlink: dados (CelesTrak), estado estimado, posições em vetor, comboios e passagens
  aprs.py             box APRS: arquivo de estações e mensagens, APRS-IS, páginas
  aprsparse.py        descodificador APRS (posições, comprimidas, Mic-E, objetos, mensagens, meteo)
  aprsrx.py           receptor APRS por rádio (rtl_fm + direwolf), serviço --user dashd-aprs
  varanda.py          dados da varanda do cubo (tempo, aviões, navios, sondas)
  relay.py            relay pela Internet (MQTT) para o cubo fora de casa
  notifications.py    histórico de avisos (box Notificações)
  clockscene.py       relógio: previsão (Open-Meteo), cenas (lago, costa, cidade; 8 bpp) e ícones do tempo
  meshbridge.py       cliente da API local do MeshDeckWeb
  emojis.py           emojis no texto: separa as sequências e desenha-as a cores para o ESP
  maptiles.py         tiles do mapa (Web Mercator), cache e redução a 16 cores
  icons.py            ícones das apps (tema GTK, emoji) → RGB565A8
  xdgapps.py          lista de aplicações a partir dos .desktop
  config.toml         menus, dock e opções
  dashd.service       unidade systemd --user
firmware/             ESP-IDF 5.5 + LVGL 9.2 (ESP32-C6)
  main/ui.c           renderizador de telas, protocolo (cabeçalho do arquivo)
  main/clockface.c    mostradores do relógio em pixel art
  main/bootanim.c     animação de arranque (Pixels ou Nascer do sol)
  main/link.c         USB-Serial-JTAG, linhas JSON, logs "# ..."
  main/board.c        display JD9853, toque AXS5106L, backlight, rotação
  main/fonts/         fontes Montserrat com acentos (geradas)
  components/         drivers do display e do toque (do demo Waveshare, corrigidos)
  tools/gen_fonts.py  gera main/fonts a partir de tools/fonts/Montserrat-Medium.ttf
  flash.sh            compila e grava (build em /dev/shm)
firmware/deck3-s3/    firmware do DashDeck³ (ESP-IDF 5.5 + LVGL 9.6, ESP32-S3; notas em CLAUDE.md):
                      ui.c (telas e boxes), plot.c (mapas, céu), radio.c, snn.c, anim.c (relógio), varanda.c
setup/                regras udev, ativação do IDF e install.sh (pergunta que aparelhos há)
setup/deck3/          DashDeck³: provision.py (Wi-Fi e token pela USB), mDNS, udev, IDF do S3
docs/                 esta documentação
```

## Licença
MIT (ver [LICENSE](LICENSE)).

## Licenças de terceiros
- Montserrat: SIL Open Font License (`firmware/tools/fonts/OFL.txt`).
- Drivers JD9853 e AXS5106: derivados do demo da Waveshare.
- Tiles do mapa: © Esri (estilos `simples` e `satelite`) e © OpenStreetMap (`osm`). Use-os com moderação; o dashd guarda-os em cache.
