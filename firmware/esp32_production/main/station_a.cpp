// ESP32 A - Production station (ESP-IDF, C++17).
// Link: UART0 over the USB-UART bridge, SLIP framing, ATR records (CRC-16/CCITT-FALSE).
// Control channel test_id 0x0000 carries JSON; each valid frame gets a link ACK (test_id 0xFFFF).
// Production: one part per cycle; the next part waits until the gateway accepts the current one.
// QUEUE_FULL from the gateway holds the same part (backpressure), it is not a fault.
#include <cstdio>
#include <cstring>

#include "cJSON.h"
#include "driver/gpio.h"
#include "driver/uart.h"
#include "esp_log.h"
#include "esp_random.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "common.h"

static constexpr uart_port_t kUart = UART_NUM_0;
static constexpr int kBaud = 115200;
static constexpr uint32_t kLinkAckTimeoutMs = 200;
static constexpr int kLinkRetries = 3;
static constexpr uint32_t kPartAckTimeoutMs = 1000;
static constexpr int kPartAttempts = 5;
static constexpr size_t kMaxJson = 300;

struct LinkAck { uint32_t seq; };
struct CtrlMsg { char json[kMaxJson]; };
struct AppAck { char ref[24]; bool ok; char reason[16]; };

enum class Mode { Idle, Running, Paused };

static Mode s_mode = Mode::Idle;
static uint32_t s_target = 0, s_cycle_ms = 0, s_pid_base = 0, s_next = 0;
static bool s_comm_fault = false;
static uint32_t s_tx_seq = 0;
static uint32_t s_mid_counter = 0;
static char s_session[24];
static QueueHandle_t s_link_ack_q, s_ctrl_q, s_app_ack_q;
static SemaphoreHandle_t s_tx_mutex, s_write_mutex, s_state_mutex;

static void uart_write_frame(const uint8_t* data, size_t len) {
    xSemaphoreTake(s_write_mutex, portMAX_DELAY);
    uart_write_bytes(kUart, data, len);
    xSemaphoreGive(s_write_mutex);
}

// Link ACK for a received control frame. Sent directly by the RX task, never waits.
static void send_link_ack(uint32_t seq) {
    uint8_t raw[16], wire[40];
    const size_t n = common::atr_encode(common::ATR_TEST_LINK_ACK, seq, nullptr, 0, raw, sizeof raw);
    const size_t m = common::slip_encode(raw, n, wire, sizeof wire);
    if (m > 0) uart_write_frame(wire, m);
}

// Sends one JSON envelope and waits for its link ACK, with bounded retries.
// Holds s_tx_mutex for the whole exchange so link ACKs cannot be mixed up.
static bool send_frame(const char* json) {
    const size_t len = std::strlen(json);
    if (len > common::ATR_MAX_PAYLOAD) return false;
    xSemaphoreTake(s_tx_mutex, portMAX_DELAY);
    const uint32_t seq = ++s_tx_seq;
    uint8_t atr_buf[common::ATR_HEADER_LEN + common::ATR_MAX_PAYLOAD + common::ATR_CRC_LEN];
    uint8_t wire[2 * sizeof atr_buf + 2];
    const size_t atr_len = common::atr_encode(common::ATR_TEST_CONTROL, seq,
                                           reinterpret_cast<const uint8_t*>(json),
                                           static_cast<uint16_t>(len), atr_buf, sizeof atr_buf);
    const size_t wire_len = common::slip_encode(atr_buf, atr_len, wire, sizeof wire);
    bool acked = false;
    for (int attempt = 0; attempt <= kLinkRetries && !acked; ++attempt) {
        uart_write_frame(wire, wire_len);
        const TickType_t until = xTaskGetTickCount() + pdMS_TO_TICKS(kLinkAckTimeoutMs);
        for (;;) {
            const TickType_t now = xTaskGetTickCount();
            if (now >= until) break;
            LinkAck ack{};
            if (xQueueReceive(s_link_ack_q, &ack, until - now) == pdTRUE && ack.seq == seq) {
                acked = true;
                break;
            }
        }
    }
    xSemaphoreGive(s_tx_mutex);
    return acked;
}

