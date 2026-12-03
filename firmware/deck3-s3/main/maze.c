// Jogos › Labirinto (ver maze.h): geração, física da bola e desenho em estilo de 16 bits.
#include "maze.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

#include "anim.h"
#include "esp_attr.h"
#include "esp_heap_caps.h"
#include "audio.h"
#include "games.h"
#include "store.h"

#define W MAZE_W
#define H MAZE_H
#define N MAZE_N
#define CELL 20                       // píxeis por casa (o corredor tem 16, a parede 4)
#define X0 ((W - N * CELL) / 2)       // linha da primeira parede (40)
#define Y0 ((H - N * CELL) / 2)       // (12)
#define HW 2                          // meia espessura da parede
#define BALL_R 6.0f
#define GRAV 150.0f                   // px/s² por m/s² de inclinação
#define FRICTION 1.2f                 // por segundo
#define VMAX 420.0f
#define BOUNCE 0.3f

enum { WN = 1, WE = 2, WS = 4, WWEST = 8 };

static uint8_t s_w[N][N];             // paredes de cada casa
static int s_gi, s_gj;                // casa de chegada
static uint16_t *s_bg;                // fundo (labirinto desenhado), PSRAM
static float s_bx, s_by, s_vx, s_vy, s_ax0, s_ay0;
static bool s_moving, s_won, s_record;
static float s_t, s_t_won, s_clock;   // s_clock: tempo da física (s); s_t: cronómetro do jogo
static int s_best;
static uint32_t s_rng;

static uint32_t rnd(void)
{
    s_rng ^= s_rng << 13;
    s_rng ^= s_rng >> 17;
    s_rng ^= s_rng << 5;
    return s_rng;
}

static inline uint16_t c565(uint32_t c)
{
    return (uint16_t)(((c >> 8) & 0xF800) | ((c >> 5) & 0x07E0) | ((c & 0xFF) >> 3));
}

static inline uint16_t dark2(uint16_t c)   // metade de cada canal (sombras)
{
    return (uint16_t)((c >> 1) & 0x7BEF);
}

static uint32_t mixc(uint32_t a, uint32_t b, float t)
{
    if (t < 0) t = 0;
    if (t > 1) t = 1;
    int r = (int)(((a >> 16) & 255) + (((int)((b >> 16) & 255) - (int)((a >> 16) & 255)) * t));
    int g = (int)(((a >> 8) & 255) + (((int)((b >> 8) & 255) - (int)((a >> 8) & 255)) * t));
    int bl = (int)((a & 255) + (((int)(b & 255) - (int)(a & 255)) * t));
    return (uint32_t)(r << 16 | g << 8 | bl);
}

static void rect(uint16_t *b, int x, int y, int w, int h, uint32_t c)
{
    if (x < 0) { w += x; x = 0; }
    if (y < 0) { h += y; y = 0; }
    if (x + w > W) w = W - x;
    if (y + h > H) h = H - y;
    if (w <= 0 || h <= 0) return;
    uint16_t v = c565(c);
    for (int j = y; j < y + h; j++)
        for (int i = x; i < x + w; i++) b[j * W + i] = v;
}

static void shade(uint16_t *b, int x, int y, int w, int h)   // escurece (sombra projetada)
{
    if (x < 0) { w += x; x = 0; }
    if (y < 0) { h += y; y = 0; }
    if (x + w > W) w = W - x;
    if (y + h > H) h = H - y;
    for (int j = y; j < y + h; j++)
        for (int i = x; i < x + w; i++) b[j * W + i] = dark2(b[j * W + i]);
}

static uint32_t hash2(int x, int y)
{
    uint32_t h = (uint32_t)x * 374761393u + (uint32_t)y * 668265263u;
    h = (h ^ (h >> 13)) * 1274126177u;
    return h ^ (h >> 16);
}

// ---------------------------------------------------------------------------------------- geração

