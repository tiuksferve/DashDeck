#include "imu.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

#include "bsp/esp-bsp.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/idf_additions.h"
#include "esp_heap_caps.h"
#include "link.h"
#include "qmi8658.h"
#include "ui.h"

static const char *TAG = "imu";

static qmi8658_dev_t s_dev;
static imu_info_t s_info = {.face = "?"};
static volatile int s_stream_hz;

static const char *dominant_face(float x, float y, float z)
{
    float ax = fabsf(x), ay = fabsf(y), az = fabsf(z);
    if (ax > ay && ax > az) return x > 0 ? "+x" : "-x";
    if (ay > az) return y > 0 ? "+y" : "-y";
    return z > 0 ? "+z" : "-z";
}

static void send_face(const char *face)
{
    link_send_event("imu", "face", face, NULL, NULL);
}

// Posição em pé sobre a mesa (medida na placa): normal = +y para cima (ay ≈ +8,9); girado 90° para a
// esquerda (botões à esquerda) = +x para cima (ax ≈ +9,6); girado 90° para a direita (botões à direita)
// = -x para cima (ax ≈ -9,6); deitado de costas = +z (az ≈ +8,6). O Pomodoro usa o giro para a direita.
// "Em pé" exige o ecrã na vertical (|az| pequeno, até ~20°), parado (giroscópio calmo) e 1 g;
// assim pegar no cubo, incliná-lo ou deitá-lo não conta como giro.
enum { ORI_NONE, ORI_UP, ORI_LEFT, ORI_RIGHT };

static int upright_pose(float ax, float ay, float az, float g, float gyro)
{
    if (fabsf(g - 9.81f) > 1.5f || fabsf(az) > 3.3f || gyro > 40) return ORI_NONE;
    if (ay > 8.0f && fabsf(ax) < 2.5f) return ORI_UP;
    if (ax > 8.0f && fabsf(ay) < 2.5f) return ORI_LEFT;
    if (ax < -8.0f && fabsf(ay) < 2.5f) return ORI_RIGHT;
    return ORI_NONE;
}

static float s_dmax;
static int s_good;

