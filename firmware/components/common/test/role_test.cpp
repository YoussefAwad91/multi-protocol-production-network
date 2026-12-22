// Host test for role.h. Build and run: g++ -std=c++17 -Wall -Wextra -I../include role_test.cpp -o role_test && ./role_test
#include <cstdio>
#include "role.h"

static int failures = 0;
#define CHECK(cond) do { if (!(cond)) { std::printf("FAIL line %d: %s\n", __LINE__, #cond); ++failures; } } while (0)

int main() {
    using common::Role;
    CHECK(common::parse_role("A") == Role::A);
    CHECK(common::parse_role("B") == Role::B);
    CHECK(common::parse_role("") == Role::Unset);
    CHECK(common::parse_role(nullptr) == Role::Unset);
    CHECK(common::parse_role("a") == Role::Invalid);   // case-sensitive on purpose
    CHECK(common::parse_role("AB") == Role::Invalid);
    CHECK(common::parse_role(" B") == Role::Invalid);
    CHECK(common::role_uses_wifi(Role::B));
    CHECK(!common::role_uses_wifi(Role::A));
    CHECK(common::role_uses_usb_serial(Role::A));
    CHECK(!common::role_uses_usb_serial(Role::B));
    CHECK(!common::role_uses_wifi(Role::Unset));
    using common::Transport;
    CHECK(common::parse_transport("tcp") == Transport::Tcp);
    CHECK(common::parse_transport("mqtt") == Transport::Mqtt);
    CHECK(common::parse_transport("modbus") == Transport::Modbus);
    CHECK(common::parse_transport("") == Transport::Unset);
    CHECK(common::parse_transport(nullptr) == Transport::Unset);
    CHECK(common::parse_transport("TCP") == Transport::Invalid);  // case-sensitive on purpose
    CHECK(common::parse_transport("udp") == Transport::Invalid);  // UDP is benchmark-only
    CHECK(common::parse_transport("tcp ") == Transport::Invalid);
    if (failures == 0) std::printf("role_test: all checks passed\n");
    return failures == 0 ? 0 : 1;
}
