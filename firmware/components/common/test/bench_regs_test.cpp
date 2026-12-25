// Host test for bench_regs.h. Build: g++ -std=c++17 -Wall -Wextra -Iinclude test/bench_regs_test.cpp -o /tmp/bench_regs_test
#include <cstdio>
#include <cstring>
#include "bench_regs.h"

using common::BenchRegisters;
namespace m = common::modbus_map;

static int failures = 0;
#define CHECK(cond) do { if (!(cond)) { std::printf("FAIL line %d: %s\n", __LINE__, #cond); ++failures; } } while (0)

// Builds an FC16 PDU writing CMD_LEN + CMD_DATA (70 words) for a frame.
static size_t build_cmd_block(const uint8_t* frame, size_t flen, uint8_t* pdu) {
    uint8_t padded[m::MAX_FRAME_BYTES] = {};
    std::memcpy(padded, frame, flen);
    const uint16_t qty = 1 + m::DATA_WORDS;
    pdu[0] = 0x10;
    pdu[1] = m::CMD_LEN >> 8; pdu[2] = m::CMD_LEN & 0xFF;
    pdu[3] = qty >> 8; pdu[4] = qty & 0xFF;
    pdu[5] = static_cast<uint8_t>(2 * qty);
    pdu[6] = flen >> 8; pdu[7] = flen & 0xFF;  // CMD_LEN word
    for (size_t i = 0; i < m::MAX_FRAME_BYTES; ++i) pdu[8 + i] = padded[i];
    return 6 + 2 * qty;
}

static void test_full_handshake() {
    BenchRegisters dev;
    uint8_t frame[26];
    for (int i = 0; i < 26; ++i) frame[i] = static_cast<uint8_t>(0xA0 + i);
    uint8_t pdu[300], out[260];
    const size_t plen = build_cmd_block(frame, sizeof frame, pdu);
    CHECK(dev.handle_pdu(pdu, plen, out, sizeof out) == 5);
    CHECK(dev.reg(m::RSP_SEQ) == 0);  // delivery only, no completion yet

    const uint8_t commit[] = {0x06, 0x00, 0x00, 0x00, 0x05};  // CMD_SEQ = 5
    CHECK(dev.handle_pdu(commit, sizeof commit, out, sizeof out) == 5);
    CHECK(dev.reg(m::RSP_SEQ) == 5);
    CHECK(dev.reg(m::RSP_LEN) == 26);
    CHECK(dev.commits() == 1);

    // Read the response block (FC03, 71 words from RSP_SEQ) and check the echoed bytes.
    const uint8_t rd[] = {0x03, 0x00, 0x50, 0x00, 0x47};
    size_t n = dev.handle_pdu(rd, sizeof rd, out, sizeof out);
    CHECK(n == 2 + 2 * 71);
    CHECK(out[1] == 142);
    CHECK(((out[2] << 8) | out[3]) == 5);             // RSP_SEQ
    CHECK(((out[4] << 8) | out[5]) == 26);            // RSP_LEN
    bool same = true;
    for (int i = 0; i < 26; ++i) same = same && out[6 + i] == frame[i];
    CHECK(same);
}

static void test_duplicate_commit_is_ignored() {
    BenchRegisters dev;
    uint8_t pdu[300], out[260];
    const size_t plen = build_cmd_block(reinterpret_cast<const uint8_t*>("\x01\x02"), 2, pdu);
    dev.handle_pdu(pdu, plen, out, sizeof out);
    const uint8_t commit[] = {0x06, 0x00, 0x00, 0x00, 0x07};
    dev.handle_pdu(commit, sizeof commit, out, sizeof out);
    dev.handle_pdu(commit, sizeof commit, out, sizeof out);
    CHECK(dev.commits() == 1);
}

static void test_invalid_length_gives_zero() {
    BenchRegisters dev;
    uint8_t pdu[300], out[260];
    const size_t plen = build_cmd_block(reinterpret_cast<const uint8_t*>("\x01"), 1, pdu);
    dev.handle_pdu(pdu, plen, out, sizeof out);
    const size_t zlen = build_cmd_block(reinterpret_cast<const uint8_t*>(""), 0, pdu);  // CMD_LEN = 0
    dev.handle_pdu(pdu, zlen, out, sizeof out);
    const uint8_t commit[] = {0x06, 0x00, 0x00, 0x00, 0x09};
    dev.handle_pdu(commit, sizeof commit, out, sizeof out);
    CHECK(dev.reg(m::RSP_LEN) == 0);
    CHECK(dev.reg(m::RSP_SEQ) == 9);
}

static void test_exceptions() {
    BenchRegisters dev;
    uint8_t out[260];
    const uint8_t bad_fc[] = {0x2B, 0x00, 0x00};
    size_t n = dev.handle_pdu(bad_fc, sizeof bad_fc, out, sizeof out);
    CHECK(n == 2 && out[0] == 0xAB && out[1] == 0x01);
    const uint8_t out_of_range[] = {0x03, 0x00, 0x90, 0x00, 0x10};  // 0x90+16 > REG_COUNT
    n = dev.handle_pdu(out_of_range, sizeof out_of_range, out, sizeof out);
    CHECK(n == 2 && out[0] == 0x83 && out[1] == 0x02);
    const uint8_t bad_qty[] = {0x03, 0x00, 0x00, 0x00, 0x00};
    n = dev.handle_pdu(bad_qty, sizeof bad_qty, out, sizeof out);
    CHECK(n == 2 && out[1] == 0x03);
}

static void test_application_response_replacement() {
    BenchRegisters dev;
    const uint8_t response[] = "{\"v\":1,\"t\":\"res\",\"ok\":true}";
    CHECK(dev.set_response(123, response, sizeof response - 1));
    CHECK(dev.reg(m::RSP_SEQ) == 123);
    CHECK(dev.reg(m::RSP_LEN) == sizeof response - 1);
    CHECK(!dev.set_response(124, response, m::MAX_FRAME_BYTES + 1));
}

int main() {
    test_full_handshake();
    test_duplicate_commit_is_ignored();
    test_invalid_length_gives_zero();
    test_exceptions();
    test_application_response_replacement();
    std::printf(failures == 0 ? "bench_regs: all tests passed\n" : "bench_regs: %d failure(s)\n", failures);
    return failures == 0 ? 0 : 1;
}
