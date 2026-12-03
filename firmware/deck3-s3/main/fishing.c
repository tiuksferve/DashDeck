// Jogos › Pesca: um lago em pixel art. Lança-se a linha com um movimento rápido do cubo para a frente (giroscópio;
// a força define a distância); assobiar ou fazer som atrai os peixes (microfone). Quando um peixe morde (a boia
// afunda e soa), puxa-se o cubo para trás (outro movimento rápido ou inclinar para trás) e depois enrola-se a linha a
// rodar o dedo no ecrã, sem deixar a tensão passar do limite (a linha parte) nem afrouxar demais (o peixe solta-se).
// Seis espécies com raridade; coleção e total guardados na NVS.
#include <math.h>
#include <stdio.h>
#include <string.h>

#include "audio.h"
#include "gfx.h"
#include "store.h"

#define WATER 156             // linha da água
#define TIPX 112              // ponta da cana
#define TIPY 64
#define SHORE 70
#define NFISH 3
#define NSP 6

typedef struct { const char *name; uint32_t body, belly; int cmin, cmax; float strength; int weight; } species_t;
static const species_t SP[NSP] = {
    {"SARDINHA", 0x8FB8D8, 0xE8F0F8, 15, 22, 0.30f, 40},
    {"CARAPAU", 0x6E9CB8, 0xD0DCE8, 20, 35, 0.45f, 25},
    {"ROBALO", 0xA8B4C0, 0xE8ECF0, 30, 70, 0.70f, 15},
    {"DOURADA", 0xD8C070, 0xF4ECC8, 25, 50, 0.60f, 12},
    {"TRUTA ARCO-IRIS", 0x9AC07A, 0xF0E0E8, 30, 60, 0.75f, 6},
    {"PEIXE-DOURADO LENDARIO", 0xFFC830, 0xFFF0B0, 40, 90, 0.95f, 2},
};

enum { FS_IDLE, FS_CAST, FS_WAIT, FS_BITE, FS_FIGHT, FS_CAUGHT, FS_LOST };

static struct {
    uint32_t rng;
    int state;
    float t, st_t;                 // relógio e início do estado
    float gpk, gpk_t;              // pico do giroscópio (lançar/puxar)
    float cast_x, bob_x, bob_y, power;
    struct { float x, y, dir, sp, interest; int sp_id; bool on; } f[NFISH];
    int hooked;                    // peixe na linha
    float dist, tension, over_t, slack_t, burst, burst_t, reel, ang, last_ang, wheel;
    bool had_touch;
    int size_cm, caught_sp;
    bool new_sp;
    const char *lost_msg;
    uint32_t mask;
    int total;
} F;

static uint32_t rnd(void)
{
    F.rng ^= F.rng << 13;
    F.rng ^= F.rng >> 17;
    F.rng ^= F.rng << 5;
    return F.rng;
}

static float frand(void) { return (rnd() & 0xFFFFFF) / (float)0xFFFFFF; }

static int pick_species(void)
{
    int tot = 0;
    for (int i = 0; i < NSP; i++) tot += SP[i].weight;
    int r = rnd() % tot;
    for (int i = 0; i < NSP; i++) {
        if (r < SP[i].weight) return i;
        r -= SP[i].weight;
    }
    return 0;
}

static void spawn(int i)
{
    F.f[i].on = true;
    F.f[i].sp_id = pick_species();
    F.f[i].dir = (rnd() & 1) ? 1 : -1;
    F.f[i].x = F.f[i].dir > 0 ? -30 : GW + 30;
    F.f[i].y = WATER + 50 + frand() * (GH - WATER - 90);
    F.f[i].sp = 18 + frand() * 22;
    F.f[i].interest = 2 + frand() * 6;
}

static void set_state(int s)
{
    F.state = s;
    F.st_t = F.t;
}

static void fs_start(uint32_t seed)
{
    memset(&F, 0, sizeof(F));
    F.rng = seed ? seed : 0xF15F;
    F.hooked = -1;
    F.mask = (uint32_t)store_get("fs_mask", 0);
    F.total = store_get("fs_n", 0);
    for (int i = 0; i < NFISH; i++) {
        spawn(i);
        F.f[i].x = 120 + frand() * 300;
    }
    set_state(FS_IDLE);
}

