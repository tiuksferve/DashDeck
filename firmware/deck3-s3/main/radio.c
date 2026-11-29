// Box Rádio (ver radio.h). Desenho em RGB565 no buffer da box, com a fonte pixel do anim.c (anim_out16 registado).
#include "radio.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <time.h>

#include "anim.h"
#include "audio.h"
#include "power.h"
#include "esp_attr.h"
#include "mbedtls/base64.h"

#define W RADIO_W
#define H RADIO_H
#define MAXST 48
#define NSPEC 96
#define NFALL 40
#define NSCAN 206            // 87,5 .. 108,0 MHz em passos de 100 kHz

typedef struct {
    int16_t f10;             // décimas de MHz
    char name[20], genre[16];
    uint32_t col;
    int8_t db;               // dB acima do ruído no varrimento (-1 = não ouvida / sem varrimento)
} st_t;

static struct {
    st_t st[MAXST];
    int nst;
    bool scanned;
    int f10;                 // a que o radiod está a ouvir
    int target;              // a escolhida no cubo (mostrada)
    float shown;             // frequência desenhada (anima até à escolhida)
    bool drag;
    char ps[12], rt[72], pi[8], who[24], err[48];
    float snr, sig;
    bool stereo, rds;
    int cpu, state;          // 0 a ligar, 1 a tocar, 2 a varrer, 3 ocupado, 4 erro
    float scan_p;
    uint8_t spec[NSPEC];
    uint8_t fall[NFALL][NSPEC];
    int fall_n;
    int8_t scan_db[NSCAN];
    bool free_armed;
    float list_scroll;
    float kbps;
    float kb_t;
} R;

enum { S_CONN, S_PLAY, S_SCAN, S_BUSY, S_ERR };
static uint16_t *B;

static inline uint16_t c565(uint32_t c)
{
    return (uint16_t)(((c >> 8) & 0xF800) | ((c >> 5) & 0x07E0) | ((c & 0xFF) >> 3));
}

static uint32_t mixc(uint32_t a, uint32_t b, int t)   // t 0..256
{
    int r = ((a >> 16) & 255) + ((((int)((b >> 16) & 255) - (int)((a >> 16) & 255)) * t) >> 8);
    int g = ((a >> 8) & 255) + ((((int)((b >> 8) & 255) - (int)((a >> 8) & 255)) * t) >> 8);
    int bl = (a & 255) + ((((int)(b & 255) - (int)(a & 255)) * t) >> 8);
    return (uint32_t)(r << 16 | g << 8 | bl);
}

static void rect(int x, int y, int w, int h, uint32_t c)
{
    if (x < 0) { w += x; x = 0; }
    if (y < 0) { h += y; y = 0; }
    if (x + w > W) w = W - x;
    if (y + h > H) h = H - y;
    if (w <= 0 || h <= 0) return;
    uint16_t v = c565(c);
    for (int j = y; j < y + h; j++) {
        uint16_t *row = &B[j * W + x];
        for (int i = 0; i < w; i++) row[i] = v;
    }
}

static void text(const char *s, int x, int y, int sc, uint32_t col)
{
    pfont_draw((uint32_t *)B, W, H, W, s, x, y, sc, col, 0, -1);
}

static void text_c(const char *s, int cx, int y, int sc, uint32_t col)
{
    text(s, cx - pfont_width(s, sc) / 2, y, sc, col);
}

static void text_r(const char *s, int rx, int y, int sc, uint32_t col)
{
    text(s, rx - pfont_width(s, sc), y, sc, col);
}

// texto a correr, recortado à faixa [x0, x0 + w): desenha no ecrã inteiro (o pfont só escreve RGB565 no buffer
// registado) e depois repõe o fundo das margens dessa linha
static void text_clip(const char *s, int x0, int w, int x, int y, int sc, uint32_t col, uint32_t bg)
{
    text(s, x, y, sc, col);
    rect(0, y - 1, x0, 7 * sc + 2, bg);
    rect(x0 + w, y - 1, W - x0 - w, 7 * sc + 2, bg);
}

