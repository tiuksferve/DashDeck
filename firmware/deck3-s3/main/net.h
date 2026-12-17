#pragma once
// Wi-Fi e ligação ao deckd.
//  - Até 8 redes guardadas na NVS; liga-se à conhecida com melhor sinal (casa, hotspot do uConsole, ...).
//  - Encontra o deckd por esta ordem: endereço fixo (se configurado) → mDNS "_deck3._tcp" →
//    último endereço que funcionou → gateway da rede (o uConsole em modo hotspot) na porta 8765.
//  - WebSocket ws://host:porta/deck?id=<mac>&token=<token>; o deckd recusa tokens errados.
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "cJSON.h"
#include "link.h"

#define DECK3_WS_PORT 8765

typedef enum {
    NET_NO_CREDS,        // nenhuma rede guardada: configurar pela USB (setup/provision.py)
    NET_SCANNING,
    NET_CONNECTING,
    NET_DISCOVERING,     // com IP, à procura do deckd
    NET_HOST_CONNECTING,
    NET_ONLINE,          // WebSocket ligado
} net_state_t;

typedef struct {
    net_state_t state;
    char ssid[33];
    char ip[16];
    char host[64];       // ip:porta do deckd (ou o que está a tentar)
    int rssi;            // dBm, 0 se desligado
    int nets;            // redes guardadas
} net_info_t;

void net_init(void);
void net_power_save(bool on);   // poupança do Wi-Fi (ligada com o ecrã apagado)
void net_get_info(net_info_t *out);
const char *net_state_text(net_state_t s);

bool net_ws_connected(void);   // ligado ao deckd (WebSocket em casa ou o relay pela Internet)
bool net_via_relay(void);      // a ligação atual é pelo relay
int net_ws_send(const char *data, size_t len);   // 0 = enviado

// Mensagens de configuração ("wifi", "wifi?", "host", "token", "cfg?"). true = tratada aqui.
// "token" e "host" só são aceites pela USB.
bool net_handle_cfg(const cJSON *msg, link_via_t via);

// Wi-Fi no próprio cubo (ecrã "Redes Wi-Fi", sem o uConsole)
typedef struct {
    char ssid[33];
    int8_t rssi;
    bool lock;    // pede palavra-passe
    bool saved;   // já guardada no cubo
} net_ap_t;
int net_scan_get(net_ap_t *out, int max, uint32_t *age_ms);   // última procura (da melhor para a pior); age_ms desde ela
void net_scan_request(void);                                  // procura já (o resultado chega a net_scan_get)
bool net_wifi_add(const char *ssid, const char *pass);        // guarda e tenta ligar (se não estiver ligado ao deckd)
void net_wifi_forget(const char *ssid);

// Identificador do aparelho (MAC em hex), também no hello.
const char *net_device_id(void);
