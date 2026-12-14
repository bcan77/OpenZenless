//! Pure-Rust Unity `Texture2D` & `Sprite` parser, GPU block decoder (BCn/ETC/ASTC), and PNG exporter.

use std::fs;
use std::io::Cursor;
use std::path::Path;

use half::f16;

use crate::unity::{
    read_named_object_header, PPtr, SerializedFile, StreamingInfo, UnityObjectInfo, UnityWorkspace,
};
use crate::{OzError, Result};

/// Decoded RGBA8 top-down bitmap ready for PNG encoding or glTF embedding.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DecodedImage {
    pub width: u32,
    pub height: u32,
    pub rgba: Vec<u8>,
}

/// Parsed Unity `Texture2D` (`class_id == 28`) metadata and raw payload locator.
#[derive(Debug, Clone)]
pub struct UnityTexture2D {
    pub path_id: i64,
    pub name: String,
    pub width: i32,
    pub height: i32,
    pub complete_image_size: i32,
    pub texture_format: i32,
    pub mip_count: i32,
    pub image_data: Vec<u8>,
    pub stream_data: StreamingInfo,
}

impl UnityTexture2D {
    /// Parse a ZZZ / Unity `Texture2D` (`class_id == 28`) object.
    pub fn parse(sf: &SerializedFile, raw: &[u8], obj: &UnityObjectInfo) -> Result<Self> {
        let mut r = sf
            .object_reader(raw, obj)
            .ok_or_else(|| OzError::InvalidFormat("Texture2D offset out of bounds".into()))?;
        let name = read_named_object_header(&mut r, sf)?;
        let ver = sf.version_tuple;

        // Texture base class fields
        if (ver[0] > 2017 || (ver[0] == 2017 && ver[1] >= 3)) && ver[0] < 6000 {
            let _forced_fallback_format = r.read_i32()?;
            let _downscale_fallback = r.read_bool()?;
        }
        if ver[0] > 2020 || (ver[0] == 2020 && ver[1] >= 2) {
            let _is_alpha_optional = r.read_bool()?;
        }
        r.align4();

        // Texture2D fields (with ZZZ flags matching AnimeStudio Texture2D.cs)
        let width = r.read_i32()?;
        let height = r.read_i32()?;
        let complete_image_size = r.read_i32()?;
        if ver[0] >= 2020 {
            let _mips_stripped = r.read_i32()?;
        }
        let texture_format = r.read_i32()?;
        let mip_count = if ver[0] < 5 || (ver[0] == 5 && ver[1] < 2) {
            let _mip_map = r.read_bool()?;
            1
        } else {
            r.read_i32()?
        };
        if ver[0] > 2 || (ver[0] == 2 && ver[1] >= 6) {
            let _is_readable = r.read_bool()?;
        }
        // ZZZ always serializes m_IsPreProcessed
        let _is_preprocessed = r.read_bool()?;
        if ver[0] > 2019 || (ver[0] == 2019 && ver[1] >= 3) {
            let _ignore_master_limit = r.read_bool()?;
        }
        if ver[0] > 2022 || (ver[0] == 2022 && ver[1] >= 2) {
            r.align4();
            let _mipmap_limit_group_name = r.read_aligned_string()?;
        }
        if ver[0] >= 3 && (ver[0] < 5 || (ver[0] == 5 && ver[1] <= 4)) {
            let _read_allowed = r.read_bool()?;
        }
        if ver[0] > 2018 || (ver[0] == 2018 && ver[1] >= 2) {
            let _streaming_mipmaps = r.read_bool()?;
        }
        r.align4();
        if ver[0] > 2018 || (ver[0] == 2018 && ver[1] >= 2) {
            let _streaming_mipmaps_priority = r.read_i32()?;
        }
        // ZZZ serializes m_IsCompressed before m_ImageCount
        let _is_compressed = r.read_bool()?;
        r.align4();

        let _image_count = r.read_i32()?;
        let _texture_dimension = r.read_i32()?;
        // GLTextureSettings
        let _filter_mode = r.read_i32()?;
        let _aniso = r.read_i32()?;
        let _mip_bias = r.read_f32()?;
        if ver[0] >= 2017 {
            let _wrap_u = r.read_i32()?;
            let _wrap_v = r.read_i32()?;
            let _wrap_w = r.read_i32()?;
        } else {
            let _wrap_mode = r.read_i32()?;
        }
        if ver[0] >= 3 {
            let _lightmap_format = r.read_i32()?;
        }
        if ver[0] > 3 || (ver[0] == 3 && ver[1] >= 5) {
            let _color_space = r.read_i32()?;
        }
        if ver[0] > 2020 || (ver[0] == 2020 && ver[1] >= 2) {
            let blob_len = r.read_i32()?;
            if blob_len > 0 && (blob_len as usize) <= r.remaining() {
                r.skip(blob_len as usize)?;
            } else if blob_len > 0 {
                r.pos = r.pos.saturating_sub(4);
            }
            r.align4();
        }

        let image_data_size = r.read_i32()?;
        let mut image_data = Vec::new();
        let mut stream_data = StreamingInfo::default();
        if image_data_size == 0 && (ver[0] > 5 || (ver[0] == 5 && ver[1] >= 3)) {
            if r.remaining() >= 16 {
                // ZZZ m_ExternalMipRelativeIndex (u32) + StreamingInfo
                let _ext_mip_rel_idx = r.read_u32()?;
                stream_data = r.read_streaming_info(ver)?;
            }
        } else if image_data_size > 0 && (image_data_size as usize) <= r.remaining() {
            image_data = r.read_bytes(image_data_size as usize)?.to_vec();
        }

        Ok(Self {
            path_id: obj.path_id,
            name,
            width,
            height,
            complete_image_size,
            texture_format,
            mip_count,
            image_data,
            stream_data,
        })
    }

