// Box SNN (ver snn.h): simulação e desenho. Modelo:
//   dv/dt = (I0 - v) / tau + ruído; v >= 1 -> disparo, v = 0, refratário 120 ms (I0 > 1: cada neurónio oscila sozinho)
//   impulso do vizinho j: v_i += eps * w_ji * (1 - d/R)
//   STDP com traços (tau 120 ms): ao disparar j, w_ij += A+ * pre_i (i antes de j) e w_ji -= A- * post_i
//   palmas regulares: I0 ajusta-se ao período das palmas
#include "snn.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "anim.h"
#include "esp_heap_caps.h"
#include "esp_random.h"
#include "esp_timer.h"
#include "sd.h"
#include "store.h"

#define DT 0.01f
#define THR 1.0f
#define NPL 320            // impulsos visíveis em simultâneo
#define NEV 2048           // disparos guardados (4 s)
#define NHIST 240          // sincronia: 60 s a cada 0,25 s
#define WFILE "snn_pesos.txt"

typedef struct {
    float x, y, vx, vy, tx, ty;   // posição, velocidade, alvo (depois de sacudir)
    float v, I0, lit, ref, pre, post;
    float go;                     // > 0: a caminho do alvo
    uint8_t hue;
} nrn_t;

static const uint32_t PAL[8] = {0x5FD7FF, 0xFF6FB8, 0xC9F56B, 0xFFB24A, 0xB58CFF, 0xFF7A6B, 0x6BFFD2, 0xFFE36B};

static snn_par_t P = {.N = 56, .eps = 0.35f, .aplus = 0.02f, .aminus = 0.012f, .tau = 1.0f, .noise = 0.012f, .R = 92};
static nrn_t *s_n;
static float *s_w;                 // pesos N x N (linha = origem), na PSRAM
static int N;
static float s_t, s_learnT, s_rs;
static struct { uint8_t a, b; float t0, w; } s_pl[NPL];
static int s_npl;
static struct { float t; uint8_t i; } s_ev[NEV];
static int s_evh, s_evn;            // anel de disparos
static float s_hist[NHIST];
static int s_nh;
static float s_hist_t;
static float s_claps[8];
static int s_nclaps;
static int64_t s_cpu_us, s_cpu_t0; // tempo de CPU na rede (medido)
static float s_cpu_pct;
static int s_steps, s_steps_ps;
static uint32_t s_rng = 12345;

static float frand(void)
{
    s_rng = s_rng * 1664525u + 1013904223u;
    return (s_rng >> 8) / 16777216.0f;
}

static inline float clampf(float v, float a, float b) { return v < a ? a : v > b ? b : v; }

// ------------------------------------------------------------------------------------------ rede

static void place_random(void)
{
    for (int i = 0; i < N; i++) {
        nrn_t *p = &s_n[i];
        p->x = 24 + frand() * (SNN_W - 48);
        p->y = 40 + frand() * (SNN_H - 70);
        p->vx = (frand() - .5f) * 12;
        p->vy = (frand() - .5f) * 12;
        p->v = frand();
        p->I0 = 1.25f + (frand() - .5f) * 0.06f;
        p->lit = p->ref = p->pre = p->post = p->go = 0;
        p->hue = i % 8;
    }
}

static void weights_default(void)
{
    for (int i = 0; i < N * N; i++) s_w[i] = 0.25f;
}

// pesos do cartão ("N <n>" e depois N*N bytes em hexadecimal); só se o N coincidir
static void weights_load(void)
{
    char *txt = sd_read_text(WFILE, 64 + 2 * SNN_MAX * SNN_MAX + 16);
    if (!txt) return;
    int n = 0, off = 0;
    if (sscanf(txt, "N %d\n%n", &n, &off) == 1 && n == N && (int)strlen(txt + off) >= 2 * N * N) {
        const char *h = txt + off;
        for (int i = 0; i < N * N; i++) {
            unsigned v = 0;
            sscanf(h + 2 * i, "%2x", &v);
            s_w[i] = v / 255.0f;
        }
    }
    free(txt);
}

