#include "audio.h"

#include <math.h>
#include <string.h>

#include "bsp/esp-bsp.h"
#include "esp_codec_dev.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/task.h"
#include "freertos/idf_additions.h"
#include "esp_heap_caps.h"
#include "link.h"
#include "store.h"

static const char *TAG = "audio";

#define RATE   16000
#define CHANS  2
#define FRAMES 256

typedef struct {
    int16_t freq, ms;
    int8_t vol;
} tone_t;

static esp_codec_dev_handle_t s_spk, s_mic;
static QueueHandle_t s_tones;
static volatile int s_mic_hz;
static volatile bool s_mic_local;          // varanda aberta: nível do microfone só para o cubo
static volatile float s_mic_db = -120;
static int s_vol = 60;

void audio_tone(int freq, int ms, int vol)
{
    if (!s_tones) return;
    tone_t t = {.freq = freq, .ms = ms, .vol = vol};
    xQueueSend(s_tones, &t, 0);
}

// ---- áudio em contínuo (rádio): PCM 16 bits mono a 16 kHz que chega pelo WebSocket. Fila circular na PSRAM com um
// só produtor (tarefa do WebSocket) e um só consumidor (tarefa de saída). Começa a tocar com 300 ms na fila; se a
// fila passar de 800 ms (o relógio do SDR é um pouco mais rápido que o do I2S), salta para os 300 ms.
#define SR_CAP (RATE * 2)
static int16_t *s_sr;
static volatile uint32_t s_sr_w, s_sr_r;
static volatile bool s_sr_on;
static volatile uint32_t s_sr_bytes, s_sr_under;   // estatística (kB/s, falhas)
static volatile uint32_t s_sr_pre = RATE * 3 / 10;   // fila alvo (amostras): 300 ms (Rádio); o Tracker pede mais

void audio_stream(bool on)
{
    if (!on) s_sr_pre = RATE * 3 / 10;   // a próxima (ex.: a box Rádio) volta aos 300 ms
    if (on && !s_sr) s_sr = heap_caps_calloc(SR_CAP, sizeof(int16_t), MALLOC_CAP_SPIRAM);
    if (on && !s_sr) return;
    s_sr_r = s_sr_w;
    if (on && !s_sr_on) s_sr_under = 0;
    s_sr_on = on;
}

void audio_stream_push(const uint8_t *pcm, size_t len)
{
    if (!s_sr_on || !s_sr) return;
    int n = (int)(len / 2);
    uint32_t w = s_sr_w;
    if (w - s_sr_r + n > SR_CAP) return;   // cheia: deita fora (não devia acontecer)
    for (int i = 0; i < n; i++) s_sr[(w + i) % SR_CAP] = (int16_t)(pcm[i * 2] | pcm[i * 2 + 1] << 8);
    __atomic_store_n(&s_sr_w, w + n, __ATOMIC_RELEASE);
    s_sr_bytes += len;
}

int audio_stream_ms(void)
{
    return s_sr_on ? (int)((s_sr_w - s_sr_r) * 1000 / RATE) : 0;
}

uint32_t audio_stream_under(void)   // falhas (fila vazia a meio) desde que o áudio contínuo ligou
{
    return s_sr_under;
}

uint32_t audio_stream_bytes(void)   // bytes recebidos desde a última chamada
{
    uint32_t b = s_sr_bytes;
    s_sr_bytes = 0;
    return b;
}

static void play_tone(int16_t *buf, const tone_t *t, float *phase)
{
    esp_codec_dev_set_out_vol(s_spk, t->vol > 0 ? t->vol : s_vol);
    int total = RATE * t->ms / 1000, done = 0, fade = RATE / 200;   // rampas de 5 ms: sem estalos
    while (done < total) {
        int n = total - done > FRAMES ? FRAMES : total - done;
        for (int i = 0; i < n; i++) {
            int k = done + i;
            float env = 1.0f;
            if (k < fade) env = (float)k / fade;
            else if (total - k < fade) env = (float)(total - k) / fade;
            int16_t v = 0;
            if (t->freq > 0) {
                v = (int16_t)(sinf(*phase) * 12000 * env);
                *phase += 2 * (float)M_PI * t->freq / RATE;
                if (*phase > 2 * (float)M_PI) *phase -= 2 * (float)M_PI;
            }
            buf[i * 2] = buf[i * 2 + 1] = v;
        }
        esp_codec_dev_write(s_spk, buf, n * CHANS * sizeof(int16_t));
        done += n;
    }
    esp_codec_dev_set_out_vol(s_spk, s_vol);
}

