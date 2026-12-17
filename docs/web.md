# DashDeck na web

O `dashd` serve também uma página web com as funções do DashDeck³, para abrir num computador, tablet ou
telemóvel da rede de casa. Não é preciso instalar nada: o mesmo serviço que fala com o cubo desenha as
mesmas telas no navegador.

## Abrir

1. No uConsole, o endereço aparece no registo do serviço ao arrancar:
   `journalctl --user -u dashd | grep web` (algo como `http://192.168.1.120:8765/web/`).
2. Abra esse endereço no navegador. Na primeira vez pede o **token**, que está no ficheiro
   `~/.config/dashd/web-token` do uConsole (criado no primeiro arranque, só legível pelo utilizador).
3. Depois de entrar, o navegador guarda um cookie durante um ano e não volta a pedir o token.

No telemóvel, "Adicionar ao ecrã principal" (Android) ou "Adicionar ao ecrã de início" (iPhone) cria um atalho
com o ícone do DashDeck.

Também se pode entrar com `http://<ip>:8765/web/?token=<token>` (útil para um marcador). O token sai logo
do endereço: a página redireciona e fica só o cookie.

Para trocar o token (por exemplo, depois de o mostrar a alguém), apague o ficheiro e reinicie o serviço:
gera-se outro e todos os navegadores voltam a pedi-lo. Também pode escrever no ficheiro um token à sua
escolha, com pelo menos 8 caracteres (mais curto, o serviço troca-o por um gerado), e reiniciar o serviço.

## Segurança

- Só responde a endereços privados da rede local (192.168.x, 10.x, 172.16–31.x, link-local e o próprio
  uConsole). Os outros recebem 403, mesmo com o token; a Tailscale (100.x) também fica de fora.
- É HTTP simples, sem HTTPS: pensado para a rede de casa, não para expor na Internet.
- O cookie é `HttpOnly` e `SameSite=Strict`.

## Uma sessão partilhada

Há uma só sessão web. Se abrir a página noutro separador ou aparelho, a anterior mostra "O DashDeck Web foi
aberto noutro separador ou aparelho" e o botão **Usar aqui**, que a retoma (e passa a ser a outra a sair). A sessão web é independente da do cubo e da do
DashDeck: cada uma tem a sua tela, mas partilham os mesmos providers (o SDR, por exemplo, só se liberta
quando nenhum dos ecrãs o está a usar).

## O que tem

A tela inicial tem as mesmas boxes do cubo, pela mesma ordem, com os ícones, resumos e selos. Lá dentro,
as telas são as do DashDeck³: listas, painéis, mapas (arrastar, roda do rato ou botões para o zoom), o céu
do GPS e do Tracker, a cascata do Tracker, gráficos das Stocks, botões, deslizadores e campos de texto.

O formato adapta-se à janela: no computador as boxes ficam em grelha larga e os mapas usam a área toda; no
telemóvel ficam em três colunas e os painéis passam para baixo do mapa. Ao redimensionar, o `dashd` volta a
desenhar os mapas no novo tamanho.

Navegação:

| Ação | Rato e teclado | Toque |
|---|---|---|
| Abrir | clique | toque |
| Página seguinte e anterior | setas ← →, ou os botões em baixo | deslizar para os lados |
| Voltar | Esc, Backspace ou ‹ no cabeçalho | ‹ no cabeçalho |
| Início | ⌂ no cabeçalho | ⌂ no cabeçalho |

## Som

O som do Tracker (Ouvir) e do Rádio toca no navegador, com uma fila de 0,3 a 0,8 s para aguentar o Wi-Fi.
Os navegadores só deixam tocar depois de um toque na página: o toque em Ouvir ou na box Rádio já chega. Se o
som chegar antes, o 🔊 do cabeçalho pisca; um toque nele liga o som. Enquanto há som, o 🔊 silencia e volta a
ligar (fica guardado no navegador).

O som vai para o ecrã que tocou em Ouvir: com o cubo e a web no Tracker ao mesmo tempo, não salta de um para o
outro. Se o separador fechar, a receção pára sozinha ao fim de 15 s.

## Animações em pixel art

