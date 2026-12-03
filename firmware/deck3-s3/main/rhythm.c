// Jogos › Ritmo: notas descem em três pistas e cada uma pede um gesto quando chega à linha: batida (pancada com os
// dedos) na face esquerda do cubo, toque no ecrã, batida na face direita. O IMU distingue o lado pela aceleração da
// pancada no eixo x (eventos 3 e 4). Música em chiptune gerada no cubo (melodia nos contratempos, notas nos tempos).
// Perfeito / Bom / Falhou, combo, pontos e recorde na NVS.
#include <math.h>
#include <stdio.h>
#include <string.h>

#include "audio.h"
#include "gfx.h"
#include "store.h"

#define LANES 3
#define LW (GW / LANES)          // largura de cada pista (160)
#define HITY 344
#define SPD 230.0f              // px/s
#define BPM 96.0f
#define BEAT (60.0f / BPM)
#define LEAD 4                  // tempos de contagem antes da primeira nota
#define NBEATS 72               // duração (tempos)
#define MAXN 160
#define WIN_OK 0.15f
#define WIN_PERF 0.06f

static const uint32_t LCOL[LANES] = {0x5EC8FF, 0x7CE0A0, 0xFFB24A};
static const char *const LNAME[LANES] = {"BATA ESQ", "TOQUE", "BATA DIR"};

static struct {
    uint32_t rng;
    float t;                       // tempo da música (s; negativo na contagem)
    struct { float tn; uint8_t lane, done; } n[MAXN];   // done: 0 por fazer, 1 acertou, 2 falhou
    int nn;
    int score, combo, maxcombo, perf, good, miss, best;
    bool over, record;
    float flash[LANES];            // brilho do recetor
    float judge_t; int judge;      // 0 falhou, 1 bom, 2 perfeito
    int next_tone;                 // próximo meio-tempo da melodia
    int next_count;                // próximo bip da contagem (tempos negativos)
} G;

static uint32_t rnd(void)
{
    G.rng ^= G.rng << 13;
    G.rng ^= G.rng >> 17;
    G.rng ^= G.rng << 5;
    return G.rng;
}

static void rt_start(uint32_t seed)
{
    memset(&G, 0, sizeof(G));
    G.rng = seed ? seed : 0xACE1;
    G.t = -LEAD * BEAT;
    G.next_count = -LEAD;
    G.best = store_get("rt_best", 0);
    // partitura: uma nota por tempo (às vezes nenhuma); na segunda metade, toques também no meio-tempo
    int last_lane = -1;
    for (int b = 0; b < NBEATS - 4 && G.nn < MAXN; b++) {
        float dens = 0.55f + 0.4f * b / NBEATS;
        if ((rnd() % 100) < dens * 100) {
            int lane = rnd() % LANES;
            if (lane == last_lane && lane != 1 && (rnd() & 1)) lane = 1;   // batidas seguidas no mesmo lado: menos
            G.n[G.nn].tn = b * BEAT;
            G.n[G.nn].lane = (uint8_t)lane;
            G.nn++;
            last_lane = lane;
        }
        if (b > NBEATS / 2 && (rnd() % 100) < 30 && G.nn < MAXN) {   // toque no contratempo
            G.n[G.nn].tn = (b + 0.5f) * BEAT;
            G.n[G.nn].lane = 1;
            G.nn++;
        }
    }
}

// melodia (C - Am - F - G, um acorde por compasso de 4 tempos), um arpejo nos contratempos
static int melody(int half)
{
    static const int16_t CH[4][3] = {{523, 659, 784}, {440, 523, 659}, {349, 440, 523}, {392, 494, 587}};
    int beat = half / 2, bar = (beat / 4) % 4;
    return CH[bar][(beat + bar) % 3] * ((beat % 8) >= 6 ? 2 : 1);
}

