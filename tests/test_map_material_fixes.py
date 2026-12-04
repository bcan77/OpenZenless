"""Offline tests for v1.0.5 map material, transparency, emission & diffuse-priority fixes."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from openzenless import tools, viewer3d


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
            gm = viewer3d._load_game_materials(Path(td))
            self.assertIn("glass", gm)
            glass = gm["glass"]
            self.assertFalse(glass["alpha_clip"])
            self.assertTrue(glass["blend"])
            self.assertAlmostEqual(glass["color"][3], 0.32, places=3)


if __name__ == "__main__":
    unittest.main()
