#pragma once

#include <cstddef>
#include <cstdint>
#include <cstring>

namespace production_modbus {

constexpr uint16_t CMD_SEQ = 0x0000;
constexpr uint16_t CMD_LEN = 0x0001;
constexpr uint16_t CMD_DATA = 0x0002;
constexpr uint16_t RSP_SEQ = 0x0102;
constexpr uint16_t RSP_LEN = 0x0103;
constexpr uint16_t RSP_DATA = 0x0104;
constexpr uint16_t DATA_WORDS = 256;
constexpr uint16_t MAX_FRAME_BYTES = DATA_WORDS * 2;
constexpr uint16_t REGISTER_COUNT = RSP_DATA + DATA_WORDS;

class RegisterMap {
public:
    size_t handle_pdu(const uint8_t* pdu, size_t len, uint8_t* out, size_t out_cap) {
        if (pdu == nullptr || len == 0) return 0;
        const uint8_t fc = pdu[0];
        if (fc == 0x03) return read_holding(pdu, len, out, out_cap);
        if (fc == 0x06) return write_single(pdu, len, out, out_cap);
        if (fc == 0x10) return write_multiple(pdu, len, out, out_cap);
        return exception(fc, 0x01, out, out_cap);
    }

    bool take_command(uint16_t& seq, uint8_t* out, size_t cap, size_t& length) {
        if (pending_seq_ == 0) return false;
        seq = pending_seq_;
        pending_seq_ = 0;
        length = regs_[CMD_LEN];
        if (length == 0 || length > MAX_FRAME_BYTES || length > cap) return false;
        unpack(CMD_DATA, length, out);
        return true;
    }

    bool set_response(uint16_t seq, const uint8_t* data, size_t length) {
        if (seq == 0 || data == nullptr || length == 0 || length > MAX_FRAME_BYTES) return false;
        regs_[RSP_LEN] = static_cast<uint16_t>(length);
        for (uint16_t i = 0; i < DATA_WORDS; ++i) {
            const size_t offset = static_cast<size_t>(i) * 2;
            uint16_t word = 0;
            if (offset < length) word = static_cast<uint16_t>(data[offset]) << 8;
            if (offset + 1 < length) word |= data[offset + 1];
            regs_[RSP_DATA + i] = word;
        }
        regs_[RSP_SEQ] = seq;
        return true;
    }

private:
    uint16_t regs_[REGISTER_COUNT]{};
    uint16_t pending_seq_ = 0;

    static uint16_t be16(const uint8_t* p) {
        return static_cast<uint16_t>((static_cast<uint16_t>(p[0]) << 8) | p[1]);
    }

    static void put16(uint8_t* p, uint16_t value) {
        p[0] = static_cast<uint8_t>(value >> 8);
        p[1] = static_cast<uint8_t>(value);
    }

    size_t exception(uint8_t fc, uint8_t code, uint8_t* out, size_t cap) const {
        if (out == nullptr || cap < 2) return 0;
        out[0] = static_cast<uint8_t>(fc | 0x80);
        out[1] = code;
        return 2;
    }

    void write_word(uint16_t address, uint16_t value) {
        regs_[address] = value;
        if (address == CMD_SEQ && value != 0 && value != regs_[RSP_SEQ]) {
            pending_seq_ = value;
        }
    }

    void unpack(uint16_t address, size_t length, uint8_t* out) const {
        for (size_t i = 0; i < length; ++i) {
            const uint16_t word = regs_[address + i / 2];
            out[i] = (i & 1) == 0 ? static_cast<uint8_t>(word >> 8)
                                   : static_cast<uint8_t>(word);
        }
    }

    size_t read_holding(const uint8_t* pdu, size_t len, uint8_t* out, size_t cap) const {
        if (len != 5) return exception(0x03, 0x03, out, cap);
        const uint16_t addr = be16(pdu + 1), qty = be16(pdu + 3);
        if (qty == 0 || qty > 125) return exception(0x03, 0x03, out, cap);
        if (static_cast<uint32_t>(addr) + qty > REGISTER_COUNT)
            return exception(0x03, 0x02, out, cap);
        const size_t need = 2 + static_cast<size_t>(qty) * 2;
        if (out == nullptr || cap < need) return 0;
        out[0] = 0x03;
        out[1] = static_cast<uint8_t>(qty * 2);
        for (uint16_t i = 0; i < qty; ++i) put16(out + 2 + i * 2, regs_[addr + i]);
        return need;
    }

    size_t write_single(const uint8_t* pdu, size_t len, uint8_t* out, size_t cap) {
        if (len != 5) return exception(0x06, 0x03, out, cap);
        const uint16_t addr = be16(pdu + 1);
        if (addr >= REGISTER_COUNT) return exception(0x06, 0x02, out, cap);
        if (out == nullptr || cap < 5) return 0;
        write_word(addr, be16(pdu + 3));
        std::memcpy(out, pdu, 5);
        return 5;
    }

    size_t write_multiple(const uint8_t* pdu, size_t len, uint8_t* out, size_t cap) {
        if (len < 6) return exception(0x10, 0x03, out, cap);
        const uint16_t addr = be16(pdu + 1), qty = be16(pdu + 3);
        const uint8_t bytes = pdu[5];
        if (qty == 0 || qty > 123 || bytes != qty * 2 || len != 6u + bytes)
            return exception(0x10, 0x03, out, cap);
        if (static_cast<uint32_t>(addr) + qty > REGISTER_COUNT)
            return exception(0x10, 0x02, out, cap);
        if (out == nullptr || cap < 5) return 0;
        for (uint16_t i = 0; i < qty; ++i) write_word(addr + i, be16(pdu + 6 + i * 2));
        std::memcpy(out, pdu, 5);
        return 5;
    }
};

}  // namespace production_modbus
