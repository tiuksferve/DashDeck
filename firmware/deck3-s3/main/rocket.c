// Jogos › Foguete: uma nave sobe por uma caverna sem fim. Soprar ou fazer som para o microfone liga o motor (mais
// som, mais força; tocar no ecrã também serve); inclinar o cubo desvia-a para os lados. O combustível gasta-se com o
// motor e reabastece-se nas latas verdes; a caverna estreita à medida que se sobe. Recorde de altitude na NVS.
#include <math.h>
#include <stdio.h>
#include <string.h>

#include "audio.h"
#include "gfx.h"
#include "store.h"

#define ROWH 8                 // altura de cada linha da caverna (px de altitude)
#define NROW 128               // linhas guardadas (1024 px)
#define PAD 36                 // altura da plataforma
#define NPICK 8
#define NPART 32

enum { RK_READY, RK_FLY, RK_DEAD };

static struct {
    uint32_t rng;
    int state;
    float x, h, vx, vh, cam, fuel, thrust, t, dead_t, top;
    int best;
    bool record;
    // caverna: centro e meia largura por linha (anel), e a próxima linha a gerar
    float cc[NROW], hw[NROW];
    int next_row;
    float cvel;
    struct { float x, h; bool on; } pick[NPICK];
    int next_pick_row;
    struct { float x, y, vx, vy, life; uint32_t c; } part[NPART];
} R;

static uint32_t rnd(void)
{
    R.rng ^= R.rng << 13;
    R.rng ^= R.rng >> 17;
    R.rng ^= R.rng << 5;
    return R.rng;
}

static float frand(void) { return (rnd() & 0xFFFFFF) / (float)0xFFFFFF; }

static void gen_row(void)
{
    int r = R.next_row++;
    float alt = r * ROWH;
    float w = 170 - alt * 0.012f;   // meia largura: 170 px em baixo, 62 px aos ~9 km
    if (w < 62) w = 62;
    float c = r ? R.cc[(r - 1) % NROW] : GW / 2;
    if (alt > PAD * 2) {
        R.cvel += (frand() - 0.5f) * 3.0f;
        R.cvel *= 0.93f;
        c += R.cvel;
    }
    if (c - w < 14) { c = 14 + w; R.cvel = fabsf(R.cvel); }
    if (c + w > GW - 14) { c = GW - 14 - w; R.cvel = -fabsf(R.cvel); }
    R.cc[r % NROW] = c;
    R.hw[r % NROW] = w;
    // latas de combustível de ~50 em ~50 linhas
    if (r >= R.next_pick_row && alt > 300) {
        R.next_pick_row = r + 40 + (int)(rnd() % 30);
        for (int i = 0; i < NPICK; i++)
            if (!R.pick[i].on || R.pick[i].h < R.cam - 50) {
                R.pick[i].on = true;
                R.pick[i].h = alt;
                R.pick[i].x = c + (frand() - 0.5f) * w * 1.1f;
                break;
            }
    }
}

static void cave_at(float h, float *l, float *r)   // paredes à altitude h (interpoladas)
{
    float f = h / ROWH;
    int a = (int)floorf(f);
    if (a < 0) a = 0;
    while (R.next_row <= a + 1) gen_row();
    float k = f - a;
    float c = R.cc[a % NROW] * (1 - k) + R.cc[(a + 1) % NROW] * k;
    float w = R.hw[a % NROW] * (1 - k) + R.hw[(a + 1) % NROW] * k;
    *l = c - w;
    *r = c + w;
}

static void rk_start(uint32_t seed)
{
    memset(&R, 0, sizeof(R));
    R.rng = seed ? seed : 0x1234567;
    R.x = GW / 2;
    R.h = PAD;
    R.fuel = 1;
    R.next_pick_row = 30;
    R.best = store_get("rk_best", 0);
    for (int i = 0; i < 80; i++) gen_row();
}

static void boom(void)
{
    R.state = RK_DEAD;
    R.dead_t = R.t;
    for (int i = 0; i < NPART; i++) {
        float a = frand() * 6.283f, s = 40 + frand() * 160;
        R.part[i].x = R.x;
        R.part[i].y = R.h;
        R.part[i].vx = cosf(a) * s;
        R.part[i].vy = sinf(a) * s;
        R.part[i].life = 0.6f + frand() * 0.8f;
        static const uint32_t C[4] = {0xFFF3B0, 0xFFB000, 0xFF5A36, 0x9A9AA8};
        R.part[i].c = C[rnd() % 4];
    }
    int m = (int)(R.top / 10);
    R.record = m > R.best;
    if (R.record) {
        R.best = m;
        store_set("rk_best", m);
    }
    audio_tone(180, 60, 0);
    audio_tone(110, 90, 0);
    audio_tone(70, 160, 0);
}