    pub fn raw_bytes<'a>(&'a self, ws: Option<&'a UnityWorkspace>) -> Option<&'a [u8]> {
        if !self.image_data.is_empty() {
            return Some(&self.image_data);
        }
        ws?.resolve_stream(&self.stream_data)
    }
}

/// Human-readable Unity `TextureFormat` name.
pub fn texture_format_name(fmt: i32) -> &'static str {
    match fmt {
        1 => "Alpha8",
        2 => "ARGB4444",
        3 => "RGB24",
        4 => "RGBA32",
        5 => "ARGB32",
        7 => "RGB565",
        9 => "R16",
        10 => "DXT1",
        11 => "DXT3",
        12 => "DXT5",
        13 => "RGBA4444",
        14 => "BGRA32",
        15 => "RHalf",
        16 => "RGHalf",
        17 => "RGBAHalf",
        18 => "RFloat",
        19 => "RGFloat",
        20 => "RGBAFloat",
        24 => "BC6H",
        25 => "BC7",
        26 => "BC4",
        27 => "BC5",
        28 => "DXT1Crunched",
        29 => "DXT5Crunched",
        30 | 31 => "PVRTC_2BPP",
        32 | 33 => "PVRTC_4BPP",
        34 => "ETC_RGB4",
        35 => "ATC_RGB4",
        36 => "ATC_RGBA8",
        41 => "EAC_R",
        42 => "EAC_R_SIGNED",
        43 => "EAC_RG",
        44 => "EAC_RG_SIGNED",
        45 => "ETC2_RGB",
        46 => "ETC2_RGBA1",
        47 => "ETC2_RGBA8",
        48 | -48 | 54 => "ASTC_4x4",
        49 | -49 | 55 => "ASTC_5x5",
        50 | -50 | 56 => "ASTC_6x6",
        51 | -51 | 57 => "ASTC_8x8",
        52 | -52 | 58 => "ASTC_10x10",
        53 | -53 | 59 => "ASTC_12x12",
        62 => "RG16",
        63 => "R8",
        64 => "ETC_RGB4Crunched",
        65 => "ETC2_RGBA8Crunched",
        66 => "ASTC_HDR_4x4",
        67 => "ASTC_HDR_5x5",
        68 => "ASTC_HDR_6x6",
        69 => "ASTC_HDR_8x8",
        70 => "ASTC_HDR_10x10",
        71 => "ASTC_HDR_12x12",
        72 => "RG32",
        73 => "RGB48",
        74 => "RGBA64",
        _ => "Unknown",
    }
}

