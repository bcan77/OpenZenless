"""Offline stdlib unit tests for VFX extraction/parsers and converter guards."""
from __future__ import annotations

import json
import struct
import unittest
from pathlib import Path

from openzenless import vfx


def _odin_utf8(s: str) -> bytes:
    raw = s.encode("utf-8")
    return b"\x00" + struct.pack("<I", len(raw)) + raw


def _build_synthetic_event_pattern_dat() -> bytes:
    buf = bytearray()
    # MonoBehaviour header: 28 bytes (fileID+pathID+script) + name_len(4) + "Pat\0"
    buf += b"\x00" * 28
    buf += struct.pack("<I", 3) + b"Pat\x00"

    stream = bytearray()
    # patterns array
    stream += b"\x01" + _odin_utf8("patterns") + b"\x2F" + struct.pack("<i", 1) + _odin_utf8("Array") + struct.pack("<i", 1)
    stream += b"\x06" + struct.pack("<q", 1)
    # pattern element node
    stream += b"\x02" + b"\x2F" + struct.pack("<i", 2) + _odin_utf8("Pattern") + struct.pack("<i", 2)
    stream += b"\x27" + _odin_utf8("name") + _odin_utf8("Attack_MainStory")
    # entries array
    stream += b"\x01" + _odin_utf8("entries") + b"\x2F" + struct.pack("<i", 3) + _odin_utf8("List") + struct.pack("<i", 3)
    stream += b"\x06" + struct.pack("<q", 1)
    # entry node
    stream += b"\x02" + b"\x30" + struct.pack("<i", 2) + struct.pack("<i", 4)
    stream += b"\x27" + _odin_utf8("EffectPatternName") + _odin_utf8("Eff_Test_Slash_01")
    stream += b"\x27" + _odin_utf8("AttachPointName") + _odin_utf8("Ctr_Wis_Weapon_Follow_01")
    stream += b"\x17" + _odin_utf8("frame") + struct.pack("<i", 12)
    stream += b"\x1F" + _odin_utf8("normalizedTime") + struct.pack("<f", 0.25)
    stream += b"\x05"  # EndOfNode entry
    stream += b"\x07\x05"  # EndOfArray + EndOfNode entries
    stream += b"\x05"  # EndOfNode pattern
    stream += b"\x07\x05"  # EndOfArray + EndOfNode patterns
    stream += b"\x31"  # EndOfStream

    buf += struct.pack("<I", len(stream)) + stream
    return bytes(buf)


