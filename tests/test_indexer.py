"""Unit tests for indexer FlatBuffer TextMap decoding and entity/sprite rules."""
from __future__ import annotations

import struct
import unittest

from openzenless import indexer


def _build_synthetic_textmap_flatbuffer(pairs: list[tuple[str, str]]) -> bytes:
    """Build a valid forward-offset FlatBuffer matching ZZZ's TextMap header (root=12, vt=6)."""
    # Bytes 0..4: root=12 | 4..6: pad | 6..12: root_vt (6, 8, 4) | 12..20: root_table (soff=6, vec_rel)
    root_pos = 12
    root_vt_pos = 6
    vec_pos = 20
    entry_vt_pos = vec_pos + 4 + 4 * len(pairs)
    entry_start = entry_vt_pos + 8  # entry_vt is 8 bytes (<HHHH)
    str_start = entry_start + 12 * len(pairs)

    buf = bytearray(str_start)
    struct.pack_into("<I", buf, 0, root_pos)
    struct.pack_into("<HHH", buf, root_vt_pos, 6, 8, 4)
    struct.pack_into("<iI", buf, root_pos, root_pos - root_vt_pos, vec_pos - (root_pos + 4))
    struct.pack_into("<I", buf, vec_pos, len(pairs))
    struct.pack_into("<HHHH", buf, entry_vt_pos, 8, 12, 4, 8)

    def _add_str(s: str) -> int:
        while len(buf) % 4:
            buf.append(0)
        pos = len(buf)
        raw = s.encode("utf-8")
        buf.extend(struct.pack("<I", len(raw)))
        buf.extend(raw)
        buf.append(0)
        return pos

    for i, (k, v) in enumerate(pairs):
        t_pos = entry_start + i * 12
        struct.pack_into("<I", buf, vec_pos + 4 + i * 4, t_pos - (vec_pos + 4 + i * 4))
        k_pos = _add_str(k)
        v_pos = _add_str(v)
        struct.pack_into(
            "<iII",
            buf,
            t_pos,
            t_pos - entry_vt_pos,
            k_pos - (t_pos + 4),
            v_pos - (t_pos + 8),
        )
    return bytes(buf)


class TestIndexer(unittest.TestCase):
    def test_flatbuffer_textmap_decoder_raw_and_prefixed(self):
        pairs = [
            ("CS_00_00_010", "The legacy of Helios Academy..."),
            ("Item_Weapon_S_1191_Name", "Deep Sea Visitor"),
            ("Avatar_Female_Size02_Ellen_FullName", "Ellen Joe"),
        ]
        fb = _build_synthetic_textmap_flatbuffer(pairs)
        self.assertEqual(indexer.parse_zzz_flatbuffer_textmap(fb), dict(pairs))

        # Wrap inside AnimeStudio Raw TextAsset header (<u32 name_len><name><pad4><u32 len><payload>)
        name = b"TextMap_EN"
        hdr = bytearray(struct.pack("<I", len(name)) + name)
        while len(hdr) % 4:
            hdr.append(0)
        hdr.extend(struct.pack("<I", len(fb)))
        wrapped = bytes(hdr) + fb
        self.assertEqual(indexer.parse_zzz_flatbuffer_textmap(wrapped), dict(pairs))

    def test_entity_classifier_filters_transform_state_wrappers(self):
        self.assertEqual(
            indexer._classify_entity_gameobject("Weapon_S_1191"),
            ("weapons", "wengine", "Weapon_S_1191", "base"),
        )
        self.assertIsNone(indexer._classify_entity_gameobject("Weapon_S_Common_02_Transform_Idle"))
        self.assertIsNone(indexer._classify_entity_gameobject("Weapon_S_Common_02_Transform_Loop"))
        self.assertIsNone(indexer._classify_entity_gameobject("Weapon_S_Common_02_Transform_Start"))

    def test_ui_sprite_buckets_partition_without_overlap_except_other(self):
        self.assertEqual(len(indexer._UI_SPRITE_BUCKET_RES), 15)
        matched = [
            k for k, _, _, rx in indexer._UI_SPRITE_BUCKET_RES if rx and rx.search("Weapon_S_1191_Icon")
        ]
        self.assertEqual(matched, ["wengines"])
        matched_emoji = [
            k for k, _, _, rx in indexer._UI_SPRITE_BUCKET_RES if rx and rx.search("IconEmoji_01")
        ]
        self.assertEqual(matched_emoji, ["emojis_stickers"])


if __name__ == "__main__":
    unittest.main()
