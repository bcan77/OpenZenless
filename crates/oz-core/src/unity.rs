//! Pure-Rust Unity `SerializedFile` (`CAB-*`) parser, ZZZ class readers, and workspace resolver.

use std::collections::HashMap;
use std::fs;
use std::path::PathBuf;

use rayon::prelude::*;

use crate::mhy::{parse_blk_bundles, MhyBundle};
use crate::{OzError, Result};

/// Minimal Unity `PPtr<T>` reference across or within `SerializedFile`s.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub struct PPtr {
    pub file_id: i32,
    pub path_id: i64,
}

impl PPtr {
    #[inline]
    pub fn is_null(self) -> bool {
        self.path_id == 0
    }
}

/// Unity external `.resS` / `.resource` stream slice pointer.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct StreamingInfo {
    pub offset: u64,
    pub size: u32,
    pub path: String,
}

/// Parsed `SerializedType` metadata entry including its 128-bit `m_OldTypeHash`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SerializedType {
    pub class_id: i32,
    pub is_stripped: bool,
    pub script_type_index: i16,
    pub script_id: [u8; 16],
    pub old_type_hash: [u8; 16],
}

impl SerializedType {
    pub fn old_type_hash_hex(&self) -> String {
        let mut out = String::with_capacity(32);
        for b in self.old_type_hash {
            out.push_str(&format!("{b:02X}"));
        }
        out
    }
}

/// External `SerializedFile` dependency descriptor (`m_Externals`).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct FileIdentifier {
    pub guid: [u8; 16],
    pub kind: i32,
    pub path_name: String,
    pub file_name: String,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct UnityObjectInfo {
    pub path_id: i64,
    pub byte_start: u64,
    pub byte_size: u32,
    pub type_id: i32,
    pub class_id: i32,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct UnityTextAsset {
    pub path_id: i64,
    pub name: String,
    pub data: Vec<u8>,
}

#[derive(Debug, Clone)]
pub struct SerializedFile {
    pub version: u32,
    pub unity_version: String,
    pub version_tuple: [u32; 4],
    pub target_platform: i32,
    pub little_endian: bool,
    pub data_offset: u64,
    pub types: Vec<SerializedType>,
    pub class_ids: Vec<i32>,
    pub objects: Vec<UnityObjectInfo>,
    pub externals: Vec<FileIdentifier>,
    object_lookup: HashMap<i64, usize>,
}

/// Endian-aware cursor for decoding Unity objects and `SerializedFile` headers.
pub struct BinReader<'a> {
    buf: &'a [u8],
    pub pos: usize,
    pub little_endian: bool,
    align_origin: usize,
}

impl<'a> BinReader<'a> {
    pub fn new(buf: &'a [u8], little_endian: bool) -> Self {
        Self {
            buf,
            pos: 0,
            little_endian,
            align_origin: 0,
        }
    }

    pub fn with_align_origin(buf: &'a [u8], little_endian: bool, align_origin: usize) -> Self {
        Self {
            buf,
            pos: 0,
            little_endian,
            align_origin: align_origin & 3,
        }
    }

    #[inline]
    pub fn len(&self) -> usize {
        self.buf.len()
    }

    #[inline]
    pub fn is_empty(&self) -> bool {
        self.buf.is_empty()
    }

    #[inline]
    pub fn remaining(&self) -> usize {
        self.buf.len().saturating_sub(self.pos)
    }

    pub fn align4(&mut self) {
        let abs = self.pos + self.align_origin;
        let aligned = (abs + 3) & !3;
        let next = aligned.saturating_sub(self.align_origin);
        self.pos = next.min(self.buf.len());
    }

    pub fn skip(&mut self, n: usize) -> Result<()> {
        let end = self
            .pos
            .checked_add(n)
            .ok_or_else(|| OzError::InvalidFormat("Unity stream offset overflow".into()))?;
        if end > self.buf.len() {
            return Err(OzError::InvalidFormat(format!(
                "Unexpected EOF at {} (need {n} bytes, len {})",
                self.pos,
                self.buf.len()
            )));
        }
        self.pos = end;
        Ok(())
    }