Os avisos (mensagem, alarme, emergência), as faces do Relógio, o Pomodoro e o Rádio são desenhados pelo mesmo
código C do firmware do cubo (`anim.c` e `radio.c`), compilado para WebAssembly (`host/web/deck.wasm`). Ficam
num quadro de 480×480 ampliado para caber na janela, como no ecrã do cubo.

- **Relógio:** as 4 faces do cubo (paisagem com lago, aurora boreal, cubo com letreiro LED, temporizador e
  alarme). Deslizar para os lados, ou as setas, troca a face; um toque fora dos botões volta (menos na face do
  temporizador). O **temporizador e o alarme são do navegador**, independentes dos do cubo: ficam guardados no
  navegador e só tocam com a página aberta.
- **Pomodoro:** 25 min de foco, 5 de pausa e, a cada 4 focos, 15 de pausa longa, como no cubo, mas
  **independente** dele (guardado no navegador). A contagem continua com o Pomodoro fechado, enquanto a página
  estiver aberta; no fim de cada fase toca e avisa. ✕ ou Esc fecha; a barra de espaços começa e pausa.
- **Rádio:** as páginas Rádio, Estações e Sinal do cubo. Arrastar a régua sintoniza, ⏮ ⏭ (ou as setas)
  saltam de estação, a roda do rato rola as Estações e os botões − e + mudam o volume do navegador. O SDR é um
  só: se o cubo e a web abrirem o Rádio, fica com o último e o outro fecha-o com um aviso.

Sem o `deck.wasm` (ou num navegador sem WebAssembly), os avisos aparecem só com texto e o Relógio mostra a hora
e a data.

## O que não tem

- **Jogos, SNN e Varanda:** ficam só no cubo (usam o microfone e a IMU).
- **Config:** a configuração do cubo fica no cubo.
- **Bater no cubo** para mudar de estação e as outras funções da IMU e do microfone.

## Configuração

Secção `[web]` do `host/config.toml`:

| Chave | Padrão | Descrição |
|---|---|---|
| `enabled` | `false` | `true` liga a página (o `config.toml` do repositório já a traz ligada) |
| `exclude` | `["jogos", "snn", "varanda", "config"]` | Ids das boxes que não aparecem na web |
| `refresh` | `2.0` | Segundos entre atualizações das telas abertas |

A página é servida pela mesma porta do cubo (`[deckd] port`, 8765 por padrão).

## Como funciona

A página (`host/web/`: `index.html`, `style.css`, `app.js`, `audio.js`, `scenes.js` e `deck.wasm`) liga-se por WebSocket a `/web/ws` e recebe as
mesmas mensagens JSON que o cubo (`screen`, `update`, `toast`, `bg`, `jpg`...; ver
[deck3/protocolo.md](deck3/protocolo.md)). No `hello`, envia a largura e a altura da janela, e o `dashd`
desenha mapas e imagens nesse tamanho. Os ícones vêm de `/web/icon/<id>.png`. O código do servidor está em
`host/web.py` e a sessão em `host/deck.py` (`handle_web`).

O som chega nos mesmos quadros binários que o cubo toca (`A` + PCM de 16 bits, mono, 16 kHz) e vai para o Web
Audio (`audio.js`). As cenas em pixel art estão em `scenes.js`: chama as funções `dd_*` do `deck.wasm`, que
desenham num quadro e o devolvem em RGBA para um canvas.

## Compilar o `deck.wasm`

O `deck.wasm` está no repositório. Só é preciso compilá-lo de novo depois de mudar o `anim.c`, o `radio.c` ou a
cola `firmware/deck3-s3/wasm/web.c`:

```sh
sudo apt install --no-install-recommends clang lld wasi-libc libclang-rt-dev-wasm32
firmware/deck3-s3/wasm/build.sh
```

O script usa o cJSON do ESP-IDF (`IDF_PATH`, por omissão `~/esp/esp-idf`). Os cabeçalhos em `wasm/stubs/`
trocam o que é do ESP (PSRAM, FreeRTOS, base64 do mbedTLS) por equivalentes simples: na página corre tudo numa
só thread.

## Testes

```sh
/usr/bin/python3 -m pytest host/tests
```

Testam a rede local, o token, o cookie, as rotas e os ficheiros da página (sem o `dashd` nem rede).
