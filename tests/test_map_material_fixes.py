"""Offline tests for v1.0.5 map material, transparency, emission & diffuse-priority fixes."""
from __future__ import annotations

import ast
import json
import struct
import tempfile
import unittest
from pathlib import Path

from openzenless import indexer, tools

try:
    from openzenless import viewer3d
except Exception:
    viewer3d = None


_UPSTREAM_MODEL_CONVERTER_OTHER_SECTIONS = """using Newtonsoft.Json;
using System;
using System.Collections.Generic;
using System.Linq;
using System.Text;

namespace AnimeStudio
{
    public class ModelConverter
    {
        private Dictionary<Texture2D, string> textureNameDictionary = new Dictionary<Texture2D, string>();
        private Dictionary<Transform, ImportedFrame> transformDictionary = new Dictionary<Transform, ImportedFrame>();
        Dictionary<uint, string> morphChannelNames = new Dictionary<uint, string>();

        private void Init()
        {
            foreach (var m_GameObject in m_GameObjects)
            {
                var m_Transform = m_GameObject.m_Transform;
                ConvertMeshRenderer(m_Transform);
            }
                CreateBonePathHash(m_Transform);
            }

            ConvertMeshRenderer(m_Transform);
        }
                if (boneType == 1)
                {
                    var boneCount = sMesh.m_Bones.Count;
                    iMesh.BoneList = new List<ImportedBone>(boneCount);
                    for (int i = 0; i < boneCount; i++)
                    {
                        var bone = new ImportedBone();
                        if (sMesh.m_Bones[i].TryGet(out var m_Transform))
                        {
                            bone.Path = GetTransformPath(m_Transform);
                        }
                        var convert = Matrix4x4.Scale(new Vector3(-1, 1, 1));
                        bone.Matrix = convert * mesh.m_BindPose[i] * convert;
                        iMesh.BoneList.Add(bone);
                    }
                }
        private void CreateBonePathHash(Transform m_Transform)
        {
            var name = GetTransformPathByFather(m_Transform);
            var crc = new SevenZip.CRC();
            var bytes = Encoding.UTF8.GetBytes(name);
            crc.Update(bytes, 0, (uint)bytes.Length);
            bonePathHash[crc.GetDigest()] = name;
            int index;
            while ((index = name.IndexOf("/", StringComparison.Ordinal)) >= 0)
            {
                name = name.Substring(index + 1);
                crc = new SevenZip.CRC();
                bytes = Encoding.UTF8.GetBytes(name);
                crc.Update(bytes, 0, (uint)bytes.Length);
                bonePathHash[crc.GetDigest()] = name;
            }
            foreach (var pptr in m_Transform.m_Children)
            {
                if (pptr.TryGet(out var child))
                    CreateBonePathHash(child);
            }
        }
        private void ConvertMeshRenderer(Transform m_Transform)
        {
            m_Transform.m_GameObject.TryGet(out var m_GameObject);
            if (m_GameObject.m_SkinnedMeshRenderer != null)
            {
                ConvertMeshRenderer(m_GameObject.m_SkinnedMeshRenderer);
            }

            if (m_GameObject.m_Animation != null)
        }
        private void ConvertMeshRenderer(Renderer meshR)
        {
            var mesh = GetMesh(meshR);
            if (mesh == null)
                return;
            var iMesh = new ImportedMesh();
            else if (meshR.m_SubsetIndices?.Length > 0)
            {
                firstSubMesh = (int)meshR.m_SubsetIndices.Min(x => x);
                foreach (var index in meshR.m_SubsetIndices)
                {
                    subHashSet.Add((int)index);
                }
                combine = true;
            }
                    if (meshR.m_Materials[i - firstSubMesh].TryGet(out var m_Material))
                    {
                        mat = m_Material;
                    }
                }
                ImportedMaterial iMat = ConvertMaterial(mat);
            MeshList.Add(iMesh);
        }

        private static Mesh GetMesh(Renderer meshR)
        private void ConvertTexture2D(Texture2D m_Texture2D, string name)
        {
            var iTex = ImportedHelpers.FindTexture(name, TextureList);
            if (iTex != null)
            {
                return;
            }

            var stream = m_Texture2D.ConvertToStream(options.imageFormat, true);
            if (stream != null)
            {
                using (stream)
                {
                    iTex = new ImportedTexture(stream, name);
                    TextureList.Add(iTex);
                }
            }
        }
"""

