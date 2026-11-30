// Box SNN (ver snn.h): simulação e desenho. Modelo:
//   dv/dt = (I0 + I_sentido - v) / tau + ruído; v >= 1 -> disparo, v = 0, refratário 120 ms (I0 > 1: oscila sozinho)
//   impulso de j para i: v_i += eps * w_ji * k_ji   (k: na mesma população pela distância (1 - d/R); entre populações
//   pela ligação fixa da estrutura: sentido -> internos, internos -> sentido, sentido -> outro sentido)
//   STDP com traços (tau 120 ms): ao disparar j, w_ij += A+ * pre_i (i antes de j) e w_ji -= A- * post_i
//   palmas regulares: I0 ajusta-se ao período das palmas
// Populações: Audição (microfone), Tato (ecrã), Equilíbrio (acelerómetro) e Internos. Cada sentido
// recebe só o seu sensor e vive na sua zona do ecrã; as associações entre sentidos aprendem-se.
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
#define WFILE "snn_pesos3.txt"   // com populações (os formatos antigos não servem)

typedef struct {
    float x, y, vx, vy, tx, ty, hx, hy;   // posição, velocidade, alvo (depois de sacudir), casa na zona
    float v, I0, lit, ref, pre, post;
    float go;                             // > 0: a caminho do alvo
    uint8_t g;                            // população
} nrn_t;

// cor e nome de cada população; zona no ecrã (elipse: centro e raios)
static const uint32_t GCOL[SG_N] = {0x5FD7FF, 0xFF6FB8, 0xFFB24A, 0xB58CFF};
static const char *const GNAME[SG_N] = {"AUDICAO", "TATO", "EQUILIBRIO", "INTERNOS"};
static const struct { float cx, cy, rx, ry; } Z[SG_N] = {
    {104, 118, 80, 54}, {376, 118, 80, 54}, {240, 318, 96, 48}, {240, 198, 62, 50}};   // triângulo, internos ao centro

static snn_par_t P = {.N = 56, .eps = 0.35f, .aplus = 0.02f, .aminus = 0.012f, .tau = 1.0f, .noise = 0.012f, .R = 92};
static nrn_t *s_n;
static float *s_w;                 // pesos N x N (linha = origem), na PSRAM
static uint8_t *s_k;               // ligação fixa entre populações (0 nenhuma, 255 total); na mesma população: 1
static int N, s_ns;                // neurónios; por sentido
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
static float s_in[SG_N];            // nível de cada sentido (0..1)
static char s_txt[SG_N][24];        // leitura de cada sentido
static float s_gact[SG_N];          // atividade de cada população (disparos, a decair)
static float s_gw[SG_N][SG_N], s_gw0[SG_N][SG_N];   // peso médio entre populações (agora e no início)

static float frand(void)
{
    s_rng = s_rng * 1664525u + 1013904223u;
    return (s_rng >> 8) / 16777216.0f;
}

static inline float clampf(float v, float a, float b) { return v < a ? a : v > b ? b : v; }

// ------------------------------------------------------------------------------------------ rede

static int group_of(int i) { return i < SG_SENS * s_ns ? i / s_ns : SG_INT; }

// os sentidos ficam calados até o sensor os estimular (abaixo do limiar); os internos oscilam sozinhos
static float base_I0(int g)
{
    return g == SG_INT ? 1.25f + (frand() - .5f) * 0.06f : 0.5f + (frand() - .5f) * 0.06f;
}

static void zone_point(int g, float *x, float *y)   // ponto ao acaso dentro da zona (elipse)
{
    float a = frand() * 6.2832f, r = sqrtf(frand()) * 0.88f;
    *x = Z[g].cx + cosf(a) * Z[g].rx * r;
    *y = Z[g].cy + sinf(a) * Z[g].ry * r;
}

