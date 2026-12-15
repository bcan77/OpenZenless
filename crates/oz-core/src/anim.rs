//! Pure-Rust Unity `AnimationClip` (`class_id == 74`) + HoYo ACL v2 (`ZZZACLClip`) decoder.
//!
//! Decodes ZZZ 3.x/4.x `AnimationClip` objects into keyframes (ACL v2 transform + scalar tracks,
//! `StreamedClip`, `DenseClip`, `ConstantClip`, and legacy curves) and exports either OpenZenless
//! / Unity YAML `.anim` files or glTF 2.0 `animations[]` tracks.

use std::collections::{HashMap, HashSet};
use std::fmt::Write as _;

use oz_acl::decompress_zzz_acl;

use crate::mesh::UnityMesh;
use crate::unity::{
    read_named_object_header, BinReader, PPtr, SerializedFile, StreamingInfo, UnityGameObject,
    UnityObjectInfo, UnityTransform, UnityWorkspace,
};
use crate::{OzError, Result};

const CRC32_TABLE: [u32; 256] = {
    let mut tbl = [0u32; 256];
    let mut i = 0usize;
    while i < 256 {
        let mut r = i as u32;
        let mut j = 0;
        while j < 8 {
            r = if (r & 1) != 0 {
                (r >> 1) ^ 0xEDB8_8320
            } else {
                r >> 1
            };
            j += 1;
        }
        tbl[i] = r;
        i += 1;
    }
    tbl
};

/// Compute Unity's IEEE 802.3 CRC32 path/attribute digest (`0xEDB88320`).
#[inline]
pub fn unity_crc32(text: &str) -> u32 {
    let mut h = 0xFFFF_FFFFu32;
    for &b in text.as_bytes() {
        h = CRC32_TABLE[((h ^ u32::from(b)) & 0xFF) as usize] ^ (h >> 8);
    }
    h ^ 0xFFFF_FFFF
}

/// Vector3 keyframe curve (`m_PositionCurves`, `m_ScaleCurves`, or `m_EulerCurves`).
#[derive(Debug, Clone, Default)]
pub struct Vec3Curve {
    pub path_hash: u32,
    pub path: String,
    pub times: Vec<f32>,
    pub values: Vec<[f32; 3]>,
}

/// Quaternion keyframe curve (`m_RotationCurves`) in Unity `[x, y, z, w]` order.
#[derive(Debug, Clone, Default)]
pub struct QuatCurve {
    pub path_hash: u32,
    pub path: String,
    pub times: Vec<f32>,
    pub values: Vec<[f32; 4]>,
}

/// Scalar float keyframe curve (`m_FloatCurves`, including BlendShape & Animator muscles).
#[derive(Debug, Clone, Default)]
pub struct FloatCurve {
    pub path_hash: u32,
    pub path: String,
    pub attribute_hash: u32,
    pub attribute: String,
    pub class_id: i32,
    pub custom_type: u8,
    pub times: Vec<f32>,
    pub values: Vec<f32>,
}

/// Unity `GenericBinding` entry mapping curve indices to target GameObject/component properties.
#[derive(Debug, Clone)]
pub struct GenericBinding {
    pub path: u32,
    pub attribute: u32,
    pub script: PPtr,
    pub type_id: i32,
    pub custom_type: u8,
    pub is_pptr_curve: u8,
    pub is_int_curve: u8,
}

impl GenericBinding {
    /// Number of flat scalar channels consumed by this binding.
    #[inline]
    pub fn dimension(&self) -> usize {
        if self.type_id == 4 {
            match self.attribute {
                1 | 3 | 4 => 3,
                2 => 4,
                _ => 1,
            }
        } else {
            1
        }
    }
}

/// Workspace CRC32 lookup table mapping hashed bone paths and blend-shape names back to strings.
#[derive(Debug, Clone, Default)]
pub struct WorkspaceTos {
    pub paths: HashMap<u32, String>,
    pub blend_shapes: HashMap<u32, String>,
}

/// Decoded Unity `AnimationClip` (`class_id == 74`).
#[derive(Debug, Clone, Default)]
pub struct UnityAnimationClip {
    pub name: String,
    pub sample_rate: f32,
    pub start_time: f32,
    pub stop_time: f32,
    pub loop_time: bool,
    pub duration: f32,
    pub has_acl: bool,
    pub bindings: Vec<GenericBinding>,
    pub rotation_curves: Vec<QuatCurve>,
    pub euler_curves: Vec<Vec3Curve>,
    pub position_curves: Vec<Vec3Curve>,
    pub scale_curves: Vec<Vec3Curve>,
    pub float_curves: Vec<FloatCurve>,
}

/// Collect bone-hierarchy CRC32 -> path mappings (and optionally mesh blend-shape names) across `ws`.
pub fn build_workspace_tos(ws: &UnityWorkspace, collect_blend_shapes: bool) -> WorkspaceTos {
    let mut paths = HashMap::new();
    paths.insert(0, String::new());
    let mut fallback: HashMap<u32, String> = HashMap::new();
    let mut blend_shapes = HashMap::new();

    let mut go_map: HashMap<(usize, i64), UnityGameObject> = HashMap::new();
    let mut tr_map: HashMap<(usize, i64), UnityTransform> = HashMap::new();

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
                43 if collect_blend_shapes => {
                    if let Ok(umesh) = UnityMesh::parse(&cab.sf, &cab.raw, obj, Some(ws)) {
                        for bs in umesh.blend_shapes {
                            if !bs.name.is_empty() {
                                blend_shapes.entry(unity_crc32(&bs.name)).or_insert(bs.name);
                            }
                        }
                    }
                }
                _ => {}
            }
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn walk_tos(
        ci: usize,
        tr_pid: i64,
        rel_prefix: Option<&str>,
        full_prefix: &str,
        is_root: bool,
        ws: &UnityWorkspace,
        tr_map: &HashMap<(usize, i64), UnityTransform>,
        go_map: &HashMap<(usize, i64), UnityGameObject>,
        paths: &mut HashMap<u32, String>,
        fallback: &mut HashMap<u32, String>,
        visited: &mut HashSet<(usize, i64)>,
    ) {
        if !visited.insert((ci, tr_pid)) {
            return;
        }
        let Some(tr) = tr_map.get(&(ci, tr_pid)) else {
            return;
        };
        let go_name = ws
            .resolve_pptr(ci, tr.game_object)
            .and_then(|(gci, gobj)| go_map.get(&(gci, gobj.path_id)))
            .map(|go| go.name.clone())
            .unwrap_or_default();

        let full_path = if full_prefix.is_empty() {
            go_name.clone()
        } else {
            format!("{full_prefix}/{go_name}")
        };

        let cur_rel = if is_root {
            String::new()
        } else if let Some(pref) = rel_prefix {
            if pref.is_empty() {
                go_name.clone()
            } else {
                format!("{pref}/{go_name}")
            }
        } else {
            full_path.clone()
        };

        if !cur_rel.is_empty() {
            paths
                .entry(unity_crc32(&cur_rel))
                .or_insert_with(|| cur_rel.clone());
            // Also register sub-paths stripped from an outer wrapper node (e.g. `Model/Bip001/...`)
            let mut rest = cur_rel.as_str();
            while let Some((_, tail)) = rest.split_once('/') {
                fallback
                    .entry(unity_crc32(tail))
                    .or_insert_with(|| tail.to_string());
                rest = tail;
            }
        }
        if !full_path.is_empty() {
            fallback
                .entry(unity_crc32(&full_path))
                .or_insert_with(|| full_path.clone());
        }

        let next_rel = if is_root { "" } else { cur_rel.as_str() };
        for &ch_pptr in &tr.children {
            if let Some((c_ci, c_obj)) = ws.resolve_pptr(ci, ch_pptr) {
                walk_tos(
                    c_ci,
                    c_obj.path_id,
                    Some(next_rel),
                    &full_path,
                    false,
                    ws,
                    tr_map,
                    go_map,
                    paths,
                    fallback,
                    visited,
                );
            }
        }
    }

    let mut roots: Vec<(usize, i64)> = tr_map
        .iter()
        .filter(|(_, tr)| tr.father.is_null())
        .map(|(&k, _)| k)
        .collect();
    roots.sort();
    let mut visited = HashSet::new();
    for (ci, pid) in roots {
        walk_tos(
            ci,
            pid,
            None,
            "",
            true,
            ws,
            &tr_map,
            &go_map,
            &mut paths,
            &mut fallback,
            &mut visited,
        );
    }
    for (k, v) in fallback {
        paths.entry(k).or_insert(v);
    }

    WorkspaceTos {
        paths,
        blend_shapes,
    }
}