static void judge(int lane, float te)
{
    int bi = -1;
    float bd = 1e9f;
    for (int i = 0; i < G.nn; i++) {
        if (G.n[i].done || G.n[i].lane != lane) continue;
        float d = fabsf(G.n[i].tn - te);
        if (d < bd) { bd = d; bi = i; }
    }
    G.flash[lane] = 1;
    if (bi < 0 || bd > WIN_OK) {   // gesto sem nota: quebra o combo
        G.combo = 0;
        return;
    }
    G.n[bi].done = 1;
    bool perf = bd <= WIN_PERF;
    G.combo++;
    if (G.combo > G.maxcombo) G.maxcombo = G.combo;
    G.score += (perf ? 300 : 100) * (10 + (G.combo > 50 ? 50 : G.combo)) / 10;
    if (perf) G.perf++; else G.good++;
    G.judge = perf ? 2 : 1;
    G.judge_t = G.t;
}

static void rt_step(const game_in_t *in)
{
    float dt = in->dt > 0.05f ? 0.05f : in->dt;
    for (int i = 0; i < LANES; i++) G.flash[i] = fmaxf(0, G.flash[i] - dt * 4);
    if (G.over) return;
    G.t += dt;
    // contagem: um bip por tempo antes de começar
    while (G.next_count < 0 && G.next_count * BEAT <= G.t) {
        audio_tone(G.next_count == -1 ? 1320 : 990, 50, 0);
        G.next_count++;
    }
    // melodia nos contratempos
    float half_t = BEAT / 2;
    while (G.next_tone * half_t <= G.t + 0.01f) {
        int h = G.next_tone++;
        if (h < 0) continue;
        if ((h & 1) && h / 2 < NBEATS) {
            audio_tone(melody(h), 120, 0);
        }
    }
    if (G.next_tone < 0) G.next_tone = 0;
    // gestos (com a latência de cada sensor descontada)
    if (in->knock == 3) judge(0, G.t - 0.03f);   // pancada na face esquerda
    if (in->knock == 4) judge(2, G.t - 0.03f);   // pancada na face direita
    if (in->pressed) judge(1, G.t);
    // notas que passaram
    for (int i = 0; i < G.nn; i++)
        if (!G.n[i].done && G.t - G.n[i].tn > WIN_OK + 0.03f) {
            G.n[i].done = 2;
            G.miss++;
            G.combo = 0;
            G.judge = 0;
            G.judge_t = G.t;
        }
    if (G.t > NBEATS * BEAT + 1.0f) {
        G.over = true;
        G.record = G.score > G.best;
        if (G.record) {
            G.best = G.score;
            store_set("rt_best", G.score);
        }
        static const int16_t F[] = {784, 988, 1175, 1568};
        for (int i = 0; i < 4; i++) audio_tone(F[i], i == 3 ? 300 : 100, 0);
    }
}

// ---------------------------------------------------------------------------------------- desenho

static void gem(uint16_t *b, int cx, int y, uint32_t c, float glow)
{
    uint32_t hi = gmix(c, 0xFFFFFF, 0.55f), lo = gmix(c, 0x000000, 0.45f);
    grect(b, cx - 56, y - 10, 112, 20, gmix(c, 0xFFFFFF, glow * 0.5f));
    grect(b, cx - 56, y - 10, 112, 3, hi);
    grect(b, cx - 56, y + 7, 112, 3, lo);
    grect(b, cx - 58, y - 8, 2, 16, lo);
    grect(b, cx + 56, y - 8, 2, 16, lo);
    grect(b, cx - 44, y - 6, 14, 2, 0xFFFFFF);   // brilho
}

