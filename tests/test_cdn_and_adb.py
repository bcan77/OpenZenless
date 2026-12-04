"""Unit tests for HoYoverse Sophon protobuf helpers, path safety, and ADB parsing."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from unittest import mock

from openzenless import adb_import, cdn_downloader, indexer
from openzenless import config as cfg


def _varint(val: int) -> bytes:
    out = bytearray()
    while True:
        b = val & 0x7F
        val >>= 7
        if val:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def _ld(field_num: int, payload: bytes) -> bytes:
    return _varint((field_num << 3) | 2) + _varint(len(payload)) + payload


def _vi_field(field_num: int, val: int) -> bytes:
    return _varint((field_num << 3) | 0) + _varint(val)


class TestCdnAndAdb(unittest.TestCase):
    def test_sophon_manifest_decode(self):
        chunk = (
            _ld(1, b"chunk_001")
            + _ld(2, b"deadbeef")
            + _vi_field(3, 128)
            + _vi_field(4, 64)
            + _vi_field(5, 256)
            + _ld(7, b"cafebabe")
        )
        asset_blk = (
            _ld(1, b"ZenlessZoneZero_Data/StreamingAssets/Blocks/12345.blk")
            + _ld(2, chunk)
            + _vi_field(3, 0)
            + _vi_field(4, 256)
            + _ld(5, b"deadbeef")
        )
        dir_entry = _ld(1, b"ZenlessZoneZero_Data/StreamingAssets/Blocks") + _vi_field(3, 64)
        manifest = _ld(1, asset_blk) + _ld(1, dir_entry)

        decoded = cdn_downloader._decode_sophon_manifest(manifest)
        self.assertEqual(len(decoded), 1)
        self.assertEqual(decoded[0].name, "ZenlessZoneZero_Data/StreamingAssets/Blocks/12345.blk")
        self.assertEqual(decoded[0].size, 256)
        self.assertEqual(len(decoded[0].chunks), 1)
        self.assertEqual(decoded[0].chunks[0].offset, 128)
        self.assertEqual(decoded[0].chunks[0].compressed_size, 64)

    def test_sanitize_rel_path_blocks_traversal(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.assertIsNone(cdn_downloader._sanitize_rel_path(root, "../../etc/passwd"))
            self.assertIsNone(cdn_downloader._sanitize_rel_path(root, "../outside.blk"))
            safe = cdn_downloader._sanitize_rel_path(root, "ZenlessZoneZero_Data/StreamingAssets/Blocks/123.blk")
            self.assertIsNotNone(safe)
            assert safe is not None
            self.assertEqual(safe.name, "123.blk")

    def test_parse_adb_devices_output(self):
        sample = "\n".join([
            "List of devices attached",
            "* daemon started successfully",
            "R5CR90XXXX device usb:1-2 product:b0qxxx model:SM_S908B device:b0q",
            "192.168.1.42:5555 offline transport_id:4",
            "ABCDEF1234 no permissions (verify udev rules)",
        ])
        parsed = adb_import.parse_adb_devices_output(sample)
        self.assertEqual(len(parsed), 3)
        self.assertEqual(parsed[0]["serial"], "R5CR90XXXX")
        self.assertEqual(parsed[0]["state"], "device")
        self.assertEqual(parsed[0]["model"], "SM_S908B")
        self.assertEqual(parsed[1]["state"], "offline")
        self.assertEqual(parsed[2]["state"], "no_permissions")

    def test_is_cdn_workspace_root_distinguishes_full_installs(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)

            # 1) Initialized On-Demand workspace stays True even when >=200 .blk files accumulate.
            ondemand = base / "ondemand"
            cdn_downloader.init_cdn_workspace(ondemand)
            od_blocks = ondemand / "ZenlessZoneZero_Data" / "StreamingAssets" / "Blocks"
            for i in range(205):
                (od_blocks / f"{1000 + i}.blk").write_bytes(b"")
            self.assertTrue(cfg.is_cdn_workspace_root(ondemand))

            # 2) Legacy CDN workspace state without "mode" and <200 blocks remains True.
            legacy = base / "legacy"
            leg_blocks = legacy / "ZenlessZoneZero_Data" / "StreamingAssets" / "Blocks"
            leg_blocks.mkdir(parents=True)
            (legacy / ".openzenless_cdn_state.json").write_text(
                json.dumps({"version": "3.4.0", "files": {}}),
                encoding="utf-8",
            )
            for i in range(2):
                (leg_blocks / f"{2000 + i}.blk").write_bytes(b"")
            self.assertTrue(cfg.is_cdn_workspace_root(legacy))

            # 3) Full Android install with targeted-pull CDN state must remain a local install.
            android = base / "android"
            (android / "files" / "Blocks").mkdir(parents=True)
            (android / "files" / "res_version_persist").write_text("{}", encoding="utf-8")
            (android / ".openzenless_cdn_state.json").write_text(
                json.dumps({"version": "3.4.0", "mode": "on_demand", "files": {}}),
                encoding="utf-8",
            )
            self.assertFalse(cfg.is_cdn_workspace_root(android))

            # 4) Full PC install (ZenlessZoneZero.exe or >=200 blocks without on_demand mode) is False.
            pc_exe = base / "pc_exe"
            (pc_exe / "ZenlessZoneZero_Data" / "StreamingAssets" / "Blocks").mkdir(parents=True)
            (pc_exe / "ZenlessZoneZero.exe").write_bytes(b"")
            (pc_exe / ".openzenless_cdn_state.json").write_text(
                json.dumps({"version": "3.4.0", "files": {}}),
                encoding="utf-8",
            )
            self.assertFalse(cfg.is_cdn_workspace_root(pc_exe))

            pc_many = base / "pc_many"
            pm_blocks = pc_many / "ZenlessZoneZero_Data" / "StreamingAssets" / "Blocks"
            pm_blocks.mkdir(parents=True)
            for i in range(205):
                (pm_blocks / f"{3000 + i}.blk").write_bytes(b"")
            (pc_many / ".openzenless_cdn_state.json").write_text(
                json.dumps({"version": "3.4.0", "files": {}}),
                encoding="utf-8",
            )
            self.assertFalse(cfg.is_cdn_workspace_root(pc_many))

    def test_resolve_and_download_targeted_blks_resolves_unmapped_alongside_path_hashes(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            stream_pc_blk = root / "ZenlessZoneZero_Data" / "StreamingAssets" / "Blocks" / "pc_stream_1.blk"
            base_pc_blk = root / "ZenlessZoneZero_Data" / "StreamingAssets" / "Blocks" / "pc_base_1.blk"
            stream_pc_blk.parent.mkdir(parents=True)
            stream_pc_blk.write_bytes(b"ok")
            base_pc_blk.write_bytes(b"ok")

            class _FakeAsset:
                def __init__(self, name: str):
                    self.name = name

            def _fake_resolve_blks(path_hashes=(), bundle_hashes=(), include_deps=True):
                res = []
                if 12345 in list(path_hashes):
                    res.append("pc_stream_1.blk")
                if "987654321" in [str(x) for x in bundle_hashes]:
                    res.append("pc_base_1.blk")
                return res

            fake_nap = {"resolve_blks": _fake_resolve_blks}
            fake_info = {"version": "3.4.0", "manifests_by_field": {"game": "fake_manifest"}}
            fake_assets = [
                _FakeAsset("ZenlessZoneZero_Data/StreamingAssets/Blocks/pc_stream_1.blk"),
                _FakeAsset("ZenlessZoneZero_Data/StreamingAssets/Blocks/pc_base_1.blk"),
            ]

            with (
                mock.patch.object(cdn_downloader, "fetch_zzz_cdn_info", return_value=fake_info),
                mock.patch.object(cdn_downloader, "_load_manifest_assets", return_value=fake_assets),
                mock.patch.object(cdn_downloader, "ensure_cdn_nap_index", return_value=fake_nap),
                mock.patch.object(indexer, "load_blk_bundle_hashes", return_value={"3918818678.blk": ["987654321"]}),
                mock.patch.object(cdn_downloader, "download_targeted_assets", return_value=[]),
                mock.patch.object(cfg, "resolve_blk_path", side_effect=lambda _r, n: {
                    "pc_stream_1.blk": stream_pc_blk,
                    "pc_base_1.blk": base_pc_blk,
                }.get(n)),
            ):
                out = cdn_downloader.resolve_and_download_targeted_blks(
                    root,
                    blk_names=["3918818678.blk"],
                    path_hashes=[12345],
                    bundle_hashes=[],
                    include_deps=True,
                )
            self.assertEqual({p.name for p in out}, {"pc_stream_1.blk", "pc_base_1.blk"})


if __name__ == "__main__":
    unittest.main()