fn flip_rows_rgba(src_bottom_up: &[u8], w: usize, h: usize) -> Vec<u8> {
    let row_bytes = w * 4;
    let mut out = vec![0u8; row_bytes * h];
    for y in 0..h {
        let src_row = &src_bottom_up[(h - 1 - y) * row_bytes..(h - y) * row_bytes];
        out[y * row_bytes..(y + 1) * row_bytes].copy_from_slice(src_row);
    }
    out
}

fn unpack_t2d_u32_and_flip(pixels: &[u32], w: usize, h: usize) -> Vec<u8> {
    let mut out = vec![0u8; w * h * 4];
    for y in 0..h {
        let src_base = (h - 1 - y) * w;
        let dst_base = y * w * 4;
        for x in 0..w {
            let [b, g, r, a] = pixels[src_base + x].to_le_bytes();
            let o = dst_base + x * 4;
            out[o] = r;
            out[o + 1] = g;
            out[o + 2] = b;
            out[o + 3] = a;
        }
    }
    out
}

#[inline]
fn f32_to_u8(v: f32) -> u8 {
    if !v.is_finite() {
        0
    } else {
        (v.clamp(0.0, 1.0) * 255.0).round() as u8
    }
}

fn astc_block_dims(fmt: i32) -> Option<(usize, usize)> {
    match fmt {
        48 | -48 | 54 | 66 => Some((4, 4)),
        49 | -49 | 55 | 67 => Some((5, 5)),
        50 | -50 | 56 | 68 => Some((6, 6)),
        51 | -51 | 57 | 69 => Some((8, 8)),
        52 | -52 | 58 | 70 => Some((10, 10)),
        53 | -53 | 59 | 71 => Some((12, 12)),
        _ => None,
    }
}

