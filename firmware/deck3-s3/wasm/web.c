// DashDeck Web: as cenas em pixel art do cubo (anim.c, radio.c) compiladas para WebAssembly. Este ficheiro faz o
// papel do ui.c: recebe do JavaScript (host/web/scenes.js) o estado, chama as funções de desenho e devolve os píxeis
// em RGBA para um ImageData. Tudo corre na thread do navegador: os trincos do anim.c não fazem nada.
// Compilar: firmware/deck3-s3/wasm/build.sh (gera host/web/deck.wasm).
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include "anim.h"
#include "audio.h"
#include "bg.h"
#include "cJSON.h"
#include "power.h"
#include "radio.h"

#ifdef __wasm__
#define EXPORT(name) __attribute__((export_name(name)))
#else
#define EXPORT(name)   // compilação nativa (testes com o gcc)
#endif

// strlcpy/strlcat (o ESP-IDF tem-nas; a glibc antiga dos testes nativos não): fracas, a libc ganha se as tiver
__attribute__((weak)) size_t strlcpy(char *d, const char *s, size_t n)
{
    size_t l = strlen(s);
    if (n) {
        size_t k = l < n - 1 ? l : n - 1;
        memcpy(d, s, k);
        d[k] = 0;
    }
    return l;
}

__attribute__((weak)) size_t strlcat(char *d, const char *s, size_t n)
{
    size_t dl = strnlen(d, n);
    if (dl == n) return n + strlen(s);
    return dl + strlcpy(d + dl, s, n - dl);
}

// ---------------------------------------------------------------------------------------------- memória
static uint32_t *s_px;      // quadro de saída (XRGB8888 / ARGB8888 do anim.c; depois RGBA para o canvas)
static int s_px_n;
static char *s_str;         // texto vindo do JavaScript (JSON ou uma cadeia), terminado em 0
static int s_str_n;

EXPORT("dd_buf") uint32_t *dd_buf(int w, int h)
{
    int n = w * h;
    if (n > s_px_n) {
        free(s_px);
        s_px = calloc(n, 4);
        s_px_n = s_px ? n : 0;
    }
    return s_px;
}

EXPORT("dd_str") char *dd_str(int len)
{
    if (len + 1 > s_str_n) {
        free(s_str);
        s_str = malloc(len + 1);
        s_str_n = s_str ? len + 1 : 0;
    }
    if (s_str) s_str[len] = 0;
    return s_str;
}

// 0xAARRGGBB (little-endian: B G R A na memória) -> R G B A; alpha = false põe-no a 255 (fundos opacos)
static void to_rgba(uint32_t *p, int n, int alpha)
{
    for (int i = 0; i < n; i++) {
        uint32_t v = p[i];
        uint32_t a = alpha ? v >> 24 : 0xFF;
        p[i] = (a << 24) | ((v & 0xFF) << 16) | (v & 0xFF00) | ((v >> 16) & 0xFF);
    }
}

// ------------------------------------------------------------------------------- serviços do ESP (radio.c)
static int s_vol = 80, s_stream_ms;
static uint32_t s_stream_bytes;

int audio_get_vol(void) { return s_vol; }
void audio_set_vol(int v) { s_vol = v < 0 ? 0 : v > 100 ? 100 : v; }
int audio_stream_ms(void) { return s_stream_ms; }
uint32_t audio_stream_bytes(void)
{
    uint32_t b = s_stream_bytes;
    s_stream_bytes = 0;
    return b;
}
void audio_tone(int freq, int ms, int vol) { (void)freq; (void)ms; (void)vol; }
void audio_stream(bool on) { (void)on; }
void power_get(power_info_t *out)
{
    memset(out, 0, sizeof(*out));
    out->percent = -1;
}

EXPORT("dd_vol") int dd_vol(int v)   // -1 só lê
{
    if (v >= 0) audio_set_vol(v);
    return s_vol;
}

EXPORT("dd_stream") void dd_stream(int ms, int bytes)
{
    s_stream_ms = ms;
    s_stream_bytes += bytes;
}

