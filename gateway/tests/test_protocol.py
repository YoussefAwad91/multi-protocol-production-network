"""Unit tests for wire-level protocol modules."""

import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from production_gateway.protocol import atr, identifiers, messages, rule, slip, tcp_framing  # noqa: E402
from production_gateway.protocol.crc import crc16_ccitt_false  # noqa: E402


class CrcTests(unittest.TestCase):
    def test_check_value(self):
        self.assertEqual(crc16_ccitt_false(b"123456789"), 0x29B1)

    def test_empty_input_returns_init(self):
        self.assertEqual(crc16_ccitt_false(b""), 0xFFFF)


class SlipTests(unittest.TestCase):
    def test_roundtrip_with_special_bytes(self):
        payload = bytes([0x00, 0xC0, 0xDB, 0xDC, 0xDD, 0xFF])
        frames = slip.SlipDecoder().feed(slip.encode(payload))
        self.assertEqual(frames, [payload])

    def test_partial_feed_one_byte_at_a_time(self):
        data = slip.encode(b"hello\xc0world")
        decoder = slip.SlipDecoder()
        out = []
        for index in range(len(data)):
            out += decoder.feed(data[index:index + 1])
        self.assertEqual(out, [b"hello\xc0world"])

    def test_multiple_frames_in_one_chunk(self):
        data = slip.encode(b"one") + slip.encode(b"two")
        self.assertEqual(slip.SlipDecoder().feed(data), [b"one", b"two"])

    def test_invalid_escape_discards_frame(self):
        decoder = slip.SlipDecoder()
        frames = decoder.feed(bytes([slip.END, 0x01, slip.ESC, 0x99, 0x02, slip.END]))
        self.assertEqual(frames, [])
        self.assertEqual(decoder.malformed, 1)
        self.assertEqual(decoder.feed(slip.encode(b"ok")), [b"ok"])

    def test_oversized_frame_discarded(self):
        decoder = slip.SlipDecoder(max_frame=4)
        self.assertEqual(decoder.feed(slip.encode(b"toolongframe")), [])
        self.assertEqual(decoder.feed(slip.encode(b"ok")), [b"ok"])

    def test_back_to_back_end_bytes_ignored(self):
        self.assertEqual(slip.SlipDecoder().feed(bytes([slip.END, slip.END, slip.END])), [])


class AtrTests(unittest.TestCase):
    def test_roundtrip(self):
        frame = atr.encode(0x0000, 42, b"payload")
        record = atr.decode(frame)
        self.assertEqual((record.test_id, record.seq, record.payload), (0, 42, b"payload"))

    def test_header_is_big_endian(self):
        frame = atr.encode(0x0102, 0x0A0B0C0D, b"\x01")
        self.assertEqual(frame[:2], b"\x01\x02")
        self.assertEqual(frame[2:6], b"\x0a\x0b\x0c\x0d")
        self.assertEqual(frame[6:8], b"\x00\x01")

    def test_crc_covers_header_and_payload(self):
        frame = bytearray(atr.encode(0, 1, b"abcdef"))
        frame[9] ^= 0x01  # flip one payload bit
        with self.assertRaises(atr.AtrError):
            atr.decode(bytes(frame))

    def test_length_mismatch_rejected(self):
        frame = atr.encode(0, 1, b"abc")
        with self.assertRaises(atr.AtrError):
            atr.decode(frame[:-3])

    def test_benchmark_payload_formula(self):
        self.assertEqual(atr.benchmark_payload(250, 8), bytes([250, 251, 252, 253, 254, 255, 0, 1]))

    def test_payload_limit(self):
        with self.assertRaises(atr.AtrError):
            atr.encode(0, 0, b"x" * (atr.MAX_PAYLOAD + 1))


class TcpFramingTests(unittest.TestCase):
    def test_partial_frame_is_buffered(self):
        data = tcp_framing.encode(b'{"a":1}')
        decoder = tcp_framing.LengthPrefixDecoder()
        self.assertEqual(decoder.feed(data[:3]), [])
        self.assertEqual(decoder.feed(data[3:]), [b'{"a":1}'])

    def test_several_frames_in_one_read(self):
        data = tcp_framing.encode(b"x") + tcp_framing.encode(b"yy")
        self.assertEqual(tcp_framing.LengthPrefixDecoder().feed(data), [b"x", b"yy"])

    def test_length_is_big_endian_uint32(self):
        self.assertEqual(tcp_framing.encode(b"abc")[:4], struct.pack(">I", 3))

    def test_oversized_declared_length_is_fatal(self):
        decoder = tcp_framing.LengthPrefixDecoder(max_frame=16)
        with self.assertRaises(tcp_framing.FrameError):
            decoder.feed(struct.pack(">I", 1000))

    def test_zero_length_frame_returned_as_empty(self):
        self.assertEqual(tcp_framing.LengthPrefixDecoder().feed(struct.pack(">I", 0)), [b""])


class MessageTests(unittest.TestCase):
    def test_valid_envelope(self):
        raw = messages.encode_json(messages.build("hb", mid="M0001-000001", ses="B1"))
        self.assertEqual(messages.decode_json(raw)["t"], "hb")

    def test_rejects_bad_version_bad_json_bad_root(self):
        bad = [b"", b"{", b"[1,2]", b'{"v":2,"t":"hb"}', b'{"v":1}', b"\xff\xfe"]
        for raw in bad:
            with self.subTest(raw=raw):
                with self.assertRaises(messages.MessageError):
                    messages.decode_json(raw)


class IdentifierTests(unittest.TestCase):
    def test_format_and_parse(self):
        self.assertEqual(identifiers.format_id("P", 7), "P000007")
        self.assertEqual(identifiers.parse_id("J000123"), ("J", 123))

    def test_rejects_malformed(self):
        for text in ["P00001", "X000001", "P000000", "p000001", None, 5]:
            with self.subTest(text=text):
                with self.assertRaises(identifiers.IdError):
                    identifiers.parse_id(text)

    def test_message_ids_are_unique_within_run(self):
        ids = identifiers.MessageIds(tag="AB12")
        seen = {ids.next() for _ in range(1000)}
        self.assertEqual(len(seen), 1000)
        self.assertTrue(all(identifiers.is_message_id(m) for m in seen))


class RuleTests(unittest.TestCase):
    def test_rule_matches_specification(self):
        for number in range(1, 40):
            ev = rule.evaluate(number, 5, 2)
            expected = "FAIL" if (number + 2) % 5 == 0 else "PASS"
            self.assertEqual(ev["verdict"], expected)

    def test_evidence_check_accepts_consistent_result(self):
        ev = rule.evaluate(4, 3, 1)  # (4+1) % 3 = 2 -> PASS
        self.assertIsNone(rule.check_evidence(ev, "P000004", 3, 1, "PASS"))

    def test_evidence_check_rejects_wrong_verdict_or_parameters(self):
        ev = rule.evaluate(4, 3, 1)
        self.assertIsNotNone(rule.check_evidence(ev, "P000004", 3, 1, "FAIL"))
        self.assertIsNotNone(rule.check_evidence(ev, "P000004", 4, 1, "PASS"))
        self.assertIsNotNone(rule.check_evidence(None, "P000004", 3, 1, "PASS"))


if __name__ == "__main__":
    unittest.main()