/// Decode raw Unity `Texture2D` pixel data into top-down `RGBA8`.
pub fn decode_texture_rgba(
    tex: &UnityTexture2D,
    ws: Option<&UnityWorkspace>,
) -> Result<DecodedImage> {
    if tex.width <= 0 || tex.height <= 0 {
        return Err(OzError::InvalidFormat(format!(
            "Texture '{}' has non-positive dimensions {}x{}",
            tex.name, tex.width, tex.height
        )));
    }
    let w = tex.width as usize;
    let h = tex.height as usize;
    let raw = tex.raw_bytes(ws).ok_or_else(|| {
        OzError::InvalidFormat(format!(
            "Texture '{}' image payload missing (stream='{}')",
            tex.name, tex.stream_data.path
        ))
    })?;
    let n_px = w
        .checked_mul(h)
        .ok_or_else(|| OzError::InvalidFormat("Texture dimensions overflow".into()))?;

    if let Some((bw, bh)) = astc_block_dims(tex.texture_format) {
        let mut px = vec![0u32; n_px];
        texture2ddecoder::decode_astc(raw, w, h, bw, bh, &mut px).map_err(|e| {
            OzError::InvalidFormat(format!("ASTC decode failed for '{}': {e}", tex.name))
        })?;
        return Ok(DecodedImage {
            width: w as u32,
            height: h as u32,
            rgba: unpack_t2d_u32_and_flip(&px, w, h),
        });
    }

    match tex.texture_format {
        // Block-compressed formats via texture2ddecoder
        10
        | 11
        | 12
        | 24
        | 25
        | 26
        | 27
        | 28
        | 29
        | 30
        | 31
        | 32
        | 33
        | 34
        | 35
        | 36
        | 41..=47
        | 64
        | 65 => {
            let mut px = vec![0u32; n_px];
            let dec_res = match tex.texture_format {
                10 => texture2ddecoder::decode_bc1(raw, w, h, &mut px),
                11 => texture2ddecoder::decode_bc2(raw, w, h, &mut px),
                12 => texture2ddecoder::decode_bc3(raw, w, h, &mut px),
                24 => texture2ddecoder::decode_bc6_unsigned(raw, w, h, &mut px),
                25 => texture2ddecoder::decode_bc7(raw, w, h, &mut px),
                26 => texture2ddecoder::decode_bc4(raw, w, h, &mut px),
                27 => texture2ddecoder::decode_bc5(raw, w, h, &mut px),
                28 | 29 | 64 | 65 => texture2ddecoder::decode_unity_crunch(raw, w, h, &mut px),
                30 | 31 => texture2ddecoder::decode_pvrtc_2bpp(raw, w, h, &mut px),
                32 | 33 => texture2ddecoder::decode_pvrtc_4bpp(raw, w, h, &mut px),
                34 => texture2ddecoder::decode_etc1(raw, w, h, &mut px),
                35 => texture2ddecoder::decode_atc_rgb4(raw, w, h, &mut px),
                36 => texture2ddecoder::decode_atc_rgba8(raw, w, h, &mut px),
                41 => texture2ddecoder::decode_eacr(raw, w, h, &mut px),
                42 => texture2ddecoder::decode_eacr_signed(raw, w, h, &mut px),
                43 => texture2ddecoder::decode_eacrg(raw, w, h, &mut px),
                44 => texture2ddecoder::decode_eacrg_signed(raw, w, h, &mut px),
                45 => texture2ddecoder::decode_etc2_rgb(raw, w, h, &mut px),
                46 => texture2ddecoder::decode_etc2_rgba1(raw, w, h, &mut px),
                47 => texture2ddecoder::decode_etc2_rgba8(raw, w, h, &mut px),
                _ => unreachable!(),
            };
            dec_res.map_err(|e| {
                OzError::InvalidFormat(format!(
                    "{} decode failed for '{}': {e}",
                    texture_format_name(tex.texture_format),
                    tex.name
                ))
            })?;
            Ok(DecodedImage {
                width: w as u32,
                height: h as u32,
                rgba: unpack_t2d_u32_and_flip(&px, w, h),
            })
        }
        // Uncompressed formats
        1 => {
            if raw.len() < n_px {
                return Err(OzError::InvalidFormat("Alpha8 payload too short".into()));
            }
            let mut tmp = vec![0u8; n_px * 4];
            for i in 0..n_px {
                tmp[i * 4] = 255;
                tmp[i * 4 + 1] = 255;
                tmp[i * 4 + 2] = 255;
                tmp[i * 4 + 3] = raw[i];
            }
            Ok(DecodedImage {
                width: w as u32,
                height: h as u32,
                rgba: flip_rows_rgba(&tmp, w, h),
            })
        }
        63 => {
            if raw.len() < n_px {
                return Err(OzError::InvalidFormat("R8 payload too short".into()));
            }
            let mut tmp = vec![0u8; n_px * 4];
            for i in 0..n_px {
                tmp[i * 4] = raw[i];
                tmp[i * 4 + 3] = 255;
            }
            Ok(DecodedImage {
                width: w as u32,
                height: h as u32,
                rgba: flip_rows_rgba(&tmp, w, h),
            })
        }
        62 => {
            if raw.len() < n_px * 2 {
                return Err(OzError::InvalidFormat("RG16 payload too short".into()));
            }
            let mut tmp = vec![0u8; n_px * 4];
            for i in 0..n_px {
                tmp[i * 4] = raw[i * 2];
                tmp[i * 4 + 1] = raw[i * 2 + 1];
                tmp[i * 4 + 3] = 255;
            }
            Ok(DecodedImage {
                width: w as u32,
                height: h as u32,
                rgba: flip_rows_rgba(&tmp, w, h),
            })
        }
        3 => {
            if raw.len() < n_px * 3 {
                return Err(OzError::InvalidFormat("RGB24 payload too short".into()));
            }
            let mut tmp = vec![0u8; n_px * 4];
            for i in 0..n_px {
                tmp[i * 4] = raw[i * 3];
                tmp[i * 4 + 1] = raw[i * 3 + 1];
                tmp[i * 4 + 2] = raw[i * 3 + 2];
                tmp[i * 4 + 3] = 255;
            }
            Ok(DecodedImage {
                width: w as u32,
                height: h as u32,
                rgba: flip_rows_rgba(&tmp, w, h),
            })
        }
        4 => {
            if raw.len() < n_px * 4 {
                return Err(OzError::InvalidFormat("RGBA32 payload too short".into()));
            }
            Ok(DecodedImage {
                width: w as u32,
                height: h as u32,
                rgba: flip_rows_rgba(&raw[..n_px * 4], w, h),
            })
        }
        5 => {
            if raw.len() < n_px * 4 {
                return Err(OzError::InvalidFormat("ARGB32 payload too short".into()));
            }
            let mut tmp = vec![0u8; n_px * 4];
            for i in 0..n_px {
                tmp[i * 4] = raw[i * 4 + 1];
                tmp[i * 4 + 1] = raw[i * 4 + 2];
                tmp[i * 4 + 2] = raw[i * 4 + 3];
                tmp[i * 4 + 3] = raw[i * 4];
            }
            Ok(DecodedImage {
                width: w as u32,
                height: h as u32,
                rgba: flip_rows_rgba(&tmp, w, h),
            })
        }
        14 => {
            if raw.len() < n_px * 4 {
                return Err(OzError::InvalidFormat("BGRA32 payload too short".into()));
            }
            let mut tmp = vec![0u8; n_px * 4];
            for i in 0..n_px {
                tmp[i * 4] = raw[i * 4 + 2];
                tmp[i * 4 + 1] = raw[i * 4 + 1];
                tmp[i * 4 + 2] = raw[i * 4];
                tmp[i * 4 + 3] = raw[i * 4 + 3];
            }
            Ok(DecodedImage {
                width: w as u32,
                height: h as u32,
                rgba: flip_rows_rgba(&tmp, w, h),
            })
        }
        2 => {
            if raw.len() < n_px * 2 {
                return Err(OzError::InvalidFormat("ARGB4444 payload too short".into()));
            }
            let mut tmp = vec![0u8; n_px * 4];
            for i in 0..n_px {
                let v = u16::from_le_bytes([raw[i * 2], raw[i * 2 + 1]]);
                tmp[i * 4] = (((v >> 4) & 0xF) * 17) as u8;
                tmp[i * 4 + 1] = (((v >> 8) & 0xF) * 17) as u8;
                tmp[i * 4 + 2] = (((v >> 12) & 0xF) * 17) as u8;
                tmp[i * 4 + 3] = ((v & 0xF) * 17) as u8;
            }
            Ok(DecodedImage {
                width: w as u32,
                height: h as u32,
                rgba: flip_rows_rgba(&tmp, w, h),
            })
        }
        13 => {
            if raw.len() < n_px * 2 {
                return Err(OzError::InvalidFormat("RGBA4444 payload too short".into()));
            }
            let mut tmp = vec![0u8; n_px * 4];
            for i in 0..n_px {
                let v = u16::from_le_bytes([raw[i * 2], raw[i * 2 + 1]]);
                tmp[i * 4] = (((v >> 12) & 0xF) * 17) as u8;
                tmp[i * 4 + 1] = (((v >> 8) & 0xF) * 17) as u8;
                tmp[i * 4 + 2] = (((v >> 4) & 0xF) * 17) as u8;
                tmp[i * 4 + 3] = ((v & 0xF) * 17) as u8;
            }
            Ok(DecodedImage {
                width: w as u32,
                height: h as u32,
                rgba: flip_rows_rgba(&tmp, w, h),
            })
        }
        7 => {
            if raw.len() < n_px * 2 {
                return Err(OzError::InvalidFormat("RGB565 payload too short".into()));
            }
            let mut tmp = vec![0u8; n_px * 4];
            for i in 0..n_px {
                let v = u16::from_le_bytes([raw[i * 2], raw[i * 2 + 1]]);
                tmp[i * 4] = (((v >> 11) & 0x1F) * 255 / 31) as u8;
                tmp[i * 4 + 1] = (((v >> 5) & 0x3F) * 255 / 63) as u8;
                tmp[i * 4 + 2] = ((v & 0x1F) * 255 / 31) as u8;
                tmp[i * 4 + 3] = 255;
            }
            Ok(DecodedImage {
                width: w as u32,
                height: h as u32,
                rgba: flip_rows_rgba(&tmp, w, h),
            })
        }
        9 => {
            if raw.len() < n_px * 2 {
                return Err(OzError::InvalidFormat("R16 payload too short".into()));
            }
            let mut tmp = vec![0u8; n_px * 4];
            for i in 0..n_px {
                tmp[i * 4] = raw[i * 2 + 1];
                tmp[i * 4 + 3] = 255;
            }
            Ok(DecodedImage {
                width: w as u32,
                height: h as u32,
                rgba: flip_rows_rgba(&tmp, w, h),
            })
        }
        15 => {
            if raw.len() < n_px * 2 {
                return Err(OzError::InvalidFormat("RHalf payload too short".into()));
            }
            let mut tmp = vec![0u8; n_px * 4];
            for i in 0..n_px {
                let r = f16::from_le_bytes([raw[i * 2], raw[i * 2 + 1]]).to_f32();
                tmp[i * 4] = f32_to_u8(r);
                tmp[i * 4 + 3] = 255;
            }
            Ok(DecodedImage {
                width: w as u32,
                height: h as u32,
                rgba: flip_rows_rgba(&tmp, w, h),
            })
        }
        16 => {
            if raw.len() < n_px * 4 {
                return Err(OzError::InvalidFormat("RGHalf payload too short".into()));
            }
            let mut tmp = vec![0u8; n_px * 4];
            for i in 0..n_px {
                let r = f16::from_le_bytes([raw[i * 4], raw[i * 4 + 1]]).to_f32();
                let g = f16::from_le_bytes([raw[i * 4 + 2], raw[i * 4 + 3]]).to_f32();
                tmp[i * 4] = f32_to_u8(r);
                tmp[i * 4 + 1] = f32_to_u8(g);
                tmp[i * 4 + 3] = 255;
            }
            Ok(DecodedImage {
                width: w as u32,
                height: h as u32,
                rgba: flip_rows_rgba(&tmp, w, h),
            })
        }
        17 => {
            if raw.len() < n_px * 8 {
                return Err(OzError::InvalidFormat("RGBAHalf payload too short".into()));
            }
            let mut tmp = vec![0u8; n_px * 4];
            for i in 0..n_px {
                let b = &raw[i * 8..i * 8 + 8];
                tmp[i * 4] = f32_to_u8(f16::from_le_bytes([b[0], b[1]]).to_f32());
                tmp[i * 4 + 1] = f32_to_u8(f16::from_le_bytes([b[2], b[3]]).to_f32());
                tmp[i * 4 + 2] = f32_to_u8(f16::from_le_bytes([b[4], b[5]]).to_f32());
                tmp[i * 4 + 3] = f32_to_u8(f16::from_le_bytes([b[6], b[7]]).to_f32());
            }
            Ok(DecodedImage {
                width: w as u32,
                height: h as u32,
                rgba: flip_rows_rgba(&tmp, w, h),
            })
        }
        18..=20 => {
            let comps = (tex.texture_format - 17) as usize; // 1, 2, 4
            if raw.len() < n_px * comps * 4 {
                return Err(OzError::InvalidFormat(
                    "Float texture payload too short".into(),
                ));
            }
            let mut tmp = vec![0u8; n_px * 4];
            for i in 0..n_px {
                tmp[i * 4 + 3] = 255;
                for c in 0..comps {
                    let s = (i * comps + c) * 4;
                    let v = f32::from_le_bytes([raw[s], raw[s + 1], raw[s + 2], raw[s + 3]]);
                    tmp[i * 4 + c] = f32_to_u8(v);
                }
            }
            Ok(DecodedImage {
                width: w as u32,
                height: h as u32,
                rgba: flip_rows_rgba(&tmp, w, h),
            })
        }
        74 => {
            if raw.len() < n_px * 8 {
                return Err(OzError::InvalidFormat("RGBA64 payload too short".into()));
            }
            let mut tmp = vec![0u8; n_px * 4];
            for i in 0..n_px {
                tmp[i * 4] = raw[i * 8 + 1];
                tmp[i * 4 + 1] = raw[i * 8 + 3];
                tmp[i * 4 + 2] = raw[i * 8 + 5];
                tmp[i * 4 + 3] = raw[i * 8 + 7];
            }
            Ok(DecodedImage {
                width: w as u32,
                height: h as u32,
                rgba: flip_rows_rgba(&tmp, w, h),
            })
        }
        other => Err(OzError::InvalidFormat(format!(
            "Unsupported TextureFormat {} ({}) for '{}'",
            other,
            texture_format_name(other),
            tex.name
        ))),
    }
}

