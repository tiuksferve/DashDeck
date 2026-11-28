// Relay MQTT com cifra de ponta a ponta (ver relay.h).
#include "relay.h"

#include <stdio.h>
#include <string.h>

#include "esp_crt_bundle.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_random.h"
#include "freertos/FreeRTOS.h"
#include "freertos/event_groups.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "mbedtls/gcm.h"
#include "mbedtls/md.h"
#include "mbedtls/sha256.h"
#include "mqtt_client.h"
#include "nvs.h"

static const char *TAG = "relay";

#define RX_MAX (64 * 1024)
#define BIT_CONN  BIT0
#define BIT_SESS  BIT1
#define BIT_DOWN  BIT2

static char s_host[96], s_user[48], s_pass[72];
static int s_port = 8883;
static bool s_force;
static bool s_en = true;   // relay ativo (o interruptor da Config, igual no dashd)
static esp_mqtt_client_handle_t s_cli;
static EventGroupHandle_t s_ev;
static char s_tu[48], s_td[48];          // tópicos up/down
static uint8_t s_k[32], s_ks[32], s_nc[16];
static uint64_t s_ctr_tx, s_ctr_rx;     // contadores da sessão
static volatile bool s_up;
static portMUX_TYPE s_mux = portMUX_INITIALIZER_UNLOCKED;
static uint8_t *s_rx;                   // remontagem de mensagens grandes (PSRAM)
static size_t s_rx_len;
// lote de mensagens à espera de envio (ver relay_send)
#define BATCH_MAX (12 * 1024)
#define BATCH_MS 15
static char *s_batch;
static size_t s_blen;
static SemaphoreHandle_t s_bmx;
static TaskHandle_t s_flusher;

// ------------------------------------------------------------------------------------------ NVS

static void nvs_str(nvs_handle_t h, const char *k, char *out, size_t n)
{
    size_t sz = n;
    if (nvs_get_str(h, k, out, &sz) != ESP_OK) out[0] = '\0';
}

void relay_init(void)
{
    s_ev = xEventGroupCreate();
    nvs_handle_t h;
    if (nvs_open("relay", NVS_READONLY, &h) == ESP_OK) {
        nvs_str(h, "rl_host", s_host, sizeof(s_host));
        nvs_str(h, "rl_user", s_user, sizeof(s_user));
        nvs_str(h, "rl_pass", s_pass, sizeof(s_pass));
        int32_t p = 8883;
        if (nvs_get_i32(h, "rl_port", &p) == ESP_OK) s_port = p;
        uint8_t f = 0;
        if (nvs_get_u8(h, "rl_force", &f) == ESP_OK) s_force = f;
        uint8_t en = 1;
        if (nvs_get_u8(h, "rl_en", &en) == ESP_OK) s_en = en;
        nvs_close(h);
    }
}

static void save(void)
{
    nvs_handle_t h;
    if (nvs_open("relay", NVS_READWRITE, &h) != ESP_OK) return;
    nvs_set_str(h, "rl_host", s_host);
    nvs_set_str(h, "rl_user", s_user);
    nvs_set_str(h, "rl_pass", s_pass);
    nvs_set_i32(h, "rl_port", s_port);
    nvs_set_u8(h, "rl_force", s_force);
    nvs_set_u8(h, "rl_en", s_en);
    nvs_commit(h);
    nvs_close(h);
}

bool relay_configured(void)
{
    return s_host[0] && s_user[0] && s_pass[0];
}

bool relay_enabled(void)
{
    return s_en;
}

bool relay_usable(void)
{
    return s_en && relay_configured();
}

bool relay_forced(void)
{
    return s_force && relay_usable();
}

bool relay_up(void)
{
    return s_up;
}

// ------------------------------------------------------------------------------------------ cifra

