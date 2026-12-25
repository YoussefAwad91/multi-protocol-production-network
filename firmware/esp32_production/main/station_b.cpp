// ESP32 B - Inspection station (ESP-IDF, C++17).
// Selectable TCP, UDP, MQTT, or Modbus TCP link; production messages use JSON semantics.
// Every command is answered with rcpt (delivery) -> ack (acceptance) -> res (completion).
// Verdicts are computed here only, with (num + K) mod N == 0. Duplicate ids replay the stored outcome.
#include <cstdio>
#include <cstdlib>
#include <cstring>

#include "cJSON.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_random.h"
#include "esp_system.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/event_groups.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "lwip/inet.h"
#include "lwip/sockets.h"
#include "common.h"
#include "mqtt_client.h"
#include "nvs.h"
#include "nvs_flash.h"
#include "production_modbus.h"
#include "role.h"
#include "tls_psk_mqtt.h"

static const char* TAG = "MCT_B";
static constexpr size_t kMaxFrame = 4096;
static constexpr int kSlots = 32;
static constexpr EventBits_t kGotIpBit = BIT0;

struct Record {
    bool used;
    bool done;
    char id[16];
    char pid[16];
    char mid[24];
    char verdict[8];
    uint64_t num;
    uint32_t N, K, rem;
};

struct Args {
    char jid[16];
    char pid[16];
    char mid[24];
    uint32_t insp_ms, N, K;
};

static Record s_records[kSlots];
static int s_next_slot = 0;
static bool s_configured = false;
static uint32_t s_N = 0, s_K = 0, s_insp_ms = 0;
static char s_busy_jid[16] = "";
static char s_session[24] = "";
static uint32_t s_mid_counter = 0;
static int s_sock = -1;
static EventGroupHandle_t s_wifi_events;
static SemaphoreHandle_t s_tx_mutex;
static SemaphoreHandle_t s_state_mutex;
static common::Transport s_transport = common::Transport::Unset;
static esp_mqtt_client_handle_t s_mqtt = nullptr;
static bool s_mqtt_connected = false;
static bool s_mqtt_seen_gateway = false;
static int s_udp_sock = -1;
static production_modbus::RegisterMap s_modbus;
static uint16_t s_modbus_seq = 0;
static sockaddr_in s_gateway_addr{};
static bool s_transport_restart_scheduled = false;
static char s_mqtt_rx[kMaxFrame + 1]{};
static size_t s_mqtt_rx_total = 0;
static size_t s_mqtt_rx_used = 0;

static void handle_message(const char* text, size_t len);

static const char* transport_name(common::Transport transport) {
    switch (transport) {
        case common::Transport::Tcp: return "tcp";
        case common::Transport::Udp: return "udp";
        case common::Transport::Mqtt: return "mqtt";
        case common::Transport::Modbus: return "modbus";
        default: return "";
    }
}

static bool send_all(int sock, const uint8_t* data, size_t len) {
    while (len > 0) {
        const int sent = send(sock, data, len, 0);
        if (sent <= 0) return false;
        data += sent;
        len -= static_cast<size_t>(sent);
    }
    return true;
}

static bool recv_exact(int sock, uint8_t* data, size_t len) {
    size_t got = 0;
    while (got < len) {
        const int n = recv(sock, data + got, len - got, 0);
        if (n <= 0) return false;
        got += static_cast<size_t>(n);
    }
    return true;
}