#[inline]
fn ver_ge(ver: [u32; 4], maj: u32, min: u32) -> bool {
    ver[0] > maj || (ver[0] == maj && ver[1] >= min)
}

#[inline]
fn skip_vec3(r: &mut BinReader<'_>, ver: [u32; 4]) -> Result<()> {
    r.skip(if ver_ge(ver, 5, 4) { 12 } else { 16 })
}

fn read_vec3_compat(r: &mut BinReader<'_>, ver: [u32; 4]) -> Result<[f32; 3]> {
    let v = r.read_vec3()?;
    if !ver_ge(ver, 5, 4) {
        let _w = r.read_f32()?;
    }
    Ok(v)
}

fn skip_xform(r: &mut BinReader<'_>, ver: [u32; 4]) -> Result<()> {
    skip_vec3(r, ver)?;
    r.skip(16)?; // quaternion
    skip_vec3(r, ver)
}

fn read_legacy_quat_curve(r: &mut BinReader<'_>, ver: [u32; 4]) -> Result<QuatCurve> {
    let num_keys = r.read_i32()?;
    if num_keys < 0 {
        return Err(OzError::InvalidFormat(
            "Negative RotationCurve key count".into(),
        ));
    }
    let mut times = Vec::with_capacity((num_keys as usize).min(16_384));
    let mut values = Vec::with_capacity((num_keys as usize).min(16_384));
    for _ in 0..num_keys {
        let time = r.read_f32()?;
        let val = r.read_vec4()?;
        let _in_slope = r.read_vec4()?;
        let _out_slope = r.read_vec4()?;
        if ver[0] >= 2018 {
            let _weighted_mode = r.read_i32()?;
            let _in_weight = r.read_vec4()?;
            let _out_weight = r.read_vec4()?;
        }
        times.push(time);
        values.push(val);
    }
    let _pre_inf = r.read_i32()?;
    let _post_inf = r.read_i32()?;
    if ver_ge(ver, 5, 3) {
        let _rot_order = r.read_i32()?;
    }
    let path = r.read_aligned_string()?;
    Ok(QuatCurve {
        path_hash: if path.is_empty() {
            0
        } else {
            unity_crc32(&path)
        },
        path,
        times,
        values,
    })
}

fn read_legacy_vec3_curve(r: &mut BinReader<'_>, ver: [u32; 4]) -> Result<Vec3Curve> {
    let num_keys = r.read_i32()?;
    if num_keys < 0 {
        return Err(OzError::InvalidFormat(
            "Negative Vector3Curve key count".into(),
        ));
    }
    let mut times = Vec::with_capacity((num_keys as usize).min(16_384));
    let mut values = Vec::with_capacity((num_keys as usize).min(16_384));
    for _ in 0..num_keys {
        let time = r.read_f32()?;
        let val = read_vec3_compat(r, ver)?;
        let _in_slope = read_vec3_compat(r, ver)?;
        let _out_slope = read_vec3_compat(r, ver)?;
        if ver[0] >= 2018 {
            let _weighted_mode = r.read_i32()?;
            let _in_weight = read_vec3_compat(r, ver)?;
            let _out_weight = read_vec3_compat(r, ver)?;
        }
        times.push(time);
        values.push(val);
    }
    let _pre_inf = r.read_i32()?;
    let _post_inf = r.read_i32()?;
    if ver_ge(ver, 5, 3) {
        let _rot_order = r.read_i32()?;
    }
    let path = r.read_aligned_string()?;
    Ok(Vec3Curve {
        path_hash: if path.is_empty() {
            0
        } else {
            unity_crc32(&path)
        },
        path,
        times,
        values,
    })
}

fn read_legacy_float_curve(
    r: &mut BinReader<'_>,
    ver: [u32; 4],
    sf_ver: u32,
) -> Result<FloatCurve> {
    let num_keys = r.read_i32()?;
    if num_keys < 0 {
        return Err(OzError::InvalidFormat(
            "Negative FloatCurve key count".into(),
        ));
    }
    let mut times = Vec::with_capacity((num_keys as usize).min(16_384));
    let mut values = Vec::with_capacity((num_keys as usize).min(16_384));
    for _ in 0..num_keys {
        let time = r.read_f32()?;
        let val = r.read_f32()?;
        let _in_slope = r.read_f32()?;
        let _out_slope = r.read_f32()?;
        if ver[0] >= 2018 {
            let _weighted_mode = r.read_i32()?;
            let _in_weight = r.read_f32()?;
            let _out_weight = r.read_f32()?;
        }
        times.push(time);
        values.push(val);
    }
    let _pre_inf = r.read_i32()?;
    let _post_inf = r.read_i32()?;
    if ver_ge(ver, 5, 3) {
        let _rot_order = r.read_i32()?;
    }
    let attribute = r.read_aligned_string()?;
    let path = r.read_aligned_string()?;
    let class_id = r.read_i32()?;
    let _script = r.read_pptr(sf_ver)?;
    if ver[0] == 2022 && ver[1] >= 2 {
        let _flags = r.read_i32()?;
    }
    let custom_type = if attribute.starts_with("blendShape.") {
        20
    } else {
        0
    };
    let attr_key = attribute.strip_prefix("blendShape.").unwrap_or(&attribute);
    Ok(FloatCurve {
        path_hash: if path.is_empty() {
            0
        } else {
            unity_crc32(&path)
        },
        path,
        attribute_hash: unity_crc32(attr_key),
        attribute,
        class_id,
        custom_type,
        times,
        values,
    })
}

fn skip_compressed_rot_curve(r: &mut BinReader<'_>) -> Result<()> {
    let _path = r.read_aligned_string()?;
    // PackedIntVector m_Times
    let _t_items = r.read_u32()?;
    let t_len = r.read_i32()?;
    if t_len < 0 {
        return Err(OzError::InvalidFormat("Negative PackedInt length".into()));
    }
    r.skip(t_len as usize)?;
    r.align4();
    let _t_bits = r.read_u8()?;
    r.align4();

    // PackedQuatVector m_Values
    let _q_items = r.read_u32()?;
    let q_len = r.read_i32()?;
    if q_len < 0 {
        return Err(OzError::InvalidFormat("Negative PackedQuat length".into()));
    }
    r.skip(q_len as usize)?;
    r.align4();

    // PackedFloatVector m_Slopes
    let _f_items = r.read_u32()?;
    let _f_range = r.read_f32()?;
    let _f_start = r.read_f32()?;
    let f_len = r.read_i32()?;
    if f_len < 0 {
        return Err(OzError::InvalidFormat("Negative PackedFloat length".into()));
    }
    r.skip(f_len as usize)?;
    r.align4();
    let _f_bits = r.read_u8()?;
    r.align4();

    let _pre_inf = r.read_i32()?;
    let _post_inf = r.read_i32()?;
    Ok(())
}