_UPSTREAM_CONVERT_MATERIAL_BODY = """
        private ImportedMaterial ConvertMaterial(Material mat)
        {
                //default values
                iMat.Diffuse = new Color(0.8f, 0.8f, 0.8f, 1);
                iMat.Ambient = new Color(0.2f, 0.2f, 0.2f, 1);
                iMat.Emissive = new Color(0, 0, 0, 1);
                iMat.Specular = new Color(0.2f, 0.2f, 0.2f, 1);
                iMat.Reflection = new Color(0, 0, 0, 1);
                iMat.Shininess = 20f;
                iMat.Transparency = 0f;
                foreach (var col in mat.m_SavedProperties.m_Colors)
                {
                    switch (col.Key)
                    {
                        case "_Color":
                            iMat.Diffuse = col.Value;
                            break;
                        case "_SColor":
                            iMat.Ambient = col.Value;
                            break;
                        case "_EmissionColor":
                            iMat.Emissive = col.Value;
                            break;
                        case "_SpecularColor":
                            iMat.Specular = col.Value;
                            break;
                    }
                }
                foreach (var flt in mat.m_SavedProperties.m_Floats)
                {
                    switch (flt.Key)
                    {
                        case "_Shininess":
                            iMat.Shininess = flt.Value;
                            break;
                        case "_Transparency":
                            iMat.Transparency = flt.Value;
                            break;
                    }
                }
                //textures
                iMat.Textures = new List<ImportedMaterialTexture>();
                foreach (var texEnv in mat.m_SavedProperties.m_TexEnvs)
                {
                    if (!texEnv.Value.m_Texture.TryGet<Texture2D>(out var m_Texture2D)) //TODO other Texture
                    {
                        continue;
                    }

                    var texture = new ImportedMaterialTexture();
                    iMat.Textures.Add(texture);

                    int dest = -1;
                    if (options.texs.TryGetValue(texEnv.Key, out var target))
                        dest = target;
                    else if (texEnv.Key == "_MainTex")
                        dest = 0;
                    else if (texEnv.Key == "_BumpMap")
                        dest = 3;
                    else if (texEnv.Key.Contains("Specular"))
                        dest = 2;
                    else if (texEnv.Key.Contains("Normal"))
                        dest = 1;

                    texture.Dest = dest;
                }
        }
"""