static void generate(void)
{
    static uint8_t seen[N][N];
    EXT_RAM_BSS_ATTR static int16_t stack[N * N];
    memset(s_w, WN | WE | WS | WWEST, sizeof(s_w));
    memset(seen, 0, sizeof(seen));
    int sp = 0;
    stack[sp++] = 0;
    seen[0][0] = 1;
    static const int DX[4] = {0, 1, 0, -1}, DY[4] = {-1, 0, 1, 0};
    static const uint8_t WALL[4] = {WN, WE, WS, WWEST}, OPP[4] = {WS, WWEST, WN, WE};
    while (sp) {
        int c = stack[sp - 1], x = c % N, y = c / N;
        int opts[4], n = 0;
        for (int d = 0; d < 4; d++) {
            int nx = x + DX[d], ny = y + DY[d];
            if (nx >= 0 && nx < N && ny >= 0 && ny < N && !seen[ny][nx]) opts[n++] = d;
        }
        if (!n) {
            sp--;
            continue;
        }
        int d = opts[rnd() % n], nx = x + DX[d], ny = y + DY[d];
        s_w[y][x] &= ~WALL[d];
        s_w[ny][nx] &= ~OPP[d];
        seen[ny][nx] = 1;
        stack[sp++] = (int16_t)(ny * N + nx);
    }
    // chegada: a casa mais longe da partida (pelo caminho)
    EXT_RAM_BSS_ATTR static int16_t dist[N][N], q[N * N];
    memset(dist, -1, sizeof(dist));
    int qh = 0, qt = 0, far = 0;
    q[qt++] = 0;
    dist[0][0] = 0;
    while (qh < qt) {
        int c = q[qh++], x = c % N, y = c / N;
        if (dist[y][x] > dist[far / N][far % N]) far = c;
        for (int d = 0; d < 4; d++) {
            if (s_w[y][x] & WALL[d]) continue;
            int nx = x + DX[d], ny = y + DY[d];
            if (dist[ny][nx] >= 0) continue;
            dist[ny][nx] = dist[y][x] + 1;
            q[qt++] = (int16_t)(ny * N + nx);
        }
    }
    s_gi = far % N;
    s_gj = far / N;
}

// ---------------------------------------------------------------------------------------- fundo (16 bits)

#define C_OUT    0x0B0E1A
#define C_OUT2   0x151B30
#define C_FLOOR1 0x33405E
#define C_FLOOR2 0x2C3854
#define C_STONE  0x8C7BC4
#define C_HI     0xD2C6F7
#define C_LO     0x463B73
#define C_SEAM   0x6F60A8

static void stone(uint16_t *b, int x, int y, int w, int h)
{
    rect(b, x, y, w, h, C_STONE);
    rect(b, x, y, w, 1, C_HI);                 // luz de cima e da esquerda
    rect(b, x, y, 1, h, C_HI);
    rect(b, x, y + h - 1, w, 1, C_LO);         // sombra de baixo e da direita
    rect(b, x + w - 1, y, 1, h, C_LO);
    if (w > h)                                 // juntas das pedras
        for (int i = x + 8; i < x + w - 3; i += 8) rect(b, i, y + 1, 1, h - 2, C_SEAM);
    else
        for (int j = y + 8; j < y + h - 3; j += 8) rect(b, x + 1, j, w - 2, 1, C_SEAM);
}

