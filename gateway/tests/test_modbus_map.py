"""Tests for the Modbus register map helpers (pure Python, no libraries needed)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from benchmark import modbus_map, record
from production_gateway.protocol import production_modbus_map


class ModbusMapTest(unittest.TestCase):
    def test_seq_word_never_zero_and_in_range(self):
        for seq in (0, 1, 499, 65534, 65535, 65536, 1_000_000):
            w = modbus_map.seq_to_word(seq)
            self.assertTrue(1 <= w <= 0xFFFF)

    def test_seq_word_distinct_within_a_run(self):
        words = {modbus_map.seq_to_word(s) for s in range(500)}
        self.assertEqual(len(words), 500)

    def test_roundtrip_all_payload_sizes(self):
        for size in record.ALLOWED_PAYLOAD_LENGTHS:
            frame = record.encode(7, 42, size)
            words = modbus_map.frame_to_words(frame)
            self.assertEqual(len(words), modbus_map.DATA_WORDS)
            self.assertEqual(modbus_map.words_to_bytes(words, len(frame)), frame)

    def test_command_block_layout(self):
        frame = record.encode(1, 3, 16)
        block = modbus_map.command_block(frame)
        self.assertEqual(len(block), modbus_map.CMD_BLOCK_COUNT)
        self.assertEqual(block[0], len(frame))

    def test_oversize_frame_rejected(self):
        with self.assertRaises(ValueError):
            modbus_map.frame_to_words(b"\x00" * (modbus_map.MAX_FRAME_BYTES + 1))

    def test_device_idle_and_echo(self):
        self.assertIsNone(modbus_map.device_respond(0, [0] * modbus_map.CMD_BLOCK_COUNT))
        frame = record.encode(9, 5, 64)
        cmd_seq = modbus_map.seq_to_word(5)
        rsp = modbus_map.device_respond(cmd_seq, modbus_map.command_block(frame))
        self.assertEqual(rsp[0], cmd_seq)           # completion marker
        self.assertEqual(rsp[1], len(frame))        # echoed length
        self.assertEqual(modbus_map.words_to_bytes(rsp[2:], rsp[1]), frame)

    def test_device_rejects_bad_length(self):
        block = [0] * modbus_map.CMD_BLOCK_COUNT
        block[0] = 9999
        rsp = modbus_map.device_respond(1, block)
        self.assertEqual(rsp[1], 0)

    def test_production_map_roundtrips_larger_json_frames(self):
        frame = b"x" * 200
        words = production_modbus_map.bytes_to_words(frame)
        self.assertEqual(production_modbus_map.words_to_bytes(words, len(frame)), frame)
        self.assertGreater(production_modbus_map.MAX_FRAME_BYTES, modbus_map.MAX_FRAME_BYTES)


if __name__ == "__main__":
    unittest.main()