char *snn_weights_text(void)
{
    if (!s_w) return NULL;
    char *t = heap_caps_malloc(32 + 2 * N * N + 2, MALLOC_CAP_SPIRAM);
    if (!t) return NULL;
    int k = snprintf(t, 32, "N %d\n", N);
    static const char HX[] = "0123456789abcdef";
    for (int i = 0; i < N * N; i++) {
        int v = (int)lroundf(clampf(s_w[i], 0, 1) * 255);
        t[k++] = HX[v >> 4];
        t[k++] = HX[v & 15];
    }
    t[k++] = '\n';
    t[k] = '\0';
    return t;
}

static void params_load(void)
{
    P.N = store_get("snn_N", 56);
    if (P.N < 16 || P.N > SNN_MAX) P.N = 56;
    P.eps = store_get("snn_eps", 350) / 1000.0f;
    P.aplus = store_get("snn_ap", 20) / 1000.0f;
    P.aminus = store_get("snn_am", 12) / 1000.0f;
    P.tau = store_get("snn_tau", 1000) / 1000.0f;
    P.noise = store_get("snn_noise", 12) / 1000.0f;
    P.R = store_get("snn_R", 92);
    P.vbar = store_get("snn_vbar", 0);
}

static void params_save(void)
{
    store_set("snn_N", P.N);
    store_set("snn_eps", lroundf(P.eps * 1000));
    store_set("snn_ap", lroundf(P.aplus * 1000));
    store_set("snn_am", lroundf(P.aminus * 1000));
    store_set("snn_tau", lroundf(P.tau * 1000));
    store_set("snn_noise", lroundf(P.noise * 1000));
    store_set("snn_R", lroundf(P.R));
    store_set("snn_vbar", P.vbar);
}

bool snn_open(void)
{
    if (s_n) return true;
    params_load();
    N = P.N;
    s_n = heap_caps_calloc(SNN_MAX, sizeof(nrn_t), MALLOC_CAP_SPIRAM);
    s_w = heap_caps_malloc(SNN_MAX * SNN_MAX * sizeof(float), MALLOC_CAP_SPIRAM);
    if (!s_n || !s_w) {
        snn_close();
        return false;
    }
    s_rng = esp_random();
    place_random();
    weights_default();
    weights_load();
    s_t = 0;
    s_npl = s_evn = s_evh = s_nh = s_nclaps = 0;
    s_learnT = 0;
    s_cpu_t0 = esp_timer_get_time();
    s_cpu_us = 0;
    return true;
}

void snn_close(void)
{
    if (s_n) params_save();
    heap_caps_free(s_n);
    heap_caps_free(s_w);
    s_n = NULL;
    s_w = NULL;
}

void snn_get(snn_par_t *p) { *p = P; }

void snn_set(const snn_par_t *p)
{
    int oldN = P.N;
    P = *p;
    if (P.N < 16) P.N = 16;
    if (P.N > SNN_MAX) P.N = SNN_MAX;
    if (s_n && P.N != oldN) {   // outro tamanho: rede nova
        N = P.N;
        place_random();
        weights_default();
        s_npl = s_evn = s_evh = 0;
    }
    params_save();
}

void snn_forget(void)
{
    if (!s_n) return;
    weights_default();
    s_learnT = 0;
    for (int i = 0; i < N; i++) s_n[i].I0 = 1.25f + (frand() - .5f) * 0.06f;
}

static float near(int i, int j)
{
    float dx = s_n[i].x - s_n[j].x, dy = s_n[i].y - s_n[j].y, d2 = dx * dx + dy * dy;
    if (d2 >= P.R * P.R) return 0;
    return 1 - sqrtf(d2) / P.R;
}

static float sync_now(void)   // parâmetro de ordem de Kuramoto, fase = v/limiar
{
    float c = 0, s = 0;
    for (int i = 0; i < N; i++) {
        float a = 2 * (float)M_PI * clampf(s_n[i].v, 0, 1);
        c += cosf(a);
        s += sinf(a);
    }
    return sqrtf(c * c + s * s) / N;
}