static void fmt_f(char *o, size_t n, int f10)
{
    snprintf(o, n, "%d,%d", f10 / 10, f10 % 10);
}

static const st_t *station(int f10)
{
    for (int i = 0; i < R.nst; i++)
        if (abs(R.st[i].f10 - f10) <= 0) return &R.st[i];
    return NULL;
}

void radio_reset(void)
{
    memset(&R, 0, sizeof(R));
    R.target = R.f10 = 974;
    R.shown = 97.4f;
    memset(R.scan_db, -1, sizeof(R.scan_db));
}

static uint32_t hexcol(const char *s, uint32_t def)
{
    if (!s || s[0] != '#') return def;
    return (uint32_t)strtoul(s + 1, NULL, 16);
}

void radio_apply(const cJSON *msg)
{
    const cJSON *v;
    const cJSON *list = cJSON_GetObjectItem(msg, "list");
    if (cJSON_IsArray(list)) {   // [[f10, nome, estilo, cor, dB], ...]
        R.nst = 0;
        const cJSON *it;
        cJSON_ArrayForEach(it, list) {
            if (R.nst >= MAXST || cJSON_GetArraySize(it) < 5) continue;
            st_t *s = &R.st[R.nst++];
            s->f10 = (int16_t)cJSON_GetArrayItem(it, 0)->valueint;
            strlcpy(s->name, cJSON_GetStringValue(cJSON_GetArrayItem(it, 1)) ?: "", sizeof(s->name));
            strlcpy(s->genre, cJSON_GetStringValue(cJSON_GetArrayItem(it, 2)) ?: "", sizeof(s->genre));
            s->col = hexcol(cJSON_GetStringValue(cJSON_GetArrayItem(it, 3)), 0x8B98A5);
            s->db = (int8_t)cJSON_GetArrayItem(it, 4)->valueint;
        }
        R.scanned = cJSON_IsTrue(cJSON_GetObjectItem(msg, "scanned"));
    }
    const cJSON *sc = cJSON_GetObjectItem(msg, "band");   // varrimento: dB por 100 kHz (base64, 0..255 = dB*4)
    if (cJSON_IsString(sc)) {
        uint8_t tmp[NSCAN];
        size_t n = 0;
        if (mbedtls_base64_decode(tmp, sizeof(tmp), &n, (const uint8_t *)sc->valuestring, strlen(sc->valuestring)) == 0)
            for (int i = 0; i < NSCAN; i++) R.scan_db[i] = i < (int)n ? (int8_t)(tmp[i] / 4) : -1;
    }
    if (cJSON_IsNumber(v = cJSON_GetObjectItem(msg, "f"))) {
        R.f10 = v->valueint;
        if (!R.drag && cJSON_IsTrue(cJSON_GetObjectItem(msg, "set"))) R.target = R.f10;
    }
    const char *s;
    if ((s = cJSON_GetStringValue(cJSON_GetObjectItem(msg, "state")))) {
        R.state = !strcmp(s, "play") ? S_PLAY : !strcmp(s, "scan") ? S_SCAN : !strcmp(s, "busy") ? S_BUSY
                : !strcmp(s, "err") ? S_ERR : S_CONN;
        if (R.state != S_BUSY) R.free_armed = false;
    }
    if ((s = cJSON_GetStringValue(cJSON_GetObjectItem(msg, "who")))) strlcpy(R.who, s, sizeof(R.who));
    if ((s = cJSON_GetStringValue(cJSON_GetObjectItem(msg, "msg")))) strlcpy(R.err, s, sizeof(R.err));
    if (cJSON_IsNumber(v = cJSON_GetObjectItem(msg, "p"))) R.scan_p = (float)v->valuedouble;
    if (cJSON_IsNumber(v = cJSON_GetObjectItem(msg, "snr"))) R.snr = (float)v->valuedouble;
    if (cJSON_IsNumber(v = cJSON_GetObjectItem(msg, "sig"))) R.sig = (float)v->valuedouble;
    if (cJSON_IsNumber(v = cJSON_GetObjectItem(msg, "cpu"))) R.cpu = v->valueint;
    if ((v = cJSON_GetObjectItem(msg, "st"))) R.stereo = cJSON_IsTrue(v);
    if ((v = cJSON_GetObjectItem(msg, "rds"))) R.rds = cJSON_IsTrue(v);
    if ((s = cJSON_GetStringValue(cJSON_GetObjectItem(msg, "ps")))) strlcpy(R.ps, s, sizeof(R.ps));
    if ((s = cJSON_GetStringValue(cJSON_GetObjectItem(msg, "rt")))) strlcpy(R.rt, s, sizeof(R.rt));
    if ((s = cJSON_GetStringValue(cJSON_GetObjectItem(msg, "pi")))) strlcpy(R.pi, s, sizeof(R.pi));
    if ((s = cJSON_GetStringValue(cJSON_GetObjectItem(msg, "spec")))) {
        size_t n = 0;
        uint8_t tmp[NSPEC];
        if (mbedtls_base64_decode(tmp, sizeof(tmp), &n, (const uint8_t *)s, strlen(s)) == 0 && n == NSPEC) {
            memcpy(R.spec, tmp, NSPEC);
            memmove(R.fall[1], R.fall[0], (NFALL - 1) * NSPEC);
            memcpy(R.fall[0], tmp, NSPEC);
            if (R.fall_n < NFALL) R.fall_n++;
        }
    }
}