static cJSON* envelope(const char* type) {
    cJSON* m = cJSON_CreateObject();
    char mid[24];
    std::snprintf(mid, sizeof mid, "MA-%06lu", static_cast<unsigned long>(++s_mid_counter));
    cJSON_AddNumberToObject(m, "v", 1);
    cJSON_AddStringToObject(m, "t", type);
    cJSON_AddStringToObject(m, "mid", mid);
    cJSON_AddStringToObject(m, "ses", s_session);
    return m;
}

static bool send_json(cJSON* m) {
    char* text = cJSON_PrintUnformatted(m);
    cJSON_Delete(m);
    if (text == nullptr) return false;
    const bool ok = send_frame(text);
    cJSON_free(text);
    return ok;
}

// ---------------------------------------------------------------- RX task
static bool seen_mid(const char* mid) {
    static char ring[16][24];
    static int next = 0;
    for (auto& entry : ring) {
        if (std::strcmp(entry, mid) == 0) return true;
    }
    std::snprintf(ring[next], sizeof ring[next], "%s", mid);
    next = (next + 1) % 16;
    return false;
}

static void handle_frame(const uint8_t* frame, size_t len) {
    common::Atr atr{};
    if (!common::atr_decode(frame, len, atr)) return;  // CRC or length failure: silently dropped
    if (atr.test_id == common::ATR_TEST_LINK_ACK) {
        LinkAck ack{atr.seq};
        xQueueSend(s_link_ack_q, &ack, 0);
        return;
    }
    if (atr.test_id != common::ATR_TEST_CONTROL) return;
    send_link_ack(atr.seq);
    if (atr.payload_len >= kMaxJson) return;
    char json[kMaxJson];
    std::memcpy(json, atr.payload, atr.payload_len);
    json[atr.payload_len] = '\0';
    cJSON* m = cJSON_Parse(json);
    if (m == nullptr) return;
    const cJSON* t = cJSON_GetObjectItem(m, "t");
    const cJSON* mid = cJSON_GetObjectItem(m, "mid");
    if (cJSON_IsString(t) && cJSON_IsString(mid) && !seen_mid(mid->valuestring)) {
        if (std::strcmp(t->valuestring, "cmd") == 0) {
            CtrlMsg msg{};
            std::snprintf(msg.json, sizeof msg.json, "%s", json);
            xQueueSend(s_ctrl_q, &msg, 0);
        } else if (std::strcmp(t->valuestring, "ack") == 0) {
            AppAck ack{};
            const cJSON* ref = cJSON_GetObjectItem(m, "ref");
            const cJSON* ok = cJSON_GetObjectItem(m, "ok");
            const cJSON* reason = cJSON_GetObjectItem(m, "reason");
            if (cJSON_IsString(ref)) std::snprintf(ack.ref, sizeof ack.ref, "%s", ref->valuestring);
            ack.ok = cJSON_IsTrue(ok);
            if (cJSON_IsString(reason)) std::snprintf(ack.reason, sizeof ack.reason, "%s", reason->valuestring);
            xQueueSend(s_app_ack_q, &ack, 0);
        }
    }
    cJSON_Delete(m);
}

static void rx_task(void*) {
    common::SlipDecoder decoder;
    uint8_t chunk[64];
    for (;;) {
        const int n = uart_read_bytes(kUart, chunk, sizeof chunk, pdMS_TO_TICKS(20));
        for (int i = 0; i < n; ++i) {
            if (decoder.push(chunk[i]) == 1) handle_frame(decoder.data(), decoder.size());
        }
    }
}

// ---------------------------------------------------------------- control task
static void reply(cJSON* ack_or_null) {
    if (ack_or_null) send_json(ack_or_null);
}

