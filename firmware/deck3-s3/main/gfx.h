#pragma once
// Desenho simples em RGB565 para os jogos (buffer GAME_W x GAME_H, cores em 0xRRGGBB). Tudo static inline.
#include <math.h>
#include <stdint.h>
#include <stdlib.h>

#include "anim.h"
#include "games.h"

#define GW GAME_W
#define GH GAME_H

static inline uint16_t g565(uint32_t c)
{
    return (uint16_t)(((c >> 8) & 0xF800) | ((c >> 5) & 0x07E0) | ((c & 0xFF) >> 3));
}

static inline uint32_t gmix(uint32_t a, uint32_t b, float t)
{
    if (t < 0) t = 0;
    if (t > 1) t = 1;
    int r = (int)(((a >> 16) & 255) + (((int)((b >> 16) & 255) - (int)((a >> 16) & 255)) * t));
    int g = (int)(((a >> 8) & 255) + (((int)((b >> 8) & 255) - (int)((a >> 8) & 255)) * t));
    int bl = (int)((a & 255) + (((int)(b & 255) - (int)(a & 255)) * t));
    return (uint32_t)(r << 16 | g << 8 | bl);
}

static inline void gput(uint16_t *b, int x, int y, uint32_t c)
{
    if ((unsigned)x < GW && (unsigned)y < GH) b[y * GW + x] = g565(c);
}

static inline void gdark(uint16_t *b, int x, int y)   // metade de cada canal (sombra)
{
    if ((unsigned)x < GW && (unsigned)y < GH) b[y * GW + x] = (uint16_t)((b[y * GW + x] >> 1) & 0x7BEF);
}

static inline void grect(uint16_t *b, int x, int y, int w, int h, uint32_t c)
{
    if (x < 0) { w += x; x = 0; }
    if (y < 0) { h += y; y = 0; }
    if (x + w > GW) w = GW - x;
    if (y + h > GH) h = GH - y;
    if (w <= 0 || h <= 0) return;
    uint16_t v = g565(c);
    for (int j = y; j < y + h; j++) {
        uint16_t *r = &b[j * GW + x];
        for (int i = 0; i < w; i++) r[i] = v;
    }
}

static inline void gvgrad(uint16_t *b, int y0, int y1, uint32_t c0, uint32_t c1, int bands)   // degradê em faixas
{
    for (int y = y0; y < y1; y++) {
        float t = (float)(y - y0) / (float)(y1 - y0);
        t = floorf(t * bands) / bands;
        grect(b, 0, y, GW, 1, gmix(c0, c1, t));
    }
}

static inline void gline(uint16_t *b, int x0, int y0, int x1, int y1, uint32_t c, int w)
{
    int dx = abs(x1 - x0), dy = -abs(y1 - y0), sx = x0 < x1 ? 1 : -1, sy = y0 < y1 ? 1 : -1, e = dx + dy;
    for (int n = 0; n < 4000; n++) {
        if (w <= 1) gput(b, x0, y0, c);
        else grect(b, x0 - w / 2, y0 - w / 2, w, w, c);
        if (x0 == x1 && y0 == y1) break;
        int e2 = 2 * e;
        if (e2 >= dy) { e += dy; x0 += sx; }
        if (e2 <= dx) { e += dx; y0 += sy; }
    }
}

static inline void gdisc(uint16_t *b, int cx, int cy, int r, uint32_t c)
{
    for (int y = -r; y <= r; y++)
        for (int x = -r; x <= r; x++)
            if (x * x + y * y <= r * r + r) gput(b, cx + x, cy + y, c);
}

static inline void gtext(uint16_t *b, const char *s, int x, int y, int sc, uint32_t col, uint32_t outline)
{
    pfont_draw((uint32_t *)b, GW, GH, GW, s, x, y, sc, col, outline, -1);
}

static inline void gtext_c(uint16_t *b, const char *s, int cx, int y, int sc, uint32_t col, uint32_t outline)
{
    gtext(b, s, cx - pfont_width(s, sc) / 2, y, sc, col, outline);
}

// painel de 16 bits (moldura clara em cima, escura em baixo) com até duas linhas de texto ao centro
static inline void gbanner(uint16_t *b, const char *l1, const char *l2, uint32_t c1)
{
    int w1 = pfont_width(l1, 4), w2 = l2 ? pfont_width(l2, 3) : 0, bw = (w1 > w2 ? w1 : w2) + 40;
    if (bw > GW - 10) bw = GW - 10;
    int bh = l2 ? 84 : 52, x = (GW - bw) / 2, y = (GH - bh) / 2;
    grect(b, x - 3, y - 3, bw + 6, bh + 6, 0x0B0E1A);
    grect(b, x, y, bw, bh, 0x2A2350);
    grect(b, x, y, bw, 2, 0xC9BCF2);
    grect(b, x, y + bh - 2, bw, 2, 0x463B73);
    gtext_c(b, l1, GW / 2, y + 12, 4, c1, 0x0B0E1A);
    if (l2) gtext_c(b, l2, GW / 2, y + 52, 3, 0xE8F0FF, 0x0B0E1A);
}

static inline uint32_t ghash(int x, int y)
{
    uint32_t h = (uint32_t)x * 374761393u + (uint32_t)y * 668265263u;
    h = (h ^ (h >> 13)) * 1274126177u;
    return h ^ (h >> 16);
}
