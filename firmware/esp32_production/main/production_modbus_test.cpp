#include <cstdio>
#include <cstring>

#include "production_modbus.h"

static int failures = 0;
#define CHECK(condition) do { if (!(condition)) { \
    std::printf("FAIL line %d: %s\n", __LINE__, #condition); ++failures; \
} } while (0)

static size_t write_single(production_modbus::RegisterMap& map, uint16_t address,
                           uint16_t value, uint8_t* response) {
    uint8_t pdu[5] = {0x06, static_cast<uint8_t>(address >> 8),
                      static_cast<uint8_t>(address), static_cast<uint8_t>(value >> 8),
                      static_cast<uint8_t>(value)};
    return map.handle_pdu(pdu, sizeof pdu, response, 16);
}

int main() {
    using namespace production_modbus;
    RegisterMap map;
    const uint8_t command[] = "{\"x\":1}";
    const uint16_t seq = 42;
    uint8_t response[260]{};
    uint8_t write[14] = {0x10, 0x00, CMD_DATA, 0x00, 0x04, 0x08,
                         '{', '"', 'x', '"', ':', '1', '}', 0};
    CHECK(map.handle_pdu(write, sizeof write, response, sizeof response) == 5);
    CHECK(write_single(map, CMD_LEN, sizeof command - 1, response) == 5);
    CHECK(write_single(map, CMD_SEQ, seq, response) == 5);

    uint8_t decoded[MAX_FRAME_BYTES]{};
    uint16_t decoded_seq = 0;
    size_t decoded_len = 0;
    CHECK(map.take_command(decoded_seq, decoded, sizeof decoded, decoded_len));
    CHECK(decoded_seq == seq);
    CHECK(decoded_len == sizeof command - 1);
    CHECK(std::memcmp(decoded, command, decoded_len) == 0);

    CHECK(map.set_response(seq, command, sizeof command - 1));
    const uint8_t read_seq[] = {0x03, 0x01, 0x02, 0x00, 0x02};
    const size_t read_len = map.handle_pdu(read_seq, sizeof read_seq, response, sizeof response);
    CHECK(read_len == 6);
    CHECK(response[0] == 0x03 && response[1] == 4);
    CHECK(response[2] == 0 && response[3] == seq);
    CHECK(response[4] == 0 && response[5] == sizeof command - 1);
    if (failures == 0) std::puts("production_modbus_test: all checks passed");
    return failures == 0 ? 0 : 1;
}