static int listen_on(uint16_t port) {
    const int server = socket(AF_INET, SOCK_STREAM, IPPROTO_IP);
    if (server < 0) return -1;
    int one = 1;
    setsockopt(server, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_port = htons(port);
    addr.sin_addr.s_addr = htonl(INADDR_ANY);
    if (bind(server, reinterpret_cast<sockaddr*>(&addr), sizeof addr) != 0 ||
        listen(server, 1) != 0) {
        close(server);
        return -1;
    }
    return server;
}

static cJSON* envelope(const char* type) {
    cJSON* msg = cJSON_CreateObject();
    char mid[24];
    std::snprintf(mid, sizeof mid, "MB-%06lu", static_cast<unsigned long>(++s_mid_counter));
    cJSON_AddNumberToObject(msg, "v", 1);
    cJSON_AddStringToObject(msg, "t", type);
    cJSON_AddStringToObject(msg, "mid", mid);
    cJSON_AddStringToObject(msg, "ses", s_session);
    return msg;
}

// Serialises, frames (4-byte big-endian length) and sends. Consumes msg.
static bool send_obj(cJSON* msg) {
    char* text = cJSON_PrintUnformatted(msg);
    cJSON_Delete(msg);
    if (text == nullptr) return false;
    const size_t len = std::strlen(text);
    bool ok = false;
    if (len <= kMaxFrame) {
        xSemaphoreTake(s_tx_mutex, portMAX_DELAY);
        if (s_transport == common::Transport::Tcp && s_sock >= 0) {
            const uint8_t header[4] = {static_cast<uint8_t>(len >> 24), static_cast<uint8_t>(len >> 16),
                                       static_cast<uint8_t>(len >> 8), static_cast<uint8_t>(len)};
            ok = send_all(s_sock, header, 4) && send_all(s_sock, reinterpret_cast<const uint8_t*>(text), len);
        } else if (s_transport == common::Transport::Udp && s_udp_sock >= 0) {
            ok = sendto(s_udp_sock, text, len, 0,
                        reinterpret_cast<const sockaddr*>(&s_gateway_addr), sizeof s_gateway_addr) ==
                 static_cast<int>(len);
        } else if (s_transport == common::Transport::Mqtt && s_mqtt_connected && s_mqtt != nullptr) {
            ok = esp_mqtt_client_publish(s_mqtt, CONFIG_GATEWAY_MQTT_STATUS_TOPIC,
                                         text, static_cast<int>(len), 1, 0) >= 0;
        } else if (s_transport == common::Transport::Modbus && s_modbus_seq != 0) {
            ok = s_modbus.set_response(s_modbus_seq,
                                       reinterpret_cast<const uint8_t*>(text), len);
        }
        xSemaphoreGive(s_tx_mutex);
    }
    cJSON_free(text);
    return ok;
}

static void send_rcpt(const char* ref, const char* id) {
    cJSON* m = envelope("rcpt");
    cJSON_AddStringToObject(m, "ref", ref);
    cJSON_AddStringToObject(m, "id", id);
    send_obj(m);
}

static void send_ack(const char* ref, const char* id, bool ok, const char* reason) {
    cJSON* m = envelope("ack");
    cJSON_AddStringToObject(m, "ref", ref);
    cJSON_AddStringToObject(m, "id", id);
    cJSON_AddBoolToObject(m, "ok", ok);
    cJSON_AddStringToObject(m, "reason", reason);
    send_obj(m);
}

static void add_eval(cJSON* m, uint64_t num, uint32_t N, uint32_t K, uint32_t rem) {
    cJSON* eval = cJSON_AddObjectToObject(m, "eval");
    cJSON_AddNumberToObject(eval, "num", static_cast<double>(num));
    cJSON_AddNumberToObject(eval, "N", N);
    cJSON_AddNumberToObject(eval, "K", K);
    cJSON_AddNumberToObject(eval, "rem", rem);
    cJSON_AddStringToObject(eval, "rule", "reject when (num + K) mod N == 0");
}

static void send_job_result(const char* ref, const char* jid, const char* pid, const char* verdict,
                            uint64_t num, uint32_t N, uint32_t K, uint32_t rem) {
    cJSON* m = envelope("res");
    cJSON_AddStringToObject(m, "ref", ref);
    cJSON_AddStringToObject(m, "jid", jid);
    cJSON_AddStringToObject(m, "pid", pid);
    cJSON_AddStringToObject(m, "verdict", verdict);
    add_eval(m, num, N, K, rem);
    send_obj(m);
}

static void send_hello() {
    cJSON* msg = envelope("hello");
    cJSON_AddStringToObject(msg, "dev", "B");
    send_obj(msg);
}

static Record* find_record(const char* id) {
    for (auto& r : s_records) {
        if (r.used && std::strcmp(r.id, id) == 0) return &r;
    }
    return nullptr;
}

static Record* allocate_record(const char* id) {
    Record* slot = &s_records[s_next_slot];
    s_next_slot = (s_next_slot + 1) % kSlots;
    std::memset(slot, 0, sizeof *slot);
    slot->used = true;
    std::snprintf(slot->id, sizeof slot->id, "%s", id);
    return slot;
}

static void on_cfg(const cJSON* m, const char* mid, const char* cid) {
    send_rcpt(mid, cid);
    const cJSON* n = cJSON_GetObjectItem(m, "N");
    const cJSON* k = cJSON_GetObjectItem(m, "K");
    const cJSON* insp = cJSON_GetObjectItem(m, "insp_ms");
    const bool numbers = cJSON_IsNumber(n) && cJSON_IsNumber(k) && cJSON_IsNumber(insp);
    const bool valid = numbers && n->valuedouble >= 1 && k->valuedouble >= 0 &&
                       k->valuedouble < n->valuedouble && insp->valuedouble >= 1 &&
                       insp->valuedouble <= 600000;
    xSemaphoreTake(s_state_mutex, portMAX_DELAY);
    const bool busy = s_busy_jid[0] != '\0';
    if (!busy && valid) {
        s_N = static_cast<uint32_t>(n->valuedouble);
        s_K = static_cast<uint32_t>(k->valuedouble);
        s_insp_ms = static_cast<uint32_t>(insp->valuedouble);
        s_configured = true;
    }
    const uint32_t N = s_N, K = s_K, insp_ms = s_insp_ms;
    xSemaphoreGive(s_state_mutex);

    if (busy) { send_ack(mid, cid, false, "BUSY"); return; }
    if (!valid) { send_ack(mid, cid, false, "BAD_VALUE"); return; }
    send_ack(mid, cid, true, "");
    cJSON* res = envelope("res");
    cJSON_AddStringToObject(res, "ref", mid);
    cJSON_AddStringToObject(res, "cid", cid);
    cJSON_AddBoolToObject(res, "applied", true);
    cJSON_AddNumberToObject(res, "N", N);
    cJSON_AddNumberToObject(res, "K", K);
    cJSON_AddNumberToObject(res, "insp_ms", insp_ms);
    send_obj(res);
}

static void inspect_task(void* arg) {
    Args* a = static_cast<Args*>(arg);
    vTaskDelay(pdMS_TO_TICKS(a->insp_ms));
    uint64_t num = 0;
    common::parse_part_number(a->pid, num);
    const common::Evaluation e = common::evaluate(num, a->N, a->K);
    const char* verdict = e.reject ? "FAIL" : "PASS";
    xSemaphoreTake(s_state_mutex, portMAX_DELAY);
    if (Record* r = find_record(a->jid)) {
        r->done = true;
        std::snprintf(r->verdict, sizeof r->verdict, "%s", verdict);
        r->num = num;
        r->N = a->N;
        r->K = a->K;
        r->rem = e.rem;
    }
    s_busy_jid[0] = '\0';
    xSemaphoreGive(s_state_mutex);
    send_job_result(a->mid, a->jid, a->pid, verdict, num, a->N, a->K, e.rem);
    std::free(a);
    vTaskDelete(nullptr);
}

static void on_job(const char* mid, const char* jid, const char* pid) {
    send_rcpt(mid, jid);
    xSemaphoreTake(s_state_mutex, portMAX_DELAY);
    if (Record* existing = find_record(jid)) {
        const bool conflict = std::strcmp(existing->pid, pid) != 0;
        const Record copy = *existing;
        xSemaphoreGive(s_state_mutex);
        if (conflict) { send_ack(mid, jid, false, "IDCONFLICT"); return; }
        send_ack(mid, jid, true, "DUPLICATE");
        if (copy.done) send_job_result(copy.mid, jid, copy.pid, copy.verdict, copy.num, copy.N, copy.K, copy.rem);
        return;
    }
    uint64_t num = 0;
    const bool configured = s_configured;
    const bool busy = s_busy_jid[0] != '\0';
    const bool numeric = common::parse_part_number(pid, num);
    if (!configured || busy || !numeric) {
        xSemaphoreGive(s_state_mutex);
        send_ack(mid, jid, false, !configured ? "NOT_CONFIGURED" : (busy ? "BUSY" : "BAD_PID"));
        return;
    }
    Record* r = allocate_record(jid);
    std::snprintf(r->pid, sizeof r->pid, "%s", pid);
    std::snprintf(r->mid, sizeof r->mid, "%s", mid);
    std::snprintf(s_busy_jid, sizeof s_busy_jid, "%s", jid);
    Args* args = static_cast<Args*>(std::calloc(1, sizeof(Args)));
    std::snprintf(args->jid, sizeof args->jid, "%s", jid);
    std::snprintf(args->pid, sizeof args->pid, "%s", pid);
    std::snprintf(args->mid, sizeof args->mid, "%s", mid);
    args->insp_ms = s_insp_ms;
    args->N = s_N;
    args->K = s_K;
    xSemaphoreGive(s_state_mutex);

    send_ack(mid, jid, true, "");
    if (args == nullptr || xTaskCreate(inspect_task, "inspect", 4096, args, 5, nullptr) != pdPASS) {
        ESP_LOGE(TAG, "cannot start inspection");
        std::free(args);
    }
}

static void on_stat(const char* mid, const char* jid) {
    send_rcpt(mid, jid);
    send_ack(mid, jid, true, "QUERY");
    xSemaphoreTake(s_state_mutex, portMAX_DELAY);
    Record* r = find_record(jid);
    const bool found = r != nullptr;
    const Record copy = found ? *r : Record{};
    xSemaphoreGive(s_state_mutex);

    cJSON* m = envelope("res");
    cJSON_AddStringToObject(m, "ref", mid);
    cJSON_AddStringToObject(m, "jid", jid);
    cJSON_AddBoolToObject(m, "query", true);
    if (!found) {
        cJSON_AddStringToObject(m, "outcome", "NONE");
    } else if (!copy.done) {
        cJSON_AddStringToObject(m, "outcome", "IN_PROGRESS");
        cJSON_AddStringToObject(m, "pid", copy.pid);
    } else {
        cJSON_AddStringToObject(m, "outcome", copy.verdict);
        cJSON_AddStringToObject(m, "pid", copy.pid);
        add_eval(m, copy.num, copy.N, copy.K, copy.rem);
    }
    send_obj(m);
}

static void restart_after_transport_change(void*) {
    vTaskDelay(pdMS_TO_TICKS(1500));
    esp_restart();
}

static void on_transport(const char* mid, const char* target) {
    send_rcpt(mid, target);
    const common::Transport next = common::parse_transport(target);
    if (next == common::Transport::Unset || next == common::Transport::Invalid) {
        send_ack(mid, target, false, "BAD_TRANSPORT");
        return;
    }
    xSemaphoreTake(s_state_mutex, portMAX_DELAY);
    const bool busy = s_busy_jid[0] != '\0';
    xSemaphoreGive(s_state_mutex);
    if (busy) {
        send_ack(mid, target, false, "BUSY");
        return;
    }
    if (next != s_transport) {
        nvs_handle_t handle;
        if (nvs_open("station", NVS_READWRITE, &handle) != ESP_OK) {
            send_ack(mid, target, false, "NVS_OPEN_FAILED");
            return;
        }
        const esp_err_t set_err = nvs_set_str(handle, "transport", transport_name(next));
        const esp_err_t commit_err = set_err == ESP_OK ? nvs_commit(handle) : set_err;
        nvs_close(handle);
        if (commit_err != ESP_OK) {
            send_ack(mid, target, false, "NVS_WRITE_FAILED");
            return;
        }
    }
    send_ack(mid, target, true, "");
    cJSON* result = envelope("res");
    cJSON_AddStringToObject(result, "ref", mid);
    cJSON_AddBoolToObject(result, "applied", true);
    cJSON_AddStringToObject(result, "transport", transport_name(next));
    send_obj(result);
    if (next != s_transport && !s_transport_restart_scheduled) {
        s_transport_restart_scheduled = true;
        if (xTaskCreate(restart_after_transport_change, "transport_restart", 2048,
                        nullptr, 5, nullptr) != pdPASS) {
            ESP_LOGE(TAG, "Failed to schedule transport restart; restarting synchronously");
            restart_after_transport_change(nullptr);
        }
    }
}

static void handle_message(const char* text, size_t len) {
    cJSON* m = cJSON_ParseWithLength(text, len);
    if (m == nullptr) {
        ESP_LOGW(TAG, "malformed JSON discarded");
        return;
    }
    const cJSON* t = cJSON_GetObjectItem(m, "t");
    const cJSON* mid = cJSON_GetObjectItem(m, "mid");
    if (cJSON_IsString(t) && cJSON_IsString(mid)) {
        if (std::strcmp(t->valuestring, "cfg") == 0) {
            const cJSON* cid = cJSON_GetObjectItem(m, "cid");
            if (cJSON_IsString(cid)) on_cfg(m, mid->valuestring, cid->valuestring);
        } else if (std::strcmp(t->valuestring, "job") == 0) {
            const cJSON* jid = cJSON_GetObjectItem(m, "jid");
            const cJSON* pid = cJSON_GetObjectItem(m, "pid");
            if (cJSON_IsString(jid) && cJSON_IsString(pid)) on_job(mid->valuestring, jid->valuestring, pid->valuestring);
        } else if (std::strcmp(t->valuestring, "stat") == 0) {
            const cJSON* jid = cJSON_GetObjectItem(m, "jid");
            if (cJSON_IsString(jid)) on_stat(mid->valuestring, jid->valuestring);
        } else if (std::strcmp(t->valuestring, "transport") == 0) {
            const cJSON* value = cJSON_GetObjectItem(m, "transport");
            if (cJSON_IsString(value)) on_transport(mid->valuestring, value->valuestring);
        }
    }
    cJSON_Delete(m);
}

static void heartbeat_task(void*) {
    for (;;) {
        vTaskDelay(pdMS_TO_TICKS(1000));
        if (s_transport == common::Transport::Modbus) continue;
        if ((s_transport == common::Transport::Tcp && s_sock < 0) ||
            (s_transport == common::Transport::Udp && s_udp_sock < 0) ||
            (s_transport == common::Transport::Mqtt && !s_mqtt_connected)) continue;
        if (s_transport == common::Transport::Udp) send_hello();
        if (s_transport == common::Transport::Mqtt && !s_mqtt_seen_gateway) send_hello();
        cJSON* m = envelope("hb");
        xSemaphoreTake(s_state_mutex, portMAX_DELAY);
        cJSON_AddStringToObject(m, "state", s_busy_jid[0] ? "BUSY" : "IDLE");
        if (s_busy_jid[0]) cJSON_AddStringToObject(m, "busy_jid", s_busy_jid);
        xSemaphoreGive(s_state_mutex);
        send_obj(m);
    }
}

static void network_task(void*) {
    static uint8_t rx[kMaxFrame + 4];
    for (;;) {
        xEventGroupWaitBits(s_wifi_events, kGotIpBit, pdFALSE, pdTRUE, portMAX_DELAY);
        const int sock = socket(AF_INET, SOCK_STREAM, IPPROTO_IP);
        sockaddr_in addr{};
        addr.sin_family = AF_INET;
        addr.sin_port = htons(CONFIG_GATEWAY_PORT);
        inet_pton(AF_INET, CONFIG_GATEWAY_HOST, &addr.sin_addr);
        if (sock < 0 || connect(sock, reinterpret_cast<sockaddr*>(&addr), sizeof addr) != 0) {
            if (sock >= 0) close(sock);
            vTaskDelay(pdMS_TO_TICKS(1000));
            continue;
        }
        ESP_LOGI(TAG, "connected to gateway");
        xSemaphoreTake(s_tx_mutex, portMAX_DELAY);
        s_sock = sock;
        xSemaphoreGive(s_tx_mutex);
        send_hello();

        size_t used = 0;
        for (;;) {
            const int n = recv(sock, rx + used, sizeof rx - used, 0);
            if (n <= 0) break;
            used += static_cast<size_t>(n);
            size_t offset = 0;
            bool fatal = false;
            while (used - offset >= 4) {
                const uint32_t len = (static_cast<uint32_t>(rx[offset]) << 24) |
                                     (static_cast<uint32_t>(rx[offset + 1]) << 16) |
                                     (static_cast<uint32_t>(rx[offset + 2]) << 8) |
                                     static_cast<uint32_t>(rx[offset + 3]);
                if (len > kMaxFrame) { fatal = true; break; }
                if (used - offset < 4 + len) break;
                if (len == 0) {
                    ESP_LOGW(TAG, "zero-length frame rejected");
                } else {
                    handle_message(reinterpret_cast<const char*>(rx + offset + 4), len);
                }
                offset += 4 + len;
            }
            if (fatal) break;
            std::memmove(rx, rx + offset, used - offset);
            used -= offset;
        }
        xSemaphoreTake(s_tx_mutex, portMAX_DELAY);
        s_sock = -1;
        xSemaphoreGive(s_tx_mutex);
        close(sock);
        ESP_LOGW(TAG, "gateway connection lost");
        vTaskDelay(pdMS_TO_TICKS(1000));
    }
}

static void udp_network_task(void*) {
    static char rx[kMaxFrame + 1];
    for (;;) {
        xEventGroupWaitBits(s_wifi_events, kGotIpBit, pdFALSE, pdTRUE, portMAX_DELAY);
        const int sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_IP);
        if (sock < 0) {
            vTaskDelay(pdMS_TO_TICKS(1000));
            continue;
        }
        xSemaphoreTake(s_tx_mutex, portMAX_DELAY);
        s_udp_sock = sock;
        xSemaphoreGive(s_tx_mutex);
        send_hello();
        for (;;) {
            sockaddr_in peer{};
            socklen_t peer_len = sizeof peer;
            const int n = recvfrom(sock, rx, sizeof rx, 0,
                                   reinterpret_cast<sockaddr*>(&peer), &peer_len);
            if (n <= 0) break;
            handle_message(rx, static_cast<size_t>(n));
        }
        xSemaphoreTake(s_tx_mutex, portMAX_DELAY);
        s_udp_sock = -1;
        xSemaphoreGive(s_tx_mutex);
        close(sock);
        vTaskDelay(pdMS_TO_TICKS(1000));
    }
}

