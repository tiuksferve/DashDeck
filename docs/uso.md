# Uso da tela

## Navegação

Nas boxes do DashDeck³, o texto informativo que não cabe na largura corre da direita para a esquerda, sem parar, com o texto repetido logo atrás.

| Ação | Como |
|---|---|
| Abrir um item | Toque no box ou no cartão |
| Voltar | Botão **←** no topo (só na primeira página de uma tela com páginas laterais), **botão BOOT** da placa ou **Início** no dock (volta ao menu principal) |
| Mudar de página | **Swipe** para a esquerda (seguinte) ou para a direita (anterior). Os pontos na barra de cima mostram a página atual. |
| Sobre o DashDeck | Toque no nome **DashDeck** no topo da tela inicial: uma cena animada com os créditos (autor CT7BRA, endereço do projeto no GitHub, versões do firmware e do host), que somem ao fim de 7 s, deixando só a animação. Um toque fecha. As duas cenas, **Aurora** (serra à noite com aurora boreal) e **Hiperespaço** (salto entre estrelas até um planeta com anéis; o nome e os créditos só aparecem com o planeta, depois do salto), alternam a cada toque. |
| Voltar com swipe | Swipe para a direita na primeira página de uma tela (não funciona nos menus com scroll lateral, onde o gesto rola os boxes) |
| Rolar | Arraste. Os menus em boxes rolam para os lados; listas e detalhes rolam na vertical. |
| Ações perigosas | Os botões vermelhos (ex.: Parar serviço) e os envios Meshtastic pedem confirmação (**Não** / **Sim**) |

**Arranque:** ao ligar (ou reiniciar) o ESP aparece a tela de carregamento, escolhida ao acaso entre **Pixels** (o nome forma-se com pixels coloridos que voam, com ondas de rádio e a frase "Tela pequena, grandes possibilidades!") e **Nascer do sol** (a paisagem do relógio passa da noite ao dia, com a mesma frase). Uma barra em baixo mostra o progresso. A animação dura pelo menos 5 s e fica até o dashd responder; só então aparece o menu. Se o dashd não responder em 10 s, aparece "A AGUARDAR O UCONSOLE" por cima da barra. Reiniciar só o dashd não a mostra.

**Barra de cima:** botão ←, título, pontos de página, hora e bateria do uConsole (`+` quando está
carregando) e o ícone USB. O ícone fica verde com o dashd ligado e vermelho sem ele. Com o dashd
parado, a barra mostra "offline".