static void fs_step(const game_in_t *in)
{
    float dt = in->dt > 0.05f ? 0.05f : in->dt;
    F.t += dt;
    float g = sqrtf(in->gx * in->gx + in->gy * in->gy + in->gz * in->gz);
    if (g > F.gpk) { F.gpk = g; F.gpk_t = F.t; }
    bool whistle = in->mic_db > in->mic_base + 12;
    // peixes a nadar (fora da luta)
    for (int i = 0; i < NFISH; i++) {
        if (!F.f[i].on || i == F.hooked) continue;
        float target_dir = F.f[i].dir;
        bool lure = F.state == FS_WAIT && (whistle || F.f[i].interest < 1.5f);
        if (lure) target_dir = F.bob_x > F.f[i].x ? 1 : -1;
        F.f[i].dir += (target_dir - F.f[i].dir) * fminf(1, dt * 2);
        float sp = F.f[i].sp * (lure ? 1.4f : 1);
        F.f[i].x += F.f[i].dir * sp * dt;
        if (lure) F.f[i].y += ((WATER + 40) - F.f[i].y) * dt * 0.4f;
        if (F.state == FS_WAIT) F.f[i].interest -= dt * (whistle ? 3 : 1);
        if (F.f[i].x < -40 || F.f[i].x > GW + 40) spawn(i);
        // morder
        if (F.state == FS_WAIT && F.f[i].interest < 0 && fabsf(F.f[i].x - F.bob_x) < 22 && F.t - F.st_t > 1.5f) {
            F.hooked = i;
            set_state(FS_BITE);
            audio_tone(1400, 40, 0);
            audio_tone(0, 30, 0);
            audio_tone(1400, 40, 0);
        }
    }
    switch (F.state) {
    case FS_IDLE:   // lançar: pico do giroscópio (movimento rápido para a frente)
        if (F.gpk > 260 && F.t - F.gpk_t > 0.12f && F.t - F.st_t > 0.6f) {
            F.power = fminf(1, (F.gpk - 260) / 500);
            F.cast_x = 150 + F.power * 290;
            set_state(FS_CAST);
            audio_tone(600, 30, 0);
            audio_tone(900, 40, 0);
        }
        if (F.t - F.gpk_t > 0.3f) F.gpk = 0;
        break;
    case FS_CAST: {
        float k = (F.t - F.st_t) / 0.8f;
        if (k >= 1) {
            F.bob_x = F.cast_x;
            F.bob_y = WATER;
            set_state(FS_WAIT);
            audio_tone(300, 40, 0);   // "plop"
            F.gpk = 0;
        }
        break;
    }
    case FS_WAIT:
        if (F.t - F.st_t > 40) set_state(FS_IDLE);   // nada morde: recolhe
        if (F.t - F.gpk_t > 0.3f) F.gpk = 0;
        break;
    case FS_BITE:   // puxar a tempo: movimento rápido ou inclinar para trás
        if ((F.gpk > 200 && F.gpk_t > F.st_t) || in->ty < -3.0f) {
            set_state(FS_FIGHT);
            F.dist = 1;
            F.tension = 0.3f;
            F.burst = 0;
            F.burst_t = F.t;
            F.had_touch = false;
            audio_tone(500, 60, 0);
        } else if (F.t - F.st_t > 1.3f) {
            F.f[F.hooked].interest = 4 + frand() * 6;
            F.f[F.hooked].dir = -F.f[F.hooked].dir;
            F.hooked = -1;
            F.lost_msg = "FUGIU! PUXE MAIS CEDO";
            set_state(FS_LOST);
        }
        break;
    case FS_FIGHT: {
        // enrolar: velocidade angular do dedo a rodar à volta do centro do lago
        float rr = 0;
        if (in->touch) {
            float a = atan2f(in->y - 290.0f, in->x - 240.0f);
            if (F.had_touch) {
                float d = a - F.last_ang;
                if (d > 3.14159f) d -= 6.28318f;
                if (d < -3.14159f) d += 6.28318f;
                rr = fabsf(d) / dt;
                F.wheel += fabsf(d);
            }
            F.last_ang = a;
            F.had_touch = true;
        } else {
            F.had_touch = false;
        }
        F.reel += (fminf(rr, 20) - F.reel) * fminf(1, dt * 6);
        const species_t *s = &SP[F.f[F.hooked].sp_id];
        if (F.t > F.burst_t) {   // o peixe dá puxões
            F.burst = frand() < 0.45f ? 1 : 0.2f;
            F.burst_t = F.t + 0.5f + frand();
        }
        float pull = s->strength * (0.35f + 0.65f * F.burst);
        float rn = fminf(1, F.reel / 12);
        float target = 0.15f + pull * 0.55f + rn * 0.5f;
        F.tension += (target - F.tension) * fminf(1, dt * 3);
        F.dist -= rn * dt * 0.16f * (1.1f - pull * 0.6f);
        F.dist += pull * (1 - rn) * dt * 0.05f;
        if (F.tension > 0.98f) F.over_t += dt; else F.over_t = 0;
        if (F.tension < 0.18f) F.slack_t += dt; else F.slack_t = 0;
        if (F.over_t > 0.35f) {
            F.lost_msg = "A LINHA PARTIU!";
            audio_tone(220, 80, 0);
            audio_tone(140, 160, 0);
            spawn(F.hooked);
            F.hooked = -1;
            set_state(FS_LOST);
        } else if (F.slack_t > 2.5f || F.dist > 1.2f) {
            F.lost_msg = "SOLTOU-SE!";
            spawn(F.hooked);
            F.hooked = -1;
            set_state(FS_LOST);
        } else if (F.dist <= 0) {
            F.caught_sp = F.f[F.hooked].sp_id;
            F.size_cm = s->cmin + (int)(frand() * (s->cmax - s->cmin));
            F.new_sp = !(F.mask & (1u << F.caught_sp));
            F.mask |= 1u << F.caught_sp;
            F.total++;
            store_set("fs_mask", (int32_t)F.mask);
            store_set("fs_n", F.total);
            spawn(F.hooked);
            F.hooked = -1;
            set_state(FS_CAUGHT);
            static const int16_t M[] = {659, 784, 988, 1319};
            for (int i = 0; i < 4; i++) audio_tone(M[i], i == 3 ? 240 : 90, 0);
        }
        // a boia acompanha o peixe para a margem
        F.bob_x = SHORE + 30 + (F.cast_x - SHORE - 30) * fmaxf(0, F.dist);
        if (F.tension > 0.85f && fmodf(F.t, 0.25f) < dt) audio_tone(1800, 15, 0);
        break;
    }
    case FS_CAUGHT:
        if (F.t - F.st_t > 4.5f || (in->pressed && F.t - F.st_t > 1)) set_state(FS_IDLE);
        break;
    case FS_LOST:
        if (F.t - F.st_t > 2.5f) set_state(FS_IDLE);
        break;
    }
}