    pub fn read_bytes(&mut self, n: usize) -> Result<&'a [u8]> {
        let end = self
            .pos
            .checked_add(n)
            .ok_or_else(|| OzError::InvalidFormat("Unity read_bytes overflow".into()))?;
        if end > self.buf.len() {
            return Err(OzError::InvalidFormat(format!(
                "Unexpected EOF reading {n} bytes at {} (len {})",
                self.pos,
                self.buf.len()
            )));
        }
        let s = &self.buf[self.pos..end];
        self.pos = end;
        Ok(s)
    }

    pub fn read_u8(&mut self) -> Result<u8> {
        if self.pos >= self.buf.len() {
            return Err(OzError::InvalidFormat("EOF reading u8".into()));
        }
        let v = self.buf[self.pos];
        self.pos += 1;
        Ok(v)
    }

    pub fn read_bool(&mut self) -> Result<bool> {
        Ok(self.read_u8()? != 0)
    }

    pub fn read_u16(&mut self) -> Result<u16> {
        let s = self.read_bytes(2)?;
        let b: [u8; 2] = s.try_into().unwrap();
        Ok(if self.little_endian {
            u16::from_le_bytes(b)
        } else {
            u16::from_be_bytes(b)
        })
    }

    pub fn read_i16(&mut self) -> Result<i16> {
        Ok(self.read_u16()? as i16)
    }

    pub fn read_u32(&mut self) -> Result<u32> {
        let s = self.read_bytes(4)?;
        let b: [u8; 4] = s.try_into().unwrap();
        Ok(if self.little_endian {
            u32::from_le_bytes(b)
        } else {
            u32::from_be_bytes(b)
        })
    }

    pub fn read_i32(&mut self) -> Result<i32> {
        Ok(self.read_u32()? as i32)
    }

    pub fn read_u64(&mut self) -> Result<u64> {
        let s = self.read_bytes(8)?;
        let b: [u8; 8] = s.try_into().unwrap();
        Ok(if self.little_endian {
            u64::from_le_bytes(b)
        } else {
            u64::from_be_bytes(b)
        })
    }

    pub fn read_i64(&mut self) -> Result<i64> {
        Ok(self.read_u64()? as i64)
    }

    pub fn read_f32(&mut self) -> Result<f32> {
        Ok(f32::from_bits(self.read_u32()?))
    }

    pub fn read_vec2(&mut self) -> Result<[f32; 2]> {
        Ok([self.read_f32()?, self.read_f32()?])
    }

    pub fn read_vec3(&mut self) -> Result<[f32; 3]> {
        Ok([self.read_f32()?, self.read_f32()?, self.read_f32()?])
    }

    pub fn read_vec4(&mut self) -> Result<[f32; 4]> {
        Ok([
            self.read_f32()?,
            self.read_f32()?,
            self.read_f32()?,
            self.read_f32()?,
        ])
    }

    pub fn read_mat4(&mut self) -> Result<[f32; 16]> {
        let mut m = [0.0f32; 16];
        for slot in &mut m {
            *slot = self.read_f32()?;
        }
        Ok(m)
    }

    pub fn read_cstr(&mut self) -> Result<String> {
        let start = self.pos;
        let Some(rel_end) = self.buf[start..].iter().position(|&b| b == 0) else {
            return Err(OzError::InvalidFormat(
                "Unterminated C string in SerializedFile".into(),
            ));
        };
        let end = start + rel_end;
        self.pos = end + 1;
        Ok(String::from_utf8_lossy(&self.buf[start..end]).into_owned())
    }

    pub fn read_aligned_string(&mut self) -> Result<String> {
        let raw_len = self.read_i32()?;
        let out = if raw_len > 0 && (raw_len as usize) <= self.remaining() {
            let bytes = self.read_bytes(raw_len as usize)?;
            String::from_utf8_lossy(bytes).into_owned()
        } else {
            String::new()
        };
        self.align4();
        Ok(out)
    }

    pub fn read_u8_array(&mut self) -> Result<Vec<u8>> {
        let len = self.read_i32()?;
        if len <= 0 {
            return Ok(Vec::new());
        }
        Ok(self.read_bytes(len as usize)?.to_vec())
    }

    pub fn read_i16_array(&mut self) -> Result<Vec<i16>> {
        let len = self.read_i32()?;
        if len <= 0 {
            return Ok(Vec::new());
        }
        let n = len as usize;
        if n.saturating_mul(2) > self.remaining() {
            return Err(OzError::InvalidFormat("i16 array exceeds slice".into()));
        }
        let mut out = Vec::with_capacity(n);
        for _ in 0..n {
            out.push(self.read_i16()?);
        }
        Ok(out)
    }

    pub fn read_i32_array(&mut self) -> Result<Vec<i32>> {
        let len = self.read_i32()?;
        if len <= 0 {
            return Ok(Vec::new());
        }
        let n = len as usize;
        if n.saturating_mul(4) > self.remaining() {
            return Err(OzError::InvalidFormat("i32 array exceeds slice".into()));
        }
        let mut out = Vec::with_capacity(n);
        for _ in 0..n {
            out.push(self.read_i32()?);
        }
        Ok(out)
    }

    pub fn read_u32_array(&mut self) -> Result<Vec<u32>> {
        let len = self.read_i32()?;
        if len <= 0 {
            return Ok(Vec::new());
        }
        let n = len as usize;
        if n.saturating_mul(4) > self.remaining() {
            return Err(OzError::InvalidFormat("u32 array exceeds slice".into()));
        }
        let mut out = Vec::with_capacity(n);
        for _ in 0..n {
            out.push(self.read_u32()?);
        }
        Ok(out)
    }

    pub fn read_f32_array(&mut self) -> Result<Vec<f32>> {
        let len = self.read_i32()?;
        if len <= 0 {
            return Ok(Vec::new());
        }
        let n = len as usize;
        if n.saturating_mul(4) > self.remaining() {
            return Err(OzError::InvalidFormat("f32 array exceeds slice".into()));
        }
        let mut out = Vec::with_capacity(n);
        for _ in 0..n {
            out.push(self.read_f32()?);
        }
        Ok(out)
    }

    pub fn read_string_array(&mut self) -> Result<Vec<String>> {
        let len = self.read_i32()?;
        if len <= 0 {
            return Ok(Vec::new());
        }
        let n = len as usize;
        if n.saturating_mul(4) > self.remaining() {
            return Err(OzError::InvalidFormat("string array exceeds slice".into()));
        }
        let mut out = Vec::with_capacity(n);
        for _ in 0..n {
            out.push(self.read_aligned_string()?);
        }
        Ok(out)
    }

    pub fn read_pptr(&mut self, sf_version: u32) -> Result<PPtr> {
        let file_id = self.read_i32()?;
        let path_id = if sf_version < 14 {
            i64::from(self.read_i32()?)
        } else {
            self.read_i64()?
        };
        Ok(PPtr { file_id, path_id })
    }

    pub fn read_streaming_info(&mut self, unity_ver: [u32; 4]) -> Result<StreamingInfo> {
        let offset = if unity_ver[0] >= 2020 {
            self.read_u64()?
        } else {
            u64::from(self.read_u32()?)
        };
        let size = self.read_u32()?;
        let path = self.read_aligned_string()?;
        Ok(StreamingInfo { offset, size, path })
    }
}

/// Skip Unity `Object` + `EditorExtension` base fields when `target_platform == -2` (`NoTarget`).
pub fn read_object_header(r: &mut BinReader<'_>, sf: &SerializedFile) -> Result<()> {
    if sf.target_platform == -2 {
        let _hide_flags = r.read_u32()?;
        let _prefab_parent = r.read_pptr(sf.version)?;
        let _prefab_internal = r.read_pptr(sf.version)?;
    }
    Ok(())
}

/// Skip `Object` + `EditorExtension` base fields and read `NamedObject.m_Name`.
pub fn read_named_object_header(r: &mut BinReader<'_>, sf: &SerializedFile) -> Result<String> {
    read_object_header(r, sf)?;
    r.read_aligned_string()
}

pub fn cab_basename_lower(path: &str) -> String {
    path.rsplit(['/', '\\'])
        .find(|s| !s.is_empty())
        .unwrap_or(path)
        .to_ascii_lowercase()
}

pub fn parse_unity_version_tuple(version_str: &str) -> [u32; 4] {
    let mut parts = [0u32; 4];
    let mut idx = 0usize;
    let mut cur = String::new();
    for ch in version_str.chars() {
        if ch.is_ascii_digit() {
            cur.push(ch);
        } else if !cur.is_empty() {
            if idx < 4 {
                parts[idx] = cur.parse::<u32>().unwrap_or(0);
                idx += 1;
            }
            cur.clear();
        }
    }
    if !cur.is_empty() && idx < 4 {
        parts[idx] = cur.parse::<u32>().unwrap_or(0);
    }
    if parts[0] == 0 {
        [2019, 4, 40, 1]
    } else {
        parts
    }
}