static void step(void)
{
    const float decay = expf(-DT / 0.12f), dl = expf(-DT / 0.18f);
    int spk[SNN_MAX], ns = 0;
    for (int i = 0; i < N; i++) {
        nrn_t *p = &s_n[i];
        p->lit *= dl;
        p->pre *= decay;
        p->post *= decay;
        // movimento: a caminho do alvo (depois de sacudir) ou um passeio lento
        if (p->go > 0) {
            p->go -= DT;
            p->x += (p->tx - p->x) * DT * 3.5f;
            p->y += (p->ty - p->y) * DT * 3.5f;
        } else {
            p->vx += (frand() - .5f) * 16 * DT;
            p->vy += (frand() - .5f) * 16 * DT;
            p->vx *= 0.99f;
            p->vy *= 0.99f;
            p->x += p->vx * DT;
            p->y += p->vy * DT;
            if (p->x < 16 || p->x > SNN_W - 16) p->vx = -p->vx, p->x = clampf(p->x, 16, SNN_W - 16);
            if (p->y < 34 || p->y > SNN_H - 16) p->vy = -p->vy, p->y = clampf(p->y, 34, SNN_H - 16);
        }
        if (p->ref > 0) {
            p->ref -= DT;
            continue;
        }
        p->v += DT * (p->I0 - p->v) / P.tau + (frand() - .5f) * P.noise;
        if (p->v >= THR) spk[ns++] = i;
    }
    for (int s = 0; s < ns; s++) {
        int j = spk[s];
        nrn_t *q = &s_n[j];
        q->v = 0;
        q->ref = 0.12f;
        q->lit = 1;
        s_ev[(s_evh + s_evn) % NEV].t = s_t;
        s_ev[(s_evh + s_evn) % NEV].i = j;
        if (s_evn < NEV) s_evn++;
        else s_evh = (s_evh + 1) % NEV;
        for (int i = 0; i < N; i++) {   // STDP
            if (i == j) continue;
            float *a = &s_w[i * N + j], *b = &s_w[j * N + i];
            *a = clampf(*a + P.aplus * s_n[i].pre, 0, 1);
            *b = clampf(*b - P.aminus * s_n[i].post, 0, 1);
        }
        q->pre += 1;
        q->post += 1;
        for (int i = 0; i < N; i++) {   // impulso aos vizinhos
            if (i == j) continue;
            float k = near(j, i);
            if (k <= 0) continue;
            float w = s_w[j * N + i] * k;
            if (s_n[i].ref <= 0) s_n[i].v += P.eps * w;
            if (w > 0.06f && s_npl < NPL) {
                s_pl[s_npl].a = j;
                s_pl[s_npl].b = i;
                s_pl[s_npl].t0 = s_t;
                s_pl[s_npl].w = w;
                s_npl++;
            }
        }
    }
    if (s_learnT > 0) {
        float target = 1.0f / (1.0f - expf(-s_learnT / P.tau));
        for (int i = 0; i < N; i++) s_n[i].I0 += (target - s_n[i].I0) * DT * 0.25f;
    }
    // impulsos visíveis que já chegaram
    int k = 0;
    for (int i = 0; i < s_npl; i++)
        if (s_t - s_pl[i].t0 < 0.22f) s_pl[k++] = s_pl[i];
    s_npl = k;
    while (s_evn && s_ev[s_evh].t < s_t - 4) {
        s_evh = (s_evh + 1) % NEV;
        s_evn--;
    }
    s_rs += (sync_now() - s_rs) * DT * 1.5f;
    s_hist_t += DT;
    if (s_hist_t >= 0.25f) {
        s_hist_t = 0;
        if (s_nh < NHIST) s_hist[s_nh++] = s_rs;
        else {
            memmove(s_hist, s_hist + 1, sizeof(float) * (NHIST - 1));
            s_hist[NHIST - 1] = s_rs;
        }
    }
    s_t += DT;
    s_steps++;
}

void snn_update(float now)
{
    if (!s_n) return;
    int64_t t0 = esp_timer_get_time();
    int n = 0;
    while (s_t < now && n < 20) {   // no máximo 0,2 s por chamada (se ficar para trás, salta)
        step();
        n++;
    }
    if (s_t < now - 0.2f) s_t = now;
    int64_t t1 = esp_timer_get_time();
    s_cpu_us += t1 - t0;
    if (t1 - s_cpu_t0 >= 1000000) {   // CPU medida: tempo na rede por segundo de relógio
        s_cpu_pct = s_cpu_us * 100.0f / (t1 - s_cpu_t0);
        s_steps_ps = s_steps;
        s_steps = 0;
        s_cpu_us = 0;
        s_cpu_t0 = t1;
    }
}