_V100_CONVERT_MATERIAL_BODY = """
        private ImportedMaterial ConvertMaterial(Material mat)
        {
                //default values
                iMat.Diffuse = new Color(1.0f, 1.0f, 1.0f, 1);
                iMat.Ambient = new Color(0.2f, 0.2f, 0.2f, 1);
                iMat.Emissive = new Color(0, 0, 0, 1);
                iMat.Specular = new Color(0.2f, 0.2f, 0.2f, 1);
                iMat.Reflection = new Color(0, 0, 0, 1);
                iMat.Shininess = 20f;
                iMat.Transparency = 0f;
                bool diffuseOnly = global::System.Environment.GetEnvironmentVariable("AS_DIFFUSE_ONLY") == "1";
                bool hasEmissionTex = false;
                foreach (var kv in mat.m_SavedProperties.m_TexEnvs)
                {
                    if ((kv.Key == "_EmissionMap" || kv.Key == "_EmissiveTex" || kv.Key == "_EmissionTex" || kv.Key == "_SecondaryEmissionTex")
                        && kv.Value.m_Texture.TryGet<Texture2D>(out _))
                    {
                        hasEmissionTex = true;
                        break;
                    }
                }
                bool hasBaseColorProp = false;
                bool hasShallowColor = false;
                bool hasDeepColor = false;
                Color shallowColor = default;
                Color deepColor = default;
                foreach (var col in mat.m_SavedProperties.m_Colors)
                {
                    switch (col.Key)
                    {
                        case "_BaseColor":
                            iMat.Diffuse = col.Value;
                            hasBaseColorProp = true;
                            break;
                        case "_Color":
                            if (!hasBaseColorProp)
                                iMat.Diffuse = col.Value;
                            break;
                        case "_ShallowColor":
                            shallowColor = col.Value;
                            hasShallowColor = true;
                            break;
                        case "_DeepColor":
                            deepColor = col.Value;
                            hasDeepColor = true;
                            break;
                        case "_SColor":
                            iMat.Ambient = col.Value;
                            break;
                        case "_EmissionColor":
                            if (!diffuseOnly && hasEmissionTex)
                                iMat.Emissive = col.Value;
                            break;
                        case "_SpecularColor":
                            iMat.Specular = col.Value;
                            break;
                    }
                }
                foreach (var flt in mat.m_SavedProperties.m_Floats)
                {
                    switch (flt.Key)
                    {
                        case "_Shininess":
                            iMat.Shininess = flt.Value;
                            break;
                        case "_Transparency":
                            iMat.Transparency = flt.Value;
                            break;
                    }
                }
                //textures
                iMat.Textures = new List<ImportedMaterialTexture>();
                bool hasColorIdMap = false;
                foreach (var kv in mat.m_SavedProperties.m_TexEnvs)
                {
                    if (kv.Key == "_ColorIDMap" && kv.Value.m_Texture.TryGet<Texture2D>(out _))
                    {
                        hasColorIdMap = true;
                        break;
                    }
                }
                bool hasBaseMap = false;
                bool hasStdDiffuse = false;
                foreach (var kv in mat.m_SavedProperties.m_TexEnvs)
                {
                    if (!kv.Value.m_Texture.TryGet<Texture2D>(out var candTex))
                        continue;
                    bool badNonDiff = hasColorIdMap
                        && (candTex.m_Name.EndsWith("_N", global::System.StringComparison.OrdinalIgnoreCase)
                            || candTex.m_Name.EndsWith("_M", global::System.StringComparison.OrdinalIgnoreCase));
                    if (kv.Key == "_BaseMap" || kv.Key == "_BaseColorMap")
                    {
                        if (!badNonDiff)
                        {
                            hasBaseMap = true;
                            hasStdDiffuse = true;
                        }
                    }
                    else if (kv.Key == "_MainTex" || kv.Key == "_MainTex0" || kv.Key == "_Diffuse" || kv.Key == "_Albedo")
                    {
                        if (!badNonDiff)
                            hasStdDiffuse = true;
                    }
                }
                if (!hasStdDiffuse && !hasColorIdMap)
                {
                    if (hasShallowColor && hasDeepColor)
                    {
                        iMat.Diffuse = new Color(
                            shallowColor.R * 0.65f + deepColor.R * 0.35f,
                            shallowColor.G * 0.65f + deepColor.G * 0.35f,
                            shallowColor.B * 0.65f + deepColor.B * 0.35f,
                            0.78f);
                        iMat.Transparency = 0.22f;
                    }
                    else if (hasShallowColor)
                    {
                        iMat.Diffuse = new Color(shallowColor.R, shallowColor.G, shallowColor.B, 0.78f);
                        iMat.Transparency = 0.22f;
                    }
                    else if (!string.IsNullOrEmpty(mat.m_Name) && mat.m_Name.IndexOf("_Water_", global::System.StringComparison.OrdinalIgnoreCase) >= 0)
                    {
                        iMat.Diffuse = new Color(0.14f, 0.42f, 0.56f, 0.78f);
                        iMat.Transparency = 0.22f;
                    }
                }
                foreach (var texEnv in mat.m_SavedProperties.m_TexEnvs)
                {
                    if (!texEnv.Value.m_Texture.TryGet<Texture2D>(out var m_Texture2D)) //TODO other Texture
                    {
                        continue;
                    }

                    int dest = -1;
                    bool isBadNonDiff = hasColorIdMap
                        && (texEnv.Key == "_BaseMap" || texEnv.Key == "_BaseColorMap" || texEnv.Key == "_MainTex")
                        && (m_Texture2D.m_Name.EndsWith("_N", global::System.StringComparison.OrdinalIgnoreCase)
                            || m_Texture2D.m_Name.EndsWith("_M", global::System.StringComparison.OrdinalIgnoreCase));
                    if (isBadNonDiff || (hasBaseMap && texEnv.Key == "_MainTex"))
                        dest = -1;
                    else if (options.texs.TryGetValue(texEnv.Key, out var target))
                        dest = target;
                    else if (texEnv.Key == "_MainTex")
                        dest = 0;
                    else if (!hasStdDiffuse && (texEnv.Key == "_RoomTex" || texEnv.Key == "_BlindsTex" || texEnv.Key == "_ColorIDMap" || (m_Texture2D.m_Name.EndsWith("_D", global::System.StringComparison.OrdinalIgnoreCase) && !texEnv.Key.Contains("Detail") && !texEnv.Key.Contains("Emission") && !texEnv.Key.Contains("Normal") && !texEnv.Key.Contains("Bump"))))
                        dest = 0;
                    else if (texEnv.Key == "_BumpMap")
                        dest = 3;
                    else if (texEnv.Key.Contains("Specular"))
                        dest = 2;
                    else if (texEnv.Key.Contains("Normal"))
                        dest = 1;

                    if (diffuseOnly && dest != 0)
                        continue;

                    var texture = new ImportedMaterialTexture();
                    iMat.Textures.Add(texture);
                    texture.Dest = dest;
                }
        }
"""


