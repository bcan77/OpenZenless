//! Pure-Rust Unity `SerializedFile` (`CAB-*`) parser and `TextAsset` extractor.

use crate::{OzError, Result};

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
    pub target_platform: i32,
    pub little_endian: bool,
    pub data_offset: u64,
    pub class_ids: Vec<i32>,
    pub objects: Vec<UnityObjectInfo>,
}

struct Cursor<'a> {
    buf: &'a [u8],
    pos: usize,
    little_endian: bool,
}

impl<'a> Cursor<'a> {
    fn new(buf: &'a [u8], little_endian: bool) -> Self {
        Self {
            buf,
            pos: 0,
            little_endian,
        }
    }

    fn align4(&mut self) {
        self.pos = (self.pos + 3) & !3;
    }

    fn skip(&mut self, n: usize) -> Result<()> {
        let end = self
            .pos
            .checked_add(n)
            .ok_or_else(|| OzError::InvalidFormat("SerializedFile offset overflow".into()))?;
        if end > self.buf.len() {
            return Err(OzError::InvalidFormat(format!(
                "Unexpected EOF in SerializedFile at {} (need {n} bytes)",
                self.pos
            )));
        }
        self.pos = end;
        Ok(())
    }

    fn read_u8(&mut self) -> Result<u8> {
        if self.pos >= self.buf.len() {
            return Err(OzError::InvalidFormat("EOF reading u8".into()));
        }
        let v = self.buf[self.pos];
        self.pos += 1;
        Ok(v)
    }

    fn read_u16(&mut self) -> Result<u16> {
        if self.pos + 2 > self.buf.len() {
            return Err(OzError::InvalidFormat("EOF reading u16".into()));
        }
        let b: [u8; 2] = self.buf[self.pos..self.pos + 2].try_into().unwrap();
        self.pos += 2;
        Ok(if self.little_endian {
            u16::from_le_bytes(b)
        } else {
            u16::from_be_bytes(b)
        })
    }

    fn read_i16(&mut self) -> Result<i16> {
        Ok(self.read_u16()? as i16)
    }

    fn read_u32(&mut self) -> Result<u32> {
        if self.pos + 4 > self.buf.len() {
            return Err(OzError::InvalidFormat("EOF reading u32".into()));
        }
        let b: [u8; 4] = self.buf[self.pos..self.pos + 4].try_into().unwrap();
        self.pos += 4;
        Ok(if self.little_endian {
            u32::from_le_bytes(b)
        } else {
            u32::from_be_bytes(b)
        })
    }

    fn read_i32(&mut self) -> Result<i32> {
        Ok(self.read_u32()? as i32)
    }

    fn read_i64(&mut self) -> Result<i64> {
        if self.pos + 8 > self.buf.len() {
            return Err(OzError::InvalidFormat("EOF reading i64".into()));
        }
        let b: [u8; 8] = self.buf[self.pos..self.pos + 8].try_into().unwrap();
        self.pos += 8;
        Ok(if self.little_endian {
            i64::from_le_bytes(b)
        } else {
            i64::from_be_bytes(b)
        })
    }