static void imu_task(void *arg)
{
    int ori = ORI_NONE, ori_cand = ORI_NONE;
    int64_t ori_t = 0;
    const char *stable = NULL, *cand = NULL;
    int64_t cand_t = 0, last_stream = 0, last_shake = 0;
    int shake_hits = 0;
    int64_t last_knock = 0, last_move = 0, quiet_from = 0, last_up = 0;
    int64_t shake_win = 0;
    while (true) {
        qmi8658_data_t d;
        if (qmi8658_read_sensor_data(&s_dev, &d) == ESP_OK &&
            fabsf(d.accelX) < 75 && fabsf(d.accelY) < 75 && fabsf(d.accelZ) < 75) {   // saturada = leitura inválida
            s_good++;
            s_info.ax = d.accelX; s_info.ay = d.accelY; s_info.az = d.accelZ;
            s_info.gx = d.gyroX; s_info.gy = d.gyroY; s_info.gz = d.gyroZ;
            int64_t now = esp_timer_get_time() / 1000;
            float g = sqrtf(d.accelX * d.accelX + d.accelY * d.accelY + d.accelZ * d.accelZ);
            // face estável: a mesma durante 400 ms e sem movimento brusco
            const char *f = dominant_face(d.accelX, d.accelY, d.accelZ);
            if (fabsf(g - 9.81f) < 2.5f) {
                if (f != cand) { cand = f; cand_t = now; }
                else if (f != stable && now - cand_t > 400) {
                    stable = f;
                    s_info.face = f;
                    send_face(f);
                    ui_wake();
                }
            }
            // giro para a direita em pé (Pomodoro) e regresso: a nova posição parada durante 800 ms
            float gyro = fabsf(d.gyroX) + fabsf(d.gyroY) + fabsf(d.gyroZ);
            int o = upright_pose(d.accelX, d.accelY, d.accelZ, g, gyro);
            if (o != ori_cand) { ori_cand = o; ori_t = now; }
            // em pé estável com o Pomodoro ou a varanda abertos (por exemplo, abertos sem passar por "em pé"): fecha
            else if (o == ORI_UP && now - ori_t > 800 && ui_rotated_open() && now - last_up > 1500) {
                last_up = now;
                ui_orient(0);
            }
            else if (o != ORI_NONE && o != ori && now - ori_t > 800) {
                // só o giro a partir de em pé abre: à direita o Pomodoro, à esquerda a varanda do Romeu
                if (ori == ORI_UP && (o == ORI_RIGHT || o == ORI_LEFT)) ui_orient(o == ORI_RIGHT ? 1 : 2);
                else if (o == ORI_UP && (ori == ORI_RIGHT || ori == ORI_LEFT)) ui_orient(0);
                static const char *ON[] = {"none", "up", "left", "right"};
                link_send_event("imu", "ori", ON[o], NULL, NULL);   // diagnóstico: a posição que o IMU viu
                ori = o;
            }
            // batida: um pico curto com o cubo parado antes (varanda, rádio). Mede-se o desvio do vetor em relação ao
            // vetor em repouso (média lenta), não do módulo a 9,81: o sensor deste cubo lê ~8,8 em pé, e uma batida
            // no topo (cubo assente na mesa) quase não muda o módulo. O lado vem do eixo x no 1.º instante do pico:
            // +x aponta para a direita de quem olha; bater do lado direito empurra o cubo para a esquerda (x < 0).
            static float r0[3] = {0, 0, 0};
            static int k_pend;           // batida a decidir: guarda o pico durante 30 ms
            static float k_vec[3], k_peak;
            static int64_t k_t0;
            if (r0[0] == 0 && r0[1] == 0 && r0[2] == 0 && fabsf(g - 9.81f) < 2) {
                r0[0] = d.accelX; r0[1] = d.accelY; r0[2] = d.accelZ;
            }
            float dx = d.accelX - r0[0], dy = d.accelY - r0[1], dz = d.accelZ - r0[2];
            float dev = sqrtf(dx * dx + dy * dy + dz * dz);
            // o repouso segue o cubo sempre que está quieto (também depois de pousado noutra face ou de um arranque
            // com uma 1.ª leitura má); um toque dura ~10 ms e quase não o mexe
            if (gyro < 20 && fabsf(g - 9.81f) < 2.5f) {
                float k = dev > 1.5f ? 0.05f : 0.02f;
                r0[0] += dx * k; r0[1] += dy * k; r0[2] += dz * k;
            }
            if (dev > s_dmax) s_dmax = dev;   // diagnóstico (vai no stream)
            if (dev > 1.2f) last_move = now;
            if (!k_pend && dev > 1.8f && dev < 40 && quiet_from && now - quiet_from > 300 && now - last_knock > 700 &&
                gyro < 250) {
                k_pend = 1;
                k_t0 = now;
                k_vec[0] = dx; k_vec[1] = dy; k_vec[2] = dz;
                k_peak = dev;
            } else if (k_pend) {
                if (dev > k_peak) k_peak = dev;
                if (now - k_t0 >= 30) {
                    k_pend = 0;
                    last_knock = now;
                    float ax = fabsf(k_vec[0]), rest = sqrtf(k_vec[1] * k_vec[1] + k_vec[2] * k_vec[2]);
                    int ev = ax > rest * 1.3f ? (k_vec[0] < 0 ? 4 : 3) : 1;   // 4 lado direito, 3 esquerdo, 1 topo/frente
                    char b[64];
                    snprintf(b, sizeof(b), "%.1f %.1f %.1f %.1f", k_peak, k_vec[0], k_vec[1], k_vec[2]);
                    link_send_event("imu", "ev", ev == 4 ? "knock_r" : ev == 3 ? "knock_l" : "knock", "dev", b);
                    ui_imu_event(ev);
                }
            }
            if (dev < 0.8f && now - last_move > 300) quiet_from = quiet_from ? quiet_from : now;
            else if (dev >= 0.8f && !k_pend) quiet_from = 0;
            // agitar: 4 picos acima de 2,2 g em menos de 800 ms (conta subidas, não amostras: lê-se a 200 Hz)
            static bool over;
            bool edge = false;
            if (!over && g > 2.2f * 9.81f) over = edge = true;
            else if (over && g < 1.8f * 9.81f) over = false;
            if (edge) {
                if (now - shake_win > 800) { shake_win = now; shake_hits = 0; }
                if (++shake_hits >= 4 && now - last_shake > 1500) {
                    last_shake = now;
                    shake_hits = 0;
                    ui_wake();
                    link_send_event("imu", "ev", "shake", NULL, NULL);
                    ui_imu_event(2);
                }
            }
            int hz = s_stream_hz;
            if (hz > 0 && now - last_stream >= 1000 / hz) {
                last_stream = now;
                cJSON *o = cJSON_CreateObject();
                cJSON_AddStringToObject(o, "t", "imu");
                cJSON_AddNumberToObject(o, "ax", roundf(d.accelX * 100) / 100);
                cJSON_AddNumberToObject(o, "ay", roundf(d.accelY * 100) / 100);
                cJSON_AddNumberToObject(o, "az", roundf(d.accelZ * 100) / 100);
                cJSON_AddNumberToObject(o, "gx", roundf(d.gyroX * 10) / 10);
                cJSON_AddNumberToObject(o, "gy", roundf(d.gyroY * 10) / 10);
                cJSON_AddNumberToObject(o, "gz", roundf(d.gyroZ * 10) / 10);
                cJSON_AddNumberToObject(o, "dmax", roundf(s_dmax * 10) / 10);   // maior desvio desde o anterior
                cJSON_AddNumberToObject(o, "n", s_good);                         // leituras válidas desde o anterior
                s_dmax = 0;
                s_good = 0;
                link_send(o);
                cJSON_Delete(o);
            }
        }
        vTaskDelay(pdMS_TO_TICKS(5));    // 200 Hz (o sensor dá 250): uma batida dura poucos ms
    }
}

