#pragma once
// Box Rádio: FM pelo RTL-SDR do uConsole (host/radiod.py), áudio na coluna do cubo (audio_stream). Este módulo guarda
// o estado que o dashd manda ({"t":"radio",...}) e desenha as páginas: 0 Rádio (frequência, nome e texto do RDS,
// régua de frequências que se arrasta, espectro, sinal e volume), 1 Estações (as de Lisboa e as achadas no
// varrimento) e 2 Sinal (cascata do espectro, varrimento da banda, dados técnicos). Chamar com o trinco do anim.c.
#include <stdbool.h>
#include <stdint.h>

#include "cJSON.h"

#define RADIO_W 480
#define RADIO_H 424          // área do desenho (por cima da barra de rodapé)

// zonas de toque da página Rádio (coordenadas do desenho)
#define RADIO_DIAL_Y0 200
#define RADIO_DIAL_Y1 290
#define RADIO_VOL_Y0 376
#define RADIO_LIST_ROW 50

void radio_reset(void);
void radio_apply(const cJSON *msg);                  // dados do dashd
void radio_draw(uint16_t *buf, int page, float now);
// sintonia local (antes de o dashd responder): a régua mexe-se logo
int radio_target(void);                              // frequência escolhida, em décimas de MHz (ex.: 974)
void radio_set_target(int f10);
void radio_dragging(bool on);
int radio_seek(int dir);                             // próxima/anterior estação; devolve a frequência (décimas)
int radio_random(void);
int radio_list_at(int y, float scroll);              // página Estações: frequência da linha em y (-1 nenhuma)
int radio_list_count(void);
void radio_list_scroll(float s);
bool radio_busy(void);                               // SDR ocupado por outro serviço
void radio_free_armed(bool on);                      // "toque de novo para confirmar"
