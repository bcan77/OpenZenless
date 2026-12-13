//! Native pure-Rust Wwise audio mapper, `.ozam` binary reader/writer, and `.pck` scanner.

use std::collections::{HashMap, HashSet};
use std::fs::{self, File};
use std::io::{BufReader, BufWriter, Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use flate2::read::ZlibDecoder;
use flate2::write::ZlibEncoder;
use flate2::Compression;
use rayon::prelude::*;
use serde_json::{Map, Value};

use crate::containers::{parse_akpk, AkpkEntryKind};
use crate::hash::{wwise_fnv1_32, wwise_fnv1_64, FastU64Map, FastU64Set};
use crate::mhy::parse_blk_bundles;
use crate::unity::SerializedFile;
use crate::{resolve_files_root, OzError, Result};

pub const KNOWN_VOICEDATA_BLKS: [&str; 2] = ["4243375213.blk", "3039806348.blk"];

pub const OZAM_MAGIC: &[u8; 6] = b"OZAM\x01\x00";
pub const WWISE_LANGUAGES: [&str; 4] =
    ["Chinese(PRC)", "English(EN)", "Japanese(JP)", "Korean(KR)"];
const LEGACY_FALLBACK_FOLDERS: [&str; 7] = [
    "VO_Test",
    "VO_NPC",
    "VO_Unknow1",
    "VO_Player",
    "VO_Belle",
    "VO_Wise",
    "Vo_VoiceOnly",
];

#[inline]
fn read_le_u32(slice: &[u8], off: usize) -> u32 {
    u32::from_le_bytes(slice[off..off + 4].try_into().unwrap())
}

#[inline]
fn read_le_u64(slice: &[u8], off: usize) -> u64 {
    u64::from_le_bytes(slice[off..off + 8].try_into().unwrap())
}

#[derive(Debug, Default, Clone)]
pub struct VoiceData {
    pub all_external_events: Vec<String>,
    pub all_prefixes: Vec<String>,
    pub entries: Vec<(String, String, u32)>,
    pub specific_pcks: Vec<String>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum VoiceSection {
    None,
    Events,
    Prefixes,
    VoidBlocks,
    Pcks,
}

fn parse_first_quoted(s: &str) -> Option<&str> {
    let rest = s.strip_prefix('"')?;
    let end = rest.find('"')?;
    if end == 0 {
        None
    } else {
        Some(&rest[..end])
    }
}

fn parse_voicedata_pair(s: &str) -> Option<(u32, &str)> {
    let digits_end = s.bytes().take_while(|b| b.is_ascii_digit()).count();
    if digits_end == 0 {
        return None;
    }
    let id: u32 = s[..digits_end].parse().ok()?;
    let mut rest = s[digits_end..].trim_start();
    if let Some(after_comma) = rest.strip_prefix(',') {
        rest = after_comma.trim_start();
    }
    let after_slashes = rest.strip_prefix("//")?.trim();
    if after_slashes.is_empty() {
        None
    } else {
        Some((id, after_slashes))
    }
}

/// Parse ZZZ's Unity `VoiceData` JSONC TextAsset into structured sections and `(prefix, name, fnv32)` entries.
pub fn parse_voicedata_text(raw: &[u8]) -> VoiceData {
    let Some(start) = raw.iter().position(|&b| b == b'{') else {
        return VoiceData::default();
    };
    let text = String::from_utf8_lossy(&raw[start..]);
    let mut out = VoiceData::default();
    let mut section = VoiceSection::None;
    let mut cur_prefix = String::new();

    for line in text.lines() {
        let s = line.trim();
        if s.is_empty() {
            continue;
        }
        if s.starts_with("\"allExternalEvents\":") {
            section = VoiceSection::Events;
            continue;
        }
        if s.starts_with("\"allPrefixes\":") {
            section = VoiceSection::Prefixes;
            continue;
        }
        if s.starts_with("\"voidBlocks\":") {
            section = VoiceSection::VoidBlocks;
            continue;
        }
        if s.starts_with("\"specificPckList\":") {
            section = VoiceSection::Pcks;
            continue;
        }
        if s.starts_with(']') {
            section = VoiceSection::None;
            continue;
        }

        match section {
            VoiceSection::Events => {
                if let Some(tok) = parse_first_quoted(s) {
                    out.all_external_events.push(tok.to_string());
                }
            }
            VoiceSection::Prefixes => {
                if let Some(tok) = parse_first_quoted(s) {
                    out.all_prefixes.push(tok.to_string());
                }
            }
            VoiceSection::VoidBlocks => {
                if let Some(comment) = s.strip_prefix("//") {
                    cur_prefix = comment.trim().trim_matches('/').to_string();
                } else if !cur_prefix.is_empty() {
                    if let Some((id, name)) = parse_voicedata_pair(s) {
                        out.entries.push((cur_prefix.clone(), name.to_string(), id));
                    }
                }
            }
            VoiceSection::Pcks => {
                if let Some(tok) = parse_first_quoted(s) {
                    out.specific_pcks.push(tok.to_string());
                }
            }
            VoiceSection::None => {}
        }
    }

    out
}

#[inline]
fn parse_node_base_parent(pl: &[u8], start: usize) -> Option<u32> {
    let mut p = start;
    if p + 2 > pl.len() {
        return None;
    }
    p += 1; // isOverrideParentFX
    let nfx = usize::from(pl[p]);
    p += 1;
    if nfx > 0 {
        p += 1 + nfx * 7;
    }
    if p + 9 > pl.len() {
        return None;
    }
    p += 1 + 4; // bOverrideAttachmentParams + OverrideBusId
    Some(read_le_u32(pl, p))
}

#[derive(Debug, Default, Clone)]
pub struct BnkHirc {
    pub events: HashMap<u32, Vec<u32>>,
    pub actions: HashMap<u32, u32>,
    pub sounds: HashMap<u32, (u32, u32)>,
    pub parents: HashMap<u32, u32>,
    pub didx: HashSet<u32>,
}

/// Parse Wwise BKHD v135 `HIRC` and `DIDX` chunks for deterministic Event -> WEM resolution.
pub fn parse_bnk_hirc(bnk_bytes: &[u8]) -> BnkHirc {
    let mut res = BnkHirc::default();
    let total = bnk_bytes.len();
    let mut pos = 0usize;

    while pos + 8 <= total {
        let tag = &bnk_bytes[pos..pos + 4];
        let sz = read_le_u32(bnk_bytes, pos + 4) as usize;
        let body_start = pos + 8;
        let Some(body_end) = body_start.checked_add(sz) else {
            break;
        };
        if body_end > total {
            break;
        }
        let body = &bnk_bytes[body_start..body_end];

        if tag == b"DIDX" {
            for i in 0..(sz / 12) {
                res.didx.insert(read_le_u32(body, i * 12));
            }
        } else if tag == b"HIRC" && sz >= 4 {
            let cnt = read_le_u32(body, 0) as usize;
            let mut p = 4usize;
            for _ in 0..cnt {
                if p + 5 > body.len() {
                    break;
                }
                let ht = body[p];
                let hsz = read_le_u32(body, p + 1) as usize;
                let pl_start = p + 5;
                let Some(pl_end) = pl_start.checked_add(hsz) else {
                    break;
                };
                if pl_end > body.len() {
                    break;
                }
                let pl = &body[pl_start..pl_end];
                p = pl_end;
                if pl.len() < 4 {
                    continue;
                }
                let oid = read_le_u32(pl, 0);
                match ht {
                    4 if pl.len() >= 5 => {
                        let act_cnt = usize::from(pl[4]);
                        if 5 + act_cnt * 4 <= pl.len() {
                            let acts = (0..act_cnt)
                                .map(|i| read_le_u32(pl, 5 + i * 4))
                                .collect::<Vec<_>>();
                            res.events.insert(oid, acts);
                        }
                    }
                    3 if pl.len() >= 10 => {
                        let target_id = read_le_u32(pl, 6);
                        if target_id != 0 {
                            res.actions.insert(oid, target_id);
                        }
                    }
                    2 if pl.len() >= 18 => {
                        let wem_id = read_le_u32(pl, 9);
                        let par = parse_node_base_parent(pl, 18).unwrap_or(0);
                        if wem_id != 0 {
                            res.sounds.insert(oid, (wem_id, par));
                        }
                        if par != 0 {
                            res.parents.insert(oid, par);
                        }
                    }
                    5 | 6 | 7 | 9 => {
                        if let Some(par) = parse_node_base_parent(pl, 4) {
                            if par != 0 {
                                res.parents.insert(oid, par);
                            }
                        }
                    }
                    _ => {}
                }
            }
        }
        pos = body_end;
    }

    res
}

/// Resolve `{event_id: {wem_id, ...}}` for one SoundBank's parsed `HIRC` hierarchy.
pub fn resolve_hirc_event_wems(
    parsed: &BnkHirc,
    valid_wems: Option<&HashSet<u32>>,
) -> HashMap<u32, HashSet<u32>> {
    if parsed.events.is_empty() {
        return HashMap::new();
    }

    let mut children: HashMap<u32, Vec<u32>> = HashMap::new();
    for (&nid, &par) in &parsed.parents {
        if par != 0 {
            children.entry(par).or_default().push(nid);
        }
    }

    let mut out: HashMap<u32, HashSet<u32>> = HashMap::new();
    for (&ev_id, act_ids) in &parsed.events {
        let mut stack: Vec<u32> = act_ids
            .iter()
            .filter_map(|aid| parsed.actions.get(aid).copied())
            .collect();
        if stack.is_empty() {
            continue;
        }
        let mut seen = HashSet::new();
        let mut wems = HashSet::new();
        while let Some(cur) = stack.pop() {
            if !seen.insert(cur) {
                continue;
            }
            if let Some(&(wid, _)) = parsed.sounds.get(&cur) {
                let valid = valid_wems
                    .map(|s| s.contains(&wid) || parsed.didx.contains(&wid))
                    .unwrap_or(true);
                if valid {
                    wems.insert(wid);
                }
            }
            if let Some(ch_list) = children.get(&cur) {
                for &ch in ch_list {
                    if !seen.contains(&ch) {
                        stack.push(ch);
                    }
                }
            }
        }
        if !wems.is_empty() {
            out.insert(ev_id, wems);
        }
    }

    out
}

#[derive(Debug, Clone)]
pub struct AudioMap {
    pub paths: Vec<String>,
    pub ext_keys: FastU64Map<(u32, u8)>,
    pub wem_keys: HashMap<String, String>,
    pub languages: Vec<String>,
    pub meta: Map<String, Value>,
    pub source_format: String,
}

impl AudioMap {
    /// Resolve a 16-char hex EXT stem or 32-bit WEM stem to `(rel_path, language)`.
    pub fn get_key(&self, key: &str) -> Option<(&str, &str)> {
        let mut norm = key.trim();
        if norm.len() >= 4 && norm[norm.len() - 4..].eq_ignore_ascii_case(".wem") {
            norm = &norm[..norm.len() - 4];
        }
        if norm.is_empty() {
            return None;
        }

        if norm.len() == 16 {
            if let Ok(h) = u64::from_str_radix(norm, 16) {
                if let Some(&(p_idx, l_idx)) = self.ext_keys.get(&h) {
                    if let Some(rel) = self.paths.get(p_idx as usize) {
                        let lang = self
                            .languages
                            .get(usize::from(l_idx))
                            .map(String::as_str)
                            .unwrap_or("");
                        return Some((rel.as_str(), lang));
                    }
                }
            }
        }

        if let Some(wrel) = self.wem_keys.get(norm) {
            return Some((wrel.as_str(), ""));
        }
        let lower = norm.to_ascii_lowercase();
        if let Some(wrel) = self.wem_keys.get(&lower) {
            return Some((wrel.as_str(), ""));
        }
        None
    }

    /// Atomically serialize this audio map in `.ozam` v1 binary format (100% Python-compatible).
    pub fn save_ozam(&self, out_path: &Path) -> Result<()> {
        if let Some(parent) = out_path.parent() {
            fs::create_dir_all(parent)?;
        }

        let paths_blob = self.paths.join("\n").into_bytes();
        let wem_blob = serde_json::to_vec(&self.wem_keys)?;

        let body_cap = 12 + paths_blob.len() + self.ext_keys.len() * 13 + wem_blob.len();
        let mut raw_body = Vec::with_capacity(body_cap);
        raw_body.extend_from_slice(&(paths_blob.len() as u32).to_le_bytes());
        raw_body.extend_from_slice(&paths_blob);
        raw_body.extend_from_slice(&(self.ext_keys.len() as u32).to_le_bytes());
        for (&h, &(p_idx, l_idx)) in &self.ext_keys {
            raw_body.extend_from_slice(&h.to_le_bytes());
            raw_body.extend_from_slice(&p_idx.to_le_bytes());
            raw_body.push(l_idx);
        }
        raw_body.extend_from_slice(&(wem_blob.len() as u32).to_le_bytes());
        raw_body.extend_from_slice(&wem_blob);

        let mut encoder = ZlibEncoder::new(Vec::new(), Compression::new(6));
        encoder.write_all(&raw_body)?;
        let comp_body = encoder.finish()?;

        let header_val = serde_json::json!({
            "version": 1,
            "languages": self.languages,
            "path_count": self.paths.len(),
            "ext_key_count": self.ext_keys.len(),
            "wem_key_count": self.wem_keys.len(),
            "meta": self.meta,
        });
        let header_bytes = serde_json::to_vec(&header_val)?;

        let tmp_name = format!(
            "{}.tmp",
            out_path
                .file_name()
                .and_then(|s| s.to_str())
                .unwrap_or("map.ozam")
        );
        let tmp_path = out_path.with_file_name(tmp_name);
        {
            let fh = File::create(&tmp_path)?;
            let mut w = BufWriter::new(fh);
            w.write_all(OZAM_MAGIC)?;
            w.write_all(&(header_bytes.len() as u32).to_le_bytes())?;
            w.write_all(&header_bytes)?;
            w.write_all(&comp_body)?;
            w.flush()?;
        }
        fs::rename(&tmp_path, out_path)?;
        Ok(())
    }
}

/// Load a compact `.ozam` binary file written by OpenZenless Python v1.2+ or `AudioMap::save_ozam`.
pub fn load_ozam(path: &Path) -> Result<AudioMap> {
    let data = fs::read(path)?;
    if data.len() < OZAM_MAGIC.len() + 4 || &data[..OZAM_MAGIC.len()] != OZAM_MAGIC {
        return Err(OzError::InvalidFormat(format!(
            "Invalid .ozam header in {}",
            path.display()
        )));
    }
    let mut pos = OZAM_MAGIC.len();
    let hdr_len = read_le_u32(&data, pos) as usize;
    pos += 4;
    if pos + hdr_len > data.len() {
        return Err(OzError::InvalidFormat("Truncated .ozam JSON header".into()));
    }
    let header: Value = serde_json::from_slice(&data[pos..pos + hdr_len])?;
    pos += hdr_len;

    let mut decoder = ZlibDecoder::new(&data[pos..]);
    let mut body = Vec::new();
    decoder.read_to_end(&mut body)?;

    let mut bpos = 0usize;
    if bpos + 4 > body.len() {
        return Err(OzError::InvalidFormat("Truncated .ozam paths block".into()));
    }
    let paths_len = read_le_u32(&body, bpos) as usize;
    bpos += 4;
    if bpos + paths_len > body.len() {
        return Err(OzError::InvalidFormat("Truncated .ozam paths data".into()));
    }
    let paths_raw = std::str::from_utf8(&body[bpos..bpos + paths_len])
        .map_err(|e| OzError::InvalidFormat(format!("Invalid UTF-8 in .ozam paths: {e}")))?;
    let paths: Vec<String> = if paths_raw.is_empty() {
        Vec::new()
    } else {
        paths_raw.split('\n').map(str::to_string).collect()
    };
    bpos += paths_len;

    if bpos + 4 > body.len() {
        return Err(OzError::InvalidFormat("Truncated .ozam ext count".into()));
    }
    let ext_cnt = read_le_u32(&body, bpos) as usize;
    bpos += 4;
    let ext_bytes = ext_cnt * 13;
    if bpos + ext_bytes > body.len() {
        return Err(OzError::InvalidFormat("Truncated .ozam ext table".into()));
    }

    let mut ext_keys = FastU64Map::with_capacity_and_hasher(ext_cnt, Default::default());
    for chunk in body[bpos..bpos + ext_bytes].as_chunks::<13>().0 {
        let h = read_le_u64(chunk, 0);
        let p_idx = read_le_u32(chunk, 8);
        let l_idx = chunk[12];
        ext_keys.insert(h, (p_idx, l_idx));
    }
    bpos += ext_bytes;

    if bpos + 4 > body.len() {
        return Err(OzError::InvalidFormat("Truncated .ozam wem length".into()));
    }
    let wem_len = read_le_u32(&body, bpos) as usize;
    bpos += 4;
    if bpos + wem_len > body.len() {
        return Err(OzError::InvalidFormat("Truncated .ozam wem JSON".into()));
    }
    let wem_keys: HashMap<String, String> = if wem_len > 0 {
        serde_json::from_slice(&body[bpos..bpos + wem_len])?
    } else {
        HashMap::new()
    };

    let languages = header
        .get("languages")
        .and_then(|v| v.as_array())
        .map(|arr| {
            arr.iter()
                .filter_map(|v| v.as_str().map(str::to_string))
                .collect::<Vec<_>>()
        })
        .filter(|v| !v.is_empty())
        .unwrap_or_else(|| WWISE_LANGUAGES.iter().map(|s| (*s).to_string()).collect());

    let meta = header
        .get("meta")
        .and_then(|v| v.as_object())
        .cloned()
        .unwrap_or_default();

    Ok(AudioMap {
        paths,
        ext_keys,
        wem_keys,
        languages,
        meta,
        source_format: "native_ozam".to_string(),
    })
}

#[derive(Debug, Default)]
pub struct PckScanResult {
    pub ext_hashes: FastU64Set,
    pub wem_ids: HashSet<u32>,
    pub soundbank_pcks: Vec<PathBuf>,
    pub pck_count: usize,
}

fn collect_pck_files(dir: &Path, out: &mut Vec<PathBuf>) {
    let Ok(rd) = fs::read_dir(dir) else {
        return;
    };
    let mut entries: Vec<PathBuf> = rd.filter_map(|e| e.ok().map(|d| d.path())).collect();
    entries.sort();
    for path in entries {
        if path.is_dir() {
            collect_pck_files(&path, out);
        } else if path
            .extension()
            .and_then(|s| s.to_str())
            .is_some_and(|e| e.eq_ignore_ascii_case("pck"))
        {
            out.push(path);
        }
    }
}

/// Scan `<files_root>/Audio/**/*.pck` in parallel using `rayon`.
pub fn scan_audio_pcks(game_root: &Path) -> PckScanResult {
    let files_root = resolve_files_root(game_root);
    let audio_dir = files_root.join("Audio");
    if !audio_dir.is_dir() {
        return PckScanResult::default();
    }

    let mut pck_paths = Vec::new();
    collect_pck_files(&audio_dir, &mut pck_paths);
    let pck_count = pck_paths.len();

    let per_file: Vec<(Option<PathBuf>, Vec<u64>, Vec<u32>)> = pck_paths
        .par_iter()
        .map(|pck| {
            let is_sb = pck
                .file_name()
                .and_then(|s| s.to_str())
                .is_some_and(|n| n.to_ascii_lowercase().contains("soundbank_"));
            let sb_path = if is_sb { Some(pck.clone()) } else { None };
            let Ok(ak) = parse_akpk(pck) else {
                return (sb_path, Vec::new(), Vec::new());
            };
            let mut exts = Vec::new();
            let mut wems = Vec::new();
            for e in &ak.entries {
                match e.kind {
                    AkpkEntryKind::Ext => exts.push(e.id),
                    AkpkEntryKind::Wem => {
                        if let Ok(w) = u32::try_from(e.id) {
                            wems.push(w);
                        }
                    }
                    AkpkEntryKind::Bnk => {}
                }
            }
            (sb_path, exts, wems)
        })
        .collect();

    let mut ext_hashes = FastU64Set::default();
    let mut wem_ids = HashSet::new();
    let mut soundbank_pcks = Vec::new();
    for (sb, exts, wems) in per_file {
        if let Some(p) = sb {
            soundbank_pcks.push(p);
        }
        ext_hashes.extend(exts);
        wem_ids.extend(wems);
    }

    PckScanResult {
        ext_hashes,
        wem_ids,
        soundbank_pcks,
        pck_count,
    }
}

/// Generate ordered legacy path permutations for Pass 2 fallback resolution.
pub fn legacy_path_candidates(pref: &str, name: &str) -> Vec<String> {
    let pclean = pref.trim_matches('/');
    let parts: Vec<&str> = pclean.split('/').filter(|x| !x.is_empty()).collect();
    let top = parts.first().copied().unwrap_or("");

    let mut cands = Vec::with_capacity(18);
    cands.push(format!("{pclean}/{name}"));
    if !top.is_empty() {
        cands.push(format!("Ex/{top}/{name}"));
    }
    if parts.len() >= 2 {
        cands.push(format!(
            "Ex/{}/{}/{}",
            parts[0],
            parts[parts.len() - 1],
            name
        ));
    }

    let mut seen_toks = HashSet::new();
    for tok in name.split('_') {
        if tok.len() < 2 || tok.bytes().all(|b| b.is_ascii_digit()) {
            continue;
        }
        let tl = tok.to_ascii_lowercase();
        if !seen_toks.insert(tl) {
            continue;
        }
        cands.push(format!("Ex/{pclean}/VO_{tok}/{name}"));
        if !top.is_empty() {
            cands.push(format!("Ex/{top}/VO_{tok}/{name}"));
        }
    }

    for sub in LEGACY_FALLBACK_FOLDERS {
        cands.push(format!("Ex/{pclean}/{sub}/{name}"));
        if !top.is_empty() {
            cands.push(format!("Ex/{top}/{sub}/{name}"));
        }
    }

    cands
}

/// Harvest `(fnv1_32(name) -> name)` mappings from VoiceData external events and `global-metadata.dat`.
pub fn harvest_event_names(files_root: &Path, external_events: &[String]) -> HashMap<u32, String> {
    let mut ev_map: HashMap<u32, String> = HashMap::new();
    for ev in external_events {
        if !ev.is_empty() {
            ev_map
                .entry(wwise_fnv1_32(ev))
                .or_insert_with(|| ev.clone());
        }
    }

    let gm = files_root
        .join("il2cpp")
        .join("Metadata")
        .join("global-metadata.dat");
    if let Ok(raw) = fs::read(gm) {
        let mut i = 0usize;
        let len = raw.len();
        while i < len {
            let prefix_len = if raw[i..].starts_with(b"Play_") || raw[i..].starts_with(b"Stop_") {
                5
            } else if raw[i..].starts_with(b"BGM_") {
                4
            } else if raw[i..].starts_with(b"VO_") {
                3
            } else {
                i += 1;
                continue;
            };
            let mut end = i + prefix_len;
            while end < len
                && (end - i) < 85
                && (raw[end].is_ascii_alphanumeric() || raw[end] == b'_')
            {
                end += 1;
            }
            let suffix_len = end - (i + prefix_len);
            if (3..=80).contains(&suffix_len) {
                if let Ok(name) = std::str::from_utf8(&raw[i..end]) {
                    ev_map
                        .entry(wwise_fnv1_32(name))
                        .or_insert_with(|| name.to_string());
                }
            }
            i = end.max(i + 1);
        }
    }

    ev_map
}

fn map_soundbank_hirc_wems(
    soundbank_pcks: &[PathBuf],
    event_id_to_name: &HashMap<u32, String>,
    valid_stream_wems: &HashSet<u32>,
) -> HashMap<String, String> {
    if soundbank_pcks.is_empty() || event_id_to_name.is_empty() {
        return HashMap::new();
    }
    let valid_opt = if valid_stream_wems.is_empty() {
        None
    } else {
        Some(valid_stream_wems)
    };

    let per_pck: Vec<Vec<(String, String)>> = soundbank_pcks
        .par_iter()
        .map(|pck| {
            let Ok(ak) = parse_akpk(pck) else {
                return Vec::new();
            };
            let Ok(fh) = File::open(pck) else {
                return Vec::new();
            };
            let mut reader = BufReader::new(fh);
            let mut pairs = Vec::new();
            let mut bnk_buf = Vec::new();

            for e in &ak.entries {
                if e.kind != AkpkEntryKind::Bnk || e.size == 0 {
                    continue;
                }
                bnk_buf.resize(e.size as usize, 0);
                if reader.seek(SeekFrom::Start(e.offset)).is_err()
                    || reader.read_exact(&mut bnk_buf).is_err()
                {
                    continue;
                }
                if !bnk_buf.windows(4).any(|w| w == b"HIRC") {
                    continue;
                }
                let mut parsed = parse_bnk_hirc(&bnk_buf);
                if parsed.events.is_empty() {
                    continue;
                }
                parsed
                    .events
                    .retain(|ev_id, _| event_id_to_name.contains_key(ev_id));
                if parsed.events.is_empty() {
                    continue;
                }
                for (ev_id, wset) in resolve_hirc_event_wems(&parsed, valid_opt) {
                    if let Some(ev_name) = event_id_to_name.get(&ev_id) {
                        for wid in wset {
                            pairs.push((wid.to_string(), format!("Events\\{ev_name}\\{wid}")));
                        }
                    }
                }
            }
            pairs
        })
        .collect();

    let mut wem_keys = HashMap::new();
    for pairs in per_pck {
        for (k, v) in pairs {
            wem_keys.entry(k).or_insert(v);
        }
    }
    wem_keys
}

/// Build an `AudioMap` from parsed `VoiceData` entries using parallel Pass 1 hashing, Pass 2 legacy resolution, and Pass 3 HIRC SoundBank mapping.
pub fn build_audio_map_from_records(
    entries: &[(String, String, u32)],
    external_events: &[String],
    local_ext_hashes: &FastU64Set,
    local_wem_ids: &HashSet<u32>,
    soundbank_pcks: &[PathBuf],
    event_id_to_name: Option<&HashMap<u32, String>>,
) -> AudioMap {
    let mut pair_list: Vec<(String, String)> = Vec::new();
    let mut seen_pairs: HashSet<(String, String)> = HashSet::new();
    for (pref, name, _) in entries {
        let pclean = pref.trim_matches(|c| c == '/' || c == '\\');
        let n = name.trim();
        if pclean.is_empty() || n.is_empty() {
            continue;
        }
        let key = (pclean.to_lowercase(), n.to_lowercase());
        if seen_pairs.insert(key) {
            pair_list.push((pclean.to_string(), n.to_string()));
        }
    }

    let lang_lows: Vec<String> = WWISE_LANGUAGES
        .iter()
        .map(|l| format!("{}/", l.to_lowercase()))
        .collect();

    let pass1_rows: Vec<(String, [u64; 4], bool)> = pair_list
        .par_iter()
        .map(|(pclean, name)| {
            let slash_pref = pclean.replace('\\', "/");
            let bs_pref = pclean.replace('/', "\\");
            let rel_bs = format!("Ex\\{bs_pref}\\{name}");
            let mut hashes = [0u64; 4];
            let mut hit_any = false;
            for (l_idx, lp) in lang_lows.iter().enumerate() {
                let full = format!("{lp}ex/{slash_pref}/{name}.wem");
                let h = wwise_fnv1_64(&full);
                hashes[l_idx] = h;
                if local_ext_hashes.contains(&h) {
                    hit_any = true;
                }
            }
            (rel_bs, hashes, hit_any)
        })
        .collect();

    let mut canonical_paths = Vec::with_capacity(pair_list.len());
    let mut path_idx_by_low: HashMap<String, u32> = HashMap::with_capacity(pair_list.len());
    let mut ext_keys =
        FastU64Map::with_capacity_and_hasher(pair_list.len() * 4, Default::default());
    let mut matched_local = FastU64Set::default();
    let mut unmatched_indices = Vec::new();

    for (idx, (rel_bs, hashes, hit_any)) in pass1_rows.into_iter().enumerate() {
        let p_idx = canonical_paths.len() as u32;
        path_idx_by_low.insert(rel_bs.to_ascii_lowercase(), p_idx);
        canonical_paths.push(rel_bs);
        for (l_idx, h) in hashes.into_iter().enumerate() {
            ext_keys.insert(h, (p_idx, l_idx as u8));
            if local_ext_hashes.contains(&h) {
                matched_local.insert(h);
            }
        }
        if !local_ext_hashes.is_empty() && !hit_any {
            unmatched_indices.push(idx);
        }
    }

    if !local_ext_hashes.is_empty() && !unmatched_indices.is_empty() {
        let mut remaining: FastU64Set = local_ext_hashes
            .iter()
            .copied()
            .filter(|h| !matched_local.contains(h))
            .collect();

        if !remaining.is_empty() {
            for idx in unmatched_indices {
                if remaining.is_empty() {
                    break;
                }
                let (ref pclean, ref name) = pair_list[idx];
                let mut matched_cand: Option<String> = None;
                'cand_loop: for cand in legacy_path_candidates(pclean, name) {
                    let c_sl = cand.replace('\\', "/");
                    let c_trim = c_sl.trim_matches('/');
                    for lp in &lang_lows {
                        let h = wwise_fnv1_64(&format!("{lp}{c_trim}.wem"));
                        if remaining.contains(&h) {
                            matched_cand = Some(c_trim.to_string());
                            break 'cand_loop;
                        }
                    }
                }
                if let Some(mc) = matched_cand {
                    let cand_bs = mc.replace('/', "\\");
                    let low = cand_bs.to_ascii_lowercase();
                    let p_idx = match path_idx_by_low.get(&low).copied() {
                        Some(existing) => existing,
                        None => {
                            let new_idx = canonical_paths.len() as u32;
                            canonical_paths.push(cand_bs);
                            path_idx_by_low.insert(low, new_idx);
                            new_idx
                        }
                    };
                    for (l_idx, lp) in lang_lows.iter().enumerate() {
                        let h = wwise_fnv1_64(&format!("{lp}{mc}.wem"));
                        ext_keys.entry(h).or_insert((p_idx, l_idx as u8));
                        if remaining.remove(&h) {
                            matched_local.insert(h);
                        }
                    }
                }
            }
        }
    }

    let wem_keys = match event_id_to_name {
        Some(ev_map) if !soundbank_pcks.is_empty() && !ev_map.is_empty() => {
            map_soundbank_hirc_wems(soundbank_pcks, ev_map, local_wem_ids)
        }
        _ => HashMap::new(),
    };

    let tot_local = local_ext_hashes.len();
    let cov_pct = if tot_local > 0 {
        ((matched_local.len() as f64 * 100.0 / tot_local as f64) * 100.0).round() / 100.0
    } else {
        0.0
    };
    let built_at = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);

    let mut meta = Map::new();
    meta.insert("built_at".to_string(), Value::from(built_at));
    meta.insert(
        "external_event_count".to_string(),
        Value::from(external_events.len()),
    );
    meta.insert("matched_ext".to_string(), Value::from(matched_local.len()));
    meta.insert("total_local_ext".to_string(), Value::from(tot_local));
    meta.insert("coverage_pct".to_string(), Value::from(cov_pct));
    meta.insert(
        "total_local_wem".to_string(),
        Value::from(local_wem_ids.len()),
    );

    AudioMap {
        paths: canonical_paths,
        ext_keys,
        wem_keys,
        languages: WWISE_LANGUAGES.iter().map(|s| (*s).to_string()).collect(),
        meta,
        source_format: "native_ozam".to_string(),
    }
}

