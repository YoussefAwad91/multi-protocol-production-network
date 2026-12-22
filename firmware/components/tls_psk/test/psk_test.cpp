// Host test for tls_psk.h. Build and run: g++ -std=c++17 -Wall -Wextra -I../include psk_test.cpp -o psk_test && ./psk_test
#include <cstdio>
#include "tls_psk.h"

static int failures = 0;
#define CHECK(cond) do { if (!(cond)) { std::printf("FAIL line %d: %s\n", __LINE__, #cond); ++failures; } } while (0)

int main() {
    CHECK(tls_psk::valid_identity("B-01"));
    CHECK(tls_psk::valid_identity("station_A"));
    CHECK(!tls_psk::valid_identity(nullptr));
    CHECK(!tls_psk::valid_identity(""));
    CHECK(!tls_psk::valid_identity("has space"));
    CHECK(!tls_psk::valid_identity("semi;colon"));
    CHECK(!tls_psk::valid_identity("0123456789012345678901234567890123"));  // 34 chars

    const char* key32 = "000102030405060708090a0b0c0d0e0f";  // 16 bytes, minimum
    uint8_t buf[tls_psk::kMaxKeyBytes];
    size_t n = 0;
    CHECK(tls_psk::hex_decode_key(key32, buf, sizeof buf, n));
    CHECK(n == 16 && buf[0] == 0x00 && buf[15] == 0x0f);

    CHECK(tls_psk::hex_decode_key("ABCDEF0123456789ABCDEF0123456789", buf, sizeof buf, n));  // upper case ok
    CHECK(buf[0] == 0xAB);
    CHECK(!tls_psk::hex_decode_key("00112233445566778899aabbccddee", buf, sizeof buf, n));     // odd length
    CHECK(!tls_psk::hex_decode_key("0011223344556677", buf, sizeof buf, n));                    // 8 bytes, too short
    CHECK(!tls_psk::hex_decode_key("zz112233445566778899aabbccddeeff", buf, sizeof buf, n));    // non-hex
    CHECK(!tls_psk::hex_decode_key(key32, buf, 8, n));                                          // buffer too small
    CHECK(!tls_psk::hex_decode_key(nullptr, buf, sizeof buf, n));

    if (failures == 0) std::printf("psk_test: all checks passed\n");
    return failures == 0 ? 0 : 1;
}
