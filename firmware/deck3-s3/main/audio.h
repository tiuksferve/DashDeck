#pragma once
// Som: altifalante (ES8311 + amplificador no GPIO46) e os dois microfones (ES7210), por I2S a 16 kHz.
//  {"t":"beep","f":880,"ms":120,"vol":60}           tom simples
//  {"t":"tones","seq":[[880,90],[0,40],[1320,120]]}  sequência (f=0 é pausa): avisos e alarmes
//  {"t":"vol","v":0..100}  ou {"t":"vol","d":±5}       volume do altifalante (absoluto ou relativo)
//  {"t":"stream","on":true}                          áudio contínuo em quadros binários "A" (Tracker)
//  {"t":"mic","hz":10}  (0 = parar)                   envia {"t":"mic","db":-35.2,"peak":-20.1}
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "cJSON.h"

void audio_init(void);
bool audio_handle(const cJSON *msg);   // true se a mensagem era de som
void audio_tone(int freq, int ms, int vol);
int audio_get_vol(void);
void audio_set_vol(int v);                  // 0..100, guardado na NVS
// Áudio em contínuo (box Rádio e Tracker): PCM 16 bits mono a 16 kHz, pelo WebSocket em quadros binários "A" + PCM.
void audio_stream(bool on);
void audio_stream_push(const uint8_t *pcm, size_t len);
int audio_stream_ms(void);                  // áudio na fila (ms)
uint32_t audio_stream_bytes(void);          // bytes recebidos desde a última chamada
uint32_t audio_stream_under(void);          // falhas (fila vazia a meio) desde que ligou
void audio_mic_local(bool on);             // ler o microfone só para o cubo (varanda), sem enviar ao host
float audio_mic_db(void);                  // último nível (dBFS); -120 sem leitura
float audio_mic_peak_db(void);             // pico mais alto desde a última chamada (dBFS; palmas)