int radio_target(void) { return R.target; }
void radio_set_target(int f10)
{
    R.target = f10 < 875 ? 875 : f10 > 1080 ? 1080 : f10;
    R.ps[0] = R.rt[0] = R.pi[0] = 0;   // o RDS é da estação anterior
}
void radio_dragging(bool on) { R.drag = on; }
bool radio_busy(void) { return R.state == S_BUSY; }
void radio_free_armed(bool on) { R.free_armed = on; }
int radio_list_count(void) { return R.nst; }
void radio_list_scroll(float s) { R.list_scroll = s; }

static bool heard(const st_t *s) { return !R.scanned || s->db >= 0; }

int radio_seek(int dir)
{
    int best = -1;
    for (int i = 0; i < R.nst; i++) {
        const st_t *s = &R.st[i];
        if (!heard(s)) continue;
        if (dir > 0 && s->f10 > R.target && (best < 0 || s->f10 < best)) best = s->f10;
        if (dir < 0 && s->f10 < R.target && (best < 0 || s->f10 > best)) best = s->f10;
    }
    if (best < 0)   // volta ao princípio (ou ao fim)
        for (int i = 0; i < R.nst; i++) {
            const st_t *s = &R.st[i];
            if (!heard(s)) continue;
            if (best < 0 || (dir > 0 ? s->f10 < best : s->f10 > best)) best = s->f10;
        }
    if (best >= 0) radio_set_target(best);
    return R.target;
}

int radio_random(void)
{
    int n = 0, idx[MAXST];
    for (int i = 0; i < R.nst; i++)
        if (heard(&R.st[i]) && R.st[i].f10 != R.target) idx[n++] = i;
    if (n) radio_set_target(R.st[idx[rand() % n]].f10);
    return R.target;
}

int radio_list_at(int y, float scroll)
{
    int i = (int)floorf(scroll + (y - 10) / (float)RADIO_LIST_ROW);
    return i >= 0 && i < R.nst ? R.st[i].f10 : -1;
}

// ------------------------------------------------------------------------------------------ páginas
static const uint32_t BG = 0x05070C, PANEL = 0x0E131C, SUB = 0x6E7B8C, INK = 0xE8EEF6, AMB = 0xFFB000,
                      RED = 0xFF5470, GRN = 0x4BE38A;