static void place_random(void)
{
    s_ns = (int)lroundf(N * 0.2f);   // 20% para cada sentido, o resto internos
    if (s_ns < 2) s_ns = 2;
    for (int i = 0; i < N; i++) {
        nrn_t *p = &s_n[i];
        p->g = (uint8_t)group_of(i);
        zone_point(p->g, &p->x, &p->y);
        p->hx = p->x;
        p->hy = p->y;
        p->vx = (frand() - .5f) * 12;
        p->vy = (frand() - .5f) * 12;
        p->v = frand();
        p->I0 = base_I0(p->g);
        p->lit = p->ref = p->pre = p->post = p->go = 0;
    }
    // estrutura entre populações (fixa): cada sentido liga-se a parte dos internos e estes de volta; os sentidos
    // ligam-se fracamente entre si (as vias das associações)
    for (int i = 0; i < N; i++)
        for (int j = 0; j < N; j++) {
            int gi = s_n[i].g, gj = s_n[j].g;
            uint8_t k = 0;
            if (i == j) k = 0;
            else if (gi == gj) k = 1;   // pela distância
            else if (gi != SG_INT && gj == SG_INT) k = frand() < 0.45f ? 230 : 0;
            else if (gi == SG_INT && gj != SG_INT) k = frand() < 0.25f ? 150 : 0;
            else k = frand() < 0.35f ? 200 : 0;   // sentido -> outro sentido
            s_k[i * N + j] = k;
        }
}

static float w_init(int i, int j)
{
    int gi = s_n[i].g, gj = s_n[j].g;
    if (gi == gj) return 0.25f;
    if (gj == SG_INT) return 0.35f;
    if (gi == SG_INT) return 0.06f;   // de volta aos sentidos: fraca (senão os internos punham-nos a todos em fase)
    return 0.04f;
}

static void group_weights(float out[SG_N][SG_N]);

static void weights_default(void)
{
    for (int i = 0; i < N; i++)
        for (int j = 0; j < N; j++) s_w[i * N + j] = s_k[i * N + j] ? w_init(i, j) : 0;
    group_weights(s_gw0);
}

// pesos do cartão ("N <n> S <seed>" e depois N*N bytes em hexadecimal); só se o N coincidir. A semente refaz a
// mesma estrutura (quem liga a quem) que os pesos aprenderam.
static uint32_t s_seed;
static void weights_load(void)
{
    char *txt = sd_read_text(WFILE, 64 + 2 * SNN_MAX * SNN_MAX + 16);
    if (!txt) return;
    int n = 0, off = 0;
    unsigned seed = 0;
    if (sscanf(txt, "N %d S %u\n%n", &n, &seed, &off) == 2 && n == N && (int)strlen(txt + off) >= 2 * N * N) {
        s_rng = s_seed = seed;
        place_random();
        weights_default();
        const char *h = txt + off;
        for (int i = 0; i < N * N; i++) {
            unsigned v = 0;
            sscanf(h + 2 * i, "%2x", &v);
            s_w[i] = s_k[i] ? v / 255.0f : 0;
        }
    }
    free(txt);
}

char *snn_weights_text(void)
{
    if (!s_w) return NULL;
    char *t = heap_caps_malloc(48 + 2 * N * N + 2, MALLOC_CAP_SPIRAM);
    if (!t) return NULL;
    int k = snprintf(t, 48, "N %d S %u\n", N, (unsigned)s_seed);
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

static void new_net(void)
{
    s_seed = esp_random();
    s_rng = s_seed;
    place_random();
    weights_default();
    s_rng = esp_random();
}

bool snn_open(void)
{
    if (s_n) return true;
    params_load();
    N = P.N;
    s_n = heap_caps_calloc(SNN_MAX, sizeof(nrn_t), MALLOC_CAP_SPIRAM);
    s_w = heap_caps_malloc(SNN_MAX * SNN_MAX * sizeof(float), MALLOC_CAP_SPIRAM);
    s_k = heap_caps_malloc(SNN_MAX * SNN_MAX, MALLOC_CAP_SPIRAM);
    if (!s_n || !s_w || !s_k) {
        snn_close();
        return false;
    }
    new_net();
    weights_load();
    s_rng = esp_random();
    s_t = 0;
    s_npl = s_evn = s_evh = s_nh = s_nclaps = 0;
    s_learnT = 0;
    memset(s_in, 0, sizeof(s_in));
    memset(s_gact, 0, sizeof(s_gact));
    for (int g = 0; g < SG_N; g++) s_txt[g][0] = 0;
    group_weights(s_gw);
    s_cpu_t0 = esp_timer_get_time();
    s_cpu_us = 0;
    return true;
}

void snn_close(void)
{
    if (s_n) params_save();
    heap_caps_free(s_n);
    heap_caps_free(s_w);
    heap_caps_free(s_k);
    s_n = NULL;
    s_w = NULL;
    s_k = NULL;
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
        new_net();
        s_npl = s_evn = s_evh = 0;
    }
    params_save();
}