void imu_init(void)
{
    i2c_master_bus_handle_t bus = bsp_i2c_get_handle();
    if (!bus) return;
    if (qmi8658_init(&s_dev, bus, QMI8658_ADDRESS_HIGH) != ESP_OK &&
        qmi8658_init(&s_dev, bus, QMI8658_ADDRESS_LOW) != ESP_OK) {
        ESP_LOGE(TAG, "QMI8658 não encontrado");
        return;
    }
    qmi8658_set_accel_range(&s_dev, QMI8658_ACCEL_RANGE_8G);
    qmi8658_set_accel_odr(&s_dev, QMI8658_ACCEL_ODR_250HZ);
    qmi8658_set_gyro_range(&s_dev, QMI8658_GYRO_RANGE_512DPS);
    qmi8658_set_gyro_odr(&s_dev, QMI8658_GYRO_ODR_250HZ);
    // passa-baixo do acelerómetro (13,37% do ODR, ~33 Hz): um toque de 1-2 ms espalha-se por ~10 ms e apanha-se a
    // ~130 leituras por segundo (sem ele, as batidas no topo com o cubo na mesa passavam entre leituras)
    uint8_t c5 = 0;
    qmi8658_read_register(&s_dev, QMI8658_CTRL5, &c5, 1);
    qmi8658_write_register(&s_dev, QMI8658_CTRL5, (c5 & ~0x07) | 0x07);
    qmi8658_set_accel_unit_mps2(&s_dev, true);
    qmi8658_set_gyro_unit_dps(&s_dev, true);
    s_info.ok = true;
    xTaskCreatePinnedToCoreWithCaps(imu_task, "imu", 4096, NULL, 3, NULL, tskNO_AFFINITY, MALLOC_CAP_SPIRAM);   // stack na PSRAM: não escreve na flash
}

void imu_get(imu_info_t *out)
{
    *out = s_info;
}

void imu_handle(const cJSON *msg)
{
    const cJSON *st = cJSON_GetObjectItem(msg, "stream");
    if (cJSON_IsNumber(st)) {
        int hz = st->valueint;
        s_stream_hz = hz < 0 ? 0 : hz > 50 ? 50 : hz;
    }
    if (cJSON_IsTrue(cJSON_GetObjectItem(msg, "face?"))) send_face(s_info.face);
}