int mbedtls_base64_decode(unsigned char *dst, size_t dlen, size_t *olen, const unsigned char *src, size_t slen)
{
    static int8_t T[256];
    if (!T['B']) {
        memset(T, -1, sizeof(T));
        const char *a = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
        for (int i = 0; i < 64; i++) T[(uint8_t)a[i]] = (int8_t)i;
        T['-'] = 62;
        T['_'] = 63;
    }
    size_t o = 0;
    uint32_t acc = 0;
    int bits = 0;
    for (size_t i = 0; i < slen; i++) {
        uint8_t c = src[i];
        if (c == '=' || c == '\n' || c == '\r') continue;
        if (T[c] < 0) return -1;
        acc = (acc << 6) | (uint32_t)T[c];
        bits += 6;
        if (bits >= 8) {
            bits -= 8;
            if (o >= dlen) return -2;
            dst[o++] = (uint8_t)(acc >> bits);
        }
    }
    *olen = o;
    return 0;
}

// ------------------------------------------------------------------------------------------------ JSON
static int jint(const cJSON *o, const char *k, int def)
{
    const cJSON *v = cJSON_GetObjectItem(o, k);
    return cJSON_IsNumber(v) ? v->valueint : def;
}

static const char *jstr(const cJSON *o, const char *k)
{
    return cJSON_GetStringValue(cJSON_GetObjectItem(o, k));
}

static uint32_t color_of(const char *s, uint32_t def)
{
    if (!s || s[0] != '#') return def;
    return (uint32_t)strtoul(s + 1, NULL, 16) & 0xFFFFFF;
}

// ---------------------------------------------------------------------------------------- Pomodoro
EXPORT("dd_pomo") uint32_t *dd_pomo(int w, int h, float t, int phase, int total, int left, int run, int done,
                                    int today, int has_clock, int close)
{
    uint32_t *b = dd_buf(w, h);
    if (!b) return NULL;
    pomo_t p = {.phase = phase, .total = total, .left = left, .run = run != 0, .done = done, .today = today,
                .clock = has_clock && s_str ? s_str : NULL, .close = close != 0};
    anim_pomo_draw(b, w, h, w, t, &p);
    to_rgba(b, w * h, 0);
    return b;
}

EXPORT("dd_pomo_zone") int dd_pomo_zone(int x, int y) { return anim_pomo_zone(x, y); }

// ---------------------------------------------------------------------------------------- relógio
static clock3_t s_clk;
static bgimg_t s_scene;
static bool s_scene_ok;

// Dados do "clock" do dashd (o JSON em s_str): o mesmo que o clock_apply do ui.c
EXPORT("dd_clock_apply") void dd_clock_apply(void)
{
    cJSON *root = cJSON_Parse(s_str ? s_str : "");
    const cJSON *c = root;
    clock3_t *d = &s_clk;
    const cJSON *wx = cJSON_GetObjectItem(c, "wx");
    d->has_wx = cJSON_IsObject(wx);
    if (d->has_wx) {
        d->temp = jint(wx, "t", 0);
        d->tmax = jint(wx, "max", 0);
        d->tmin = jint(wx, "min", 0);
        d->rain = jint(wx, "rain", 0);
    }
    const cJSON *ic = cJSON_GetObjectItem(c, "icon");
    const char *dd = jstr(ic, "d");
    const cJSON *pal = cJSON_GetObjectItem(ic, "pal");
    d->has_icon = dd && strlen(dd) >= 256 && cJSON_IsArray(pal);
    if (d->has_icon) {
        for (int i = 0; i < 256; i++) d->icon[i] = (uint8_t)(dd[i] - '0');
        for (int i = 0; i < 8; i++) d->icon_pal[i] = color_of(cJSON_GetStringValue(cJSON_GetArrayItem(pal, i)), 0);
    }
    d->hz = jint(c, "hz", 0);
    const char *an = jstr(c, "anim");
    d->anim = !an ? CLK_NONE : !strcmp(an, "rain") ? CLK_RAIN : !strcmp(an, "storm") ? CLK_STORM
            : !strcmp(an, "snow") ? CLK_SNOW : CLK_NONE;
    d->night = cJSON_IsTrue(cJSON_GetObjectItem(c, "night"));
    const cJSON *sk = cJSON_GetObjectItem(c, "sky");
    d->sky.ok = cJSON_IsObject(sk);
    if (d->sky.ok) {
        d->sky.l = jint(sk, "l", 0);
        d->sky.g = jint(sk, "g", 0);
        d->sky.cf = jint(sk, "cf", 0);
        d->sky.sun = jint(sk, "sun", -1);
        d->sky.moon = jint(sk, "moon", -1);
        d->sky.ph = jint(sk, "ph", 50);
    }
    const cJSON *pj = cJSON_GetObjectItem(c, "pet");
    if (cJSON_GetArraySize(pj) >= 4) {
        d->pet_x = cJSON_GetArrayItem(pj, 0)->valueint;
        d->pet_y = cJSON_GetArrayItem(pj, 1)->valueint;
        d->pet_l = cJSON_GetArrayItem(pj, 2)->valueint;
        d->pet = cJSON_GetArrayItem(pj, 3)->valueint ? 1 : 0;
    } else {
        d->pet = -1;
    }
    cJSON_Delete(root);
}

