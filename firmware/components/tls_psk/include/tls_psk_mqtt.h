// tls_psk_mqtt.h - ESP-IDF entry point for the TLS-PSK MQTT client (see tls_psk.cpp).
#pragma once
#include "esp_err.h"
#include "mqtt_client.h"

// uri must start with mqtts://. identity and hex_key come from NVS (keys station/psk_id, station/psk_key).
// The strings are copied; the caller may free them after the call.
esp_err_t tls_psk_mqtt_start(const char* uri, const char* identity, const char* hex_key,
                             esp_mqtt_client_handle_t* out_client);
