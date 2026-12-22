// role.h - station role and transport selection for the production firmware (pure, host-testable).
#pragma once
#include <cstring>

namespace common {

enum class Role { Unset, A, B, Invalid };

// Accepts exactly "A" or "B". Empty or missing text is Unset; anything else is Invalid.
inline Role parse_role(const char* text) {
    if (text == nullptr || text[0] == '\0') return Role::Unset;
    if (std::strcmp(text, "A") == 0) return Role::A;
    if (std::strcmp(text, "B") == 0) return Role::B;
    return Role::Invalid;
}

// Transport for board B, from NVS station/transport. Board A has no transport (USB serial only).
// Only "tcp" is implemented in the production firmware so far; "mqtt" and "modbus" are parsed but not built.
enum class Transport { Unset, Tcp, Mqtt, Modbus, Invalid };

inline Transport parse_transport(const char* text) {
    if (text == nullptr || text[0] == '\0') return Transport::Unset;
    if (std::strcmp(text, "tcp") == 0) return Transport::Tcp;
    if (std::strcmp(text, "mqtt") == 0) return Transport::Mqtt;
    if (std::strcmp(text, "modbus") == 0) return Transport::Modbus;
    return Transport::Invalid;
}

// Only the inspection station (B) joins Wi-Fi. The production station (A) is USB-serial only, by design.
inline bool role_uses_wifi(Role role) { return role == Role::B; }
inline bool role_uses_usb_serial(Role role) { return role == Role::A; }

}  // namespace common
