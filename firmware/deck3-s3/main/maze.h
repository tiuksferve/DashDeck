#pragma once
// Jogos › Labirinto: uma bola que se guia inclinando o cubo (IMU) por um labirinto de 20x20 casas gerado ao acaso
// (backtracker em profundidade; a chegada é a casa mais longe da partida). Estilo de jogo de 16 bits: chão em
// ladrilhos, paredes de pedra com luz e sombra, bola de metal com reflexo, portal de chegada animado.
// O fundo (labirinto) desenha-se uma vez; cada quadro copia-o e desenha a chegada, a sombra e a bola.
// Chamar com o trinco do anim.c (a física corre no temporizador do LVGL, o desenho na tarefa dos quadros).
#include <stdbool.h>
#include <stdint.h>

#define MAZE_W 480
#define MAZE_H 424          // área do desenho (por cima da barra de rodapé)
#define MAZE_N 20           // casas por lado

enum { MAZE_EV_BUMP = 1, MAZE_EV_WIN = 2 };

// novo labirinto; ax, ay: aceleração de agora (m/s², eixos do IMU) = "nível" (a posição em que se segura o cubo)
void maze_new(uint32_t seed, float ax, float ay);
void maze_level(float ax, float ay);                 // a posição atual passa a ser o nível
// avança a física dt segundos com a aceleração do IMU; devolve MAZE_EV_* e, em *bump, a força da pancada (px/s)
int maze_step(float dt, float ax, float ay, float *bump);
void maze_draw(uint16_t *buf, float t);              // buf MAZE_W x MAZE_H, RGB565
float maze_time(void);                                // segundos desde que a bola se mexeu (parado ao chegar)
bool maze_won(void);
float maze_won_age(void);                             // segundos desde que chegou (-1 se ainda não)
int maze_best_cs(void);                               // melhor tempo (centésimos; 0 = nenhum), guardado na NVS
bool maze_record(void);                               // a última chegada foi recorde
void maze_debug(float *o);                            // ax0, ay0, bx, by, vx, vy