// ---------------------------------------------------------------------------------------- desenho

static void fish(uint16_t *b, int cx, int cy, int len, float dir, const species_t *s, float fade, uint32_t water)
{
    int hh = len / 3;
    uint32_t body = gmix(s->body, water, fade), belly = gmix(s->belly, water, fade), dk = gmix(gmix(s->body, 0, 0.5f), water, fade);
    for (int y = -hh; y <= hh; y++)
        for (int x = -len / 2; x <= len / 2; x++) {
            float ex = (float)x / (len / 2), ey = (float)y / hh;
            if (ex * ex + ey * ey > 1) continue;
            uint32_t c = y > hh / 3 ? belly : body;
            if (s == &SP[4] && y > -2 && y < 3) c = gmix(0xFF7AB6, water, fade);   // risca da truta
            if (ex * ex + ey * ey > 0.8f) c = dk;
            gput(b, cx + (int)(x * dir), cy + y, c);
        }
    for (int k = 0; k < hh + 2; k++)   // cauda
        grect(b, cx + (int)((-len / 2 - k) * dir) - (dir < 0 ? 0 : 0), cy - k, 1, 2 * k + 1, body);
    if (fade < 0.6f) {
        gput(b, cx + (int)(len / 3 * dir), cy - hh / 3, 0x101010);   // olho
        gput(b, cx + (int)(len / 3 * dir) + 1, cy - hh / 3, 0x101010);
    }
}