fn skip_type_tree_nodes(cur: &mut BinReader<'_>, version: u32) -> Result<()> {
    let _type_name = cur.read_cstr()?;
    let _field_name = cur.read_cstr()?;
    let _byte_size = cur.read_i32()?;
    if version == 2 {
        let _var_count = cur.read_i32()?;
    }
    if version != 3 {
        let _index = cur.read_i32()?;
    }
    let _type_flags = cur.read_i32()?;
    let _tree_ver = cur.read_i32()?;
    if version != 3 {
        let _meta_flag = cur.read_i32()?;
    }
    let children_count = cur.read_i32()?;
    if children_count < 0 {
        return Err(OzError::InvalidFormat(
            "Negative TypeTree child count".into(),
        ));
    }
    for _ in 0..children_count {
        skip_type_tree_nodes(cur, version)?;
    }
    Ok(())
}

fn read_serialized_type(
    cur: &mut BinReader<'_>,
    version: u32,
    enable_type_tree: bool,
    is_ref_type: bool,
) -> Result<SerializedType> {
    let class_id = cur.read_i32()?;
    let is_stripped = if version >= 16 {
        cur.read_bool()?
    } else {
        false
    };
    let script_type_index = if version >= 17 { cur.read_i16()? } else { -1 };
    let mut script_id = [0u8; 16];
    let mut old_type_hash = [0u8; 16];
    if version >= 13 {
        let has_script_id = if is_ref_type {
            script_type_index >= 0
        } else {
            (version < 16 && class_id < 0) || (version >= 16 && class_id == 114)
        };
        if has_script_id {
            script_id.copy_from_slice(cur.read_bytes(16)?);
        }
        old_type_hash.copy_from_slice(cur.read_bytes(16)?);
    }
    if enable_type_tree {
        if version >= 12 || version == 10 {
            let num_nodes = cur.read_i32()?;
            let str_buf_size = cur.read_i32()?;
            if num_nodes < 0 || str_buf_size < 0 {
                return Err(OzError::InvalidFormat("Negative TypeTreeBlob sizes".into()));
            }
            let node_stride = if version >= 19 { 32usize } else { 24usize };
            cur.skip((num_nodes as usize).saturating_mul(node_stride))?;
            cur.skip(str_buf_size as usize)?;
        } else {
            skip_type_tree_nodes(cur, version)?;
        }
        if version >= 21 {
            if is_ref_type {
                let _ = cur.read_cstr()?;
                let _ = cur.read_cstr()?;
                let _ = cur.read_cstr()?;
            } else {
                let dep_cnt = cur.read_i32()?;
                if dep_cnt < 0 {
                    return Err(OzError::InvalidFormat(
                        "Negative type dependency count".into(),
                    ));
                }
                cur.skip((dep_cnt as usize).saturating_mul(4))?;
            }
        }
    }
    Ok(SerializedType {
        class_id,
        is_stripped,
        script_type_index,
        script_id,
        old_type_hash,
    })
}

/// Map Unity ClassID integers to human-readable class names.
pub fn class_id_name(class_id: i32) -> &'static str {
    match class_id {
        1 => "GameObject",
        4 => "Transform",
        21 => "Material",
        23 => "MeshRenderer",
        28 => "Texture2D",
        33 => "MeshFilter",
        43 => "Mesh",
        48 => "Shader",
        49 => "TextAsset",
        74 => "AnimationClip",
        83 => "AudioClip",
        90 => "Avatar",
        91 => "AnimatorController",
        95 => "Animator",
        114 => "MonoBehaviour",
        115 => "MonoScript",
        137 => "SkinnedMeshRenderer",
        142 => "AssetBundle",
        213 => "Sprite",
        _ => "Object",
    }
}

/// Reverse map from ClassID string name (case-insensitive) to integer ClassID.
pub fn class_id_from_name(name: &str) -> Option<i32> {
    match name.trim().to_ascii_lowercase().as_str() {
        "gameobject" => Some(1),
        "transform" => Some(4),
        "material" => Some(21),
        "meshrenderer" => Some(23),
        "texture2d" => Some(28),
        "meshfilter" => Some(33),
        "mesh" => Some(43),
        "shader" => Some(48),
        "textasset" => Some(49),
        "animationclip" => Some(74),
        "audioclip" => Some(83),
        "avatar" => Some(90),
        "animatorcontroller" => Some(91),
        "animator" => Some(95),
        "monobehaviour" => Some(114),
        "monoscript" => Some(115),
        "skinnedmeshrenderer" => Some(137),
        "assetbundle" => Some(142),
        "sprite" => Some(213),
        _ => None,
    }
}

