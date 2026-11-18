// common.h - dependency-free protocol primitives shared by ESP32 A and ESP32 B.
// Mirrors gateway/production_gateway/protocol/*.py. Header-only, C++17, no heap use.
#pragma once

#include <cstddef>
#include <cstdint>
#include <cstring>

namespace common {

// ---- CRC-16/CCITT-FALSE: poly 0x1021, init 0xFFFF, no reflection, xorout 0 ----
// Check value: crc16_ccitt_false("123456789") == 0x29B1.
inline uint16_t crc16_ccitt_false(const uint8_t* data, size_t len) {
    uint16_t crc = 0xFFFF;
    for (size_t i = 0; i < len; ++i) {
        crc ^= static_cast<uint16_t>(static_cast<uint16_t>(data[i]) << 8);
        for (int bit = 0; bit < 8; ++bit) {
            crc = (crc & 0x8000u) ? static_cast<uint16_t>((crc << 1) ^ 0x1021u)
                                  : static_cast<uint16_t>(crc << 1);
        }
    }
    return crc;
}

// ---- SLIP framing (RFC 1055) ----
constexpr uint8_t SLIP_END = 0xC0;
constexpr uint8_t SLIP_ESC = 0xDB;
constexpr uint8_t SLIP_ESC_END = 0xDC;
constexpr uint8_t SLIP_ESC_ESC = 0xDD;

// Encodes `in` into `out` (capacity `cap`). Returns bytes written, or 0 if `out` is too small.
inline size_t slip_encode(const uint8_t* in, size_t len, uint8_t* out, size_t cap) {
    size_t o = 0;
    auto put = [&](uint8_t b) -> bool {
        if (o >= cap) return false;
        out[o++] = b;
        return true;
    };
    if (!put(SLIP_END)) return 0;
    for (size_t i = 0; i < len; ++i) {
        const uint8_t b = in[i];
        bool ok;
        if (b == SLIP_END) {
            ok = put(SLIP_ESC) && put(SLIP_ESC_END);
        } else if (b == SLIP_ESC) {
            ok = put(SLIP_ESC) && put(SLIP_ESC_ESC);
        } else {
            ok = put(b);
        }
        if (!ok) return 0;
    }
    return put(SLIP_END) ? o : 0;
}

// Byte-at-a-time SLIP decoder with a fixed buffer.
// push() returns 1 when a complete frame is available via data()/size(),
// -1 when a malformed or oversized frame was discarded, 0 otherwise.
class SlipDecoder {
public:
    static constexpr size_t kMaxFrame = 512;

    int push(uint8_t b) {
        if (ready_) {  // previous frame has been consumed by the caller
            len_ = 0;
            ready_ = false;
        }
        if (b == SLIP_END) {
            const bool bad = discard_ || escape_;
            const bool have = len_ > 0;
            escape_ = false;
            discard_ = false;
            if (bad) {
                len_ = 0;
                return -1;
            }
            if (have) {
                ready_ = true;
                return 1;
            }
            return 0;  // back-to-back END bytes are flush characters
        }
        if (discard_) return 0;
        if (escape_) {
            escape_ = false;
            if (b == SLIP_ESC_END) {
                b = SLIP_END;
            } else if (b == SLIP_ESC_ESC) {
                b = SLIP_ESC;
            } else {
                discard_ = true;  // invalid escape sequence
                return 0;
            }
        } else if (b == SLIP_ESC) {
            escape_ = true;
            return 0;
        }
        if (len_ >= kMaxFrame) {
            discard_ = true;
            return 0;
        }
        buf_[len_++] = b;
        return 0;
    }