// Paisagem do relógio (o "bg" de 8 bpp do dashd): o JavaScript escreve a paleta (RGB888) e os índices aqui
EXPORT("dd_scene_pal") uint32_t *dd_scene_pal(void) { return s_scene.pal; }
EXPORT("dd_scene") uint8_t *dd_scene(int w, int h, int bpp)
{
    free(s_scene.data);
    s_scene.w = w;
    s_scene.h = h;
    s_scene.bpp = bpp;
    s_scene.data = malloc(bpp == 8 ? w * h : (w * h + 1) / 2);
    s_scene_ok = false;
    return s_scene.data;
}
EXPORT("dd_scene_ok") void dd_scene_ok(int ok) { s_scene_ok = ok && s_scene.data; }

// s_str: "HH:MM\tQUI 26 NOV". Temporizador e alarme: os do navegador (independentes do cubo).
EXPORT("dd_clock") uint32_t *dd_clock(int face, int w, int h, float t, int shift, double now, int tset, int tleft,
                                      double tend, int alh, int alm, int alon)
{
    uint32_t *b = dd_buf(w, h);
    if (!b) return NULL;
    static char hm[16], date[32];
    hm[0] = date[0] = 0;
    if (s_str) {
        char *tab = strchr(s_str, '\t');
        size_t n = tab ? (size_t)(tab - s_str) : strlen(s_str);
        if (n >= sizeof(hm)) n = sizeof(hm) - 1;
        memcpy(hm, s_str, n);
        hm[n] = 0;
        if (tab) {
            strncpy(date, tab + 1, sizeof(date) - 1);
            date[sizeof(date) - 1] = 0;
        }
    }
    clock3_t c = s_clk;
    c.time = hm;
    c.date = date;
    c.bat = -1;
    c.chg = false;
    c.shift = shift;
    c.scene = s_scene_ok ? &s_scene : NULL;
    c.now = (int64_t)now;
    c.tset = tset;
    c.tleft = tleft;
    c.tend = (int64_t)tend;
    c.alh = alh;
    c.alm = alm;
    c.alon = alon != 0;
    anim_clock_draw(face, b, w, h, w, t, &c);
    to_rgba(b, w * h, 0);
    return b;
}

EXPORT("dd_clock_zone") int dd_clock_zone(int face, int x, int y) { return anim_clock_zone(face, x, y); }
EXPORT("dd_clock_faces") int dd_clock_faces(void) { return ANIM_CLOCK_FACES; }
// face retro: cor dos píxeis (guardada no navegador) e o nome da cor em s_str (devolve o comprimento)
EXPORT("dd_clock_pal") void dd_clock_pal(int pal) { s_clk.pal = ((pal % CLK_RETRO_PALS) + CLK_RETRO_PALS) % CLK_RETRO_PALS; }
EXPORT("dd_clock_pals") int dd_clock_pals(void) { return CLK_RETRO_PALS; }
EXPORT("dd_clock_pal_name") int dd_clock_pal_name(int pal)
{
    const char *n = anim_retro_pal_name(pal);
    int len = (int)strlen(n);
    char *o = dd_str(len);
    if (o) memcpy(o, n, len);
    return len;
}
// nome da face em s_str (devolve o comprimento)
EXPORT("dd_clock_name") int dd_clock_name(int face)
{
    const char *n = anim_clock_name(face);
    int len = (int)strlen(n);
    char *o = dd_str(len);
    if (o) memcpy(o, n, len);
    return len;
}