impl SerializedFile {
    /// Parse a decompressed Unity `SerializedFile` (`CAB-*`) table of contents.
    pub fn parse(raw: &[u8]) -> Result<Self> {
        let mut cur = BinReader::new(raw, false); // Header is big-endian
        let mut metadata_size = cur.read_u32()?;
        let mut file_size = u64::from(cur.read_u32()?);
        let version = cur.read_u32()?;
        let mut data_offset = u64::from(cur.read_u32()?);

        let file_endianess = if version >= 9 {
            let e = cur.read_u8()?;
            cur.skip(3)?;
            e
        } else {
            if (metadata_size as u64) > file_size || file_size > raw.len() as u64 {
                return Err(OzError::InvalidFormat(
                    "Invalid legacy SerializedFile header".into(),
                ));
            }
            cur.pos = (file_size - u64::from(metadata_size)) as usize;
            cur.read_u8()?
        };

        if version >= 22 {
            metadata_size = cur.read_u32()?;
            let fs_i = cur.read_i64()?;
            let do_i = cur.read_i64()?;
            let _unknown = cur.read_i64()?;
            if fs_i < 0 || do_i < 0 {
                return Err(OzError::InvalidFormat("Negative v22 header offsets".into()));
            }
            file_size = fs_i as u64;
            data_offset = do_i as u64;
        }
        let _ = (metadata_size, file_size);

        let little_endian = file_endianess == 0;
        cur.little_endian = little_endian;

        let unity_version = if version >= 7 {
            cur.read_cstr()?
        } else {
            "2.5.0f5".to_string()
        };
        let version_tuple = parse_unity_version_tuple(&unity_version);
        let target_platform = if version >= 8 { cur.read_i32()? } else { -1 };
        let enable_type_tree = if version >= 13 {
            cur.read_bool()?
        } else {
            true
        };

        let type_count = cur.read_i32()?;
        if type_count < 0 {
            return Err(OzError::InvalidFormat(
                "Negative SerializedFile type count".into(),
            ));
        }
        let mut types = Vec::with_capacity(type_count as usize);
        let mut class_ids = Vec::with_capacity(type_count as usize);
        for _ in 0..type_count {
            let st = read_serialized_type(&mut cur, version, enable_type_tree, false)?;
            class_ids.push(st.class_id);
            types.push(st);
        }

        let big_id_enabled = if (7..14).contains(&version) {
            cur.read_i32()?
        } else {
            0
        };

        let object_count = cur.read_i32()?;
        if object_count < 0 {
            return Err(OzError::InvalidFormat(
                "Negative SerializedFile object count".into(),
            ));
        }
        let mut objects = Vec::with_capacity(object_count as usize);
        let mut object_lookup = HashMap::with_capacity(object_count as usize);
        for i in 0..object_count as usize {
            let path_id = if big_id_enabled != 0 {
                cur.read_i64()?
            } else if version < 14 {
                i64::from(cur.read_i32()?)
            } else {
                cur.align4();
                cur.read_i64()?
            };

            let rel_start = if version >= 22 {
                let bs = cur.read_i64()?;
                if bs < 0 {
                    return Err(OzError::InvalidFormat("Negative object byteStart".into()));
                }
                bs as u64
            } else {
                u64::from(cur.read_u32()?)
            };
            let byte_start = data_offset.saturating_add(rel_start);
            let byte_size = cur.read_u32()?;
            let type_id = cur.read_i32()?;

            let class_id = if version < 16 {
                let _legacy_cls = cur.read_u16()?;
                type_id
            } else {
                class_ids.get(type_id as usize).copied().unwrap_or(type_id)
            };

            if version < 11 {
                let _is_destroyed = cur.read_u16()?;
            }
            if (11..17).contains(&version) {
                let _script_type_idx = cur.read_i16()?;
            }
            if version == 15 || version == 16 {
                let _stripped = cur.read_u8()?;
            }

            object_lookup.insert(path_id, i);
            objects.push(UnityObjectInfo {
                path_id,
                byte_start,
                byte_size,
                type_id,
                class_id,
            });
        }

        // Script types + externals (optional if truncated test fixtures omit trailer)
        let mut externals = Vec::new();
        if version >= 11 && cur.remaining() >= 4 {
            if let Ok(script_cnt) = cur.read_i32() {
                if script_cnt >= 0 {
                    for _ in 0..script_cnt {
                        let Ok(_) = cur.read_i32() else { break };
                        if version < 14 {
                            if cur.skip(4).is_err() {
                                break;
                            }
                        } else {
                            cur.align4();
                            if cur.skip(8).is_err() {
                                break;
                            }
                        }
                    }
                }
            }
        }
        if cur.remaining() >= 4 {
            if let Ok(ext_cnt) = cur.read_i32() {
                if (0..100_000).contains(&ext_cnt) {
                    externals.reserve(ext_cnt as usize);
                    for _ in 0..ext_cnt {
                        if version >= 6 && cur.read_cstr().is_err() {
                            break;
                        }
                        let mut guid = [0u8; 16];
                        let mut kind = 0;
                        if version >= 5 {
                            let Ok(g) = cur.read_bytes(16) else { break };
                            guid.copy_from_slice(g);
                            let Ok(k) = cur.read_i32() else { break };
                            kind = k;
                        }
                        let Ok(path_name) = cur.read_cstr() else {
                            break;
                        };
                        let file_name = cab_basename_lower(&path_name);
                        externals.push(FileIdentifier {
                            guid,
                            kind,
                            path_name,
                            file_name,
                        });
                    }
                }
            }
        }

        Ok(Self {
            version,
            unity_version,
            version_tuple,
            target_platform,
            little_endian,
            data_offset,
            types,
            class_ids,
            objects,
            externals,
            object_lookup,
        })
    }

    #[inline]
    pub fn object_by_path_id(&self, path_id: i64) -> Option<&UnityObjectInfo> {
        self.object_lookup
            .get(&path_id)
            .and_then(|&idx| self.objects.get(idx))
    }

    #[inline]
    pub fn object_slice<'a>(&self, raw: &'a [u8], obj: &UnityObjectInfo) -> Option<&'a [u8]> {
        let start = usize::try_from(obj.byte_start).ok()?;
        let end = start.checked_add(obj.byte_size as usize)?;
        raw.get(start..end)
    }

    pub fn object_reader<'a>(&self, raw: &'a [u8], obj: &UnityObjectInfo) -> Option<BinReader<'a>> {
        let slice = self.object_slice(raw, obj)?;
        Some(BinReader::new(slice, self.little_endian))
    }

    pub fn type_hash_matches(&self, obj: &UnityObjectInfo, hex_hashes: &[&str]) -> bool {
        let st = if self.version >= 16 {
            self.types.get(obj.type_id as usize)
        } else {
            self.types.iter().find(|t| t.class_id == obj.type_id)
        };
        let Some(t) = st else {
            return false;
        };
        let hx = t.old_type_hash_hex();
        hex_hashes
            .iter()
            .any(|&cand| cand.eq_ignore_ascii_case(&hx))
    }

    /// Best-effort read of a Unity object's `m_Name` field (`NamedObject`, `GameObject`, or `MonoBehaviour`).
    pub fn read_object_name(&self, raw: &[u8], obj: &UnityObjectInfo) -> Option<String> {
        let mut r = self.object_reader(raw, obj)?;
        read_object_header(&mut r, self).ok()?;
        match obj.class_id {
            21 | 28 | 43 | 48 | 49 | 74 | 83 | 90 | 91 | 115 | 142 | 213 => {
                let name = r.read_aligned_string().ok()?;
                (!name.is_empty()).then_some(name)
            }
            1 => {
                let comp_cnt = r.read_i32().ok()?;
                if !(0..65_536).contains(&comp_cnt) {
                    return None;
                }
                for _ in 0..comp_cnt {
                    if self.version < 14 && (self.version == 5 && self.target_platform == -2) {
                        let _ = r.read_i32().ok()?;
                    }
                    let _ = r.read_pptr(self.version).ok()?;
                }
                let _layer = r.read_i32().ok()?;
                let name = r.read_aligned_string().ok()?;
                (!name.is_empty()).then_some(name)
            }
            114 => {
                let _go = r.read_pptr(self.version).ok()?;
                let _enabled = r.read_bool().ok()?;
                r.align4();
                let _script = r.read_pptr(self.version).ok()?;
                let name = r.read_aligned_string().ok()?;
                (!name.is_empty()).then_some(name)
            }
            _ => None,
        }
    }

    /// Extract all `TextAsset` (`class_id == 49`) payloads from the backing `SerializedFile` bytes.
    pub fn extract_text_assets(&self, raw: &[u8]) -> Vec<UnityTextAsset> {
        let mut out = Vec::new();
        for obj in &self.objects {
            if obj.class_id != 49 {
                continue;
            }
            let Some(mut r) = self.object_reader(raw, obj) else {
                continue;
            };
            let Ok(name) = read_named_object_header(&mut r, self) else {
                continue;
            };
            let Ok(data) = r.read_u8_array() else {
                continue;
            };
            out.push(UnityTextAsset {
                path_id: obj.path_id,
                name,
                data,
            });
        }
        out
    }
}