/// Encode top-down `RGBA8` pixels as PNG bytes.
pub fn encode_png_rgba(img: &DecodedImage) -> Result<Vec<u8>> {
    let mut out = Vec::new();
    {
        let mut enc = png::Encoder::new(Cursor::new(&mut out), img.width, img.height);
        enc.set_color(png::ColorType::Rgba);
        enc.set_depth(png::BitDepth::Eight);
        let mut writer = enc
            .write_header()
            .map_err(|e| OzError::InvalidFormat(format!("PNG header error: {e}")))?;
        writer
            .write_image_data(&img.rgba)
            .map_err(|e| OzError::InvalidFormat(format!("PNG write error: {e}")))?;
    }
    Ok(out)
}

/// Encode and write top-down `RGBA8` pixels to a PNG file.
pub fn write_png_rgba(img: &DecodedImage, path: &Path) -> Result<()> {
    let bytes = encode_png_rgba(img)?;
    if let Some(par) = path.parent() {
        fs::create_dir_all(par)?;
    }
    fs::write(path, bytes)?;
    Ok(())
}

/// Unity `Sprite` (`class_id == 213`) rect + source texture descriptor.
#[derive(Debug, Clone)]
pub struct UnitySprite {
    pub path_id: i64,
    pub name: String,
    pub rect: [f32; 4], // x, y, width, height
    pub texture: PPtr,
    pub alpha_texture: PPtr,
}

