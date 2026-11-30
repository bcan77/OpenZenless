"""Unit tests for binary container inspection, AKPK (.pck), and BKHD (.bnk) parsers."""
from __future__ import annotations

import struct
import tempfile
import unittest
from pathlib import Path

from openzenless.containers import (
    detect_magic,
    extract_bnk_wems,
    format_hex_dump,
    human_size,
    parse_akpk,
    parse_bnk,
)


def _build_synthetic_bnk(wems: list[tuple[int, bytes]]) -> bytes:
    bkhd_payload = struct.pack("<II", 140, 0xCAFEBABE)
    didx_payload = bytearray()
    data_payload = bytearray()
    for wem_id, payload in wems:
        didx_payload.extend(struct.pack("<III", wem_id, len(data_payload), len(payload)))
        data_payload.extend(payload)
    out = bytearray()
    for tag, body in ((b"BKHD", bkhd_payload), (b"DIDX", bytes(didx_payload)), (b"DATA", bytes(data_payload))):
        out.extend(tag)
        out.extend(struct.pack("<I", len(body)))
        out.extend(body)
    return bytes(out)


def _build_synthetic_akpk(bnk_payload: bytes, wem_payload: bytes) -> bytes:
    lang_map = b"\x00\x00\x00\x00"
    bnk_tbl = struct.pack("<I", 1) + struct.pack("<IIIII", 101, 1, len(bnk_payload), 256, 0)
    wem_tbl = struct.pack("<I", 1) + struct.pack("<IIIII", 202, 1, len(wem_payload), 256 + len(bnk_payload), 1)
    ext_tbl = b""
    hdr_size = 24 + len(lang_map) + len(bnk_tbl) + len(wem_tbl) + len(ext_tbl)
    buf = bytearray(256 + len(bnk_payload) + len(wem_payload))
    buf[:28] = b"AKPK" + struct.pack("<IIIIII", hdr_size, 1, len(lang_map), len(bnk_tbl), len(wem_tbl), len(ext_tbl))
    pos = 28
    buf[pos : pos + len(lang_map)] = lang_map
    pos += len(lang_map)
    buf[pos : pos + len(bnk_tbl)] = bnk_tbl
    pos += len(bnk_tbl)
    buf[pos : pos + len(wem_tbl)] = wem_tbl
    buf[256 : 256 + len(bnk_payload)] = bnk_payload
    buf[256 + len(bnk_payload) :] = wem_payload
    return bytes(buf)


class TestContainers(unittest.TestCase):
    def test_human_size_and_hex_dump(self):
        self.assertEqual(human_size(-1), "-")
        self.assertEqual(human_size(512), "512 B")
        self.assertEqual(human_size(1536), "1.50 KB")
        dump = format_hex_dump(b"Hello\x00World!", base_offset=0x10)
        self.assertIn("00000010", dump)
        self.assertIn("|Hello.World!|", dump)

    def test_parse_bnk_and_extract_wems(self):
        bnk = _build_synthetic_bnk([(1001, b"RIFFdemo1"), (1002, b"RIFFdemo22")])
        parsed = parse_bnk(bnk)
        self.assertNotIn("error", parsed)
        self.assertEqual(parsed["version"], 140)
        self.assertEqual(parsed["bank_id"], 0xCAFEBABE)
        self.assertEqual(parsed["chunks"], ["BKHD", "DIDX", "DATA"])
        self.assertEqual([e["id"] for e in parsed["entries"]], ["1001", "1002"])
        self.assertEqual(extract_bnk_wems(bnk), [("1001", b"RIFFdemo1"), ("1002", b"RIFFdemo22")])

    def test_parse_akpk_and_detect_magic(self):
        bnk = _build_synthetic_bnk([(555, b"RIFFwem555")])
        pck_bytes = _build_synthetic_akpk(bnk, b"RIFFdirect202")
        with tempfile.TemporaryDirectory() as td:
            pck_path = Path(td) / "test.pck"
            pck_path.write_bytes(pck_bytes)
            magic, _ = detect_magic(pck_path)
            self.assertEqual(magic, "Wwise AKPK Package")
            parsed = parse_akpk(pck_path)
            self.assertNotIn("error", parsed)
            self.assertEqual(len(parsed["entries"]), 2)
            self.assertEqual(parsed["entries"][0]["name"], "101.bnk")
            self.assertEqual(parsed["entries"][1]["name"], "202.wem")

            bad = Path(td) / "sample.blk"
            bad.write_bytes(b"blk\x00\x01\x02\x03\x04")
            self.assertEqual(detect_magic(bad)[0], "ZZZ BLK (blk\\0)")


if __name__ == "__main__":
    unittest.main()
