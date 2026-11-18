// Host-side unit test for common.h (runs on a PC, no ESP-IDF needed).
// Build & run:  g++ -std=c++17 -Wall -Wextra -I../include host_test.cpp -o host_test && ./host_test
#include <cstdio>
#include "common.h"

static int failures = 0;
#define CHECK(cond)                                                    \
    do {                                                               \
        if (!(cond)) {                                                 \
            std::printf("FAIL line %d: %s\n", __LINE__, #cond);        \
            ++failures;                                                \
        }                                                              \
    } while (0)

int main() {
    // CRC check value
    const uint8_t check[] = {'1', '2', '3', '4', '5', '6', '7', '8', '9'};
    CHECK(common::crc16_ccitt_false(check, sizeof check) == 0x29B1);

    // SLIP round trip with END and ESC bytes inside the payload
    const uint8_t payload[] = {0x00, 0xC0, 0xDB, 0xDC, 0xDD, 0xFF};
    uint8_t wire[64];
    size_t wlen = common::slip_encode(payload, sizeof payload, wire, sizeof wire);
    CHECK(wlen == 10);  // END + 8 bytes (00, ESC ESC_END, ESC ESC_ESC, DC, DD, FF) + END
    common::SlipDecoder dec;
    int frames = 0;
    for (size_t i = 0; i < wlen; ++i) {
        if (dec.push(wire[i]) == 1) {
            ++frames;
            CHECK(dec.size() == sizeof payload);
            CHECK(std::memcmp(dec.data(), payload, sizeof payload) == 0);
        }
    }
    CHECK(frames == 1);

    // Invalid escape discards the frame, decoder recovers for the next one
    common::SlipDecoder bad;
    const uint8_t junk[] = {0xC0, 0x01, 0xDB, 0x99, 0x02, 0xC0};
    int results[6];
    for (int i = 0; i < 6; ++i) results[i] = bad.push(junk[i]);
    CHECK(results[5] == -1);

    // Oversized frame is discarded
    common::SlipDecoder big;
    bool sawFrame = false;
    for (size_t i = 0; i < 600; ++i) if (big.push(0x55) == 1) sawFrame = true;
    CHECK(!sawFrame);
    CHECK(big.push(0xC0) == -1);

    // ATR encode/decode round trip, big-endian header, CRC enforced
    const uint8_t body[] = {'{', '}'};
    uint8_t frame[32];
    size_t flen = common::atr_encode(0x0000, 0x0A0B0C0D, body, 2, frame, sizeof frame);
    CHECK(flen == 12);
    CHECK(frame[2] == 0x0A && frame[5] == 0x0D && frame[6] == 0x00 && frame[7] == 0x02);
    common::Atr a{};
    CHECK(common::atr_decode(frame, flen, a));
    CHECK(a.seq == 0x0A0B0C0D && a.payload_len == 2 && a.payload[0] == '{');
    frame[9] ^= 0x01;
    CHECK(!common::atr_decode(frame, flen, a));

    // Rule: (num + K) mod N == 0 rejects
    uint64_t num = 0;
    CHECK(common::parse_part_number("P000004", num) && num == 4);
    CHECK(!common::parse_part_number("P00004", num));
    CHECK(!common::parse_part_number("P000000", num));
    CHECK(!common::parse_part_number("X000004", num));
    common::Evaluation e = common::evaluate(4, 3, 1);  // (4+1) % 3 = 2 -> accept
    CHECK(e.rem == 2 && !e.reject);
    e = common::evaluate(5, 3, 1);  // (5+1) % 3 = 0 -> reject
    CHECK(e.rem == 0 && e.reject);

    std::printf(failures == 0 ? "ALL HOST TESTS PASSED\n" : "%d FAILURE(S)\n", failures);
    return failures == 0 ? 0 : 1;
}