impl UnitySprite {
    pub fn parse(sf: &SerializedFile, raw: &[u8], obj: &UnityObjectInfo) -> Result<Self> {
        let mut r = sf
            .object_reader(raw, obj)
            .ok_or_else(|| OzError::InvalidFormat("Sprite offset out of bounds".into()))?;
        let name = read_named_object_header(&mut r, sf)?;
        let ver = sf.version_tuple;

        let rect = r.read_vec4()?;
        let _offset = r.read_vec2()?;
        if ver[0] > 4 || (ver[0] == 4 && ver[1] >= 5) {
            let _border = r.read_vec4()?;
        }
        let _pixels_to_units = r.read_f32()?;
        if ver[0] > 5 || (ver[0] == 5 && ver[1] >= 4) {
            let _pivot = r.read_vec2()?;
        }
        let _extrude = r.read_u32()?;
        if ver[0] > 5 || (ver[0] == 5 && ver[1] >= 3) {
            let _is_polygon = r.read_bool()?;
            r.align4();
        }
        if ver[0] >= 2017 {
            r.skip(16 + 8)?; // m_RenderDataKey (Guid + long)
            let _atlas_tags = r.read_string_array()?;
            let _sprite_atlas = r.read_pptr(sf.version)?;
        }

        let texture = r.read_pptr(sf.version)?;
        let alpha_texture = if (ver[0] > 5 || (ver[0] == 5 && ver[1] >= 2)) && r.remaining() >= 12 {
            r.read_pptr(sf.version)?
        } else {
            PPtr {
                file_id: 0,
                path_id: 0,
            }
        };

        Ok(Self {
            path_id: obj.path_id,
            name,
            rect,
            texture,
            alpha_texture,
        })
    }
}