    const uint8_t* data() const { return buf_; }
    size_t size() const { return len_; }

private:
    uint8_t buf_[kMaxFrame];
    size_t len_ = 0;
    bool escape_ = false;
    bool discard_ = false;
    bool ready_ = false;
};

// ---- Application Test Record (ATR) ----
// test_id(2) seq(4) payload_len(2) payload crc16(2), all big-endian. CRC over header + payload.
constexpr uint16_t ATR_TEST_CONTROL = 0x0000;   // JSON control channel
constexpr uint16_t ATR_TEST_LINK_ACK = 0xFFFF;  // link-level acknowledgement
constexpr size_t ATR_HEADER_LEN = 8;
constexpr size_t ATR_CRC_LEN = 2;
constexpr size_t ATR_MAX_PAYLOAD = 256;

struct Atr {
    uint16_t test_id;
    uint32_t seq;
    uint16_t payload_len;
    const uint8_t* payload;  // points into the decoded frame
};

// Writes a frame into `out`. Returns frame length, or 0 on error.
inline size_t atr_encode(uint16_t test_id, uint32_t seq, const uint8_t* payload,
                         uint16_t payload_len, uint8_t* out, size_t cap) {
    if (payload_len > ATR_MAX_PAYLOAD) return 0;
    const size_t total = ATR_HEADER_LEN + payload_len + ATR_CRC_LEN;
    if (cap < total) return 0;
    out[0] = static_cast<uint8_t>(test_id >> 8);
    out[1] = static_cast<uint8_t>(test_id & 0xFF);
    out[2] = static_cast<uint8_t>(seq >> 24);
    out[3] = static_cast<uint8_t>(seq >> 16);
    out[4] = static_cast<uint8_t>(seq >> 8);
    out[5] = static_cast<uint8_t>(seq);
    out[6] = static_cast<uint8_t>(payload_len >> 8);
    out[7] = static_cast<uint8_t>(payload_len & 0xFF);
    if (payload_len > 0) std::memcpy(out + ATR_HEADER_LEN, payload, payload_len);
    const size_t body = ATR_HEADER_LEN + payload_len;
    const uint16_t crc = crc16_ccitt_false(out, body);
    out[body] = static_cast<uint8_t>(crc >> 8);
    out[body + 1] = static_cast<uint8_t>(crc & 0xFF);
    return total;
}

// Validates length and CRC. Returns false for any malformed or corrupted frame.
inline bool atr_decode(const uint8_t* frame, size_t n, Atr& out) {
    if (n < ATR_HEADER_LEN + ATR_CRC_LEN) return false;
    out.test_id = static_cast<uint16_t>((frame[0] << 8) | frame[1]);
    out.seq = (static_cast<uint32_t>(frame[2]) << 24) | (static_cast<uint32_t>(frame[3]) << 16) |
              (static_cast<uint32_t>(frame[4]) << 8) | static_cast<uint32_t>(frame[5]);
    out.payload_len = static_cast<uint16_t>((frame[6] << 8) | frame[7]);
    if (n != ATR_HEADER_LEN + out.payload_len + ATR_CRC_LEN) return false;
    const uint16_t received = static_cast<uint16_t>((frame[n - 2] << 8) | frame[n - 1]);
    if (crc16_ccitt_false(frame, n - ATR_CRC_LEN) != received) return false;
    out.payload = frame + ATR_HEADER_LEN;
    return true;
}

// ---- Inspection rule: reject when (num + K) mod N == 0 ----
struct Evaluation {
    uint64_t num;
    uint32_t N;
    uint32_t K;
    uint32_t rem;
    bool reject;
};

// Parses "P" followed by exactly six digits. Returns false if malformed or zero.
inline bool parse_part_number(const char* pid, uint64_t& num) {
    if (pid == nullptr || std::strlen(pid) != 7 || pid[0] != 'P') return false;
    uint64_t value = 0;
    for (int i = 1; i < 7; ++i) {
        if (pid[i] < '0' || pid[i] > '9') return false;
        value = value * 10 + static_cast<uint64_t>(pid[i] - '0');
    }
    if (value < 1) return false;
    num = value;
    return true;
}

// Requires N >= 1 (validated before use).
inline Evaluation evaluate(uint64_t num, uint32_t n, uint32_t k) {
    Evaluation e{};
    e.num = num;
    e.N = n;
    e.K = k;
    e.rem = static_cast<uint32_t>((num + k) % n);
    e.reject = (e.rem == 0);
    return e;
}

}  // namespace common