class TestMapMaterialFixes(unittest.TestCase):
    def _run_patch(self, mc_content: str):
        with tempfile.TemporaryDirectory() as td:
            studio_dir = Path(td)
            mc_path = studio_dir / "AnimeStudio.Utility" / "ModelConverter.cs"
            mc_path.parent.mkdir(parents=True, exist_ok=True)
            mc_path.write_text(mc_content, encoding="utf-8")
            logs1: list[str] = []
            changed1 = tools._patch_animestudio_cli(studio_dir, log_cb=logs1.append)
            patched = mc_path.read_text(encoding="utf-8")
            logs2: list[str] = []
            changed2 = tools._patch_animestudio_cli(studio_dir, log_cb=logs2.append)
            return changed1, logs1, patched, changed2, logs2

    def test_patch_model_converter_from_upstream_clean_and_idempotent(self):
        changed1, logs1, patched, changed2, logs2 = self._run_patch(
            _UPSTREAM_MODEL_CONVERTER_OTHER_SECTIONS + _UPSTREAM_CONVERT_MATERIAL_BODY + "\n    }\n}\n"
        )
        self.assertTrue(changed1)
        self.assertFalse(changed2)
        self.assertEqual([m for m in logs1 if "[WARN]" in m], [])
        self.assertEqual([m for m in logs2 if "[WARN]" in m], [])
        for tok in ("bestDiffKey", "isAlphaClip", "isAlphaBlend", "emName", "_AlphaClip", "_EmissionIntensity"):
            self.assertIn(tok, patched)

    def test_patch_model_converter_from_v100_upgrade_clean_and_idempotent(self):
        changed1, logs1, patched, changed2, logs2 = self._run_patch(
            _UPSTREAM_MODEL_CONVERTER_OTHER_SECTIONS + _V100_CONVERT_MATERIAL_BODY + "\n    }\n}\n"
        )
        self.assertTrue(changed1)
        self.assertFalse(changed2)
        self.assertEqual([m for m in logs1 if "[WARN]" in m], [])
        self.assertEqual([m for m in logs2 if "[WARN]" in m], [])
        for tok in ("bestDiffKey", "isAlphaClip", "isAlphaBlend", "emName", "emittedDiffuse"):
            self.assertIn(tok, patched)

    def test_viewer3d_load_game_materials_untextured_glass_alpha_and_blend(self):
        with tempfile.TemporaryDirectory() as td:
            mat_dir = Path(td) / "Materials"
            mat_dir.mkdir(parents=True)
            (mat_dir / "Glass.json").write_text(
                json.dumps({
                    "m_Shader": {"Name": "miHoYo/Scene/TransparentLit_V2"},
                    "m_SavedProperties": {
                        "m_Colors": {"_BaseColor": {"r": 0.514, "g": 0.683, "b": 1.0, "a": 0.0}},
                        "m_Floats": {"_AlphaClip": 1.0, "_Cutoff": 0.5, "_Blend": 0.0},
                        "m_TexEnvs": {},
                    },
                }),
                encoding="utf-8",
            )
            gm = indexer.load_game_materials(Path(td))
            self.assertIn("glass", gm)
            glass = gm["glass"]
            self.assertFalse(glass["alpha_clip"])
            self.assertTrue(glass["blend"])
            self.assertAlmostEqual(glass["color"][3], 0.32, places=3)

    def test_blender_convert_lit_interior_specialspec_and_glass_alpha_rules(self):
        bc_path = Path(__file__).resolve().parent.parent / "openzenless" / "blender_convert.py"
        src = bc_path.read_text(encoding="utf-8")
        # Ensure valid Python syntax
        ast.parse(src, filename=str(bc_path))

        # 1. Material JSON scan extracts metallic/smoothness/has_metallic_map/blinds_tex
        for tok in (
            "'metallic': _metallic",
            "'smoothness': _smoothness",
            "'has_metallic_map': _has_metal_map",
            "'blinds_tex': _blinds_tex",
            "_make_lit_interior_img",
            "_make_glass_alpha_img",
        ):
            self.assertIn(tok, src)

        # 2. Lit_SpecialSpec / untextured metallic / Lit_Interior PBR branches
        self.assertIn("if 'lit_specialspec' in _sh_m:", src)
        self.assertIn("not _gm.get('has_metallic_map')", src)
        self.assertIn("min(0.95, float(_gm['metallic']))", src)
        self.assertIn("'lit_interior' in _sh_m", src)
        self.assertIn("_rough = 0.18", src)

        # 3. TransparentLit_V2 zero-alpha glass repair updates both Alpha & Base Color nodes
        self.assertIn("if _mean_a < 0.02 and _src_img is not None", src)
        self.assertIn("_bnode.image = _g_img", src)

    @unittest.skipIf(viewer3d is None, "viewer3d dependencies not installed")
    def test_viewer3d_loads_metallic_and_roughness_with_safe_default(self):
        # Build a minimal valid GLB with 1 triangle shared across 3 primitives/materials
        pos_bytes = struct.pack("<9f", 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0)
        nrm_bytes = struct.pack("<9f", 0.0, 0.0, 1.0, 0.0, 0.0, 1.0, 0.0, 0.0, 1.0)
        idx_bytes = struct.pack("<3H", 0, 1, 2) + b"\x00\x00"  # pad to 4 bytes
        bin_blob = pos_bytes + nrm_bytes + idx_bytes

        materials = [
            {
                "name": "Roscaelifer_Prop_Statue_03_01",
                "pbrMetallicRoughness": {
                    "baseColorFactor": [1.0, 1.0, 1.0, 1.0],
                    "metallicFactor": 0.9,
                    "roughnessFactor": 0.22,
                },
            },
            {
                "name": "Standard_Matte_Wall",
                "pbrMetallicRoughness": {
                    "baseColorFactor": [0.8, 0.8, 0.8, 1.0],
                },
            },
            {
                "name": "SkyScraper_Prop_Statue_06_02",
                "pbrMetallicRoughness": {
                    "baseColorFactor": [0.143, 0.189, 0.453, 1.0],
                    "metallicFactor": 0.879,
                    "roughnessFactor": 0.242,
                },
            },
        ]
        gltf_dict = {
            "asset": {"version": "2.0"},
            "scene": 0,
            "scenes": [{"nodes": [0]}],
            "nodes": [{"name": "TestNode", "mesh": 0}],
            "meshes": [{
                "name": "TestMesh",
                "primitives": [
                    {"attributes": {"POSITION": 0, "NORMAL": 1}, "indices": 2, "material": mi}
                    for mi in range(len(materials))
                ],
            }],
            "materials": materials,
            "buffers": [{"byteLength": len(bin_blob)}],
            "bufferViews": [
                {"buffer": 0, "byteOffset": 0, "byteLength": len(pos_bytes)},
                {"buffer": 0, "byteOffset": len(pos_bytes), "byteLength": len(nrm_bytes)},
                {"buffer": 0, "byteOffset": len(pos_bytes) + len(nrm_bytes), "byteLength": 6},
            ],
            "accessors": [
                {"bufferView": 0, "componentType": 5126, "count": 3, "type": "VEC3", "min": [0, 0, 0], "max": [1, 1, 0]},
                {"bufferView": 1, "componentType": 5126, "count": 3, "type": "VEC3"},
                {"bufferView": 2, "componentType": 5123, "count": 3, "type": "SCALAR"},
            ],
        }
        jbytes = json.dumps(gltf_dict, separators=(",", ":")).encode("utf-8")
        while len(jbytes) % 4:
            jbytes += b" "
        total_len = 12 + 8 + len(jbytes) + 8 + len(bin_blob)
        glb = (
            struct.pack("<III", 0x46546C67, 2, total_len)
            + struct.pack("<II", len(jbytes), 0x4E4F534A)
            + jbytes
            + struct.pack("<II", len(bin_blob), 0x004E4942)
            + bin_blob
        )

        with tempfile.TemporaryDirectory() as td:
            glb_path = Path(td) / "test.glb"
            glb_path.write_bytes(glb)
            sc = viewer3d.load_glb_scene(glb_path)
            self.assertEqual(len(sc.submeshes), 3)

            sm_chrome, sm_matte, sm_statue06 = sc.submeshes
            self.assertAlmostEqual(sm_chrome.metallic, 0.9, places=4)
            self.assertAlmostEqual(sm_chrome.roughness, 0.22, places=4)

            # Omitted metallicFactor must default safely to 0.0 (not glTF's 1.0)
            self.assertAlmostEqual(sm_matte.metallic, 0.0, places=4)
            self.assertAlmostEqual(sm_matte.roughness, 0.92, places=4)

            self.assertAlmostEqual(sm_statue06.metallic, 0.879, places=3)
            self.assertAlmostEqual(sm_statue06.roughness, 0.242, places=3)
            self.assertAlmostEqual(sm_statue06.color[2], 0.453, places=3)

        # Verify shader contains metallic reflection uniforms
        self.assertIn("uniform float u_metallic;", viewer3d._TOON_FRAG)
        self.assertIn("uniform float u_roughness;", viewer3d._TOON_FRAG)


if __name__ == "__main__":
    unittest.main()