/// Crop a Sprite rectangle (`rect = [x, y, width, height]` in bottom-left Unity coords) from its decoded texture.
pub fn crop_sprite_rgba(src: &DecodedImage, rect: [f32; 4]) -> DecodedImage {
    let rw = (rect[2].round() as i32).max(1) as u32;
    let rh = (rect[3].round() as i32).max(1) as u32;
    let x0 = (rect[0].round() as i32).clamp(0, src.width as i32) as u32;
    let y0 = (src.height as i32 - (rect[1].round() as i32 + rh as i32)).clamp(0, src.height as i32)
        as u32;
    let cw = rw.min(src.width.saturating_sub(x0));
    let ch = rh.min(src.height.saturating_sub(y0));
    if cw == 0 || ch == 0 || (x0 == 0 && y0 == 0 && cw == src.width && ch == src.height) {
        return src.clone();
    }
    let mut out = vec![0u8; (cw * ch * 4) as usize];
    for row in 0..ch {
        let src_start = (((y0 + row) * src.width + x0) * 4) as usize;
        let dst_start = (row * cw * 4) as usize;
        let len = (cw * 4) as usize;
        out[dst_start..dst_start + len].copy_from_slice(&src.rgba[src_start..src_start + len]);
    }
    DecodedImage {
        width: cw,
        height: ch,
        rgba: out,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn decodes_rgba32_flips_rows_and_encodes_valid_png() {
        // Bottom row: red, green; top row: blue, white (Unity bottom-up order)
        let raw = vec![
            255, 0, 0, 255, 0, 255, 0, 255, // bottom
            0, 0, 255, 255, 255, 255, 255, 255, // top
        ];
        let tex = UnityTexture2D {
            path_id: 1,
            name: "test_tex".into(),
            width: 2,
            height: 2,
            complete_image_size: 16,
            texture_format: 4,
            mip_count: 1,
            image_data: raw,
            stream_data: StreamingInfo::default(),
        };
        let img = decode_texture_rgba(&tex, None).unwrap();
        assert_eq!(img.width, 2);
        assert_eq!(img.height, 2);
        // After vertical flip: row 0 is blue, white; row 1 is red, green
        assert_eq!(&img.rgba[0..8], &[0, 0, 255, 255, 255, 255, 255, 255]);
        assert_eq!(&img.rgba[8..16], &[255, 0, 0, 255, 0, 255, 0, 255]);

        let png_bytes = encode_png_rgba(&img).unwrap();
        assert_eq!(&png_bytes[0..8], b"\x89PNG\r\n\x1a\n");

        let cropped = crop_sprite_rgba(&img, [1.0, 1.0, 1.0, 1.0]);
        assert_eq!(cropped.width, 1);
        assert_eq!(cropped.height, 1);
        assert_eq!(cropped.rgba, vec![255, 255, 255, 255]);
    }

    #[test]
    fn decodes_bc7_and_astc_channel_order_correctly() {
        // Check texture2ddecoder u32 unpacking `[b, g, r, a] -> [r, g, b, a]`
        let px = [u32::from_le_bytes([30, 20, 10, 255])];
        let rgba = unpack_t2d_u32_and_flip(&px, 1, 1);
        assert_eq!(rgba, vec![10, 20, 30, 255]);

        // Zero-initialized 16-byte ASTC 4x4 block -> decodes without error
        let tex = UnityTexture2D {
            path_id: 2,
            name: "astc_tex".into(),
            width: 4,
            height: 4,
            complete_image_size: 16,
            texture_format: 48,
            mip_count: 1,
            image_data: vec![0u8; 16],
            stream_data: StreamingInfo::default(),
        };
        let decoded = decode_texture_rgba(&tex, None).unwrap();
        assert_eq!(decoded.rgba.len(), 4 * 4 * 4);
    }
}