static void hmac(const uint8_t *key, const uint8_t *a, size_t na, const uint8_t *b, size_t nb, const uint8_t *c,
                 size_t nc, uint8_t out[32])
{
    const mbedtls_md_info_t *md = mbedtls_md_info_from_type(MBEDTLS_MD_SHA256);
    mbedtls_md_context_t ctx;
    mbedtls_md_init(&ctx);
    mbedtls_md_setup(&ctx, md, 1);
    mbedtls_md_hmac_starts(&ctx, key, 32);
    mbedtls_md_hmac_update(&ctx, a, na);
    if (b) mbedtls_md_hmac_update(&ctx, b, nb);
    if (c) mbedtls_md_hmac_update(&ctx, c, nc);
    mbedtls_md_hmac_finish(&ctx, out);
    mbedtls_md_free(&ctx);
}

static void nonce(uint8_t n[12], uint32_t dir, uint64_t ctr)
{
    n[0] = dir >> 24, n[1] = dir >> 16, n[2] = dir >> 8, n[3] = dir;
    for (int i = 0; i < 8; i++) n[4 + i] = (uint8_t)(ctr >> (56 - 8 * i));
}

// 'D' ctr cifrado tag; devolve o tamanho ou -1
static int seal(const uint8_t *pt, size_t len, uint8_t *out, uint64_t ctr)
{
    uint8_t n[12];
    nonce(n, 2, ctr);
    out[0] = 'D';
    memcpy(out + 1, n + 4, 8);
    mbedtls_gcm_context g;
    mbedtls_gcm_init(&g);
    int r = mbedtls_gcm_setkey(&g, MBEDTLS_CIPHER_ID_AES, s_ks, 256);
    if (!r) r = mbedtls_gcm_crypt_and_tag(&g, MBEDTLS_GCM_ENCRYPT, len, n, 12, NULL, 0, pt, out + 9, 16, out + 9 + len);
    mbedtls_gcm_free(&g);
    return r ? -1 : (int)(9 + len + 16);
}

static int open_frame(const uint8_t *in, size_t len, uint8_t *out)
{
    if (len < 9 + 16 || in[0] != 'D') return -1;
    uint64_t ctr = 0;
    for (int i = 0; i < 8; i++) ctr = ctr << 8 | in[1 + i];
    if (ctr <= s_ctr_rx && s_ctr_rx) return -1;   // repetida ou fora de ordem
    uint8_t n[12];
    nonce(n, 1, ctr);
    size_t ml = len - 9 - 16;
    mbedtls_gcm_context g;
    mbedtls_gcm_init(&g);
    int r = mbedtls_gcm_setkey(&g, MBEDTLS_CIPHER_ID_AES, s_ks, 256);
    if (!r) r = mbedtls_gcm_auth_decrypt(&g, ml, n, 12, NULL, 0, in + 9 + ml, 16, in + 9, out);
    mbedtls_gcm_free(&g);
    if (r) return -1;
    s_ctr_rx = ctr;
    return (int)ml;
}

// ------------------------------------------------------------------------------------------ MQTT

static void on_frame(const uint8_t *d, size_t len)
{
    if (len >= 1 + 16 + 32 && d[0] == 'S' && !s_up) {   // resposta do dashd à sessão
        uint8_t mac[32], m2[32];
        hmac(s_k, (const uint8_t *)"S", 1, s_nc, 16, d + 1, 16, mac);
        if (memcmp(mac, d + 17, 32) != 0) {
            ESP_LOGW(TAG, "sessão: assinatura errada (token diferente?)");
            return;
        }
        hmac(s_k, (const uint8_t *)"K", 1, s_nc, 16, d + 1, 16, m2);
        memcpy(s_ks, m2, 32);
        s_ctr_tx = s_ctr_rx = 0;
        s_up = true;
        xEventGroupSetBits(s_ev, BIT_SESS);
        return;
    }
    if (len == 1 && d[0] == 'R') {   // o dashd não conhece esta sessão (reiniciou): recomeçar
        if (s_up) {
            ESP_LOGW(TAG, "o dashd pediu sessão nova");
            s_up = false;
            net_relay_down();
        }
        return;
    }
    if (!s_up || d[0] != 'D') return;
    uint8_t *pt = heap_caps_malloc(len, MALLOC_CAP_SPIRAM);
    if (!pt) return;
    int n = open_frame(d, len, pt);
    if (n > 0) link_push((const char *)pt, n, LINK_WIFI);
    else ESP_LOGW(TAG, "mensagem rejeitada (%u B)", (unsigned)len);
    heap_caps_free(pt);
}