fn skip_human_pose(r: &mut BinReader<'_>, ver: [u32; 4]) -> Result<()> {
    skip_xform(r, ver)?; // m_RootX
    skip_vec3(r, ver)?; // m_LookAtPosition
    r.skip(16)?; // m_LookAtWeight (Vector4)

    let num_goals = r.read_i32()?;
    if num_goals < 0 {
        return Err(OzError::InvalidFormat(
            "Negative HumanPose goal count".into(),
        ));
    }
    for _ in 0..num_goals {
        skip_xform(r, ver)?;
        r.skip(8)?; // m_WeightT, m_WeightR
        if ver[0] >= 5 {
            skip_vec3(r, ver)?;
            r.skip(4)?; // m_HintWeightT
        }
    }

    // m_LeftHandPose & m_RightHandPose
    for _ in 0..2 {
        skip_xform(r, ver)?;
        let _dof = r.read_f32_array()?;
        r.skip(16)?; // m_Override, m_CloseOpen, m_InOut, m_Grab
    }

    let _dof_array = r.read_f32_array()?;
    if ver_ge(ver, 5, 2) {
        let num_tdof = r.read_i32()?;
        if num_tdof < 0 {
            return Err(OzError::InvalidFormat("Negative TDoF count".into()));
        }
        let stride = if ver_ge(ver, 5, 4) { 12usize } else { 16usize };
        r.skip((num_tdof as usize).saturating_mul(stride))?;
    }
    Ok(())
}

fn read_tail(
    r: &mut BinReader<'_>,
    ver: [u32; 4],
    short_index_array: bool,
) -> Result<(Vec<i32>, bool)> {
    let idx_len = r.read_i32()?;
    if idx_len < 0 {
        return Err(OzError::InvalidFormat(
            "Negative m_IndexArray length".into(),
        ));
    }
    let idx_cnt = idx_len as usize;
    let index_array: Vec<i32> = if short_index_array {
        if idx_cnt.saturating_mul(2) > r.remaining() {
            return Err(OzError::InvalidFormat(
                "i16 m_IndexArray out of bounds".into(),
            ));
        }
        let mut out = Vec::with_capacity(idx_cnt);
        for _ in 0..idx_cnt {
            out.push(i32::from(r.read_i16()?));
        }
        out
    } else {
        if idx_cnt.saturating_mul(4) > r.remaining() {
            return Err(OzError::InvalidFormat(
                "i32 m_IndexArray out of bounds".into(),
            ));
        }
        let mut out = Vec::with_capacity(idx_cnt);
        for _ in 0..idx_cnt {
            out.push(r.read_i32()?);
        }
        out
    };

    if !ver_ge(ver, 4, 3) {
        let _extra = r.read_i32_array()?;
    }

    let num_deltas = r.read_i32()?;
    if num_deltas < 0 || (num_deltas as usize).saturating_mul(8) > r.remaining() {
        return Err(OzError::InvalidFormat(
            "Invalid m_ValueArrayDelta count".into(),
        ));
    }
    r.skip((num_deltas as usize) * 8)?;

    if ver_ge(ver, 5, 3) {
        let ref_len = r.read_i32()?;
        if ref_len < 0 || (ref_len as usize).saturating_mul(4) > r.remaining() {
            return Err(OzError::InvalidFormat(
                "Invalid m_ValueArrayReferencePose count".into(),
            ));
        }
        r.skip((ref_len as usize) * 4)?;
    }

    let mut read_strict_bool = || -> Result<bool> {
        let b = r.read_u8()?;
        if b > 1 {
            return Err(OzError::InvalidFormat(
                "Non-boolean flag byte in ClipMuscleConstant".into(),
            ));
        }
        Ok(b != 0)
    };

    let _mirror = read_strict_bool()?;
    let loop_time = if ver_ge(ver, 4, 3) {
        read_strict_bool()?
    } else {
        false
    };
    let _loop_blend = read_strict_bool()?;
    let _loop_blend_orient = read_strict_bool()?;
    let _loop_blend_pos_y = read_strict_bool()?;
    let _loop_blend_pos_xz = read_strict_bool()?;
    if ver_ge(ver, 5, 5) {
        let _start_at_origin = read_strict_bool()?;
    }
    let _keep_orig_orient = read_strict_bool()?;
    let _keep_orig_pos_y = read_strict_bool()?;
    let _keep_orig_pos_xz = read_strict_bool()?;
    let _height_from_feet = read_strict_bool()?;
    // ZZZ custom boolean before final 4-byte alignment
    let _reduced_delta_value = read_strict_bool()?;
    r.align4();

    Ok((index_array, loop_time))
}

fn try_read_tail(r: &mut BinReader<'_>, ver: [u32; 4], short_index_array: bool) -> Option<bool> {
    let Ok((indices, loop_time)) = read_tail(r, ver, short_index_array) else {
        return None;
    };
    if !indices.iter().all(|&x| (-1..=65_535).contains(&x)) {
        return None;
    }
    // Sanity check upcoming m_ClipBindingConstant count if remaining bytes allow.
    if ver_ge(ver, 4, 3) && r.remaining() >= 4 {
        let save = r.pos;
        if let Ok(nb) = r.read_i32() {
            r.pos = save;
            if !(0..=1_000_000).contains(&nb) {
                return None;
            }
        }
    }
    Some(loop_time)
}

#[derive(Debug, Clone)]
struct BindingRange {
    start_curve: usize,
    end_curve: usize,
    binding_idx: usize,
}

fn build_binding_ranges(bindings: &[GenericBinding]) -> Vec<BindingRange> {
    let mut ranges = Vec::with_capacity(bindings.len());
    let mut cur = 0usize;
    for (idx, b) in bindings.iter().enumerate() {
        let dim = b.dimension().max(1);
        ranges.push(BindingRange {
            start_curve: cur,
            end_curve: cur + dim,
            binding_idx: idx,
        });
        cur += dim;
    }
    ranges
}

fn find_binding<'a>(
    bindings: &'a [GenericBinding],
    ranges: &[BindingRange],
    curve_index: usize,
) -> Option<&'a GenericBinding> {
    let pos = ranges.partition_point(|rg| rg.end_curve <= curve_index);
    let rg = ranges.get(pos)?;
    if curve_index >= rg.start_curve && curve_index < rg.end_curve {
        bindings.get(rg.binding_idx)
    } else {
        None
    }
}

#[inline]
fn resolve_path(tos: &WorkspaceTos, hash: u32) -> String {
    if let Some(p) = tos.paths.get(&hash) {
        return p.clone();
    }
    if hash == 0 {
        String::new()
    } else {
        format!("path_{hash}")
    }
}

fn resolve_float_attribute(binding: &GenericBinding, tos: &WorkspaceTos) -> String {
    match binding.custom_type {
        20 => {
            // BindingCustomType.BlendShape
            if let Some(name) = tos.blend_shapes.get(&binding.attribute) {
                format!("blendShape.{name}")
            } else {
                format!("blendShape.{}", binding.attribute)
            }
        }
        8 => format!("muscle_{}", binding.attribute),
        22 => format!("material.{}", binding.attribute),
        0 if binding.type_id == 1 => {
            if binding.attribute == unity_crc32("m_IsActive") {
                "m_IsActive".to_string()
            } else {
                format!("missed_{}", binding.attribute)
            }
        }
        0 if binding.type_id == 114 => format!("script_{}", binding.attribute),
        _ => format!("typetree_{}", binding.attribute),
    }
}

#[derive(Default)]
struct CurveAccum {
    rot: HashMap<u32, QuatCurve>,
    euler: HashMap<u32, Vec3Curve>,
    pos: HashMap<u32, Vec3Curve>,
    scale: HashMap<u32, Vec3Curve>,
    float_curves: HashMap<(u32, u32, i32, u8), FloatCurve>,
}