/// Extract `(asset_name, bytes)` pairs for any `VoiceData` TextAsset inside an encrypted `.blk`.
pub fn extract_voicedata_from_blk(blk_path: &Path) -> Result<Vec<(String, Vec<u8>)>> {
    let raw = fs::read(blk_path)?;
    let bundles = parse_blk_bundles(&raw)?;
    let mut found = Vec::new();
    for bundle in &bundles {
        for entry in &bundle.files {
            if entry.path.ends_with(".resS") || entry.path.ends_with(".resource") {
                continue;
            }
            let Ok(sf) = SerializedFile::parse(&entry.data) else {
                continue;
            };
            for ta in sf.extract_text_assets(&entry.data) {
                let name_hit = ta.name.to_ascii_lowercase().contains("voicedata");
                let body_hit = ta.data.windows(10).any(|w| w == b"voidBlocks");
                if name_hit || body_hit {
                    found.push((ta.name, ta.data));
                }
            }
        }
    }
    Ok(found)
}

fn find_blk_by_name(dir: &Path, target_name: &str) -> Option<PathBuf> {
    let direct = dir.join(target_name);
    if direct.is_file() {
        return Some(direct);
    }
    let Ok(rd) = fs::read_dir(dir) else {
        return None;
    };
    let mut subdirs = Vec::new();
    for ent in rd.flatten() {
        let p = ent.path();
        if p.is_dir() {
            subdirs.push(p);
        } else if p.file_name().and_then(|s| s.to_str()) == Some(target_name) {
            return Some(p);
        }
    }
    subdirs.sort();
    for sub in subdirs {
        if let Some(hit) = find_blk_by_name(&sub, target_name) {
            return Some(hit);
        }
    }
    None
}