// ---------------------------------------------------------------------------------------- avisos
// s_str: o nome que se escreve por baixo do sprite ("from" ou "title")
EXPORT("dd_notify_start") void dd_notify_start(int kind, int sprite)
{
    if (sprite < 0) sprite = kind == 1 ? SPR_CLOCK : kind == 2 ? SPR_PLANE : SPR_MAIL;
    anim_notify_start(sprite, s_str ? s_str : "", kind);
}

EXPORT("dd_sprite_id") int dd_sprite_id(void) { return anim_sprite_id(s_str); }

EXPORT("dd_notify") uint32_t *dd_notify(int w, int h, float t)
{
    uint32_t *b = dd_buf(w, h);
    if (!b) return NULL;
    memset(b, 0, (size_t)w * h * 4);   // fundo transparente: a página escurece por baixo
    anim_notify_draw(b, w, h, w, t);
    to_rgba(b, w * h, 1);
    return b;
}

EXPORT("dd_notify_color") uint32_t dd_notify_color(int kind, int which) { return anim_notify_color(kind, which); }

// ---------------------------------------------------------------------------------------- rádio
static uint16_t *s_radio;

EXPORT("dd_radio_reset") void dd_radio_reset(void) { radio_reset(); }

EXPORT("dd_radio_apply") void dd_radio_apply(void)
{
    cJSON *m = cJSON_Parse(s_str ? s_str : "");
    if (m) radio_apply(m);
    cJSON_Delete(m);
}

// RGB565 do radio.c -> RGBA (480x424)
EXPORT("dd_radio") uint32_t *dd_radio(int page, float now)
{
    if (!s_radio) {
        s_radio = malloc(RADIO_W * RADIO_H * 2);
        if (s_radio) anim_out16(s_radio, true);   // o radio.c e a fonte do anim.c escrevem nele em RGB565
    }
    uint32_t *b = dd_buf(RADIO_W, RADIO_H);
    if (!s_radio || !b) return NULL;
    radio_draw(s_radio, page, now);
    for (int i = 0; i < RADIO_W * RADIO_H; i++) {
        uint16_t v = s_radio[i];
        uint32_t r = (v >> 11) & 0x1F, g = (v >> 5) & 0x3F, bl = v & 0x1F;
        r = (r << 3) | (r >> 2);
        g = (g << 2) | (g >> 4);
        bl = (bl << 3) | (bl >> 2);
        b[i] = 0xFF000000u | (bl << 16) | (g << 8) | r;
    }
    return b;
}

EXPORT("dd_radio_target") int dd_radio_target(void) { return radio_target(); }
EXPORT("dd_radio_set_target") void dd_radio_set_target(int f10) { radio_set_target(f10); }
EXPORT("dd_radio_dragging") void dd_radio_dragging(int on) { radio_dragging(on != 0); }
EXPORT("dd_radio_seek") int dd_radio_seek(int dir) { return radio_seek(dir); }
EXPORT("dd_radio_list_at") int dd_radio_list_at(int y, float scroll) { return radio_list_at(y, scroll); }
EXPORT("dd_radio_list_count") int dd_radio_list_count(void) { return radio_list_count(); }
EXPORT("dd_radio_list_scroll") void dd_radio_list_scroll(float s) { radio_list_scroll(s); }
EXPORT("dd_radio_busy") int dd_radio_busy(void) { return radio_busy(); }
EXPORT("dd_radio_free_armed") void dd_radio_free_armed(int on) { radio_free_armed(on != 0); }

EXPORT("dd_init") void dd_init(void) { anim_init(); }