static void mqtt_ev(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    esp_mqtt_event_handle_t e = data;
    switch (id) {
    case MQTT_EVENT_CONNECTED:
        esp_mqtt_client_subscribe(s_cli, s_td, 1);
        xEventGroupSetBits(s_ev, BIT_CONN);
        break;
    case MQTT_EVENT_DISCONNECTED:
    case MQTT_EVENT_ERROR:
        if (id == MQTT_EVENT_ERROR) ESP_LOGW(TAG, "erro MQTT");
        if (s_up) net_relay_down();
        s_up = false;
        xEventGroupSetBits(s_ev, BIT_DOWN);
        break;
    case MQTT_EVENT_DATA: {
        size_t tot = e->total_data_len, off = e->current_data_offset;
        if (tot == (size_t)e->data_len) {   // inteira
            on_frame((const uint8_t *)e->data, e->data_len);
            break;
        }
        if (tot > RX_MAX) break;
        if (off == 0) {
            heap_caps_free(s_rx);
            s_rx = heap_caps_malloc(tot, MALLOC_CAP_SPIRAM);
            s_rx_len = 0;
        }
        if (!s_rx || off != s_rx_len) break;
        memcpy(s_rx + off, e->data, e->data_len);
        s_rx_len += e->data_len;
        if (s_rx_len == tot) {
            on_frame(s_rx, tot);
            heap_caps_free(s_rx);
            s_rx = NULL;
        }
        break;
    }
    default:
        break;
    }
}

void relay_stop(void)
{
    s_up = false;
    if (s_bmx) {
        xSemaphoreTake(s_bmx, portMAX_DELAY);
        s_blen = 0;
        xSemaphoreGive(s_bmx);
    }
    if (s_cli) {
        esp_mqtt_client_stop(s_cli);
        esp_mqtt_client_destroy(s_cli);
        s_cli = NULL;
    }
    heap_caps_free(s_rx);
    s_rx = NULL;
}

