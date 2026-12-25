// bench_regs.h - Modbus TCP register logic for the benchmark responder on ESP32 B (Milestone 2).
// Pure C++ (no ESP-IDF headers) so it is host-testable with g++. Mirrors gateway/benchmark/modbus_map.py
// device_respond(): commit on a non-zero CMD_SEQ write, copy CMD_LEN and CMD_DATA into the response block,
// write RSP_SEQ last, and answer each committed sequence word only once.
#pragma once
#include <cstddef>
#include <cstdint>

namespace common {

namespace modbus_map {
constexpr uint16_t CMD_SEQ = 0x0000;
constexpr uint16_t CMD_LEN = 0x0001;
constexpr uint16_t CMD_DATA = 0x0002;
constexpr uint16_t RSP_SEQ = 0x0050;
constexpr uint16_t RSP_LEN = 0x0051;
constexpr uint16_t RSP_DATA = 0x0052;
constexpr uint16_t DATA_WORDS = 69;
constexpr uint16_t MAX_FRAME_BYTES = 138;
constexpr uint16_t REG_COUNT = 0x0097;  // addresses 0x0000..0x0096
}  // namespace modbus_map

class BenchRegisters {
public:
    // Handles one Modbus PDU (function code followed by data; no MBAP header).
    // Writes the response PDU into out and returns its length, or 0 if out_cap is too small.
    // Supports FC03 (read holding), FC06 (write single), FC16 (write multiple).
    size_t handle_pdu(const uint8_t* pdu, size_t len, uint8_t* out, size_t out_cap);

    uint16_t reg(uint16_t address) const { return address < modbus_map::REG_COUNT ? regs_[address] : 0; }
    uint32_t commits() const { return commits_; }
    // Replace the completion block with an application frame.
    // Used by production Modbus when ESP32 B returns JSON instead of echoing benchmark bytes.
    bool set_response(uint16_t seq, const uint8_t* frame, uint16_t length);

private:
    uint16_t regs_[modbus_map::REG_COUNT] = {};
    uint16_t last_committed_ = 0;
    uint32_t commits_ = 0;

    size_t exception(uint8_t fc, uint8_t code, uint8_t* out, size_t out_cap);
    void write_word(uint16_t address, uint16_t value);
    void commit(uint16_t seq);
};

inline bool BenchRegisters::set_response(uint16_t seq, const uint8_t* frame, uint16_t length) {
    if (length > modbus_map::MAX_FRAME_BYTES) return false;
    regs_[modbus_map::RSP_SEQ] = seq;
    regs_[modbus_map::RSP_LEN] = length;
    for (uint16_t i = 0; i < modbus_map::DATA_WORDS; ++i) {
        const uint16_t src = static_cast<uint16_t>(i * 2);
        uint16_t value = 0;
        if (src < length) value = static_cast<uint16_t>(frame[src]) << 8;
        if (src + 1 < length) value |= frame[src + 1];
        regs_[modbus_map::RSP_DATA + i] = value;
    }
    return true;
}

inline size_t BenchRegisters::exception(uint8_t fc, uint8_t code, uint8_t* out, size_t out_cap) {
    if (out_cap < 2) return 0;
    out[0] = static_cast<uint8_t>(fc | 0x80);
    out[1] = code;
    return 2;
}

inline void BenchRegisters::write_word(uint16_t address, uint16_t value) {
    regs_[address] = value;
    if (address == modbus_map::CMD_SEQ && value != 0) commit(value);
}

inline void BenchRegisters::commit(uint16_t seq) {
    if (seq == last_committed_) return;  // duplicate commit: answered once only
    last_committed_ = seq;
    ++commits_;
    uint16_t length = regs_[modbus_map::CMD_LEN];
    if (length == 0 || length > modbus_map::MAX_FRAME_BYTES) length = 0;
    regs_[modbus_map::RSP_LEN] = length;
    for (uint16_t i = 0; i < modbus_map::DATA_WORDS; ++i) {
        regs_[modbus_map::RSP_DATA + i] = regs_[modbus_map::CMD_DATA + i];
    }
    regs_[modbus_map::RSP_SEQ] = seq;  // completion marker, written last
}

inline size_t BenchRegisters::handle_pdu(const uint8_t* pdu, size_t len, uint8_t* out, size_t out_cap) {
    if (pdu == nullptr || len == 0) return 0;
    const uint8_t fc = pdu[0];
    auto be16 = [](const uint8_t* p) { return static_cast<uint16_t>((p[0] << 8) | p[1]); };

    if (fc == 0x03) {  // read holding registers
        if (len != 5) return exception(fc, 0x03, out, out_cap);
        const uint16_t addr = be16(pdu + 1), qty = be16(pdu + 3);
        if (qty < 1 || qty > 125) return exception(fc, 0x03, out, out_cap);
        if (static_cast<uint32_t>(addr) + qty > modbus_map::REG_COUNT) return exception(fc, 0x02, out, out_cap);
        const size_t need = 2 + 2u * qty;
        if (out_cap < need) return 0;
        out[0] = fc;
        out[1] = static_cast<uint8_t>(2 * qty);
        for (uint16_t i = 0; i < qty; ++i) {
            out[2 + 2 * i] = static_cast<uint8_t>(regs_[addr + i] >> 8);
            out[3 + 2 * i] = static_cast<uint8_t>(regs_[addr + i] & 0xFF);
        }
        return need;
    }

    if (fc == 0x06) {  // write single register
        if (len != 5) return exception(fc, 0x03, out, out_cap);
        const uint16_t addr = be16(pdu + 1), value = be16(pdu + 3);
        if (addr >= modbus_map::REG_COUNT) return exception(fc, 0x02, out, out_cap);
        write_word(addr, value);
        if (out_cap < 5) return 0;
        for (size_t i = 0; i < 5; ++i) out[i] = pdu[i];  // echo request
        return 5;
    }

    if (fc == 0x10) {  // write multiple registers
        if (len < 6) return exception(fc, 0x03, out, out_cap);
        const uint16_t addr = be16(pdu + 1), qty = be16(pdu + 3);
        const uint8_t bytes = pdu[5];
        if (qty < 1 || qty > 123 || bytes != 2 * qty || len != 6u + bytes) return exception(fc, 0x03, out, out_cap);
        if (static_cast<uint32_t>(addr) + qty > modbus_map::REG_COUNT) return exception(fc, 0x02, out, out_cap);
        for (uint16_t i = 0; i < qty; ++i) write_word(addr + i, be16(pdu + 6 + 2 * i));
        if (out_cap < 5) return 0;
        out[0] = fc;
        out[1] = pdu[1];
        out[2] = pdu[2];
        out[3] = pdu[3];
        out[4] = pdu[4];
        return 5;
    }

    return exception(fc, 0x01, out, out_cap);  // illegal function
}

}  // namespace common