// saída: os tons (avisos) têm prioridade; entre eles, o áudio em contínuo
static void tone_task(void *arg)
{
    int16_t *buf = heap_caps_malloc(FRAMES * CHANS * sizeof(int16_t), MALLOC_CAP_DEFAULT);
    tone_t t;
    float phase = 0;
    bool play = false;
    while (true) {
        if (xQueueReceive(s_tones, &t, s_sr_on ? 0 : pdMS_TO_TICKS(100)) == pdTRUE) {
            play_tone(buf, &t, &phase);
            continue;
        }
        if (!s_sr_on) {
            play = false;
            continue;
        }
        uint32_t used = __atomic_load_n(&s_sr_w, __ATOMIC_ACQUIRE) - s_sr_r;
        if (!play) {
            if (used < s_sr_pre) {
                vTaskDelay(pdMS_TO_TICKS(10));
                continue;
            }
            play = true;
        }
        if (used < FRAMES) {   // faltou: volta a encher antes de tocar
            play = false;
            s_sr_under++;
            continue;
        }
        const uint32_t pre = s_sr_pre;
        if (used > pre * 8 / 3) s_sr_r += used - pre;   // 800 ms com o alvo de 300
        // o relógio do SDR e o do I2S não batem certo: com pouca fila estica (255 -> 256 amostras), com muita
        // encolhe (257 -> 256); 0,4%, inaudível, e a fila fica à volta dos 300 ms sem falhas nem saltos
        used = __atomic_load_n(&s_sr_w, __ATOMIC_ACQUIRE) - s_sr_r;
        int take = used < pre * 2 / 3 ? FRAMES - 1 : used > pre * 3 / 2 ? FRAMES + 1 : FRAMES;
        uint32_t r = s_sr_r;
        for (int i = 0; i < FRAMES; i++) {
            float pos = (float)i * (take - 1) / (FRAMES - 1);
            int k = (int)pos;
            float fr = pos - k;
            int16_t a = s_sr[(r + k) % SR_CAP], b = s_sr[(r + k + 1) % SR_CAP];
            buf[i * 2] = buf[i * 2 + 1] = (int16_t)(a + (b - a) * fr);
        }
        s_sr_r = r + take;
        esp_codec_dev_write(s_spk, buf, FRAMES * CHANS * sizeof(int16_t));
    }
}

static volatile float s_peak_hold = -120;   // pico mais alto desde a última leitura (palmas)

static void mic_task(void *arg)
{
    const int n = 1024;
    int16_t *buf = heap_caps_malloc(n * CHANS * sizeof(int16_t), MALLOC_CAP_DEFAULT);
    TickType_t last = 0;
    while (true) {
        int hz = s_mic_hz;
        if (hz <= 0 && s_mic_local) hz = -10;   // só local: 10 leituras por segundo, nada para o host
        if (hz == 0) {
            vTaskDelay(pdMS_TO_TICKS(200));
            continue;
        }
        if (esp_codec_dev_read(s_mic, buf, n * CHANS * sizeof(int16_t)) != ESP_CODEC_DEV_OK) {
            vTaskDelay(pdMS_TO_TICKS(50));
            continue;
        }
        // todas as janelas contam (antes só uma a cada 1/hz s: palmas curtas caíam nos buracos); o pico mais alto
        // fica guardado até ser lido (audio_mic_peak_db)
        double acc = 0;
        int peak = 0;
        for (int i = 0; i < n * CHANS; i++) {
            int v = buf[i];
            acc += (double)v * v;
            if (abs(v) > peak) peak = abs(v);
        }
        float rms = sqrtf(acc / (n * CHANS));
        s_mic_db = 20 * log10f(rms / 32768.0f + 1e-6f);
        float pk = 20 * log10f(peak / 32768.0f + 1e-6f);
        if (pk > s_peak_hold) s_peak_hold = pk;
        if (xTaskGetTickCount() - last < pdMS_TO_TICKS(1000 / abs(hz))) continue;
        last = xTaskGetTickCount();
        if (hz < 0) continue;
        cJSON *o = cJSON_CreateObject();
        cJSON_AddStringToObject(o, "t", "mic");
        cJSON_AddNumberToObject(o, "db", roundf(20 * log10f(rms / 32768.0f + 1e-6f) * 10) / 10);
        cJSON_AddNumberToObject(o, "peak", roundf(20 * log10f(peak / 32768.0f + 1e-6f) * 10) / 10);
        link_send(o);
        cJSON_Delete(o);
    }
}