static void draw_bg(void)
{
    uint16_t *b = s_bg;
    // fora do labirinto: azul-noite com pontilhado
    for (int y = 0; y < H; y++)
        for (int x = 0; x < W; x++) b[y * W + x] = c565(((x + 2 * y) % 6 == 0 && y % 3 == 0) ? C_OUT2 : C_OUT);
    // chão: ladrilhos em xadrez com grão
    for (int j = 0; j < N; j++)
        for (int i = 0; i < N; i++) {
            int x = X0 + i * CELL, y = Y0 + j * CELL;
            rect(b, x, y, CELL, CELL, ((i + j) & 1) ? C_FLOOR1 : C_FLOOR2);
            for (int k = 0; k < 6; k++) {
                uint32_t h = hash2(i * 7 + k, j * 13 + k);
                int px = x + 3 + (int)(h % 14), py = y + 3 + (int)((h >> 8) % 14);
                rect(b, px, py, 2, 1, (h >> 16) & 1 ? 0x3B4A6C : 0x26304A);
            }
        }
    // partida: placa verde
    rect(b, X0 + 3, Y0 + 3, CELL - 6, CELL - 6, 0x2E8B57);
    rect(b, X0 + 3, Y0 + 3, CELL - 6, 1, 0x7CE0A0);
    rect(b, X0 + 3, Y0 + 3, 1, CELL - 6, 0x7CE0A0);
    // sombras das paredes (para baixo e para a direita) e depois as paredes
    for (int pass = 0; pass < 2; pass++)
        for (int j = 0; j < N; j++)
            for (int i = 0; i < N; i++) {
                int x = X0 + i * CELL, y = Y0 + j * CELL;
                uint8_t w = s_w[j][i];
                if (w & WN) {
                    if (pass) stone(b, x - HW, y - HW, CELL + 2 * HW, 2 * HW);
                    else shade(b, x - HW + 2, y + HW, CELL + 2 * HW, 2);
                }
                if (w & WWEST) {
                    if (pass) stone(b, x - HW, y - HW, 2 * HW, CELL + 2 * HW);
                    else shade(b, x + HW, y - HW + 2, 2, CELL + 2 * HW);
                }
                if (i == N - 1 && (w & WE)) {
                    if (pass) stone(b, x + CELL - HW, y - HW, 2 * HW, CELL + 2 * HW);
                }
                if (j == N - 1 && (w & WS)) {
                    if (pass) stone(b, x - HW, y + CELL - HW, CELL + 2 * HW, 2 * HW);
                }
            }
    // pilares nos cruzamentos (cobrem as juntas das paredes)
    for (int j = 0; j <= N; j++)
        for (int i = 0; i <= N; i++) {
            int x = X0 + i * CELL - HW - 1, y = Y0 + j * CELL - HW - 1;
            rect(b, x, y, 2 * HW + 2, 2 * HW + 2, C_STONE);
            rect(b, x, y, 2 * HW + 2, 1, C_HI);
            rect(b, x, y, 1, 2 * HW + 2, C_HI);
            rect(b, x, y + 2 * HW + 1, 2 * HW + 2, 1, C_LO);
            rect(b, x + 2 * HW + 1, y, 1, 2 * HW + 2, C_LO);
        }
}

// ---------------------------------------------------------------------------------------- jogo

void maze_new(uint32_t seed, float ax, float ay)
{
    s_rng = seed ? seed : 0x9E3779B9u;
    for (int i = 0; i < 8; i++) rnd();
    generate();
    if (!s_bg) s_bg = heap_caps_malloc(W * H * 2, MALLOC_CAP_SPIRAM);
    if (s_bg) {
        anim_out16(s_bg, true);
        draw_bg();
    }
    s_bx = X0 + CELL / 2.0f;
    s_by = Y0 + CELL / 2.0f;
    s_vx = s_vy = 0;
    s_ax0 = ax;
    s_ay0 = ay;
    s_moving = s_won = s_record = false;
    s_t = s_t_won = 0;
    s_best = store_get("mz_best", 0);
}

void maze_level(float ax, float ay)
{
    s_ax0 = ax;
    s_ay0 = ay;
}

static float s_impact;

static void collide_rect(float x0, float y0, float x1, float y1)
{
    float qx = s_bx < x0 ? x0 : s_bx > x1 ? x1 : s_bx;
    float qy = s_by < y0 ? y0 : s_by > y1 ? y1 : s_by;
    float dx = s_bx - qx, dy = s_by - qy, d2 = dx * dx + dy * dy;
    if (d2 >= BALL_R * BALL_R) return;
    float nx, ny, push;
    if (d2 > 1e-6f) {
        float d = sqrtf(d2);
        nx = dx / d;
        ny = dy / d;
        push = BALL_R - d;
    } else {   // o centro entrou na parede: sai pelo lado mais perto
        float l = s_bx - x0, r = x1 - s_bx, t = s_by - y0, b = y1 - s_by;
        float m = fminf(fminf(l, r), fminf(t, b));
        nx = m == l ? -1 : m == r ? 1 : 0;
        ny = m == t ? -1 : m == b ? 1 : 0;
        push = m + BALL_R;
    }
    s_bx += nx * push;
    s_by += ny * push;
    float vn = s_vx * nx + s_vy * ny;
    if (vn < 0) {
        if (-vn > s_impact) s_impact = -vn;
        s_vx -= (1 + BOUNCE) * vn * nx;
        s_vy -= (1 + BOUNCE) * vn * ny;
    }
}