static void ctrl_task(void*) {
    for (;;) {
        CtrlMsg msg{};
        xQueueReceive(s_ctrl_q, &msg, portMAX_DELAY);
        cJSON* m = cJSON_Parse(msg.json);
        if (m == nullptr) continue;
        const cJSON* op = cJSON_GetObjectItem(m, "op");
        const cJSON* cid = cJSON_GetObjectItem(m, "cid");
        const cJSON* mid = cJSON_GetObjectItem(m, "mid");
        bool applied = false;
        xSemaphoreTake(s_state_mutex, portMAX_DELAY);
        if (cJSON_IsString(op)) {
            if (std::strcmp(op->valuestring, "RUN") == 0) {
                const cJSON* target = cJSON_GetObjectItem(m, "target");
                const cJSON* cycle = cJSON_GetObjectItem(m, "cycle_ms");
                const cJSON* base = cJSON_GetObjectItem(m, "pid_base");
                const cJSON* next = cJSON_GetObjectItem(m, "next_index");
                if (cJSON_IsNumber(target) && cJSON_IsNumber(cycle) && cJSON_IsNumber(base) && cJSON_IsNumber(next)) {
                    s_target = static_cast<uint32_t>(target->valuedouble);
                    s_cycle_ms = static_cast<uint32_t>(cycle->valuedouble);
                    s_pid_base = static_cast<uint32_t>(base->valuedouble);
                    s_next = static_cast<uint32_t>(next->valuedouble);
                    s_comm_fault = false;
                    s_mode = Mode::Running;
                    applied = true;
                }
            } else if (std::strcmp(op->valuestring, "PAUSE") == 0) {
                s_mode = Mode::Paused;
                applied = true;
            } else if (std::strcmp(op->valuestring, "STOP") == 0) {
                s_mode = Mode::Idle;
                applied = true;
            }
        }
        xSemaphoreGive(s_state_mutex);

        if (cJSON_IsString(mid)) {
            cJSON* ack = envelope("ack");
            cJSON_AddStringToObject(ack, "ref", mid->valuestring);
            cJSON_AddBoolToObject(ack, "ok", applied);
            cJSON_AddStringToObject(ack, "reason", applied ? "" : "BAD_OP");
            reply(ack);
            if (applied && cJSON_IsString(cid)) {
                cJSON* res = envelope("res");
                cJSON_AddStringToObject(res, "ref", mid->valuestring);
                cJSON_AddStringToObject(res, "cid", cid->valuestring);
                cJSON_AddBoolToObject(res, "applied", true);
                reply(res);
            }
        }
        cJSON_Delete(m);
    }
}

// ---------------------------------------------------------------- production task
static void production_task(void*) {
    for (;;) {
        xSemaphoreTake(s_state_mutex, portMAX_DELAY);
        const bool active = s_mode == Mode::Running && s_next < s_target;
        const uint32_t cycle = s_cycle_ms, index = s_next, base = s_pid_base;
        xSemaphoreGive(s_state_mutex);
        if (!active) {
            vTaskDelay(pdMS_TO_TICKS(50));
            continue;
        }
        vTaskDelay(pdMS_TO_TICKS(cycle));  // production cycle time

        char pid[12], mid[24];
        std::snprintf(pid, sizeof pid, "P%06lu", static_cast<unsigned long>(base + index));
        std::snprintf(mid, sizeof mid, "MA-%06lu", static_cast<unsigned long>(++s_mid_counter));
        cJSON* part = cJSON_CreateObject();
        cJSON_AddNumberToObject(part, "v", 1);
        cJSON_AddStringToObject(part, "t", "part");
        cJSON_AddStringToObject(part, "mid", mid);
        cJSON_AddStringToObject(part, "pid", pid);
        cJSON_AddStringToObject(part, "ses", s_session);
        char* text = cJSON_PrintUnformatted(part);
        cJSON_Delete(part);

        bool accepted = false;
        int failures = 0;
        while (!accepted && text != nullptr) {
            if (!send_frame(text)) {
                if (++failures >= kPartAttempts) break;
                continue;
            }
            bool answered = false;
            for (;;) {  // wait for the ack that refers to this part
                AppAck ack{};
                if (xQueueReceive(s_app_ack_q, &ack, pdMS_TO_TICKS(kPartAckTimeoutMs)) != pdTRUE) break;
                if (std::strcmp(ack.ref, mid) != 0) continue;
                answered = true;
                if (ack.ok) {
                    accepted = true;
                } else if (std::strcmp(ack.reason, "QUEUE_FULL") == 0) {
                    vTaskDelay(pdMS_TO_TICKS(250));  // backpressure: hold the same part
                }
                break;
            }
            if (!answered && ++failures >= kPartAttempts) break;
        }
        cJSON_free(text);

        xSemaphoreTake(s_state_mutex, portMAX_DELAY);
        if (accepted) {
            ++s_next;
        } else if (s_mode == Mode::Running) {
            s_mode = Mode::Paused;
            s_comm_fault = true;
        }
        xSemaphoreGive(s_state_mutex);
    }
}

