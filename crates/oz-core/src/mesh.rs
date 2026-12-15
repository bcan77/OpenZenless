//! Pure-Rust ZZZ Unity `Mesh` parser and standalone `.obj` / `.glb` (glTF 2.0) exporter.

use std::collections::{HashMap, HashSet};
use std::fmt::Write as _;

use half::f16;
use serde_json::{json, Value};

use crate::anim::{build_workspace_tos, unity_crc32, UnityAnimationClip};
use crate::texture::{decode_texture_rgba, encode_png_rgba, UnityTexture2D};
use crate::unity::{
    read_named_object_header, BinReader, PPtr, SerializedFile, StreamingInfo, UnityGameObject,
    UnityMaterial, UnityMeshFilter, UnityMeshRenderer, UnityObjectInfo, UnitySkinnedMeshRenderer,
    UnityTransform, UnityWorkspace,
};
use crate::{OzError, Result};

#[derive(Debug, Clone)]
pub struct SubMesh {
    pub first_byte: u32,
    pub index_count: u32,
    pub topology: i32,
    pub triangle_count: u32,
    pub base_vertex: u32,
    pub first_vertex: u32,
    pub vertex_count: u32,
}

#[derive(Debug, Clone)]
struct ChannelInfo {
    stream: u8,
    offset: u8,
    format: u8,
    dimension: u8,
}

#[derive(Debug, Clone)]
struct StreamInfo {
    channel_mask: u32,
    offset: u32,
    stride: u32,
}

#[derive(Debug, Clone)]
pub struct BlendShapeDelta {
    pub name: String,
    pub position_deltas: Vec<[f32; 3]>,
    pub normal_deltas: Vec<[f32; 3]>,
}

/// Decoded Unity `Mesh` (`class_id == 43`) geometry, skinning, and blend shapes.
#[derive(Debug, Clone)]
pub struct UnityMesh {
    pub path_id: i64,
    pub name: String,
    pub sub_meshes: Vec<SubMesh>,
    pub vertices: Vec<[f32; 3]>,
    pub normals: Vec<[f32; 3]>,
    pub tangents: Vec<[f32; 4]>,
    pub colors: Vec<[f32; 4]>,
    pub uv0: Vec<[f32; 2]>,
    pub uv1: Vec<[f32; 2]>,
    pub joints: Vec<[u16; 4]>,
    pub weights: Vec<[f32; 4]>,
    pub bind_poses: Vec<[f32; 16]>,
    pub bone_name_hashes: Vec<u32>,
    pub indices: Vec<u32>,
    pub blend_shapes: Vec<BlendShapeDelta>,
}

/// Optional material + diffuse PNG attached to a exported `.glb` submesh primitive.
#[derive(Debug, Clone, Default)]
pub struct GlbMaterialInput {
    pub name: String,
    pub png_rgba: Option<Vec<u8>>,
    pub base_color: [f32; 4],
}

/// Summary & binary `.glb` payload produced by `export_scene_glb`.
#[derive(Debug, Clone)]
pub struct GlbSceneResult {
    pub glb: Vec<u8>,
    pub mesh_count: usize,
    pub texture_count: usize,
    pub node_count: usize,
    pub joint_count: usize,
    pub animation_count: usize,
}

#[derive(Debug, Clone)]
struct RawBlendShapeVert {
    pos: [f32; 3],
    norm: [f32; 3],
    idx: u32,
}

#[derive(Debug, Clone)]
struct RawBlendShapeSub {
    first_vertex: u32,
    vertex_count: u32,
    has_normals: bool,
}

#[derive(Debug, Clone)]
struct RawBlendShapeChannel {
    name: String,
    frame_index: i32,
    frame_count: i32,
}

struct PackedFloatVector {
    num_items: u32,
    range: f32,
    start: f32,
    data: Vec<u8>,
    bit_size: u8,
}

impl PackedFloatVector {
    fn read(r: &mut BinReader<'_>) -> Result<Self> {
        let num_items = r.read_u32()?;
        let range = r.read_f32()?;
        let start = r.read_f32()?;
        let data = r.read_u8_array()?;
        r.align4();
        let bit_size = r.read_u8()?;
        r.align4();
        Ok(Self {
            num_items,
            range,
            start,
            data,
            bit_size,
        })
    }

    fn unpack(
        &self,
        item_count_in_chunk: usize,
        chunk_stride: usize,
        start: usize,
        num_chunks: i32,
    ) -> Vec<f32> {
        if self.num_items == 0 || self.bit_size == 0 || self.bit_size > 31 || self.data.is_empty() {
            return Vec::new();
        }
        let mut bit_pos = usize::from(self.bit_size) * start;
        let mut index_pos = bit_pos / 8;
        bit_pos %= 8;
        let scale = if self.range != 0.0 {
            1.0 / self.range
        } else {
            1.0
        };
        let chunks = if num_chunks < 0 {
            (self.num_items as usize) / item_count_in_chunk.max(1)
        } else {
            num_chunks as usize
        };
        let step = (chunk_stride / 4).max(1);
        let end = step * chunks;
        let mask = (1u32 << self.bit_size) - 1u32;
        let max_val = mask as f32;
        let mut out = Vec::with_capacity(chunks * item_count_in_chunk);
        let mut idx = 0usize;
        while idx < end && index_pos < self.data.len() {
            for _ in 0..item_count_in_chunk {
                let mut x = 0u32;
                let mut bits = 0u8;
                while bits < self.bit_size && index_pos < self.data.len() {
                    x |= u32::from(self.data[index_pos] >> bit_pos) << bits;
                    let num = (self.bit_size - bits).min(8 - (bit_pos as u8));
                    bit_pos += usize::from(num);
                    bits += num;
                    if bit_pos == 8 {
                        index_pos += 1;
                        bit_pos = 0;
                    }
                }
                x &= mask;
                out.push((x as f32) / (scale * max_val) + self.start);
            }
            idx += step;
        }
        out
    }
}

struct PackedIntVector {
    num_items: u32,
    data: Vec<u8>,
    bit_size: u8,
}

impl PackedIntVector {
    fn read(r: &mut BinReader<'_>) -> Result<Self> {
        let num_items = r.read_u32()?;
        let data = r.read_u8_array()?;
        r.align4();
        let bit_size = r.read_u8()?;
        r.align4();
        Ok(Self {
            num_items,
            data,
            bit_size,
        })
    }

    fn unpack(&self) -> Vec<u32> {
        if self.num_items == 0 || self.bit_size == 0 || self.bit_size > 31 || self.data.is_empty() {
            return Vec::new();
        }
        let mut data = vec![0u32; self.num_items as usize];
        let mut index_pos = 0usize;
        let mut bit_pos = 0u8;
        let mask = (1u32 << self.bit_size) - 1u32;
        for slot in &mut data {
            let mut bits = 0u8;
            let mut val = 0u32;
            while bits < self.bit_size && index_pos < self.data.len() {
                val |= u32::from(self.data[index_pos] >> bit_pos) << bits;
                let num = (self.bit_size - bits).min(8 - bit_pos);
                bit_pos += num;
                bits += num;
                if bit_pos == 8 {
                    index_pos += 1;
                    bit_pos = 0;
                }
            }
            *slot = val & mask;
        }
        data
    }
}

struct CompressedMesh {
    vertices: PackedFloatVector,
    uv: PackedFloatVector,
    bind_poses: Option<PackedFloatVector>,
    normals: PackedFloatVector,
    tangents: PackedFloatVector,
    weights: PackedIntVector,
    normal_signs: PackedIntVector,
    tangent_signs: PackedIntVector,
    float_colors: Option<PackedFloatVector>,
    bone_indices: PackedIntVector,
    triangles: PackedIntVector,
    colors: Option<PackedIntVector>,
    uv_info: u32,
}