    fn read_cstr(&mut self) -> Result<String> {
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
}

fn skip_type_tree_nodes(cur: &mut Cursor<'_>, version: u32) -> Result<()> {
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
    cur: &mut Cursor<'_>,
    version: u32,
    enable_type_tree: bool,
    is_ref_type: bool,
) -> Result<i32> {
    let class_id = cur.read_i32()?;
    if version >= 16 {
        let _is_stripped = cur.read_u8()?;
    }
    let script_type_index = if version >= 17 { cur.read_i16()? } else { -1 };
    if version >= 13 {
        let has_script_id = if is_ref_type {
            script_type_index >= 0
        } else {
            (version < 16 && class_id < 0) || (version >= 16 && class_id == 114)
        };
        if has_script_id {
            cur.skip(16)?;
        }
        cur.skip(16)?; // m_OldTypeHash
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
    Ok(class_id)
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

impl SerializedFile {
    /// Parse a decompressed Unity `SerializedFile` (`CAB-*`) table of contents.
    pub fn parse(raw: &[u8]) -> Result<Self> {
        let mut cur = Cursor::new(raw, false); // Header is big-endian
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
        let target_platform = if version >= 8 { cur.read_i32()? } else { -1 };
        let enable_type_tree = if version >= 13 {
            cur.read_u8()? != 0
        } else {
            true
        };

        let type_count = cur.read_i32()?;
        if type_count < 0 {
            return Err(OzError::InvalidFormat(
                "Negative SerializedFile type count".into(),
            ));
        }
        let mut class_ids = Vec::with_capacity(type_count as usize);
        for _ in 0..type_count {
            class_ids.push(read_serialized_type(
                &mut cur,
                version,
                enable_type_tree,
                false,
            )?);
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
        for _ in 0..object_count {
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

            objects.push(UnityObjectInfo {
                path_id,
                byte_start,
                byte_size,
                type_id,
                class_id,
            });
        }

        Ok(Self {
            version,
            unity_version,
            target_platform,
            little_endian,
            data_offset,
            class_ids,
            objects,
        })
    }

    fn read_len_prefixed_str(&self, slice: &[u8], off: usize) -> Option<(String, usize)> {
        if off + 4 > slice.len() {
            return None;
        }
        let b: [u8; 4] = slice[off..off + 4].try_into().ok()?;
        let len = if self.little_endian {
            u32::from_le_bytes(b)
        } else {
            u32::from_be_bytes(b)
        } as usize;
        let str_start = off + 4;
        let str_end = str_start.checked_add(len)?;
        if str_end > slice.len() {
            return None;
        }
        let s = String::from_utf8_lossy(&slice[str_start..str_end]).into_owned();
        let next = (str_end + 3) & !3;
        Some((s, next))
    }

    /// Best-effort read of a Unity object's `m_Name` field.
    pub fn read_object_name(&self, raw: &[u8], obj: &UnityObjectInfo) -> Option<String> {
        let start = usize::try_from(obj.byte_start).ok()?;
        let end = start.checked_add(obj.byte_size as usize)?;
        if end > raw.len() {
            return None;
        }
        let slice = &raw[start..end];
        let name_off = match obj.class_id {
            // NamedObject subclasses starting directly with m_Name
            21 | 28 | 43 | 48 | 49 | 74 | 83 | 90 | 91 | 115 | 142 | 213 => 0usize,
            // MonoBehaviour starts with PPtr<GameObject>(12) + m_Enabled(4 aligned) + PPtr<MonoScript>(12)
            114 => 28usize,
            _ => return None,
        };
        let (name, _) = self.read_len_prefixed_str(slice, name_off)?;
        if name.is_empty() {
            None
        } else {
            Some(name)
        }
    }

    /// Extract all `TextAsset` (`class_id == 49`) payloads from the backing `SerializedFile` bytes.
    pub fn extract_text_assets(&self, raw: &[u8]) -> Vec<UnityTextAsset> {
        let mut out = Vec::new();
        for obj in &self.objects {
            if obj.class_id != 49 {
                continue;
            }
            let Ok(start) = usize::try_from(obj.byte_start) else {
                continue;
            };
            let Some(end) = start.checked_add(obj.byte_size as usize) else {
                continue;
            };
            if end > raw.len() {
                continue;
            }
            let slice = &raw[start..end];
            let Some((name, mut pos)) = self.read_len_prefixed_str(slice, 0) else {
                continue;
            };
            if pos + 4 > slice.len() {
                continue;
            }
            let b: [u8; 4] = slice[pos..pos + 4].try_into().unwrap();
            let dlen = if self.little_endian {
                u32::from_le_bytes(b)
            } else {
                u32::from_be_bytes(b)
            } as usize;
            pos += 4;
            if pos.checked_add(dlen).is_none_or(|de| de > slice.len()) {
                continue;
            }
            out.push(UnityTextAsset {
                path_id: obj.path_id,
                name,
                data: slice[pos..pos + dlen].to_vec(),
            });
        }
        out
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
    fn parses_synthetic_v22_serialized_file_and_extracts_text_asset() {
        // Object payload: TextAsset ("VoiceData", b"{\"voidBlocks\":[]}")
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

        // Metadata body (LE)
        let mut meta = Vec::new();
        push_cstr(&mut meta, "2022.3.20f1");
        meta.extend_from_slice(&13i32.to_le_bytes()); // target_platform
        meta.push(0); // enable_type_tree = false
        meta.extend_from_slice(&1i32.to_le_bytes()); // type_count = 1
        meta.extend_from_slice(&49i32.to_le_bytes()); // class_id = 49 (TextAsset)
        meta.push(0); // is_stripped = false
        meta.extend_from_slice(&(-1i16).to_le_bytes()); // script_type_index
        meta.extend_from_slice(&[0u8; 16]); // m_OldTypeHash

        meta.extend_from_slice(&1i32.to_le_bytes()); // object_count = 1
                                                     // Place header + meta together before checking alignment -> simpler: build header after knowing data_offset
        let mut header = Vec::new();
        header.extend_from_slice(&0u32.to_be_bytes());
        header.extend_from_slice(&0u32.to_be_bytes());
        header.extend_from_slice(&22u32.to_be_bytes()); // version 22
        header.extend_from_slice(&0u32.to_be_bytes());
        header.push(0); // little-endian
        header.extend_from_slice(&[0u8; 3]);
        let hdr_v22_offset = header.len(); // 20 bytes
        header.extend_from_slice(&[0u8; 28]); // placeholder for v22 metadata_size, file_size, data_offset, unk

        let mut buf = header;
        buf.extend_from_slice(&meta);
        while buf.len() % 4 != 0 {
            buf.push(0);
        }
        buf.extend_from_slice(&777i64.to_le_bytes()); // path_id
        buf.extend_from_slice(&0i64.to_le_bytes()); // byteStart rel to data_offset
        buf.extend_from_slice(&(obj_data.len() as u32).to_le_bytes()); // byteSize
        buf.extend_from_slice(&0i32.to_le_bytes()); // typeID = 0

        let data_offset = buf.len();
        buf.extend_from_slice(&obj_data);

        // Patch v22 header (big-endian)
        let total_size = buf.len() as i64;
        buf[hdr_v22_offset..hdr_v22_offset + 4].copy_from_slice(&(meta.len() as u32).to_be_bytes());
        buf[hdr_v22_offset + 4..hdr_v22_offset + 12].copy_from_slice(&total_size.to_be_bytes());
        buf[hdr_v22_offset + 12..hdr_v22_offset + 20]
            .copy_from_slice(&(data_offset as i64).to_be_bytes());

        let sf = SerializedFile::parse(&buf).unwrap();
        assert_eq!(sf.version, 22);
        assert_eq!(sf.unity_version, "2022.3.20f1");
        assert_eq!(sf.objects.len(), 1);
        assert_eq!(sf.objects[0].class_id, 49);

        let texts = sf.extract_text_assets(&buf);
        assert_eq!(texts.len(), 1);
        assert_eq!(texts[0].name, "VoiceData");
        assert_eq!(texts[0].data, txt);
    }
}