bool relay_connect(const char *dev_id, const char *token, int timeout_ms)
{
    if (!relay_configured() || !token || !token[0]) return false;
    relay_stop();
    // chave do token
    mbedtls_sha256_context sh;
    mbedtls_sha256_init(&sh);
    mbedtls_sha256_starts(&sh, 0);
    mbedtls_sha256_update(&sh, (const uint8_t *)"dashdeck-relay-v1", 17);
    mbedtls_sha256_update(&sh, (const uint8_t *)token, strlen(token));
    mbedtls_sha256_finish(&sh, s_k);
    mbedtls_sha256_free(&sh);
    snprintf(s_tu, sizeof(s_tu), "dashdeck/%s/u", dev_id);
    snprintf(s_td, sizeof(s_td), "dashdeck/%s/d", dev_id);
    char uri[128], cid[40];
    snprintf(uri, sizeof(uri), "mqtts://%s:%d", s_host, s_port);
    snprintf(cid, sizeof(cid), "deck3-%s", dev_id);
    esp_mqtt_client_config_t cfg = {
        .broker.address.uri = uri,
        .broker.verification.crt_bundle_attach = esp_crt_bundle_attach,
        .credentials.username = s_user,
        .credentials.client_id = cid,
        .credentials.authentication.password = s_pass,
        .session.keepalive = 30,
        .network.disable_auto_reconnect = true,
        .network.timeout_ms = 8000,
        .buffer.size = 16384,
        .buffer.out_size = 8192,
        .task.stack_size = 6144,
    };
    xEventGroupClearBits(s_ev, BIT_CONN | BIT_SESS | BIT_DOWN);
    s_cli = esp_mqtt_client_init(&cfg);
    if (!s_cli) return false;
    esp_mqtt_client_register_event(s_cli, ESP_EVENT_ANY_ID, mqtt_ev, NULL);
    esp_mqtt_client_start(s_cli);
    EventBits_t b = xEventGroupWaitBits(s_ev, BIT_CONN | BIT_DOWN, pdFALSE, pdFALSE, pdMS_TO_TICKS(timeout_ms));
    if (!(b & BIT_CONN)) {
        ESP_LOGW(TAG, "broker sem resposta");
        relay_stop();
        return false;
    }
    // sessão: Nc aleatório; o dashd responde 'S' (até 3 tentativas: o dashd pode estar a ligar-se)
    for (int tries = 0; tries < 3 && !s_up; tries++) {
        esp_fill_random(s_nc, sizeof(s_nc));
        uint8_t h[17] = {'H'};
        memcpy(h + 1, s_nc, 16);
        esp_mqtt_client_publish(s_cli, s_tu, (const char *)h, sizeof(h), 1, 0);
        b = xEventGroupWaitBits(s_ev, BIT_SESS | BIT_DOWN, pdFALSE, pdFALSE, pdMS_TO_TICKS(timeout_ms / 3));
        if (b & BIT_DOWN) break;
    }
    if (!s_up) {
        ESP_LOGW(TAG, "o dashd não respondeu pelo relay");
        relay_stop();
        return false;
    }
    ESP_LOGI(TAG, "ligado pelo relay (%s)", s_host);
    return true;
}

// envia já um bloco (uma ou várias mensagens separadas por '\n'), cifrado
static int publish_now(const char *data, size_t len)
{
    if (!s_up || !s_cli || !len) return -1;
    uint8_t *out = heap_caps_malloc(len + 9 + 16, MALLOC_CAP_SPIRAM);
    if (!out) return -1;
    taskENTER_CRITICAL(&s_mux);
    uint64_t ctr = ++s_ctr_tx;
    taskEXIT_CRITICAL(&s_mux);
    int n = seal((const uint8_t *)data, len, out, ctr);
    int r = n > 0 ? esp_mqtt_client_publish(s_cli, s_tu, (const char *)out, n, 0, 0) : -1;
    heap_caps_free(out);
    return r < 0 ? -1 : 0;
}

// Rajadas de mensagens pequenas (capturas do ecrã, listas) juntam-se num só envio: o broker gratuito limita as
// mensagens por segundo e descartava o excesso. Junta até BATCH_MAX bytes ou BATCH_MS; o dashd separa por '\n'.

static void flush_locked(void)
{
    if (s_blen) publish_now(s_batch, s_blen);
    s_blen = 0;
}

static void flusher_task(void *arg)
{
    for (;;) {
        ulTaskNotifyTake(pdTRUE, portMAX_DELAY);
        vTaskDelay(pdMS_TO_TICKS(BATCH_MS));   // deixa juntar as mensagens que vêm logo a seguir
        xSemaphoreTake(s_bmx, portMAX_DELAY);
        flush_locked();
        xSemaphoreGive(s_bmx);
    }
}