/// Locate known `VoiceData` `.blk` containers under `files_root/Blocks`.
pub fn find_voicedata_blks(files_root: &Path) -> Vec<PathBuf> {
    let blocks_dir = files_root.join("Blocks");
    if !blocks_dir.is_dir() {
        return Vec::new();
    }
    let mut out = Vec::new();
    let mut seen = HashSet::new();
    for name in KNOWN_VOICEDATA_BLKS {
        if let Some(p) = find_blk_by_name(&blocks_dir, name) {
            if let Ok(canon) = fs::canonicalize(&p) {
                if seen.insert(canon) {
                    out.push(p);
                }
            } else if seen.insert(p.clone()) {
                out.push(p);
            }
        }
    }
    out
}

/// Build an `AudioMap` end-to-end purely from a ZZZ install root (no external tools required).
pub fn build_audio_map_from_game_root(game_root: &Path) -> Result<AudioMap> {
    let files_root = resolve_files_root(game_root);
    let blk_paths = find_voicedata_blks(&files_root);
    if blk_paths.is_empty() {
        return Err(OzError::InvalidFormat(format!(
            "No known VoiceData .blk files ({KNOWN_VOICEDATA_BLKS:?}) found under {}",
            files_root.display()
        )));
    }

    let mut blobs: Vec<(String, Vec<u8>)> = blk_paths
        .par_iter()
        .filter_map(|p| {
            let bname = p
                .file_name()
                .and_then(|s| s.to_str())
                .unwrap_or("")
                .to_string();
            extract_voicedata_from_blk(p).ok().map(|items| {
                items
                    .into_iter()
                    .map(|(_aname, data)| (bname.clone(), data))
                    .collect::<Vec<_>>()
            })
        })
        .flatten()
        .collect();

    blobs.sort_by_key(|b| std::cmp::Reverse(b.1.len()));
    let used_blks: Vec<String> = blobs
        .iter()
        .map(|(b, _)| b.clone())
        .filter(|b| !b.is_empty())
        .collect::<HashSet<_>>()
        .into_iter()
        .collect();

    let mut all_entries = Vec::new();
    let mut all_events = Vec::new();
    for (_bname, raw) in &blobs {
        let vd = parse_voicedata_text(raw);
        all_entries.extend(vd.entries);
        all_events.extend(vd.all_external_events);
    }

    let scan = scan_audio_pcks(game_root);
    let ev_map = harvest_event_names(&files_root, &all_events);
    let mut amap = build_audio_map_from_records(
        &all_entries,
        &all_events,
        &scan.ext_hashes,
        &scan.wem_ids,
        &scan.soundbank_pcks,
        Some(&ev_map),
    );
    amap.meta
        .insert("voicedata_blks".to_string(), Value::from(used_blks));
    Ok(amap)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parse_voicedata_handles_unity_prefix_and_comments() {
        let raw = br#"\x09\x00\x00\x00VoiceData\x00{
  "allExternalEvents": [
    "Play_VO_Test",
  ],
  "allPrefixes": [
    "Story/Main",
  ],
  "voidBlocks": [
    // Story/Main/Chapter01/
    123456, // Line_01_Hero
    789012 // Line_02_Villain
  ],
  "specificPckList": [
    "10111.pck"
  ]
}"#;
        let vd = parse_voicedata_text(raw);
        assert_eq!(vd.all_external_events, vec!["Play_VO_Test"]);
        assert_eq!(vd.all_prefixes, vec!["Story/Main"]);
        assert_eq!(
            vd.entries,
            vec![
                (
                    "Story/Main/Chapter01".to_string(),
                    "Line_01_Hero".to_string(),
                    123_456
                ),
                (
                    "Story/Main/Chapter01".to_string(),
                    "Line_02_Villain".to_string(),
                    789_012
                ),
            ]
        );
        assert_eq!(vd.specific_pcks, vec!["10111.pck"]);
    }

    #[test]
    fn parse_bnk_hirc_and_resolve_event_wem() {
        let ev_id = wwise_fnv1_32("Play_VO_Test");
        let act_id = 1001u32;
        let cont_id = 2001u32;
        let snd_id = 3001u32;
        let wem_id = 445566u32;

        // Sound (ht=2) with NodeBaseParams starting at offset 18 (parent_id at 25..29)
        let mut snd_body = vec![0u8; 29];
        snd_body[0..4].copy_from_slice(&snd_id.to_le_bytes());
        snd_body[9..13].copy_from_slice(&wem_id.to_le_bytes());
        snd_body[25..29].copy_from_slice(&cont_id.to_le_bytes());

        // Container (ht=5): oid + NodeBaseParams starting at offset 4 -> parent = 0 (at 11..15)
        let mut cont_body = vec![0u8; 15];
        cont_body[0..4].copy_from_slice(&cont_id.to_le_bytes());

        // Action (ht=3): oid(4) + actType(2) + targetId(4)
        let mut act_body = vec![0u8; 10];
        act_body[0..4].copy_from_slice(&act_id.to_le_bytes());
        act_body[6..10].copy_from_slice(&cont_id.to_le_bytes());

        // Event (ht=4): oid(4) + count(1) + action_ids
        let mut ev_body = Vec::new();
        ev_body.extend_from_slice(&ev_id.to_le_bytes());
        ev_body.push(1);
        ev_body.extend_from_slice(&act_id.to_le_bytes());

        let mut hirc_payload = Vec::new();
        hirc_payload.extend_from_slice(&4u32.to_le_bytes());
        for (ht, body) in [
            (2u8, snd_body),
            (5u8, cont_body),
            (3u8, act_body),
            (4u8, ev_body),
        ] {
            hirc_payload.push(ht);
            hirc_payload.extend_from_slice(&(body.len() as u32).to_le_bytes());
            hirc_payload.extend_from_slice(&body);
        }

        let mut bnk = Vec::new();
        bnk.extend_from_slice(b"HIRC");
        bnk.extend_from_slice(&(hirc_payload.len() as u32).to_le_bytes());
        bnk.extend_from_slice(&hirc_payload);

        let parsed = parse_bnk_hirc(&bnk);
        let ev_wems = resolve_hirc_event_wems(&parsed, None);
        assert!(ev_wems.get(&ev_id).unwrap().contains(&wem_id));
    }

    #[test]
    fn pass1_pass2_and_ozam_roundtrip() {
        let canonical_hash = wwise_fnv1_64("english(en)/ex/story/ch1/line_01.wem");
        let legacy_hash = wwise_fnv1_64("japanese(jp)/ex/story/vo_belle/line_02.wem");

        let mut local_ext = FastU64Set::default();
        local_ext.insert(canonical_hash);
        local_ext.insert(legacy_hash);

        let entries = vec![
            ("Story/Ch1".to_string(), "Line_01".to_string(), 1),
            ("Story/Ch2".to_string(), "Line_02".to_string(), 2),
        ];

        let mut amap =
            build_audio_map_from_records(&entries, &[], &local_ext, &HashSet::new(), &[], None);
        amap.wem_keys
            .insert("999".to_string(), "Events\\Play_VO_Test\\999".to_string());

        assert_eq!(
            amap.get_key(&format!("{canonical_hash:016x}")),
            Some(("Ex\\Story\\Ch1\\Line_01", "English(EN)"))
        );
        assert_eq!(
            amap.get_key(&format!("{legacy_hash:016x}")),
            Some(("Ex\\Story\\VO_Belle\\Line_02", "Japanese(JP)"))
        );
        assert_eq!(amap.get_key("999"), Some(("Events\\Play_VO_Test\\999", "")));

        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let tmp_path = std::env::temp_dir().join(format!("oz_test_{nanos}.ozam"));
        amap.save_ozam(&tmp_path).unwrap();
        let reloaded = load_ozam(&tmp_path).unwrap();
        let _ = fs::remove_file(&tmp_path);

        assert_eq!(reloaded.paths, amap.paths);
        assert_eq!(reloaded.ext_keys.len(), amap.ext_keys.len());
        assert_eq!(reloaded.wem_keys, amap.wem_keys);
        assert_eq!(
            reloaded.get_key(&format!("{legacy_hash:016x}")),
            Some(("Ex\\Story\\VO_Belle\\Line_02", "Japanese(JP)"))
        );
    }
}