static void fs_draw(uint16_t *b, float t)
{
    // céu, sol, nuvens
    gvgrad(b, 0, WATER, 0x5EB4E8, 0xCBEAFB, 6);
    gdisc(b, 400, 46, 18, 0xFFE27A);
    gdisc(b, 400, 46, 13, 0xFFF3B0);
    for (int k = 0; k < 3; k++) {
        int cx = (int)fmodf(k * 170 + t * (6 + k * 3), GW + 120) - 60, cy = 30 + k * 22;
        grect(b, cx, cy, 60, 10, 0xF4FAFF);
        grect(b, cx + 12, cy - 6, 34, 8, 0xF4FAFF);
    }
    // montes
    for (int x = 0; x < GW; x++) {
        int h = (int)(18 + 10 * sinf(x * 0.018f) + 6 * sinf(x * 0.05f + 1));
        grect(b, x, WATER - h, 1, h, (x / 3 + h) & 1 ? 0x3E7A5A : 0x4A8A66);
    }
    // água: degradê com reflexos a ondular
    gvgrad(b, WATER, GH, 0x2A6E9E, 0x0B2A4A, 8);
    for (int k = 0; k < 40; k++) {
        uint32_t hh = ghash(k, 9);
        int y = WATER + 4 + (int)(hh % (GH - WATER - 10));
        int x = (int)fmodf((hh >> 8) % GW + t * (10 + (hh & 15)), GW);
        int w = 10 + (int)((hh >> 4) % 24);
        grect(b, x, y, w, 1, gmix(0x5EB4E8, 0x0B2A4A, (float)(y - WATER) / (GH - WATER)));
    }
    // peixes por baixo de água
    for (int i = 0; i < NFISH; i++) {
        if (!F.f[i].on) continue;
        float depth = (F.f[i].y - WATER) / (GH - WATER);
        uint32_t wc = gmix(0x2A6E9E, 0x0B2A4A, depth);
        int len = 18 + SP[F.f[i].sp_id].strength * 22;
        float fx = F.f[i].x, fy = F.f[i].y;
        if (i == F.hooked && F.state == FS_FIGHT) { fx = F.bob_x + sinf(t * 9) * 6; fy = WATER + 20 + F.dist * 30; }
        fish(b, (int)fx, (int)fy, len, F.f[i].dir >= 0 ? 1 : -1, &SP[F.f[i].sp_id], 0.55f, wc);
    }
    // cais e cana
    grect(b, 0, WATER - 10, SHORE, 14, 0x8A5A32);
    for (int x = 0; x < SHORE; x += 14) grect(b, x, WATER - 10, 1, 14, 0x5A3A20);
    grect(b, 0, WATER - 10, SHORE, 2, 0xC08A58);
    for (int x = 6; x < SHORE; x += 28) grect(b, x, WATER + 4, 6, GH - WATER, 0x4A2E18);
    float bend = F.state == FS_FIGHT ? F.tension * 18 : F.state == FS_BITE ? 8 : 0;
    gline(b, 30, WATER - 10, TIPX, TIPY + (int)bend, 0x6A4A2A, 3);
    // boia e linha
    float bx = F.bob_x, by = WATER;
    bool show_bob = F.state >= FS_WAIT && F.state <= FS_FIGHT;
    if (F.state == FS_CAST) {
        float k = (F.t - F.st_t) / 0.8f;
        bx = TIPX + (F.cast_x - TIPX) * k;
        by = TIPY + (WATER - TIPY) * k - sinf(k * 3.14159f) * 90;
        show_bob = true;
    }
    if (F.state == FS_WAIT) by += sinf(t * 3) * 1.5f;
    if (F.state == FS_BITE) by += 6 + sinf(t * 30) * 2;
    if (F.state == FS_FIGHT) by += 4;
    if (show_bob) {
        gline(b, TIPX, TIPY + (int)bend, (int)bx, (int)by - 4, 0xE8F0FF, 1);
        gdisc(b, (int)bx, (int)by - 3, 4, 0xE5534B);
        grect(b, (int)bx - 4, (int)by - 1, 9, 3, 0xFFFFFF);
        if (F.state == FS_BITE) gtext_c(b, "!", (int)bx, (int)by - 34, 4, 0xFFE27A, 0x0B0E1A);
    }
    // painel da luta: tensão e carreto
    if (F.state == FS_FIGHT) {
        uint32_t tc = F.tension > 0.85f ? (fmodf(t, 0.2f) < 0.1f ? 0xFF4A4A : 0xFFB000) : F.tension < 0.2f ? 0x8CC8FF : 0x7CE0A0;
        grect(b, 120, 10, 240, 16, 0x0B0E1A);
        grect(b, 122, 12, (int)(236 * fminf(1, F.tension)), 12, tc);
        grect(b, 122 + (int)(236 * 0.85f), 10, 2, 16, 0xFF4A4A);
        gtext_c(b, "TENSAO", GW / 2, 30, 2, 0xFFFFFF, 0x0B0E1A);
        int rx = 410, ry = 360;   // carreto que roda com o dedo
        gdisc(b, rx, ry, 28, 0x3A4458);
        gdisc(b, rx, ry, 22, 0x8A93A6);
        gdisc(b, rx, ry, 6, 0x3A4458);
        gline(b, rx, ry, rx + (int)(cosf(F.wheel) * 22), ry + (int)(sinf(F.wheel) * 22), 0xFFE27A, 4);
        gtext_c(b, "GIRE O DEDO NO ECRA", GW / 2 - 40, GH - 22, 2, 0xFFFFFF, 0x0B0E1A);
    }
    if (F.state == FS_IDLE && fmodf(t, 1.6f) < 1.1f) gbanner(b, "LANCE A LINHA", "MOVA O CUBO PARA A FRENTE", 0x7CE0A0);
    if (F.state == FS_WAIT && F.t - F.st_t < 3) gtext_c(b, "ASSOBIE PARA ATRAIR OS PEIXES", GW / 2, GH - 22, 2, 0xFFFFFF, 0x0B0E1A);
    if (F.state == FS_BITE) gtext_c(b, "PUXE!", GW / 2, 100, 5, 0xFFE27A, 0x0B0E1A);
    if (F.state == FS_LOST) gbanner(b, F.lost_msg ? F.lost_msg : "ESCAPOU", NULL, 0xFF7A5A);
    if (F.state == FS_CAUGHT) {
        const species_t *s = &SP[F.caught_sp];
        grect(b, 60, 90, GW - 120, 220, 0x0B0E1A);
        grect(b, 63, 93, GW - 126, 214, 0x2A2350);
        grect(b, 63, 93, GW - 126, 2, 0xC9BCF2);
        fish(b, GW / 2, 170, 70 + (s->cmax - 15), 1, s, 0, 0x2A2350);
        gtext_c(b, s->name, GW / 2, 230, s->name[12] ? 2 : 3, 0xFFE27A, 0x0B0E1A);
        char l[32];
        snprintf(l, sizeof(l), "%d CM%s", F.size_cm, F.new_sp ? "  NOVO!" : "");
        gtext_c(b, l, GW / 2, 262, 3, 0xE8F0FF, 0x0B0E1A);
        int stars = s->weight >= 25 ? 1 : s->weight >= 12 ? 2 : s->weight >= 6 ? 3 : 5;
        for (int k = 0; k < stars; k++) gtext(b, "*", GW / 2 - stars * 9 + k * 18, 286, 3, 0xFFD24A, 0);
    }
}

static void fs_status(char *o, size_t n)
{
    int k = 0;
    for (int i = 0; i < NSP; i++) k += (F.mask >> i) & 1;
    snprintf(o, n, "%d peixes · %d/%d", F.total, k, NSP);
}

const game_t GAME_FISH = {"pesca", "Pesca", true, true, fs_start, fs_step, fs_draw, fs_status};
