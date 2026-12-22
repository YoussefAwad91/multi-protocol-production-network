// Production firmware entry point (Milestone 2). One image for both boards.
// NVS namespace "station" is written by firmware/tools/provision.py:
//   role       A | B        (required; never guessed)
//   transport  tcp | mqtt | modbus   (required for B; A has none)
// A missing or invalid value halts the board. Board A must not print anything before its station
// code takes over UART0, so logging is limited to the error path, which is reached only when
// the provisioning is missing or invalid.
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "nvs.h"
#include "nvs_flash.h"
#include "role.h"
#include "station.h"

static const char* TAG = "MCT_MAIN";

static bool read_station_string(const char* key, char* out, size_t capacity) {
    nvs_handle_t handle;
    if (nvs_open("station", NVS_READONLY, &handle) != ESP_OK) return false;
    size_t len = capacity;
    const bool ok = nvs_get_str(handle, key, out, &len) == ESP_OK;
    nvs_close(handle);
    return ok;
}

[[noreturn]] static void halt_forever(const char* message) {
    ESP_LOGE(TAG, "%s", message);
    while (true) {
        vTaskDelay(pdMS_TO_TICKS(60000));
    }
}

extern "C" void app_main(void) {
    // Not erased automatically: erasing would silently wipe the provisioned role and PSK key.
    ESP_ERROR_CHECK(nvs_flash_init());

    char role_text[8] = {0};
    read_station_string("role", role_text, sizeof role_text);

    switch (common::parse_role(role_text)) {
        case common::Role::A:
            station_a_start();
            return;
        case common::Role::B: {
            char transport_text[12] = {0};
            read_station_string("transport", transport_text, sizeof transport_text);
            switch (common::parse_transport(transport_text)) {
                case common::Transport::Tcp:
                    station_b_start();
                    return;
                case common::Transport::Mqtt:
                case common::Transport::Modbus:
                    halt_forever("Transport mqtt/modbus is not implemented in this firmware yet. Provision with --transport tcp.");
                default:
                    halt_forever("No valid transport in NVS for board B (expected tcp, mqtt or modbus).");
            }
        }
        default:
            halt_forever("No valid role in NVS (expected A or B). Provision the board with firmware/tools/provision.py.");
    }
}