static void collide(void)
{
    int ci = (int)floorf((s_bx - X0) / CELL), cj = (int)floorf((s_by - Y0) / CELL);
    for (int j = cj - 1; j <= cj + 1; j++)
        for (int i = ci - 1; i <= ci + 1; i++) {
            if (i < 0 || j < 0 || i >= N || j >= N) continue;
            float x = X0 + i * CELL, y = Y0 + j * CELL;
            uint8_t w = s_w[j][i];
            if (w & WN) collide_rect(x - HW, y - HW, x + CELL + HW, y + HW);
            if (w & WS) collide_rect(x - HW, y + CELL - HW, x + CELL + HW, y + CELL + HW);
            if (w & WWEST) collide_rect(x - HW, y - HW, x + HW, y + CELL + HW);
            if (w & WE) collide_rect(x + CELL - HW, y - HW, x + CELL + HW, y + CELL + HW);
        }
    for (int j = cj - 1; j <= cj + 2; j++)   // pilares
        for (int i = ci - 1; i <= ci + 2; i++) {
            if (i < 0 || j < 0 || i > N || j > N) continue;
            float x = X0 + i * CELL, y = Y0 + j * CELL;
            collide_rect(x - HW - 1, y - HW - 1, x + HW + 1, y + HW + 1);
        }
    // nunca sair do tabuleiro
    if (s_bx < X0 + HW + BALL_R) s_bx = X0 + HW + BALL_R;
    if (s_by < Y0 + HW + BALL_R) s_by = Y0 + HW + BALL_R;
    if (s_bx > X0 + N * CELL - HW - BALL_R) s_bx = X0 + N * CELL - HW - BALL_R;
    if (s_by > Y0 + N * CELL - HW - BALL_R) s_by = Y0 + N * CELL - HW - BALL_R;
}

int maze_step(float dt, float ax, float ay, float *bump)
{
    s_clock += dt;
    if (dt > 0.05f) dt = 0.05f;
    float gx = X0 + s_gi * CELL + CELL / 2.0f, gy = Y0 + s_gj * CELL + CELL / 2.0f;
    if (s_won) {   // a bola rola para o centro do portal
        s_bx += (gx - s_bx) * fminf(1, dt * 6);
        s_by += (gy - s_by) * fminf(1, dt * 6);
        return 0;
    }
    // ax, ay: inclinação a partir do nível, já nos eixos do ecrã (games.h); a bola cai para onde o cubo inclina
    float dax = ax, day = ay;
    if (fabsf(dax) < 0.25f) dax = 0;   // ruído do sensor parado
    if (fabsf(day) < 0.25f) day = 0;
    s_vx += dax * GRAV * dt;
    s_vy += day * GRAV * dt;
    float k = 1 - FRICTION * dt;
    s_vx *= k;
    s_vy *= k;
    float sp = sqrtf(s_vx * s_vx + s_vy * s_vy);
    if (sp > VMAX) {
        s_vx *= VMAX / sp;
        s_vy *= VMAX / sp;
        sp = VMAX;
    }
    if (!s_moving && sp > 15) s_moving = true;
    if (s_moving) s_t += dt;
    int steps = (int)ceilf(sp * dt / 1.5f);
    if (steps < 1) steps = 1;
    if (steps > 16) steps = 16;
    float h = dt / steps;
    s_impact = 0;
    for (int i = 0; i < steps; i++) {
        s_bx += s_vx * h;
        s_by += s_vy * h;
        collide();
    }
    int ev = 0;
    if (s_impact > 90 && bump) {
        *bump = s_impact;
        ev |= MAZE_EV_BUMP;
    }
    if (hypotf(s_bx - gx, s_by - gy) < 7) {
        s_won = true;
        s_t_won = s_clock;
        int cs = (int)lroundf(s_t * 100);
        s_record = s_best == 0 || cs < s_best;
        if (s_record) {
            s_best = cs;
            store_set("mz_best", cs);
        }
        ev |= MAZE_EV_WIN;
    }
    return ev;
}