int relay_send(const char *data, size_t len)
{
    if (!s_up || !s_cli) return -1;
    if (!s_batch) {
        s_batch = heap_caps_malloc(BATCH_MAX, MALLOC_CAP_SPIRAM);
        s_bmx = xSemaphoreCreateMutex();
        // stack na PSRAM: só escreve na rede (TLS), não na flash
        xTaskCreatePinnedToCoreWithCaps(flusher_task, "rl_tx", 6144, NULL, 5, &s_flusher, tskNO_AFFINITY,
                                        MALLOC_CAP_SPIRAM);
        if (!s_batch || !s_bmx || !s_flusher) return publish_now(data, len);
    }
    xSemaphoreTake(s_bmx, portMAX_DELAY);
    int r = 0;
    if (len + 1 > BATCH_MAX) {   // grande: sai sozinha (depois das que estavam à espera, pela ordem)
        flush_locked();
        r = publish_now(data, len);
    } else {
        if (s_blen + len + 1 > BATCH_MAX) flush_locked();
        if (s_blen) s_batch[s_blen++] = '\n';
        memcpy(s_batch + s_blen, data, len);
        s_blen += len;
        xTaskNotifyGive(s_flusher);
    }
    xSemaphoreGive(s_bmx);
    return r;
}

// ------------------------------------------------------------------------------------------ configuração

static void reply(link_via_t via, bool ok, const char *err)
{
    cJSON *o = cJSON_CreateObject();
    cJSON_AddStringToObject(o, "t", "relay");
    cJSON_AddBoolToObject(o, "ok", ok);
    if (err) cJSON_AddStringToObject(o, "err", err);
    cJSON_AddStringToObject(o, "host", s_host);
    cJSON_AddNumberToObject(o, "port", s_port);
    cJSON_AddStringToObject(o, "user", s_user);
    cJSON_AddBoolToObject(o, "pass", s_pass[0] != '\0');
    cJSON_AddBoolToObject(o, "force", s_force);
    cJSON_AddBoolToObject(o, "enabled", s_en);
    cJSON_AddBoolToObject(o, "up", s_up);
    link_send_via(o, via);
    cJSON_Delete(o);
}

bool relay_handle_cfg(const cJSON *msg, link_via_t via, bool via_relay)
{
    const char *t = cJSON_GetStringValue(cJSON_GetObjectItem(msg, "t"));
    if (!t) return false;
    if (!strcmp(t, "relay?")) {
        reply(via, true, NULL);
        return true;
    }
    if (strcmp(t, "relay") != 0) return false;
    const cJSON *f = cJSON_GetObjectItem(msg, "force");
    if (via_relay && (cJSON_GetObjectItem(msg, "host") || cJSON_GetObjectItem(msg, "user") ||
                      cJSON_GetObjectItem(msg, "pass") || cJSON_GetObjectItem(msg, "clear"))) {
        reply(via, false, "credenciais só pela USB ou pela rede de casa");   // o "force" pode mudar-se por aqui
        return true;
    }
    const char *host = cJSON_GetStringValue(cJSON_GetObjectItem(msg, "host"));
    const char *user = cJSON_GetStringValue(cJSON_GetObjectItem(msg, "user"));
    const char *pass = cJSON_GetStringValue(cJSON_GetObjectItem(msg, "pass"));
    const cJSON *port = cJSON_GetObjectItem(msg, "port");
    if (host) strlcpy(s_host, host, sizeof(s_host));
    if (user) strlcpy(s_user, user, sizeof(s_user));
    if (pass) strlcpy(s_pass, pass, sizeof(s_pass));
    if (cJSON_IsNumber(port)) s_port = port->valueint;
    bool was_force = s_force, was_en = s_en;
    if (cJSON_IsBool(f)) s_force = cJSON_IsTrue(f);
    const cJSON *en = cJSON_GetObjectItem(msg, "enabled");   // interruptor (também pelo relay)
    if (cJSON_IsBool(en)) s_en = cJSON_IsTrue(en);
    if (cJSON_IsTrue(cJSON_GetObjectItem(msg, "clear"))) s_host[0] = s_user[0] = s_pass[0] = '\0', s_force = false;
    save();
    reply(via, true, NULL);
    bool keep = cJSON_IsTrue(cJSON_GetObjectItem(msg, "keep"));   // testes: muda sem largar a ligação atual
    if (!keep && (s_force != was_force || (was_en && !s_en && s_up))) net_relay_down();   // volta a procurar
    return true;
}

const char *relay_host(void)
{
    return relay_configured() ? s_host : "";
}
