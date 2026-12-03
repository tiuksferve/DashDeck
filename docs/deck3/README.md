# DashDeck³

Um painel portátil para o ClockworkPi uConsole, numa
**Waveshare ESP32-S3-Touch-AMOLED-2.16** (cubo com ecrã AMOLED 480×480 tátil, bateria, altifalante,
dois microfones, IMU e três botões), ligado **por Wi-Fi** em vez de USB.

<table>
<tr>
<td><img src="img/home.png" width="220" alt="Tela inicial"></td>
<td><img src="img/radio.png" width="220" alt="Rádio FM"></td>
<td><img src="img/tracker-ceu.png" width="220" alt="Tracker: passagem no céu"></td>
</tr>
<tr>
<td align="center"><sub>Tela inicial (boxes com texto a rolar)</sub></td>
<td align="center"><sub>Rádio FM com RDS</sub></td>
<td align="center"><sub>Tracker: passagem no céu</sub></td>
</tr>
</table>

![Arranque, menu inicial e aviso](preview.png)

*(capturas do ecrã do cubo: arranque em pixel art de 8 bits, menu inicial e aviso)*

```
 uConsole                                            DashDeck³ (ESP32-S3, LVGL 9)
 ┌───────────────────────────────┐   WebSocket     ┌─────────────────────────────────┐
 │ deckd (Python, systemd user)  │ ◀════ Wi-Fi ═══▶│ só desenha telas genéricas      │
 │  config.toml → menus, ações   │   JSON + token  │ boxes com ícones · pixel art    │
 │  providers → dados ao vivo    │                 │ toque · botões · IMU · som · mic│
 │  avahi: _deck3._tcp (mDNS)    │ ◀─ USB (reserva │ bateria (AXP2101) · OTA         │
 └───────────────────────────────┘    e configurar)└─────────────────────────────────┘
```

Como no DashDeck, o aparelho **não guarda lógica**: menus, dados e ações vivem no `deckd`. O
protocolo é o mesmo (com extensões), para os módulos do DashDeck se portarem quase sem mudanças.

## Estado

A funcionar no cubo desde 26/11/2026 (firmware 0.20.1). Os módulos do DashDeck correm nos dois ecrãs ao mesmo tempo;
estes são só do cubo:

| Parte | O que faz |
|---|---|
| Base | Ecrã 480×480 com boxes de ícones e texto a rolar, toque, swipe, três botões, IMU (bater, agitar, rodar), som e microfones, bateria (AXP2101), cartão SD, OTA pelo Wi-Fi, relay pela Internet fora de casa |
| Pixel art | Arranque, avisos animados, "Sobre", Pomodoro, ecrã fora de casa |
| Relógio | Faces paisagem (lago), aurora boreal, cubo (letreiro LED), temporizador e alarme guardados no cubo |
| Rádio | FM pelo RTL-SDR do uConsole, som na coluna do cubo, RDS, régua de frequências, cascata |
| Tracker de satélites | Dentro da box Satélites: passagens, frequências, mapa com área de alcance, céu com o trajeto e o sentido, e escuta com o Doppler corrigido |
| SNN | Rede neuronal de impulsos no cubo: audição, tato e equilíbrio, com aprendizagem por associação |
| Varanda | O cão Romeu na varanda, com o tempo e os aviões, navios e sondas recebidos |

<table>
<tr>
<td><img src="img/radio-estacoes.png" width="180" alt="Rádio: estações"></td>
<td><img src="img/radio-sinal.png" width="180" alt="Rádio: sinal"></td>
<td><img src="img/satelites.png" width="180" alt="Box Satélites"></td>
<td><img src="img/tracker-lista.png" width="180" alt="Tracker: lista"></td>
</tr>
<tr>
<td><img src="img/tracker-satelite.png" width="180" alt="Tracker: satélite"></td>
<td><img src="img/tracker-mapa.png" width="180" alt="Tracker: mapa"></td>
<td><img src="img/tracker-espectro.png" width="180" alt="Tracker: espectro"></td>
<td><img src="img/snn-rede.png" width="180" alt="SNN: rede"></td>
</tr>
<tr>
<td><img src="img/snn-dados.png" width="180" alt="SNN: dados"></td>
<td><img src="img/varanda.png" width="180" alt="Varanda"></td>
<td><img src="img/relogio-paisagem.png" width="180" alt="Relógio: paisagem"></td>
<td><img src="img/relogio-aurora.png" width="180" alt="Relógio: aurora"></td>
</tr>
<tr>
<td><img src="img/relogio-cubo.png" width="180" alt="Relógio: cubo"></td>
<td><img src="img/relogio-temporizador.png" width="180" alt="Relógio: temporizador e alarme"></td>
<td><img src="img/aio.png" width="180" alt="AIO"></td>
<td></td>
</tr>
</table>

Como se usa cada um: [docs/uso.md](../uso.md).

## Arranque rápido

```bash
firmware/deck3-s3/flash.sh                  # compila e grava pela USB (a 1.ª vez)
setup/install.sh                            # dashd + mDNS + udev (pergunta que aparelhos há)
setup/deck3/provision.py --current          # Wi-Fi e token pela USB
firmware/deck3-s3/flash.sh ota              # depois: compila e atualiza pelo Wi-Fi
host/deckctl.py shot captura.png            # captura do ecrã do cubo
host/fakedeck.py                            # testar o dashd sem a placa
setup/deck3/cubo-flash.sh backup            # cópia completa: flash e cartão SD (para testar outros firmwares)
setup/deck3/cubo-flash.sh restore           # repõe a cópia mais recente
```

## Documentação

| Documento | Conteúdo |
|---|---|
| [instalacao.md](instalacao.md) | O que já está instalado, o dia 1 com a placa, verificação do hardware, comandos |
| [protocolo.md](protocolo.md) | Transportes, descoberta, mensagens e templates |
| [arquitetura.md](arquitetura.md) | Firmware, hardware e daemon |
| [sugestoes.md](sugestoes.md) | Upgrades dos módulos do DashDeck e funções novas |
| [../uso.md](../uso.md) | Como se usa cada módulo (os do cubo têm "só no DashDeck³") |
| [../configuracao.md](../configuracao.md) | Referência do `host/config.toml`, incluindo `[deckd]` |

## Licença
MIT. O host é o mesmo do DashDeck (`host/dashd.py`, `host/providers.py` e módulos de apoio), que serve os dois ecrãs. Montserrat: SIL Open Font License (`firmware/tools/fonts/OFL.txt`). BSP e componentes: os da Waveshare e da Espressif (Apache-2.0/MIT).