// painel do topo, como o da régua: etiqueta FM, estado (com um ponto que pulsa a tocar), hora e bateria
static void header(float t)
{
    const int X0 = 34, X1 = 446, Y0 = 8, HH = 30;   // dentro dos cantos arredondados do ecrã
    rect(X0 + 2, Y0, X1 - X0 - 4, HH, PANEL);
    rect(X0, Y0 + 2, X1 - X0, HH - 4, PANEL);
    rect(X0 + 2, Y0 + HH - 1, X1 - X0 - 4, 1, 0x1E2735);
    // etiqueta FM em âmbar
    rect(X0 + 8, Y0 + 6, 38, HH - 12, AMB);
    text("FM", X0 + 15, Y0 + 8, 2, 0x1A1206);
    // estado
    char s[48];
    uint32_t c = 0xA8B4C4;
    if (R.state == S_SCAN) snprintf(s, sizeof(s), "A VARRER %d%%", (int)(R.scan_p * 100));
    else if (R.state == S_BUSY) { snprintf(s, sizeof(s), "SDR OCUPADO"); c = RED; }
    else if (R.state == S_ERR) { snprintf(s, sizeof(s), "ERRO NO SDR"); c = RED; }
    else if (R.state == S_CONN) snprintf(s, sizeof(s), "A LIGAR...");
    else {
        snprintf(s, sizeof(s), "%s", R.stereo ? "A TOCAR" : "A TOCAR MONO");
        c = GRN;
        int a = 120 + (int)(120 * (0.5f + 0.5f * sinf(t * 4)));
        rect(X0 + 56, Y0 + 12, 6, 6, mixc(PANEL, GRN, a));
    }
    text(s, X0 + 70, Y0 + 8, 2, c);
    // bateria do cubo: pilha pequena na cor do nível (raio a carregar) e a percentagem; antes, a hora
    power_info_t p;
    power_get(&p);
    int x = X1 - 10;
    if (p.percent >= 0) {
        char pc[16];
        snprintf(pc, sizeof(pc), "%d%%", p.percent);
        x -= pfont_width(pc, 2);
        text(pc, x, Y0 + 8, 2, INK);
        x -= 34;
        uint32_t bc = p.charging || p.percent > 40 ? GRN : p.percent > 15 ? AMB : RED;
        rect(x, Y0 + 8, 26, 14, 0x8C98AA);
        rect(x + 26, Y0 + 12, 3, 6, 0x8C98AA);
        rect(x + 2, Y0 + 10, 22, 10, PANEL);
        rect(x + 3, Y0 + 11, 20 * (p.percent > 100 ? 100 : p.percent) / 100, 8, bc);
        if (p.charging) {   // raio
            rect(x + 12, Y0 + 9, 3, 6, 0xFFF2A0);
            rect(x + 10, Y0 + 14, 6, 2, 0xFFF2A0);
            rect(x + 11, Y0 + 15, 3, 6, 0xFFF2A0);
        }
        x -= 14;
    }
    time_t now = time(NULL);
    struct tm tm;
    localtime_r(&now, &tm);
    if (tm.tm_year > 120) {
        char hm[8];
        snprintf(hm, sizeof(hm), "%02d:%02d", tm.tm_hour, tm.tm_min);
        text_r(hm, x, Y0 + 8, 2, SUB);
    }
}

