// DashDeck³ — painel portátil em cubo para o uConsole, por Wi-Fi (Waveshare ESP32-S3-Touch-AMOLED-2.16)
#include <string.h>

#include "audio.h"
#include "sd.h"
#include "bsp/esp-bsp.h"
#include "deck.h"
#include "esp_log.h"
#include "esp_heap_caps.h"
#include "imu.h"
#include "keys.h"
#include "link.h"
#include "net.h"
#include "nvs_flash.h"
#include "ota.h"
#include "power.h"
#include "cJSON.h"
#include "relay.h"
#include "ui.h"

static const char *TAG = "deck3";

static void on_msg(const cJSON *msg, link_via_t via)
{
    if (net_handle_cfg(msg, via)) return;   // wifi, token, host, cfg?
    if (relay_handle_cfg(msg, via, via == LINK_WIFI && relay_up())) return;   // relay, relay?
    if (ota_handle(msg)) return;
    if (power_handle(msg, via)) return;     // bat?
    if (sd_handle(msg, via)) return;         // sd?, ls, file, rm
    ui_handle(msg, via);
}

static void *json_malloc(size_t n)
{
    void *p = heap_caps_malloc(n, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    return p ? p : malloc(n);
}

void app_main(void)
{
    esp_err_t ret = nvs_flash_init();
    if (ret == ESP_ERR_NVS_NO_FREE_PAGES || ret == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        ret = nvs_flash_init();
    }
    ESP_ERROR_CHECK(ret);
    mem_diag_init();
    // cJSON na PSRAM: as telas do dashd são centenas de nós pequenos (< 512 B, iam todos para a RAM interna; a
    // tela inicial chegava a levar a RAM interna livre a ~8 KB)
    cJSON_Hooks hooks = {.malloc_fn = json_malloc, .free_fn = heap_caps_free};
    cJSON_InitHooks(&hooks);

    lv_display_t *disp = bsp_display_start();
    mem_mark("display");   // também inicia o I2C partilhado (toque, PMU, IMU, codecs)
    if (!disp) {
        ESP_LOGE(TAG, "o display não arrancou");
    }
    sd_init();                                  // antes da ui: os ícones das boxes vêm do cartão
    mem_mark("cartao");
    ui_init(disp);
    mem_mark("ui");
    link_init(on_msg, ui_send_hello);
    mem_mark("link");
    power_init();
    keys_init();
    imu_init();
    mem_mark("pmu/botoes/imu");
    audio_init();
    mem_mark("audio");
    net_init();
    mem_mark("wifi iniciado");
    ESP_LOGI(TAG, "DashDeck³ %s pronto: interna %u livre (maior %u), psram %u", DECK3_FW_VERSION,
             (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL),
             (unsigned)heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL | MALLOC_CAP_DMA),
             (unsigned)heap_caps_get_free_size(MALLOC_CAP_SPIRAM));
}