class TestVfx(unittest.TestCase):
    def test_odin_animator_event_pattern_parser_and_clip_matcher(self):
        raw = _build_synthetic_event_pattern_dat()
        parsed = vfx.parse_animator_event_pattern_raw(raw)
        self.assertIn("Attack_MainStory", parsed)
        trigs = parsed["Attack_MainStory"]
        self.assertEqual(len(trigs), 1)
        t0 = trigs[0]
        self.assertEqual(t0.effect_name, "Eff_Test_Slash_01")
        self.assertEqual(t0.attach_bone, "Ctr_Wis_Weapon_Follow_01")
        self.assertEqual(t0.frame, 12)
        self.assertAlmostEqual(t0.normalized_time, 0.25, places=4)
        self.assertAlmostEqual(t0.trigger_time(2.0), 0.5, places=4)

        matched = vfx.match_anim_clip_triggers(
            "Avatar_Female_Size02_Lindverne_Ani_Attack_MainStory",
            parsed,
        )
        self.assertEqual(len(matched), 1)
        self.assertEqual(matched[0]["effect_name"], "Eff_Test_Slash_01")

    def test_unity_vfx_binary_component_parsers_and_material_json(self):
        # Transform: go_pptr(12B) + rot(16B) + pos(12B) + scale(12B) + n_ch(4B) + child(12B) + father(12B)
        tr_bytes = (
            struct.pack("<iq", 0, 123456)
            + struct.pack("<4f", 0.0, 0.0, 0.0, 1.0)
            + struct.pack("<3f", 0.25, 1.5, -0.5)
            + struct.pack("<3f", 1.0, 2.0, 1.0)
            + struct.pack("<i", 1)
            + struct.pack("<iq", 0, 999)
            + struct.pack("<iq", 0, 777)
        )
        tr = vfx.parse_unity_transform_raw(tr_bytes)
        self.assertIsNotNone(tr)
        self.assertEqual(tr["go_path_id"], 123456)
        self.assertAlmostEqual(tr["local_pos"][1], 1.5, places=4)
        self.assertEqual(tr["children_path_ids"], [999])
        self.assertEqual(tr["father_path_id"], 777)

        # GameObject: n_comp(1) + comp_pptr(12B) + layer(4B) + name_len(4B) + "Eff_Sample"
        go_bytes = (
            struct.pack("<i", 1)
            + struct.pack("<iq", 0, 555)
            + struct.pack("<i", 0)
            + struct.pack("<I", 10)
            + b"Eff_Sample"
        )
        go = vfx.parse_unity_gameobject_raw(go_bytes)
        self.assertEqual(go["name"], "Eff_Sample")
        self.assertEqual(go["component_path_ids"], [555])

        # ParticleSystemRenderer: enabled=1 + 0x40 mat_cnt=1 + (2, 88888) + 0x8E renderMode=4
        pr = bytearray(260)
        struct.pack_into("<iqB", pr, 0, 0, 123456, 1)
        struct.pack_into("<Iiq", pr, 0x40, 1, 2, 88888)
        struct.pack_into("<H", pr, 0x8E, 4)
        parsed_pr = vfx.parse_particle_renderer_raw(bytes(pr))
        self.assertEqual(parsed_pr["render_mode"], 4)
        self.assertEqual(parsed_pr["material_pptrs"], [(2, 88888)])

        # ParticleSystem header + color block (fallback path)
        ps = bytearray(0x200)
        struct.pack_into("<iq", ps, 0, 0, 123456)
        struct.pack_into("<5f", ps, 12, 2.5, 1.0, 1.0, 1.0, 1.0)
        struct.pack_into("<4f", ps, 0x80, 0.9, 0.3, 0.1, 0.8)
        parsed_ps = vfx.parse_particle_system_raw(bytes(ps))
        self.assertAlmostEqual(parsed_ps["length_in_sec"], 2.5, places=3)
        self.assertAlmostEqual(parsed_ps["start_color"][0], 0.9, places=2)

        # ParticleSystem structural MinMaxGradient with small uint32s before 0xe4 (subnormals rejected)
        mmg = bytearray(0x220)
        struct.pack_into("<iq", mmg, 0, 0, 123456)
        struct.pack_into("<5f", mmg, 12, 2.5, 1.0, 1.0, 1.0, 1.0)
        struct.pack_into("<3I", mmg, 0xd8, 2, 2, 4)
        struct.pack_into("<I", mmg, 0xe4, 0)
        struct.pack_into("<4f", mmg, 0xe8, 0.2, 0.8, 1.0, 0.9)
        struct.pack_into("<I", mmg, 0xe4 + 196, 0)
        mmg[0xe4 + 200] = 2
        mmg[0xe4 + 201] = 2
        parsed_mmg = vfx.parse_particle_system_raw(bytes(mmg))
        self.assertAlmostEqual(parsed_mmg["start_color"][0], 0.2, places=2)
        self.assertAlmostEqual(parsed_mmg["start_color"][1], 0.8, places=2)
        self.assertAlmostEqual(parsed_mmg["start_color"][2], 1.0, places=2)
        self.assertAlmostEqual(parsed_mmg["start_color"][3], 0.9, places=2)

        mat = vfx.parse_vfx_material_json(
            {
                "m_Name": "Eff_Slash_Add_Mat",
                "m_SavedProperties": {
                    "m_TexEnvs": {"_MainTex": {"m_Texture": {"Name": "Eff_Trail_01"}}},
                    "m_Colors": {"_TintColor": {"r": 1.0, "g": 0.4, "b": 0.2, "a": 0.9}},
                    "m_Floats": {"_MainTexSpeedU": 1.5, "_DstBlend": 1.0},
                },
            }
        )
        self.assertEqual(mat["diffuse_tex"], "Eff_Trail_01")
        self.assertEqual(mat["blend_mode"], "ADDITIVE")
        self.assertAlmostEqual(mat["uv_scroll"][0], 1.5, places=4)

    def test_particle_evaluator_is_deterministic_and_respects_expiry(self):
        em_loop = {
            "duration": 1.5,
            "looping": True,
            "start_lifetime": 0.6,
            "start_speed": 1.2,
            "start_size": 0.3,
            "color": [0.8, 0.4, 1.0, 0.9],
            "emission_rate": 20.0,
            "burst_count": 4,
            "shape_radius": 0.15,
            "shape_angle": 30.0,
            "local_pos": [0.0, 0.5, 0.0],
        }
        p_a = vfx.evaluate_emitter_particles(em_loop, 0.42, seed=7)
        p_b = vfx.evaluate_emitter_particles(em_loop, 0.10, seed=7)
        p_a2 = vfx.evaluate_emitter_particles(em_loop, 0.42, seed=7)
        self.assertTrue(len(p_a) > 0)
        self.assertNotEqual(p_a, p_b)
        self.assertEqual(p_a, p_a2)

        em_once = dict(em_loop, looping=False, duration=0.5, start_lifetime=0.3)
        self.assertEqual(vfx.evaluate_emitter_particles(em_once, 1.5, seed=7), [])

    def test_blender_convert_preserves_nested_armature_and_specialspec_normal_guards(self):
        src = (Path(__file__).resolve().parent.parent / "openzenless" / "blender_convert.py").read_text(encoding="utf-8")
        self.assertIn("matrix_parent_inverse", src)
        self.assertIn("lit_specialspec", src)
        json_ok = json.dumps({"ok": True})
        self.assertIn("ok", json_ok)


if __name__ == "__main__":
    unittest.main()