/// Unity `AssetBundle` (`class_id == 142`) asset-path mapping table.
#[derive(Debug, Clone)]
pub struct UnityAssetBundle {
    pub name: String,
    pub container: Vec<(String, PPtr)>,
}

impl UnityAssetBundle {
    pub fn parse(sf: &SerializedFile, raw: &[u8], obj: &UnityObjectInfo) -> Result<Self> {
        let mut r = sf
            .object_reader(raw, obj)
            .ok_or_else(|| OzError::InvalidFormat("AssetBundle offset out of bounds".into()))?;
        let name = read_named_object_header(&mut r, sf)?;
        let preload_cnt = r.read_i32()?;
        for _ in 0..preload_cnt.max(0) {
            let _ = r.read_pptr(sf.version)?;
        }
        let cnt = r.read_i32()?;
        let mut container = Vec::with_capacity(cnt.max(0) as usize);
        for _ in 0..cnt.max(0) {
            let key = r.read_aligned_string()?;
            let _preload_index = r.read_i32()?;
            let _preload_size = r.read_i32()?;
            let asset = r.read_pptr(sf.version)?;
            container.push((key, asset));
        }
        Ok(Self { name, container })
    }
}

/// Unity `GameObject` (`class_id == 1`).
#[derive(Debug, Clone)]
pub struct UnityGameObject {
    pub name: String,
    pub layer: i32,
    pub is_active: bool,
    pub components: Vec<PPtr>,
}

impl UnityGameObject {
    pub fn parse(sf: &SerializedFile, raw: &[u8], obj: &UnityObjectInfo) -> Result<Self> {
        let mut r = sf
            .object_reader(raw, obj)
            .ok_or_else(|| OzError::InvalidFormat("GameObject offset out of bounds".into()))?;
        read_object_header(&mut r, sf)?;
        let comp_cnt = r.read_i32()?;
        if comp_cnt < 0 {
            return Err(OzError::InvalidFormat("Negative component count".into()));
        }
        let mut components = Vec::with_capacity(comp_cnt as usize);
        for _ in 0..comp_cnt {
            if sf.version_tuple[0] < 5 || (sf.version_tuple[0] == 5 && sf.version_tuple[1] < 5) {
                let _ = r.read_i32()?;
            }
            components.push(r.read_pptr(sf.version)?);
        }
        let layer = r.read_i32()?;
        let name = r.read_aligned_string()?;
        let is_active = if r.remaining() >= 3 {
            let _tag = r.read_u16()?;
            r.read_bool()?
        } else {
            true
        };
        Ok(Self {
            name,
            layer,
            is_active,
            components,
        })
    }
}

/// Unity `Transform` (`class_id == 4`).
#[derive(Debug, Clone)]
pub struct UnityTransform {
    pub game_object: PPtr,
    pub local_rotation: [f32; 4],
    pub local_position: [f32; 3],
    pub local_scale: [f32; 3],
    pub children: Vec<PPtr>,
    pub father: PPtr,
}

impl UnityTransform {
    pub fn parse(sf: &SerializedFile, raw: &[u8], obj: &UnityObjectInfo) -> Result<Self> {
        let mut r = sf
            .object_reader(raw, obj)
            .ok_or_else(|| OzError::InvalidFormat("Transform offset out of bounds".into()))?;
        read_object_header(&mut r, sf)?;
        let game_object = r.read_pptr(sf.version)?;
        let local_rotation = r.read_vec4()?;
        let local_position = r.read_vec3()?;
        let local_scale = r.read_vec3()?;
        let child_cnt = r.read_i32()?;
        if child_cnt < 0 {
            return Err(OzError::InvalidFormat(
                "Negative Transform child count".into(),
            ));
        }
        let mut children = Vec::with_capacity(child_cnt as usize);
        for _ in 0..child_cnt {
            children.push(r.read_pptr(sf.version)?);
        }
        let father = r.read_pptr(sf.version)?;
        Ok(Self {
            game_object,
            local_rotation,
            local_position,
            local_scale,
            children,
            father,
        })
    }
}

/// Unity `MeshFilter` (`class_id == 33`).
#[derive(Debug, Clone)]
pub struct UnityMeshFilter {
    pub game_object: PPtr,
    pub mesh: PPtr,
}

impl UnityMeshFilter {
    pub fn parse(sf: &SerializedFile, raw: &[u8], obj: &UnityObjectInfo) -> Result<Self> {
        let mut r = sf
            .object_reader(raw, obj)
            .ok_or_else(|| OzError::InvalidFormat("MeshFilter offset out of bounds".into()))?;
        read_object_header(&mut r, sf)?;
        let game_object = r.read_pptr(sf.version)?;
        let mesh = r.read_pptr(sf.version)?;
        Ok(Self { game_object, mesh })
    }
}

/// Common fields decoded from `Renderer` (`MeshRenderer` / `SkinnedMeshRenderer`).
#[derive(Debug, Clone)]
pub struct RendererBase {
    pub game_object: PPtr,
    pub enabled: bool,
    pub materials: Vec<PPtr>,
}

