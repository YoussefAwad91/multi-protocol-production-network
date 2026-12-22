// tls_psk.h - TLS-PSK helpers (pure, host-testable, no ESP-IDF needed).
// Identity and key formats must match the Mosquitto psk_file written by firmware/tools/provision.py.
#pragma once
#include <cstddef>
#include <cstdint>
#include <cstring>

namespace tls_psk {

constexpr size_t kMinKeyBytes = 16;      // 128-bit minimum
constexpr size_t kMaxKeyBytes = 64;
constexpr size_t kMaxIdentityLen = 32;

// Identity: 1..32 characters from [A-Za-z0-9_-].
inline bool valid_identity(const char* id) {
    if (id == nullptr) return false;
    const size_t n = std::strlen(id);
    if (n == 0 || n > kMaxIdentityLen) return false;
    for (size_t i = 0; i < n; ++i) {
        const char c = id[i];
        const bool ok = (c >= '0' && c <= '9') || (c >= 'a' && c <= 'z') ||
                        (c >= 'A' && c <= 'Z') || c == '_' || c == '-';
        if (!ok) return false;
    }
    return true;
}

// Decodes a hex key of 32..128 digits (16..64 bytes). Writes nothing on failure.
inline bool hex_decode_key(const char* hex, uint8_t* out, size_t cap, size_t& out_len) {
    if (hex == nullptr) return false;
    const size_t n = std::strlen(hex);
    if (n % 2 != 0) return false;
    const size_t bytes = n / 2;
    if (bytes < kMinKeyBytes || bytes > kMaxKeyBytes || cap < bytes) return false;
    for (size_t i = 0; i < n; ++i) {
        const char c = hex[i];
        const bool ok = (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F');
        if (!ok) return false;
    }
    for (size_t i = 0; i < bytes; ++i) {
        const auto nibble = [](char c) -> uint8_t {
            if (c >= '0' && c <= '9') return static_cast<uint8_t>(c - '0');
            if (c >= 'a' && c <= 'f') return static_cast<uint8_t>(c - 'a' + 10);
            return static_cast<uint8_t>(c - 'A' + 10);
        };
        out[i] = static_cast<uint8_t>((nibble(hex[2 * i]) << 4) | nibble(hex[2 * i + 1]));
    }
    out_len = bytes;
    return true;
}

}  // namespace tls_psk