void maze_debug(float *o)   // ax0, ay0, bx, by, vx, vy (diagnóstico)
{
    o[0] = s_ax0; o[1] = s_ay0; o[2] = s_bx; o[3] = s_by; o[4] = s_vx; o[5] = s_vy;
}

float maze_time(void) { return s_t; }
bool maze_won(void) { return s_won; }
float maze_won_age(void) { return s_won ? s_clock - s_t_won : -1; }
int maze_best_cs(void) { return s_best; }
bool maze_record(void) { return s_record; }

// ---------------------------------------------------------------------------------------- quadro

static void put(uint16_t *b, int x, int y, uint32_t c)
{
    if (x >= 0 && y >= 0 && x < W && y < H) b[y * W + x] = c565(c);
}

static void ball(uint16_t *b, float cx, float cy, float r)
{
    // sombra
    int ir = (int)ceilf(r);
    for (int dy = -ir; dy <= ir; dy++)
        for (int dx = -ir; dx <= ir; dx++) {
            if (dx * dx + dy * dy > r * r) continue;
            int x = (int)lroundf(cx) + dx + 3, y = (int)lroundf(cy) + dy + 4;
            if (x >= 0 && y >= 0 && x < W && y < H) b[y * W + x] = dark2(b[y * W + x]);
        }
    // esfera de metal: luz de cima à esquerda, reflexo, contorno escuro (16 bits: poucos tons)
    const float lx = -0.48f, ly = -0.6f, lz = 0.64f;
    for (int dy = -ir; dy <= ir; dy++)
        for (int dx = -ir; dx <= ir; dx++) {
            float nx = dx / r, ny = dy / r, q = nx * nx + ny * ny;
            if (q > 1) continue;
            int x = (int)lroundf(cx) + dx, y = (int)lroundf(cy) + dy;
            if (q > 0.78f) {
                put(b, x, y, 0x1A1F2B);
                continue;
            }
            float nz = sqrtf(1 - q), d = nx * lx + ny * ly + nz * lz;
            if (d < 0) d = 0;
            float sp = powf(d, 24);   // reflexo: só onde a superfície olha quase direto para a luz
            float v = 0.22f + 0.78f * d;
            v = floorf(v * 5) / 5;                       // bandas de cor (aspeto 16 bits)
            uint32_t c = mixc(0x2A3446, 0xC9D3E0, v);
            if (sp > 0.45f) c = 0xFFFFFF;
            put(b, x, y, c);
        }
}

static void portal(uint16_t *b, float t)
{
    int cx = X0 + s_gi * CELL + CELL / 2, cy = Y0 + s_gj * CELL + CELL / 2;
    float pulse = 0.5f + 0.5f * sinf(t * 5);
    for (int dy = -8; dy <= 8; dy++)
        for (int dx = -8; dx <= 8; dx++) {
            float d = sqrtf((float)(dx * dx + dy * dy));
            if (d > 7.5f) continue;
            uint32_t c;
            if (d < 3.5f) c = 0x120A20;                                    // buraco
            else if (d < 5.5f) c = mixc(0xB8860B, 0xFFE27A, pulse);          // aro dourado
            else c = mixc(0x5A3E8A, 0xC77DFF, pulse * (7.5f - d) / 2);      // brilho
            put(b, cx + dx, cy + dy, c);
        }
    // faíscas a rodar à volta
    for (int k = 0; k < 4; k++) {
        float a = t * 2.4f + k * 1.5708f;
        int x = cx + (int)lroundf(cosf(a) * 9), y = cy + (int)lroundf(sinf(a) * 9);
        put(b, x, y, 0xFFF3B0);
        put(b, x + 1, y, 0xFFD24A);
    }
}