fn read_renderer_base(
    r: &mut BinReader<'_>,
    sf: &SerializedFile,
    obj: &UnityObjectInfo,
) -> Result<RendererBase> {
    read_object_header(r, sf)?;
    let ver = sf.version_tuple;
    let game_object = r.read_pptr(sf.version)?;

    let enabled: bool;
    if ver[0] < 5 {
        enabled = r.read_bool()?;
        let _cast_shadows = r.read_bool()?;
        let _receive_shadows = r.read_bool()?;
        let _lightmap_index = r.read_u8()?;
    } else if ver[0] > 5 || (ver[0] == 5 && ver[1] >= 4) {
        enabled = r.read_bool()?;
        let _cast_shadows = r.read_u8()?;
        let _receive_shadows = r.read_u8()?;
        if ver[0] > 2017 || (ver[0] == 2017 && ver[1] >= 2) {
            let _dynamic_occludee = r.read_u8()?;
        }
        if ver[0] >= 2021 {
            let _static_shadow_caster = r.read_u8()?;
        }
        let _motion_vectors = r.read_u8()?;
        let _light_probe_usage = r.read_u8()?;
        let _reflection_probe_usage = r.read_u8()?;
        if ver[0] > 2019 || (ver[0] == 2019 && ver[1] >= 3) {
            let _ray_tracing_mode = r.read_u8()?;
        }
        // ZZZ always serializes m_RayTraceProcedural
        let _ray_trace_procedural = r.read_u8()?;
        if ver[0] > 2023 || (ver[0] == 2023 && ver[1] >= 2) {
            let _ = r.read_u8()?;
            let _ = r.read_u8()?;
        }
        if ver[0] > 2023 || (ver[0] == 2023 && ver[1] >= 3) {
            let _ = r.read_u8()?;
        }
        r.align4();
        if ver[0] >= 2018 {
            let _rendering_layer_mask = r.read_u32()?;
        }
        if ver[0] > 2018 || (ver[0] == 2018 && ver[1] >= 3) {
            let _renderer_priority = r.read_i32()?;
        }
        let _lightmap_index = r.read_u16()?;
        let _lightmap_index_dyn = r.read_u16()?;
    } else {
        enabled = r.read_bool()?;
        r.align4();
        let _cast_shadows = r.read_u8()?;
        let _receive_shadows = r.read_bool()?;
        r.align4();
        let _lightmap_index = r.read_u16()?;
        let _lightmap_index_dyn = r.read_u16()?;
    }

    if ver[0] >= 3 {
        let _tiling = r.read_vec4()?;
    }
    if ver[0] >= 5 {
        let _tiling_dyn = r.read_vec4()?;
    }

    let mat_cnt = r.read_i32()?;
    if mat_cnt < 0 {
        return Err(OzError::InvalidFormat("Negative material count".into()));
    }
    let mut materials = Vec::with_capacity(mat_cnt as usize);
    for _ in 0..mat_cnt {
        materials.push(r.read_pptr(sf.version)?);
    }

    if ver[0] < 3 {
        let _tiling = r.read_vec4()?;
    } else {
        if ver[0] > 5 || (ver[0] == 5 && ver[1] >= 5) {
            let _first_submesh = r.read_u16()?;
            let _submesh_cnt = r.read_u16()?;
        } else {
            let _subset_indices = r.read_u32_array()?;
        }
        let _static_batch_root = r.read_pptr(sf.version)?;
    }

    if ver[0] > 5 || (ver[0] == 5 && ver[1] >= 4) {
        let _probe_anchor = r.read_pptr(sf.version)?;
        let _light_probe_vol_override = r.read_pptr(sf.version)?;
    } else if ver[0] > 3 || (ver[0] == 3 && ver[1] >= 5) {
        let _use_light_probes = r.read_bool()?;
        r.align4();
        if ver[0] >= 5 {
            let _refl_usage = r.read_i32()?;
        }
        let _anchor = r.read_pptr(sf.version)?;
    }

    if ver[0] > 4 || (ver[0] == 4 && ver[1] >= 3) {
        if ver[0] == 4 && ver[1] == 3 {
            let _sorting_layer = r.read_i16()?;
        } else {
            let _sorting_layer_id = r.read_u32()?;
        }
        let _sorting_layer2 = r.read_i16()?;
        let _sorting_order = r.read_i16()?;
        r.align4();
        // ZZZ flags
        let _need_hiz_culling = r.read_bool()?;
        let _high_shading_rate = r.read_bool()?;
        let _ray_tracing_layer_mask = r.read_bool()?;
        r.align4();
        if sf.type_hash_matches(obj, &["BFA28DBFE9993C2ABE21B3408666CFD3"]) {
            let _culling_distance = r.read_f32()?;
        }
    }

    Ok(RendererBase {
        game_object,
        enabled,
        materials,
    })
}

/// Unity `MeshRenderer` (`class_id == 23`).
#[derive(Debug, Clone)]
pub struct UnityMeshRenderer {
    pub base: RendererBase,
    pub additional_vertex_streams: PPtr,
}

impl UnityMeshRenderer {
    pub fn parse(sf: &SerializedFile, raw: &[u8], obj: &UnityObjectInfo) -> Result<Self> {
        let mut r = sf
            .object_reader(raw, obj)
            .ok_or_else(|| OzError::InvalidFormat("MeshRenderer offset out of bounds".into()))?;
        let base = read_renderer_base(&mut r, sf, obj)?;
        let additional_vertex_streams = if r.remaining() >= 8 {
            r.read_pptr(sf.version)?
        } else {
            PPtr {
                file_id: 0,
                path_id: 0,
            }
        };
        Ok(Self {
            base,
            additional_vertex_streams,
        })
    }
}

/// Unity `SkinnedMeshRenderer` (`class_id == 137`) with ZZZ sorting fudge + root bone trailer.
#[derive(Debug, Clone)]
pub struct UnitySkinnedMeshRenderer {
    pub base: RendererBase,
    pub mesh: PPtr,
    pub bones: Vec<PPtr>,
    pub blend_shape_weights: Vec<f32>,
    pub root_bone: PPtr,
}

impl UnitySkinnedMeshRenderer {
    pub fn parse(sf: &SerializedFile, raw: &[u8], obj: &UnityObjectInfo) -> Result<Self> {
        let mut r = sf.object_reader(raw, obj).ok_or_else(|| {
            OzError::InvalidFormat("SkinnedMeshRenderer offset out of bounds".into())
        })?;
        let base = read_renderer_base(&mut r, sf, obj)?;
        let _quality = r.read_i32()?;
        let _update_when_offscreen = r.read_bool()?;
        let _skin_normals = r.read_bool()?;
        r.align4();

        if sf.version_tuple[0] == 2 && sf.version_tuple[1] < 6 {
            let _disable_anim = r.read_pptr(sf.version)?;
        }

        let mesh = r.read_pptr(sf.version)?;
        let num_bones = r.read_i32()?;
        if num_bones < 0 {
            return Err(OzError::InvalidFormat("Negative bone count".into()));
        }
        let mut bones = Vec::with_capacity(num_bones as usize);
        for _ in 0..num_bones {
            bones.push(r.read_pptr(sf.version)?);
        }

        // ZZZ field before blend shape weights
        let _sorting_fudge = r.read_f32()?;
        let blend_shape_weights =
            if sf.version_tuple[0] > 4 || (sf.version_tuple[0] == 4 && sf.version_tuple[1] >= 3) {
                r.read_f32_array()?
            } else {
                Vec::new()
            };

        let root_bone = if r.remaining() >= 12 {
            r.read_pptr(sf.version)?
        } else {
            PPtr {
                file_id: 0,
                path_id: 0,
            }
        };

        Ok(Self {
            base,
            mesh,
            bones,
            blend_shape_weights,
            root_bone,
        })
    }
}