static void page_tuner(float t)
{
    header(t);
    char s[64];
    float f = R.shown;
    int f10 = (int)lroundf(f * 10);
    bool live = R.state == S_PLAY;
    fmt_f(s, sizeof(s), f10);
    int tw = pfont_width(s, 9);
    text(s, 240 - tw / 2, 46, 9, live ? INK : 0x3A4558);
    text("MHZ", 240 + tw / 2 + 10, 46 + 63 - 14, 2, SUB);
    if (live && R.stereo) {   // estéreo: duas bolinhas sobrepostas, como nos aparelhos
        rect(240 - tw / 2 - 40, 58, 10, 10, AMB);
        rect(240 - tw / 2 - 32, 64, 10, 10, mixc(AMB, 0xFFFFFF, 90));
        text("ST", 240 - tw / 2 - 44, 82, 2, AMB);
    }
    // nome (RDS ou da lista) e texto a correr
    const st_t *st = station(R.target);
    uint32_t col = st ? st->col : SUB;
    if (R.state == S_BUSY) {
        snprintf(s, sizeof(s), "SDR EM USO: %s", R.who[0] ? R.who : "OUTRO PROGRAMA");
        text_c(s, 240, 120, 2, RED);
        const char *b = R.free_armed ? "TOQUE DE NOVO PARA CONFIRMAR" : "TOCAR AQUI: LIBERTAR E OUVIR";
        rect(40, 146, 400, 30, R.free_armed ? 0x3A1A20 : 0x1C2532);
        text_c(b, 240, 154, 2, R.free_armed ? RED : INK);
    } else if (R.state == S_ERR) {
        text_c(R.err[0] ? R.err : "SDR DESLIGADO?", 240, 130, 2, RED);
    } else {
        // em grande o nome da lista (o PS do RDS muitas vezes é curto ou vai mudando); sem nome, o PS
        const char *nm = st ? st->name : R.ps;
        if (nm[0]) text_c(nm, 240, 118, 4, live ? col : 0x3A4558);
        else text_c(live && R.sig < 0.25f ? "SO ESTATICA" : "", 240, 124, 2, SUB);
        // por baixo do nome: o estilo (ou o nome RDS, se a emissora o enviar) e, na linha seguinte, o texto do RDS
        char l1[40];
        snprintf(l1, sizeof(l1), "%s", R.ps[0] && st && strcasecmp(R.ps, st->name) ? R.ps : st ? st->genre : "");
        if (l1[0]) text_c(l1, 240, 152, 2, 0xA8B4C4);
        if (R.rt[0] && live) {
            int rw = pfont_width(R.rt, 2);
            if (rw <= 420) text_c(R.rt, 240, 174, 2, 0xFFD27A);
            else {
                int span = rw + 80, off = (int)(t * 50) % span;
                text_clip(R.rt, 30, 420, 450 - off, 174, 2, 0xFFD27A, BG);
                if (450 - off + span < W) text_clip(R.rt, 30, 420, 450 - off + span, 174, 2, 0xFFD27A, BG);
            }
        }
    }
    // régua de frequências: a agulha fica ao centro e a escala corre (arrastar sintoniza)
    const int DY = RADIO_DIAL_Y0, DH = RADIO_DIAL_Y1 - RADIO_DIAL_Y0;
    const float PPM = 64;   // píxeis por MHz
    rect(12, DY, 456, DH, PANEL);
    for (int k = (int)floorf((f - 3.8f) * 10); k <= (int)ceilf((f + 3.8f) * 10); k++) {
        if (k < 875 || k > 1080) continue;
        int x = 240 + (int)lroundf((k / 10.0f - f) * PPM);
        if (x < 14 || x > 464) continue;
        bool major = k % 10 == 0, half = k % 5 == 0;
        rect(x, DY + 8, 2, major ? 24 : half ? 15 : 8, major ? 0x8C98AA : 0x3A4558);
        if (major) {
            snprintf(s, sizeof(s), "%d", k / 10);
            text_c(s, x + 1, DY + 38, 2, 0x8C98AA);
        }
    }
    for (int i = 0; i < R.nst; i++) {   // estações: quadrado na cor delas (mais forte se se ouvem bem)
        const st_t *e = &R.st[i];
        int x = 240 + (int)lroundf((e->f10 / 10.0f - f) * PPM);
        if (x < 18 || x > 460) continue;
        int a = !R.scanned ? 150 : e->db < 0 ? 50 : 110 + (e->db > 30 ? 146 : e->db * 146 / 30);
        rect(x - 4, DY + DH - 18, 9, 9, mixc(PANEL, e->col, a));
    }
    rect(239, DY - 6, 3, DH + 12, RED);   // agulha
    rect(234, DY - 8, 13, 4, RED);
    // espectro (±512 kHz) com o canal realçado
    const int SY = 302, SH = 44;
    for (int i = 0; i < NSPEC; i++) {
        int x = 24 + i * 432 / NSPEC, h = live ? 2 + R.spec[i] * SH / 255 : 2;
        bool ch = abs(i - NSPEC / 2) <= 7;
        rect(x, SY + SH - h, 432 / NSPEC - 1, h, ch ? col : 0x2A3A50);
    }
    // sinal, SNR e etiquetas
    text("SINAL", 18, 354, 2, SUB);
    for (int i = 0; i < 10; i++)
        rect(92 + i * 14, 354, 10, 14, live && i < (int)(R.sig * 10 + 0.5f) ? (i < 7 ? GRN : AMB) : 0x1A2230);
    snprintf(s, sizeof(s), "SNR %d DB", live ? (int)R.snr : 0);
    text(s, 250, 354, 2, SUB);
    if (live && R.rds) text_r("RDS", 462, 354, 2, GRN);
    // volume: - e + com a barra
    int vol = audio_get_vol();
    rect(16, RADIO_VOL_Y0, 52, 38, 0x1C2532);
    rect(32, RADIO_VOL_Y0 + 17, 20, 4, INK);
    rect(412, RADIO_VOL_Y0, 52, 38, 0x1C2532);
    rect(428, RADIO_VOL_Y0 + 17, 20, 4, INK);
    rect(436, RADIO_VOL_Y0 + 9, 4, 20, INK);
    for (int i = 0; i < 20; i++) {
        int on = i < (vol + 2) / 5;
        rect(80 + i * 16, RADIO_VOL_Y0 + 30 - i, 12, 8 + i, on ? mixc(0x2E7FD0, AMB, i * 12) : 0x1A2230);
    }
}