// ---------------------------------------------------------------- heartbeat task
static void heartbeat_task(void*) {
    for (;;) {
        vTaskDelay(pdMS_TO_TICKS(1000));
        // Hello is repeated every second: the gateway ignores it if the session is already known,
        // and it recovers the link if the gateway was started after this board.
        cJSON* hello = envelope("hello");
        cJSON_AddStringToObject(hello, "dev", "A");
        send_json(hello);

        xSemaphoreTake(s_state_mutex, portMAX_DELAY);
        const char* state = s_mode == Mode::Running ? "RUNNING" : (s_mode == Mode::Paused ? "PAUSED" : "IDLE");
        const uint32_t next = s_next;
        xSemaphoreGive(s_state_mutex);
        cJSON* hb = envelope("hb");
        cJSON_AddStringToObject(hb, "state", state);
        cJSON_AddNumberToObject(hb, "next", next);
        send_json(hb);
    }
}

extern "C" void station_a_start(void) {
    esp_log_level_set("*", ESP_LOG_NONE);  // no log text may reach the protocol UART
    std::snprintf(s_session, sizeof s_session, "A-%08X", static_cast<unsigned>(esp_random()));
    s_link_ack_q = xQueueCreate(8, sizeof(LinkAck));
    s_ctrl_q = xQueueCreate(4, sizeof(CtrlMsg));
    s_app_ack_q = xQueueCreate(4, sizeof(AppAck));
    s_tx_mutex = xSemaphoreCreateMutex();
    s_write_mutex = xSemaphoreCreateMutex();
    s_state_mutex = xSemaphoreCreateMutex();

    uart_config_t cfg{};
    cfg.baud_rate = kBaud;
    cfg.data_bits = UART_DATA_8_BITS;
    cfg.parity = UART_PARITY_DISABLE;
    cfg.stop_bits = UART_STOP_BITS_1;
    cfg.flow_ctrl = UART_HW_FLOWCTRL_DISABLE;
    cfg.source_clk = UART_SCLK_DEFAULT;
    ESP_ERROR_CHECK(uart_driver_install(kUart, 2048, 0, 0, nullptr, 0));
    ESP_ERROR_CHECK(uart_param_config(kUart, &cfg));
    ESP_ERROR_CHECK(uart_set_pin(kUart, GPIO_NUM_1, GPIO_NUM_3,
                                 UART_PIN_NO_CHANGE, UART_PIN_NO_CHANGE));

    xTaskCreate(rx_task, "rx", 4096, nullptr, 6, nullptr);
    xTaskCreate(ctrl_task, "ctrl", 6144, nullptr, 5, nullptr);
    xTaskCreate(production_task, "prod", 6144, nullptr, 5, nullptr);
    xTaskCreate(heartbeat_task, "hb", 4096, nullptr, 4, nullptr);
}