/// Texture property entry inside a Unity `Material`.
#[derive(Debug, Clone)]
pub struct UnityTexEnv {
    pub name: String,
    pub texture: PPtr,
    pub scale: [f32; 2],
    pub offset: [f32; 2],
}

/// Unity `Material` (`class_id == 21`) with ZZZ pass-mask & tex-env extensions.
#[derive(Debug, Clone)]
pub struct UnityMaterial {
    pub name: String,
    pub shader: PPtr,
    pub tex_envs: Vec<UnityTexEnv>,
    pub floats: Vec<(String, f32)>,
    pub colors: Vec<(String, [f32; 4])>,
}

impl UnityMaterial {
    pub fn parse(sf: &SerializedFile, raw: &[u8], obj: &UnityObjectInfo) -> Result<Self> {
        let mut r = sf
            .object_reader(raw, obj)
            .ok_or_else(|| OzError::InvalidFormat("Material offset out of bounds".into()))?;
        let name = read_named_object_header(&mut r, sf)?;
        let shader = r.read_pptr(sf.version)?;
        let ver = sf.version_tuple;
        if ver[0] == 4 && ver[1] >= 1 {
            let _ = r.read_string_array()?;
        }
        if ver[0] > 2021 || (ver[0] == 2021 && ver[1] >= 3) {
            let _ = r.read_string_array()?;
            let _ = r.read_string_array()?;
        } else if ver[0] >= 5 {
            let _ = r.read_aligned_string()?;
        }
        if ver[0] >= 5 {
            let _lightmap_flags = r.read_u32()?;
        }
        if ver[0] > 5 || (ver[0] == 5 && ver[1] >= 6) {
            let _enable_instancing = r.read_bool()?;
            r.align4();
        }
        if ver[0] > 4 || (ver[0] == 4 && ver[1] >= 3) {
            let _render_queue = r.read_i32()?;
        }
        if ver[0] > 5 || (ver[0] == 5 && ver[1] >= 1) {
            let tag_cnt = r.read_i32()?;
            for _ in 0..tag_cnt.max(0) {
                let _ = r.read_aligned_string()?;
                let _ = r.read_aligned_string()?;
            }
        }
        if ver[0] > 5 || (ver[0] == 5 && ver[1] >= 6) {
            let _disabled_passes = r.read_string_array()?;
        }
        if sf.type_hash_matches(obj, &["6BDB1CD05E80C82ABB24930CD37AEE88"]) {
            let _enabled_pass_mask = r.read_u32()?;
        }

        let has_max_mip = sf.type_hash_matches(obj, &["E1EE5B1091AC21B95BAED1351F8FB1C2"]);
        let tex_cnt = r.read_i32()?;
        let mut tex_envs = Vec::with_capacity(tex_cnt.max(0) as usize);
        for _ in 0..tex_cnt.max(0) {
            let prop_name = r.read_aligned_string()?;
            let texture = r.read_pptr(sf.version)?;
            let scale = r.read_vec2()?;
            let offset = r.read_vec2()?;
            if has_max_mip {
                r.skip(4)?;
            }
            tex_envs.push(UnityTexEnv {
                name: prop_name,
                texture,
                scale,
                offset,
            });
        }
        if ver[0] >= 2021 {
            let int_cnt = r.read_i32()?;
            for _ in 0..int_cnt.max(0) {
                let _ = r.read_aligned_string()?;
                let _ = r.read_i32()?;
            }
        }
        let flt_cnt = r.read_i32()?;
        let mut floats = Vec::with_capacity(flt_cnt.max(0) as usize);
        for _ in 0..flt_cnt.max(0) {
            let k = r.read_aligned_string()?;
            let v = r.read_f32()?;
            floats.push((k, v));
        }
        let col_cnt = r.read_i32()?;
        let mut colors = Vec::with_capacity(col_cnt.max(0) as usize);
        for _ in 0..col_cnt.max(0) {
            let k = r.read_aligned_string()?;
            let c = r.read_vec4()?;
            colors.push((k, c));
        }

        Ok(Self {
            name,
            shader,
            tex_envs,
            floats,
            colors,
        })
    }

    /// Pick the most likely base-color / diffuse `Texture2D` PPtr on this ZZZ material.
    pub fn primary_diffuse_texture(&self) -> Option<PPtr> {
        for slot in ["_MainTex", "_BaseMap", "_AlbedoTex", "_DiffuseTex"] {
            if let Some(te) = self
                .tex_envs
                .iter()
                .find(|t| t.name.eq_ignore_ascii_case(slot) && !t.texture.is_null())
            {
                return Some(te.texture);
            }
        }
        self.tex_envs
            .iter()
            .find(|t| !t.texture.is_null())
            .map(|t| t.texture)
    }
}

/// Decoded CAB file owned by a `UnityWorkspace`.
#[derive(Debug, Clone)]
pub struct LoadedCab {
    pub name: String,
    pub name_lower: String,
    pub blk_name: String,
    pub sf: SerializedFile,
    pub raw: Vec<u8>,
}

/// Multi-`.blk` in-memory Unity asset workspace resolving `PPtr`s and `.resS` streams.
#[derive(Debug, Default)]
pub struct UnityWorkspace {
    pub files: Vec<LoadedCab>,
    pub cab_index: HashMap<String, usize>,
    pub resources: HashMap<String, Vec<u8>>,
}