impl CurveAccum {
    fn seed_from_legacy(&mut self, clip: &mut UnityAnimationClip) {
        for c in clip.rotation_curves.drain(..) {
            self.rot.insert(c.path_hash, c);
        }
        for c in clip.euler_curves.drain(..) {
            self.euler.insert(c.path_hash, c);
        }
        for c in clip.position_curves.drain(..) {
            self.pos.insert(c.path_hash, c);
        }
        for c in clip.scale_curves.drain(..) {
            self.scale.insert(c.path_hash, c);
        }
        for c in clip.float_curves.drain(..) {
            self.float_curves.insert(
                (c.path_hash, c.attribute_hash, c.class_id, c.custom_type),
                c,
            );
        }
    }

    fn push_transform(
        &mut self,
        tos: &WorkspaceTos,
        path_hash: u32,
        attr: u32,
        time: f32,
        vals: &[f32],
    ) {
        match attr {
            1 if vals.len() >= 3 => {
                let entry = self.pos.entry(path_hash).or_insert_with(|| Vec3Curve {
                    path_hash,
                    path: resolve_path(tos, path_hash),
                    ..Default::default()
                });
                entry.times.push(time);
                entry.values.push([vals[0], vals[1], vals[2]]);
            }
            2 if vals.len() >= 4 => {
                let entry = self.rot.entry(path_hash).or_insert_with(|| QuatCurve {
                    path_hash,
                    path: resolve_path(tos, path_hash),
                    ..Default::default()
                });
                entry.times.push(time);
                entry.values.push([vals[0], vals[1], vals[2], vals[3]]);
            }
            3 if vals.len() >= 3 => {
                let entry = self.scale.entry(path_hash).or_insert_with(|| Vec3Curve {
                    path_hash,
                    path: resolve_path(tos, path_hash),
                    ..Default::default()
                });
                entry.times.push(time);
                entry.values.push([vals[0], vals[1], vals[2]]);
            }
            4 if vals.len() >= 3 => {
                let entry = self.euler.entry(path_hash).or_insert_with(|| Vec3Curve {
                    path_hash,
                    path: resolve_path(tos, path_hash),
                    ..Default::default()
                });
                entry.times.push(time);
                entry.values.push([vals[0], vals[1], vals[2]]);
            }
            _ => {}
        }
    }

    fn push_float(&mut self, tos: &WorkspaceTos, binding: &GenericBinding, time: f32, value: f32) {
        if binding.is_pptr_curve != 0 {
            return;
        }
        let key = (
            binding.path,
            binding.attribute,
            binding.type_id,
            binding.custom_type,
        );
        let entry = self.float_curves.entry(key).or_insert_with(|| FloatCurve {
            path_hash: binding.path,
            path: resolve_path(tos, binding.path),
            attribute_hash: binding.attribute,
            attribute: resolve_float_attribute(binding, tos),
            class_id: binding.type_id,
            custom_type: binding.custom_type,
            times: Vec::new(),
            values: Vec::new(),
        });
        entry.times.push(time);
        entry.values.push(value);
    }

    fn finish_into(self, clip: &mut UnityAnimationClip) {
        clip.rotation_curves = self.rot.into_values().collect();
        clip.rotation_curves.sort_by(|a, b| a.path.cmp(&b.path));
        clip.euler_curves = self.euler.into_values().collect();
        clip.euler_curves.sort_by(|a, b| a.path.cmp(&b.path));
        clip.position_curves = self.pos.into_values().collect();
        clip.position_curves.sort_by(|a, b| a.path.cmp(&b.path));
        clip.scale_curves = self.scale.into_values().collect();
        clip.scale_curves.sort_by(|a, b| a.path.cmp(&b.path));
        clip.float_curves = self.float_curves.into_values().collect();
        clip.float_curves.sort_by(|a, b| {
            a.path
                .cmp(&b.path)
                .then_with(|| a.attribute.cmp(&b.attribute))
        });
    }
}

struct StreamedKey {
    index: i32,
    value: f32,
}

struct StreamedFrame {
    time: f32,
    keys: Vec<StreamedKey>,
}

fn parse_streamed_frames(words: &[u32]) -> Vec<StreamedFrame> {
    if words.is_empty() {
        return Vec::new();
    }
    let mut frames = Vec::new();
    let mut pos = 0usize;
    while pos + 2 <= words.len() {
        let time = f32::from_le_bytes(words[pos].to_le_bytes());
        let num_keys = i32::from_le_bytes(words[pos + 1].to_le_bytes());
        pos += 2;
        if num_keys < 0 {
            break;
        }
        let n = num_keys as usize;
        if pos + n * 5 > words.len() {
            break;
        }
        let mut keys = Vec::with_capacity(n);
        for _ in 0..n {
            let idx = i32::from_le_bytes(words[pos].to_le_bytes());
            // Hermite cubic coeffs [a, b, c, d]; value at keyframe is coeff[3]
            let val = f32::from_le_bytes(words[pos + 4].to_le_bytes());
            keys.push(StreamedKey {
                index: idx,
                value: val,
            });
            pos += 5;
        }
        frames.push(StreamedFrame { time, keys });
    }
    frames
}

fn split_zzz_acl_clip(clip_data: &[u8]) -> Result<(&[u8], &[u8])> {
    if clip_data.is_empty() {
        return Ok((&[], &[]));
    }
    if clip_data.len() < 4 {
        return Err(OzError::InvalidFormat(
            "ZZZ ACL transform header is truncated".into(),
        ));
    }
    let transform_size = u32::from_le_bytes(clip_data[0..4].try_into().unwrap()) as usize;
    if transform_size < 32 || transform_size > clip_data.len() {
        return Err(OzError::InvalidFormat(format!(
            "ZZZ ACL transform size ({transform_size}) invalid for {} byte buffer",
            clip_data.len()
        )));
    }
    let transform_data = &clip_data[..transform_size];
    let scalar_offset = (transform_size + 15) & !15;
    if scalar_offset > clip_data.len() {
        return Err(OzError::InvalidFormat(
            "ZZZ ACL scalar offset exceeds buffer".into(),
        ));
    }
    if scalar_offset == clip_data.len() {
        return Ok((transform_data, &[]));
    }
    if clip_data.len() - scalar_offset < 4 {
        return Err(OzError::InvalidFormat(
            "ZZZ ACL scalar header is truncated".into(),
        ));
    }
    let scalar_size = u32::from_le_bytes(
        clip_data[scalar_offset..scalar_offset + 4]
            .try_into()
            .unwrap(),
    ) as usize;
    if scalar_size < 32 || scalar_offset + scalar_size > clip_data.len() {
        return Err(OzError::InvalidFormat(format!(
            "ZZZ ACL scalar size ({scalar_size}) invalid at offset {scalar_offset}"
        )));
    }
    Ok((
        transform_data,
        &clip_data[scalar_offset..scalar_offset + scalar_size],
    ))
}

#[inline]
fn decode_slice_at(
    acc: &mut CurveAccum,
    tos: &WorkspaceTos,
    bindings: &[GenericBinding],
    ranges: &[BindingRange],
    binding_curve_idx: usize,
    time: f32,
    vals: &[f32],
) -> usize {
    let Some(binding) = find_binding(bindings, ranges, binding_curve_idx) else {
        return 1;
    };
    let dim = binding.dimension();
    if binding.type_id == 4 && vals.len() >= dim {
        acc.push_transform(tos, binding.path, binding.attribute, time, vals);
        dim
    } else if !vals.is_empty() {
        acc.push_float(tos, binding, time, vals[0]);
        1
    } else {
        1
    }
}