impl CompressedMesh {
    fn read(r: &mut BinReader<'_>, ver: [u32; 4]) -> Result<Self> {
        let vertices = PackedFloatVector::read(r)?;
        let uv = PackedFloatVector::read(r)?;
        let bind_poses = if ver[0] < 5 {
            Some(PackedFloatVector::read(r)?)
        } else {
            None
        };
        let normals = PackedFloatVector::read(r)?;
        let tangents = PackedFloatVector::read(r)?;
        let weights = PackedIntVector::read(r)?;
        let normal_signs = PackedIntVector::read(r)?;
        let tangent_signs = PackedIntVector::read(r)?;
        let float_colors = if ver[0] >= 5 {
            Some(PackedFloatVector::read(r)?)
        } else {
            None
        };
        let bone_indices = PackedIntVector::read(r)?;
        let triangles = PackedIntVector::read(r)?;
        let mut colors = None;
        let mut uv_info = 0u32;
        if ver[0] > 3 || (ver[0] == 3 && ver[1] >= 5) {
            if ver[0] < 5 {
                colors = Some(PackedIntVector::read(r)?);
            } else {
                uv_info = r.read_u32()?;
            }
        }
        Ok(Self {
            vertices,
            uv,
            bind_poses,
            normals,
            tangents,
            weights,
            normal_signs,
            tangent_signs,
            float_colors,
            bone_indices,
            triangles,
            colors,
            uv_info,
        })
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum VertexFmt {
    Float,
    Float16,
    UNorm8,
    SNorm8,
    UNorm16,
    SNorm16,
    UInt8,
    SInt8,
    UInt16,
    SInt16,
    UInt32,
    SInt32,
}

impl VertexFmt {
    fn from_unity(fmt: u8, ver: [u32; 4]) -> Result<Self> {
        if ver[0] < 2017 {
            match fmt {
                0 => Ok(Self::Float),
                1 => Ok(Self::Float16),
                2 => Ok(Self::UNorm8),
                3 => Ok(Self::UInt8),
                4 => Ok(Self::UInt32),
                _ => Err(OzError::InvalidFormat(format!(
                    "Unknown pre-2017 VertexChannelFormat {fmt}"
                ))),
            }
        } else if ver[0] < 2019 {
            match fmt {
                0 => Ok(Self::Float),
                1 => Ok(Self::Float16),
                2 | 3 => Ok(Self::UNorm8),
                4 => Ok(Self::SNorm8),
                5 => Ok(Self::UNorm16),
                6 => Ok(Self::SNorm16),
                7 => Ok(Self::UInt8),
                8 => Ok(Self::SInt8),
                9 => Ok(Self::UInt16),
                10 => Ok(Self::SInt16),
                11 => Ok(Self::UInt32),
                12 => Ok(Self::SInt32),
                _ => Err(OzError::InvalidFormat(format!(
                    "Unknown 2017 VertexFormat {fmt}"
                ))),
            }
        } else {
            match fmt {
                0 => Ok(Self::Float),
                1 => Ok(Self::Float16),
                2 => Ok(Self::UNorm8),
                3 => Ok(Self::SNorm8),
                4 => Ok(Self::UNorm16),
                5 => Ok(Self::SNorm16),
                6 => Ok(Self::UInt8),
                7 => Ok(Self::SInt8),
                8 => Ok(Self::UInt16),
                9 => Ok(Self::SInt16),
                10 => Ok(Self::UInt32),
                11 => Ok(Self::SInt32),
                _ => Err(OzError::InvalidFormat(format!(
                    "Unknown 2019+ VertexFormat {fmt}"
                ))),
            }
        }
    }

    fn size(self) -> usize {
        match self {
            Self::Float | Self::UInt32 | Self::SInt32 => 4,
            Self::Float16 | Self::UNorm16 | Self::SNorm16 | Self::UInt16 | Self::SInt16 => 2,
            Self::UNorm8 | Self::SNorm8 | Self::UInt8 | Self::SInt8 => 1,
        }
    }

    fn is_int(self) -> bool {
        matches!(
            self,
            Self::UInt8 | Self::SInt8 | Self::UInt16 | Self::SInt16 | Self::UInt32 | Self::SInt32
        )
    }
}

fn read_elem_f32(b: &[u8], fmt: VertexFmt, le: bool) -> f32 {
    let take4 = || {
        let mut arr = [b[0], b[1], b[2], b[3]];
        if !le {
            arr.reverse();
        }
        arr
    };
    let take2 = || {
        let mut arr = [b[0], b[1]];
        if !le {
            arr.reverse();
        }
        arr
    };
    match fmt {
        VertexFmt::Float => f32::from_le_bytes(take4()),
        VertexFmt::Float16 => f16::from_le_bytes(take2()).to_f32(),
        VertexFmt::UNorm8 => f32::from(b[0]) / 255.0,
        VertexFmt::SNorm8 => (f32::from(b[0] as i8) / 127.0).max(-1.0),
        VertexFmt::UNorm16 => f32::from(u16::from_le_bytes(take2())) / 65535.0,
        VertexFmt::SNorm16 => (f32::from(i16::from_le_bytes(take2())) / 32767.0).max(-1.0),
        VertexFmt::UInt8 => f32::from(b[0]),
        VertexFmt::SInt8 => f32::from(b[0] as i8),
        VertexFmt::UInt16 => f32::from(u16::from_le_bytes(take2())),
        VertexFmt::SInt16 => f32::from(i16::from_le_bytes(take2())),
        VertexFmt::UInt32 => u32::from_le_bytes(take4()) as f32,
        VertexFmt::SInt32 => i32::from_le_bytes(take4()) as f32,
    }
}

fn read_elem_i32(b: &[u8], fmt: VertexFmt, le: bool) -> i32 {
    let take2 = || {
        let mut arr = [b[0], b[1]];
        if !le {
            arr.reverse();
        }
        arr
    };
    let take4 = || {
        let mut arr = [b[0], b[1], b[2], b[3]];
        if !le {
            arr.reverse();
        }
        arr
    };
    match fmt {
        VertexFmt::UInt8 | VertexFmt::UNorm8 => i32::from(b[0]),
        VertexFmt::SInt8 | VertexFmt::SNorm8 => i32::from(b[0] as i8),
        VertexFmt::UInt16 | VertexFmt::UNorm16 => i32::from(u16::from_le_bytes(take2())),
        VertexFmt::SInt16 | VertexFmt::SNorm16 => i32::from(i16::from_le_bytes(take2())),
        VertexFmt::UInt32 => u32::from_le_bytes(take4()) as i32,
        VertexFmt::SInt32 => i32::from_le_bytes(take4()),
        _ => read_elem_f32(b, fmt, le) as i32,
    }
}

fn read_submesh(r: &mut BinReader<'_>, ver: [u32; 4]) -> Result<SubMesh> {
    let first_byte = r.read_u32()?;
    let index_count = r.read_u32()?;
    let topology = r.read_i32()?;
    let triangle_count = if ver[0] < 4 {
        r.read_u32()?
    } else {
        index_count / 3
    };
    let base_vertex = if ver[0] > 2017 || (ver[0] == 2017 && ver[1] >= 3) {
        r.read_u32()?
    } else {
        0
    };
    let (first_vertex, vertex_count) = if ver[0] >= 3 {
        let fv = r.read_u32()?;
        let vc = r.read_u32()?;
        r.skip(24)?; // localAABB
        (fv, vc)
    } else {
        (0, 0)
    };
    Ok(SubMesh {
        first_byte,
        index_count,
        topology,
        triangle_count,
        base_vertex,
        first_vertex,
        vertex_count,
    })
}

impl UnityMesh {
    /// Parse a ZZZ / Unity `Mesh` (`class_id == 43`) object including external `.resS` vertex data.
    pub fn parse(
        sf: &SerializedFile,
        raw: &[u8],
        obj: &UnityObjectInfo,
        ws: Option<&UnityWorkspace>,
    ) -> Result<Self> {
        let mut r = sf
            .object_reader(raw, obj)
            .ok_or_else(|| OzError::InvalidFormat("Mesh offset out of bounds".into()))?;
        let name = read_named_object_header(&mut r, sf)?;
        let ver = sf.version_tuple;

        let mut use_16bit_indices = true;
        if ver[0] < 3 || (ver[0] == 3 && ver[1] < 5) {
            use_16bit_indices = r.read_i32()? > 0;
        }
        let mut raw_index_buf: Vec<u32> = Vec::new();
        if ver[0] == 2 && ver[1] <= 5 {
            let sz = r.read_i32()?.max(0) as usize;
            if use_16bit_indices {
                for _ in 0..sz / 2 {
                    raw_index_buf.push(u32::from(r.read_u16()?));
                }
                r.align4();
            } else {
                for _ in 0..sz / 4 {
                    raw_index_buf.push(r.read_u32()?);
                }
            }
        }

        let sub_cnt = r.read_i32()?;
        if sub_cnt < 0 {
            return Err(OzError::InvalidFormat("Negative SubMesh count".into()));
        }
        let mut sub_meshes = Vec::with_capacity(sub_cnt as usize);
        for _ in 0..sub_cnt {
            sub_meshes.push(read_submesh(&mut r, ver)?);
        }

        // BlendShapeData
        let mut raw_bs_verts: Vec<RawBlendShapeVert> = Vec::new();
        let mut raw_bs_shapes: Vec<RawBlendShapeSub> = Vec::new();
        let mut raw_bs_channels: Vec<RawBlendShapeChannel> = Vec::new();
        if ver[0] > 4 || (ver[0] == 4 && ver[1] >= 1) {
            if ver[0] > 4 || (ver[0] == 4 && ver[1] >= 3) {
                let n_verts = r.read_i32()?.max(0) as usize;
                raw_bs_verts.reserve(n_verts);
                for _ in 0..n_verts {
                    let pos = r.read_vec3()?;
                    let norm = r.read_vec3()?;
                    let _tan = r.read_vec3()?;
                    let idx = r.read_u32()?;
                    raw_bs_verts.push(RawBlendShapeVert { pos, norm, idx });
                }
                let n_shapes = r.read_i32()?.max(0) as usize;
                raw_bs_shapes.reserve(n_shapes);
                for _ in 0..n_shapes {
                    let first_vertex = r.read_u32()?;
                    let vertex_count = r.read_u32()?;
                    let has_normals = r.read_bool()?;
                    let _has_tangents = r.read_bool()?;
                    r.align4();
                    raw_bs_shapes.push(RawBlendShapeSub {
                        first_vertex,
                        vertex_count,
                        has_normals,
                    });
                }
                let n_ch = r.read_i32()?.max(0) as usize;
                raw_bs_channels.reserve(n_ch);
                for _ in 0..n_ch {
                    let cname = r.read_aligned_string()?;
                    let _nhash = r.read_u32()?;
                    let frame_index = r.read_i32()?;
                    let frame_count = r.read_i32()?;
                    raw_bs_channels.push(RawBlendShapeChannel {
                        name: cname,
                        frame_index,
                        frame_count,
                    });
                }
                let _full_weights = r.read_f32_array()?;
            } else {
                let n_shapes = r.read_i32()?.max(0) as usize;
                for _ in 0..n_shapes {
                    let _ = r.read_aligned_string()?;
                    r.skip(12)?;
                }
                r.align4();
                let n_verts = r.read_i32()?.max(0) as usize;
                r.skip(n_verts * 40)?;
            }
        }

        let mut bind_poses = Vec::new();
        let mut bone_name_hashes = Vec::new();
        if ver[0] > 4 || (ver[0] == 4 && ver[1] >= 3) {
            let bp_cnt = r.read_i32()?.max(0) as usize;
            bind_poses.reserve(bp_cnt);
            for _ in 0..bp_cnt {
                bind_poses.push(r.read_mat4()?);
            }
            bone_name_hashes = r.read_u32_array()?;
            let _root_bone_hash = r.read_u32()?;
        }

        if ver[0] > 2 || (ver[0] == 2 && ver[1] >= 6) {
            if ver[0] >= 2019 {
                let aabb_cnt = r.read_i32()?.max(0) as usize;
                r.skip(aabb_cnt * 24)?;
                let _var_bone_weights = r.read_u32_array()?;
            }
            let mesh_compression = r.read_u8()?;
            if ver[0] >= 4 {
                if ver[0] < 5 {
                    let _stream_comp = r.read_u8()?;
                }
                let _is_readable = r.read_bool()?;
                let _keep_verts = r.read_bool()?;
                let _keep_indices = r.read_bool()?;
            }
            r.align4();

            if (ver[0] > 2017 || (ver[0] == 2017 && ver[1] >= 4))
                || (ver[0] == 2017 && ver[1] == 3 && mesh_compression == 0)
            {
                let index_fmt = r.read_i32()?;
                use_16bit_indices = index_fmt == 0;
            }
            let ib_sz = r.read_i32()?.max(0) as usize;
            if use_16bit_indices {
                raw_index_buf.reserve(ib_sz / 2);
                for _ in 0..ib_sz / 2 {
                    raw_index_buf.push(u32::from(r.read_u16()?));
                }
                r.align4();
            } else {
                raw_index_buf.reserve(ib_sz / 4);
                for _ in 0..ib_sz / 4 {
                    raw_index_buf.push(r.read_u32()?);
                }
            }
        }

        // Legacy <=3.4 vertices or VertexData (3.5+)
        let mut vertices: Vec<[f32; 3]> = Vec::new();
        let mut normals: Vec<[f32; 3]> = Vec::new();
        let mut tangents: Vec<[f32; 4]> = Vec::new();
        let mut colors: Vec<[f32; 4]> = Vec::new();
        let mut uv0: Vec<[f32; 2]> = Vec::new();
        let mut uv1: Vec<[f32; 2]> = Vec::new();
        let mut joints: Vec<[u16; 4]> = Vec::new();
        let mut weights: Vec<[f32; 4]> = Vec::new();

        let mut vertex_count;
        let mut channels: Vec<ChannelInfo> = Vec::new();
        let mut streams: Vec<StreamInfo> = Vec::new();
        let mut vertex_bytes: Vec<u8> = Vec::new();

        if ver[0] < 3 || (ver[0] == 3 && ver[1] < 5) {
            vertex_count = r.read_i32()?.max(0) as usize;
            for _ in 0..vertex_count {
                vertices.push(r.read_vec3()?);
            }
            let skin_cnt = r.read_i32()?.max(0) as usize;
            for _ in 0..skin_cnt {
                weights.push(r.read_vec4()?);
                joints.push([
                    r.read_i32()? as u16,
                    r.read_i32()? as u16,
                    r.read_i32()? as u16,
                    r.read_i32()? as u16,
                ]);
            }
            let bp_cnt = r.read_i32()?.max(0) as usize;
            for _ in 0..bp_cnt {
                bind_poses.push(r.read_mat4()?);
            }
            let uv0_cnt = r.read_i32()?.max(0) as usize;
            for _ in 0..uv0_cnt {
                uv0.push(r.read_vec2()?);
            }
            let uv1_cnt = r.read_i32()?.max(0) as usize;
            for _ in 0..uv1_cnt {
                uv1.push(r.read_vec2()?);
            }
            if ver[0] == 2 && ver[1] <= 5 {
                let ts_cnt = r.read_i32()?.max(0) as usize;
                for _ in 0..ts_cnt {
                    normals.push(r.read_vec3()?);
                    tangents.push(r.read_vec4()?);
                }
            } else {
                let t_cnt = r.read_i32()?.max(0) as usize;
                for _ in 0..t_cnt {
                    tangents.push(r.read_vec4()?);
                }
                let n_cnt = r.read_i32()?.max(0) as usize;
                for _ in 0..n_cnt {
                    normals.push(r.read_vec3()?);
                }
            }
        } else {
            if ver[0] < 2018 || (ver[0] == 2018 && ver[1] < 2) {
                let skin_cnt = r.read_i32()?.max(0) as usize;
                for _ in 0..skin_cnt {
                    weights.push(r.read_vec4()?);
                    joints.push([
                        r.read_i32()? as u16,
                        r.read_i32()? as u16,
                        r.read_i32()? as u16,
                        r.read_i32()? as u16,
                    ]);
                }
            }
            if ver[0] == 3 || (ver[0] == 4 && ver[1] <= 2) {
                let bp_cnt = r.read_i32()?.max(0) as usize;
                for _ in 0..bp_cnt {
                    bind_poses.push(r.read_mat4()?);
                }
            }
            // VertexData
            if ver[0] < 2018 {
                let _curr_channels = r.read_u32()?;
            }
            vertex_count = r.read_u32()? as usize;
            if ver[0] >= 4 {
                let ch_cnt = r.read_i32()?.max(0) as usize;
                channels.reserve(ch_cnt);
                for _ in 0..ch_cnt {
                    channels.push(ChannelInfo {
                        stream: r.read_u8()?,
                        offset: r.read_u8()?,
                        format: r.read_u8()?,
                        dimension: r.read_u8()? & 0xF,
                    });
                }
            }
            if ver[0] < 5 {
                let num_streams = if ver[0] < 4 {
                    4
                } else {
                    r.read_i32()?.max(0) as usize
                };
                for _ in 0..num_streams {
                    let chn_mask = r.read_u32()?;
                    let offset = r.read_u32()?;
                    let stride = if ver[0] < 4 {
                        let st = r.read_u32()?;
                        let _al = r.read_u32()?;
                        st
                    } else {
                        let st = u32::from(r.read_u8()?);
                        let _ = r.read_u8()?;
                        let _ = r.read_u16()?;
                        st
                    };
                    streams.push(StreamInfo {
                        channel_mask: chn_mask,
                        offset,
                        stride,
                    });
                }
            } else {
                let stream_cnt = channels
                    .iter()
                    .map(|c| usize::from(c.stream))
                    .max()
                    .map_or(0, |m| m + 1);
                let mut offset = 0u32;
                for s in 0..stream_cnt {
                    let mut chn_mask = 0u32;
                    let mut stride = 0u32;
                    for (ci, ch) in channels.iter().enumerate() {
                        if usize::from(ch.stream) == s && ch.dimension > 0 {
                            chn_mask |= 1u32 << ci;
                            let vfmt = VertexFmt::from_unity(ch.format, ver)?;
                            stride += u32::from(ch.dimension) * (vfmt.size() as u32);
                        }
                    }
                    streams.push(StreamInfo {
                        channel_mask: chn_mask,
                        offset,
                        stride,
                    });
                    offset = offset.saturating_add((vertex_count as u32).saturating_mul(stride));
                    offset = (offset + 15) & !15;
                }
            }
            vertex_bytes = r.read_u8_array()?;
            r.align4();
        }

        let compressed_mesh = if ver[0] > 2 || (ver[0] == 2 && ver[1] >= 6) {
            Some(CompressedMesh::read(&mut r, ver)?)
        } else {
            None
        };

        // Trailing metadata + ZZZ custom fields + StreamingInfo
        let mut stream_data = StreamingInfo::default();
        if r.remaining() >= 28 {
            let _ = r.skip(24); // m_LocalAABB
            if ver[0] < 3 || (ver[0] == 3 && ver[1] <= 4) {
                let cc = r.read_i32().unwrap_or(0).max(0) as usize;
                let _ = r.skip(cc * 4);
                let ct = r.read_i32().unwrap_or(0).max(0) as usize;
                let _ = r.skip(ct * 4 + 4);
            }
            let _mesh_usage = r.read_i32().unwrap_or(0);
            if ver[0] > 2022 || (ver[0] == 2022 && ver[1] >= 1) {
                let _cooking = r.read_i32().unwrap_or(0);
            }
            if ver[0] >= 5 && r.remaining() >= 8 {
                if r.read_u8_array().is_ok() {
                    r.align4();
                }
                if r.read_u8_array().is_ok() {
                    r.align4();
                }
            }
            if (ver[0] > 2018 || (ver[0] == 2018 && ver[1] >= 2)) && r.remaining() >= 8 {
                let _ = r.read_f32();
                let _ = r.read_f32();
            }
            // ZZZ custom compression/BVH block matching Mesh.cs L823-844
            if r.remaining() >= 20 {
                let _metrics_dirty = r.read_bool();
                r.align4();
                let _close_dyn_comp = r.read_bool();
                r.align4();
                let _comp_v = r.read_i32();
                let _comp_n = r.read_i32();
                let _comp_t = r.read_i32();
                let _pack_skin_uv = r.read_bool();
                r.align4();
                let _bake_bvh = r.read_bool();
                let _bake_refit = r.read_bool();
                r.align4();
                if r.remaining() >= 4 {
                    let _ = r.read_u8_array();
                    r.align4();
                }
                if r.remaining() >= 8 {
                    let _bvh_sz = r.read_u64();
                }
                if r.remaining() >= 4 {
                    let _ = r.read_u8_array();
                    r.align4();
                }
            }
            if (ver[0] > 2018 || (ver[0] == 2018 && ver[1] >= 3)) && r.remaining() >= 12 {
                r.align4();
                if let Ok(sd) = r.read_streaming_info(ver) {
                    stream_data = sd;
                }
            }
        }

        // Resolve external .resS vertex buffer if streamed
        if !stream_data.path.is_empty() && vertex_count > 0 {
            if let Some(ext_bytes) = ws.and_then(|w| w.resolve_stream(&stream_data)) {
                vertex_bytes = ext_bytes.to_vec();
            }
        }

        // Decode VertexData streams when present
        if (ver[0] > 3 || (ver[0] == 3 && ver[1] >= 5))
            && vertex_count > 0
            && !vertex_bytes.is_empty()
        {
            for (ci, ch) in channels.iter().enumerate() {
                if ch.dimension == 0 {
                    continue;
                }
                let Some(st) = streams.get(usize::from(ch.stream)) else {
                    continue;
                };
                if (st.channel_mask & (1u32 << ci)) == 0 || st.stride == 0 {
                    continue;
                }
                let fmt = VertexFmt::from_unity(ch.format, ver)?;
                let elem_sz = fmt.size();
                let dim = usize::from(ch.dimension);
                let le = sf.little_endian;

                let mut f_vals = if !fmt.is_int() {
                    Vec::with_capacity(vertex_count * dim)
                } else {
                    Vec::new()
                };
                let mut i_vals = if fmt.is_int() {
                    Vec::with_capacity(vertex_count * dim)
                } else {
                    Vec::new()
                };
                let mut ok = true;
                for v in 0..vertex_count {
                    let base = (st.offset as usize)
                        .saturating_add(usize::from(ch.offset))
                        .saturating_add((st.stride as usize).saturating_mul(v));
                    for d in 0..dim {
                        let off = base + d * elem_sz;
                        if off + elem_sz > vertex_bytes.len() {
                            ok = false;
                            break;
                        }
                        if fmt.is_int() {
                            i_vals.push(read_elem_i32(&vertex_bytes[off..off + elem_sz], fmt, le));
                        } else {
                            f_vals.push(read_elem_f32(&vertex_bytes[off..off + elem_sz], fmt, le));
                        }
                    }
                    if !ok {
                        break;
                    }
                }
                if !ok {
                    continue;
                }

                let target_ch = if ver[0] >= 2018 {
                    ci
                } else {
                    match ci {
                        0 => 0,
                        1 => 1,
                        2 => 3,
                        3 => 4,
                        4 => 5,
                        5 => {
                            if ver[0] >= 5 {
                                6
                            } else {
                                2
                            }
                        }
                        6 => 7,
                        7 => 2,
                        _ => 99,
                    }
                };
                match target_ch {
                    0 if dim >= 3 => {
                        vertices = (0..vertex_count)
                            .map(|v| [f_vals[v * dim], f_vals[v * dim + 1], f_vals[v * dim + 2]])
                            .collect();
                    }
                    1 if dim >= 3 => {
                        normals = (0..vertex_count)
                            .map(|v| [f_vals[v * dim], f_vals[v * dim + 1], f_vals[v * dim + 2]])
                            .collect();
                    }
                    2 if dim >= 4 => {
                        tangents = (0..vertex_count)
                            .map(|v| {
                                [
                                    f_vals[v * dim],
                                    f_vals[v * dim + 1],
                                    f_vals[v * dim + 2],
                                    f_vals[v * dim + 3],
                                ]
                            })
                            .collect();
                    }
                    3 if dim >= 4 => {
                        let floats: Vec<f32> = if f_vals.is_empty() {
                            i_vals.iter().map(|&x| (x as f32) / 255.0).collect()
                        } else {
                            f_vals
                        };
                        colors = (0..vertex_count)
                            .map(|v| {
                                [
                                    floats[v * dim],
                                    floats[v * dim + 1],
                                    floats[v * dim + 2],
                                    floats[v * dim + 3],
                                ]
                            })
                            .collect();
                    }
                    4 if dim >= 2 => {
                        uv0 = (0..vertex_count)
                            .map(|v| [f_vals[v * dim], f_vals[v * dim + 1]])
                            .collect();
                    }
                    5 if dim >= 2 => {
                        uv1 = (0..vertex_count)
                            .map(|v| [f_vals[v * dim], f_vals[v * dim + 1]])
                            .collect();
                    }
                    12 => {
                        if weights.len() != vertex_count {
                            weights = vec![[0.0; 4]; vertex_count];
                        }
                        if joints.len() != vertex_count {
                            joints = vec![[0; 4]; vertex_count];
                        }
                        for (v, slot) in weights.iter_mut().enumerate() {
                            for j in 0..dim.min(4) {
                                slot[j] = f_vals[v * dim + j];
                            }
                            if dim < 4 {
                                let sum: f32 = slot[..dim].iter().sum();
                                slot[dim] = (1.0 - sum).max(0.0);
                            } else {
                                let sum: f32 = slot.iter().sum();
                                if sum > 0.0001 {
                                    for x in slot.iter_mut() {
                                        *x /= sum;
                                    }
                                } else {
                                    slot[0] = 1.0;
                                }
                            }
                        }
                    }
                    13 => {
                        if weights.len() != vertex_count {
                            weights = vec![[1.0, 0.0, 0.0, 0.0]; vertex_count];
                        }
                        if joints.len() != vertex_count {
                            joints = vec![[0; 4]; vertex_count];
                        }
                        for (v, slot) in joints.iter_mut().enumerate() {
                            for j in 0..dim.min(4) {
                                slot[j] = i_vals[v * dim + j].max(0) as u16;
                            }
                        }
                    }
                    _ => {}
                }
            }
        }

        // CompressedMesh unpacking (if populated)
        if let Some(cm) = compressed_mesh {
            if cm.vertices.num_items > 0 {
                vertex_count = (cm.vertices.num_items as usize) / 3;
                let flat = cm.vertices.unpack(3, 12, 0, -1);
                vertices = flat.as_chunks::<3>().0.to_vec();
            }
            if cm.uv.num_items > 0 && vertex_count > 0 {
                if cm.uv_info != 0 {
                    let bits = cm.uv_info & 0xF;
                    if (bits & 4) != 0 {
                        let dim = 1 + ((bits & 3) as usize);
                        let flat = cm.uv.unpack(dim, dim * 4, 0, vertex_count as i32);
                        uv0 = flat
                            .chunks_exact(dim)
                            .map(|c| [c[0], *c.get(1).unwrap_or(&0.0)])
                            .collect();
                    }
                } else {
                    let flat = cm.uv.unpack(2, 8, 0, vertex_count as i32);
                    uv0 = flat.as_chunks::<2>().0.to_vec();
                }
            }
            if let Some(bp) = cm.bind_poses {
                if bp.num_items > 0 {
                    let flat = bp.unpack(16, 64, 0, -1);
                    bind_poses = flat.as_chunks::<16>().0.to_vec();
                }
            }
            if cm.normals.num_items > 0 {
                let n2 = cm.normals.unpack(2, 8, 0, -1);
                let signs = cm.normal_signs.unpack();
                let count = (cm.normals.num_items as usize) / 2;
                normals.clear();
                for i in 0..count {
                    let mut x = n2.get(i * 2).copied().unwrap_or(0.0);
                    let mut y = n2.get(i * 2 + 1).copied().unwrap_or(0.0);
                    let zsqr = 1.0 - x * x - y * y;
                    let mut z = if zsqr >= 0.0 {
                        zsqr.sqrt()
                    } else {
                        let len = (x * x + y * y).sqrt().max(1e-6);
                        x /= len;
                        y /= len;
                        0.0
                    };
                    if signs.get(i).copied().unwrap_or(1) == 0 {
                        z = -z;
                    }
                    normals.push([x, y, z]);
                }
            }
            if cm.tangents.num_items > 0 {
                let t2 = cm.tangents.unpack(2, 8, 0, -1);
                let signs = cm.tangent_signs.unpack();
                let count = (cm.tangents.num_items as usize) / 2;
                tangents.clear();
                for i in 0..count {
                    let mut x = t2.get(i * 2).copied().unwrap_or(0.0);
                    let mut y = t2.get(i * 2 + 1).copied().unwrap_or(0.0);
                    let zsqr = 1.0 - x * x - y * y;
                    let mut z = if zsqr >= 0.0 {
                        zsqr.sqrt()
                    } else {
                        let len = (x * x + y * y).sqrt().max(1e-6);
                        x /= len;
                        y /= len;
                        0.0
                    };
                    if signs.get(i * 2).copied().unwrap_or(1) == 0 {
                        z = -z;
                    }
                    let w = if signs.get(i * 2 + 1).copied().unwrap_or(1) > 0 {
                        1.0
                    } else {
                        -1.0
                    };
                    tangents.push([x, y, z, w]);
                }
            }
            if let Some(fc) = cm.float_colors {
                if fc.num_items > 0 {
                    let flat = fc.unpack(1, 4, 0, -1);
                    colors = flat.as_chunks::<4>().0.to_vec();
                }
            }
            if let Some(mut c_int) = cm.colors {
                if c_int.num_items > 0 {
                    c_int.num_items *= 4;
                    c_int.bit_size /= 4;
                    let ints = c_int.unpack();
                    colors = ints
                        .as_chunks::<4>()
                        .0
                        .iter()
                        .map(|c| {
                            [
                                c[0] as f32 / 255.0,
                                c[1] as f32 / 255.0,
                                c[2] as f32 / 255.0,
                                c[3] as f32 / 255.0,
                            ]
                        })
                        .collect();
                }
            }
            if cm.weights.num_items > 0 && vertex_count > 0 {
                let w_raw = cm.weights.unpack();
                let b_raw = cm.bone_indices.unpack();
                weights = vec![[0.0; 4]; vertex_count];
                joints = vec![[0; 4]; vertex_count];
                let mut vpos = 0usize;
                let mut bpos = 0usize;
                let mut j = 0usize;
                let mut sum = 0u32;
                for &w in &w_raw {
                    if vpos >= vertex_count {
                        break;
                    }
                    weights[vpos][j] = (w as f32) / 31.0;
                    joints[vpos][j] = b_raw.get(bpos).copied().unwrap_or(0) as u16;
                    bpos += 1;
                    j += 1;
                    sum += w;
                    if sum >= 31 {
                        vpos += 1;
                        j = 0;
                        sum = 0;
                    } else if j == 3 {
                        weights[vpos][3] = ((31 - sum) as f32) / 31.0;
                        joints[vpos][3] = b_raw.get(bpos).copied().unwrap_or(0) as u16;
                        bpos += 1;
                        vpos += 1;
                        j = 0;
                        sum = 0;
                    }
                }
            }
            if cm.triangles.num_items > 0 {
                raw_index_buf = cm.triangles.unpack();
            }
        }

        // Convert SubMesh index ranges to flat triangle indices
        let mut indices = Vec::new();
        for sm in &mut sub_meshes {
            let first_index =
                ((sm.first_byte / 2) / if use_16bit_indices { 1 } else { 2 }) as usize;
            let cnt = sm.index_count as usize;
            let bv = if use_16bit_indices { sm.base_vertex } else { 0 };
            if first_index >= raw_index_buf.len() {
                continue;
            }
            let avail = cnt.min(raw_index_buf.len() - first_index);
            let slice = &raw_index_buf[first_index..first_index + avail];
            if sm.topology == 0 && ver[0] >= 4 {
                for &idx in slice.iter().take((avail / 3) * 3) {
                    indices.push(idx + bv);
                }
                sm.index_count = ((avail / 3) * 3) as u32;
            } else if ver[0] < 4 || sm.topology == 1 {
                let mut tri_idx = 0u32;
                for i in 0..avail.saturating_sub(2) {
                    let a = slice[i] + bv;
                    let b = slice[i + 1] + bv;
                    let c = slice[i + 2] + bv;
                    if a == b || a == c || b == c {
                        continue;
                    }
                    if (i & 1) == 1 {
                        indices.push(b);
                        indices.push(a);
                    } else {
                        indices.push(a);
                        indices.push(b);
                    }
                    indices.push(c);
                    tri_idx += 3;
                }
                sm.index_count = tri_idx;
            } else if sm.topology == 2 {
                for q in slice.as_chunks::<4>().0 {
                    let (a, b, c, d) = (q[0] + bv, q[1] + bv, q[2] + bv, q[3] + bv);
                    indices.extend_from_slice(&[a, b, c, a, c, d]);
                }
                sm.index_count = ((avail / 4) * 6) as u32;
            }
        }

        // Expand BlendShape channels onto dense morph target arrays
        let mut blend_shapes = Vec::new();
        if !vertices.is_empty() && !raw_bs_channels.is_empty() && !raw_bs_shapes.is_empty() {
            for ch in raw_bs_channels {
                if ch.frame_count <= 0 {
                    continue;
                }
                let shape_idx = (ch.frame_index + ch.frame_count - 1).max(0) as usize;
                let Some(shape) = raw_bs_shapes.get(shape_idx) else {
                    continue;
                };
                let mut pos_deltas = vec![[0.0f32; 3]; vertices.len()];
                let mut norm_deltas = vec![[0.0f32; 3]; vertices.len()];
                let fv = shape.first_vertex as usize;
                let vc = shape.vertex_count as usize;
                for sv in raw_bs_verts.iter().skip(fv).take(vc) {
                    if let Some(p) = pos_deltas.get_mut(sv.idx as usize) {
                        *p = sv.pos;
                    }
                    if shape.has_normals {
                        if let Some(n) = norm_deltas.get_mut(sv.idx as usize) {
                            *n = sv.norm;
                        }
                    }
                }
                blend_shapes.push(BlendShapeDelta {
                    name: ch.name,
                    position_deltas: pos_deltas,
                    normal_deltas: if shape.has_normals {
                        norm_deltas
                    } else {
                        Vec::new()
                    },
                });
            }
        }

        Ok(Self {
            path_id: obj.path_id,
            name,
            sub_meshes,
            vertices,
            normals,
            tangents,
            colors,
            uv0,
            uv1,
            joints,
            weights,
            bind_poses,
            bone_name_hashes,
            indices,
            blend_shapes,
        })
    }
}

/// Export a single parsed `UnityMesh` to Wavefront `.obj` text (LH -> RH X-flip).
pub fn export_mesh_obj(mesh: &UnityMesh) -> String {
    let mut out = String::with_capacity(mesh.vertices.len() * 48 + mesh.indices.len() * 8);
    let _ = writeln!(out, "# Exported by OpenZenless native Rust engine");
    let _ = writeln!(out, "o {}", mesh.name);
    for &[x, y, z] in &mesh.vertices {
        let _ = writeln!(out, "v {:.6} {:.6} {:.6}", -x, y, z);
    }
    let has_uv = mesh.uv0.len() == mesh.vertices.len();
    for &[u, v] in &mesh.uv0 {
        let _ = writeln!(out, "vt {:.6} {:.6}", u, v);
    }
    let has_n = mesh.normals.len() == mesh.vertices.len();
    for &[nx, ny, nz] in &mesh.normals {
        let _ = writeln!(out, "vn {:.6} {:.6} {:.6}", -nx, ny, nz);
    }
    let mut cursor = 0usize;
    for (si, sm) in mesh.sub_meshes.iter().enumerate() {
        let _ = writeln!(out, "g submesh_{si}");
        let end = (cursor + sm.index_count as usize).min(mesh.indices.len());
        for tri in mesh.indices[cursor..end].as_chunks::<3>().0 {
            // Flip winding (0, 2, 1) to compensate for X reflection
            let (a, b, c) = (tri[0] + 1, tri[2] + 1, tri[1] + 1);
            match (has_uv, has_n) {
                (true, true) => {
                    let _ = writeln!(out, "f {a}/{a}/{a} {b}/{b}/{b} {c}/{c}/{c}");
                }
                (true, false) => {
                    let _ = writeln!(out, "f {a}/{a} {b}/{b} {c}/{c}");
                }
                (false, true) => {
                    let _ = writeln!(out, "f {a}//{a} {b}//{b} {c}//{c}");
                }
                (false, false) => {
                    let _ = writeln!(out, "f {a} {b} {c}");
                }
            }
        }
        cursor = end;
    }
    out
}

#[inline]
fn unity_mat4_to_gltf(m: [f32; 16]) -> [f32; 16] {
    // S * M * S where S = diag(-1, 1, 1, 1) on column-major Matrix4x4
    [
        m[0], -m[1], -m[2], -m[3], -m[4], m[5], m[6], m[7], -m[8], m[9], m[10], m[11], -m[12],
        m[13], m[14], m[15],
    ]
}

#[derive(Default)]
struct NodePathIndex {
    exact: HashMap<u32, usize>,
    fallback: HashMap<u32, usize>,
    leaf: HashMap<u32, Option<usize>>,
}

#[derive(Clone, Default)]
struct MorphTargetLookup {
    count: usize,
    by_crc: HashMap<u32, usize>,
}

#[derive(Default)]
struct GlbBuilder {
    bin: Vec<u8>,
    buffer_views: Vec<Value>,
    accessors: Vec<Value>,
    images: Vec<Value>,
    textures: Vec<Value>,
    materials: Vec<Value>,
    meshes: Vec<Value>,
    mesh_morphs: Vec<MorphTargetLookup>,
    nodes: Vec<Value>,
    skins: Vec<Value>,
    animations: Vec<Value>,
}

impl GlbBuilder {
    fn push_bytes(&mut self, bytes: &[u8], target: Option<u32>) -> (usize, usize, usize) {
        while !self.bin.len().is_multiple_of(4) {
            self.bin.push(0);
        }
        let offset = self.bin.len();
        self.bin.extend_from_slice(bytes);
        let bv_idx = self.buffer_views.len();
        let mut bv = json!({
            "buffer": 0,
            "byteOffset": offset,
            "byteLength": bytes.len(),
        });
        if let Some(t) = target {
            bv["target"] = json!(t);
        }
        self.buffer_views.push(bv);
        (bv_idx, offset, bytes.len())
    }

    fn push_accessor(
        &mut self,
        bytes: &[u8],
        target: Option<u32>,
        component_type: u32,
        acc_type: &str,
        count: usize,
        min_max: Option<([f32; 3], [f32; 3])>,
    ) -> usize {
        let (bv_idx, _, _) = self.push_bytes(bytes, target);
        let idx = self.accessors.len();
        let mut obj = json!({
            "bufferView": bv_idx,
            "componentType": component_type,
            "count": count,
            "type": acc_type,
        });
        if let Some((mn, mx)) = min_max {
            obj["min"] = json!([mn[0], mn[1], mn[2]]);
            obj["max"] = json!([mx[0], mx[1], mx[2]]);
        }
        self.accessors.push(obj);
        idx
    }

    fn push_scalar_accessor(
        &mut self,
        bytes: &[u8],
        count: usize,
        min_max: Option<(f32, f32)>,
    ) -> usize {
        let (bv_idx, _, _) = self.push_bytes(bytes, None);
        let idx = self.accessors.len();
        let mut obj = json!({
            "bufferView": bv_idx,
            "componentType": 5126,
            "count": count,
            "type": "SCALAR",
        });
        if let Some((mn, mx)) = min_max {
            obj["min"] = json!([mn]);
            obj["max"] = json!([mx]);
        }
        self.accessors.push(obj);
        idx
    }

    fn add_material(&mut self, mat: &GlbMaterialInput) -> usize {
        let mut pbr = json!({
            "baseColorFactor": [
                mat.base_color[0],
                mat.base_color[1],
                mat.base_color[2],
                mat.base_color[3]
            ],
            "metallicFactor": 0.0,
            "roughnessFactor": 0.85,
        });
        if let Some(png_bytes) = &mat.png_rgba {
            if !png_bytes.is_empty() {
                let (bv_idx, _, _) = self.push_bytes(png_bytes, None);
                let img_idx = self.images.len();
                self.images.push(json!({
                    "bufferView": bv_idx,
                    "mimeType": "image/png",
                }));
                let tex_idx = self.textures.len();
                self.textures.push(json!({ "source": img_idx }));
                pbr["baseColorTexture"] = json!({ "index": tex_idx });
            }
        }
        let m_idx = self.materials.len();
        self.materials.push(json!({
            "name": if mat.name.is_empty() { format!("Material_{m_idx}") } else { mat.name.clone() },
            "pbrMetallicRoughness": pbr,
            "doubleSided": true,
        }));
        m_idx
    }

    fn append_mesh(&mut self, mesh: &UnityMesh, mat_indices: &[usize]) -> Result<Option<usize>> {
        let n_v = mesh.vertices.len();
        if n_v == 0 || mesh.indices.is_empty() {
            return Ok(None);
        }

        // Positions (with X-flip + bounding box)
        let mut pos_bytes = Vec::with_capacity(n_v * 12);
        let mut mn = [f32::INFINITY; 3];
        let mut mx = [f32::NEG_INFINITY; 3];
        for &[x, y, z] in &mesh.vertices {
            let p = [-x, y, z];
            for k in 0..3 {
                if p[k].is_finite() {
                    mn[k] = mn[k].min(p[k]);
                    mx[k] = mx[k].max(p[k]);
                }
                pos_bytes.extend_from_slice(&p[k].to_le_bytes());
            }
        }
        if !mn[0].is_finite() {
            mn = [0.0; 3];
            mx = [0.0; 3];
        }
        let pos_acc =
            self.push_accessor(&pos_bytes, Some(34962), 5126, "VEC3", n_v, Some((mn, mx)));

        let norm_acc = if mesh.normals.len() == n_v {
            let mut b = Vec::with_capacity(n_v * 12);
            for &[nx, ny, nz] in &mesh.normals {
                for v in [-nx, ny, nz] {
                    b.extend_from_slice(&v.to_le_bytes());
                }
            }
            Some(self.push_accessor(&b, Some(34962), 5126, "VEC3", n_v, None))
        } else {
            None
        };

        let uv0_acc = if mesh.uv0.len() == n_v {
            let mut b = Vec::with_capacity(n_v * 8);
            for &[u, v] in &mesh.uv0 {
                b.extend_from_slice(&u.to_le_bytes());
                b.extend_from_slice(&(1.0 - v).to_le_bytes());
            }
            Some(self.push_accessor(&b, Some(34962), 5126, "VEC2", n_v, None))
        } else {
            None
        };

        let col_acc = if mesh.colors.len() == n_v {
            let mut b = Vec::with_capacity(n_v * 16);
            for &[r, g, bl, a] in &mesh.colors {
                for c in [r, g, bl, a] {
                    b.extend_from_slice(&c.clamp(0.0, 1.0).to_le_bytes());
                }
            }
            Some(self.push_accessor(&b, Some(34962), 5126, "VEC4", n_v, None))
        } else {
            None
        };

        let (joints_acc, weights_acc) = if mesh.joints.len() == n_v && mesh.weights.len() == n_v {
            let mut jb = Vec::with_capacity(n_v * 8);
            let mut wb = Vec::with_capacity(n_v * 16);
            for (&j, &w) in mesh.joints.iter().zip(mesh.weights.iter()) {
                for jv in j {
                    jb.extend_from_slice(&jv.to_le_bytes());
                }
                for wv in w {
                    wb.extend_from_slice(&wv.to_le_bytes());
                }
            }
            let ja = self.push_accessor(&jb, Some(34962), 5123, "VEC4", n_v, None);
            let wa = self.push_accessor(&wb, Some(34962), 5126, "VEC4", n_v, None);
            (Some(ja), Some(wa))
        } else {
            (None, None)
        };

        let mut morph_targets = Vec::new();
        let mut morph_crcs = HashMap::new();
        for bs in mesh.blend_shapes.iter().take(64) {
            if bs.position_deltas.len() == n_v {
                let mut pb = Vec::with_capacity(n_v * 12);
                let mut bmin = [f32::INFINITY; 3];
                let mut bmax = [f32::NEG_INFINITY; 3];
                for &[dx, dy, dz] in &bs.position_deltas {
                    let d = [-dx, dy, dz];
                    for k in 0..3 {
                        bmin[k] = bmin[k].min(d[k]);
                        bmax[k] = bmax[k].max(d[k]);
                        pb.extend_from_slice(&d[k].to_le_bytes());
                    }
                }
                let p_acc =
                    self.push_accessor(&pb, Some(34962), 5126, "VEC3", n_v, Some((bmin, bmax)));
                let mut tgt = json!({ "POSITION": p_acc });
                if bs.normal_deltas.len() == n_v {
                    let mut nb = Vec::with_capacity(n_v * 12);
                    for &[dx, dy, dz] in &bs.normal_deltas {
                        for k in [-dx, dy, dz] {
                            nb.extend_from_slice(&k.to_le_bytes());
                        }
                    }
                    let n_acc = self.push_accessor(&nb, Some(34962), 5126, "VEC3", n_v, None);
                    tgt["NORMAL"] = json!(n_acc);
                }
                let tgt_idx = morph_targets.len();
                if !bs.name.is_empty() {
                    morph_crcs.entry(unity_crc32(&bs.name)).or_insert(tgt_idx);
                }
                morph_targets.push(tgt);
            }
        }

        let mut attrs = json!({ "POSITION": pos_acc });
        if let Some(a) = norm_acc {
            attrs["NORMAL"] = json!(a);
        }
        if let Some(a) = uv0_acc {
            attrs["TEXCOORD_0"] = json!(a);
        }
        if let Some(a) = col_acc {
            attrs["COLOR_0"] = json!(a);
        }
        if let Some(a) = joints_acc {
            attrs["JOINTS_0"] = json!(a);
        }
        if let Some(a) = weights_acc {
            attrs["WEIGHTS_0"] = json!(a);
        }

        let mut primitives = Vec::new();
        let mut cursor = 0usize;
        for (si, sm) in mesh.sub_meshes.iter().enumerate() {
            let end = (cursor + sm.index_count as usize).min(mesh.indices.len());
            let slice = &mesh.indices[cursor..end];
            cursor = end;
            if slice.len() < 3 {
                continue;
            }
            let use_u16 = n_v <= usize::from(u16::MAX);
            let mut ib = Vec::with_capacity(slice.len() * if use_u16 { 2 } else { 4 });
            for tri in slice.as_chunks::<3>().0 {
                let reordered = [tri[0], tri[2], tri[1]];
                for idx in reordered {
                    let clamped = (idx as usize).min(n_v - 1);
                    if use_u16 {
                        ib.extend_from_slice(&(clamped as u16).to_le_bytes());
                    } else {
                        ib.extend_from_slice(&(clamped as u32).to_le_bytes());
                    }
                }
            }
            let tri_count = (slice.len() / 3) * 3;
            let idx_acc = self.push_accessor(
                &ib,
                Some(34963),
                if use_u16 { 5123 } else { 5125 },
                "SCALAR",
                tri_count,
                None,
            );
            let mut prim = json!({
                "attributes": attrs,
                "indices": idx_acc,
                "mode": 4,
            });
            if let Some(&m_idx) = mat_indices.get(si).or_else(|| mat_indices.first()) {
                prim["material"] = json!(m_idx);
            }
            if !morph_targets.is_empty() {
                prim["targets"] = json!(morph_targets);
            }
            primitives.push(prim);
        }
        if primitives.is_empty() {
            return Ok(None);
        }

        let m_idx = self.meshes.len();
        let mut mesh_obj = json!({
            "name": if mesh.name.is_empty() { format!("Mesh_{m_idx}") } else { mesh.name.clone() },
            "primitives": primitives,
        });
        if !morph_targets.is_empty() {
            mesh_obj["weights"] = json!(vec![0.0f32; morph_targets.len()]);
        }
        self.mesh_morphs.push(MorphTargetLookup {
            count: morph_targets.len(),
            by_crc: morph_crcs,
        });
        self.meshes.push(mesh_obj);
        Ok(Some(m_idx))
    }

    fn finish(mut self, root_nodes: Vec<usize>) -> Result<Vec<u8>> {
        while !self.bin.len().is_multiple_of(4) {
            self.bin.push(0);
        }
        let mut doc = json!({
            "asset": { "version": "2.0", "generator": "OpenZenless-rs Phase 2c" },
            "scene": 0,
            "scenes": [{ "nodes": root_nodes }],
            "nodes": self.nodes,
            "meshes": self.meshes,
            "accessors": self.accessors,
            "bufferViews": self.buffer_views,
            "buffers": [{ "byteLength": self.bin.len() }],
        });
        if !self.materials.is_empty() {
            doc["materials"] = json!(self.materials);
        }
        if !self.textures.is_empty() {
            doc["textures"] = json!(self.textures);
        }
        if !self.images.is_empty() {
            doc["images"] = json!(self.images);
        }
        if !self.skins.is_empty() {
            doc["skins"] = json!(self.skins);
        }
        if !self.animations.is_empty() {
            doc["animations"] = json!(self.animations);
        }
        let mut json_bytes = serde_json::to_vec(&doc)?;
        while json_bytes.len() % 4 != 0 {
            json_bytes.push(0x20);
        }
        let total_len = 12
            + 8
            + json_bytes.len()
            + if self.bin.is_empty() {
                0
            } else {
                8 + self.bin.len()
            };
        let mut glb = Vec::with_capacity(total_len);
        glb.extend_from_slice(b"glTF");
        glb.extend_from_slice(&2u32.to_le_bytes());
        glb.extend_from_slice(&(total_len as u32).to_le_bytes());
        glb.extend_from_slice(&(json_bytes.len() as u32).to_le_bytes());
        glb.extend_from_slice(&0x4E4F534Au32.to_le_bytes()); // JSON
        glb.extend_from_slice(&json_bytes);
        if !self.bin.is_empty() {
            glb.extend_from_slice(&(self.bin.len() as u32).to_le_bytes());
            glb.extend_from_slice(&0x004E4942u32.to_le_bytes()); // BIN
            glb.extend_from_slice(&self.bin);
        }
        Ok(glb)
    }
}

/// Pack a standalone `UnityMesh` into a binary glTF 2.0 (`.glb`) container.
pub fn export_mesh_glb(mesh: &UnityMesh, materials: &[GlbMaterialInput]) -> Result<Vec<u8>> {
    let mut b = GlbBuilder::default();
    let mat_indices: Vec<usize> = materials.iter().map(|m| b.add_material(m)).collect();
    let Some(m_idx) = b.append_mesh(mesh, &mat_indices)? else {
        return Err(OzError::InvalidFormat(format!(
            "Mesh '{}' has no geometry to export",
            mesh.name
        )));
    };
    b.nodes.push(json!({
        "name": if mesh.name.is_empty() { "MeshNode" } else { &mesh.name },
        "mesh": m_idx,
    }));
    b.finish(vec![0])
}

/// Assemble a complete `GameObject` / `Transform` / `Renderer` / `Material` / `Texture2D` workspace `.glb`.
pub fn export_scene_glb(ws: &UnityWorkspace, root_filter: &str) -> Result<GlbSceneResult> {
    let filter_lc = root_filter.trim().to_ascii_lowercase();

    // Index GameObjects, Transforms, MeshFilters, Renderers across all loaded CABs
    let mut go_map: HashMap<(usize, i64), UnityGameObject> = HashMap::new();
    let mut tr_map: HashMap<(usize, i64), UnityTransform> = HashMap::new();
    let mut mf_by_go: HashMap<(usize, i64), (usize, PPtr)> = HashMap::new();
    let mut mr_by_go: HashMap<(usize, i64), (usize, UnityMeshRenderer)> = HashMap::new();
    let mut smr_by_go: HashMap<(usize, i64), (usize, UnitySkinnedMeshRenderer)> = HashMap::new();

    for (ci, cab) in ws.files.iter().enumerate() {
        for obj in &cab.sf.objects {
            match obj.class_id {
                1 => {
                    if let Ok(go) = UnityGameObject::parse(&cab.sf, &cab.raw, obj) {
                        go_map.insert((ci, obj.path_id), go);
                    }
                }
                4 => {
                    if let Ok(tr) = UnityTransform::parse(&cab.sf, &cab.raw, obj) {
                        tr_map.insert((ci, obj.path_id), tr);
                    }
                }
                33 => {
                    if let Ok(mf) = UnityMeshFilter::parse(&cab.sf, &cab.raw, obj) {
                        if let Some((t_ci, go_obj)) = ws.resolve_pptr(ci, mf.game_object) {
                            mf_by_go.insert((t_ci, go_obj.path_id), (ci, mf.mesh));
                        }
                    }
                }
                23 => {
                    if let Ok(mr) = UnityMeshRenderer::parse(&cab.sf, &cab.raw, obj) {
                        if let Some((t_ci, go_obj)) = ws.resolve_pptr(ci, mr.base.game_object) {
                            mr_by_go.insert((t_ci, go_obj.path_id), (ci, mr));
                        }
                    }
                }
                137 => {
                    if let Ok(smr) = UnitySkinnedMeshRenderer::parse(&cab.sf, &cab.raw, obj) {
                        if let Some((t_ci, go_obj)) = ws.resolve_pptr(ci, smr.base.game_object) {
                            smr_by_go.insert((t_ci, go_obj.path_id), (ci, smr));
                        }
                    }
                }
                _ => {}
            }
        }
    }

    if tr_map.is_empty() {
        return Err(OzError::InvalidFormat(
            "No GameObject / Transform hierarchy found in workspace".into(),
        ));
    }

    // Collect root transforms (no father) matching optional filter
    let mut roots: Vec<(usize, i64)> = tr_map
        .iter()
        .filter(|(_, tr)| tr.father.is_null())
        .map(|(&k, _)| k)
        .collect();
    roots.sort_by_key(|&(ci, pid)| {
        let nm = tr_map
            .get(&(ci, pid))
            .and_then(|tr| ws.resolve_pptr(ci, tr.game_object))
            .and_then(|(gci, gobj)| go_map.get(&(gci, gobj.path_id)))
            .map(|go| go.name.as_str())
            .unwrap_or("");
        (nm.to_string(), ci, pid)
    });
    if !filter_lc.is_empty() {
        let filtered: Vec<(usize, i64)> = roots
            .iter()
            .copied()
            .filter(|&(ci, pid)| {
                tr_map
                    .get(&(ci, pid))
                    .and_then(|tr| ws.resolve_pptr(ci, tr.game_object))
                    .and_then(|(gci, gobj)| go_map.get(&(gci, gobj.path_id)))
                    .is_some_and(|go| go.name.to_ascii_lowercase().contains(&filter_lc))
            })
            .collect();
        if !filtered.is_empty() {
            roots = filtered;
        }
    }

    let mut b = GlbBuilder::default();
    let mut tr_to_node: HashMap<(usize, i64), usize> = HashMap::new();
    let mut path_index = NodePathIndex::default();
    let mut visited: HashSet<(usize, i64)> = HashSet::new();

    #[allow(clippy::too_many_arguments)]
    fn build_nodes(
        ci: usize,
        tr_pid: i64,
        rel_prefix: Option<&str>,
        full_prefix: &str,
        is_root: bool,
        ws: &UnityWorkspace,
        tr_map: &HashMap<(usize, i64), UnityTransform>,
        go_map: &HashMap<(usize, i64), UnityGameObject>,
        b: &mut GlbBuilder,
        tr_to_node: &mut HashMap<(usize, i64), usize>,
        path_index: &mut NodePathIndex,
        visited: &mut HashSet<(usize, i64)>,
    ) -> Option<usize> {
        if !visited.insert((ci, tr_pid)) {
            return None;
        }
        let tr = tr_map.get(&(ci, tr_pid))?;
        let name = ws
            .resolve_pptr(ci, tr.game_object)
            .and_then(|(gci, gobj)| go_map.get(&(gci, gobj.path_id)))
            .map(|g| g.name.clone())
            .unwrap_or_else(|| format!("Node_{tr_pid}"));

        let full_path = if full_prefix.is_empty() {
            name.clone()
        } else {
            format!("{full_prefix}/{name}")
        };
        let rel_path = if is_root {
            String::new()
        } else if let Some(pref) = rel_prefix {
            if pref.is_empty() {
                name.clone()
            } else {
                format!("{pref}/{name}")
            }
        } else {
            full_path.clone()
        };

        let node_idx = b.nodes.len();
        tr_to_node.insert((ci, tr_pid), node_idx);
        if !rel_path.is_empty() {
            path_index
                .exact
                .entry(unity_crc32(&rel_path))
                .or_insert(node_idx);
            let mut rest = rel_path.as_str();
            while let Some((_, tail)) = rest.split_once('/') {
                path_index
                    .fallback
                    .entry(unity_crc32(tail))
                    .or_insert(node_idx);
                rest = tail;
            }
        }
        if !full_path.is_empty() {
            path_index
                .fallback
                .entry(unity_crc32(&full_path))
                .or_insert(node_idx);
        }
        if !name.is_empty() {
            path_index
                .leaf
                .entry(unity_crc32(&name))
                .and_modify(|slot| *slot = None)
                .or_insert(Some(node_idx));
        }
        let t = [
            -tr.local_position[0],
            tr.local_position[1],
            tr.local_position[2],
        ];
        let r = [
            tr.local_rotation[0],
            -tr.local_rotation[1],
            -tr.local_rotation[2],
            tr.local_rotation[3],
        ];
        let s = tr.local_scale;
        b.nodes.push(json!({
            "name": name,
            "translation": t,
            "rotation": r,
            "scale": s,
        }));

        let next_rel = if is_root { "" } else { rel_path.as_str() };
        let mut child_indices = Vec::new();
        for &ch_pptr in &tr.children {
            if let Some((c_ci, c_obj)) = ws.resolve_pptr(ci, ch_pptr) {
                if let Some(ch_node) = build_nodes(
                    c_ci,
                    c_obj.path_id,
                    Some(next_rel),
                    &full_path,
                    false,
                    ws,
                    tr_map,
                    go_map,
                    b,
                    tr_to_node,
                    path_index,
                    visited,
                ) {
                    child_indices.push(ch_node);
                }
            }
        }
        if !child_indices.is_empty() {
            b.nodes[node_idx]["children"] = json!(child_indices);
        }
        Some(node_idx)
    }

    let mut root_nodes = Vec::new();
    for (ci, pid) in roots {
        if let Some(n) = build_nodes(
            ci,
            pid,
            None,
            "",
            true,
            ws,
            &tr_map,
            &go_map,
            &mut b,
            &mut tr_to_node,
            &mut path_index,
            &mut visited,
        ) {
            root_nodes.push(n);
        }
    }

    // Helper cache: Material -> glTF material index, Texture -> encoded PNG
    let mut tex_cache: HashMap<(usize, i64), Option<Vec<u8>>> = HashMap::new();
    let mut mat_cache: HashMap<(usize, i64), usize> = HashMap::new();
    let mut tex_exported = 0usize;

    let mut resolve_mat = |b: &mut GlbBuilder, src_ci: usize, mat_pptr: PPtr| -> Option<usize> {
        let (m_ci, m_obj) = ws.resolve_pptr(src_ci, mat_pptr)?;
        if let Some(&cached) = mat_cache.get(&(m_ci, m_obj.path_id)) {
            return Some(cached);
        }
        let cab = &ws.files[m_ci];
        let umat = UnityMaterial::parse(&cab.sf, &cab.raw, m_obj).ok()?;
        let base_color = umat
            .colors
            .iter()
            .find(|(k, _)| k == "_Color" || k == "_MainColor")
            .map(|(_, c)| *c)
            .unwrap_or([1.0, 1.0, 1.0, 1.0]);
        let png_rgba = if let Some(tpptr) = umat.primary_diffuse_texture() {
            if let Some((t_ci, t_obj)) = ws.resolve_pptr(m_ci, tpptr) {
                tex_cache
                    .entry((t_ci, t_obj.path_id))
                    .or_insert_with(|| {
                        let tcab = &ws.files[t_ci];
                        let utex = UnityTexture2D::parse(&tcab.sf, &tcab.raw, t_obj).ok()?;
                        let img = decode_texture_rgba(&utex, Some(ws)).ok()?;
                        let bytes = encode_png_rgba(&img).ok()?;
                        tex_exported += 1;
                        Some(bytes)
                    })
                    .clone()
            } else {
                None
            }
        } else {
            None
        };
        let idx = b.add_material(&GlbMaterialInput {
            name: umat.name,
            png_rgba,
            base_color,
        });
        mat_cache.insert((m_ci, m_obj.path_id), idx);
        Some(idx)
    };

    let mut mesh_exported = 0usize;
    let mut joint_total = 0usize;
    let mut mesh_cache: HashMap<(usize, i64, Vec<usize>), Option<usize>> = HashMap::new();
    let mut node_morphs: HashMap<usize, MorphTargetLookup> = HashMap::new();

    for (&(tr_ci, tr_pid), &node_idx) in &tr_to_node {
        let Some(tr) = tr_map.get(&(tr_ci, tr_pid)) else {
            continue;
        };
        let Some((go_ci, go_obj)) = ws.resolve_pptr(tr_ci, tr.game_object) else {
            continue;
        };
        let go_key = (go_ci, go_obj.path_id);

        // SkinnedMeshRenderer takes priority over MeshFilter
        if let Some((smr_ci, smr)) = smr_by_go.get(&go_key) {
            let Some((m_ci, m_obj)) = ws.resolve_pptr(*smr_ci, smr.mesh) else {
                continue;
            };
            let mat_idxs: Vec<usize> = smr
                .base
                .materials
                .iter()
                .filter_map(|&mp| resolve_mat(&mut b, *smr_ci, mp))
                .collect();
            let cache_k = (m_ci, m_obj.path_id, mat_idxs.clone());
            let mut bind_poses_copy = Vec::new();
            let glb_mesh_idx = if let Some(&cached) = mesh_cache.get(&cache_k) {
                if !smr.bones.is_empty() {
                    if let Ok(umesh) =
                        UnityMesh::parse(&ws.files[m_ci].sf, &ws.files[m_ci].raw, m_obj, Some(ws))
                    {
                        bind_poses_copy = umesh.bind_poses;
                    }
                }
                cached
            } else {
                let Ok(umesh) =
                    UnityMesh::parse(&ws.files[m_ci].sf, &ws.files[m_ci].raw, m_obj, Some(ws))
                else {
                    continue;
                };
                bind_poses_copy = umesh.bind_poses.clone();
                let res = b.append_mesh(&umesh, &mat_idxs)?;
                mesh_cache.insert(cache_k, res);
                if res.is_some() {
                    mesh_exported += 1;
                }
                res
            };

            if let Some(m_idx) = glb_mesh_idx {
                b.nodes[node_idx]["mesh"] = json!(m_idx);
                if let Some(mm) = b.mesh_morphs.get(m_idx).filter(|m| m.count > 0) {
                    node_morphs.insert(node_idx, mm.clone());
                }
                let mut skin_joints = Vec::new();
                for &bone_pptr in &smr.bones {
                    if let Some((b_ci, b_obj)) = ws.resolve_pptr(*smr_ci, bone_pptr) {
                        if let Some(&b_node) = tr_to_node.get(&(b_ci, b_obj.path_id)) {
                            skin_joints.push(b_node);
                        }
                    }
                }
                if !skin_joints.is_empty() && skin_joints.len() == smr.bones.len() {
                    joint_total = joint_total.max(skin_joints.len());
                    let mut skin_obj = json!({ "joints": skin_joints });
                    if bind_poses_copy.len() == skin_joints.len() {
                        let mut ib_bytes = Vec::with_capacity(bind_poses_copy.len() * 64);
                        for bp in bind_poses_copy {
                            for f in unity_mat4_to_gltf(bp) {
                                ib_bytes.extend_from_slice(&f.to_le_bytes());
                            }
                        }
                        let ibm_acc =
                            b.push_accessor(&ib_bytes, None, 5126, "MAT4", skin_joints.len(), None);
                        skin_obj["inverseBindMatrices"] = json!(ibm_acc);
                    }
                    let skin_idx = b.skins.len();
                    b.skins.push(skin_obj);
                    b.nodes[node_idx]["skin"] = json!(skin_idx);
                }
            }
        } else if let Some((mf_ci, mesh_pptr)) = mf_by_go.get(&go_key) {
            let Some((m_ci, m_obj)) = ws.resolve_pptr(*mf_ci, *mesh_pptr) else {
                continue;
            };
            let mat_idxs: Vec<usize> = mr_by_go
                .get(&go_key)
                .map(|(mr_ci, mr)| {
                    mr.base
                        .materials
                        .iter()
                        .filter_map(|&mp| resolve_mat(&mut b, *mr_ci, mp))
                        .collect()
                })
                .unwrap_or_default();
            let cache_k = (m_ci, m_obj.path_id, mat_idxs.clone());
            let glb_mesh_idx = if let Some(&cached) = mesh_cache.get(&cache_k) {
                cached
            } else {
                let Ok(umesh) =
                    UnityMesh::parse(&ws.files[m_ci].sf, &ws.files[m_ci].raw, m_obj, Some(ws))
                else {
                    continue;
                };
                let res = b.append_mesh(&umesh, &mat_idxs)?;
                mesh_cache.insert(cache_k, res);
                if res.is_some() {
                    mesh_exported += 1;
                }
                res
            };
            if let Some(m_idx) = glb_mesh_idx {
                b.nodes[node_idx]["mesh"] = json!(m_idx);
                if let Some(mm) = b.mesh_morphs.get(m_idx).filter(|m| m.count > 0) {
                    node_morphs.insert(node_idx, mm.clone());
                }
            }
        }
    }

    if mesh_exported == 0 {
        return Err(OzError::InvalidFormat(
            "No exportable meshes matched scene hierarchy".into(),
        ));
    }

    // Attach AnimationClip objects (class_id == 74) onto glTF 2.0 `animations[]`
    let has_anim_objs = ws
        .files
        .iter()
        .any(|cab| cab.sf.objects.iter().any(|o| o.class_id == 74));
    if has_anim_objs {
        let tos = build_workspace_tos(ws, false);
        let mut parsed_clips = Vec::new();
        for cab in &ws.files {
            for obj in &cab.sf.objects {
                if obj.class_id == 74 {
                    if let Ok(clip) =
                        UnityAnimationClip::parse(&cab.sf, &cab.raw, obj, Some(ws), &tos)
                    {
                        if clip.has_curves() {
                            parsed_clips.push(clip);
                        }
                    }
                }
            }
        }
        if !filter_lc.is_empty() {
            let matching: Vec<_> = parsed_clips
                .iter()
                .filter(|c| c.name.to_ascii_lowercase().contains(&filter_lc))
                .cloned()
                .collect();
            if !matching.is_empty() {
                parsed_clips = matching;
            }
        }
        for clip in &parsed_clips {
            append_clip_to_glb(&mut b, clip, &path_index, &root_nodes, &node_morphs);
        }
    }

    let animation_count = b.animations.len();
    let node_count = b.nodes.len();
    let glb = b.finish(root_nodes)?;
    Ok(GlbSceneResult {
        glb,
        mesh_count: mesh_exported,
        texture_count: tex_exported,
        node_count,
        joint_count: joint_total,
        animation_count,
    })
}

fn resolve_anim_node(idx: &NodePathIndex, root_nodes: &[usize], path_hash: u32) -> Option<usize> {
    if path_hash == 0 {
        return (root_nodes.len() == 1).then_some(root_nodes[0]);
    }
    idx.exact
        .get(&path_hash)
        .copied()
        .or_else(|| idx.fallback.get(&path_hash).copied())
        .or_else(|| idx.leaf.get(&path_hash).and_then(|v| *v))
}

#[inline]
fn unity_euler_deg_to_gltf_quat([dx, dy, dz]: [f32; 3]) -> [f32; 4] {
    let half_d = std::f32::consts::PI / 360.0;
    let rx = (if dx.is_finite() { dx } else { 0.0 }) * half_d;
    let ry = (if dy.is_finite() { dy } else { 0.0 }) * half_d;
    let rz = (if dz.is_finite() { dz } else { 0.0 }) * half_d;
    let (sx, cx) = rx.sin_cos();
    let (sy, cy) = ry.sin_cos();
    let (sz, cz) = rz.sin_cos();
    let q = [
        cy * sx * cz + sy * cx * sz,
        -(sy * cx * cz - cy * sx * sz),
        -(cy * cx * sz - sy * sx * cz),
        cy * cx * cz + sy * sx * sz,
    ];
    let len = (q[0] * q[0] + q[1] * q[1] + q[2] * q[2] + q[3] * q[3]).sqrt();
    if len > 1e-12 {
        [q[0] / len, q[1] / len, q[2] / len, q[3] / len]
    } else {
        [0.0, 0.0, 0.0, 1.0]
    }
}

fn push_time_accessor(
    b: &mut GlbBuilder,
    cache: &mut HashMap<Vec<u32>, usize>,
    times: &[f32],
) -> usize {
    let key: Vec<u32> = times.iter().map(|t| t.to_bits()).collect();
    if let Some(&acc) = cache.get(&key) {
        return acc;
    }
    let mut bytes = Vec::with_capacity(times.len() * 4);
    for &t in times {
        bytes.extend_from_slice(&t.to_le_bytes());
    }
    let mn = times.first().copied().unwrap_or(0.0);
    let mx = times.last().copied().unwrap_or(mn).max(mn);
    let acc = b.push_scalar_accessor(&bytes, times.len(), Some((mn, mx)));
    cache.insert(key, acc);
    acc
}

fn sanitize_vec3_samples(
    times: &[f32],
    values: &[[f32; 3]],
    flip_x: bool,
    fallback: f32,
) -> (Vec<f32>, Vec<[f32; 3]>) {
    let mut out_t = Vec::with_capacity(times.len());
    let mut out_v = Vec::with_capacity(values.len());
    let mut prev_t = -1.0f32;
    for (&t, &[x, y, z]) in times.iter().zip(values.iter()) {
        if !t.is_finite() || t < 0.0 || (!out_t.is_empty() && t <= prev_t + 1e-7) {
            continue;
        }
        let vx = if x.is_finite() {
            if flip_x {
                -x
            } else {
                x
            }
        } else {
            fallback
        };
        let vy = if y.is_finite() { y } else { fallback };
        let vz = if z.is_finite() { z } else { fallback };
        prev_t = t;
        out_t.push(t);
        out_v.push([vx, vy, vz]);
    }
    (out_t, out_v)
}

#[allow(clippy::too_many_arguments)]
fn push_vec3_channel(
    b: &mut GlbBuilder,
    time_cache: &mut HashMap<Vec<u32>, usize>,
    samplers: &mut Vec<Value>,
    channels: &mut Vec<Value>,
    seen: &mut HashSet<(usize, &'static str)>,
    node_idx: usize,
    path: &'static str,
    times: &[f32],
    values: &[[f32; 3]],
) {
    if times.is_empty() || !seen.insert((node_idx, path)) {
        return;
    }
    let in_acc = push_time_accessor(b, time_cache, times);
    let mut bytes = Vec::with_capacity(values.len() * 12);
    for &[x, y, z] in values {
        bytes.extend_from_slice(&x.to_le_bytes());
        bytes.extend_from_slice(&y.to_le_bytes());
        bytes.extend_from_slice(&z.to_le_bytes());
    }
    let out_acc = b.push_accessor(&bytes, None, 5126, "VEC3", values.len(), None);
    let samp_idx = samplers.len();
    samplers.push(json!({ "input": in_acc, "interpolation": "LINEAR", "output": out_acc }));
    channels.push(json!({ "sampler": samp_idx, "target": { "node": node_idx, "path": path } }));
}

#[allow(clippy::too_many_arguments)]
fn push_quat_channel(
    b: &mut GlbBuilder,
    time_cache: &mut HashMap<Vec<u32>, usize>,
    samplers: &mut Vec<Value>,
    channels: &mut Vec<Value>,
    seen: &mut HashSet<(usize, &'static str)>,
    node_idx: usize,
    times: &[f32],
    quats_gltf: &[[f32; 4]],
) {
    if times.is_empty() || !seen.insert((node_idx, "rotation")) {
        return;
    }
    let in_acc = push_time_accessor(b, time_cache, times);
    let mut bytes = Vec::with_capacity(quats_gltf.len() * 16);
    for &q in quats_gltf {
        bytes.extend_from_slice(&q[0].to_le_bytes());
        bytes.extend_from_slice(&q[1].to_le_bytes());
        bytes.extend_from_slice(&q[2].to_le_bytes());
        bytes.extend_from_slice(&q[3].to_le_bytes());
    }
    let out_acc = b.push_accessor(&bytes, None, 5126, "VEC4", quats_gltf.len(), None);
    let samp_idx = samplers.len();
    samplers.push(json!({ "input": in_acc, "interpolation": "LINEAR", "output": out_acc }));
    channels
        .push(json!({ "sampler": samp_idx, "target": { "node": node_idx, "path": "rotation" } }));
}

fn sample_scalar_linear(times: &[f32], vals: &[f32], t: f32) -> f32 {
    if times.is_empty() || vals.is_empty() {
        return 0.0;
    }
    if times.len() == 1 || t <= times[0] {
        return vals[0];
    }
    let last = times.len() - 1;
    if t >= times[last] {
        return vals[last];
    }
    let idx = times
        .partition_point(|&x| x <= t)
        .saturating_sub(1)
        .min(last - 1);
    let dt = times[idx + 1] - times[idx];
    let a = if dt > 1e-6 {
        (t - times[idx]) / dt
    } else {
        0.0
    };
    vals[idx] * (1.0 - a) + vals[idx + 1] * a
}

fn append_clip_to_glb(
    b: &mut GlbBuilder,
    clip: &UnityAnimationClip,
    path_index: &NodePathIndex,
    root_nodes: &[usize],
    node_morphs: &HashMap<usize, MorphTargetLookup>,
) {
    let mut samplers = Vec::new();
    let mut channels = Vec::new();
    let mut time_cache: HashMap<Vec<u32>, usize> = HashMap::new();
    let mut seen: HashSet<(usize, &'static str)> = HashSet::new();

    for c in &clip.position_curves {
        let Some(node_idx) = resolve_anim_node(path_index, root_nodes, c.path_hash) else {
            continue;
        };
        let (t, v) = sanitize_vec3_samples(&c.times, &c.values, true, 0.0);
        push_vec3_channel(
            b,
            &mut time_cache,
            &mut samplers,
            &mut channels,
            &mut seen,
            node_idx,
            "translation",
            &t,
            &v,
        );
    }

    for c in &clip.rotation_curves {
        let Some(node_idx) = resolve_anim_node(path_index, root_nodes, c.path_hash) else {
            continue;
        };
        let mut out_t = Vec::with_capacity(c.times.len());
        let mut out_q = Vec::with_capacity(c.values.len());
        let mut prev_t = -1.0f32;
        let mut prev_q = [0.0f32, 0.0, 0.0, 1.0];
        for (&t, &[x, y, z, w]) in c.times.iter().zip(c.values.iter()) {
            if !t.is_finite() || t < 0.0 || (!out_t.is_empty() && t <= prev_t + 1e-7) {
                continue;
            }
            let mut q = if x.is_finite() && y.is_finite() && z.is_finite() && w.is_finite() {
                [x, -y, -z, w]
            } else {
                [0.0, 0.0, 0.0, 1.0]
            };
            let len = (q[0] * q[0] + q[1] * q[1] + q[2] * q[2] + q[3] * q[3]).sqrt();
            if len > 1e-12 {
                for v in &mut q {
                    *v /= len;
                }
            } else {
                q = [0.0, 0.0, 0.0, 1.0];
            }
            if !out_q.is_empty()
                && (q[0] * prev_q[0] + q[1] * prev_q[1] + q[2] * prev_q[2] + q[3] * prev_q[3]) < 0.0
            {
                for v in &mut q {
                    *v = -*v;
                }
            }
            prev_t = t;
            prev_q = q;
            out_t.push(t);
            out_q.push(q);
        }
        push_quat_channel(
            b,
            &mut time_cache,
            &mut samplers,
            &mut channels,
            &mut seen,
            node_idx,
            &out_t,
            &out_q,
        );
    }

    for c in &clip.euler_curves {
        let Some(node_idx) = resolve_anim_node(path_index, root_nodes, c.path_hash) else {
            continue;
        };
        if seen.contains(&(node_idx, "rotation")) {
            continue;
        }
        let mut out_t = Vec::with_capacity(c.times.len());
        let mut out_q = Vec::with_capacity(c.values.len());
        let mut prev_t = -1.0f32;
        let mut prev_q = [0.0f32, 0.0, 0.0, 1.0];
        for (&t, &deg) in c.times.iter().zip(c.values.iter()) {
            if !t.is_finite() || t < 0.0 || (!out_t.is_empty() && t <= prev_t + 1e-7) {
                continue;
            }
            let mut q = unity_euler_deg_to_gltf_quat(deg);
            if !out_q.is_empty()
                && (q[0] * prev_q[0] + q[1] * prev_q[1] + q[2] * prev_q[2] + q[3] * prev_q[3]) < 0.0
            {
                for v in &mut q {
                    *v = -*v;
                }
            }
            prev_t = t;
            prev_q = q;
            out_t.push(t);
            out_q.push(q);
        }
        push_quat_channel(
            b,
            &mut time_cache,
            &mut samplers,
            &mut channels,
            &mut seen,
            node_idx,
            &out_t,
            &out_q,
        );
    }

    for c in &clip.scale_curves {
        let Some(node_idx) = resolve_anim_node(path_index, root_nodes, c.path_hash) else {
            continue;
        };
        let (t, v) = sanitize_vec3_samples(&c.times, &c.values, false, 1.0);
        push_vec3_channel(
            b,
            &mut time_cache,
            &mut samplers,
            &mut channels,
            &mut seen,
            node_idx,
            "scale",
            &t,
            &v,
        );
    }

    // Group BlendShape float curves (`custom_type == 20`) by target node
    let mut bs_by_node: HashMap<usize, Vec<(usize, &crate::anim::FloatCurve)>> = HashMap::new();
    for fc in &clip.float_curves {
        if fc.custom_type != 20 || fc.times.is_empty() {
            continue;
        }
        let Some(node_idx) = resolve_anim_node(path_index, root_nodes, fc.path_hash) else {
            continue;
        };
        let Some(morph) = node_morphs.get(&node_idx) else {
            continue;
        };
        if let Some(&tgt_idx) = morph.by_crc.get(&fc.attribute_hash) {
            bs_by_node.entry(node_idx).or_default().push((tgt_idx, fc));
        }
    }

    let mut morph_nodes: Vec<usize> = bs_by_node.keys().copied().collect();
    morph_nodes.sort_unstable();
    for node_idx in morph_nodes {
        if !seen.insert((node_idx, "weights")) {
            continue;
        }
        let Some(morph) = node_morphs.get(&node_idx) else {
            continue;
        };
        let entries = &bs_by_node[&node_idx];
        let mut all_t: Vec<f32> = Vec::new();
        for &(_, fc) in entries {
            for &t in &fc.times {
                if t.is_finite() && t >= 0.0 {
                    all_t.push(t);
                }
            }
        }
        all_t.sort_by(|a, b| a.total_cmp(b));
        let mut merged_t = Vec::with_capacity(all_t.len());
        for t in all_t {
            if merged_t.last().is_none_or(|&prev| t > prev + 1e-6) {
                merged_t.push(t);
            }
        }
        if merged_t.is_empty() {
            continue;
        }

        let norm_entries: Vec<(usize, &[f32], Vec<f32>)> = entries
            .iter()
            .map(|&(tgt_idx, fc)| {
                let max_abs = fc
                    .values
                    .iter()
                    .copied()
                    .filter(|v| v.is_finite())
                    .fold(0.0f32, |m, v| m.max(v.abs()));
                let div = if max_abs > 1.5 { 100.0 } else { 1.0 };
                let vals = fc
                    .values
                    .iter()
                    .map(|&v| {
                        if v.is_finite() {
                            (v / div).clamp(0.0, 1.0)
                        } else {
                            0.0
                        }
                    })
                    .collect();
                (tgt_idx, fc.times.as_slice(), vals)
            })
            .collect();

        let in_acc = push_time_accessor(b, &mut time_cache, &merged_t);
        let mut w_bytes = Vec::with_capacity(merged_t.len() * morph.count * 4);
        let mut row = vec![0.0f32; morph.count];
        for &t in &merged_t {
            row.fill(0.0);
            for (tgt_idx, fc_t, fc_v) in &norm_entries {
                if *tgt_idx < morph.count {
                    row[*tgt_idx] = sample_scalar_linear(fc_t, fc_v, t);
                }
            }
            for &w in &row {
                w_bytes.extend_from_slice(&w.to_le_bytes());
            }
        }
        let out_acc = b.push_scalar_accessor(&w_bytes, merged_t.len() * morph.count, None);
        let samp_idx = samplers.len();
        samplers.push(json!({ "input": in_acc, "interpolation": "LINEAR", "output": out_acc }));
        channels.push(json!({
            "sampler": samp_idx,
            "target": { "node": node_idx, "path": "weights" },
        }));
    }

    if !channels.is_empty() {
        b.animations.push(json!({
            "name": clip.name,
            "samplers": samplers,
            "channels": channels,
        }));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exports_valid_obj_and_glb_with_morph_target() {
        let mesh = UnityMesh {
            path_id: 1,
            name: "Tri".into(),
            sub_meshes: vec![SubMesh {
                first_byte: 0,
                index_count: 3,
                topology: 0,
                triangle_count: 1,
                base_vertex: 0,
                first_vertex: 0,
                vertex_count: 3,
            }],
            vertices: vec![[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]],
            normals: vec![[0.0, 0.0, 1.0]; 3],
            tangents: Vec::new(),
            colors: Vec::new(),
            uv0: vec![[0.0, 0.0], [1.0, 0.0], [0.0, 1.0]],
            uv1: Vec::new(),
            joints: Vec::new(),
            weights: Vec::new(),
            bind_poses: Vec::new(),
            bone_name_hashes: Vec::new(),
            indices: vec![0, 1, 2],
            blend_shapes: vec![BlendShapeDelta {
                name: "Smile".into(),
                position_deltas: vec![[0.0, 0.1, 0.0]; 3],
                normal_deltas: Vec::new(),
            }],
        };

        let obj = export_mesh_obj(&mesh);
        assert!(obj.contains("v -1.000000 0.000000 0.000000"));
        assert!(obj.contains("f 1/1/1 3/3/3 2/2/2"));

        let glb = export_mesh_glb(
            &mesh,
            &[GlbMaterialInput {
                name: "Mat0".into(),
                png_rgba: None,
                base_color: [1.0, 1.0, 1.0, 1.0],
            }],
        )
        .unwrap();
        assert_eq!(&glb[0..4], b"glTF");
        let version = u32::from_le_bytes(glb[4..8].try_into().unwrap());
        let total_len = u32::from_le_bytes(glb[8..12].try_into().unwrap()) as usize;
        assert_eq!(version, 2);
        assert_eq!(total_len, glb.len());

        let json_len = u32::from_le_bytes(glb[12..16].try_into().unwrap()) as usize;
        assert_eq!(&glb[16..20], &0x4E4F534Au32.to_le_bytes());
        let doc: Value = serde_json::from_slice(&glb[20..20 + json_len]).unwrap();
        assert_eq!(doc["asset"]["version"], "2.0");
        assert_eq!(
            doc["meshes"][0]["primitives"][0]["targets"][0]["POSITION"],
            3
        );
    }

    #[test]
    fn glb_builder_embeds_gltf_animations_with_scalar_min_max() {
        let mut b = GlbBuilder::default();
        b.nodes.push(json!({ "name": "Root" }));
        b.nodes.push(json!({ "name": "BoneA", "mesh": 0 }));
        b.meshes.push(json!({
            "name": "Face",
            "primitives": [{ "attributes": {}, "mode": 4 }],
            "weights": [0.0, 0.0],
        }));

        let bone_hash = unity_crc32("BoneA");
        let smile_hash = unity_crc32("Smile");
        let mut path_idx = NodePathIndex::default();
        path_idx.exact.insert(bone_hash, 1);

        let mut morphs = HashMap::new();
        let mut by_crc = HashMap::new();
        by_crc.insert(smile_hash, 0);
        morphs.insert(1, MorphTargetLookup { count: 2, by_crc });

        let clip = UnityAnimationClip {
            name: "Idle".into(),
            sample_rate: 30.0,
            start_time: 0.0,
            stop_time: 0.5,
            loop_time: true,
            duration: 0.5,
            position_curves: vec![crate::anim::Vec3Curve {
                path_hash: bone_hash,
                path: "BoneA".into(),
                times: vec![0.0, 0.5],
                values: vec![[1.0, 2.0, 3.0], [2.0, 2.0, 3.0]],
            }],
            rotation_curves: vec![crate::anim::QuatCurve {
                path_hash: bone_hash,
                path: "BoneA".into(),
                times: vec![0.0, 0.5],
                values: vec![[0.0, 0.0, 0.0, 1.0], [0.0, 1.0, 0.0, 0.0]],
            }],
            float_curves: vec![crate::anim::FloatCurve {
                path_hash: bone_hash,
                path: "BoneA".into(),
                attribute_hash: smile_hash,
                attribute: "blendShape.Smile".into(),
                class_id: 137,
                custom_type: 20,
                times: vec![0.0, 0.5],
                values: vec![0.0, 100.0],
            }],
            ..Default::default()
        };

        append_clip_to_glb(&mut b, &clip, &path_idx, &[0], &morphs);
        let glb = b.finish(vec![0]).unwrap();
        let json_len = u32::from_le_bytes(glb[12..16].try_into().unwrap()) as usize;
        let doc: Value = serde_json::from_slice(&glb[20..20 + json_len]).unwrap();
        assert_eq!(doc["animations"].as_array().unwrap().len(), 1);
        let anim = &doc["animations"][0];
        assert_eq!(anim["name"], "Idle");
        assert_eq!(anim["channels"].as_array().unwrap().len(), 3);
        let input_acc = anim["samplers"][0]["input"].as_u64().unwrap() as usize;
        assert_eq!(doc["accessors"][input_acc]["min"], json!([0.0]));
        assert_eq!(doc["accessors"][input_acc]["max"], json!([0.5]));
        assert_eq!(doc["accessors"][input_acc]["count"], 2);
        let weight_out_acc = anim["samplers"][2]["output"].as_u64().unwrap() as usize;
        assert_eq!(doc["accessors"][weight_out_acc]["count"], 4);
    }
}