impl UnityWorkspace {
    /// Decrypt `.blk` files in parallel via Rayon and build an interconnected workspace.
    pub fn load_blk_paths(blk_paths: &[PathBuf]) -> Result<Self> {
        let mut unique_paths: Vec<PathBuf> = Vec::with_capacity(blk_paths.len());
        let mut seen = HashMap::new();
        for p in blk_paths {
            let key = p
                .file_name()
                .and_then(|s| s.to_str())
                .unwrap_or_default()
                .to_ascii_lowercase();
            if seen.insert(key, ()).is_none() {
                unique_paths.push(p.clone());
            }
        }

        let per_blk: Vec<Result<(String, Vec<MhyBundle>)>> = unique_paths
            .par_iter()
            .map(|p| {
                let raw = fs::read(p)?;
                let bundles = parse_blk_bundles(&raw)?;
                let bname = p
                    .file_name()
                    .and_then(|s| s.to_str())
                    .unwrap_or("unknown.blk")
                    .to_string();
                Ok((bname, bundles))
            })
            .collect();

        let mut ws = Self::default();
        for item in per_blk {
            let (blk_name, bundles) = item?;
            for bundle in bundles {
                for entry in bundle.files {
                    let base = cab_basename_lower(&entry.path);
                    if base.ends_with(".ress") || base.ends_with(".resource") {
                        ws.resources.entry(base).or_insert(entry.data);
                        continue;
                    }
                    let Ok(sf) = SerializedFile::parse(&entry.data) else {
                        continue;
                    };
                    let idx = ws.files.len();
                    ws.cab_index.entry(base.clone()).or_insert(idx);
                    ws.files.push(LoadedCab {
                        name: entry.path,
                        name_lower: base,
                        blk_name: blk_name.clone(),
                        sf,
                        raw: entry.data,
                    });
                }
            }
        }
        Ok(ws)
    }

    pub fn resolve_pptr(
        &self,
        src_cab_idx: usize,
        pptr: PPtr,
    ) -> Option<(usize, &UnityObjectInfo)> {
        if pptr.is_null() {
            return None;
        }
        let target_idx = if pptr.file_id == 0 {
            src_cab_idx
        } else if pptr.file_id > 0 {
            let ext = self
                .files
                .get(src_cab_idx)?
                .sf
                .externals
                .get((pptr.file_id - 1) as usize)?;
            *self.cab_index.get(&ext.file_name)?
        } else {
            return None;
        };
        let cab = self.files.get(target_idx)?;
        let obj = cab.sf.object_by_path_id(pptr.path_id)?;
        Some((target_idx, obj))
    }

    pub fn resolve_stream(&self, info: &StreamingInfo) -> Option<&[u8]> {
        if info.path.is_empty() || info.size == 0 {
            return None;
        }
        let base = cab_basename_lower(&info.path);
        let buf = self.resources.get(&base)?;
        let start = usize::try_from(info.offset).ok()?;
        let end = start.checked_add(info.size as usize)?;
        buf.get(start..end)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn push_cstr(buf: &mut Vec<u8>, s: &str) {
        buf.extend_from_slice(s.as_bytes());
        buf.push(0);
    }

    #[test]
    fn parses_synthetic_v22_serialized_file_with_externals_and_text_asset() {
        let mut obj_data = Vec::new();
        obj_data.extend_from_slice(&9u32.to_le_bytes());
        obj_data.extend_from_slice(b"VoiceData");
        while obj_data.len() % 4 != 0 {
            obj_data.push(0);
        }
        let txt = br#"{"voidBlocks":[]}"#;
        obj_data.extend_from_slice(&(txt.len() as u32).to_le_bytes());
        obj_data.extend_from_slice(txt);
        while obj_data.len() % 4 != 0 {
            obj_data.push(0);
        }

        let mut meta = Vec::new();
        push_cstr(&mut meta, "2022.3.20f1");
        meta.extend_from_slice(&13i32.to_le_bytes()); // Android
        meta.push(0); // enable_type_tree = false
        meta.extend_from_slice(&1i32.to_le_bytes()); // type_count = 1
        meta.extend_from_slice(&49i32.to_le_bytes()); // class_id = 49 (TextAsset)
        meta.push(0); // is_stripped = false
        meta.extend_from_slice(&(-1i16).to_le_bytes()); // script_type_index
        meta.extend_from_slice(&[0xABu8; 16]); // m_OldTypeHash

        meta.extend_from_slice(&1i32.to_le_bytes()); // object_count = 1

        let mut header = Vec::new();
        header.extend_from_slice(&0u32.to_be_bytes());
        header.extend_from_slice(&0u32.to_be_bytes());
        header.extend_from_slice(&22u32.to_be_bytes()); // version 22
        header.extend_from_slice(&0u32.to_be_bytes());
        header.push(0); // little-endian
        header.extend_from_slice(&[0u8; 3]);
        let hdr_v22_offset = header.len();
        header.extend_from_slice(&[0u8; 28]);

        let mut buf = header;
        buf.extend_from_slice(&meta);
        while buf.len() % 4 != 0 {
            buf.push(0);
        }
        buf.extend_from_slice(&777i64.to_le_bytes()); // path_id
        buf.extend_from_slice(&0i64.to_le_bytes()); // byteStart rel to data_offset
        buf.extend_from_slice(&(obj_data.len() as u32).to_le_bytes()); // byteSize
        buf.extend_from_slice(&0i32.to_le_bytes()); // typeID = 0

        // Script types (0) + 1 external reference
        buf.extend_from_slice(&0i32.to_le_bytes());
        buf.extend_from_slice(&1i32.to_le_bytes());
        push_cstr(&mut buf, "");
        buf.extend_from_slice(&[0u8; 16]); // guid
        buf.extend_from_slice(&0i32.to_le_bytes()); // type
        push_cstr(&mut buf, "archive:/CAB-shared123/CAB-shared123");
        while buf.len() % 8 != 0 {
            buf.push(0);
        }

        let data_offset = buf.len();
        buf.extend_from_slice(&obj_data);

        let total_size = buf.len() as i64;
        buf[hdr_v22_offset..hdr_v22_offset + 4].copy_from_slice(&(meta.len() as u32).to_be_bytes());
        buf[hdr_v22_offset + 4..hdr_v22_offset + 12].copy_from_slice(&total_size.to_be_bytes());
        buf[hdr_v22_offset + 12..hdr_v22_offset + 20]
            .copy_from_slice(&(data_offset as i64).to_be_bytes());

        let sf = SerializedFile::parse(&buf).unwrap();
        assert_eq!(sf.version, 22);
        assert_eq!(sf.version_tuple, [2022, 3, 20, 1]);
        assert_eq!(sf.externals.len(), 1);
        assert_eq!(sf.externals[0].file_name, "cab-shared123");
        assert!(sf.type_hash_matches(&sf.objects[0], &["ABABABABABABABABABABABABABABABAB"]));

        let texts = sf.extract_text_assets(&buf);
        assert_eq!(texts.len(), 1);
        assert_eq!(texts[0].name, "VoiceData");
        assert_eq!(texts[0].data, txt);
        assert_eq!(
            sf.read_object_name(&buf, sf.object_by_path_id(777).unwrap())
                .as_deref(),
            Some("VoiceData")
        );
    }
}