impl UnityAnimationClip {
    /// Parse and decompress a ZZZ `AnimationClip` (`class_id == 74`) from a loaded `SerializedFile`.
    pub fn parse(
        sf: &SerializedFile,
        raw: &[u8],
        info: &UnityObjectInfo,
        ws: Option<&UnityWorkspace>,
        tos: &WorkspaceTos,
    ) -> Result<Self> {
        let mut r = sf
            .object_reader(raw, info)
            .ok_or_else(|| OzError::InvalidFormat("AnimationClip offset out of bounds".into()))?;
        let name = read_named_object_header(&mut r, sf)?;
        let ver = sf.version_tuple;

        let _legacy = if ver[0] >= 5 {
            r.read_bool()?
        } else if ver[0] >= 4 {
            r.read_i32()? == 1
        } else {
            true
        };
        let _compressed = r.read_bool()?;
        if ver_ge(ver, 4, 3) {
            let _use_hq = r.read_bool()?;
        }
        r.align4();

        let mut clip = Self {
            name,
            sample_rate: 30.0,
            ..Default::default()
        };

        let mut acc = CurveAccum::default();

        // Legacy m_RotationCurves
        let num_rot = r.read_i32()?;
        if num_rot < 0 {
            return Err(OzError::InvalidFormat("Negative m_RotationCurves".into()));
        }
        for _ in 0..num_rot {
            clip.rotation_curves
                .push(read_legacy_quat_curve(&mut r, ver)?);
        }

        // m_CompressedRotationCurves
        let num_crot = r.read_i32()?;
        if num_crot < 0 {
            return Err(OzError::InvalidFormat(
                "Negative m_CompressedRotationCurves".into(),
            ));
        }
        for _ in 0..num_crot {
            skip_compressed_rot_curve(&mut r)?;
        }

        // m_EulerCurves
        if ver_ge(ver, 5, 3) {
            let num_eul = r.read_i32()?;
            if num_eul < 0 {
                return Err(OzError::InvalidFormat("Negative m_EulerCurves".into()));
            }
            for _ in 0..num_eul {
                clip.euler_curves.push(read_legacy_vec3_curve(&mut r, ver)?);
            }
        }

        // m_PositionCurves
        let num_pos = r.read_i32()?;
        if num_pos < 0 {
            return Err(OzError::InvalidFormat("Negative m_PositionCurves".into()));
        }
        for _ in 0..num_pos {
            clip.position_curves
                .push(read_legacy_vec3_curve(&mut r, ver)?);
        }

        // m_ScaleCurves
        let num_scale = r.read_i32()?;
        if num_scale < 0 {
            return Err(OzError::InvalidFormat("Negative m_ScaleCurves".into()));
        }
        for _ in 0..num_scale {
            clip.scale_curves.push(read_legacy_vec3_curve(&mut r, ver)?);
        }

        // m_FloatCurves
        let num_flt = r.read_i32()?;
        if num_flt < 0 {
            return Err(OzError::InvalidFormat("Negative m_FloatCurves".into()));
        }
        for _ in 0..num_flt {
            clip.float_curves
                .push(read_legacy_float_curve(&mut r, ver, sf.version)?);
        }

        // m_PPtrCurves
        if ver_ge(ver, 4, 3) {
            let num_pptr = r.read_i32()?;
            if num_pptr < 0 {
                return Err(OzError::InvalidFormat("Negative m_PPtrCurves".into()));
            }
            for _ in 0..num_pptr {
                let k_cnt = r.read_i32()?;
                if k_cnt < 0 {
                    return Err(OzError::InvalidFormat(
                        "Negative PPtrCurve key count".into(),
                    ));
                }
                for _ in 0..k_cnt {
                    let _t = r.read_f32()?;
                    let _v = r.read_pptr(sf.version)?;
                }
                let _attr = r.read_aligned_string()?;
                let _path = r.read_aligned_string()?;
                let _cid = r.read_i32()?;
                let _script = r.read_pptr(sf.version)?;
                if ver[0] == 2022 && ver[1] >= 2 {
                    let _flags = r.read_i32()?;
                }
            }
        }

        clip.sample_rate = r.read_f32()?;
        let _wrap_mode = r.read_i32()?;
        if ver_ge(ver, 3, 4) {
            // m_Bounds AABB (center + extent)
            skip_vec3(&mut r, ver)?;
            skip_vec3(&mut r, ver)?;
        }

        let mut stream_data_u32 = Vec::new();
        let mut stream_curve_count = 0u32;
        let mut dense_frame_count = 0i32;
        let mut dense_curve_count = 0u32;
        let mut dense_sample_rate = 30.0f32;
        let mut dense_samples = Vec::new();
        let mut const_data = Vec::new();
        let mut acl_clip_data = Vec::new();
        let mut acl_curve_count = 0u32;
        let mut acl_db_data = Vec::new();

        if ver[0] >= 4 {
            let _muscle_clip_size = r.read_u32()?;
            skip_human_pose(&mut r, ver)?;
            skip_xform(&mut r, ver)?; // m_StartX
            if ver_ge(ver, 5, 5) {
                skip_xform(&mut r, ver)?; // m_StopX
            }
            skip_xform(&mut r, ver)?; // m_LeftFootStartX
            skip_xform(&mut r, ver)?; // m_RightFootStartX
            if ver[0] < 5 {
                skip_xform(&mut r, ver)?; // m_MotionStartX
                skip_xform(&mut r, ver)?; // m_MotionStopX
            }
            skip_vec3(&mut r, ver)?; // m_AverageSpeed

            // Clip
            stream_data_u32 = r.read_u32_array()?;
            stream_curve_count = r.read_u32()?;

            dense_frame_count = r.read_i32()?;
            dense_curve_count = r.read_u32()?;
            dense_sample_rate = r.read_f32()?;
            let _dense_begin_time = r.read_f32()?;
            dense_samples = r.read_f32_array()?;

            if ver_ge(ver, 4, 3) {
                const_data = r.read_f32_array()?;
            }

            // ZZZACLClip
            let acl_byte_count = r.read_i32()?;
            if acl_byte_count < 0 || (acl_byte_count as usize) > r.remaining() {
                return Err(OzError::InvalidFormat(format!(
                    "Invalid ZZZACLClip byteCount ({acl_byte_count}) at {}",
                    r.pos
                )));
            }
            if acl_byte_count > 0 {
                acl_clip_data = r.read_bytes(acl_byte_count as usize)?.to_vec();
            }
            r.align4();
            acl_curve_count = r.read_u32()?;
            acl_db_data = r.read_u8_array()?;
            // Note: NO align4() after m_databaseData in ZZZACLClip.

            if !ver_ge(ver, 2018, 3) {
                let n_vals = r.read_i32()?;
                if n_vals < 0 {
                    return Err(OzError::InvalidFormat("Negative ValueArrayConstant".into()));
                }
                let stride = if ver[0] < 5 || (ver[0] == 5 && ver[1] < 5) {
                    16usize
                } else {
                    12usize
                };
                r.skip((n_vals as usize).saturating_mul(stride))?;
            }

            clip.start_time = r.read_f32()?;
            clip.stop_time = r.read_f32()?;
            let _orientation_offset_y = r.read_f32()?;
            let _level = r.read_f32()?;
            let _cycle_offset = r.read_f32()?;
            let _avg_angular_speed = r.read_f32()?;

            let tail_start = r.pos;
            if let Some(lt) = try_read_tail(&mut r, ver, true) {
                clip.loop_time = lt;
            } else {
                r.pos = tail_start;
                if let Some(lt) = try_read_tail(&mut r, ver, false) {
                    clip.loop_time = lt;
                } else {
                    r.pos = tail_start;
                    let (_, lt) = read_tail(&mut r, ver, true)?;
                    clip.loop_time = lt;
                }
            }
        }

        // m_ClipBindingConstant
        if ver_ge(ver, 4, 3) {
            let num_bindings = r.read_i32()?;
            if num_bindings < 0 {
                return Err(OzError::InvalidFormat(
                    "Negative GenericBinding count".into(),
                ));
            }
            clip.bindings.reserve((num_bindings as usize).min(16_384));
            for _ in 0..num_bindings {
                let path = r.read_u32()?;
                let attribute = r.read_u32()?;
                let script = r.read_pptr(sf.version)?;
                let type_id = if ver_ge(ver, 5, 6) {
                    r.read_i32()?
                } else {
                    i32::from(r.read_u16()?)
                };
                let custom_type = r.read_u8()?;
                let is_pptr_curve = r.read_u8()?;
                let is_int_curve = if ver_ge(ver, 2022, 1) {
                    r.read_u8()?
                } else {
                    0
                };
                r.align4();
                clip.bindings.push(GenericBinding {
                    path,
                    attribute,
                    script,
                    type_id,
                    custom_type,
                    is_pptr_curve,
                    is_int_curve,
                });
            }

            let num_mappings = r.read_i32()?;
            if num_mappings < 0 {
                return Err(OzError::InvalidFormat(
                    "Negative pptrCurveMapping count".into(),
                ));
            }
            for _ in 0..num_mappings {
                let _pptr = r.read_pptr(sf.version)?;
            }
        }

        if ver_ge(ver, 2018, 3) {
            let _has_generic_root = r.read_bool()?;
            let _has_motion_float = r.read_bool()?;
            r.align4();
        }

        // m_Events
        if r.remaining() >= 4 {
            let num_events = r.read_i32()?;
            if num_events < 0 {
                return Err(OzError::InvalidFormat("Negative m_Events count".into()));
            }
            for _ in 0..num_events {
                let _time = r.read_f32()?;
                let _fn_name = r.read_aligned_string()?;
                let _data = r.read_aligned_string()?;
                let _obj_ref = r.read_pptr(sf.version)?;
                let _float_param = r.read_f32()?;
                if ver[0] >= 3 {
                    let _int_param = r.read_i32()?;
                }
                let _msg_opts = r.read_i32()?;
            }
        }

        if ver[0] >= 2017 {
            r.align4();
        }

        let stream_info = if r.remaining() >= 12 {
            r.read_streaming_info(ver)?
        } else {
            StreamingInfo::default()
        };
        let bulk_data = if !stream_info.path.is_empty() && stream_info.size > 0 {
            ws.and_then(|w| w.resolve_stream(&stream_info))
                .unwrap_or(&[])
        } else {
            &[]
        };

        acc.seed_from_legacy(&mut clip);
        let ranges = build_binding_ranges(&clip.bindings);

        let streamed_frames = parse_streamed_frames(&stream_data_u32);
        let last_dense = if dense_frame_count > 0 && dense_sample_rate > 0.0 {
            dense_frame_count as f32 / dense_sample_rate
        } else {
            0.0
        };
        let last_streamed = if streamed_frames.len() > 1 {
            let t = streamed_frames[streamed_frames.len() - 2].time;
            if t.is_finite() {
                t
            } else {
                0.0
            }
        } else {
            0.0
        };
        let mut last_frame = last_dense.max(last_streamed);

        // Pass 1: ZZZ ACL v2 tracks
        if !acl_clip_data.is_empty() {
            clip.has_acl = true;
            let (t_blob, s_blob) = split_zzz_acl_clip(&acl_clip_data)?;
            let decoded = decompress_zzz_acl(t_blob, s_blob, &acl_db_data, bulk_data)
                .map_err(OzError::InvalidFormat)?;
            let stride = 10usize * decoded.num_transform_tracks as usize
                + decoded.num_scalar_tracks as usize;
            let active_curves = (acl_curve_count as usize).min(stride);
            for (frame_idx, &time) in decoded.times.iter().enumerate() {
                let frame_base = frame_idx * stride;
                if frame_base + stride > decoded.values.len() {
                    break;
                }
                let mut ci = 0usize;
                while ci < active_curves {
                    let step = decode_slice_at(
                        &mut acc,
                        tos,
                        &clip.bindings,
                        &ranges,
                        ci,
                        time,
                        &decoded.values[frame_base + ci..frame_base + stride],
                    );
                    ci += step.max(1);
                }
                if time.is_finite() {
                    last_frame = last_frame.max(time);
                }
            }
        }

        // Pass 2: StreamedClip (skip index 0 slope lead-in & last +Inf sentinel)
        if streamed_frames.len() > 2 {
            let mut buf = [0.0f32; 4];
            for frame in &streamed_frames[1..streamed_frames.len() - 1] {
                let time = frame.time;
                if !time.is_finite() {
                    continue;
                }
                let mut ki = 0usize;
                while ki < frame.keys.len() {
                    let raw_idx = frame.keys[ki].index;
                    if raw_idx < 0 {
                        ki += 1;
                        continue;
                    }
                    let global_idx = raw_idx as usize + acl_curve_count as usize;
                    if let Some(binding) = find_binding(&clip.bindings, &ranges, global_idx) {
                        if binding.type_id == 4 {
                            let dim = binding.dimension();
                            if ki + dim <= frame.keys.len() {
                                for (k, dst) in buf.iter_mut().take(dim).enumerate() {
                                    *dst = frame.keys[ki + k].value;
                                }
                                acc.push_transform(
                                    tos,
                                    binding.path,
                                    binding.attribute,
                                    time,
                                    &buf[..dim],
                                );
                                ki += dim;
                                continue;
                            }
                        } else {
                            acc.push_float(tos, binding, time, frame.keys[ki].value);
                        }
                    }
                    // Advance past any duplicate keys with same index
                    let cur = raw_idx;
                    ki += 1;
                    while ki < frame.keys.len() && frame.keys[ki].index == cur {
                        ki += 1;
                    }
                }
            }
        }

        // Pass 3: DenseClip
        let dense_cc = dense_curve_count as usize;
        if dense_frame_count > 0 && dense_cc > 0 {
            let sr = if dense_sample_rate > 0.0 && dense_sample_rate.is_finite() {
                dense_sample_rate
            } else {
                30.0
            };
            let global_off = acl_curve_count as usize + stream_curve_count as usize;
            for fi in 0..dense_frame_count as usize {
                let time = fi as f32 / sr;
                let frame_off = fi * dense_cc;
                if frame_off + dense_cc > dense_samples.len() {
                    break;
                }
                let mut ci = 0usize;
                while ci < dense_cc {
                    let step = decode_slice_at(
                        &mut acc,
                        tos,
                        &clip.bindings,
                        &ranges,
                        global_off + ci,
                        time,
                        &dense_samples[frame_off + ci..frame_off + dense_cc],
                    );
                    ci += step.max(1);
                }
            }
        }

        // Pass 4: ConstantClip (emit t = 0.0 and t = end_time endpoints)
        if !const_data.is_empty() {
            let global_off = acl_curve_count as usize + stream_curve_count as usize + dense_cc;
            let end_t = last_frame.max(clip.stop_time).max(0.0);
            let endpoints = if end_t > 0.0 {
                vec![0.0f32, end_t]
            } else {
                vec![0.0f32]
            };
            for time in endpoints {
                let mut ci = 0usize;
                while ci < const_data.len() {
                    let step = decode_slice_at(
                        &mut acc,
                        tos,
                        &clip.bindings,
                        &ranges,
                        global_off + ci,
                        time,
                        &const_data[ci..],
                    );
                    ci += step.max(1);
                }
            }
        }

        acc.finish_into(&mut clip);
        clip.duration = clip.stop_time.max(last_frame).max(0.0);
        if clip.stop_time <= 0.0 {
            clip.stop_time = clip.duration;
        }
        Ok(clip)
    }

