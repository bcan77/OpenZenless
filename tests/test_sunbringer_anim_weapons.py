"""Offline unit tests for Sunbringer trio, animation path matching, streaming, and weapon attachment."""
from __future__ import annotations

import json
import os
import tempfile
import types
import unittest
import zlib
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

try:
    import numpy as np
except Exception:
    np = None

from openzenless import catalog, exporters, indexer

try:
    from openzenless import viewer3d
except Exception:
    viewer3d = None


def _make_glbone(name: str, parent: int, pos: tuple[float, float, float] = (0.0, 0.0, 0.0)) -> viewer3d.GLBone:
    rw = np.eye(4, dtype=np.float32)
    rw[:3, 3] = pos
    return viewer3d.GLBone(
        name=name,
        parent=parent,
        translation=np.array(pos, dtype=np.float32),
        rotation=np.array([0.0, 0.0, 0.0, 1.0], dtype=np.float32),
        scale=np.array([1.0, 1.0, 1.0], dtype=np.float32),
        rest_world=rw,
    )


def _new_headless_viewport(scene: viewer3d.GLScene) -> SimpleNamespace:
    vp = SimpleNamespace()
    viewer3d.GLBViewport._reset_scene_state(vp)
    vp.scene = scene
    vp._gpu_skin_supported = False
    vp._gpu_skin_active = False
    vp.wireframe = False
    vp._bone_palette = None
    vp._skin_palette_offsets = []
    vp._skin_ident_row = 0
    vp.isValid = lambda: False
    vp.update = lambda: None
    vp._prepare_bone_binding = types.MethodType(viewer3d.GLBViewport._prepare_bone_binding, vp)
    vp._apply_skinning_frame = types.MethodType(viewer3d.GLBViewport._apply_skinning_frame, vp)
    vp._eval_animated_bones = types.MethodType(viewer3d.GLBViewport._eval_animated_bones, vp)
    vp._lookup_curve = viewer3d.GLBViewport._lookup_curve
    return vp