void snn_touch(int x, int y)
{
    if (!s_n) return;
    for (int i = 0; i < N; i++) {
        nrn_t *p = &s_n[i];
        float d = hypotf(p->x - x, p->y - y);
        if (d < 100) {
            p->v += 0.7f * (1 - d / 100);
            p->vx += (x - p->x) * 0.15f;
            p->vy += (y - p->y) * 0.15f;
        }
    }
}

void snn_clap(void)
{
    if (!s_n) return;
    float now = s_t;
    if (s_nclaps == 8) {
        memmove(s_claps, s_claps + 1, sizeof(float) * 7);
        s_nclaps--;
    }
    s_claps[s_nclaps++] = now;
    int a = 0;   // só as dos últimos 6 s
    while (a < s_nclaps && now - s_claps[a] > 6) a++;
    int n = s_nclaps - a;
    if (n >= 4) {   // intervalos parecidos: período aprendido
        float m = 0, dv = 0;
        for (int i = a + 1; i < s_nclaps; i++) m += s_claps[i] - s_claps[i - 1];
        m /= n - 1;
        for (int i = a + 1; i < s_nclaps; i++) dv += powf(s_claps[i] - s_claps[i - 1] - m, 2);
        dv = sqrtf(dv / (n - 1));
        if (m > 0.35f && m < 3 && dv < m * 0.2f) s_learnT = s_learnT > 0 ? s_learnT * 0.6f + m * 0.4f : m;
    }
    for (int i = 0; i < N; i++)
        if (s_n[i].ref <= 0) s_n[i].v += 0.45f;
}

void snn_shake(void)
{
    if (!s_n) return;
    // grelha que cobre a área por igual, com um pequeno desvio, atribuída por ordem aleatória
    int cols = (int)ceilf(sqrtf(N * (float)SNN_W / (SNN_H - 50))), rows = (N + cols - 1) / cols;
    float cw = (SNN_W - 40) / (float)cols, ch = (SNN_H - 70) / (float)rows;
    int ord[SNN_MAX];
    for (int i = 0; i < N; i++) ord[i] = i;
    for (int i = N - 1; i > 0; i--) {
        int j = (int)(frand() * (i + 1));
        int tmp = ord[i];
        ord[i] = ord[j];
        ord[j] = tmp;
    }
    for (int k = 0; k < N; k++) {
        nrn_t *p = &s_n[ord[k]];
        int c = k % cols, r = k / cols;
        p->tx = 20 + (c + 0.5f + (frand() - .5f) * 0.5f) * cw;
        p->ty = 44 + (r + 0.5f + (frand() - .5f) * 0.5f) * ch;
        p->go = 1.6f;
        p->vx = p->vy = 0;
        p->v = frand();
    }
    for (int i = 0; i < N * N; i++) s_w[i] *= 0.92f;
}

// ------------------------------------------------------------------------------------------ desenho

static uint16_t *B;   // buffer RGB565, SNN_W x SNN_H

static inline uint16_t c565(uint32_t c)
{
    return (uint16_t)((((c >> 16) & 0xF8) << 8) | (((c >> 8) & 0xFC) << 3) | ((c & 0xFF) >> 3));
}

// soma (luz) com alfa 0..255
static inline void add(int x, int y, uint32_t c, int a)
{
    if ((unsigned)x >= SNN_W || (unsigned)y >= SNN_H || a <= 0) return;
    uint16_t *q = &B[y * SNN_W + x];
    int r = (*q >> 11) + ((((c >> 16) & 255) * a) >> 11);
    int g = ((*q >> 5) & 63) + ((((c >> 8) & 255) * a) >> 10);
    int b = (*q & 31) + (((c & 255) * a) >> 11);
    *q = (uint16_t)((r > 31 ? 31 : r) << 11 | (g > 63 ? 63 : g) << 5 | (b > 31 ? 31 : b));
}

static void rect(int x, int y, int w, int h, uint32_t c)
{
    uint16_t v = c565(c);
    for (int j = y; j < y + h; j++)
        if ((unsigned)j < SNN_H)
            for (int i = x; i < x + w; i++)
                if ((unsigned)i < SNN_W) B[j * SNN_W + i] = v;
}