void snn_forget(void)
{
    if (!s_n) return;
    weights_default();
    s_learnT = 0;
    for (int i = 0; i < N; i++) s_n[i].I0 = base_I0(s_n[i].g);
}

static float near(int i, int j)
{
    float dx = s_n[i].x - s_n[j].x, dy = s_n[i].y - s_n[j].y, d2 = dx * dx + dy * dy;
    if (d2 >= P.R * P.R) return 0;
    return 1 - sqrtf(d2) / P.R;
}

// força estrutural da ligação j -> i (0 = não existe)
static inline float link_k(int j, int i)
{
    uint8_t k = s_k[j * N + i];
    if (!k) return 0;
    return k == 1 ? near(j, i) : k / 255.0f;
}

static void group_weights(float out[SG_N][SG_N])   // peso médio das ligações que existem, por par de populações
{
    float sum[SG_N][SG_N] = {{0}};
    int cnt[SG_N][SG_N] = {{0}};
    for (int i = 0; i < N; i++)
        for (int j = 0; j < N; j++)
            if (s_k[i * N + j]) {
                sum[s_n[i].g][s_n[j].g] += s_w[i * N + j];
                cnt[s_n[i].g][s_n[j].g]++;
            }
    for (int a = 0; a < SG_N; a++)
        for (int b = 0; b < SG_N; b++) out[a][b] = cnt[a][b] ? sum[a][b] / cnt[a][b] : 0;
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
    const float decay = expf(-DT / 0.12f), dl = expf(-DT / 0.18f), ga = expf(-DT / 0.6f);
    int spk[SNN_MAX], ns = 0;
    for (int g = 0; g < SG_N; g++) s_gact[g] *= ga;
    for (int i = 0; i < N; i++) {
        nrn_t *p = &s_n[i];
        p->lit *= dl;
        p->pre *= decay;
        p->post *= decay;
        // movimento: a caminho do alvo (depois de sacudir) ou um passeio lento à volta da casa, dentro da zona
        if (p->go > 0) {
            p->go -= DT;
            p->x += (p->tx - p->x) * DT * 3.5f;
            p->y += (p->ty - p->y) * DT * 3.5f;
        } else {
            p->vx += ((frand() - .5f) * 16 + (p->hx - p->x) * 0.6f) * DT;
            p->vy += ((frand() - .5f) * 16 + (p->hy - p->y) * 0.6f) * DT;
            p->vx *= 0.99f;
            p->vy *= 0.99f;
            p->x += p->vx * DT;
            p->y += p->vy * DT;
            const float zx = (p->x - Z[p->g].cx) / Z[p->g].rx, zy = (p->y - Z[p->g].cy) / Z[p->g].ry;
            if (zx * zx + zy * zy > 0.95f) {   // bate na borda da zona
                p->vx = -p->vx * 0.6f;
                p->vy = -p->vy * 0.6f;
                p->x -= zx * 1.5f;
                p->y -= zy * 1.5f;
            }
        }
        if (p->ref > 0) {
            p->ref -= DT;
            continue;
        }
        float in = p->g < SG_INT ? s_in[p->g] * 2.4f : 0;   // o sentido empurra o potencial (dispara acima de ~0,25)
        p->v += DT * (p->I0 + in - p->v) / P.tau + (frand() - .5f) * P.noise;
        if (p->v >= THR) spk[ns++] = i;
    }
    for (int s = 0; s < ns; s++) {
        int j = spk[s];
        nrn_t *q = &s_n[j];
        q->v = 0;
        q->ref = 0.12f;
        q->lit = 1;
        s_gact[q->g] += 1;
        s_ev[(s_evh + s_evn) % NEV].t = s_t;
        s_ev[(s_evh + s_evn) % NEV].i = j;
        if (s_evn < NEV) s_evn++;
        else s_evh = (s_evh + 1) % NEV;
        for (int i = 0; i < N; i++) {   // STDP (só nas ligações que existem)
            if (i == j) continue;
            if (s_k[i * N + j]) {   // entre dois sentidos aprende-se mais depressa (associações visíveis em segundos)
                float *a = &s_w[i * N + j];
                bool assoc = s_n[i].g != q->g && s_n[i].g != SG_INT && q->g != SG_INT;
                *a = clampf(*a + P.aplus * s_n[i].pre * (assoc ? 2.5f : 1), 0, 1);
            }
            if (s_k[j * N + i]) {
                float *b = &s_w[j * N + i];
                *b = clampf(*b - P.aminus * s_n[i].post, 0, 1);
            }
        }
        q->pre += 1;
        q->post += 1;
        for (int i = 0; i < N; i++) {   // impulso aos ligados
            if (i == j) continue;
            float k = link_k(j, i);
            if (k <= 0) continue;
            float w = s_w[j * N + i] * k;
            if (s_n[i].ref <= 0) s_n[i].v += P.eps * w;
            bool cross = s_n[i].g != q->g;
            if (w > (cross ? 0.12f : 0.06f) && s_npl < NPL) {
                s_pl[s_npl].a = j;
                s_pl[s_npl].b = i;
                s_pl[s_npl].t0 = s_t;
                s_pl[s_npl].w = w;
                s_npl++;
            }
        }
    }
    if (s_learnT > 0) {   // o ritmo das palmas: só os internos (os sentidos só disparam quando sentem)
        float target = 1.0f / (1.0f - expf(-s_learnT / P.tau));
        for (int i = 0; i < N; i++)
            if (s_n[i].g == SG_INT) s_n[i].I0 += (target - s_n[i].I0) * DT * 0.25f;
    }
    // as associações entre sentidos esquecem-se devagar se não forem reforçadas (~5 min); 1 vez por segundo
    static float forget_t;
    forget_t += DT;
    if (forget_t >= 1) {
        forget_t = 0;
        for (int i = 0; i < SG_SENS * s_ns; i++)
            for (int j = 0; j < SG_SENS * s_ns; j++)
                if (s_n[i].g != s_n[j].g && s_k[i * N + j]) s_w[i * N + j] += (0.04f - s_w[i * N + j]) * 0.0035f;
    }
    // impulsos visíveis que já chegaram (os que vão para outra zona demoram mais: vê-se o sinal a viajar)
    int k = 0;
    for (int i = 0; i < s_npl; i++) {
        float dur = s_n[s_pl[i].a].g == s_n[s_pl[i].b].g ? 0.22f : 0.45f;
        if (s_t - s_pl[i].t0 < dur) s_pl[k++] = s_pl[i];
    }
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
        group_weights(s_gw);   // 4 vezes por segundo chega para as faixas das associações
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

void snn_sense(int g, float level, const char *txt)
{
    if (g < 0 || g >= SG_INT) return;
    s_in[g] = clampf(level, 0, 1);
    if (txt) strlcpy(s_txt[g], txt, sizeof(s_txt[g]));
}

void snn_pulse(int g, float amount, int side)
{
    if (!s_n || g < 0 || g >= SG_INT) return;
    for (int i = 0; i < N; i++) {
        nrn_t *p = &s_n[i];
        if (p->g != g || p->ref > 0) continue;
        if (side < 0 && p->x > Z[g].cx) continue;
        if (side > 0 && p->x < Z[g].cx) continue;
        p->v += amount * (0.8f + 0.4f * frand());
    }
}

// toque: o Tato sente-o sempre; e a zona tocada (qualquer população) é estimulada à volta do dedo
void snn_touch(int x, int y)
{
    if (!s_n) return;
    snn_pulse(SG_TATO, 0.7f, 0);
    for (int i = 0; i < N; i++) {
        nrn_t *p = &s_n[i];
        float d = hypotf(p->x - x, p->y - y);
        if (d < 90) {
            p->v += 0.7f * (1 - d / 90);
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
    snn_pulse(SG_AUD, 0.9f, 0);   // a Audição ouve a palma; o resto da rede recebe-a pelas ligações
}

void snn_shake(void)
{
    if (!s_n) return;
    // cada população espalha-se por igual na sua zona (espiral de girassol com um pequeno desvio, ordem aleatória)
    for (int g = 0; g < SG_N; g++) {
        int idx[SNN_MAX], n = 0;
        for (int i = 0; i < N; i++)
            if (s_n[i].g == g) idx[n++] = i;
        for (int i = n - 1; i > 0; i--) {
            int j = (int)(frand() * (i + 1));
            int t = idx[i];
            idx[i] = idx[j];
            idx[j] = t;
        }
        float rot = frand() * 6.2832f;
        for (int k = 0; k < n; k++) {
            nrn_t *p = &s_n[idx[k]];
            float r = sqrtf((k + 0.5f) / n) * 0.85f, a = rot + k * 2.39996f + (frand() - .5f) * 0.3f;
            p->tx = p->hx = Z[g].cx + cosf(a) * Z[g].rx * r;
            p->ty = p->hy = Z[g].cy + sinf(a) * Z[g].ry * r;
            p->go = 1.6f;
            p->vx = p->vy = 0;
            p->v = frand();
        }
    }
    for (int i = 0; i < N * N; i++) s_w[i] *= 0.92f;
    snn_pulse(SG_EQ, 1.0f, 0);
}

// ------------------------------------------------------------------------------------------ desenho

static uint16_t *B;   // buffer RGB565, SNN_W x SNN_H

static inline uint16_t c565(uint32_t c)
{
    return (uint16_t)((((c >> 16) & 0xF8) << 8) | (((c >> 8) & 0xFC) << 3) | ((c & 0xFF) >> 3));
}

static uint32_t mixc(uint32_t a, uint32_t b, int t)   // t 0..256
{
    int r = ((a >> 16) & 255) + ((((int)((b >> 16) & 255) - (int)((a >> 16) & 255)) * t) >> 8);
    int g = ((a >> 8) & 255) + ((((int)((b >> 8) & 255) - (int)((a >> 8) & 255)) * t) >> 8);
    int bl = (a & 255) + ((((int)(b & 255) - (int)(a & 255)) * t) >> 8);
    return (uint32_t)(r << 16 | g << 8 | bl);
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

// faixa larga e suave entre dois pontos (as associações entre populações)
static void band(float x0, float y0, float x1, float y1, float wd, uint32_t c0, uint32_t c1, int a)
{
    float dx = x1 - x0, dy = y1 - y0, L = sqrtf(dx * dx + dy * dy);
    if (L < 1) return;
    float nx = -dy / L, ny = dx / L;
    int n = (int)L;
    for (int i = 0; i <= n; i += 2) {
        float u = (float)i / n;
        uint32_t c = mixc(c0, c1, (int)(u * 256));
        float cx = x0 + dx * u, cy = y0 + dy * u;
        for (float o = -wd; o <= wd; o += 1) {
            float f = 1 - fabsf(o) / (wd + 1);
            add((int)(cx + nx * o), (int)(cy + ny * o), c, (int)(a * f * f));
        }
    }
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

// zona de uma população: contorno tracejado da elipse (mais vivo quando dispara) e um véu muito ténue
static void zone(int g)
{
    float act = clampf(s_gact[g] / (g == SG_INT ? 8.0f : 4.0f), 0, 1);
    uint32_t c = GCOL[g];
    int segs = 72;
    for (int k = 0; k < segs; k++) {
        if (k % 3 == 2) continue;   // tracejado
        float a0 = k * 6.2832f / segs, a1 = (k + 1) * 6.2832f / segs;
        line(Z[g].cx + cosf(a0) * Z[g].rx, Z[g].cy + sinf(a0) * Z[g].ry, Z[g].cx + cosf(a1) * Z[g].rx,
             Z[g].cy + sinf(a1) * Z[g].ry, c, 40 + (int)(act * 150));
    }
    for (int y = (int)(Z[g].cy - Z[g].ry); y <= Z[g].cy + Z[g].ry; y += 2)
        for (int x = (int)(Z[g].cx - Z[g].rx); x <= Z[g].cx + Z[g].rx; x += 2) {
            float zx = (x - Z[g].cx) / Z[g].rx, zy = (y - Z[g].cy) / Z[g].ry;
            if (zx * zx + zy * zy < 1) add(x, y, c, 6 + (int)(act * 22));
        }
}

// nome, leitura do sensor e barra de nível (por cima das zonas de cima, por baixo das de baixo)
static void zone_label(int g)
{
    int x = (int)(Z[g].cx - Z[g].rx) + 4, y = g == SG_AUD || g == SG_TATO ? (int)(Z[g].cy - Z[g].ry) - 30
                                                                          : (int)(Z[g].cy + Z[g].ry) + 6;
    float act = clampf(s_gact[g] / 4.0f, 0, 1);
    text(GNAME[g], x, y, 2, mixc(mixc(GCOL[g], 0x000000, 70), GCOL[g], (int)(act * 256)));
    int x1 = x + (int)(Z[g].rx * 2) - 8, bx = x + pfont_width(GNAME[g], 2) + 10, bw = x1 - bx;   // barra até ao fim da zona
    if (bw > 70) {
        bx += bw - 70;
        bw = 70;
    }
    rect(bx, y + 3, bw, 8, 0x111822);
    rect(bx, y + 3, (int)(bw * s_in[g]), 8, GCOL[g]);
    if (s_txt[g][0]) text(s_txt[g], x, y + 16, 1, 0x8A97A8);
}

static const int PAIRS[][2] = {{SG_AUD, SG_TATO}, {SG_AUD, SG_EQ}, {SG_TATO, SG_EQ}};

static void draw_net(void)
{
    memset(B, 0, SNN_W * SNN_H * 2);
    char b[48];
    for (int g = 0; g < SG_N; g++) zone(g);
    // faixas: sentidos <-> internos (o caminho normal) e entre sentidos (as associações aprendidas)
    for (int g = 0; g < SG_INT; g++) {
        float w = (s_gw[g][SG_INT] + s_gw[SG_INT][g]) / 2;
        band(Z[g].cx, Z[g].cy, Z[SG_INT].cx, Z[SG_INT].cy, 1 + w * 8, GCOL[g], GCOL[SG_INT], 18 + (int)(w * 90));
    }
    for (unsigned p = 0; p < sizeof(PAIRS) / sizeof(PAIRS[0]); p++) {
        int a = PAIRS[p][0], c = PAIRS[p][1];
        float w = (s_gw[a][c] + s_gw[c][a]) / 2, w0 = (s_gw0[a][c] + s_gw0[c][a]) / 2;
        float grow = clampf((w - w0) / 0.25f, 0, 1);   // o que se aprendeu desde o início
        band(Z[a].cx, Z[a].cy, Z[c].cx, Z[c].cy, 1 + grow * 9, GCOL[a], GCOL[c], 10 + (int)(grow * 150));
        if (grow > 0.15f) {   // associação a crescer: o valor a meio da faixa
            snprintf(b, sizeof(b), "%d%%", (int)lroundf(w * 100));
            int mx = (int)((Z[a].cx + Z[c].cx) / 2), my = (int)((Z[a].cy + Z[c].cy) / 2);
            text(b, mx - pfont_width(b, 2) / 2, my - 7, 2, mixc(GCOL[a], GCOL[c], 128));
        }
    }
    // ligações dentro das zonas: ténues, pela força efetiva (peso aprendido x proximidade)
    for (int i = 0; i < N; i++)
        for (int j = i + 1; j < N; j++) {
            if (s_n[i].g != s_n[j].g) continue;
            float k = near(i, j);
            if (k <= 0) continue;
            float w = fmaxf(s_w[i * N + j], s_w[j * N + i]) * k;
            if (w < 0.05f) continue;
            line(s_n[i].x, s_n[i].y, s_n[j].x, s_n[j].y, mixc(GCOL[s_n[i].g], 0xFFFFFF, 120), (int)(w * 80));
        }
    // impulsos a percorrer as ligações (cor de quem disparou); entre zonas, mais lentos e maiores
    for (int i = 0; i < s_npl; i++) {
        nrn_t *a = &s_n[s_pl[i].a], *c = &s_n[s_pl[i].b];
        bool cross = a->g != c->g;
        float u = (s_t - s_pl[i].t0) / (cross ? 0.45f : 0.22f);
        int x = (int)(a->x + (c->x - a->x) * u), y = (int)(a->y + (c->y - a->y) * u);
        uint32_t col = GCOL[a->g];
        add(x, y, col, 230);
        add(x + 1, y, col, 150);
        add(x, y + 1, col, 150);
        if (cross) {
            add(x - 1, y, col, 110);
            add(x, y - 1, col, 110);
            add(x + 1, y + 1, col, 90);
        }
    }
    // neurónios: ponto da cor da população, brilho quando dispara; potencial em barra (opcional)
    for (int i = 0; i < N; i++) {
        nrn_t *p = &s_n[i];
        uint32_t c = GCOL[p->g];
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
    for (int g = 0; g < SG_SENS; g++) zone_label(g);
    text(GNAME[SG_INT], (int)Z[SG_INT].cx - pfont_width(GNAME[SG_INT], 1) / 2, (int)(Z[SG_INT].cy + Z[SG_INT].ry) + 4,
         1, mixc(GCOL[SG_INT], 0x000000, 60));
    // topo: sincronia e disparos (e o ritmo aprendido)
    int rate = s_evn / 4;
    snprintf(b, sizeof(b), "SINCRONIA %d%%  %d DISP/S", (int)lroundf(s_rs * 100), rate);
    text(b, 16, 10, 2, 0x8A97A8);
    if (s_learnT > 0) {
        snprintf(b, sizeof(b), "RITMO %d,%02dS", (int)s_learnT, (int)(s_learnT * 100) % 100);
        text(b, SNN_W - 16 - pfont_width(b, 2), 10, 2, 0xFFB24A);
    }
    // dica em baixo (muda a cada 7 s)
    static const char *const TIP[] = {"PALMAS E BATIDA JUNTAS: LIGAM-SE", "TOQUE NUMA ZONA PARA A ESTIMULAR",
                                      "FALE ENQUANTO TOCA NO ECRA", "BATA NO LADO ESQUERDO OU DIREITO",
                                      "AGITE: BARALHA E ENFRAQUECE"};
    const char *tip = TIP[(int)(s_t / 7) % 5];
    text(tip, SNN_W / 2 - pfont_width(tip, 2) / 2, SNN_H - 20, 2, 0x4A5668);
}

static void draw_data(void)
{
    memset(B, 0, SNN_W * SNN_H * 2);
    char b[48];
    // matriz de pesos: por população (blocos), e dentro de cada uma pela posição
    text("PESOS", 16, 8, 2, 0x8A97A8);
    int ord[SNN_MAX];
    for (int i = 0; i < N; i++) ord[i] = i;
    for (int i = 1; i < N; i++)
        for (int j = i; j > 0; j--) {
            nrn_t *a = &s_n[ord[j]], *c = &s_n[ord[j - 1]];
            float ka = a->g * 10000.0f + a->x + a->y * 0.25f, kc = c->g * 10000.0f + c->x + c->y * 0.25f;
            if (ka >= kc) break;
            int t = ord[j];
            ord[j] = ord[j - 1];
            ord[j - 1] = t;
        }
    const int MX = 22, MY = 28, MS = 194;
    for (int py = 0; py < MS; py++) {
        int r = py * N / MS;
        uint16_t *row = &B[(MY + py) * SNN_W + MX];
        for (int pxx = 0; pxx < MS; pxx++) {
            float w = s_w[ord[r] * N + ord[pxx * N / MS]];
            int R = 11 + (int)(w * 190), G = 15 + (int)(w * 230), Bc = 22 + (int)(w * 85);
            row[pxx] = (uint16_t)((R & 0xF8) << 8 | (G & 0xFC) << 3 | Bc >> 3);
        }
        rect(MX - 6, MY + py, 4, 1, GCOL[s_n[ord[r]].g]);   // de que população é cada linha
    }
    for (int pxx = 0; pxx < MS; pxx++) rect(MX + pxx, MY + MS + 2, 1, 4, GCOL[s_n[ord[pxx * N / MS]].g]);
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
        for (int j = 0; j < N; j++)
            if (link_k(i, j) > 0) act++;
    int y = 130;
    struct { const char *k; char v[24]; } rows[6];
    snprintf(rows[0].v, 24, "3X%d/%d", s_ns, N - SG_SENS * s_ns), rows[0].k = "NEURONIOS";   // sentidos / internos
    snprintf(rows[1].v, 24, "%d/%d", act, N * N - N), rows[1].k = "SINAPSES";
    snprintf(rows[2].v, 24, "%d,%dKB", N * N * 5 / 1024, (N * N * 5 % 1024) * 10 / 1024), rows[2].k = "PESOS";
    snprintf(rows[3].v, 24, "%d", s_evn / 4), rows[3].k = "DISPAROS/S";
    snprintf(rows[4].v, 24, "%d", s_steps_ps), rows[4].k = "PASSOS/S";
    snprintf(rows[5].v, 24, "%d,%02d%%", (int)s_cpu_pct, (int)(s_cpu_pct * 100) % 100), rows[5].k = "CPU MEDIDA";
    for (int i = 0; i < 6; i++, y += 18) {
        text(rows[i].k, 232, y, 2, 0x8A97A8);
        text(rows[i].v, 464 - pfont_width(rows[i].v, 2), y, 2, i == 5 ? 0xC9F56B : 0xE6EDF6);
    }
    // por dentro: impulsos dos últimos 4 s (uma linha por neurónio, agrupados por população, na cor dela)
    snprintf(b, sizeof(b), "IMPULSOS 4S");
    text(b, 16, 246, 2, 0x8A97A8);
    const int RX = 16, RY = 264, RW = 448, RH = 150;
    rect(RX, RY, RW, RH, 0x0B0F16);
    for (int k = 1; k < 4; k++) rect(RX + RW * k / 4, RY, 1, RH, 0x1A2230);
    float rh = RH / (float)N;
    for (int g = 1; g < SG_N; g++) rect(RX, RY + (int)(g * s_ns * rh), RW, 1, 0x1A2230);   // divisões
    for (int e = 0; e < s_evn; e++) {
        int idx = (s_evh + e) % NEV, i = s_ev[idx].i;
        int x = RX + RW - (int)((s_t - s_ev[idx].t) / 4 * RW);
        int yy = RY + (int)(i * rh);
        int h = rh < 1 ? 1 : (int)rh;
        rect(x, yy, 2, h, GCOL[s_n[i].g]);
    }
    for (int g = 0; g < SG_N; g++) {   // etiqueta de cada faixa do raster
        int y0 = RY + (int)((g < SG_INT ? g * s_ns + s_ns / 2 : SG_SENS * s_ns + (N - SG_SENS * s_ns) / 2) * rh) - 3;
        text(GNAME[g], RX + RW - pfont_width(GNAME[g], 1) - 4, y0, 1, mixc(GCOL[g], 0x000000, 90));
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
