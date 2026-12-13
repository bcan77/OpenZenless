//! Pure-Rust Sophon protobuf manifest decoder for HoYoverse CDN downloads.

use crate::{OzError, Result};

#[derive(Debug, Default, Clone, PartialEq, Eq)]
pub struct SophonChunk {
    pub name: String,
    pub decompressed_md5: String,
    pub offset: u64,
    pub compressed_size: u64,
    pub decompressed_size: u64,
    pub compressed_md5: String,
}

#[derive(Debug, Default, Clone, PartialEq, Eq)]
pub struct SophonAsset {
    pub name: String,
    pub size: u64,
    pub md5: String,
    pub asset_type: u64,
    pub chunks: Vec<SophonChunk>,
}

fn read_varint(buf: &[u8], pos: &mut usize) -> Result<u64> {
    let mut val = 0u64;
    let mut shift = 0u32;
    while *pos < buf.len() {
        let b = buf[*pos];
        *pos += 1;
        val |= u64::from(b & 0x7F) << shift;
        if b & 0x80 == 0 {
            return Ok(val);
        }
        shift += 7;
        if shift >= 64 {
            return Err(OzError::InvalidFormat("Protobuf varint overflow".into()));
        }
    }
    Err(OzError::InvalidFormat(
        "Unexpected EOF in protobuf varint".into(),
    ))
}

enum ProtoValue<'a> {
    Varint(u64),
    Bytes(&'a [u8]),
    Fixed,
}

fn next_proto_field<'a>(buf: &'a [u8], pos: &mut usize) -> Result<Option<(u32, ProtoValue<'a>)>> {
    if *pos >= buf.len() {
        return Ok(None);
    }
    let tag = read_varint(buf, pos)?;
    let fn_num = (tag >> 3) as u32;
    let wt = (tag & 7) as u8;
    match wt {
        0 => Ok(Some((fn_num, ProtoValue::Varint(read_varint(buf, pos)?)))),
        2 => {
            let ln = read_varint(buf, pos)? as usize;
            let end = (*pos)
                .checked_add(ln)
                .ok_or_else(|| OzError::InvalidFormat("Protobuf length overflow".into()))?;
            if end > buf.len() {
                return Err(OzError::InvalidFormat(format!(
                    "Truncated length-delimited field at offset {}",
                    *pos
                )));
            }
            let slice = &buf[*pos..end];
            *pos = end;
            Ok(Some((fn_num, ProtoValue::Bytes(slice))))
        }
        1 => {
            if *pos + 8 > buf.len() {
                return Err(OzError::InvalidFormat("Truncated fixed64 field".into()));
            }
            *pos += 8;
            Ok(Some((fn_num, ProtoValue::Fixed)))
        }
        5 => {
            if *pos + 4 > buf.len() {
                return Err(OzError::InvalidFormat("Truncated fixed32 field".into()));
            }
            *pos += 4;
            Ok(Some((fn_num, ProtoValue::Fixed)))
        }
        _ => Err(OzError::InvalidFormat(format!(
            "Unsupported protobuf wire type {wt} at offset {}",
            *pos
        ))),
    }
}

fn decode_sophon_chunk(raw: &[u8]) -> Result<SophonChunk> {
    let mut chunk = SophonChunk::default();
    let mut pos = 0usize;
    while let Some((fn_num, value)) = next_proto_field(raw, &mut pos)? {
        match (fn_num, value) {
            (1, ProtoValue::Bytes(bytes)) => {
                chunk.name = String::from_utf8_lossy(bytes).into_owned()
            }
            (2, ProtoValue::Bytes(bytes)) => {
                chunk.decompressed_md5 = String::from_utf8_lossy(bytes).into_owned()
            }
            (3, ProtoValue::Varint(val)) => chunk.offset = val,
            (4, ProtoValue::Varint(val)) => chunk.compressed_size = val,
            (5, ProtoValue::Varint(val)) => chunk.decompressed_size = val,
            (7, ProtoValue::Bytes(bytes)) => {
                chunk.compressed_md5 = String::from_utf8_lossy(bytes).into_owned()
            }
            _ => {}
        }
    }
    Ok(chunk)
}

/// Decode a raw (decompressed) Sophon protobuf manifest into asset and chunk descriptors.
pub fn decode_sophon_manifest(raw: &[u8]) -> Result<Vec<SophonAsset>> {
    let mut assets = Vec::new();
    let mut pos = 0usize;
    while let Some((fn_num, value)) = next_proto_field(raw, &mut pos)? {
        let ProtoValue::Bytes(asset_bytes) = value else {
            continue;
        };
        if fn_num != 1 {
            continue;
        }
        let mut asset = SophonAsset::default();
        let mut apos = 0usize;
        while let Some((afn, avalue)) = next_proto_field(asset_bytes, &mut apos)? {
            match (afn, avalue) {
                (1, ProtoValue::Bytes(abytes)) => {
                    asset.name = String::from_utf8_lossy(abytes).into_owned()
                }
                (2, ProtoValue::Bytes(abytes)) => asset.chunks.push(decode_sophon_chunk(abytes)?),
                (3, ProtoValue::Varint(aval)) => asset.asset_type = aval,
                (4, ProtoValue::Varint(aval)) => asset.size = aval,
                (5, ProtoValue::Bytes(abytes)) => {
                    asset.md5 = String::from_utf8_lossy(abytes).into_owned()
                }
                _ => {}
            }
        }
        if asset.name.is_empty() || asset.asset_type == 64 {
            continue;
        }
        assets.push(asset);
    }
    Ok(assets)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn push_varint(out: &mut Vec<u8>, mut v: u64) {
        loop {
            let b = (v & 0x7F) as u8;
            v >>= 7;
            if v == 0 {
                out.push(b);
                break;
            }
            out.push(b | 0x80);
        }
    }

    fn push_bytes(out: &mut Vec<u8>, field: u32, data: &[u8]) {
        push_varint(out, u64::from((field << 3) | 2));
        push_varint(out, data.len() as u64);
        out.extend_from_slice(data);
    }

    fn push_uint(out: &mut Vec<u8>, field: u32, val: u64) {
        push_varint(out, u64::from(field << 3));
        push_varint(out, val);
    }

    #[test]
    fn decodes_sophon_assets_and_skips_directories() {
        let mut chunk = Vec::new();
        push_bytes(&mut chunk, 1, b"chunk_001");
        push_bytes(&mut chunk, 2, b"deadbeef");
        push_uint(&mut chunk, 3, 0);
        push_uint(&mut chunk, 4, 1024);
        push_uint(&mut chunk, 5, 2048);

        let mut file_asset = Vec::new();
        push_bytes(&mut file_asset, 1, b"Blocks/123.blk");
        push_bytes(&mut file_asset, 2, &chunk);
        push_uint(&mut file_asset, 3, 0);
        push_uint(&mut file_asset, 4, 2048);
        push_bytes(&mut file_asset, 5, b"cafebabe");

        let mut dir_asset = Vec::new();
        push_bytes(&mut dir_asset, 1, b"Blocks");
        push_uint(&mut dir_asset, 3, 64);

        let mut manifest = Vec::new();
        push_bytes(&mut manifest, 1, &dir_asset);
        push_bytes(&mut manifest, 1, &file_asset);

        let decoded = decode_sophon_manifest(&manifest).unwrap();
        assert_eq!(decoded.len(), 1);
        assert_eq!(decoded[0].name, "Blocks/123.blk");
        assert_eq!(decoded[0].size, 2048);
        assert_eq!(decoded[0].chunks.len(), 1);
        assert_eq!(decoded[0].chunks[0].compressed_size, 1024);
    }
}
