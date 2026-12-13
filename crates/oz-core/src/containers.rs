//! Binary container inspection, AKPK (`.pck`) parsing/extraction, and Wwise `.bnk` parsing.

use std::collections::HashSet;
use std::fmt::Write as _;
use std::fs::{self, File};
use std::io::{BufReader, BufWriter, Read, Seek, SeekFrom, Write};
use std::path::{Component, Path, PathBuf};

use crate::audio_map::AudioMap;
use crate::{OzError, Result};

/// Format byte count using 1024-based units matching OpenZenless Python UI.
pub fn human_size(n: u64) -> String {
    if n < 1024 {
        return format!("{n} B");
    }
    let mut val = n as f64 / 1024.0;
    for unit in ["KB", "MB", "GB"] {
        if val < 1024.0 || unit == "GB" {
            return format!("{val:.2} {unit}");
        }
        val /= 1024.0;
    }
    format!("{val:.2} GB")
}

/// Detect container magic signature from file header and extension.
pub fn detect_magic(path: &Path) -> (String, Vec<u8>) {
    let Ok(mut fh) = File::open(path) else {
        return ("Unreadable".to_string(), Vec::new());
    };
    let mut head = [0u8; 64];
    let n = fh.read(&mut head).unwrap_or(0);
    let slice = &head[..n];
    let ext = path
        .extension()
        .and_then(|s| s.to_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    let fname = path.file_name().and_then(|s| s.to_str()).unwrap_or("");

    let label = if slice.starts_with(b"blk\0") {
        "ZZZ BLK (blk\\0)".to_string()
    } else if ext == "blk" {
        "ZZZ BLK (obf/custom)".to_string()
    } else if slice.starts_with(b"UnityFS") {
        "UnityFS Bundle".to_string()
    } else if slice.starts_with(b"AKPK") {
        "Wwise AKPK Package".to_string()
    } else if slice.starts_with(b"BKHD") {
        "Wwise SoundBank (BKHD)".to_string()
    } else if slice.starts_with(b"RIFF") {
        "RIFF / Wwise WEM".to_string()
    } else if slice.starts_with(b"\x7fELF") {
        "ELF Shared Library".to_string()
    } else if slice.starts_with(b"PK\x03\x04") {
        "ZIP / APK Archive".to_string()
    } else if slice.starts_with(b"\xaf\x1b\xb1\xfa") {
        "Unity global-metadata".to_string()
    } else if fname == "global-metadata.dat" {
        "IL2CPP Metadata (obf)".to_string()
    } else if ext.is_empty() {
        "Binary".to_string()
    } else {
        ext.to_ascii_uppercase()
    };

    (label, slice.to_vec())
}

/// Format bytes into an uppercase 16-byte-wide hex/ASCII dump.
pub fn format_hex_dump(data: &[u8], base_offset: usize) -> String {
    let mut out = String::new();
    for (idx, chunk) in data.chunks(16).enumerate() {
        if idx > 0 {
            out.push('\n');
        }
        let off = base_offset + idx * 16;
        let _ = write!(out, "{off:08X}  ");

        let mut left = String::with_capacity(23);
        let mut right = String::with_capacity(23);
        let mut ascii = String::with_capacity(16);

        for (i, &b) in chunk.iter().enumerate() {
            let target = if i < 8 { &mut left } else { &mut right };
            if !target.is_empty() {
                target.push(' ');
            }
            let _ = write!(target, "{b:02X}");
            ascii.push(if (32..127).contains(&b) {
                char::from(b)
            } else {
                '.'
            });
        }
        let _ = write!(out, "{left:<23}  {right:<23}  |{ascii}|");
    }
    out
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum AkpkEntryKind {
    Bnk,
    Wem,
    Ext,
}

impl AkpkEntryKind {
    pub fn as_type_str(self) -> &'static str {
        match self {
            AkpkEntryKind::Bnk => "Wwise BNK",
            AkpkEntryKind::Wem => "Wwise WEM",
            AkpkEntryKind::Ext => "Wwise EXT",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct AkpkEntry {
    pub kind: AkpkEntryKind,
    pub id: u64,
    pub name: String,
    pub offset: u64,
    pub size: u32,
    pub lang_id: u32,
}

#[derive(Debug, Clone)]
pub struct AkpkArchive {
    pub header_size: u32,
    pub version: u32,
    pub lang_map_size: u32,
    pub bnk_table_size: u32,
    pub wem_table_size: u32,
    pub ext_table_size: u32,
    pub entries: Vec<AkpkEntry>,
}

#[inline]
fn read_le_u32(slice: &[u8], off: usize) -> u32 {
    u32::from_le_bytes(slice[off..off + 4].try_into().unwrap())
}

#[inline]
fn read_le_u64(slice: &[u8], off: usize) -> u64 {
    u64::from_le_bytes(slice[off..off + 8].try_into().unwrap())
}

/// Parse only the AKPK header and entry tables from a `.pck` file on disk.
pub fn parse_akpk(path: &Path) -> Result<AkpkArchive> {
    let fh = File::open(path)?;
    let mut reader = BufReader::new(fh);
    parse_akpk_reader(&mut reader)
}

/// Parse AKPK header and BNK/WEM/EXT entry tables from any seekable reader.
pub fn parse_akpk_reader<R: Read + Seek>(reader: &mut R) -> Result<AkpkArchive> {
    let mut hdr = [0u8; 28];
    if reader.read_exact(&mut hdr).is_err() || &hdr[..4] != b"AKPK" {
        return Err(OzError::InvalidFormat("Not a valid AKPK header".into()));
    }

    let header_size = read_le_u32(&hdr, 4);
    let version = read_le_u32(&hdr, 8);
    let lang_map_size = read_le_u32(&hdr, 12);
    let bnk_table_size = read_le_u32(&hdr, 16);
    let wem_table_size = read_le_u32(&hdr, 20);
    let ext_table_size = read_le_u32(&hdr, 24);

    reader.seek(SeekFrom::Start(28 + u64::from(lang_map_size)))?;

    let mut entries = Vec::new();
    for (kind, tbl_size, step) in [
        (AkpkEntryKind::Bnk, bnk_table_size, 20usize),
        (AkpkEntryKind::Wem, wem_table_size, 20usize),
        (AkpkEntryKind::Ext, ext_table_size, 24usize),
    ] {
        if tbl_size < 4 {
            if tbl_size > 0 {
                reader.seek(SeekFrom::Current(i64::from(tbl_size)))?;
            }
            continue;
        }
        let mut raw = vec![0u8; tbl_size as usize];
        reader.read_exact(&mut raw)?;
        let count = read_le_u32(&raw, 0) as usize;
        let max_entries = (raw.len() - 4) / step;
        let n = count.min(max_entries);
        entries.reserve(n);

        let mut pos = 4usize;
        for _ in 0..n {
            let (id, rest_off) = if kind == AkpkEntryKind::Ext {
                (read_le_u64(&raw, pos), pos + 8)
            } else {
                (u64::from(read_le_u32(&raw, pos)), pos + 4)
            };
            let align = read_le_u32(&raw, rest_off);
            let size = read_le_u32(&raw, rest_off + 4);
            let offset_blk = read_le_u32(&raw, rest_off + 8);
            let lang_id = read_le_u32(&raw, rest_off + 12);
            pos += step;

            let name = match kind {
                AkpkEntryKind::Bnk => format!("{id}.bnk"),
                AkpkEntryKind::Wem => format!("{id}.wem"),
                AkpkEntryKind::Ext => format!("{id:016x}.wem"),
            };

            entries.push(AkpkEntry {
                kind,
                id,
                name,
                offset: u64::from(offset_blk) * u64::from(align.max(1)),
                size,
                lang_id,
            });
        }
    }

    Ok(AkpkArchive {
        header_size,
        version,
        lang_map_size,
        bnk_table_size,
        wem_table_size,
        ext_table_size,
        entries,
    })
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct BnkEntry {
    pub id: u32,
    pub name: String,
    pub offset: usize,
    pub size: usize,
}

#[derive(Debug, Clone)]
pub struct BnkArchive {
    pub version: u32,
    pub bank_id: u32,
    pub chunks: Vec<String>,
    pub entries: Vec<BnkEntry>,
}

/// Parse Wwise BKHD SoundBank chunks (`BKHD` / `DIDX` / `DATA`) and embedded WEM offsets.
pub fn parse_bnk(data: &[u8]) -> Result<BnkArchive> {
    if data.len() < 8 || &data[..4] != b"BKHD" {
        return Err(OzError::InvalidFormat(
            "Not a valid Wwise BKHD SoundBank".into(),
        ));
    }

    let total_len = data.len();
    let mut version = 0u32;
    let mut bank_id = 0u32;
    let mut chunks = Vec::new();
    let mut didx_records: Vec<(u32, u32, u32)> = Vec::new();
    let mut data_offset: Option<usize> = None;
    let mut data_size = 0usize;

    let mut pos = 0usize;
    while pos + 8 <= total_len {
        let tag = &data[pos..pos + 4];
        let chunk_size = read_le_u32(data, pos + 4) as usize;
        let payload_start = pos + 8;
        let payload_end = total_len.min(payload_start.saturating_add(chunk_size));
        chunks.push(String::from_utf8_lossy(tag).into_owned());

        if tag == b"BKHD" && payload_end - payload_start >= 8 {
            version = read_le_u32(data, payload_start);
            bank_id = read_le_u32(data, payload_start + 4);
        } else if tag == b"DIDX" {
            let n_recs = (payload_end - payload_start) / 12;
            didx_records.reserve(n_recs);
            for i in 0..n_recs {
                let rec_off = payload_start + i * 12;
                didx_records.push((
                    read_le_u32(data, rec_off),
                    read_le_u32(data, rec_off + 4),
                    read_le_u32(data, rec_off + 8),
                ));
            }
        } else if tag == b"DATA" {
            data_offset = Some(payload_start);
            data_size = payload_end - payload_start;
        }
        pos = payload_end;
    }

    let mut entries = Vec::new();
    if let Some(d_off) = data_offset {
        for (wem_id, rel_off, wem_size) in didx_records {
            let rel = rel_off as usize;
            let sz = wem_size as usize;
            if sz > 0 && rel.checked_add(sz).is_some_and(|e| e <= data_size) {
                let abs_off = d_off + rel;
                if abs_off + sz <= total_len {
                    entries.push(BnkEntry {
                        id: wem_id,
                        name: format!("{wem_id}.wem"),
                        offset: abs_off,
                        size: sz,
                    });
                }
            }
        }
    }

    Ok(BnkArchive {
        version,
        bank_id,
        chunks,
        entries,
    })
}

/// Extract slices `(wem_id, bytes)` from an in-memory Wwise `.bnk`.
pub fn extract_bnk_wems(data: &[u8]) -> Result<Vec<(u32, &[u8])>> {
    let parsed = parse_bnk(data)?;
    Ok(parsed
        .entries
        .into_iter()
        .map(|e| (e.id, &data[e.offset..e.offset + e.size]))
        .collect())
}

#[derive(Debug, Default, Clone, Copy, PartialEq, Eq)]
pub struct ExtractStats {
    pub extracted: usize,
    pub mapped: usize,
    pub unmapped: usize,
    pub bytes_written: u64,
}

fn sanitize_rel_components(rel: &str) -> PathBuf {
    let norm = rel.replace('\\', "/");
    let mut out = PathBuf::new();
    for comp in Path::new(&norm).components() {
        if let Component::Normal(seg) = comp {
            out.push(seg);
        }
    }
    out
}

/// Stream entries out of a `.pck` archive, organizing mapped files via `AudioMap`.
pub fn extract_pck_entries(
    pck_path: &Path,
    out_dir: &Path,
    map: Option<&AudioMap>,
    ext_only: bool,
) -> Result<ExtractStats> {
    let ak = parse_akpk(pck_path)?;
    let mut fh = File::open(pck_path)?;
    fs::create_dir_all(out_dir)?;

    let mut stats = ExtractStats::default();
    let mut buf = Vec::new();
    let mut created_dirs: HashSet<PathBuf> = HashSet::new();

    for e in &ak.entries {
        if ext_only && e.kind != AkpkEntryKind::Ext {
            continue;
        }
        if e.size == 0 {
            continue;
        }

        let mut target = out_dir.to_path_buf();
        let mut is_mapped = false;
        if let Some(amap) = map {
            let lookup_key = if e.kind == AkpkEntryKind::Ext {
                format!("{:016x}", e.id)
            } else {
                e.id.to_string()
            };
            if let Some((rel, lang)) = amap.get_key(&lookup_key) {
                is_mapped = true;
                if !lang.is_empty() {
                    target.push(sanitize_rel_components(lang));
                }
                let mut rel_path = sanitize_rel_components(rel);
                if rel_path.extension().is_none() {
                    let ext = if e.kind == AkpkEntryKind::Bnk {
                        "bnk"
                    } else {
                        "wem"
                    };
                    rel_path.set_extension(ext);
                }
                target.push(rel_path);
            }
        }
        if !is_mapped {
            target.push("_unmapped");
            target.push(&e.name);
        }

        if let Some(parent) = target.parent() {
            if created_dirs.insert(parent.to_path_buf()) {
                fs::create_dir_all(parent)?;
            }
        }

        buf.resize(e.size as usize, 0);
        fh.seek(SeekFrom::Start(e.offset))?;
        fh.read_exact(&mut buf)?;

        let out_file = File::create(&target)?;
        let mut writer = BufWriter::new(out_file);
        writer.write_all(&buf)?;
        writer.flush()?;

        stats.extracted += 1;
        if is_mapped {
            stats.mapped += 1;
        } else {
            stats.unmapped += 1;
        }
        stats.bytes_written += u64::from(e.size);
    }

    Ok(stats)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Cursor;

    fn build_synthetic_akpk() -> Vec<u8> {
        // 1 BNK + 1 WEM + 1 EXT after header+tables (header 28 + lang 0 + bnk 24 + wem 24 + ext 28 = 104 bytes)
        let bnk_data = b"BKHD\x08\x00\x00\x00\x87\x00\x00\x00\x2a\x00\x00\x00";
        let wem_data = b"RIFF_WEM";
        let ext_data = b"RIFF_EXT_DATA";

        let bnk_off = 104u32;
        let wem_off = bnk_off + bnk_data.len() as u32;
        let ext_off = wem_off + wem_data.len() as u32;

        let mut buf = Vec::new();
        buf.extend_from_slice(b"AKPK");
        buf.extend_from_slice(&28u32.to_le_bytes()); // header_size
        buf.extend_from_slice(&1u32.to_le_bytes()); // version
        buf.extend_from_slice(&0u32.to_le_bytes()); // lang_map_size
        buf.extend_from_slice(&24u32.to_le_bytes()); // bnk_tbl_size (4 + 20)
        buf.extend_from_slice(&24u32.to_le_bytes()); // wem_tbl_size (4 + 20)
        buf.extend_from_slice(&28u32.to_le_bytes()); // ext_tbl_size (4 + 24)

        // BNK table
        buf.extend_from_slice(&1u32.to_le_bytes());
        buf.extend_from_slice(&111u32.to_le_bytes());
        buf.extend_from_slice(&1u32.to_le_bytes());
        buf.extend_from_slice(&(bnk_data.len() as u32).to_le_bytes());
        buf.extend_from_slice(&bnk_off.to_le_bytes());
        buf.extend_from_slice(&0u32.to_le_bytes());

        // WEM table
        buf.extend_from_slice(&1u32.to_le_bytes());
        buf.extend_from_slice(&222u32.to_le_bytes());
        buf.extend_from_slice(&1u32.to_le_bytes());
        buf.extend_from_slice(&(wem_data.len() as u32).to_le_bytes());
        buf.extend_from_slice(&wem_off.to_le_bytes());
        buf.extend_from_slice(&1u32.to_le_bytes());

        // EXT table
        buf.extend_from_slice(&1u32.to_le_bytes());
        buf.extend_from_slice(&0x0005_b294_fefe_e533u64.to_le_bytes());
        buf.extend_from_slice(&1u32.to_le_bytes());
        buf.extend_from_slice(&(ext_data.len() as u32).to_le_bytes());
        buf.extend_from_slice(&ext_off.to_le_bytes());
        buf.extend_from_slice(&2u32.to_le_bytes());

        assert_eq!(buf.len(), bnk_off as usize);
        buf.extend_from_slice(bnk_data);
        buf.extend_from_slice(wem_data);
        buf.extend_from_slice(ext_data);
        buf
    }

    #[test]
    fn akpk_roundtrip_parses_all_three_tables() {
        let raw = build_synthetic_akpk();
        let mut cursor = Cursor::new(raw);
        let ak = parse_akpk_reader(&mut cursor).unwrap();
        assert_eq!(ak.entries.len(), 3);
        assert_eq!(ak.entries[0].kind, AkpkEntryKind::Bnk);
        assert_eq!(ak.entries[0].name, "111.bnk");
        assert_eq!(ak.entries[1].kind, AkpkEntryKind::Wem);
        assert_eq!(ak.entries[1].name, "222.wem");
        assert_eq!(ak.entries[2].kind, AkpkEntryKind::Ext);
        assert_eq!(ak.entries[2].name, "0005b294fefee533.wem");
    }

    #[test]
    fn bnk_parse_and_extract_wems() {
        let mut bnk = Vec::new();
        bnk.extend_from_slice(b"BKHD");
        bnk.extend_from_slice(&8u32.to_le_bytes());
        bnk.extend_from_slice(&135u32.to_le_bytes());
        bnk.extend_from_slice(&9876u32.to_le_bytes());

        bnk.extend_from_slice(b"DIDX");
        bnk.extend_from_slice(&12u32.to_le_bytes());
        bnk.extend_from_slice(&555u32.to_le_bytes());
        bnk.extend_from_slice(&0u32.to_le_bytes());
        bnk.extend_from_slice(&4u32.to_le_bytes());

        bnk.extend_from_slice(b"DATA");
        bnk.extend_from_slice(&4u32.to_le_bytes());
        bnk.extend_from_slice(b"RIFF");

        let parsed = parse_bnk(&bnk).unwrap();
        assert_eq!(parsed.version, 135);
        assert_eq!(parsed.bank_id, 9876);
        assert_eq!(parsed.chunks, vec!["BKHD", "DIDX", "DATA"]);

        let wems = extract_bnk_wems(&bnk).unwrap();
        assert_eq!(wems, vec![(555u32, b"RIFF".as_slice())]);
    }
}