void audio_mic_local(bool on)
{
    s_mic_local = on;
    if (!on) s_mic_db = -120;
}

float audio_mic_db(void)
{
    return s_mic_db;
}

float audio_mic_peak_db(void)
{
    float p = s_peak_hold;
    s_peak_hold = -120;
    return p;
}

void audio_init(void)
{
    s_vol = store_get("vol", 60);
    s_spk = bsp_audio_codec_speaker_init();
    s_mic = bsp_audio_codec_microphone_init();
    if (!s_spk) {
        ESP_LOGE(TAG, "altifalante não iniciou");
        return;
    }
    esp_codec_dev_sample_info_t fs = {.sample_rate = RATE, .channel = CHANS, .bits_per_sample = 16};
    esp_codec_dev_open(s_spk, &fs);
    esp_codec_dev_set_out_vol(s_spk, s_vol);
    if (s_mic) {
        esp_codec_dev_open(s_mic, &fs);
        esp_codec_dev_set_in_gain(s_mic, 24.0f);
        xTaskCreatePinnedToCoreWithCaps(mic_task, "mic", 4096, NULL, 3, NULL, tskNO_AFFINITY, MALLOC_CAP_SPIRAM);   // stack na PSRAM: não escreve na flash
    }
    s_tones = xQueueCreate(16, sizeof(tone_t));
    // prioridade acima do LVGL, da rede e dos quadros (4): passa quase todo o tempo à espera do I2S, mas quando tem de
    // escrever não pode ficar atrás de um redesenho ou de um JPEG (o áudio contínuo ficava picotado)
    xTaskCreatePinnedToCoreWithCaps(tone_task, "tone", 4096, NULL, 10, NULL, tskNO_AFFINITY, MALLOC_CAP_SPIRAM);   // stack na PSRAM: não escreve na flash
}

static int num(const cJSON *o, const char *k, int def)
{
    const cJSON *v = cJSON_GetObjectItem(o, k);
    return cJSON_IsNumber(v) ? v->valueint : def;
}

bool audio_handle(const cJSON *msg)
{
    const char *t = cJSON_GetStringValue(cJSON_GetObjectItem(msg, "t"));
    if (!t) return false;
    if (strcmp(t, "beep") == 0) {
        audio_tone(num(msg, "f", 880), num(msg, "ms", 120), num(msg, "vol", 0));
    } else if (strcmp(t, "tones") == 0) {
        const cJSON *seq = cJSON_GetObjectItem(msg, "seq");
        int vol = num(msg, "vol", 0);
        const cJSON *it;
        cJSON_ArrayForEach(it, seq) {
            if (cJSON_GetArraySize(it) >= 2) {
                audio_tone(cJSON_GetArrayItem(it, 0)->valueint, cJSON_GetArrayItem(it, 1)->valueint, vol);
            }
        }
    } else if (strcmp(t, "stream") == 0) {   // áudio contínuo pedido pelo dashd (Tracker de satélites)
        int ms = num(msg, "ms", 300);           // fila alvo: mais folga para os atrasos do Wi-Fi
        s_sr_pre = (uint32_t)(RATE * (ms < 100 ? 100 : ms > 800 ? 800 : ms) / 1000);
        audio_stream(cJSON_IsTrue(cJSON_GetObjectItem(msg, "on")));
    } else if (strcmp(t, "vol") == 0) {
        s_vol = num(msg, "v", s_vol) + num(msg, "d", 0);   // "d": passo relativo
        if (s_vol < 0) s_vol = 0;
        if (s_vol > 100) s_vol = 100;
        if (s_spk) esp_codec_dev_set_out_vol(s_spk, s_vol);
        store_set("vol", s_vol);
    } else if (strcmp(t, "mic") == 0) {
        s_mic_hz = num(msg, "hz", 0);
    } else {
        return false;
    }
    return true;
}

int audio_get_vol(void)
{
    return s_vol;
}

void audio_set_vol(int v)
{
    s_vol = v < 0 ? 0 : v > 100 ? 100 : v;
    if (s_spk) esp_codec_dev_set_out_vol(s_spk, s_vol);
    store_set("vol", s_vol);
}