static void page_list(float t)
{
    char s[24];
    int vis = H / RADIO_LIST_ROW + 1;
    float sc = R.list_scroll;
    int first = (int)floorf(sc);
    for (int k = 0; k < vis + 1; k++) {
        int i = first + k;
        if (i < 0 || i >= R.nst) continue;
        const st_t *e = &R.st[i];
        int y = 10 + (int)lroundf((k - (sc - first)) * RADIO_LIST_ROW);
        if (y > H || y + RADIO_LIST_ROW < 0) continue;
        bool on = e->f10 == R.target, ok = heard(e);
        rect(12, y, 456, RADIO_LIST_ROW - 6, on ? 0x132233 : PANEL);
        if (on) rect(12, y, 4, RADIO_LIST_ROW - 6, e->col);
        fmt_f(s, sizeof(s), e->f10);
        text(s, 28, y + 14, 2, on ? INK : ok ? 0xA8B4C4 : 0x3A4558);
        text(e->name, 110, y + 8, 2, ok ? e->col : 0x3A4558);
        text(e->genre, 110, y + 26, 1, SUB);
        int bars = !R.scanned ? 0 : e->db < 0 ? 0 : e->db >= 24 ? 5 : e->db >= 18 ? 4 : e->db >= 13 ? 3 : e->db >= 9 ? 2 : 1;
        for (int b = 0; b < 5; b++) rect(404 + b * 10, y + 30 - b * 5, 7, 6 + b * 5, b < bars ? GRN : 0x1E2735);
        if (on && R.state == S_PLAY)
            for (int b = 0; b < 3; b++) {
                int hh = 4 + (int)(10 * fabsf(sinf(t * (5 + b) + b)));
                rect(360 + b * 7, y + 30 - hh, 5, hh, e->col);
            }
    }
    int max = R.nst - (H - 10) / RADIO_LIST_ROW;
    if (max > 0) {
        int th = (H - 20) * ((H - 10) / RADIO_LIST_ROW) / R.nst;
        rect(472, 10 + (int)((H - 20 - th) * (sc / max)), 3, th, 0x3A4558);
    }
    if (!R.nst) text_c("A RECEBER A LISTA...", 240, 200, 2, SUB);
}