static void rk_step(const game_in_t *in)
{
    float dt = in->dt > 0.05f ? 0.05f : in->dt;
    R.t += dt;
    for (int i = 0; i < NPART; i++)
        if (R.part[i].life > 0) {
            R.part[i].x += R.part[i].vx * dt;
            R.part[i].y += R.part[i].vy * dt;
            R.part[i].vy -= 160 * dt;
            R.part[i].life -= dt;
        }
    if (R.state == RK_DEAD) {
        if (R.t - R.dead_t > 4.5f) rk_start(rnd());
        return;
    }
    // motor: som acima do ruído de fundo (ou o dedo no ecrã)
    float th = (in->mic_db - in->mic_base - 8) / 18;
    if (in->touch) th = 1;
    th = th < 0 ? 0 : th > 1 ? 1 : th;
    if (R.fuel <= 0) th = 0;
    R.thrust += (th - R.thrust) * fminf(1, dt * 12);
    if (R.state == RK_READY && R.thrust > 0.15f) R.state = RK_FLY;
    if (R.state == RK_FLY) R.fuel -= R.thrust * dt * 0.075f;
    if (R.fuel < 0) R.fuel = 0;
    R.vh += (R.thrust * 470 - 210) * dt;
    R.vx += in->tx * 75 * dt;
    R.vx *= 1 - 1.6f * dt;
    if (R.vh > 260) R.vh = 260;
    if (R.vh < -320) R.vh = -320;
    R.h += R.vh * dt;
    R.x += R.vx * dt;
    if (R.h <= PAD && R.vh < 0) {   // na plataforma
        if (R.state == RK_FLY && R.vh < -160) { boom(); return; }
        R.h = PAD;
        R.vh = 0;
    }
    if (R.h > R.top) R.top = R.h;
    if (R.h - 170 > R.cam) R.cam = R.h - 170;   // a câmara só sobe
    if (R.h < R.cam - 24) { boom(); return; }   // caiu para fora do ecrã
    // paredes: a nave ocupa ~16 x 28 px
    for (float dh = -10; dh <= 16; dh += 6) {
        float l, r;
        cave_at(R.h + dh, &l, &r);
        if (R.x - 7 < l || R.x + 7 > r) { boom(); return; }
    }
    // latas
    for (int i = 0; i < NPICK; i++)
        if (R.pick[i].on && fabsf(R.pick[i].x - R.x) < 16 && fabsf(R.pick[i].h - R.h) < 20) {
            R.pick[i].on = false;
            R.fuel = fminf(1, R.fuel + 0.35f);
            audio_tone(880, 50, 0);
            audio_tone(1320, 80, 0);
        }
}

// ---------------------------------------------------------------------------------------- desenho

static int sy(float h) { return GH - (int)lroundf(h - R.cam); }

static void rocket(uint16_t *b, int cx, int by, float th, float t)
{
    // nave 9x13 em pixel art, ampliada 2x (B corpo, W janela, R pontas, D sombra)
    static const char *ART[13] = {
        "....R....", "...RRR...", "...BBB...", "..BBWBB..", "..BWWWB..", "..BBWBB..", "..BBBBB..",
        "..BBBDB..", "..BBBDB..", ".RBBBDBR.", "RRBBBDBRR", "RR.D.D.RR", "R.......R"};
    int x0 = cx - 9, y0 = by - 26;
    for (int j = 0; j < 13; j++)
        for (int i = 0; i < 9; i++) {
            char ch = ART[j][i];
            uint32_t c = ch == 'B' ? 0xD8DEE8 : ch == 'W' ? 0x5EC8FF : ch == 'R' ? 0xE5534B : ch == 'D' ? 0x8A93A6 : 0;
            if (!c) continue;
            grect(b, x0 + i * 2, y0 + j * 2, 2, 2, c);
        }
    // chama
    if (th > 0.05f) {
        int len = (int)(6 + th * 22 + 4 * sinf(t * 40));
        for (int k = 0; k < len; k++) {
            float f = (float)k / len;
            int hw = (int)(5 * (1 - f)) + 1;
            uint32_t c = f < 0.3f ? 0xFFF3B0 : f < 0.65f ? 0xFFB000 : 0xFF5A36;
            grect(b, cx - hw, by + k, hw * 2, 1, c);
        }
    }
}

