#pragma once
// Box SNN: uma rede de neurónios de impulsos (LIF com aprendizagem STDP) que se vê a funcionar. Cada neurónio é um
// ponto colorido que brilha quando dispara; as ligações aparecem ténues (pelo peso aprendido) e cada disparo manda um
// impulso visível aos vizinhos. Sem ninguém mandar, a rede sincroniza; palmas em ritmo ensinam um período; sacudir o
// cubo espalha os pontos por igual na sua zona. Páginas: Rede, Dados (matriz de pesos, sincronia, processamento, impulsos) e
// Ajustes (no ui.c). Todas as funções chamam-se com o trinco do anim.c (ANIM no ui.c).
#include <stdbool.h>
#include <stdint.h>

#define SNN_W 480
#define SNN_H 424          // área do desenho (por cima da barra de rodapé)
#define SNN_MAX 120

typedef struct {
    int N;                 // neurónios (16..SNN_MAX)
    float eps;             // acoplamento: quanto um disparo empurra os vizinhos
    float aplus, aminus;   // STDP: reforço (pré antes de pós) e enfraquecimento
    float tau;             // constante de tempo da membrana (s)
    float noise;           // ruído por passo
    float R;               // alcance das ligações (px)
    bool vbar;             // mostrar o potencial de cada neurónio
} snn_par_t;

// Populações: três sentidos (cada um com o seu sensor e a sua zona no ecrã) e os neurónios internos, ao centro,
// que os ligam. As ligações entre sentidos começam fracas e a STDP reforça-as quando dois sentidos disparam juntos
// (ex.: palmas e uma batida ao mesmo tempo ligam a Audição ao Equilíbrio).
enum { SG_AUD, SG_TATO, SG_EQ, SG_INT, SG_N };
#define SG_SENS 3          // sentidos (os primeiros SG_SENS grupos)

bool snn_open(void);                 // reserva a rede e carrega os pesos do cartão; false sem memória
void snn_close(void);                // grava os pesos e liberta
void snn_update(float now);          // avança a simulação até ao instante now (s), em passos de 10 ms
void snn_draw(uint16_t *buf, int page, float now);   // página 0 rede, 1 dados (RGB565, SNN_W x SNN_H)
void snn_touch(int x, int y);
void snn_sense(int g, float level, const char *txt);   // sentido g: nível contínuo 0..1 e a leitura para mostrar
void snn_pulse(int g, float amount, int side);         // rajada no sentido g (side -1 metade esquerda, 1 direita, 0 todos)
void snn_clap(void);
void snn_shake(void);                // espalha os pontos por igual e baralha as fases
void snn_get(snn_par_t *p);
void snn_set(const snn_par_t *p);    // mudar N recomeça a rede (outra matriz de pesos)
void snn_forget(void);               // esquece o que aprendeu (pesos iniciais)
char *snn_weights_text(void);        // pesos para o cartão (texto; malloc PSRAM); NULL sem rede