static void rt_draw(uint16_t *b, float t)
{
    gvgrad(b, 0, GH, 0x0E0A24, 0x1E1440, 6);
    // pistas
    for (int l = 0; l < LANES; l++) {
        int x = l * LW;
        grect(b, x + 4, 0, LW - 8, GH, l & 1 ? 0x151036 : 0x120E30);
        grect(b, x + 4, 0, 1, GH, gmix(LCOL[l], 0x120E30, 0.75f));
        grect(b, x + LW - 5, 0, 1, GH, gmix(LCOL[l], 0x120E30, 0.75f));
    }
    // equalizador por cima das pistas, ao ritmo da música
    float ph = fmodf(G.t / BEAT, 1.0f);
    if (ph < 0) ph += 1;
    float pulse = G.t > 0 && !G.over ? 1 - ph : 0;
    for (int i = 0; i < 24; i++) {
        float h = 30 + 60 * fabsf(sinf(i * 1.7f + G.t * 2.1f)) * (0.5f + 0.5f * pulse);
        grect(b, i * 20 + 2, GH - (int)h, 16, (int)h, gmix(0x1A1440, 0x3A2A78, 0.35f + 0.4f * pulse));
    }
    // linha e recetores
    grect(b, 0, HITY - 1, GW, 2, gmix(0xFFFFFF, 0x120E30, 0.5f - 0.4f * pulse));
    for (int l = 0; l < LANES; l++) {
        int cx = l * LW + LW / 2;
        uint32_t c = gmix(gmix(LCOL[l], 0x120E30, 0.5f), 0xFFFFFF, G.flash[l]);
        grect(b, cx - 62, HITY - 14, 124, 3, c);
        grect(b, cx - 62, HITY + 11, 124, 3, c);
        grect(b, cx - 62, HITY - 14, 3, 28, c);
        grect(b, cx + 59, HITY - 14, 3, 28, c);
        gtext_c(b, LNAME[l], cx, HITY + 28, 2, LCOL[l], 0x0B0E1A);
        if (l != 1) {   // seta para o lado do cubo onde bater
            int dir = l == 0 ? -1 : 1, ax = cx + dir * 56, ay = HITY + 34;   // a ponta aponta para fora
            for (int k = 0; k < 7; k++) grect(b, ax + dir * k, ay - 6 + k, 1, 13 - 2 * k, LCOL[l]);
        }
    }
    // notas
    for (int i = 0; i < G.nn; i++) {
        if (G.n[i].done == 1) continue;
        float y = HITY - SPD * (G.n[i].tn - G.t);
        if (y < -20 || y > GH + 20) continue;
        uint32_t c = G.n[i].done == 2 ? 0x4A4A5A : LCOL[G.n[i].lane];
        gem(b, G.n[i].lane * LW + LW / 2, (int)y, c, 0);
    }
    // pontos, combo, avaliação
    char s[32];
    snprintf(s, sizeof(s), "%d", G.score);
    gtext(b, s, 10, 10, 3, 0xFFE27A, 0x0B0E1A);
    float prog = G.t / (NBEATS * BEAT);
    grect(b, GW - 130, 14, 120, 8, 0x0B0E1A);
    grect(b, GW - 129, 15, (int)(118 * fmaxf(0, fminf(1, prog))), 6, 0x8C7BC4);
    if (G.combo >= 5) {
        snprintf(s, sizeof(s), "%d COMBO", G.combo);
        gtext_c(b, s, GW / 2, 48, 3, 0xC9BCF2, 0x0B0E1A);
    }
    if (G.t - G.judge_t < 0.5f && G.judge_t != 0) {
        static const char *const J[3] = {"FALHOU", "BOM", "PERFEITO"};
        static const uint32_t JC[3] = {0xFF6B6B, 0x7CE0A0, 0xFFE27A};
        gtext_c(b, J[G.judge], GW / 2, HITY - 70, 4, JC[G.judge], 0x0B0E1A);
    }
    if (G.t < 0) {   // contagem
        int k = (int)ceilf(-G.t / BEAT);
        snprintf(s, sizeof(s), "%d", k);
        gtext_c(b, s, GW / 2, 150, 8, 0xFFFFFF, 0x0B0E1A);
        gtext_c(b, "BATA COM OS DEDOS NA FACE", GW / 2, 236, 2, 0xC9D3E0, 0x0B0E1A);
        gtext_c(b, "ESQUERDA OU DIREITA DO CUBO", GW / 2, 256, 2, 0xC9D3E0, 0x0B0E1A);
        gtext_c(b, "TOQUE: NO ECRA", GW / 2, 276, 2, 0xC9D3E0, 0x0B0E1A);
    }
    if (G.over) {
        int tot = G.perf + G.good + G.miss;
        snprintf(s, sizeof(s), "%d PTS  %d%%%s", G.score, tot ? (G.perf + G.good) * 100 / tot : 0, G.record ? "  RECORDE" : "");
        gbanner(b, "FIM!", s, 0xFFE27A);
    }
    (void)t;
}

static void rt_status(char *o, size_t n)
{
    if (G.best) snprintf(o, n, "%d  REC %d", G.score, G.best);
    else snprintf(o, n, "%d pts", G.score);
}

const game_t GAME_RHYTHM = {"ritmo", "Ritmo", false, false, rt_start, rt_step, rt_draw, rt_status};