static void rk_draw(uint16_t *b, float t)
{
    // céu da caverna com estrelas em duas camadas (paralaxe)
    gvgrad(b, 0, GH, 0x0B0B24, 0x2A1F52, 8);
    for (int layer = 0; layer < 2; layer++) {
        float sp = layer ? 0.5f : 0.2f;
        int off = (int)(R.cam * sp);
        for (int k = 0; k < 40; k++) {
            uint32_t hsh = ghash(k, layer * 77);
            int x = hsh % GW, y = (int)((hsh >> 9) % 600 + off) % 600 - 80;
            gput(b, x, GH - y, layer ? 0xC9D3E0 : 0x6E7699);
        }
    }
    // paredes de rocha
    for (int y = 0; y < GH; y++) {
        float h = R.cam + (GH - y);
        float l, r;
        cave_at(h, &l, &r);
        int il = (int)l, ir = (int)r;
        uint16_t *row = &b[y * GW];
        int hrow = (int)h;
        for (int x = 0; x < GW; x++) {
            if (x >= il && x < ir) continue;
            int d = x < il ? il - x : x - ir;   // distância à borda
            uint32_t hs = ghash(x / 3, hrow / 3);
            uint32_t c = d < 2 ? 0x2B2018 : d < 5 ? 0xB08F66 : ((hs & 7) == 0 ? 0x4B3C2E : (hs & 1) ? 0x6E5A45 : 0x5E4C3A);
            row[x] = g565(c);
        }
    }
    // plataforma
    int py = sy(PAD);
    if (py < GH + 10) {
        grect(b, GW / 2 - 50, py, 100, 6, 0x8A93A6);
        grect(b, GW / 2 - 50, py, 100, 1, 0xD8DEE8);
        for (int i = 0; i < 5; i++) grect(b, GW / 2 - 46 + i * 22, py + 6, 4, GH - py, 0x4A5160);
    }
    // latas de combustível
    for (int i = 0; i < NPICK; i++) {
        if (!R.pick[i].on) continue;
        int x = (int)R.pick[i].x, y = sy(R.pick[i].h);
        if (y < -20 || y > GH + 20) continue;
        float bob = sinf(t * 4 + i) * 2;
        y += (int)bob;
        grect(b, x - 6, y - 8, 12, 16, 0x2E8B57);
        grect(b, x - 6, y - 8, 12, 2, 0x7CE0A0);
        grect(b, x - 3, y - 11, 6, 3, 0xB0B6C2);
        gtext_c(b, "F", x, y - 4, 1, 0xFFFFFF, 0);
    }
    // nave ou explosão
    if (R.state != RK_DEAD) rocket(b, (int)R.x, sy(R.h) + 14, R.thrust, t);
    for (int i = 0; i < NPART; i++)
        if (R.part[i].life > 0) grect(b, (int)R.part[i].x - 2, sy(R.part[i].y) - 2, 4, 4, R.part[i].c);
    // painel: combustível, altitude, motor
    grect(b, 10, 10, 104, 14, 0x0B0E1A);
    grect(b, 12, 12, (int)(100 * R.fuel), 10, R.fuel > 0.25f ? 0x7CE0A0 : 0xE5534B);
    gtext(b, "FUEL", 14, 28, 1, 0xC9D3E0, 0x0B0E1A);
    char s[24];
    snprintf(s, sizeof(s), "%d M", (int)(R.h / 10));
    gtext(b, s, GW - 12 - pfont_width(s, 3), 10, 3, 0xFFE27A, 0x0B0E1A);
    grect(b, 10, 44, 10, 104, 0x0B0E1A);   // medidor do motor (som)
    grect(b, 12, 46 + (int)(100 * (1 - R.thrust)), 6, (int)(100 * R.thrust), 0xFFB000);
    if (R.state == RK_READY && fmodf(t, 1.6f) < 1.1f) gbanner(b, "SOPRE PARA SUBIR", "OU TOQUE NO ECRA", 0x7CE0A0);
    if (R.state == RK_DEAD && R.t - R.dead_t > 1.0f) {
        snprintf(s, sizeof(s), "%d M%s", (int)(R.top / 10), R.record ? "  RECORDE" : "");
        gbanner(b, "BATEU!", s, 0xFF7A5A);
    }
}

static void rk_status(char *o, size_t n)
{
    if (R.best) snprintf(o, n, "%d m  REC %d m", (int)(R.top / 10), R.best);
    else snprintf(o, n, "%d m", (int)(R.top / 10));
}

const game_t GAME_ROCKET = {"foguete", "Foguete", true, true, rk_start, rk_step, rk_draw, rk_status};