static void modbus_server_task(void*) {
    static uint8_t pdu[253], resp[260], command_frame[kMaxFrame], frame[270];
    const int server = listen_on(CONFIG_GATEWAY_MODBUS_PORT);
    if (server < 0) {
        ESP_LOGE(TAG, "Modbus server: cannot listen on port %d", CONFIG_GATEWAY_MODBUS_PORT);
        vTaskDelete(nullptr);
        return;
    }
    for (;;) {
        const int client = accept(server, nullptr, nullptr);
        if (client < 0) continue;
        int one = 1;
        setsockopt(client, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
        for (;;) {
            uint8_t mbap[7];
            if (!recv_exact(client, mbap, sizeof mbap)) break;
            const uint16_t protocol = static_cast<uint16_t>((mbap[2] << 8) | mbap[3]);
            const uint16_t length = static_cast<uint16_t>((mbap[4] << 8) | mbap[5]);
            if (protocol != 0 || length < 2 || length > 254) break;
            if (!recv_exact(client, pdu, length - 1u)) break;
            if (mbap[6] != CONFIG_GATEWAY_MODBUS_UNIT_ID) continue;

            size_t response_len = 0;
            uint16_t command_seq = 0;
            size_t command_len = 0;
            bool have_command = false;
            xSemaphoreTake(s_tx_mutex, portMAX_DELAY);
            response_len = s_modbus.handle_pdu(pdu, length - 1u, resp, sizeof resp);
            if (response_len > 0) {
                have_command = s_modbus.take_command(command_seq, command_frame,
                                                      sizeof command_frame, command_len);
                if (have_command) s_modbus_seq = command_seq;
            }
            xSemaphoreGive(s_tx_mutex);
            if (response_len == 0) continue;

            const uint16_t out_length = static_cast<uint16_t>(response_len + 1);
            std::memcpy(frame, mbap, 4);
            frame[4] = static_cast<uint8_t>(out_length >> 8);
            frame[5] = static_cast<uint8_t>(out_length);
            frame[6] = mbap[6];
            std::memcpy(frame + 7, resp, response_len);
            if (!send_all(client, frame, 7 + response_len)) break;
            if (have_command)
                handle_message(reinterpret_cast<const char*>(command_frame), command_len);
        }
        close(client);
    }
}

static void mqtt_event_handler(void*, esp_event_base_t, int32_t event_id, void* event_data) {
    auto* event = static_cast<esp_mqtt_event_handle_t>(event_data);
    if (event_id == MQTT_EVENT_CONNECTED) {
        s_mqtt_connected = true;
        esp_mqtt_client_subscribe(event->client, CONFIG_GATEWAY_MQTT_COMMAND_TOPIC, 1);
        send_hello();
    } else if (event_id == MQTT_EVENT_DISCONNECTED) {
        s_mqtt_connected = false;
    } else if (event_id == MQTT_EVENT_DATA) {
        s_mqtt_seen_gateway = true;
        if (event->current_data_offset == 0) {
            s_mqtt_rx_total = static_cast<size_t>(event->total_data_len);
            s_mqtt_rx_used = 0;
        }
        if (s_mqtt_rx_total > kMaxFrame ||
            static_cast<size_t>(event->current_data_offset) != s_mqtt_rx_used ||
            s_mqtt_rx_used + static_cast<size_t>(event->data_len) > s_mqtt_rx_total) {
            s_mqtt_rx_total = s_mqtt_rx_used = 0;
            ESP_LOGW(TAG, "MQTT message exceeds the frame limit or arrived out of order");
            return;
        }
        std::memcpy(s_mqtt_rx + s_mqtt_rx_used, event->data,
                    static_cast<size_t>(event->data_len));
        s_mqtt_rx_used += static_cast<size_t>(event->data_len);
        if (s_mqtt_rx_used == s_mqtt_rx_total) {
            s_mqtt_rx[s_mqtt_rx_used] = '\0';
            handle_message(s_mqtt_rx, s_mqtt_rx_used);
            s_mqtt_rx_total = s_mqtt_rx_used = 0;
        }
    }
}

static void mqtt_start_after_ip(void*) {
    xEventGroupWaitBits(s_wifi_events, kGotIpBit, pdFALSE, pdTRUE, portMAX_DELAY);
    nvs_handle_t handle;
    char identity[40]{}, key[136]{};
    size_t identity_len = sizeof identity, key_len = sizeof key;
    if (nvs_open("station", NVS_READONLY, &handle) != ESP_OK) {
        ESP_LOGE(TAG, "MQTT: cannot open station NVS namespace");
        vTaskDelete(nullptr);
        return;
    }
    const bool have_id = nvs_get_str(handle, "psk_id", identity, &identity_len) == ESP_OK;
    const bool have_key = nvs_get_str(handle, "psk_key", key, &key_len) == ESP_OK;
    nvs_close(handle);
    if (!have_id || !have_key) {
        ESP_LOGE(TAG, "MQTT: station PSK identity or key is missing");
        vTaskDelete(nullptr);
        return;
    }
    const esp_err_t err = tls_psk_mqtt_start(CONFIG_GATEWAY_MQTT_URI, identity, key, &s_mqtt);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "MQTT: TLS-PSK client failed to start (%s)", esp_err_to_name(err));
        vTaskDelete(nullptr);
        return;
    }
    ESP_ERROR_CHECK(esp_mqtt_client_register_event(s_mqtt, MQTT_EVENT_ANY,
                                                    mqtt_event_handler, nullptr));
    vTaskDelete(nullptr);
}

