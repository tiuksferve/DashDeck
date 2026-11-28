#pragma once
// Relay pela Internet (fora de casa): o cubo e o dashd ligam-se os dois, para fora, a um broker MQTT com TLS
// (ex.: EMQX Cloud) e trocam as mesmas mensagens JSON, cifradas de ponta a ponta. O broker só vê dados cifrados.
//
// Tópicos: dashdeck/<id>/u (cubo → dashd) e dashdeck/<id>/d (dashd → cubo). Mensagens binárias:
//   'H' Nc[16]                         cubo: começa a sessão (Nc aleatório)
//   'S' Nh[16] mac[32]                 dashd: mac = HMAC-SHA256(K, "S" Nc Nh) (prova que conhece o token)
//   'D' ctr[8] cifrado tag[16]         as duas pontas: AES-256-GCM com Ks, nonce = dir[4] ctr[8]
//                                      (dir 1 = dashd→cubo, 2 = cubo→dashd); ctr sempre a subir (sem repetições)
//   'R'                                dashd: não conhece a sessão (reiniciou); o cubo recomeça com 'H'
// K = SHA-256("dashdeck-relay-v1" token); Ks = HMAC-SHA256(K, "K" Nc Nh): cada sessão tem a sua chave, por isso
// mensagens gravadas de uma sessão antiga não servem noutra. O conteúdo cifrado pode ter várias mensagens JSON
// separadas por '\n' (o cubo junta as rajadas: os brokers gratuitos limitam as mensagens por segundo).
// Credenciais do broker: NVS ("rl_*"), enviadas pelo dashd pela USB ou pela rede de casa ({"t":"relay",...}).
#include <stdbool.h>
#include <stddef.h>

#include "cJSON.h"
#include "link.h"

void relay_init(void);
bool relay_configured(void);   // há broker e credenciais
bool relay_enabled(void);      // interruptor da Config (ligado por omissão)
bool relay_usable(void);       // configurado e ligado
bool relay_forced(void);       // testes: usar o relay mesmo em casa
const char *relay_host(void);  // broker configurado ("" sem relay), para o hello
// Liga ao broker e faz a sessão com o dashd (bloqueia até timeout_ms). true = pronto a enviar e receber.
bool relay_connect(const char *dev_id, const char *token, int timeout_ms);
void relay_stop(void);
bool relay_up(void);
int relay_send(const char *data, size_t len);   // 0 = enviado
// {"t":"relay","host","port","user","pass"} guarda (só pela USB ou pela rede de casa); {"force":bool} e
// {"enabled":bool} (também pelo relay);
// {"t":"relay?"} responde o estado (sem a palavra-passe). true = tratada aqui.
bool relay_handle_cfg(const cJSON *msg, link_via_t via, bool via_relay);
// Chamada pelo relay quando a ligação cai (o net.c volta a procurar)
void net_relay_down(void);
