#pragma once
// Jogos do DashDeck³ (box Jogos): cada jogo é um módulo com start/step/draw/status; o ui.c dá-lhes o ecrã inteiro
// (480x424 por cima da barra ✕ · Novo · Nivelar · estado), a física a cada 15 ms e as entradas abaixo.
// step e draw correm com o trinco do anim.c (o desenho é na tarefa dos quadros, noutro núcleo).
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define GAME_W 480
#define GAME_H 424

typedef struct {
    float dt;                      // segundos desde o passo anterior
    float tx, ty;                  // inclinação a partir do nível (m/s²), eixos do ecrã: x para a direita, y para baixo
    float ax, ay, az;              // aceleração filtrada (m/s², eixos do IMU: +x direita, +y cima, +z para fora)
    float gx, gy, gz;              // giroscópio (°/s)
    float mic_db, mic_peak;        // nível do microfone e pico desde o passo anterior (dBFS; só com mic = true)
    float mic_base;                // ruído de fundo do microfone (segue os mínimos)
    int knock;                     // batida neste passo: 1 topo/frente, 3 lado esquerdo, 4 lado direito, 2 agitar
    bool touch, pressed, released; // dedo no ecrã / acabou de tocar / acabou de largar
    int x, y;                      // posição do dedo (coordenadas do jogo)
} game_in_t;

typedef struct {
    const char *id, *name;
    bool level;                    // mostra "Nivelar" (usa a inclinação)
    bool mic;                      // liga o microfone enquanto está aberto
    void (*start)(uint32_t seed);
    void (*step)(const game_in_t *in);
    void (*draw)(uint16_t *buf, float t);
    void (*status)(char *o, size_t n);   // texto da barra (tempo, pontos, recorde)
} game_t;

extern const game_t GAME_MAZE, GAME_ROCKET, GAME_RHYTHM, GAME_FISH;