static void banner(uint16_t *b, const char *l1, const char *l2, uint32_t c1)
{
    int w1 = pfont_width(l1, 4), w2 = l2 ? pfont_width(l2, 3) : 0, bw = (w1 > w2 ? w1 : w2) + 40;
    int bh = l2 ? 84 : 52, x = (W - bw) / 2, y = (H - bh) / 2;
    rect(b, x - 3, y - 3, bw + 6, bh + 6, 0x0B0E1A);
    rect(b, x, y, bw, bh, 0x2A2350);
    rect(b, x, y, bw, 2, 0xC9BCF2);
    rect(b, x, y + bh - 2, bw, 2, 0x463B73);
    pfont_draw((uint32_t *)b, W, H, W, l1, (W - w1) / 2, y + 12, 4, c1, 0x0B0E1A, -1);
    if (l2) pfont_draw((uint32_t *)b, W, H, W, l2, (W - w2) / 2, y + 52, 3, 0xE8F0FF, 0x0B0E1A, -1);
}

void maze_draw(uint16_t *buf, float t)
{
    if (!s_bg) return;
    memcpy(buf, s_bg, W * H * 2);
    portal(buf, t);
    float age = maze_won_age();
    float r = BALL_R;
    if (age >= 0) r = BALL_R * fmaxf(0, 1 - age * 1.2f);   // cai no portal
    if (r > 0.6f) ball(buf, s_bx, s_by, r);
    if (age >= 0.4f) {
        char l2[40];
        int cs = (int)lroundf(s_t * 100);
        snprintf(l2, sizeof(l2), "%d:%02d,%02d%s", cs / 6000, cs / 100 % 60, cs % 100, s_record ? "  RECORDE" : "");
        banner(buf, "CHEGOU!", l2, 0xFFE27A);
    } else if (!s_moving && fmodf(t, 1.6f) < 1.1f) {
        banner(buf, "INCLINE O CUBO", NULL, 0x7CE0A0);
    }
}

// ---------------------------------------------------------------------------------------- módulo de jogo

static int64_t s_bump_t;
static float s_since_bump = 1;

static void mz_start(uint32_t seed)
{
    maze_new(seed, 0, 0);
}

static void mz_step(const game_in_t *in)
{
    float bump = 0;
    int ev = maze_step(in->dt, in->tx, in->ty, &bump);
    s_since_bump += in->dt;
    if ((ev & MAZE_EV_BUMP) && s_since_bump > 0.06f) {   // "toc" na parede, mais agudo quanto mais forte
        s_since_bump = 0;
        audio_tone(140 + (int)fminf(bump, 400) / 2, 14, 0);
    }
    if (ev & MAZE_EV_WIN) {   // fanfarra
        static const int16_t F[] = {523, 659, 784, 1047};
        for (int i = 0; i < 4; i++) audio_tone(F[i], i == 3 ? 260 : 110, 0);
        if (s_record) { audio_tone(0, 60, 0); audio_tone(1319, 120, 0); audio_tone(1568, 260, 0); }
    }
    if (maze_won_age() > 4.0f) maze_new(rnd() ^ (uint32_t)(s_clock * 1000), 0, 0);   // outro labirinto
    (void)s_bump_t;
}

static void fmt_cs(char *o, size_t n, int cs)
{
    snprintf(o, n, "%d:%02d,%d", cs / 6000, cs / 100 % 60, cs % 100 / 10);
}

static void mz_status(char *o, size_t n)
{
    char a[16], b[16];
    fmt_cs(a, sizeof(a), (int)lroundf(s_t * 100));
    if (s_best) {
        fmt_cs(b, sizeof(b), s_best);
        snprintf(o, n, "%s  REC %s", a, b);
    } else {
        snprintf(o, n, "%s", a);
    }
}

const game_t GAME_MAZE = {"labirinto", "Labirinto", true, false, mz_start, mz_step, maze_draw, mz_status};