static void wifi_event_handler(void*, esp_event_base_t base, int32_t id, void*) {
    if (base == WIFI_EVENT && id == WIFI_EVENT_STA_START) {
        esp_wifi_connect();
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
        xEventGroupClearBits(s_wifi_events, kGotIpBit);
        esp_wifi_connect();
    } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        xEventGroupSetBits(s_wifi_events, kGotIpBit);
    }
}

static void wifi_start_station() {
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    esp_netif_create_default_wifi_sta();
    wifi_init_config_t init_cfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&init_cfg));
    ESP_ERROR_CHECK(esp_event_handler_instance_register(WIFI_EVENT, ESP_EVENT_ANY_ID, wifi_event_handler, nullptr, nullptr));
    ESP_ERROR_CHECK(esp_event_handler_instance_register(IP_EVENT, IP_EVENT_STA_GOT_IP, wifi_event_handler, nullptr, nullptr));
    wifi_config_t wifi{};
    std::snprintf(reinterpret_cast<char*>(wifi.sta.ssid), sizeof wifi.sta.ssid, "%s", CONFIG_NETWORK_WIFI_SSID);
    std::snprintf(reinterpret_cast<char*>(wifi.sta.password), sizeof wifi.sta.password, "%s", CONFIG_NETWORK_WIFI_PASSWORD);
    wifi.sta.threshold.authmode = WIFI_AUTH_WPA2_PSK;
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &wifi));
    ESP_ERROR_CHECK(esp_wifi_start());
}