class TestSunbringerAnimWeapons(unittest.TestCase):
    def test_lindverne_mainstory_resolves_as_combat_base_and_scores_above_maincity(self):
        self.assertEqual(
            indexer._resolve_char_model_key("Avatar_Female_Size02_LindverneMainStory"),
            ("Avatar_Female_Size02_Lindverne", "base"),
        )
        base_score = indexer._score_model_candidate(
            "base",
            (0, -1.0),
            [("Lindverne_Body_1", "Lindverne_Body_1.mesh"), ("Lindverne_Weapon", "Lindverne_Weapon.mesh")],
            0,
        )
        npc_score = indexer._score_model_candidate(
            "fallback",
            (0, -1.0),
            [
                ("Lindverne_Body_1", "Lindverne_Body_1.mesh"),
                ("Lindverne_Body_2", "Lindverne_Body_2.mesh"),
                ("Lindverne_Hair", "Lindverne_Hair.mesh"),
            ],
            0,
        )
        self.assertGreater(base_score, npc_score)

    def test_repair_pass2_promotes_combat_prefab_without_leaking_prefab_key(self):
        with tempfile.TemporaryDirectory() as td:
            mdir = Path(td)
            chars_doc = {
                "version": 4,
                "characters": {
                    "Avatar_Female_Size02_Lindverne": {
                        "prefab_blk": "Blocks/maincity.blk",
                        "prefab_cab": "CAB-mc",
                        "prefab_key": "GAMEOBJ_KEY_MC",
                        "prefab_name": "Avatar_Female_Size02_Lindverne_MainCity",
                        "mesh_blks": ["Blocks/body.blk"],
                        "extra_cabs": ["CAB-b1"],
                        "dep_blks": ["body.blk"],
                        "anim_blks": ["Blocks/anim_mc.blk"],
                        "anim_keys": ["ANIM_MC_1"],
                        "anim_count": 1,
                        "embedded_meshes": 0,
                    },
                    "Avatar_Female_Size02_LindverneMainStory": {
                        "prefab_blk": "Blocks/combat.blk",
                        "prefab_cab": "CAB-ms",
                        "prefab_key": "GAMEOBJ_KEY_MS",
                        "prefab_name": "Avatar_Female_Size02_LindverneMainStory",
                        "mesh_blks": ["Blocks/body.blk", "Blocks/wpn.blk"],
                        "extra_cabs": ["CAB-b1", "CAB-w1"],
                        "dep_blks": ["body.blk", "wpn.blk"],
                        "anim_blks": ["Blocks/anim_atk.blk"],
                        "anim_keys": ["ANIM_ATK_1"],
                        "anim_count": 1,
                        "embedded_meshes": 0,
                    },
                },
            }
            (mdir / "oz_characters_index.json").write_text(json.dumps(chars_doc), encoding="utf-8")
            rep = indexer.validate_and_repair_indexes(map_dir=mdir, game_root=None, fix=True, allow_cli_scan=False)
            self.assertEqual(rep["repaired"]["aliases_merged"], 1)

            fixed = json.loads((mdir / "oz_characters_index.json").read_text(encoding="utf-8"))["characters"]
            self.assertNotIn("Avatar_Female_Size02_LindverneMainStory", fixed)
            lv = fixed["Avatar_Female_Size02_Lindverne"]
            self.assertEqual(lv["prefab_name"], "Avatar_Female_Size02_LindverneMainStory")
            self.assertEqual(lv["prefab_blk"], "Blocks/combat.blk")
            self.assertIn("Blocks/wpn.blk", lv["mesh_blks"])
            self.assertIn("ANIM_MC_1", lv["anim_keys"])
            self.assertIn("ANIM_ATK_1", lv["anim_keys"])
            self.assertNotIn("GAMEOBJ_KEY_MS", lv["anim_keys"])

    @unittest.skipIf(viewer3d is None or np is None, "viewer3d/numpy dependencies not installed")
    def test_streaming_unity_anim_parser_and_bone_root_crc_matching(self):
        h_root = f"path_{zlib.crc32(b'Bone_Root')}"
        h_bip = f"path_{zlib.crc32(b'Bone_Root/Bip002')}"
        h_pelvis = f"path_{zlib.crc32(b'Bone_Root/Bip002/Bip002 Pelvis')}"
        h_prop = f"path_{zlib.crc32(b'Bone_Root/Bip002/Bip002 Prop1')}"
        h_head = f"path_{zlib.crc32(b'Bone_Root/Bip002/Bip002 Pelvis/Bip002 Head')}"

        yaml_text = f"""%YAML 1.1
%TAG !u! tag:unity3d.com,2011:
--- !u!74 &7400000
AnimationClip:
  m_Name: Avatar_Female_Size02_Lindverne_Ani_Test
  m_RotationCurves:
  - curve:
      serializedVersion: 2
      m_Curve:
      - serializedVersion: 3
        time: 0
        value: {{x: 0, y: 0, z: 0, w: 1}}
      - serializedVersion: 3
        time: 0.5
        value: {{x: 0, y: 0.7071068, z: 0, w: 0.7071068}}
      m_PreInfinity: 2
    path: {h_prop}
  - curve:
      serializedVersion: 2
      m_Curve:
      - serializedVersion: 3
        time: 0
        value: {{x: 0, y: 0, z: 0, w: 1}}
      - serializedVersion: 3
        time: 0.5
        value: {{x: 0.1, y: 0.2, z: 0.3, w: 0.9}}
    path: {h_pelvis}
  m_EulerCurves:
  - curve:
      m_Curve:
      - time: 0
        value: {{x: 0, y: 0, z: 0}}
      - time: 0.5
        value: {{x: 0, y: 90, z: 0}}
    path: {h_head}
  m_PositionCurves:
  - curve:
      m_Curve:
      - time: 0
        value: {{x: 0, y: 0.9, z: 0}}
      - time: 0.5
        value: {{x: 0, y: 1.0, z: 0}}
    path: {h_bip}
  - curve:
      m_Curve:
      - time: 0
        value: {{x: -0.05, y: 0.02, z: 0.0}}
      - time: 0.5
        value: {{x: -0.15, y: 0.52, z: 0.10}}
    path: {h_prop}
  m_ScaleCurves:
  - curve:
      m_Curve:
      - time: 0
        value: {{x: 1, y: 1, z: 1}}
    path: {h_root}
  m_FloatCurves: []
  m_AnimationClipSettings:
    m_StopTime: 0.8
"""
        with tempfile.TemporaryDirectory() as td:
            anim_p = Path(td) / "test_lindverne.anim"
            anim_p.write_text(yaml_text, encoding="utf-8")
            clip = viewer3d.load_unity_anim(anim_p)

        self.assertEqual(clip.name, "Avatar_Female_Size02_Lindverne_Ani_Test")
        self.assertAlmostEqual(clip.duration, 0.8, places=4)
        self.assertIn(h_prop, clip.rot_curves)
        self.assertIn(h_head, clip.rot_curves)  # Euler converted to quat
        self.assertIn(h_bip, clip.pos_curves)
        self.assertIn(h_root, clip.scale_curves)

        # Solo Bip002 rig resolves Bone_Root/ CRC32 paths cleanly
        bones = [
            _make_glbone("Avatar_Female_Size02_Lindverne", -1),
            _make_glbone("Bip002", 0, (0.0, 0.9, 0.0)),
            _make_glbone("Bip002 Pelvis", 1, (0.0, 0.9, 0.0)),
            _make_glbone("Bip002 Head", 2, (0.0, 1.4, 0.0)),
            _make_glbone("Bip002 Prop1", 1, (0.0, 0.0, 0.0)),
        ]
        scene = viewer3d.GLScene(
            source_path=Path("dummy.glb"),
            submeshes=[],
            center=np.zeros(3, dtype=np.float32),
            radius=1.0,
            bmin_y=0.0,
            vertex_count=0,
            triangle_count=0,
            bones=bones,
        )
        vp = _new_headless_viewport(scene)
        viewer3d.GLBViewport.set_animation(vp, clip)
        matched = sum(1 for keys in vp._bone_keys if any(k in clip.rot_curves or k in clip.pos_curves for k in keys))
        self.assertEqual(matched, 4)

        # Multi-bip rig (Bip001 + Bip002 + Bip003) must NOT canonicalize Bip002/003 -> Bip001
        multi_bones = [
            _make_glbone("Avatar_Female_Size03_Sunbringer", -1),
            _make_glbone("Bip001", 0, (0.0, 1.0, 0.0)),
            _make_glbone("Bip001 Pelvis", 1, (0.0, 1.0, 0.0)),
            _make_glbone("Bip002", 0, (0.5, 0.9, 0.0)),
            _make_glbone("Bip002 Pelvis", 3, (0.5, 0.9, 0.0)),
            _make_glbone("Bip003", 0, (-0.5, 0.8, 0.0)),
            _make_glbone("Bip003 Pelvis", 5, (-0.5, 0.8, 0.0)),
        ]
        multi_scene = viewer3d.GLScene(
            source_path=Path("trio.glb"),
            submeshes=[],
            center=np.zeros(3, dtype=np.float32),
            radius=1.0,
            bmin_y=0.0,
            vertex_count=0,
            triangle_count=0,
            bones=multi_bones,
        )
        vp_multi = _new_headless_viewport(multi_scene)
        viewer3d.GLBViewport._prepare_bone_binding(vp_multi)
        bip1_keys = vp_multi._bone_keys[2]
        self.assertNotIn(h_pelvis, vp_multi._bone_keys[2])
        self.assertIn(h_pelvis, vp_multi._bone_keys[4])
        self.assertNotIn("Bip001 Pelvis", vp_multi._bone_keys[4])
        self.assertNotIn(h_pelvis, vp_multi._bone_keys[6])
        self.assertNotIn(f"path_{zlib.crc32(b'Bone_Root/Bip001/Bip001 Pelvis')}", vp_multi._bone_keys[6])
        self.assertIn(f"path_{zlib.crc32(b'Bone_Root/Bip001/Bip001 Pelvis')}", bip1_keys)

    def test_blender_convert_contains_bone_root_bip003_and_weapon_parenting_fixes(self):
        src = (Path(__file__).resolve().parent.parent / "openzenless" / "blender_convert.py").read_text(encoding="utf-8")
        self.assertIn("'Bone_Root/'", src)
        self.assertIn("'Root/Bone_Root/'", src)
        self.assertIn("_sa_parent_bone", src)
        self.assertIn("Bip003 Prop1", src)
        self.assertIn("Bip002 Prop1", src)
        self.assertIn("Bip003 Head", src)
        self.assertIn("bip\\d+(?: pelvis)?|root|bone_root", src)
        self.assertIn("_anim_budget", src)
        # _bname_q must be defined unconditionally before rotation/position curve branches
        pos_q_def = src.index("_bname_q = _bname.replace")
        pos_rc = src.index("if _rc_hit is not None:")
        self.assertLess(pos_q_def, pos_rc)

    def test_exporters_sibling_weapon_resolution_and_detection(self):
        idx = {
            "Avatar_Female_Size02_Lindverne": {"prefab_blk": "a.blk", "prefab_cab": "CAB-a"},
            "Avatar_Female_Size02_LindverneMoonlit": {"prefab_blk": "b.blk", "prefab_cab": "CAB-b"},
            "Avatar_Female_Size02_Lindverne_Weapon": {"prefab_blk": "w.blk", "prefab_cab": "CAB-w"},
            "Avatar_Male_Size01_Harumasa": {"prefab_blk": "h.blk", "prefab_cab": "CAB-h"},
            "Avatar_Male_Size01_HarumasaWeapon": {"prefab_blk": "hw.blk", "prefab_cab": "CAB-hw"},
        }
        self.assertEqual(
            exporters._find_sibling_weapon_entry("Avatar_Female_Size02_Lindverne", idx)[0],
            "Avatar_Female_Size02_Lindverne_Weapon",
        )
        self.assertEqual(
            exporters._find_sibling_weapon_entry("Avatar_Female_Size02_LindverneMoonlit", idx)[0],
            "Avatar_Female_Size02_Lindverne_Weapon",
        )
        self.assertEqual(
            exporters._find_sibling_weapon_entry("Avatar_Male_Size01_Harumasa", idx)[0],
            "Avatar_Male_Size01_HarumasaWeapon",
        )
        self.assertIsNone(exporters._find_sibling_weapon_entry("Avatar_Female_Size02_Lindverne_Weapon", idx))

        with tempfile.TemporaryDirectory() as td:
            tdir = Path(td)
            fbx_no_wpn = tdir / "Avatar_Female_Size02_LindverneMoonlit.fbx"
            fbx_no_wpn.write_bytes(b"Kaydara FBX Binary  \x00Lindverne_Body_1\x00\x01GeometryLindverne_Weapon_LOD3\x00\x01Model")
            self.assertFalse(exporters._models_contain_weapon([fbx_no_wpn]))

            fbx_with_wpn = tdir / "Avatar_Female_Size02_Lindverne.fbx"
            fbx_with_wpn.write_bytes(b"Kaydara FBX Binary  \x00Lindverne_Weapon\x00\x01Geometry")
            self.assertTrue(exporters._models_contain_weapon([fbx_with_wpn]))

    def test_casual_skin_merges_sparse_base_animations(self):
        idx = {
            "Avatar_Female_Size02_Lindverne": {
                "prefab_blk": "l1.blk",
                "mesh_blks": ["l1.blk"],
                "anim_blks": ["a1.blk", "a2.blk"],
                "anim_keys": [f"k{i}" for i in range(40)],
                "anim_count": 40,
            },
            "Avatar_Female_Size02_LindverneMoonlit": {
                "prefab_blk": "l2.blk",
                "mesh_blks": ["l2.blk"],
                "anim_blks": ["a_moon.blk"],
                "anim_keys": ["m1", "m2", "m3", "m4"],
                "anim_count": 4,
            },
        }
        res = catalog.apply_variant_animations(idx)
        moon = res["Avatar_Female_Size02_LindverneMoonlit"]
        self.assertEqual(moon["anim_inherited_from"], "Avatar_Female_Size02_Lindverne")
        self.assertEqual(moon["anim_count"], 44)
        self.assertEqual(len(moon["anim_keys"]), 44)
        self.assertIn("a_moon.blk", moon["anim_blks"])
        self.assertIn("a2.blk", moon["anim_blks"])

    def test_live_cab_beats_superseded_block_and_npc_beats_maincity(self):
        lods = [("Lindverne_Moonlit_Body_1", "Lindverne_Moonlit_Body_1.mesh")]
        sc_npc = indexer._score_model_candidate(
            "fallback", (10, -100.0), lods, 0, prefab_name="Avatar_Female_Size02_LindverneMoonlit_NPC"
        )
        sc_mc = indexer._score_model_candidate(
            "fallback", (10, -100.0), lods, 0, prefab_name="Avatar_Female_Size02_LindverneMoonlit_MainCity"
        )
        self.assertGreater(sc_npc, sc_mc)

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            groot = td_p / "game"
            (groot / "files" / "Blocks").mkdir(parents=True)
            mdir = td_p / "map"
            mdir.mkdir()
            jsonl_p = td_p / "records.jsonl"
            rows = [
                # Real SeparateMesh assets referenced by the LOD entries
                {"k": "cab", "blk": "Blocks/2763190244.blk", "cab": "CAB-b1", "meshes": 1, "off": 10, "deps": []},
                {"k": "cab", "blk": "Blocks/2763190244.blk", "cab": "CAB-b2", "meshes": 1, "off": 20, "deps": []},
                {"k": "ab", "blk": "Blocks/2763190244.blk", "cab": "CAB-b1", "type": "Mesh", "key": "MB1", "name": "Body_1"},
                {"k": "ab", "blk": "Blocks/2763190244.blk", "cab": "CAB-b2", "type": "Mesh", "key": "MB2", "name": "Body_2"},
                # Real characters always have a _Model candidate alongside _NPC / _MainCity
                {"k": "cab", "blk": "Blocks/3773769574.blk", "cab": "CAB-mdl", "meshes": 0, "off": 50, "deps": []},
                {"k": "ab", "blk": "Blocks/3773769574.blk", "cab": "CAB-mdl", "type": "GameObject", "key": "KM", "name": "Avatar_Female_Size02_Lindverne_Moonlit_Model"},
                # Newer live block has 2 LODs for CAB-npc and CAB-mc
                {"k": "cab", "blk": "Blocks/3773769574.blk", "cab": "CAB-npc", "meshes": 0, "off": 100, "deps": []},
                {"k": "cab", "blk": "Blocks/3773769574.blk", "cab": "CAB-mc", "meshes": 0, "off": 200, "deps": []},
                {"k": "ab", "blk": "Blocks/3773769574.blk", "cab": "CAB-npc", "type": "GameObject", "key": "K1", "name": "Avatar_Female_Size02_LindverneMoonlit_NPC"},
                {"k": "ab", "blk": "Blocks/3773769574.blk", "cab": "CAB-mc", "type": "GameObject", "key": "K2", "name": "Avatar_Female_Size02_LindverneMoonlit_MainCity"},
                {"k": "lod", "blk": "Blocks/3773769574.blk", "cab": "CAB-npc", "go": "Body_1", "mesh_path": "Assets/Body_1.mesh"},
                {"k": "lod", "blk": "Blocks/3773769574.blk", "cab": "CAB-npc", "go": "Body_2", "mesh_path": "Assets/Body_2.mesh"},
                {"k": "lod", "blk": "Blocks/3773769574.blk", "cab": "CAB-mc", "go": "Body_1", "mesh_path": "Assets/Body_1.mesh"},
                {"k": "lod", "blk": "Blocks/3773769574.blk", "cab": "CAB-mc", "go": "Body_2", "mesh_path": "Assets/Body_2.mesh"},
                # Older superseded block had 5 LOD entries for CAB-npc; must NOT beat live block
                {"k": "cab", "blk": "Blocks/1891708863.blk", "cab": "CAB-npc", "meshes": 0, "off": 100, "deps": []},
                {"k": "ab", "blk": "Blocks/1891708863.blk", "cab": "CAB-npc", "type": "GameObject", "key": "K1", "name": "Avatar_Female_Size02_LindverneMoonlit_NPC"},
                {"k": "lod", "blk": "Blocks/1891708863.blk", "cab": "CAB-npc", "go": "Body_1", "mesh_path": "Assets/Body_1.mesh"},
                {"k": "lod", "blk": "Blocks/1891708863.blk", "cab": "CAB-npc", "go": "Body_1_LOD1", "mesh_path": "Assets/Body_1_LOD1.mesh"},
                {"k": "lod", "blk": "Blocks/1891708863.blk", "cab": "CAB-npc", "go": "Body_1_LOD2", "mesh_path": "Assets/Body_1_LOD2.mesh"},
                {"k": "lod", "blk": "Blocks/1891708863.blk", "cab": "CAB-npc", "go": "Body_2", "mesh_path": "Assets/Body_2.mesh"},
                {"k": "lod", "blk": "Blocks/1891708863.blk", "cab": "CAB-npc", "go": "Body_2_LOD1", "mesh_path": "Assets/Body_2_LOD1.mesh"},
            ]
            jsonl_p.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
            indexer._build_oz_indexes_from_jsonl(
                jsonl_p,
                mdir,
                groot,
                write_cab_map=False,
                precomputed_prio={
                    "Blocks/3773769574.blk": (1, -2000.0),
                    "Blocks/2763190244.blk": (1, -2000.0),
                    "Blocks/1891708863.blk": (2, -1000.0),
                },
                merge_prebuilt=False,
            )
            cidx = json.loads((mdir / "oz_characters_index.json").read_text(encoding="utf-8"))["characters"]
            ml = cidx["Avatar_Female_Size02_LindverneMoonlit"]
            self.assertEqual(ml["prefab_blk"], "Blocks/3773769574.blk")
            self.assertEqual(ml["prefab_name"], "Avatar_Female_Size02_LindverneMoonlit_NPC")

            # extract_nap_res_dat rejects stale cache_file when blk_path has newer mtime
            blk_f = td_p / "2837526243.blk"
            blk_f.write_bytes(b"blk")
            cache_f = td_p / "local_res.dat"
            cache_f.write_bytes(b"x" * 1_000_005)
            os.utime(cache_f, (1000.0, 1000.0))
            os.utime(blk_f, (2000.0, 2000.0))
            with mock.patch.object(indexer.cfg, "can_run_cli", return_value=False):
                self.assertIsNone(indexer.extract_nap_res_dat(blk_f, cache_file=cache_f))
            os.utime(cache_f, (3000.0, 3000.0))
            with mock.patch.object(indexer.cfg, "can_run_cli", return_value=False):
                self.assertEqual(len(indexer.extract_nap_res_dat(blk_f, cache_file=cache_f)), 1_000_005)


if __name__ == "__main__":
    unittest.main()
