// Benchmark firmware entry point (Milestone 2). Separate from the production image.
// Serves TCP echo, UDP echo, MQTT (TLS-PSK) and Modbus TCP on the same board so one run covers all four.
// Board role and transport are not read: this image never runs the production station code.
#include "esp_log.h"
#include "nvs_flash.h"
#include "bench_responder.h"

extern "C" void app_main(void) {
    // Not erased automatically: the PSK identity and key must survive a reflash.
    ESP_ERROR_CHECK(nvs_flash_init());
    bench_responder_start();
}
