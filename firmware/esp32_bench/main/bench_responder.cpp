// bench_responder.cpp - benchmark firmware (Milestone 2, ESP-IDF). Separate image from production.
// All four endpoints run at the same time on one board, so one run can test every protocol.
// Echo only: every ATR frame is returned unchanged, so all validation stays on the PC harness.
//   TCP  : byte-stream echo on CONFIG_BENCH_TCP_PORT (raw ATR records, no extra framing)
//   UDP  : one echo per datagram on CONFIG_BENCH_UDP_PORT
//   MQTT : mct431/bench/req -> mct431/bench/rsp over TLS-PSK, reply at the QoS of the request
//   Modbus TCP : server on CONFIG_BENCH_MODBUS_PORT, register logic in common/bench_regs.h
// Status: written but NOT compiled or run. Verify on hardware before using any result.
#include <cstdio>
#include <cstring>

#include "bench_regs.h"
#include "bench_responder.h"
#include "common.h"
#include "driver/uart.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_wifi.h"
#include "freertos/event_groups.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "lwip/sockets.h"
#include "mqtt_client.h"
#include "nvs.h"
#include "tls_psk_mqtt.h"

static const char* TAG = "MCT_BENCH";
static constexpr const char* kReqTopic = "mct431/bench/req";
static constexpr const char* kRspTopic = "mct431/bench/rsp";
static constexpr EventBits_t kGotIpBit = BIT0;
static EventGroupHandle_t s_wifi_events = nullptr;
static esp_mqtt_client_handle_t s_mqtt = nullptr;