static void line(float x0, float y0, float x1, float y1, uint32_t c, int a)
{
    int n = (int)fmaxf(fabsf(x1 - x0), fabsf(y1 - y0));
    if (n <= 0) return;
    for (int i = 0; i <= n; i += 1) add((int)(x0 + (x1 - x0) * i / n), (int)(y0 + (y1 - y0) * i / n), c, a);
}

static void glow(int x, int y, int r, uint32_t c, float a)
{
    for (int dy = -r; dy <= r; dy++)
        for (int dx = -r; dx <= r; dx++) {
            int d2 = dx * dx + dy * dy;
            if (d2 > r * r) continue;
            float k = 1 - sqrtf((float)d2) / r;
            add(x + dx, y + dy, c, (int)(a * k * k * 255));
        }
}

static void text(const char *s, int x, int y, int sc, uint32_t col)
{
    pfont_draw((uint32_t *)B, SNN_W, SNN_H, SNN_W, s, x, y, sc, col, 0x000000, -1);
}

static void draw_net(void)
{
    memset(B, 0, SNN_W * SNN_H * 2);
    // ligações: ténues, pela força efetiva (peso aprendido x proximidade)
    for (int i = 0; i < N; i++)
        for (int j = i + 1; j < N; j++) {
            float k = near(i, j);
            if (k <= 0) continue;
            float w = fmaxf(s_w[i * N + j], s_w[j * N + i]) * k;
            if (w < 0.05f) continue;
            line(s_n[i].x, s_n[i].y, s_n[j].x, s_n[j].y, 0xA0DCFF, (int)(w * 90));
        }
    // impulsos a percorrer as ligações (cor de quem disparou)
    for (int i = 0; i < s_npl; i++) {
        float u = (s_t - s_pl[i].t0) / 0.22f;
        nrn_t *a = &s_n[s_pl[i].a], *b = &s_n[s_pl[i].b];
        int x = (int)(a->x + (b->x - a->x) * u), y = (int)(a->y + (b->y - a->y) * u);
        uint32_t c = PAL[a->hue];
        add(x, y, c, 220);
        add(x + 1, y, c, 140);
        add(x, y + 1, c, 140);
    }
    // neurónios: ponto da sua cor, brilho quando dispara; potencial em barra (opcional)
    for (int i = 0; i < N; i++) {
        nrn_t *p = &s_n[i];
        uint32_t c = PAL[p->hue];
        int x = (int)p->x, y = (int)p->y;
        if (p->lit > 0.02f) glow(x, y, 12, c, p->lit * 0.9f);
        for (int dy = -1; dy <= 1; dy++)
            for (int dx = -1; dx <= 1; dx++) add(x + dx, y + dy, c, 90 + (int)(p->lit * 165));
        if (P.vbar) {
            int w = (int)(clampf(p->v, 0, 1) * 10);
            rect(x - 5, y + 6, 10, 2, 0x26313E);
            rect(x - 5, y + 6, w, 2, 0xFFB24A);
        }
    }
    // topo: sincronia e disparos
    char b[48];
    int rate = s_evn / 4;
    snprintf(b, sizeof(b), "SINCRONIA %d%%  DISPAROS/S %d", (int)lroundf(s_rs * 100), rate);
    text(b, 16, 10, 2, 0x8A97A8);
    if (s_learnT > 0) {
        snprintf(b, sizeof(b), "RITMO %d,%02dS", (int)s_learnT, (int)(s_learnT * 100) % 100);
        text(b, SNN_W - 16 - pfont_width(b, 2), 10, 2, 0xFFB24A);
    }
}