extern "C" void station_b_start(void) {
    esp_err_t err = ESP_OK;  // NVS is initialised in the unified main()
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        err = nvs_flash_init();
    }
    ESP_ERROR_CHECK(err);
    nvs_handle_t handle;
    char transport_text[12]{};
    size_t transport_len = sizeof transport_text;
    const esp_err_t open_err = nvs_open("station", NVS_READONLY, &handle);
    if (open_err != ESP_OK) {
        ESP_LOGE(TAG, "Board B transport is missing from NVS");
        return;
    }
    const esp_err_t transport_err = nvs_get_str(handle, "transport", transport_text, &transport_len);
    nvs_close(handle);
    if (transport_err != ESP_OK) {
        ESP_LOGE(TAG, "Board B transport is missing from NVS");
        return;
    }
    s_transport = common::parse_transport(transport_text);
    if (s_transport == common::Transport::Unset || s_transport == common::Transport::Invalid) {
        ESP_LOGE(TAG, "Board B transport value is invalid");
        return;
    }
    s_wifi_events = xEventGroupCreate();
    s_tx_mutex = xSemaphoreCreateMutex();
    s_state_mutex = xSemaphoreCreateMutex();
    if (s_wifi_events == nullptr || s_tx_mutex == nullptr || s_state_mutex == nullptr) {
        ESP_LOGE(TAG, "Failed to create station synchronization objects");
        return;
    }
    std::snprintf(s_session, sizeof s_session, "%s",
                  s_transport == common::Transport::Modbus
                      ? "MB-MODBUS-01"
                      : "B-00000000");
    if (s_transport != common::Transport::Modbus)
        std::snprintf(s_session, sizeof s_session, "B-%08X", static_cast<unsigned>(esp_random()));
    s_gateway_addr.sin_family = AF_INET;
    s_gateway_addr.sin_port = htons(CONFIG_GATEWAY_UDP_PORT);
    if (inet_pton(AF_INET, CONFIG_GATEWAY_HOST, &s_gateway_addr.sin_addr) != 1) {
        ESP_LOGE(TAG, "Invalid gateway IPv4 address");
        return;
    }
    ESP_LOGI(TAG, "boot session %s", s_session);
    wifi_start_station();
    if (s_transport == common::Transport::Tcp)
        xTaskCreate(network_task, "net", 8192, nullptr, 5, nullptr);
    else if (s_transport == common::Transport::Udp)
        xTaskCreate(udp_network_task, "udp", 6144, nullptr, 5, nullptr);
    else if (s_transport == common::Transport::Mqtt)
        xTaskCreate(mqtt_start_after_ip, "mqtt", 6144, nullptr, 5, nullptr);
    else if (s_transport == common::Transport::Modbus)
        xTaskCreate(modbus_server_task, "modbus", 8192, nullptr, 5, nullptr);
    xTaskCreate(heartbeat_task, "hb", 4096, nullptr, 4, nullptr);
}