static void usb_atr_echo_task(void*) {
    uart_config_t uart_cfg = {};
    uart_cfg.baud_rate = 115200;
    uart_cfg.data_bits = UART_DATA_8_BITS;
    uart_cfg.parity = UART_PARITY_DISABLE;
    uart_cfg.stop_bits = UART_STOP_BITS_1;
    uart_cfg.flow_ctrl = UART_HW_FLOWCTRL_DISABLE;
    uart_cfg.source_clk = UART_SCLK_APB;
    ESP_ERROR_CHECK(uart_param_config(UART_NUM_0, &uart_cfg));
    ESP_ERROR_CHECK(uart_set_pin(UART_NUM_0, UART_PIN_NO_CHANGE, UART_PIN_NO_CHANGE,
                                 UART_PIN_NO_CHANGE, UART_PIN_NO_CHANGE));
    ESP_ERROR_CHECK(uart_driver_install(UART_NUM_0, 2048, 2048, 0, nullptr, 0));

    common::SlipDecoder decoder;
    uint8_t rx[64];
    uint8_t wire[2 * (common::ATR_HEADER_LEN + common::ATR_MAX_PAYLOAD + common::ATR_CRC_LEN) + 2];
    for (;;) {
        const int n = uart_read_bytes(UART_NUM_0, rx, sizeof rx, pdMS_TO_TICKS(20));
        for (int i = 0; i < n; ++i) {
            if (decoder.push(rx[i]) != 1) continue;
            common::Atr atr{};
            if (!common::atr_decode(decoder.data(), decoder.size(), atr)) continue;
            const size_t wire_len = common::slip_encode(decoder.data(), decoder.size(),
                                                        wire, sizeof wire);
            if (wire_len > 0) uart_write_bytes(UART_NUM_0, wire, wire_len);
        }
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

static bool recv_exact(int sock, uint8_t* buf, size_t len) {
    size_t got = 0;
    while (got < len) {
        const int n = recv(sock, buf + got, len - got, 0);
        if (n <= 0) return false;
        got += static_cast<size_t>(n);
    }
    return true;
}

static int listen_on(uint16_t port) {
    const int sock = socket(AF_INET, SOCK_STREAM, IPPROTO_IP);
    if (sock < 0) return -1;
    int one = 1;
    setsockopt(sock, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_port = htons(port);
    addr.sin_addr.s_addr = htonl(INADDR_ANY);
    if (bind(sock, reinterpret_cast<sockaddr*>(&addr), sizeof addr) != 0 || listen(sock, 1) != 0) {
        close(sock);
        return -1;
    }
    return sock;
}

static void tcp_echo_task(void*) {
    const int server = listen_on(CONFIG_BENCH_TCP_PORT);
    if (server < 0) { ESP_LOGE(TAG, "TCP echo: cannot listen"); vTaskDelete(nullptr); }
    static uint8_t buf[512];
    for (;;) {
        const int client = accept(server, nullptr, nullptr);
        if (client < 0) continue;
        int one = 1;
        setsockopt(client, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
        for (;;) {
            const int n = recv(client, buf, sizeof buf, 0);
            if (n <= 0 || !send_all(client, buf, static_cast<size_t>(n))) break;
        }
        close(client);
    }
}

static void udp_echo_task(void*) {
    const int sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_IP);
    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_port = htons(CONFIG_BENCH_UDP_PORT);
    addr.sin_addr.s_addr = htonl(INADDR_ANY);
    if (sock < 0 || bind(sock, reinterpret_cast<sockaddr*>(&addr), sizeof addr) != 0) {
        ESP_LOGE(TAG, "UDP echo: cannot bind");
        vTaskDelete(nullptr);
    }
    static uint8_t buf[512];
    for (;;) {
        sockaddr_in peer{};
        socklen_t peer_len = sizeof peer;
        const int n = recvfrom(sock, buf, sizeof buf, 0, reinterpret_cast<sockaddr*>(&peer), &peer_len);
        if (n > 0) sendto(sock, buf, static_cast<size_t>(n), 0, reinterpret_cast<sockaddr*>(&peer), peer_len);
    }
}

static void modbus_task(void*) {
    static common::BenchRegisters regs;
    static uint8_t pdu[260], resp[260], frame[263];
    const int server = listen_on(CONFIG_BENCH_MODBUS_PORT);
    if (server < 0) { ESP_LOGE(TAG, "Modbus: cannot listen"); vTaskDelete(nullptr); }
    for (;;) {
        const int client = accept(server, nullptr, nullptr);
        if (client < 0) continue;
        int one = 1;
        setsockopt(client, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
        for (;;) {
            uint8_t mbap[7];
            if (!recv_exact(client, mbap, sizeof mbap)) break;
            const uint16_t proto = static_cast<uint16_t>((mbap[2] << 8) | mbap[3]);
            const uint16_t len = static_cast<uint16_t>((mbap[4] << 8) | mbap[5]);
            if (proto != 0 || len < 2 || len > 254) break;  // not Modbus TCP: drop the connection
            if (!recv_exact(client, pdu, len - 1u)) break;
            if (mbap[6] != CONFIG_BENCH_UNIT_ID) continue;  // other unit: no reply
            const size_t rlen = regs.handle_pdu(pdu, len - 1u, resp, sizeof resp);
            if (rlen == 0) continue;
            const uint16_t out_len = static_cast<uint16_t>(rlen + 1);
            std::memcpy(frame, mbap, 4);  // transaction ID and protocol ID
            frame[4] = static_cast<uint8_t>(out_len >> 8);
            frame[5] = static_cast<uint8_t>(out_len & 0xFF);
            frame[6] = mbap[6];
            std::memcpy(frame + 7, resp, rlen);
            if (!send_all(client, frame, 7 + rlen)) break;
        }
        close(client);
    }
}

static void mqtt_handler(void*, esp_event_base_t, int32_t event_id, void* event_data) {
    auto* e = static_cast<esp_mqtt_event_handle_t>(event_data);
    if (event_id == MQTT_EVENT_CONNECTED) {
        esp_mqtt_client_subscribe(e->client, kReqTopic, 1);
    } else if (event_id == MQTT_EVENT_DATA) {
        if (e->topic_len == std::strlen(kReqTopic) && std::memcmp(e->topic, kReqTopic, e->topic_len) == 0) {
            esp_mqtt_client_publish(e->client, kRspTopic, e->data, e->data_len, e->qos, 0);
        }
    }
}

static void mqtt_start() {
    nvs_handle_t handle;
    char identity[40] = {0};
    char key[136] = {0};
    size_t id_len = sizeof identity, key_len = sizeof key;
    if (nvs_open("station", NVS_READONLY, &handle) != ESP_OK) {
        ESP_LOGE(TAG, "MQTT: no station namespace in NVS");
        return;
    }
    const bool have_id = nvs_get_str(handle, "psk_id", identity, &id_len) == ESP_OK;
    const bool have_key = nvs_get_str(handle, "psk_key", key, &key_len) == ESP_OK;
    nvs_close(handle);
    if (!have_id || !have_key) {
        ESP_LOGE(TAG, "MQTT: psk_id or psk_key missing in NVS");
        return;
    }
    if (tls_psk_mqtt_start(CONFIG_BENCH_MQTT_URI, identity, key, &s_mqtt) != ESP_OK) {
        ESP_LOGE(TAG, "MQTT: TLS-PSK start failed");
        return;
    }
    esp_mqtt_client_register_event(s_mqtt, MQTT_EVENT_ANY, mqtt_handler, nullptr);
}

static void mqtt_start_after_ip(void*) {
    xEventGroupWaitBits(s_wifi_events, kGotIpBit, pdFALSE, pdTRUE, portMAX_DELAY);
    ESP_LOGI(TAG, "station has IP; starting MQTT client");
    mqtt_start();
    ESP_LOGI(TAG, "MQTT client initialization finished");
    vTaskDelete(nullptr);
}

static void wifi_handler(void*, esp_event_base_t base, int32_t id, void*) {
    if ((base == WIFI_EVENT && id == WIFI_EVENT_STA_START) || (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED)) {
        esp_wifi_connect();
    } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        xEventGroupSetBits(s_wifi_events, kGotIpBit);
    }
}

static void wifi_start() {
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    s_wifi_events = xEventGroupCreate();
    configASSERT(s_wifi_events != nullptr);
    esp_netif_create_default_wifi_sta();
    wifi_init_config_t init_cfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&init_cfg));
    ESP_ERROR_CHECK(esp_event_handler_instance_register(WIFI_EVENT, ESP_EVENT_ANY_ID, wifi_handler, nullptr, nullptr));
    ESP_ERROR_CHECK(esp_event_handler_instance_register(IP_EVENT, IP_EVENT_STA_GOT_IP, wifi_handler, nullptr, nullptr));
    wifi_config_t wifi{};
    std::snprintf(reinterpret_cast<char*>(wifi.sta.ssid), sizeof wifi.sta.ssid, "%s", CONFIG_NETWORK_WIFI_SSID);
    std::snprintf(reinterpret_cast<char*>(wifi.sta.password), sizeof wifi.sta.password, "%s", CONFIG_NETWORK_WIFI_PASSWORD);
    wifi.sta.threshold.authmode = WIFI_AUTH_WPA2_PSK;
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &wifi));
    ESP_ERROR_CHECK(esp_wifi_start());
}

extern "C" void bench_responder_start(void) {
    ESP_LOGW(TAG, "benchmark firmware: TCP, UDP, MQTT and Modbus endpoints");
    wifi_start();
    xTaskCreate(mqtt_start_after_ip, "bench_mqtt", 4096, nullptr, 5, nullptr);
    xTaskCreate(usb_atr_echo_task, "bench_usb", 4096, nullptr, 5, nullptr);
    xTaskCreate(tcp_echo_task, "bench_tcp", 4096, nullptr, 5, nullptr);
    xTaskCreate(udp_echo_task, "bench_udp", 4096, nullptr, 5, nullptr);
    xTaskCreate(modbus_task, "bench_mb", 6144, nullptr, 5, nullptr);
}