static void draw_data(void)
{
    memset(B, 0, SNN_W * SNN_H * 2);
    char b[48];
    // matriz de pesos (ordem pela posição: vizinhos junto à diagonal)
    text("PESOS", 16, 8, 2, 0x8A97A8);
    int ord[SNN_MAX];
    for (int i = 0; i < N; i++) ord[i] = i;
    for (int i = 1; i < N; i++)   // ordenar por x
        for (int j = i; j > 0 && s_n[ord[j]].x + s_n[ord[j]].y * 0.25f < s_n[ord[j - 1]].x + s_n[ord[j - 1]].y * 0.25f; j--) {
            int t = ord[j];
            ord[j] = ord[j - 1];
            ord[j - 1] = t;
        }
    const int MX = 16, MY = 28, MS = 200;
    for (int py = 0; py < MS; py++) {
        int r = py * N / MS;
        uint16_t *row = &B[(MY + py) * SNN_W + MX];
        for (int pxx = 0; pxx < MS; pxx++) {
            float w = s_w[ord[r] * N + ord[pxx * N / MS]];
            int R = 11 + (int)(w * 190), G = 15 + (int)(w * 230), Bc = 22 + (int)(w * 85);
            row[pxx] = (uint16_t)((R & 0xF8) << 8 | (G & 0xFC) << 3 | Bc >> 3);
        }
    }
    // sincronia no último minuto
    text("SINCRONIA 60S", 232, 8, 2, 0x8A97A8);
    const int SX = 232, SY = 28, SW = 232, SH = 90;
    rect(SX, SY, SW, SH, 0x0B0F16);
    rect(SX, SY + SH / 2, SW, 1, 0x1A2230);
    for (int i = 1; i < s_nh; i++) {
        int x0 = SX + SW - (s_nh - i) * SW / NHIST, x1 = SX + SW - (s_nh - 1 - i) * SW / NHIST;
        int y0 = SY + SH - 3 - (int)(s_hist[i - 1] * (SH - 6)), y1 = SY + SH - 3 - (int)(s_hist[i] * (SH - 6));
        line(x0, y0, x1, y1, 0xC9F56B, 255);
        line(x0, y0 + 1, x1, y1 + 1, 0xC9F56B, 160);
    }
    // processamento (medido)
    int act = 0;
    for (int i = 0; i < N; i++)
        for (int j = i + 1; j < N; j++)
            if (near(i, j) > 0) act += 2;
    int y = 130;
    struct { const char *k; char v[24]; } rows[6];
    snprintf(rows[0].v, 24, "%d", N), rows[0].k = "NEURONIOS";
    snprintf(rows[1].v, 24, "%d/%d", act, N * N - N), rows[1].k = "SINAPSES";
    snprintf(rows[2].v, 24, "%d,%dKB", N * N * 4 / 1024, (N * N * 4 % 1024) * 10 / 1024), rows[2].k = "PESOS";
    snprintf(rows[3].v, 24, "%d", s_evn / 4), rows[3].k = "DISPAROS/S";
    snprintf(rows[4].v, 24, "%d", s_steps_ps), rows[4].k = "PASSOS/S";
    snprintf(rows[5].v, 24, "%d,%02d%%", (int)s_cpu_pct, (int)(s_cpu_pct * 100) % 100), rows[5].k = "CPU MEDIDA";
    for (int i = 0; i < 6; i++, y += 18) {
        text(rows[i].k, 232, y, 2, 0x8A97A8);
        text(rows[i].v, 464 - pfont_width(rows[i].v, 2), y, 2, i == 5 ? 0xC9F56B : 0xE6EDF6);
    }
    // por dentro: impulsos dos últimos 4 s (uma linha por neurónio, na cor dele)
    snprintf(b, sizeof(b), "IMPULSOS 4S");
    text(b, 16, 246, 2, 0x8A97A8);
    const int RX = 16, RY = 264, RW = 448, RH = 150;
    rect(RX, RY, RW, RH, 0x0B0F16);
    for (int k = 1; k < 4; k++) rect(RX + RW * k / 4, RY, 1, RH, 0x1A2230);
    float rh = RH / (float)N;
    for (int e = 0; e < s_evn; e++) {
        int idx = (s_evh + e) % NEV, i = s_ev[idx].i;
        int x = RX + RW - (int)((s_t - s_ev[idx].t) / 4 * RW);
        int yy = RY + (int)(i * rh);
        int h = rh < 1 ? 1 : (int)rh;
        rect(x, yy, 2, h, PAL[s_n[i].hue]);
    }
}

void snn_draw(uint16_t *buf, int page, float now)
{
    (void)now;
    if (!s_n) return;
    B = buf;
    if (page == 1) draw_data();
    else draw_net();
}
