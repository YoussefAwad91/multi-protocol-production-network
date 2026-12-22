// tls_psk.cpp - starts an MQTT client over TLS-PSK (no certificates) on ESP-IDF.
// The PSK identity doubles as the MQTT username (broker: use_identity_as_username true).
// NOT YET CALLED by the station code: the unified firmware does not start MQTT yet.
#include <cstring>

#include "esp_log.h"
#include "esp_tls.h"
#include "mqtt_client.h"
#include "tls_psk.h"
#include "tls_psk_mqtt.h"

static const char* TAG = "MCT_PSK";

// The MQTT client keeps pointers to these, so they must have static lifetime.
static psk_hint_key_t s_psk{};
static char s_identity[tls_psk::kMaxIdentityLen + 1] = {0};
static uint8_t s_key[tls_psk::kMaxKeyBytes] = {0};

esp_err_t tls_psk_mqtt_start(const char* uri, const char* identity, const char* hex_key,
                             esp_mqtt_client_handle_t* out_client) {
    if (uri == nullptr || out_client == nullptr || std::strncmp(uri, "mqtts://", 8) != 0) {
        return ESP_ERR_INVALID_ARG;
    }
    size_t key_len = 0;
    // Never log the key or the identity contents on failure.
    if (!tls_psk::valid_identity(identity) || !tls_psk::hex_decode_key(hex_key, s_key, sizeof s_key, key_len)) {
        ESP_LOGE(TAG, "PSK identity or key has the wrong format");
        return ESP_ERR_INVALID_ARG;
    }
    std::memcpy(s_identity, identity, std::strlen(identity) + 1);

    s_psk.key = s_key;
    s_psk.key_size = key_len;
    s_psk.hint = s_identity;  // ESP-IDF sends "hint" as the PSK identity from the client side

    esp_mqtt_client_config_t cfg = {};
    cfg.broker.address.uri = uri;
    cfg.broker.verification.psk_hint_key = &s_psk;
    cfg.credentials.username = s_identity;
    cfg.credentials.client_id = s_identity;

    esp_mqtt_client_handle_t client = esp_mqtt_client_init(&cfg);
    if (client == nullptr) {
        return ESP_FAIL;
    }
    const esp_err_t err = esp_mqtt_client_start(client);
    if (err != ESP_OK) {
        esp_mqtt_client_destroy(client);
        return err;
    }
    *out_client = client;
    return ESP_OK;
}