static uint32_t heat(int v)   // 0..255 -> azul escuro, ciano, amarelo
{
    if (v < 90) return mixc(0x060A18, 0x1A4C9A, v * 256 / 90);
    if (v < 170) return mixc(0x1A4C9A, 0x5EF2FF, (v - 90) * 256 / 80);
    return mixc(0x5EF2FF, 0xFFE680, (v - 170) * 256 / 85);
}

static void page_signal(float t)
{
    char s[48];
    text("ESPECTRO 1 MHZ EM VOLTA", 16, 10, 2, SUB);
    for (int r = 0; r < NFALL; r++)
        for (int i = 0; i < NSPEC; i++)
            rect(16 + i * 448 / NSPEC, 30 + r * 3, 448 / NSPEC + 1, 3, r < R.fall_n ? heat(R.fall[r][i]) : 0x060A18);
    rect(239, 30, 2, NFALL * 3, RED);
    // varrimento da banda
    text("BANDA 87,5-108", 16, 158, 2, SUB);
    for (int i = 0; i < NSCAN; i++) {
        int db = R.scan_db[i];
        int h = db < 0 ? 1 : 2 + (db > 40 ? 40 : db) * 46 / 40;
        rect(28 + i * 2, 224 - h, 2, h, db >= 8 ? AMB : 0x2A3A50);
    }
    rect(28 + (R.target - 875) * 2, 176, 2, 50, RED);
    const char *K[] = {"SINTONIA", "RDS PS", "RDS PI", "PILOTO 19 KHZ", "SNR", "CPU UCONSOLE", "AUDIO NO CUBO"};
    for (int i = 0; i < 7; i++) {
        int y = 238 + i * 25;
        text(K[i], 16, y, 2, SUB);
        switch (i) {
        case 0: fmt_f(s, sizeof(s), R.f10); strlcat(s, " MHZ", sizeof(s)); break;
        case 1: snprintf(s, sizeof(s), "%s", R.ps[0] ? R.ps : "--"); break;
        case 2: snprintf(s, sizeof(s), "%s", R.pi[0] ? R.pi : "--"); break;
        case 3: snprintf(s, sizeof(s), "%s", R.stereo ? "ESTEREO (MONO NO CUBO)" : "NAO"); break;
        case 4: snprintf(s, sizeof(s), "%d DB", (int)R.snr); break;
        case 5: snprintf(s, sizeof(s), "%d%%", R.cpu); break;
        default: snprintf(s, sizeof(s), "%.0f KB/S  FILA %d MS", R.kbps, audio_stream_ms()); break;
        }
        text_r(s, 464, y, 2, i == 1 ? AMB : INK);
    }
    (void)t;
}

void radio_draw(uint16_t *buf, int page, float now)
{
    B = buf;
    float tf = R.target / 10.0f;
    R.shown += (tf - R.shown) * (R.drag ? 0.6f : 0.25f);
    if (fabsf(tf - R.shown) < 0.004f) R.shown = tf;
    if (now - R.kb_t >= 1) {
        R.kbps = audio_stream_bytes() / 1024.0f / (now - R.kb_t > 5 ? 1 : now - R.kb_t);
        R.kb_t = now;
    }
    rect(0, 0, W, H, BG);
    if (page == 1) page_list(now);
    else if (page == 2) page_signal(now);
    else page_tuner(now);
}