    /// Returns true if any curve list contains at least one keyframe.
    pub fn has_curves(&self) -> bool {
        !self.rotation_curves.is_empty()
            || !self.euler_curves.is_empty()
            || !self.position_curves.is_empty()
            || !self.scale_curves.is_empty()
            || !self.float_curves.is_empty()
    }
}

#[inline]
fn s_f32(v: f32, fallback: f32) -> f32 {
    if v.is_finite() {
        v
    } else {
        fallback
    }
}

fn yaml_scalar_str(s: &str) -> String {
    if s.is_empty() {
        return "''".to_string();
    }
    let safe = !s.starts_with([
        '-', '?', ':', ',', '[', ']', '{', '}', '#', '&', '*', '!', '|', '>', '\'', '"', '%', '@',
        '`', ' ',
    ]) && !s.contains(": ")
        && !s.contains(" #")
        && !s.ends_with(' ');
    if safe {
        s.to_string()
    } else {
        format!("'{}'", s.replace('\'', "''"))
    }
}

fn write_vec3_curves_yaml(out: &mut String, field: &str, curves: &[Vec3Curve], fallback_xyz: f32) {
    if curves.is_empty() {
        let _ = writeln!(out, "  {field}: []");
        return;
    }
    let _ = writeln!(out, "  {field}:");
    for c in curves {
        let _ = writeln!(out, "  - curve:");
        let _ = writeln!(out, "      serializedVersion: 2");
        let _ = writeln!(out, "      m_Curve:");
        for (&t, &[x, y, z]) in c.times.iter().zip(c.values.iter()) {
            let _ = writeln!(out, "      - serializedVersion: 3");
            let _ = writeln!(out, "        time: {}", s_f32(t, 0.0));
            let _ = writeln!(
                out,
                "        value: {{x: {}, y: {}, z: {}}}",
                s_f32(x, fallback_xyz),
                s_f32(y, fallback_xyz),
                s_f32(z, fallback_xyz)
            );
            let _ = writeln!(out, "        inSlope: {{x: 0, y: 0, z: 0}}");
            let _ = writeln!(out, "        outSlope: {{x: 0, y: 0, z: 0}}");
            let _ = writeln!(out, "        weightedMode: 0");
            let _ = writeln!(
                out,
                "        inWeight: {{x: 0.33333334, y: 0.33333334, z: 0.33333334}}"
            );
            let _ = writeln!(
                out,
                "        outWeight: {{x: 0.33333334, y: 0.33333334, z: 0.33333334}}"
            );
        }
        let _ = writeln!(out, "      m_PreInfinity: 2");
        let _ = writeln!(out, "      m_PostInfinity: 2");
        let _ = writeln!(out, "      m_RotationOrder: 4");
        let _ = writeln!(out, "    path: {}", yaml_scalar_str(&c.path));
    }
}