**Dock** (na tela inicial e em **Aplicações**; configurável em `dock_screens`):
- **Início:** volta ao menu principal.
- **Relógio:** abre o modo relógio (ver [Relógio](#relógio)). O Terminal continua em Aplicações.
- **Captura:** grava uma captura da tela do uConsole em `~/Pictures/captura-AAAAMMDD-HHMMSS.png`.
- **Brilho:** alterna o brilho da tela do ESP entre 25, 50, 75 e 100%.
- **Som:** volume e brilho do ecrã do uConsole (ver [Som](#som)).
- **Bloquear:** bloqueia o uConsole com o `swaylock`, o mesmo do atalho Ctrl+Alt+L.

**Ecrã apagado:** depois de 3 min sem toques na tela inicial, o ecrã apaga-se. Um toque em qualquer sítio (ou o BOOT) volta a ligá-lo; esse toque não abre nada. Nas outras telas e no relógio, o ecrã nunca se apaga.

**Avisos:** os resultados das ações (por exemplo "readsb ligado" ou "Enviada") aparecem num aviso por cima da tela durante 2,5 s.

## Módulos

### Aplicações
- Mostra os mesmos programas do menu **Acessórios** do uConsole (categoria `Utility`, sem `System`
  e `Accessibility`), com o ícone real e por ordem alfabética.
- A seguir vêm Terminal, Gqrx, Arquivos e PyCharm (instalado em `/opt/pycharm`, sem `.desktop`, por isso está no `config.toml`).
- Tocar abre o programa no uConsole, com `gio launch`, como o menu do sistema. Os programas de terminal, como o Vim, abrem numa janela de terminal. Cada programa corre fora do serviço dashd (num scope próprio do systemd), por isso continua aberto quando o dashd reinicia ou o firmware é gravado.
- Instalar ou remover um programa atualiza a lista em até 30 s.
- **Abertas** (o primeiro box): os programas abertos no uConsole, com o ícone de cada um. O que está em uso fica com o fundo azul e "em uso" a verde; os outros dizem "aberta" ou "minimizada". Com duas janelas do mesmo programa, o box mostra o título da janela. Um toque abre a janela com **Mostrar** (traz para a frente, mesmo minimizada), **Minimizar** e **Fechar** (com confirmação; o programa pode ainda perguntar se quer gravar). Lê as janelas pelo compositor (labwc), por isso vê também as janelas Wayland que o `wmctrl` não vê.

### Meshtastic
Precisa do MeshDeckWeb a correr, ligado ao nó e com `--local-api on` (ver [instalacao.md](instalacao.md#4-ponte-meshtastic-meshdeckweb)).

| Página | Conteúdo |
|---|---|
| **Painel** | Nó local, nós ativos nas últimas 2 h e total, não lidas, último nó ouvido, bateria, uso do canal e posição |
| **Nós** | Os 30 ouvidos mais recentemente: nome curto e longo, há quanto tempo, SNR e saltos (RF) ou MQTT, e distância. O card tem fundo **verde** se o nó chega por RF e **lilás** se chega por MQTT. Os inativos (mais de 2 h) têm o nome em cinza. Tocar abre o detalhe (via, hardware, bateria, tensão, posição). |
| **Conversas** | Um card por canal e por nó com quem há mensagens diretas (estas com fundo azul e "· direta"), com a última mensagem. As que têm mensagens por ler vêm primeiro, em laranja, com "N novas". Tocar abre a **conversa**: um card "Escrever para …" no topo e as mensagens dela, da mais recente (recebidas por RF com fundo verde, por MQTT lilás, as minhas em azul). Abrir uma conversa marca só essa como lida, também no MeshDeckWeb. Tocar numa mensagem abre-a inteira, com a via, os saltos (ou o estado de entrega) e o botão **Responder**. |
| **Mapa** | O mesmo mapa do ADS-B e do AIS com os nós que têm posição: **verde** se o nó é ouvido diretamente por RF, **laranja** por RF com saltos, **lilás** por MQTT, **cinza** se está inativo há mais de 2 h, com o nome curto. O centro é a posição do nó local; os anéis e as distâncias estão em km. Funcionam os controlos do mapa (arrastar com o dedo, zoom, Centrar, dois toques para os dados). No detalhe de um nó com posição, **Seguir no mapa** abre o mapa centrado nele, com uma etiqueta (via: RF direto, RF com N saltos ou MQTT, e há quanto tempo foi ouvido) e, ao lado, a via, os saltos e a distância; os nós que se movem deixam rasto enquanto o dashd corre. |

- Os emojis dos nomes e das mensagens (incluindo bandeiras e tons de pele) aparecem a cores, do tamanho de uma letra.
- **Responder:** no detalhe de uma mensagem, o botão **Responder** abre as respostas rápidas do `config.toml` já com essa conversa como destino (o canal da mensagem ou, numa direta, o outro nó). O card azul do topo (**Para: …**) deixa mudar o destino. Tocar numa frase pede confirmação, envia e volta à mensagem. O `{pos}` é trocado pela posição.
- **Mensagem direta:** no detalhe de um nó, o botão **Mensagem direta** abre as mesmas frases para esse nó (e, se tiver posição, **Seguir no mapa**).
- **Aviso de mensagem direta:** quando chega uma mensagem direta (só as recebidas, não as de canal), aparece por cima de qualquer tela, também no relógio, uma animação: ondas de rádio fecham-se no centro, os pixels juntam-se num envelope verde que pulsa e o nome do remetente escreve-se por baixo. Depois sobe uma faixa com "Mensagem de …" e o texto. Se o ecrã estiver apagado ou o relógio escurecido, acende. Some ao fim de 5,5 s; um toque abre essa conversa e a mensagem, já com o **Responder**.
- **Som das mensagens de canal (DashDeck³):** uma mensagem nova num canal toca um som curto no cubo quando está na tela inicial ou dentro do MeshDeck, menos na página **Conversas** (onde a mensagem já aparece). As diretas têm o aviso com som em qualquer tela. O botão **Som das mensagens** no **Painel** (só no cubo) liga e desliga os dois sons; o aviso das diretas continua a aparecer, sem som. Fica guardado em `~/.config/dashd/mesh.json`.
- **Escrever:** o card "Escrever para …" no topo de cada conversa abre as frases para esse canal ou nó, mesmo sem responder a uma mensagem.
- No menu principal, o box MeshDeck (Meshtastic) mostra "N ativos · M nós" e um **selo vermelho** com o número de mensagens não lidas.
- A contagem é a mesma do MeshDeckWeb: ler no navegador também apaga o selo.
- Se o MeshDeckWeb estiver parado, a tela avisa e mostra um botão **Iniciar MeshDeckWeb**.

### GPS
No DashDeck³, o GPS fica dentro da box **Satélites** da tela inicial (ícone de satélite), junto com o [Tracker](#tracker-de-satélites-só-no-dashdeck); lá dentro, o GPS tem o ícone de mapa do céu.

- **Fonte**, por esta ordem (o GPS usa-se sempre; só fica para o meshtasticd se ele o tiver bloqueado):
  - **MeshDeckWeb** (`/api/local/gps`), quando ele tem o GPS ao vivo (fix, DOP e céu). Vê-se a cada pedido (cache de 1 s).
  - Sem o MeshDeckWeb (desligado ou sem GPS), o dashd lê o NMEA ele próprio: pelo **gpsmux** do MeshDeckWeb (serviço `meshdeck-gpsmux`, porta TCP 127.0.0.1:10110) quando está a correr, porque é ele que tem o tty aberto para o partilhar com o meshtasticd; sem gpsmux, direto do `/dev/ttyAMA0` (9600 baud). Isto vale mesmo com o meshtasticd a usar o GPS, desde que seja pelo pty do gpsmux (`/run/meshdeck-gps/meshtasticd`). A fonte aparece como "gpsmux (partilhado)" ou o nome do tty.
  - Só quando o meshtasticd tem o **tty real** aberto (`GPS: SerialPath` no `/etc/meshtasticd/config.yaml` sem o gpsmux a partilhá-lo) é que o GPS fica dele: a posição vem do nó Meshtastic, pela ponte do MeshDeckWeb, sem céu.
- **Dados:** fonte, fix (2D, 3D ou sem fix), satélites em uso e visíveis, latitude, longitude, altitude, velocidade, rumo, HDOP e hora UTC. Sem fix, aparece a **última posição** com fix e há quanto tempo (guardada em `~/.config/dashd/gps_last.json`).
- **Os dois ecrãs seguem as mesmas regras:** a fonte, o fix e a posição vêm do mesmo provider. No cubo o GPS está dentro da box Satélites, mas o dashd cria-o logo, por isso o Relógio, a Varanda, os mapas, o AIO e o Tracker têm a posição do GPS sem ser preciso abri-lo. O Tracker, sem fix, usa a última posição com fix.
- **Ler posição** (só no cubo, na primeira página): esquece as caches (fonte, MeshDeckWeb, nó Meshtastic) e espera até 10 s por um fix. O aviso diz a posição lida ou porque não há (sem fix, com os satélites à vista e em uso; sem dados, com a sugestão de ver o interruptor do GPS na AIO).
- **Página Céu:**
  - Mostra os satélites num círculo com o norte para cima e os anéis de 30° e 60° de elevação.
  - O rótulo indica o sistema: G = GPS, R = GLONASS, E = Galileo, C = BeiDou.
  - A cor é a força do sinal: verde a partir de 30, amarelo de 20 a 29 e vermelho abaixo de 20.
  - Ponto cheio é satélite em uso no fix; contorno vazio é satélite só visível.
  - No cubo, as legendas ficam na coluna da direita, por baixo dos contadores: **Sinal (dB)** (as cores) e **Satélite** (cheio = em uso, vazio = não). Por baixo do disco, um cartão com o **fix**, a **altitude** e o **HDOP**.
  - Os satélites sem sinal não aparecem no gráfico, mas contam nos totais ao lado ("em uso / visíveis").
  - **Só funciona a ler o NMEA** (gpsmux ou tty, com o meshtasticd parado): o Meshtastic não repassa os dados de satélites.

### ADS-B e AIS
Os dois funcionam da mesma forma. O ADS-B usa o serviço `readsb` (aeronaves) e o AIS o serviço
`ais-catcher` (navios). Os dois precisam do RTL-SDR, que só serve um programa de cada vez.

Três páginas (swipe): **Controlo** (ligar e desligar, o monitor de emergências no ADS-B, o alvo
seguido e o resumo: quantos há e quantos têm posição; tocar no resumo abre a lista ou o mapa) ·
**Lista** (só os aviões ou navios) · **Mapa**.

- **Ligar e desligar:** o primeiro card da página Controlo mostra o serviço.
  - **Ligado** (fundo verde): tocar desliga o serviço, com confirmação, e liberta o SDR.
  - **Desligado** (fundo castanho): tocar liga. Se o SDR estiver ocupado (o outro serviço, o
    `rtl_tcp` do SDR Server, o Intercept, o Gqrx…), a confirmação diz por quem; ao aceitar, o
    dashd fecha esse programa e liga o serviço.
  - No mapa, sem dados, aparece o botão **Ligar** ou **Desligar**.
- **SDR livre ao sair:** se foi o DashDeck a ligar o serviço, ao sair da tela ADS-B ou AIS (para o
  início ou outro menu) ele é desligado e aparece "… desligado: SDR livre". Assim o dongle fica livre
  para outros programas (Gqrx, SDR++, tar1090…). Abrir o detalhe ou o mapa não conta como sair. Um
  serviço ligado fora do DashDeck (pela tela Serviços ou por outro programa) não é desligado. Para o
  manter ligado em segundo plano, use `keep_running = true` no `config.toml`.
- **Lista** (página 2; sem dados diz se o serviço está desligado ou à espera):
  - ADS-B: voo ou hex com a rota (ex.: `TAP1352  LIS » LHR`), altitude, velocidade e squawk. Emergências (7500, 7600, 7700) em vermelho.
  - **Monitor de emergências (ADS-B):** o segundo cartão da página Controlo do ADS-B. Ligado, o readsb fica a correr mesmo fora da tela (o SDR fica ocupado pelo ADS-B) e aparece um **avião laranja ao centro do cabeçalho**, em qualquer tela. Quando um avião transmite o squawk 7500 (sequestro), 7600 (falha de rádio) ou 7700 (emergência), aparece um aviso animado em qualquer tela: os pixels formam um avião vermelho que pisca, o indicativo escreve-se por baixo e a faixa diz o código, o significado, a rota, a altitude e a distância. Fica 12 s; um toque abre o detalhe do avião. O avião do cabeçalho fica vermelho durante 5 min. Cada avião avisa uma vez por código a cada 30 min.
    - Sem o monitor, o ADS-B funciona como antes: liga-se na tela e desliga-se ao sair, e não há avisos fora dela.
    - Desligar o monitor deixa o readsb ligado até sair da tela. Desligar o readsb (ou libertar o SDR, ou outro programa ficar com ele) desliga também o monitor, com um aviso.
    - O estado fica gravado: se o dashd reiniciar com o monitor ligado, volta a ligar o readsb (só se o SDR estiver livre).
  - AIS: nome ou MMSI com o destino (ex.: `SANTA MARIA  » PT LIS`), tipo, velocidade, distância, há quanto tempo foi ouvido e país. Navios sem sinal há mais de 15 min saem da lista.
  - Tocar abre o detalhe, com o botão **Seguir no mapa**.
- **Origem e destino:**
  - ADS-B: o avião só transmite o indicativo do voo, por isso o dashd procura a rota no [adsbdb.com](https://www.adsbdb.com) e, se faltar, no [hexdb.io](https://hexdb.io) (só o indicativo sai do uConsole, nunca a posição). O detalhe mostra a **Companhia**, a **Origem**, as **Escalas** e o **Destino** com o código IATA, o nome do aeroporto e o país; o painel do mapa mostra a rota curta. Enquanto procura aparece "a procurar..."; sem resultado, "desconhecida". As bases são feitas por voluntários: uma rota do hexdb registada há mais de 2 anos fica a cinza, porque pode ter mudado. Voos privados e militares (sem indicativo de companhia) não têm rota. As respostas ficam em `~/.cache/dashd/routes.json` (24 h); `routes = false` desliga as consultas.
  - AIS: o navio transmite o **Destino** (texto livre escrito pela tripulação, muitas vezes o código do porto, ex.: `PT LIS`) e a **Chegada** prevista, que aparece na hora local; "(passou)" quando a hora já passou. O porto de saída não faz parte do AIS.
- **Mapa:**
  - O mesmo mapa escuro, com cada alvo desenhado como um **pequeno avião** (ADS-B) ou **navio** (AIS) apontado para o rumo, e o nome. Balizas e estações costeiras do AIS ficam como pontos.
  - **Etiqueta do alvo seguido:** uma caixa ao lado do alvo, ligada a ele por um traço. ADS-B: indicativo, origem » destino e altitude (com ↑/↓ a subir ou a descer) · velocidade. AIS: nome, "em movimento · velocidade" ou parado (atracado, fundeado, encalhado) e » destino.
  - Unidades: velocidades em **km/h** e altitudes em **metros** (o readsb e o AIS dão nós e pés; o dashd converte). As distâncias continuam em milhas náuticas.
  - Cor no ADS-B: altitude (verde abaixo de 3 km, azul abaixo de 7,6 km, roxo acima, cinza no solo).
  - Cor no AIS: tipo (verde carga, vermelho tanque, azul passageiros, laranja pesca, lilás veleiro e recreio, ciano reboque e serviço, cinza balizas e estações).
  - **Trajeto:** uma linha discreta mostra o caminho percorrido por cada alvo. No ADS-B, o dashd guarda os últimos 30 min de cada aeronave enquanto o readsb estiver ligado. No AIS, o trajeto vem do próprio AIS-catcher.
  - O centro é a posição do receptor; sem ela, a do GPS; sem GPS, a média dos alvos (com aviso). O zoom é automático para caber tudo.
  - **Com o dedo:** arrastar o mapa desloca-o (o zoom deixa de ser automático e aparece **Centrar** no canto inferior esquerdo). **−** e **+** nos cantos de cima fixam o zoom; passar do limite volta ao automático. Com um alvo seguido, **Soltar** fica num canto de baixo. Para mudar de página no mapa, o swipe começa junto à borda esquerda ou direita.
  - **Um toque** no ícone de um avião, navio, nó ou sonda passa a segui-lo (etiqueta e **Soltar**); um toque no alvo já seguido abre o detalhe dele. Os botões **−** e **+** são grandes, e um toque que falha um botão por pouco não conta como toque no mapa.
  - **Dois toques** no mapa mostram os dados que antes ficavam por baixo (seguido, zoom, centro, alvos no mapa, mais próximo, cores); **Ver mapa** volta ao mapa. O mapa ocupa assim a tela toda.
  - Os tiles vêm da internet na primeira vez e ficam em `~/.cache/dashd/tiles`. Depois funcionam offline.
- **Seguir um alvo:**
  - No detalhe, **Seguir no mapa** abre o mapa centrado nesse alvo, com o trajeto mais grosso e na cor dele.
  - O mapa só anda quando o alvo se afasta do centro, para não refazer o fundo a cada atualização.
  - O painel ao lado mostra o alvo (rota, altitude e velocidade, ou tipo, destino, velocidade e estado do navio).
  - Arrastar também funciona enquanto segue: o mapa fica parado onde o deixou até tocar em **Centrar**.
  - **Soltar** (no mapa, na página Controlo ou no detalhe) volta ao mapa normal.

### Sondas
Radiossondas **RS41** (os balões meteorológicos lançados duas vezes por dia pelos serviços de
meteorologia, em Lisboa da Portela, por volta das 11:15 e das 23:15 UTC). Usa o descodificador do
projeto **SondeDeck** (`rs41mod`, rs1729/RS) com um receptor sem janela, `host/sonderx.py`, no serviço
`dashd-sonde` do utilizador. O SDR é o mesmo do ADS-B e do AIS: ligar um desliga os outros (com
confirmação).

Páginas (swipe):

1. **Controlo:** o estado do receptor, a última sonda recebida (toque abre o mapa) e as frequências
   RS41 mais usadas na Europa, com **Lisboa no topo**. Tocar numa frequência liga o receptor nela (ou
   muda para ela); tocar na que está a ser ouvida desliga-o.
2. **Mapa:** o trajeto, a **azul** a subir e a **laranja** a descer, com o ponto de **início**, o ponto
   do **rebentamento** (vermelho, com a altitude) e, a descer, o **pouso previsto** (amarelo, vazio).
   Arrastar e zoom como no ADS-B; o mapa segue a sonda, desenhada como um **pequeno balão**, com uma
   etiqueta (série, altitude · velocidade vertical e fase do voo).
3. **Dados:** a última telemetria: sonda e modelo, hora, posição, altitude, velocidades vertical e
   horizontal, rumo, temperatura, humidade, pressão, satélites, bateria, temporizador de corte e
   frequência; com o GPS, a distância, o azimute e a elevação a partir do uConsole.
4. **Altitude:** a altitude ao longo do tempo (subida a azul, descida a laranja) com o rebentamento
   marcado.
5. **Estatísticas:** lançamento, duração, altitude máxima, rebentamento (altitude e tempo de subida),
   subida e descida médias, percurso e distância em linha reta, velocidade horizontal média e máxima,
   temperatura mínima, distância máxima ao uConsole, pacotes recebidos e o pouso previsto.

- **Rebentamento:** como no SondeDeck, só é confirmado com 8 pacotes seguidos a descer (abaixo de
  −2 m/s e acima de 1000 m); o ponto marcado é o mais alto do voo. Aparece um aviso no ecrã.
- **Pouso previsto:** estimativa simples, pela velocidade de descida atual até à altitude do
  lançamento e pelo vento atual (a 60%).
- Ao sair da tela o receptor desliga-se e liberta o SDR, a não ser que esteja a receber um voo: aí
  continua, e sai sozinho 30 min depois do último pacote.
- Os pacotes ficam em `~/.cache/dashd/sonde/<série>.jsonl`; é mostrado o voo mais recente.
- Só RS41: as estações francesas, Barcelona e Múrcia lançam M10/M20 (Meteomodem), que o `rs41mod` não
  descodifica.

### Relógio
Abre-se pelo botão **Relógio** do dock. É um ecrã inteiro, sem barra nem dock, com a hora, a data e a previsão do dia em pixel art.

No DashDeck³ (faces paisagem, aurora, cubo e temporizador):

<p><img src="deck3/img/relogio-paisagem.png" width="160" alt="Paisagem"> <img src="deck3/img/relogio-aurora.png" width="160" alt="Aurora"> <img src="deck3/img/relogio-cubo.png" width="160" alt="Cubo"> <img src="deck3/img/relogio-temporizador.png" width="160" alt="Temporizador e alarme"></p>

Nas cenas (paisagem, previsão, cidade), a hora, a data e o tempo ficam sobre uma sombra escura translúcida com as bordas esbatidas, e os números grandes têm contorno de 2 px com sombra projetada, para se lerem sobre céu claro, neve, nevoeiro ou nuvens.

| Gesto | Efeito |
|---|---|
| Swipe para os lados | Troca de mostrador: paisagem → digital retro → previsão → cidade → temporizador e alarme (os pontos em baixo mostram qual) |
| Swipe para cima / para baixo | Mais / menos brilho, em passos de 10% (aparece uma barra à direita) |
| Toque em qualquer sítio | Mostra "Toque de novo para sair"; um 2.º toque em 2,5 s volta ao DashDeck, com o brilho normal (no temporizador, os toques nas setas e nos botões não contam) |
| Toque longo no digital retro | Muda a cor do LCD: âmbar → verde → ciano |
| Botão BOOT | Volta logo ao DashDeck |

O mostrador, o brilho, a cor do LCD, o temporizador e o alarme ficam guardados para a próxima vez.

Depois de 5 min sem toques, o relógio escurece para 10%. O toque seguinte repõe o brilho escolhido; se for um toque simples, mostra também o aviso de saída, que desaparece sozinho em 2,5 s.

- **Paisagem:**
  - Montanhas, colinas com pinheiros, uma casa e um lago onde se reflete o céu.
  - O céu segue o nascer e o pôr do sol do dia: madrugada, dia, dourado ao nascer e ao pôr, e noite com estrelas e a lua na fase real. A janela da casa acende-se à noite.
  - A previsão muda a cena: nuvens, chuva, neve (também nas montanhas e no telhado), nevoeiro e trovoada com relâmpagos.
  - **Inverno** (dezembro a fevereiro): a terra, as colinas e o telhado ficam com neve, mesmo sem nevar (`winter_snow`).
  - Em cima ficam a hora, os segundos e a data; à direita, o ícone, a temperatura, a máxima (↑), a mínima (↓) e a probabilidade de chuva.
  - **O cão**, em memória do Romeu, um schnauzer branco:
    - De dia, com tempo seco, brinca junto à casa: o dono atira-lhe uma bola (ou, de vez em quando, uma vareta), ele corre a buscá-la, traz de volta e senta-se à espera da próxima.
    - À noite, e com chuva, neve ou nevoeiro, dorme enrolado ao lado da casa.
  - A cena é refeita a cada 5 min.
- **Digital retro:**
  - Dígitos grandes em blocos, como num LCD, com os "8" apagados por trás e os dois pontos a piscar.
  - Uma fila de 60 pontos marca os segundos.
  - Em baixo ficam o ícone, a temperatura, a máxima, a mínima, a chuva e o vento.
  - A cor (âmbar, verde ou ciano) muda com um toque longo; a inicial vem do `config.toml`.
- **Previsão:**
  - Uma costa em pixel art: mar com o reflexo do céu, um cabo ao longe, uma falésia com um farol listado (que acende e lança o feixe à noite) e um veleiro. O céu e o tempo seguem as mesmas regras da paisagem (chuva e neve a cair, nevoeiro, sol e lua).
  - Em cima, a hora, os segundos e a data.
  - Em baixo, numa faixa escura, as próximas 6 horas (a primeira é "AGORA"): hora, ícone do tempo (de dia ou de noite), temperatura e probabilidade de chuva (azul a partir de 30%). Na vertical ficam em 3 × 2.
- **Cidade:**
  - Uma cidade à beira-rio no mesmo estilo: prédios ao longe, prédios perto com janelas (acesas à noite, ao acaso), luzes vermelhas no topo, um cais com candeeiros e o reflexo de tudo na água.
  - O céu, o sol, a lua e o tempo seguem as regras da paisagem; com neve, os telhados ficam brancos.
  - A hora, a data e a previsão aparecem como na paisagem.
- **Temporizador e alarme** (5.º mostrador): duas metades, o temporizador à esquerda (ciano) e o alarme à direita (âmbar); na vertical ficam uma por cima da outra.
  - **Temporizador:** as setas por cima e por baixo dos dígitos mudam os minutos (±1) e os segundos (±10); manter o dedo numa seta repete. O botão ▶ começa (passa a ‖ para pausar, e de novo ▶ para retomar) e o ■ zera. A contar, as setas ficam apagadas e a linha de baixo diz a que horas termina; em pausa, os dígitos piscam.
  - **Alarme:** as setas mudam as horas e os minutos (±1, com repetição); **LIGAR** / **DESLIGAR** ativa o alarme, que toca todos os dias a essa hora. Ligado, a linha de baixo diz quanto falta ("TOCA EM 7H20").
  - **Quando toca** (em qualquer tela, até com o ecrã apagado): o ecrã acende e aparece a animação do alarme: as ondas fecham-se no centro, os pixels formam um despertador dourado que abana, e escreve-se "ALARME 07:30" ou "TEMPO!". A faixa em baixo diz o que tocou. O uConsole toca um bip duplo. Um toque no aviso pára tudo; sem toque, pára ao fim de 60 s.
  - O temporizador e o alarme correm no dashd: continuam com o relógio fechado e depois de reiniciar o dashd.
- **Hora:** o ESP conta a hora sozinho, acertada pelo dashd ao ligar e a cada 10 min. O relógio continua certo mesmo com o dashd parado.
- **Previsão:**
  - Vem do Open-Meteo, a cada 30 min, para a posição do GPS (ou do nó Meshtastic) ou para a do `config.toml`.
  - Fica em cache e funciona sem internet até 12 h.
  - Sem previsão, a paisagem mostra só a hora e o retro mostra "SEM PREVISAO".
- No menu, o box mostra a temperatura e o estado do tempo, o alarme quando está ligado e o temporizador quando está a contar.
- **Memória:** se os ícones das aplicações ocuparem a memória do ESP, o relógio liberta-os e o dashd volta a enviá-los ao sair (o dock reaparece em menos de 0,2 s; os ícones das Aplicações voltam ao abrir esse menu).

### AIO
Os interruptores da placa AIO v2, como na aplicação **AIO v2 Controller**: um box para cada recurso,
**GPS**, **LoRa**, **SDR** e **USB**.

- **Ligado:** fundo verde e "Ligado". **Desligado:** fundo normal e "Desligado".
- Na tela inicial, o box AIO mostra os recursos ligados ("GPS · LoRa"); com tudo desligado mostra **Desligado** a vermelho.
- Cada box mostra uma linha ao vivo: no GPS o fix (por exemplo "3D · 9 sat" ou "pelo Meshtastic"), no LoRa se o meshtasticd está ativo, no SDR quem o usa ("livre" ou "readsb · 1090 MHz"). Depois de medido, o consumo aparece no subtítulo ("Ligado · 0,9 W").
- **Energia** (5.º box): bateria e potência total agora. Tocar abre o consumo de cada recurso e os botões **Medir**. A medição usa o `aiov2_ctl --measure`: mede a bateria com o recurso ligado e desligado (uns 5 s cada, por isso pede confirmação; no LoRa o meshtasticd reinicia). Só funciona a bateria, sem carregador. Os valores ficam guardados em `~/.config/dashd/aio_power.json`.
- Tocar num box desligado liga o recurso. Num ligado, pede confirmação antes de desligar, porque
  pode cortar o que o está a usar (desligar o LoRa pára o meshtasticd, como na aplicação; desligar
  o SDR pára a receção do ADS-B e do AIS). Ligar o **USB** também pede confirmação: com ele ligado, a ligação USB ao DashDeck perde dados.
- Enquanto muda, o box mostra "a mudar..."; o resultado aparece num aviso.
- O estado é lido a cada 5 s, por isso também mostra o que for mudado na aplicação do uConsole.
- No menu, o box AIO (ícone de placa eletrónica) mostra os recursos ligados.
- **Perfis** (box antes da Energia): um toque põe vários recursos e serviços como ficam no perfil. Os de origem são **Meshtastic** (GPS e LoRa ligados, SDR desligado, ADS-B e AIS parados), **ADS-B** (GPS e SDR ligados, readsb ligado), **AIS** (GPS e SDR ligados, AIS-catcher ligado) e **Poupança** (tudo desligado). O perfil que corresponde ao estado atual aparece a verde como "Ativo"; os outros dizem quantas mudanças fazem e pedem confirmação com a lista ("ADS-B: liga SDR; liga readsb?"). O USB não entra nos perfis de origem. O box Perfis mostra o perfil ativo, ou "personalizado". Os perfis mudam-se no `config.toml` ([configuracao.md](configuracao.md#aio)).

### SDR
Monitor do RTL-SDR, para saber se está livre para outros programas.

- **Alimentação (AIO):** se o SDR está ligado na placa AIO v2. **Dongle:** se o RTL2832U está ligado (com o fim do número de série).
- **Em uso por:** o programa que tem o dongle aberto, o PID e o serviço systemd (se for um), a **frequência** e há quanto tempo. A frequência é conhecida no readsb (1090 MHz), no AIS-catcher (162 MHz), nos `rtl_*` com `-f`, no rtl_433 e no Gqrx com o *Remote control* ligado (porta 7356). Sem uso aparece "livre para outros programas".
- **Histórico:** as últimas vezes que um programa abriu ou libertou o SDR.
- **Libertar SDR** (com confirmação): pára o serviço que o tem aberto (por exemplo o ais-catcher, que senão se reiniciava sozinho) ou fecha o programa.
- No menu principal, o box SDR mostra "livre" ou quem o está a usar.

### Câmara
Câmara do CamDeck (projeto irmão: XIAO ESP32-S3 Sense ligada ao uConsole por USB),
pelo servidor `camd`. Três páginas (swipe):

- **Visor:** o vídeo ao vivo no ecrã inteiro, com **Foto** (canto inferior esquerdo) e **Gravar**
  (canto inferior direito; fica vermelho, **Parar**, durante a gravação). A foto é tirada na resolução
  das fotos e aparece 1,5 s no visor com uma moldura branca; durante uma gravação, a foto é o quadro
  atual. A gravar, o visor mostra "● REC" e o tempo. Os vídeos ficam em MP4 com som, como no browser.
- **Galeria:** as fotos e os vídeos, um de cada vez no ecrã inteiro, o mais recente primeiro, com a
  posição, a data e (nos vídeos) a duração por cima. As setas dos lados passam ao anterior e ao
  seguinte. Nos vídeos, **Ver** toca-o no ecrã (sem som, à velocidade a que foi gravado) e **Parar**
  pára. **Apagar** abre os dados do ficheiro e pede confirmação. A lista é relida a cada 10 s e
  depois de uma foto ou gravação.
- **Estado:** sensor e firmware, resolução e fps do vídeo, resolução das fotos, quadros por segundo do
  visor e o tempo de descodificação no ESP, temperatura, gravação e disco livre. Botões **Vídeo**
  (VGA, SVGA, XGA, HD) e **Fotos** (HD, UXGA, QXGA) mudam a resolução num toque; **Abrir** abre a
  interface web do CamDeck no uConsole (galeria e todos os ajustes).
- O visor acompanha a câmara: cada quadro só é enviado depois de o ESP confirmar o anterior. A USB
  da câmara limita o vídeo (HD ~4-10 fps conforme a compressão; VGA e SVGA até 28 fps), e o visor chega
  a cerca de 16 quadros por segundo, por isso VGA ou SVGA dão o visor mais fluido.
- Com o camd parado, o visor mostra "CamDeck parado" e o botão **Ligar o CamDeck**. No menu, o box
  mostra "pronta", "a gravar 0:12", "desligada" (câmara fora da USB) ou "parada".

### Stocks
Cotações de ações pelo Yahoo Finance (sem conta nem chave; só o símbolo sai do uConsole). Por omissão:
Siemens (SIE.DE, em euros), Tesla (TSLA), SpaceX (SPCX, na Nasdaq desde 12/06/2026), Apple (AAPL) e
NVIDIA (NVDA).

- Cada box mostra o logotipo, o nome, a cotação **em destaque** (letra maior, com o símbolo da moeda à frente: $350,77, €265,40) e a variação face ao fecho anterior, a **verde** a
  subir e a **vermelho** a descer.
- Cantos da box: **seta** no canto superior esquerdo (↑ verde a subir, ↓ vermelha a descer) e **ponto**
  no canto superior direito (verde com a bolsa aberta, vermelho fechada).
- Um toque abre o detalhe em duas páginas (swipe):
  1. **Gráfico do dia** na tela toda (de 5 em 5 min, na cor da variação, com o fecho anterior a
     cinzento), com as horas por baixo (de hora a hora, ou de 2 em 2 se não couberem), o máximo, o
     meio e o mínimo à direita e o dia da sessão no canto superior direito. A cotação e a variação
     ficam no canto superior esquerdo; tocar nelas leva à página seguinte. Com a bolsa fechada
     (antes da abertura, fim de semana) mostra a última sessão completa.
  2. **Informações:** cotação, variação, fecho anterior, máximo e mínimo do dia, bolsa (aberta ou
     fechada) e a hora da última cotação.
- Atualiza a cada minuto com a tela aberta e a cada 5 min só com o box do menu ("3 a subir · 2 a
  descer"). Sem ninguém a ver há 10 min, deixa de perguntar.
- Os logotipos são marcas das empresas: são descarregados uma vez para `~/.cache/dashd/logos` e não
  fazem parte do DashDeck. Os escuros (Apple, SpaceX) ficam claros para se verem no fundo escuro.
- Mostra a cotação da ação; a capitalização bolsista precisaria de uma chave de API.

### Rede
Rede do uConsole pelo NetworkManager, em três páginas (swipe):

- **Wi-Fi:** rede ligada, sinal e canal, se há Internet, IP, gateway e a VPN ligada. Botões **Procurar** (atualiza a lista de redes) e **Desligar Wi-Fi** (com confirmação; o uConsole fica sem rede) ou **Ligar Wi-Fi**.
- **Redes:** a rede ligada (a verde), depois as guardadas e as outras, por sinal. As guardadas fora de alcance também aparecem (por exemplo o hotspot do telemóvel). Tocar numa guardada ou numa aberta liga-se a ela; na ligada, desliga. Uma rede nova com palavra-passe tem de ser ligada uma vez no uConsole (o DashDeck não tem teclado); depois fica guardada.
- **VPN:** as ligações VPN e WireGuard do NetworkManager e o Tailscale (se estiver instalado). Um toque liga ou desliga, com confirmação.
- No menu, o box Rede mostra a rede e o sinal, e "· VPN" com uma VPN ligada.

### Partilhas
Liga e desliga as pastas do uConsole partilhadas pela rede Wi-Fi (Samba). A box mostra um ponto verde (ligadas) ou vermelho (desligadas) e quantos aparelhos estão ligados; a tela mostra o estado, o endereço (`\\UCONSOLE` e o IP) e o número de aparelhos. As pastas partilhadas nunca aparecem no ecrã.

- **Ligar:** arranca o Samba e fica a arrancar no boot.
- **Desligar** (com confirmação, que avisa se há aparelhos ligados): pára o Samba e deixa de arrancar no boot; quem estiver ligado perde o acesso.
- Só a rede de casa entra, sempre com utilizador e palavra-passe (ver [configuracao.md](configuracao.md#shares)).

### Som
Aberto pelo **Som** no dock: volume do uConsole (PipeWire) e brilho do ecrã do uConsole.

- Duas páginas (swipe), com três botões cada, para caberem no ecrã:
  - **Som:** **-** e **+** mudam o volume 5%; **Mudo** corta o som (o botão passa a **Som**). O **+** também tira o mudo.
  - **Ecrã:** **-** e **+** mudam um nível do brilho do ecrã do uConsole (0 a 9); **Máx** põe no máximo.
- O **Brilho** do dock continua a ser o do ecrã do DashDeck.

### Serviços
Os serviços do uConsole que interessam ao DashDeck, em boxes com o estado ("ativo · auto" quer dizer
que arranca sozinho no boot):

| Box | Serviço | Para quê |
|---|---|---|
| ADS-B, AIS | `readsb`, `ais-catcher` | Recetores de aviões e navios (grupo `sdr`) |
| tar1090 | `tar1090` | Mapa web do ADS-B (só trabalha com o readsb ligado) |
| meshtasticd, GPS mux, gpsd | `meshtasticd`, `meshdeck-gpsmux`, `gpsd` | Rádio LoRa e GPS |
| DashDeck, CamDeck | `dashd`, `camd` (do utilizador) | Este ecrã (só **Reiniciar**, com confirmação) e o servidor da câmara |
| SSH, VNC, Pi Connect | `ssh`, `wayvnc`, `rpi-connect` (do utilizador) | Acesso remoto |
| Modem 4G, Impressão | `ModemManager`, `cups` | Sistema |
| PostgreSQL, lighttpd | `postgresql`, `lighttpd` | Base de dados (Intercept) e servidor web (página do tar1090) |

- O detalhe mostra a descrição, o estado, se arranca no boot, uma nota, desde quando, o PID e a memória, com **Ligar**, **Parar** (com confirmação) e **Reiniciar**, e **Auto no boot** / **Sem arranque** (com confirmação) para escolher se o serviço arranca sozinho.
- Ficaram de fora o NetworkManager, o wpa_supplicant e outros essenciais (pará-los pelo ecrã cortava a rede), o `direwolf` (sem `/etc/direwolf.conf`, não arranca) e o `uconsole-4g-cm4` (é para o CM4).
- Os serviços do grupo **`sdr`** (readsb, AIS-catcher) são exclusivos, porque só há um RTL-SDR: ligar um para os outros. As telas ADS-B e AIS também ligam e desligam o seu serviço.

### Sistema
Duas páginas (swipe):
- **uConsole:** hostname, uptime, CPU e load, temperatura, RAM, espaço livre em `/`, bateria e o IP de cada interface. Os valores ficam amarelos ou vermelhos acima dos limites (CPU acima de 80%, temperatura acima de 65 °C e 75 °C, menos de 1 GB livre, bateria abaixo de 15%).
- **DashDeck:** versão do firmware, tamanho e orientação do ecrã e o cartão SD do ESP. **Vertical**/**Horizontal** troca a orientação e **Inverter** roda 180° (para o cabo do outro lado). Pede confirmação: o ESP reinicia em cerca de 5 s e volta à mesma tela. A escolha fica gravada no uConsole (`~/.config/dashd/state.json`) e passa à frente do `rotation` do `config.toml`.

### SNN (só no DashDeck³)

<p><img src="deck3/img/snn-rede.png" width="200" alt="SNN: rede"> <img src="deck3/img/snn-dados.png" width="200" alt="SNN: dados"></p>

Uma rede de neurónios de impulsos a correr no próprio cubo, organizada como um pequeno sistema nervoso. Cada neurónio é um ponto que brilha quando dispara. O disparo empurra os neurónios ligados, e cada impulso percorre a ligação na cor de quem disparou; entre zonas, o impulso é maior e mais lento, e vê-se a viajar. As ligações aprendem com STDP: se um neurónio dispara pouco antes de outro, a ligação entre os dois reforça; no caso contrário, enfraquece.

**Populações.** Os neurónios estão em quatro grupos, cada um na sua zona do ecrã e com a sua cor:

| População | Sensor | O que a faz disparar |
|---|---|---|
| **Audição** (azul, em cima à esquerda) | Microfone | Som acima do ruído de fundo; cada palma é uma rajada |
| **Tato** (rosa, em cima à direita) | Ecrã | O dedo no ecrã, enquanto lá estiver; tocar numa zona também estimula os neurónios dessa zona |
| **Equilíbrio** (âmbar, em baixo ao centro) | Acelerómetro | Rodar o cubo; uma batida dá uma rajada no lado batido (esquerdo ou direito da zona); agitar |
| **Internos** (violeta, ao centro) | Nenhum | Oscilam sozinhos e ligam os sentidos uns aos outros |

Os neurónios dos sentidos ficam calados até o seu sensor os estimular; só os internos oscilam sozinhos. Cada zona mostra o nome, a leitura do sensor (dB, toque, graus por segundo) e uma barra com o nível, e acende quando a população dispara.

**Associações.** Cada sentido liga-se aos internos e, fracamente, aos outros sentidos. Quando dois sentidos disparam juntos (por exemplo, bater palmas e bater no cubo ao mesmo tempo), as ligações entre eles reforçam-se: aparece uma faixa entre as duas zonas, mais grossa e brilhante quanto mais aprendeu, com a força ao meio. As associações que não são reforçadas desvanecem-se em alguns minutos.

A barra de rodapé tem três páginas:
- **Rede:** as zonas, as faixas das associações, os pontos, as ligações e os impulsos; no topo, a sincronia, os disparos por segundo e o ritmo aprendido; em baixo, uma dica que muda a cada 7 s.
- **Dados:**
  - matriz de pesos, com os neurónios agrupados por população (a cor de cada uma nas margens);
  - sincronia no último minuto (parâmetro de ordem de Kuramoto);
  - processamento medido: neurónios por população, sinapses, memória dos pesos, passos por segundo e CPU;
  - impulsos dos últimos 4 s, uma linha por neurónio, agrupados e identificados por população.
- **Ajustes:**
  - neurónios (16 a 120; mudar recomeça a rede; 20% para cada sentido e o resto internos);
  - acoplamento, reforço e enfraquecimento STDP;
  - constante de tempo, ruído e alcance;
  - **Potencial**, que mostra uma barra por neurónio a encher até ao disparo;
  - **Esquecer o aprendido**.

Quatro ou mais palmas em ritmo ensinam esse período aos internos. Agitar o cubo espalha cada população por igual na sua zona, baralha as fases e enfraquece um pouco as ligações. Os ajustes ficam no cubo e os pesos no cartão (`deck3/snn_pesos3.txt`, com a estrutura da rede), gravados ao fechar e a cada 5 minutos.


### Pomodoro (só no DashDeck³)
Box **Pomodoro** na tela inicial: 25 min de foco, 5 de pausa e, a cada 4 focos, uma pausa longa de 15 min, em pixel art. Tocar no ecrã inicia ou pausa; **Reiniciar** volta ao início da fase (tocado outra vez, recomeça o ciclo) e **Pular** passa à fase seguinte. Em cima, a fase, a hora e os focos de hoje; os tomates mostram os focos do ciclo. **✕** (canto de cima à esquerda) ou o botão BOOT fecham; a contagem continua com o ecrã fechado e, no fim de cada fase, o cubo toca e avisa. Também abre pondo o cubo em pé e girando-o 90° para a direita (aí o BOOT inicia ou pausa e voltar a pôr o cubo direito fecha); a contagem é a mesma.

### Jogos (só no DashDeck³)
Box **Jogos** na tela inicial, com quatro jogos em estilo de 16 bits que correm no próprio cubo. Em todos, a barra de baixo tem **✕** (fechar), **Novo** (outra partida) e, nos que usam a inclinação, **Nivelar**; à direita, o estado (tempo, pontos, recorde). Ao abrir, em **Novo** e em **Nivelar**, o cubo mede durante 0,3 s a posição em que está e essa passa a ser o "plano" (a inclinação conta a partir daí). Enquanto um jogo está aberto, rodar o cubo não abre o Pomodoro e as pancadas são só do jogo. Os recordes ficam guardados no cubo.

<p><img src="deck3/img/labirinto.png" width="200" alt="Labirinto"> <img src="deck3/img/foguete.png" width="200" alt="Foguete"> <img src="deck3/img/ritmo.png" width="200" alt="Ritmo"> <img src="deck3/img/pesca.png" width="200" alt="Pesca"></p>

- **Labirinto** (IMU): uma bola de metal que se guia inclinando o cubo por um labirinto de 20×20 casas, da placa verde até ao portal dourado. Cada labirinto é gerado ao acaso (sem ciclos; a chegada é a casa mais longe da partida pelo caminho). Paredes de pedra com luz e sombra, um "toc" ao bater (mais agudo quanto mais forte) e uma fanfarra ao chegar. O tempo começa quando a bola se mexe; ao chegar, a bola cai no portal, aparece o tempo (e "RECORDE") e 4 s depois começa outro. O melhor é jogar com o ecrã virado para cima, como um labirinto de mesa.
- **Foguete** (microfone e IMU): uma nave sobe por uma caverna sem fim. **Soprar ou fazer som** para o microfone liga o motor (mais som, mais força; **tocar no ecrã** também serve, para sítios barulhentos); inclinar o cubo desvia-a para os lados. O combustível gasta-se com o motor e reabastece-se nas latas verdes; a caverna estreita à medida que se sobe. Bater nas paredes, cair para fora do ecrã ou aterrar depressa demais faz explodir. Painel: combustível, altitude e o medidor do motor. Recorde de altitude.
- **Ritmo** (IMU e toque): notas descem em três pistas e cada uma pede um gesto quando chega à linha: **BATA ESQ** uma pancada com os dedos na face esquerda do cubo, **TOQUE** tocar no ecrã, **BATA DIR** uma pancada na face direita (as setas por baixo apontam para o lado). O IMU distingue o lado pela direção da pancada; bater em cima ou na frente não conta. A música (chiptune, 96 bpm, ~45 s) é gerada no cubo, com uma contagem de 4 tempos ao começar. **Perfeito** (±60 ms) e **Bom** (±150 ms), combo que multiplica os pontos, **Falhou** quebra o combo. No fim: pontos, percentagem de acertos e recorde.
- **Pesca** (IMU, microfone e toque): um lago com cais e cana. **Lançar:** um movimento rápido do cubo para a frente (a força define a distância). **Esperar:** a boia flutua e os peixes nadam por baixo; **assobiar** (ou fazer som) atrai-os. **Puxar:** quando um peixe morde, a boia afunda, soa e aparece "PUXE!": é preciso um movimento rápido para trás (ou inclinar o cubo para trás) em 1,3 s. **Enrolar:** **rodar o dedo no ecrã** enrola a linha; a barra de tensão não pode ficar no vermelho (a linha parte) nem muito tempo em baixo (o peixe solta-se); os peixes dão puxões. Seis espécies, da sardinha (comum) ao peixe-dourado lendário (raríssimo), com tamanho em cm e estrelas de raridade; "NOVO!" na primeira de cada espécie. A barra mostra o total de peixes e as espécies apanhadas.

### Rádio (só no DashDeck³)

<p><img src="deck3/img/radio.png" width="200" alt="Rádio"> <img src="deck3/img/radio-estacoes.png" width="200" alt="Rádio: estações"> <img src="deck3/img/radio-sinal.png" width="200" alt="Rádio: sinal"></p>

Rádio FM pelo RTL-SDR do uConsole, ouvido na coluna do cubo. Ao abrir a box, o dashd arranca o `radiod` (que arranca o servidor SDR `rtl_tcp`); ao fechar, pára-os e o SDR fica livre. Só funciona na rede de casa (pelo relay da Internet não há áudio).

A barra de rodapé tem **✕**, três páginas e **◀ ▶** (estação anterior e seguinte):

- **Rádio:** a frequência em grande (com **ST** quando a emissão é estéreo), o nome da estação e, por baixo, o texto do RDS (nome que a emissora envia, música a tocar) quando o sinal chega para o ler. A **régua de frequências** arrasta-se com o dedo para sintonizar à mão, em passos de 100 kHz; os quadradinhos coloridos são as estações. Por baixo, o espectro à volta da estação, o sinal, o SNR e o volume (**−**, **+** ou tocar na barra).
- **Estações:** as rádios de Lisboa e as estações fortes achadas no varrimento ("Desconhecida"), com barras de sinal. As que não se ouvem onde o uConsole está ficam a cinzento. Tocar sintoniza.
- **Sinal:** cascata do espectro, o varrimento da banda 87,5–108 MHz, e os dados técnicos (RDS, piloto estéreo, SNR, CPU do uConsole, áudio recebido e fila no cubo).

Bater no lado direito do cubo passa à estação seguinte, bater no lado esquerdo volta à anterior (bater no topo não faz nada); agitar escolhe uma ao acaso. No cabeçalho ficam o estado (a tocar, a varrer, SDR ocupado), a hora e a bateria do cubo. Na primeira abertura (e depois a cada 7 dias) o rádio varre a banda (uns 4 s) para saber quais se ouvem.

Se o SDR estiver em uso (ADS-B, AIS, Sondas ou outro programa), a página Rádio diz quem o tem: dois toques em **Libertar e ouvir** param-no, e ao fechar o Rádio o receptor volta a ligar-se. A última frequência e o varrimento ficam em `~/.config/dashd/radio.json`. O RDS precisa de sinal forte (com a antena pequena, só nas estações mais fortes).

### Tracker de satélites (só no DashDeck³)

<p><img src="deck3/img/tracker-lista.png" width="200" alt="Tracker: lista"> <img src="deck3/img/tracker-satelite.png" width="200" alt="Tracker: satélite"> <img src="deck3/img/tracker-mapa.png" width="200" alt="Tracker: mapa"></p>
<p><img src="deck3/img/tracker-ceu.png" width="200" alt="Tracker: céu"> <img src="deck3/img/tracker-espectro.png" width="200" alt="Tracker: espectro"> <img src="deck3/img/satelites.png" width="200" alt="Box Satélites"></p>

Dentro da box **Satélites**. Mostra que satélites passam no céu onde o uConsole está (posição do GPS; sem fix, a do nó Meshtastic, a do Relógio ou a última conhecida, guardada arredondada a 0,01°) e deixa ouvi-los pelo RTL-SDR, com o som na coluna do cubo. A box Satélites mostra a próxima passagem ("ISS em 12 min", "SO-50 no céu 34°").

Satélites, por esta ordem de atenção (a cor do nome diz o tipo):
- **Estações espaciais** (âmbar): ISS e Tiangong, com a voz da tripulação, o repetidor, o APRS e o SSTV.
- **Rádio amador** (verde): repetidores FM, transponders lineares (SSB/CW) e digipeaters.
- **CW** (azul): satélites com baliza ou telemetria em CW.

Páginas, por esta ordem (swipe para os lados):
- **Lista:** todos os satélites. Primeiro os que estão no céu (o que se põe mais cedo à frente): cartão verde com contorno, a etiqueta **NO CÉU**, a elevação de agora com a seta ↑ (a subir) ou ↓ (a descer), a hora a que se põe e quanto falta, a direção, e uma barra com a parte da passagem já decorrida. Depois as próximas passagens das próximas 24 h por ordem de início, e por fim os satélites sem passagens acima da elevação mínima nas 24 h (com —). Cada cartão tem a elevação máxima e a frequência principal; o satélite escolhido tem contorno azul. O primeiro card, **Atualizar dados**, descarrega de novo os dados (diz a idade; ficam a laranja com mais de 7 dias). O segundo, **Calibrar o SDR**, mede o erro do oscilador do RTL-SDR (ver abaixo). Tocar num satélite escolhe-o e abre o Céu. Sem escolha (ao abrir o Tracker), fica escolhido automaticamente o satélite no céu com mais tempo até se pôr; se nenhum estiver no céu, o que vai aparecer primeiro. A escolha feita na Lista mantém-se até sair do Tracker.
- **Céu:** o trajeto da passagem (atual ou próxima) no disco do céu, com setas do sentido, as horas a que **aparece** (verde, aro) e **se põe** (âmbar, ponto cheio) junto às pontas e o satélite no sítio de agora. Os outros satélites que estão no céu nesse momento aparecem como pontos cinzentos vazios, com a rota da passagem a cinzento e setas mais pequenas a indicar o sentido. O disco ocupa a largura toda, ao centro; por baixo (rolar para cima): as horas, os azimutes, o sentido (ex.: "de SO para NE"), a elevação máxima e a duração.
- **Espectro:** em cima, enquanto se ouve, a cascata à volta da frequência (a linha cinzenta é a nominal, a âmbar a que se ouve, já com o Doppler), o modo, o Doppler e o nível do canal. **−1k** e **+1k** deslocam a escuta (para percorrer a banda de um transponder), **−100** e **+100** afinam (CW e SSB) e **0** volta à frequência calculada; **Doppler** / **Freq. fixa**, **Vol −**, **Vol +** e **Parar** logo por baixo. O primeiro botão escolhe se a escuta segue o Doppler (a frequência corrigida ao longo da passagem) ou fica fixa na frequência relatada (útil para comparar, ou quando o satélite já corrige o Doppler). Na frequência fixa, um tracejado verde mostra onde o sinal deve aparecer (nominal + Doppler previsto). Cada receção nova começa a seguir o Doppler. A cascata está centrada na frequência nominal verdadeira, já corrigida com a calibração do SDR. Rolando para cima aparecem as **frequências** do satélite, uma por cartão: descida e modo, o que emite (voz, repetidor, transponder, baliza CW, APRS, SSTV, telemetria), a subida quando existe e o Doppler de agora. Tocar num cartão ouve essa frequência; tocar na que se está a ouvir pára.
- **Mapa:** o satélite, o trajeto (15 min para trás a cinzento, 45 min para a frente a amarelo, com setas do sentido de 5 em 5 min) e a **área de alcance** (de onde o satélite está acima do horizonte), com a minha posição ("Eu": verde se o satélite está visível). **−** e **+** mudam o zoom.
- **Satélite:** nome, tipo, NORAD, altitude, velocidade, onde está agora (azimute, elevação, distância) e a próxima passagem.

**Ouvir:** o dashd arranca o `satrxd.py` (com o seu próprio `rtl_sdr`; não usa nem mexe na box Rádio). O SDR fica numa frequência fixa e o Doppler é corrigido em software ao longo de toda a passagem, calculado na frequência que se está a ouvir (com o desvio manual; a curva é recalculada a cada minuto e quando se muda de frequência ou de desvio). O cubo guarda 600 ms de áudio em fila, para aguentar os atrasos do Wi-Fi, por isso o som não tem cortes. Modos: FM estreita (voz, APRS, SSTV), USB/LSB (transponders) e CW (tom de 700 Hz); a telemetria digital ouve-se em USB. Se o SDR estiver em uso por outro receptor, o cartão pede confirmação e pára-o. A receção pára ao sair do Tracker ou 2 min depois de o satélite se pôr. Só na rede de casa (pelo relay não há áudio). Com a antena pequena do uConsole, só as passagens altas se ouvem bem.

**Calibrar o SDR:** o oscilador do RTL-SDR tem um erro de alguns ppm (a 437 MHz, cada ppm são ~0,44 kHz), que em CW e SSB pode tirar o sinal do canal. A calibração mede 7 estações FM fortes de Lisboa (uns 35 s, com o SDR livre) e guarda a mediana em `~/.config/dashd/sattrack.json`; o card mostra o valor e a dispersão entre estações. O `satrxd` corrige esse erro no mesmo oscilador numérico do Doppler. As estações FM também têm pequenos desvios próprios, por isso fica um resto de ±1–2 ppm: em CW/SSB, afine com **±100**. Convém calibrar com o RTL-SDR já quente.

**Dados:** os elementos orbitais (TLE) vêm do CelesTrak (grupos "stations" e "amateur"; os que faltam, do SatNOGS) e os transmissores da base do SatNOGS, juntos em `~/.config/dashd/sats.json`. Descarregam-se na primeira abertura e com **Atualizar dados**; convém atualizar a cada poucos dias (os TLE envelhecem). Só saem do uConsole esses pedidos; a posição não sai. As passagens calculam-se no uConsole (SGP4), de 10 em 10 min ou quando a posição muda.