/// Serialize a decoded `UnityAnimationClip` into Unity YAML `.anim` text compatible with
/// Blender importers and OpenZenless's 3D viewer (`load_unity_anim`).
pub fn export_anim_yaml(clip: &UnityAnimationClip) -> String {
    let est_keys: usize = clip
        .rotation_curves
        .iter()
        .map(|c| c.times.len())
        .sum::<usize>()
        + clip
            .euler_curves
            .iter()
            .map(|c| c.times.len())
            .sum::<usize>()
        + clip
            .position_curves
            .iter()
            .map(|c| c.times.len())
            .sum::<usize>()
        + clip
            .scale_curves
            .iter()
            .map(|c| c.times.len())
            .sum::<usize>()
        + clip
            .float_curves
            .iter()
            .map(|c| c.times.len())
            .sum::<usize>();
    let mut out = String::with_capacity(2048 + est_keys * 160);

    let _ = writeln!(out, "%YAML 1.1");
    let _ = writeln!(out, "%TAG !u! tag:unity3d.com,2011:");
    let _ = writeln!(out, "--- !u!74 &7400000");
    let _ = writeln!(out, "AnimationClip:");
    let _ = writeln!(out, "  m_Name: {}", yaml_scalar_str(&clip.name));
    let _ = writeln!(out, "  serializedVersion: 6");
    let _ = writeln!(out, "  m_Legacy: 0");
    let _ = writeln!(out, "  m_Compressed: 0");
    let _ = writeln!(out, "  m_UseHighQualityCurve: 1");

    if clip.rotation_curves.is_empty() {
        let _ = writeln!(out, "  m_RotationCurves: []");
    } else {
        let _ = writeln!(out, "  m_RotationCurves:");
        for c in &clip.rotation_curves {
            let _ = writeln!(out, "  - curve:");
            let _ = writeln!(out, "      serializedVersion: 2");
            let _ = writeln!(out, "      m_Curve:");
            for (&t, &[x, y, z, w]) in c.times.iter().zip(c.values.iter()) {
                let _ = writeln!(out, "      - serializedVersion: 3");
                let _ = writeln!(out, "        time: {}", s_f32(t, 0.0));
                let _ = writeln!(
                    out,
                    "        value: {{x: {}, y: {}, z: {}, w: {}}}",
                    s_f32(x, 0.0),
                    s_f32(y, 0.0),
                    s_f32(z, 0.0),
                    s_f32(w, 1.0)
                );
                let _ = writeln!(out, "        inSlope: {{x: 0, y: 0, z: 0, w: 0}}");
                let _ = writeln!(out, "        outSlope: {{x: 0, y: 0, z: 0, w: 0}}");
                let _ = writeln!(out, "        weightedMode: 0");
                let _ = writeln!(
                    out,
                    "        inWeight: {{x: 0.33333334, y: 0.33333334, z: 0.33333334, w: 0.33333334}}"
                );
                let _ = writeln!(
                    out,
                    "        outWeight: {{x: 0.33333334, y: 0.33333334, z: 0.33333334, w: 0.33333334}}"
                );
            }
            let _ = writeln!(out, "      m_PreInfinity: 2");
            let _ = writeln!(out, "      m_PostInfinity: 2");
            let _ = writeln!(out, "      m_RotationOrder: 4");
            let _ = writeln!(out, "    path: {}", yaml_scalar_str(&c.path));
        }
    }

    let _ = writeln!(out, "  m_CompressedRotationCurves: []");
    write_vec3_curves_yaml(&mut out, "m_EulerCurves", &clip.euler_curves, 0.0);
    write_vec3_curves_yaml(&mut out, "m_PositionCurves", &clip.position_curves, 0.0);
    write_vec3_curves_yaml(&mut out, "m_ScaleCurves", &clip.scale_curves, 1.0);

    if clip.float_curves.is_empty() {
        let _ = writeln!(out, "  m_FloatCurves: []");
    } else {
        let _ = writeln!(out, "  m_FloatCurves:");
        for c in &clip.float_curves {
            let _ = writeln!(out, "  - curve:");
            let _ = writeln!(out, "      serializedVersion: 2");
            let _ = writeln!(out, "      m_Curve:");
            for (&t, &v) in c.times.iter().zip(c.values.iter()) {
                let _ = writeln!(out, "      - serializedVersion: 3");
                let _ = writeln!(out, "        time: {}", s_f32(t, 0.0));
                let _ = writeln!(out, "        value: {}", s_f32(v, 0.0));
                let _ = writeln!(out, "        inSlope: 0");
                let _ = writeln!(out, "        outSlope: 0");
                let _ = writeln!(out, "        weightedMode: 0");
                let _ = writeln!(out, "        inWeight: 0.33333334");
                let _ = writeln!(out, "        outWeight: 0.33333334");
            }
            let _ = writeln!(out, "      m_PreInfinity: 2");
            let _ = writeln!(out, "      m_PostInfinity: 2");
            let _ = writeln!(out, "      m_RotationOrder: 4");
            let _ = writeln!(out, "    attribute: {}", yaml_scalar_str(&c.attribute));
            let _ = writeln!(out, "    path: {}", yaml_scalar_str(&c.path));
            let _ = writeln!(out, "    classID: {}", c.class_id);
            let _ = writeln!(out, "    script: {{fileID: 0}}");
        }
    }

    let _ = writeln!(out, "  m_PPtrCurves: []");
    let _ = writeln!(out, "  m_SampleRate: {}", s_f32(clip.sample_rate, 30.0));
    let _ = writeln!(out, "  m_WrapMode: 0");
    let _ = writeln!(out, "  m_AnimationClipSettings:");
    let _ = writeln!(out, "    serializedVersion: 3");
    let _ = writeln!(out, "    m_StartTime: {}", s_f32(clip.start_time, 0.0));
    let stop_t = if clip.stop_time > 0.0 {
        clip.stop_time
    } else {
        clip.duration
    };
    let _ = writeln!(out, "    m_StopTime: {}", s_f32(stop_t, 0.0));
    let _ = writeln!(
        out,
        "    m_LoopTime: {}",
        if clip.loop_time { 1 } else { 0 }
    );
    let _ = writeln!(out, "  m_Events: []");
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn unity_crc32_matches_ieee_vectors() {
        assert_eq!(unity_crc32(""), 0);
        assert_eq!(unity_crc32("123456789"), 0xCBF4_3926);
        assert_eq!(unity_crc32("PositionX"), 4_174_552_735);
        assert_eq!(unity_crc32("QuaternionX"), 2_211_994_246);
        assert_eq!(unity_crc32("ScaleX"), 1_512_518_241);
    }

    #[test]
    fn binding_lookup_and_dimensions() {
        let bindings = vec![
            GenericBinding {
                path: 100,
                attribute: 1, // pos -> 3
                script: PPtr {
                    file_id: 0,
                    path_id: 0,
                },
                type_id: 4,
                custom_type: 0,
                is_pptr_curve: 0,
                is_int_curve: 0,
            },
            GenericBinding {
                path: 100,
                attribute: 2, // rot -> 4
                script: PPtr {
                    file_id: 0,
                    path_id: 0,
                },
                type_id: 4,
                custom_type: 0,
                is_pptr_curve: 0,
                is_int_curve: 0,
            },
            GenericBinding {
                path: 200,
                attribute: 77, // blendshape -> 1
                script: PPtr {
                    file_id: 0,
                    path_id: 0,
                },
                type_id: 137,
                custom_type: 20,
                is_pptr_curve: 0,
                is_int_curve: 0,
            },
        ];
        assert_eq!(bindings[0].dimension(), 3);
        assert_eq!(bindings[1].dimension(), 4);
        assert_eq!(bindings[2].dimension(), 1);
        let ranges = build_binding_ranges(&bindings);
        assert_eq!(find_binding(&bindings, &ranges, 0).unwrap().attribute, 1);
        assert_eq!(find_binding(&bindings, &ranges, 2).unwrap().attribute, 1);
        assert_eq!(find_binding(&bindings, &ranges, 3).unwrap().attribute, 2);
        assert_eq!(find_binding(&bindings, &ranges, 6).unwrap().attribute, 2);
        assert_eq!(find_binding(&bindings, &ranges, 7).unwrap().custom_type, 20);
        assert!(find_binding(&bindings, &ranges, 8).is_none());
    }

    #[test]
    fn decodes_dense_constant_streamed_and_serializes_yaml() {
        let bone_path = "Bip001/Pelvis";
        let bone_hash = unity_crc32(bone_path);
        let bs_name = "Face_Smile";
        let bs_hash = unity_crc32(bs_name);
        let mut tos = WorkspaceTos::default();
        tos.paths.insert(bone_hash, bone_path.to_string());
        tos.blend_shapes.insert(bs_hash, bs_name.to_string());

        let bindings = vec![
            GenericBinding {
                path: bone_hash,
                attribute: 2, // streamed rotation (0..4)
                script: PPtr {
                    file_id: 0,
                    path_id: 0,
                },
                type_id: 4,
                custom_type: 0,
                is_pptr_curve: 0,
                is_int_curve: 0,
            },
            GenericBinding {
                path: bone_hash,
                attribute: 1, // dense position (4..7)
                script: PPtr {
                    file_id: 0,
                    path_id: 0,
                },
                type_id: 4,
                custom_type: 0,
                is_pptr_curve: 0,
                is_int_curve: 0,
            },
            GenericBinding {
                path: bone_hash,
                attribute: bs_hash, // constant blendshape (7)
                script: PPtr {
                    file_id: 0,
                    path_id: 0,
                },
                type_id: 137,
                custom_type: 20,
                is_pptr_curve: 0,
                is_int_curve: 0,
            },
        ];
        let ranges = build_binding_ranges(&bindings);
        let mut acc = CurveAccum::default();

        // Streamed frame sequence: [lead-in t=0, real t=0.5, +Inf sentinel]
        let mut words = Vec::new();
        let mut push_frame = |t: f32, vals: &[(i32, f32)]| {
            words.push(u32::from_le_bytes(t.to_le_bytes()));
            words.push((vals.len() as i32) as u32);
            for &(idx, v) in vals {
                words.push(idx as u32);
                words.push(0);
                words.push(0);
                words.push(0);
                words.push(u32::from_le_bytes(v.to_le_bytes()));
            }
        };
        push_frame(0.0, &[(0, 0.0), (1, 0.0), (2, 0.0), (3, 1.0)]);
        push_frame(0.5, &[(0, 0.1), (1, 0.2), (2, 0.3), (3, 0.92736)]);
        push_frame(f32::INFINITY, &[]);
        let frames = parse_streamed_frames(&words);
        assert_eq!(frames.len(), 3);
        let q = [
            frames[1].keys[0].value,
            frames[1].keys[1].value,
            frames[1].keys[2].value,
            frames[1].keys[3].value,
        ];
        acc.push_transform(&tos, bone_hash, 2, frames[1].time, &q);

        // Dense position + Constant blendshape via decode_slice_at
        let dense = [1.0f32, 2.0, 3.0];
        let step = decode_slice_at(&mut acc, &tos, &bindings, &ranges, 4, 0.25, &dense);
        assert_eq!(step, 3);
        let cst = [50.0f32];
        assert_eq!(
            decode_slice_at(&mut acc, &tos, &bindings, &ranges, 7, 0.0, &cst),
            1
        );
        assert_eq!(
            decode_slice_at(&mut acc, &tos, &bindings, &ranges, 7, 0.5, &cst),
            1
        );

        let mut clip = UnityAnimationClip {
            name: "Test_Clip".to_string(),
            sample_rate: 60.0,
            start_time: 0.0,
            stop_time: 0.5,
            loop_time: true,
            duration: 0.5,
            has_acl: false,
            bindings,
            ..Default::default()
        };
        acc.finish_into(&mut clip);
        let yaml = export_anim_yaml(&clip);
        assert!(yaml.contains("m_Name: Test_Clip"));
        assert!(yaml.contains("path: Bip001/Pelvis"));
        assert!(yaml.contains("attribute: blendShape.Face_Smile"));
        assert!(yaml.contains("m_RotationCurves:\n  - curve:"));
        assert!(yaml.contains("m_PositionCurves:\n  - curve:"));
        assert!(yaml.contains("m_FloatCurves:\n  - curve:"));
        assert!(yaml.contains("m_StopTime: 0.5"));
        assert!(yaml.contains("m_LoopTime: 1"));
    }
}
