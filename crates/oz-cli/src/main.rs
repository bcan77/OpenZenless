//! Native zero-runtime-dependency Phase 2c CLI for OpenZenless (`openzenless-rs`).

use std::collections::{BTreeMap, HashMap, HashSet};
use std::env;
use std::fs::{self, File};
use std::io::{BufReader, Read};
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::time::Instant;

use oz_core::anim::{build_workspace_tos, export_anim_yaml, UnityAnimationClip};
use oz_core::audio_map::{
    build_audio_map_from_game_root, build_audio_map_from_records, harvest_event_names, load_ozam,
    parse_voicedata_text, scan_audio_pcks, AudioMap,
};
use oz_core::containers::{
    detect_magic, extract_pck_entries, format_hex_dump, human_size, parse_akpk, parse_bnk,
    AkpkEntryKind,
};
use oz_core::hash::FastU64Set;
use oz_core::indexer::scan_blocks_dir;
use oz_core::mesh::{export_mesh_glb, export_mesh_obj, export_scene_glb, UnityMesh};
use oz_core::mhy::parse_blk_bundles;
use oz_core::res_dat::NapResDat;
use oz_core::sophon::decode_sophon_manifest;
use oz_core::textmap::parse_zzz_flatbuffer_textmap;
use oz_core::texture::{
    crop_sprite_rgba, decode_texture_rgba, texture_format_name, write_png_rgba, UnitySprite,
    UnityTexture2D,
};
use oz_core::unity::{
    class_id_from_name, class_id_name, SerializedFile, UnityAssetBundle, UnityMaterial,
    UnityWorkspace,
};
use oz_core::{resolve_files_root, OzError, Result};
use serde_json::json;

const VERSION: &str = env!("CARGO_PKG_VERSION");

fn print_help() {
    println!(
        "\
openzenless-rs {VERSION} (Phase 2c — native Unity engine & HoYo ACL v2 animation core)

USAGE:
    openzenless-rs <COMMAND> [OPTIONS]

COMMANDS:
    inspect <file> [--hex <bytes>]
        Detect container magic, size, container summary, and optional hex dump.
    blk-list <file.blk> [--objects] [--limit <N>]
        Decrypt mhy0/mhy1 .blk bundles and list CAB entries (and Unity objects with --objects).
    blk-unpack <file.blk> --out <dir> [--text-assets-only]
        Decrypt and unpack raw CAB files or TextAssets from a .blk file.
    export <blk_or_dir>... --out <dir> [--types Texture2D,Mesh,Sprite,Material,TextAsset,AnimationClip] [--filter <substr>] [--format glb|obj] [--scene]
        Native pure-Rust Unity asset & .glb exporter (no Wine / .NET / AnimeStudio.CLI).
    scan-blks <blocks_dir> [--out <map.json>] [--types <csv>] [--filter <substr>] [--limit <N>]
        Parallel Rayon scan across all .blk files in a ZZZ Blocks/ directory.
    pck-list <file.pck> [--map <ozam>] [--limit <N>]
        List AKPK entry counts and sample/all entries (with optional .ozam path mapping).
    pck-extract <file.pck> --out <dir> [--map <ozam>] [--ext-only]
        Extract .bnk/.wem payloads from a Wwise .pck organized by .ozam paths.
    audio-map stats --map <ozam> [--root <game_root>]
        Inspect an .ozam map and optionally measure live .pck EXT coverage.
    audio-map lookup --map <ozam> <key...>
        Resolve one or more 16-hex EXT hashes or 32-bit WEM IDs.
    audio-map build --out <ozam> [--root <game_root>] [--voicedata <file_or_dir>...]
        Build an .ozam map directly from a ZZZ install (--root) or extracted VoiceData files.
    res-dat <file.dat> [--resolve-path <u64>]... [--resolve-bundle <u64>]... [--no-deps]
        Parse ZZZ Res.dat (v3.3 44B / v3.4+ 36B) and resolve .blk dependency closures.
    textmap <file.bin> [--search <query>] [--limit <N>]
        Decode a ZZZ FlatBuffer localization TextMap TextAsset.
    sophon <manifest.pb> [--filter <substr>] [--limit <N>]
        Decode a raw Sophon protobuf manifest and summarize assets/chunks/bytes.
    --version, -V
        Print version information.
    --help, -h
        Print this help text."
    );
}

fn require_arg<'a>(args: &'a [String], i: &mut usize, flag: &str) -> Result<&'a str> {
    *i += 1;
    args.get(*i)
        .map(String::as_str)
        .ok_or_else(|| OzError::InvalidFormat(format!("Missing value after {flag}")))
}

fn parse_u64_id(s: &str) -> Result<u64> {
    let trimmed = s.trim();
    if let Some(hex) = trimmed
        .strip_prefix("0x")
        .or_else(|| trimmed.strip_prefix("0X"))
    {
        u64::from_str_radix(hex, 16)
            .map_err(|e| OzError::InvalidFormat(format!("Invalid hex u64 '{s}': {e}")))
    } else {
        trimmed
            .parse::<u64>()
            .map_err(|e| OzError::InvalidFormat(format!("Invalid u64 '{s}': {e}")))
    }
}

fn cmd_inspect(args: &[String]) -> Result<()> {
    let mut file: Option<PathBuf> = None;
    let mut hex_bytes: usize = 0;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--hex" => {
                hex_bytes = require_arg(args, &mut i, "--hex")?
                    .parse::<usize>()
                    .map_err(|e| OzError::InvalidFormat(format!("Invalid --hex count: {e}")))?;
            }
            s if s.starts_with('-') => {
                return Err(OzError::InvalidFormat(format!("Unknown option: {s}")));
            }
            pos => {
                if file.is_some() {
                    return Err(OzError::InvalidFormat(format!(
                        "Unexpected argument: {pos}"
                    )));
                }
                file = Some(PathBuf::from(pos));
            }
        }
        i += 1;
    }

    let path = file.ok_or_else(|| OzError::InvalidFormat("inspect requires <file>".into()))?;
    let meta = fs::metadata(&path)?;
    let (magic, head) = detect_magic(&path);
    println!("File: {}", path.display());
    println!("Size: {} bytes ({})", meta.len(), human_size(meta.len()));
    println!("Type: {magic}");

    if head.starts_with(b"AKPK") {
        let ak = parse_akpk(&path)?;
        let n_bnk = ak
            .entries
            .iter()
            .filter(|e| e.kind == AkpkEntryKind::Bnk)
            .count();
        let n_wem = ak
            .entries
            .iter()
            .filter(|e| e.kind == AkpkEntryKind::Wem)
            .count();
        let n_ext = ak
            .entries
            .iter()
            .filter(|e| e.kind == AkpkEntryKind::Ext)
            .count();
        println!(
            "AKPK: version={} header={}B entries={} (BNK={}, WEM={}, EXT={})",
            ak.version,
            ak.header_size,
            ak.entries.len(),
            n_bnk,
            n_wem,
            n_ext
        );
    } else if head.starts_with(b"BKHD") {
        let raw = fs::read(&path)?;
        let bnk = parse_bnk(&raw)?;
        println!(
            "BNK: version={} bank_id={} chunks={:?} wems={}",
            bnk.version,
            bnk.bank_id,
            bnk.chunks,
            bnk.entries.len()
        );
    } else if head.starts_with(oz_core::audio_map::OZAM_MAGIC) {
        let amap = load_ozam(&path)?;
        println!(
            "OZAM: paths={} ext_keys={} wem_keys={} languages={:?}",
            amap.paths.len(),
            amap.ext_keys.len(),
            amap.wem_keys.len(),
            amap.languages
        );
    }

    if hex_bytes > 0 {
        let mut fh = BufReader::new(File::open(&path)?);
        let mut buf = vec![0u8; hex_bytes];
        let n = fh.read(&mut buf)?;
        buf.truncate(n);
        println!("\n{}", format_hex_dump(&buf, 0));
    }
    Ok(())
}

fn cmd_pck_list(args: &[String]) -> Result<()> {
    let mut file: Option<PathBuf> = None;
    let mut map_path: Option<PathBuf> = None;
    let mut limit: usize = 25;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--map" => map_path = Some(PathBuf::from(require_arg(args, &mut i, "--map")?)),
            "--limit" => {
                limit = require_arg(args, &mut i, "--limit")?
                    .parse::<usize>()
                    .map_err(|e| OzError::InvalidFormat(format!("Invalid --limit: {e}")))?;
            }
            s if s.starts_with('-') => {
                return Err(OzError::InvalidFormat(format!("Unknown option: {s}")));
            }
            pos => {
                if file.is_some() {
                    return Err(OzError::InvalidFormat(format!(
                        "Unexpected argument: {pos}"
                    )));
                }
                file = Some(PathBuf::from(pos));
            }
        }
        i += 1;
    }

    let pck_path =
        file.ok_or_else(|| OzError::InvalidFormat("pck-list requires <file.pck>".into()))?;
    let amap = match &map_path {
        Some(mp) => Some(load_ozam(mp)?),
        None => None,
    };

    let t0 = Instant::now();
    let ak = parse_akpk(&pck_path)?;
    let dt_ms = t0.elapsed().as_secs_f64() * 1000.0;

    let mut n_bnk = 0usize;
    let mut n_wem = 0usize;
    let mut n_ext = 0usize;
    for e in &ak.entries {
        match e.kind {
            AkpkEntryKind::Bnk => n_bnk += 1,
            AkpkEntryKind::Wem => n_wem += 1,
            AkpkEntryKind::Ext => n_ext += 1,
        }
    }
    println!(
        "PCK {}: entries={} (BNK={}, WEM={}, EXT={}) parsed in {dt_ms:.2} ms",
        pck_path.display(),
        ak.entries.len(),
        n_bnk,
        n_wem,
        n_ext
    );

    let show = if limit == 0 {
        ak.entries.len()
    } else {
        limit.min(ak.entries.len())
    };
    for e in &ak.entries[..show] {
        let mapped = amap.as_ref().and_then(|m| {
            let k = if e.kind == AkpkEntryKind::Ext {
                format!("{:016x}", e.id)
            } else {
                e.id.to_string()
            };
            m.get_key(&k)
        });
        match mapped {
            Some((rel, lang)) if !lang.is_empty() => println!(
                "  [{}] {} ({}, off=0x{:x}) -> {}/{}",
                e.kind.as_type_str(),
                e.name,
                human_size(u64::from(e.size)),
                e.offset,
                lang,
                rel
            ),
            Some((rel, _)) => println!(
                "  [{}] {} ({}, off=0x{:x}) -> {}",
                e.kind.as_type_str(),
                e.name,
                human_size(u64::from(e.size)),
                e.offset,
                rel
            ),
            None => println!(
                "  [{}] {} ({}, off=0x{:x})",
                e.kind.as_type_str(),
                e.name,
                human_size(u64::from(e.size)),
                e.offset
            ),
        }
    }
    Ok(())
}

fn cmd_pck_extract(args: &[String]) -> Result<()> {
    let mut file: Option<PathBuf> = None;
    let mut out_dir: Option<PathBuf> = None;
    let mut map_path: Option<PathBuf> = None;
    let mut ext_only = false;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--out" => out_dir = Some(PathBuf::from(require_arg(args, &mut i, "--out")?)),
            "--map" => map_path = Some(PathBuf::from(require_arg(args, &mut i, "--map")?)),
            "--ext-only" => ext_only = true,
            s if s.starts_with('-') => {
                return Err(OzError::InvalidFormat(format!("Unknown option: {s}")));
            }
            pos => {
                if file.is_some() {
                    return Err(OzError::InvalidFormat(format!(
                        "Unexpected argument: {pos}"
                    )));
                }
                file = Some(PathBuf::from(pos));
            }
        }
        i += 1;
    }

    let pck_path =
        file.ok_or_else(|| OzError::InvalidFormat("pck-extract requires <file.pck>".into()))?;
    let out =
        out_dir.ok_or_else(|| OzError::InvalidFormat("pck-extract requires --out <dir>".into()))?;
    let amap: Option<AudioMap> = match &map_path {
        Some(mp) => Some(load_ozam(mp)?),
        None => None,
    };

    let t0 = Instant::now();
    let stats = extract_pck_entries(&pck_path, &out, amap.as_ref(), ext_only)?;
    let dt_ms = t0.elapsed().as_secs_f64() * 1000.0;
    println!(
        "Extracted {} files ({} mapped, {} unmapped, {}) to {} in {dt_ms:.2} ms",
        stats.extracted,
        stats.mapped,
        stats.unmapped,
        human_size(stats.bytes_written),
        out.display()
    );
    Ok(())
}

fn collect_voicedata_files(path: &Path, out: &mut Vec<PathBuf>) {
    if path.is_file() {
        out.push(path.to_path_buf());
        return;
    }
    if let Ok(rd) = fs::read_dir(path) {
        let mut entries: Vec<PathBuf> = rd.filter_map(|e| e.ok().map(|d| d.path())).collect();
        entries.sort();
        for p in entries {
            if p.is_dir() {
                collect_voicedata_files(&p, out);
            } else {
                out.push(p);
            }
        }
    }
}

fn cmd_audio_map(args: &[String]) -> Result<()> {
    let Some(sub) = args.first().map(String::as_str) else {
        return Err(OzError::InvalidFormat(
            "audio-map requires subcommand: stats | lookup | build".into(),
        ));
    };
    let rest = &args[1..];

    match sub {
        "stats" => {
            let mut map_path: Option<PathBuf> = None;
            let mut root_path: Option<PathBuf> = None;
            let mut i = 0;
            while i < rest.len() {
                match rest[i].as_str() {
                    "--map" => map_path = Some(PathBuf::from(require_arg(rest, &mut i, "--map")?)),
                    "--root" => {
                        root_path = Some(PathBuf::from(require_arg(rest, &mut i, "--root")?))
                    }
                    other => {
                        return Err(OzError::InvalidFormat(format!(
                            "Unknown option for audio-map stats: {other}"
                        )));
                    }
                }
                i += 1;
            }
            let mp = map_path.ok_or_else(|| {
                OzError::InvalidFormat("audio-map stats requires --map <ozam>".into())
            })?;
            let t0 = Instant::now();
            let amap = load_ozam(&mp)?;
            let load_ms = t0.elapsed().as_secs_f64() * 1000.0;
            println!(
                "OZAM {}: paths={} ext_keys={} wem_keys={} (loaded in {load_ms:.2} ms)",
                mp.display(),
                amap.paths.len(),
                amap.ext_keys.len(),
                amap.wem_keys.len()
            );

            if let Some(root) = root_path {
                let t1 = Instant::now();
                let scan = scan_audio_pcks(&root);
                let scan_ms = t1.elapsed().as_secs_f64() * 1000.0;
                let matched_ext = scan
                    .ext_hashes
                    .iter()
                    .filter(|h| amap.ext_keys.contains_key(h))
                    .count();
                let matched_wem = scan
                    .wem_ids
                    .iter()
                    .filter(|w| amap.wem_keys.contains_key(&w.to_string()))
                    .count();
                let pct = if !scan.ext_hashes.is_empty() {
                    matched_ext as f64 * 100.0 / scan.ext_hashes.len() as f64
                } else {
                    0.0
                };
                println!(
                    "PCK scan ({} .pck files in {scan_ms:.2} ms): scan_ext={} matched={} ({pct:.2}%) | scan_wem={} wem_mapped={} | sb_pcks={}",
                    scan.pck_count,
                    scan.ext_hashes.len(),
                    matched_ext,
                    scan.wem_ids.len(),
                    matched_wem,
                    scan.soundbank_pcks.len()
                );
            }
            Ok(())
        }
        "lookup" => {
            let mut map_path: Option<PathBuf> = None;
            let mut keys: Vec<String> = Vec::new();
            let mut i = 0;
            while i < rest.len() {
                match rest[i].as_str() {
                    "--map" => map_path = Some(PathBuf::from(require_arg(rest, &mut i, "--map")?)),
                    s if s.starts_with('-') => {
                        return Err(OzError::InvalidFormat(format!("Unknown option: {s}")));
                    }
                    pos => keys.push(pos.to_string()),
                }
                i += 1;
            }
            let mp = map_path.ok_or_else(|| {
                OzError::InvalidFormat("audio-map lookup requires --map <ozam>".into())
            })?;
            if keys.is_empty() {
                return Err(OzError::InvalidFormat(
                    "audio-map lookup requires at least one key".into(),
                ));
            }
            let amap = load_ozam(&mp)?;
            for k in &keys {
                match amap.get_key(k) {
                    Some((rel, lang)) => println!("{k} -> [{lang}] {rel}"),
                    None => println!("{k} -> (not found)"),
                }
            }
            Ok(())
        }
        "build" => {
            let mut sources: Vec<PathBuf> = Vec::new();
            let mut out_path: Option<PathBuf> = None;
            let mut root_path: Option<PathBuf> = None;
            let mut i = 0;
            while i < rest.len() {
                match rest[i].as_str() {
                    "--voicedata" => {
                        sources.push(PathBuf::from(require_arg(rest, &mut i, "--voicedata")?))
                    }
                    "--out" => out_path = Some(PathBuf::from(require_arg(rest, &mut i, "--out")?)),
                    "--root" => {
                        root_path = Some(PathBuf::from(require_arg(rest, &mut i, "--root")?))
                    }
                    other => {
                        return Err(OzError::InvalidFormat(format!(
                            "Unknown option for audio-map build: {other}"
                        )));
                    }
                }
                i += 1;
            }
            if sources.is_empty() && root_path.is_none() {
                return Err(OzError::InvalidFormat(
                    "audio-map build requires --root <game_root> or --voicedata <file_or_dir>"
                        .into(),
                ));
            }
            let out = out_path.ok_or_else(|| {
                OzError::InvalidFormat("audio-map build requires --out <ozam>".into())
            })?;

            let t0 = Instant::now();
            let amap = if sources.is_empty() {
                let root = root_path.as_ref().unwrap();
                build_audio_map_from_game_root(root)?
            } else {
                let mut files = Vec::new();
                for s in &sources {
                    collect_voicedata_files(s, &mut files);
                }
                let mut all_entries = Vec::new();
                let mut all_events = Vec::new();
                for f in &files {
                    let raw = fs::read(f)?;
                    let vd = parse_voicedata_text(&raw);
                    all_entries.extend(vd.entries);
                    all_events.extend(vd.all_external_events);
                }

                let (local_ext, local_wem, sb_pcks, ev_map) = if let Some(root) = &root_path {
                    let scan = scan_audio_pcks(root);
                    let ev = harvest_event_names(&resolve_files_root(root), &all_events);
                    (scan.ext_hashes, scan.wem_ids, scan.soundbank_pcks, Some(ev))
                } else {
                    (FastU64Set::default(), HashSet::new(), Vec::new(), None)
                };

                build_audio_map_from_records(
                    &all_entries,
                    &all_events,
                    &local_ext,
                    &local_wem,
                    &sb_pcks,
                    ev_map.as_ref(),
                )
            };
            amap.save_ozam(&out)?;
            let dt_ms = t0.elapsed().as_secs_f64() * 1000.0;
            println!(
                "Built {} in {dt_ms:.2} ms: paths={} ext_keys={} wem_keys={} meta={}",
                out.display(),
                amap.paths.len(),
                amap.ext_keys.len(),
                amap.wem_keys.len(),
                serde_json::Value::Object(amap.meta)
            );
            Ok(())
        }
        other => Err(OzError::InvalidFormat(format!(
            "Unknown audio-map subcommand: {other}"
        ))),
    }
}

fn cmd_res_dat(args: &[String]) -> Result<()> {
    let mut file: Option<PathBuf> = None;
    let mut resolve_paths: Vec<u64> = Vec::new();
    let mut resolve_bundles: Vec<u64> = Vec::new();
    let mut include_deps = true;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--resolve-path" => {
                resolve_paths.push(parse_u64_id(require_arg(args, &mut i, "--resolve-path")?)?)
            }
            "--resolve-bundle" => resolve_bundles.push(parse_u64_id(require_arg(
                args,
                &mut i,
                "--resolve-bundle",
            )?)?),
            "--no-deps" => include_deps = false,
            s if s.starts_with('-') => {
                return Err(OzError::InvalidFormat(format!("Unknown option: {s}")));
            }
            pos => {
                if file.is_some() {
                    return Err(OzError::InvalidFormat(format!(
                        "Unexpected argument: {pos}"
                    )));
                }
                file = Some(PathBuf::from(pos));
            }
        }
        i += 1;
    }

    let path = file.ok_or_else(|| OzError::InvalidFormat("res-dat requires <file.dat>".into()))?;
    let raw = fs::read(&path)?;
    let t0 = Instant::now();
    let res = NapResDat::parse(&raw)?;
    let parse_ms = t0.elapsed().as_secs_f64() * 1000.0;
    println!(
        "Res.dat {}: stride={} assets={} bundles={} blocks={} children={} (parsed in {parse_ms:.2} ms)",
        path.display(),
        res.bundle_stride,
        res.n_assets,
        res.n_bundles,
        res.n_blocks,
        res.n_children
    );

    if !resolve_paths.is_empty() || !resolve_bundles.is_empty() {
        let t1 = Instant::now();
        let blks = res.resolve_blks(&resolve_paths, &resolve_bundles, include_deps);
        let res_ms = t1.elapsed().as_secs_f64() * 1000.0;
        println!(
            "Resolved {} .blk file(s) (include_deps={include_deps}) in {res_ms:.3} ms:",
            blks.len()
        );
        for b in blks {
            println!("  {b}");
        }
    }
    Ok(())
}

fn cmd_textmap(args: &[String]) -> Result<()> {
    let mut file: Option<PathBuf> = None;
    let mut search: Option<String> = None;
    let mut limit: usize = 25;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--search" => {
                search = Some(require_arg(args, &mut i, "--search")?.to_ascii_lowercase())
            }
            "--limit" => {
                limit = require_arg(args, &mut i, "--limit")?
                    .parse::<usize>()
                    .map_err(|e| OzError::InvalidFormat(format!("Invalid --limit: {e}")))?;
            }
            s if s.starts_with('-') => {
                return Err(OzError::InvalidFormat(format!("Unknown option: {s}")));
            }
            pos => {
                if file.is_some() {
                    return Err(OzError::InvalidFormat(format!(
                        "Unexpected argument: {pos}"
                    )));
                }
                file = Some(PathBuf::from(pos));
            }
        }
        i += 1;
    }

    let path = file.ok_or_else(|| OzError::InvalidFormat("textmap requires <file.bin>".into()))?;
    let raw = fs::read(&path)?;
    let t0 = Instant::now();
    let entries = parse_zzz_flatbuffer_textmap(&raw, 0);
    let dt_ms = t0.elapsed().as_secs_f64() * 1000.0;

    let mut map: HashMap<&str, &str> = HashMap::with_capacity(entries.len());
    for (k, v) in &entries {
        map.insert(k.as_str(), v.as_str());
    }
    println!(
        "TextMap {}: {} rows ({} unique keys) decoded in {dt_ms:.2} ms",
        path.display(),
        entries.len(),
        map.len()
    );

    let mut printed = 0usize;
    for (k, v) in &entries {
        if let Some(q) = &search {
            if !k.to_ascii_lowercase().contains(q) && !v.to_ascii_lowercase().contains(q) {
                continue;
            }
        }
        println!("  {k} = {v}");
        printed += 1;
        if limit > 0 && printed >= limit {
            break;
        }
    }
    Ok(())
}

fn cmd_sophon(args: &[String]) -> Result<()> {
    let mut file: Option<PathBuf> = None;
    let mut filter: Option<String> = None;
    let mut limit: usize = 20;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--filter" => {
                filter = Some(require_arg(args, &mut i, "--filter")?.to_ascii_lowercase())
            }
            "--limit" => {
                limit = require_arg(args, &mut i, "--limit")?
                    .parse::<usize>()
                    .map_err(|e| OzError::InvalidFormat(format!("Invalid --limit: {e}")))?;
            }
            s if s.starts_with('-') => {
                return Err(OzError::InvalidFormat(format!("Unknown option: {s}")));
            }
            pos => {
                if file.is_some() {
                    return Err(OzError::InvalidFormat(format!(
                        "Unexpected argument: {pos}"
                    )));
                }
                file = Some(PathBuf::from(pos));
            }
        }
        i += 1;
    }

    let path =
        file.ok_or_else(|| OzError::InvalidFormat("sophon requires <manifest.pb>".into()))?;
    let raw = fs::read(&path)?;
    let t0 = Instant::now();
    let assets = decode_sophon_manifest(&raw)?;
    let dt_ms = t0.elapsed().as_secs_f64() * 1000.0;

    let n_chunks: usize = assets.iter().map(|a| a.chunks.len()).sum();
    let total_bytes: u64 = assets.iter().map(|a| a.size).sum();
    println!(
        "Sophon {}: assets={} chunks={} total_bytes={} ({}) decoded in {dt_ms:.2} ms",
        path.display(),
        assets.len(),
        n_chunks,
        total_bytes,
        human_size(total_bytes)
    );

    let mut printed = 0usize;
    for a in &assets {
        if let Some(q) = &filter {
            if !a.name.to_ascii_lowercase().contains(q) {
                continue;
            }
        }
        println!(
            "  {} ({}, {} chunks)",
            a.name,
            human_size(a.size),
            a.chunks.len()
        );
        printed += 1;
        if limit > 0 && printed >= limit {
            break;
        }
    }
    Ok(())
}

fn sanitize_blk_rel(rel: &str) -> PathBuf {
    let mut out = PathBuf::new();
    for comp in Path::new(&rel.replace('\\', "/")).components() {
        if let std::path::Component::Normal(seg) = comp {
            out.push(seg);
        }
    }
    out
}

fn cmd_blk_list(args: &[String]) -> Result<()> {
    let mut file: Option<PathBuf> = None;
    let mut show_objects = false;
    let mut limit: usize = 25;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--objects" => show_objects = true,
            "--limit" => {
                limit = require_arg(args, &mut i, "--limit")?
                    .parse::<usize>()
                    .map_err(|e| OzError::InvalidFormat(format!("Invalid --limit: {e}")))?;
            }
            s if s.starts_with('-') => {
                return Err(OzError::InvalidFormat(format!("Unknown option: {s}")));
            }
            pos => {
                if file.is_some() {
                    return Err(OzError::InvalidFormat(format!(
                        "Unexpected argument: {pos}"
                    )));
                }
                file = Some(PathBuf::from(pos));
            }
        }
        i += 1;
    }

    let path = file.ok_or_else(|| OzError::InvalidFormat("blk-list requires <file.blk>".into()))?;
    let raw = fs::read(&path)?;
    let t0 = Instant::now();
    let bundles = parse_blk_bundles(&raw)?;
    let dt_ms = t0.elapsed().as_secs_f64() * 1000.0;
    let total_entries: usize = bundles.iter().map(|b| b.files.len()).sum();
    println!(
        "BLK {}: {} bundle(s), {} CAB/resource file(s) decrypted in {dt_ms:.2} ms",
        path.display(),
        bundles.len(),
        total_entries
    );

    for (bi, b) in bundles.iter().enumerate() {
        println!(
            "  Bundle #{bi} [{} @ 0x{:x}, codec={}]: {} file(s)",
            b.signature,
            b.offset,
            if b.is_oodle { "Oodle" } else { "LZ4" },
            b.files.len()
        );
        for f in &b.files {
            println!("    - {} ({})", f.path, human_size(f.data.len() as u64));
            if show_objects && !f.path.ends_with(".resS") && !f.path.ends_with(".resource") {
                match SerializedFile::parse(&f.data) {
                    Ok(sf) => {
                        println!(
                            "      SerializedFile v{} ({}, {} objects, {} externals)",
                            sf.version,
                            sf.unity_version.replace('\n', " "),
                            sf.objects.len(),
                            sf.externals.len()
                        );
                        let n_show = if limit == 0 {
                            sf.objects.len()
                        } else {
                            limit.min(sf.objects.len())
                        };
                        for obj in &sf.objects[..n_show] {
                            let cname = class_id_name(obj.class_id);
                            let oname = sf.read_object_name(&f.data, obj);
                            match oname {
                                Some(nm) => println!(
                                    "        [{cname} #{}] {} ({})",
                                    obj.path_id,
                                    nm,
                                    human_size(u64::from(obj.byte_size))
                                ),
                                None => println!(
                                    "        [{cname} #{}] ({})",
                                    obj.path_id,
                                    human_size(u64::from(obj.byte_size))
                                ),
                            }
                        }
                    }
                    Err(e) => println!("      (SerializedFile skipped: {e})"),
                }
            }
        }
    }
    Ok(())
}

fn cmd_blk_unpack(args: &[String]) -> Result<()> {
    let mut file: Option<PathBuf> = None;
    let mut out_dir: Option<PathBuf> = None;
    let mut text_only = false;
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--out" => out_dir = Some(PathBuf::from(require_arg(args, &mut i, "--out")?)),
            "--text-assets-only" => text_only = true,
            s if s.starts_with('-') => {
                return Err(OzError::InvalidFormat(format!("Unknown option: {s}")));
            }
            pos => {
                if file.is_some() {
                    return Err(OzError::InvalidFormat(format!(
                        "Unexpected argument: {pos}"
                    )));
                }
                file = Some(PathBuf::from(pos));
            }
        }
        i += 1;
    }

    let path =
        file.ok_or_else(|| OzError::InvalidFormat("blk-unpack requires <file.blk>".into()))?;
    let out =
        out_dir.ok_or_else(|| OzError::InvalidFormat("blk-unpack requires --out <dir>".into()))?;

    let t0 = Instant::now();
    let raw = fs::read(&path)?;
    let bundles = parse_blk_bundles(&raw)?;
    fs::create_dir_all(&out)?;

    let mut written = 0usize;
    let mut total_bytes = 0u64;
    for b in &bundles {
        for f in &b.files {
            if text_only {
                if f.path.ends_with(".resS") || f.path.ends_with(".resource") {
                    continue;
                }
                let Ok(sf) = SerializedFile::parse(&f.data) else {
                    continue;
                };
                for ta in sf.extract_text_assets(&f.data) {
                    let fname = if ta.name.is_empty() {
                        format!("{}.bytes", ta.path_id)
                    } else {
                        ta.name.clone()
                    };
                    let mut rel = sanitize_blk_rel(&fname);
                    if rel.as_os_str().is_empty() {
                        rel = PathBuf::from(format!("{}.bytes", ta.path_id));
                    }
                    let dest = out.join(rel);
                    if let Some(par) = dest.parent() {
                        fs::create_dir_all(par)?;
                    }
                    fs::write(&dest, &ta.data)?;
                    written += 1;
                    total_bytes += ta.data.len() as u64;
                }
            } else {
                let mut rel = sanitize_blk_rel(&f.path);
                if rel.as_os_str().is_empty() {
                    rel = PathBuf::from(format!("bundle_{}.bin", b.offset));
                }
                let dest = out.join(rel);
                if let Some(par) = dest.parent() {
                    fs::create_dir_all(par)?;
                }
                fs::write(&dest, &f.data)?;
                written += 1;
                total_bytes += f.data.len() as u64;
            }
        }
    }
    let dt_ms = t0.elapsed().as_secs_f64() * 1000.0;
    println!(
        "Unpacked {written} file(s) ({}) to {} in {dt_ms:.2} ms",
        human_size(total_bytes),
        out.display()
    );
    Ok(())
}

fn sanitize_asset_filename(name: &str, fallback: &str) -> String {
    let mut cleaned = String::with_capacity(name.len().max(fallback.len()));
    for ch in name.chars() {
        if matches!(ch, '/' | '\\' | ':' | '*' | '?' | '"' | '<' | '>' | '|') || ch.is_control() {
            cleaned.push('_');
        } else {
            cleaned.push(ch);
        }
    }
    let trimmed = cleaned.trim_matches(|c: char| c.is_whitespace() || c == '.');
    if trimmed.is_empty() {
        fallback.to_string()
    } else {
        trimmed.to_string()
    }
}

fn collect_input_blks(inputs: &[PathBuf]) -> Result<Vec<PathBuf>> {
    let mut out = Vec::new();
    for p in inputs {
        if p.is_file() {
            out.push(p.clone());
        } else if p.is_dir() {
            let mut found = Vec::new();
            collect_voicedata_files(p, &mut found);
            for fp in found {
                if fp
                    .extension()
                    .and_then(|e| e.to_str())
                    .is_some_and(|e| e.eq_ignore_ascii_case("blk"))
                {
                    out.push(fp);
                }
            }
        } else {
            return Err(OzError::InvalidFormat(format!(
                "Input path not found: {}",
                p.display()
            )));
        }
    }
    Ok(out)
}

fn parse_class_filter_csv(csv: &str) -> Result<HashSet<i32>> {
    let mut set = HashSet::new();
    for part in csv.split(',') {
        let p = part.trim();
        if p.is_empty() {
            continue;
        }
        if let Some(cid) = class_id_from_name(p) {
            set.insert(cid);
        } else if let Ok(cid) = p.parse::<i32>() {
            set.insert(cid);
        } else {
            return Err(OzError::InvalidFormat(format!("Unknown Unity type: {p}")));
        }
    }
    Ok(set)
}

fn alloc_unique_path(
    dir: &Path,
    base: &str,
    path_id: i64,
    ext: &str,
    used: &mut HashSet<String>,
) -> PathBuf {
    let cand = if ext.is_empty() {
        base.to_string()
    } else {
        format!("{base}.{ext}")
    };
    let key = format!("{}/{cand}", dir.display());
    if used.insert(key) {
        return dir.join(cand);
    }
    let with_id = if ext.is_empty() {
        format!("{base}_{path_id}")
    } else {
        format!("{base}_{path_id}.{ext}")
    };
    used.insert(format!("{}/{with_id}", dir.display()));
    dir.join(with_id)
}

fn cmd_export(args: &[String]) -> Result<()> {
    let mut inputs: Vec<PathBuf> = Vec::new();
    let mut out_dir: Option<PathBuf> = None;
    let mut types_csv = "Texture2D,Mesh,Sprite,Material,TextAsset,AnimationClip".to_string();
    let mut filter = String::new();
    let mut format = "glb".to_string();
    let mut wants_scene = false;

    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--out" => out_dir = Some(PathBuf::from(require_arg(args, &mut i, "--out")?)),
            "--types" => types_csv = require_arg(args, &mut i, "--types")?.to_string(),
            "--filter" => filter = require_arg(args, &mut i, "--filter")?.to_string(),
            "--format" => format = require_arg(args, &mut i, "--format")?.to_ascii_lowercase(),
            "--scene" => wants_scene = true,
            s if s.starts_with('-') => {
                return Err(OzError::InvalidFormat(format!("Unknown option: {s}")));
            }
            pos => inputs.push(PathBuf::from(pos)),
        }
        i += 1;
    }

    if inputs.is_empty() {
        return Err(OzError::InvalidFormat(
            "export requires at least one <blk_or_dir>".into(),
        ));
    }
    let out =
        out_dir.ok_or_else(|| OzError::InvalidFormat("export requires --out <dir>".into()))?;
    if !matches!(format.as_str(), "glb" | "obj") {
        return Err(OzError::InvalidFormat(format!(
            "Unsupported --format '{format}' (expected glb or obj)"
        )));
    }
    let type_set = parse_class_filter_csv(&types_csv)?;
    let filter_lc = filter.trim().to_ascii_lowercase();

    let t0 = Instant::now();
    let blks = collect_input_blks(&inputs)?;
    if blks.is_empty() {
        return Err(OzError::InvalidFormat(
            "No .blk files found in inputs".into(),
        ));
    }
    let ws = UnityWorkspace::load_blk_paths(&blks)?;
    fs::create_dir_all(&out)?;
    let anim_tos = type_set
        .contains(&74)
        .then(|| build_workspace_tos(&ws, true));

    let mut exported: BTreeMap<&'static str, usize> = BTreeMap::new();
    let mut warnings = 0usize;
    let mut used_names: HashSet<String> = HashSet::new();

    for (ci, cab) in ws.files.iter().enumerate() {
        let mut ab_paths: HashMap<i64, String> = HashMap::new();
        for obj in &cab.sf.objects {
            if obj.class_id == 142 {
                if let Ok(ab) = UnityAssetBundle::parse(&cab.sf, &cab.raw, obj) {
                    for (k, pptr) in ab.container {
                        if pptr.file_id == 0 && !pptr.is_null() {
                            ab_paths.insert(pptr.path_id, k);
                        }
                    }
                }
            }
        }

        for obj in &cab.sf.objects {
            if !type_set.contains(&obj.class_id) {
                continue;
            }
            let cpath = ab_paths.get(&obj.path_id).map(String::as_str);
            let oname = cab.sf.read_object_name(&cab.raw, obj).unwrap_or_default();
            if !filter_lc.is_empty() {
                let hit_name = oname.to_ascii_lowercase().contains(&filter_lc);
                let hit_path = cpath.is_some_and(|p| p.to_ascii_lowercase().contains(&filter_lc));
                if !hit_name && !hit_path {
                    continue;
                }
            }

            let fb = format!("{}_{}", class_id_name(obj.class_id), obj.path_id);
            match obj.class_id {
                28 => {
                    let tex_dir = out.join("Texture2D");
                    match UnityTexture2D::parse(&cab.sf, &cab.raw, obj).and_then(|t| {
                        let img = decode_texture_rgba(&t, Some(&ws))?;
                        Ok((t, img))
                    }) {
                        Ok((t, img)) => {
                            let base = sanitize_asset_filename(&t.name, &fb);
                            let dest = alloc_unique_path(
                                &tex_dir,
                                &base,
                                obj.path_id,
                                "png",
                                &mut used_names,
                            );
                            write_png_rgba(&img, &dest)?;
                            *exported.entry("Texture2D").or_insert(0) += 1;
                        }
                        Err(e) => {
                            if warnings < 5 {
                                eprintln!(
                                    "warn: Texture2D '{}' (#{}, {}): {e}",
                                    oname,
                                    obj.path_id,
                                    texture_format_name(0)
                                );
                            }
                            warnings += 1;
                        }
                    }
                }
                213 => {
                    let sp_dir = out.join("Sprite");
                    match UnitySprite::parse(&cab.sf, &cab.raw, obj).and_then(|sp| {
                        let (tci, tobj) = ws.resolve_pptr(ci, sp.texture).ok_or_else(|| {
                            OzError::InvalidFormat(format!(
                                "Sprite '{}' texture PPtr unresolved",
                                sp.name
                            ))
                        })?;
                        let tcab = &ws.files[tci];
                        let utex = UnityTexture2D::parse(&tcab.sf, &tcab.raw, tobj)?;
                        let img = decode_texture_rgba(&utex, Some(&ws))?;
                        let cropped = crop_sprite_rgba(&img, sp.rect);
                        Ok((sp, cropped))
                    }) {
                        Ok((sp, cropped)) => {
                            let base = sanitize_asset_filename(&sp.name, &fb);
                            let dest = alloc_unique_path(
                                &sp_dir,
                                &base,
                                obj.path_id,
                                "png",
                                &mut used_names,
                            );
                            write_png_rgba(&cropped, &dest)?;
                            *exported.entry("Sprite").or_insert(0) += 1;
                        }
                        Err(e) => {
                            if warnings < 5 {
                                eprintln!("warn: Sprite '{}' (#{}): {e}", oname, obj.path_id);
                            }
                            warnings += 1;
                        }
                    }
                }
                43 => {
                    let mesh_dir = out.join("Mesh");
                    fs::create_dir_all(&mesh_dir)?;
                    match UnityMesh::parse(&cab.sf, &cab.raw, obj, Some(&ws)) {
                        Ok(mesh) => {
                            if mesh.vertices.is_empty() || mesh.indices.is_empty() {
                                continue;
                            }
                            let base = sanitize_asset_filename(&mesh.name, &fb);
                            if format == "obj" {
                                let dest = alloc_unique_path(
                                    &mesh_dir,
                                    &base,
                                    obj.path_id,
                                    "obj",
                                    &mut used_names,
                                );
                                fs::write(&dest, export_mesh_obj(&mesh))?;
                            } else {
                                let dest = alloc_unique_path(
                                    &mesh_dir,
                                    &base,
                                    obj.path_id,
                                    "glb",
                                    &mut used_names,
                                );
                                let glb = export_mesh_glb(&mesh, &[])?;
                                fs::write(&dest, glb)?;
                            }
                            *exported.entry("Mesh").or_insert(0) += 1;
                        }
                        Err(e) => {
                            if warnings < 5 {
                                eprintln!("warn: Mesh '{}' (#{}): {e}", oname, obj.path_id);
                            }
                            warnings += 1;
                        }
                    }
                }
                21 => {
                    let mat_dir = out.join("Material");
                    fs::create_dir_all(&mat_dir)?;
                    if let Ok(mat) = UnityMaterial::parse(&cab.sf, &cab.raw, obj) {
                        let base = sanitize_asset_filename(&mat.name, &fb);
                        let dest = alloc_unique_path(
                            &mat_dir,
                            &base,
                            obj.path_id,
                            "json",
                            &mut used_names,
                        );
                        let tex_json: Vec<_> = mat
                            .tex_envs
                            .iter()
                            .map(|te| {
                                let resolved =
                                    ws.resolve_pptr(ci, te.texture).and_then(|(tci, tobj)| {
                                        ws.files[tci].sf.read_object_name(&ws.files[tci].raw, tobj)
                                    });
                                json!({
                                    "slot": te.name,
                                    "texture_name": resolved,
                                    "scale": te.scale,
                                    "offset": te.offset,
                                })
                            })
                            .collect();
                        let doc = json!({
                            "name": mat.name,
                            "path_id": obj.path_id,
                            "textures": tex_json,
                            "floats": mat.floats,
                            "colors": mat.colors,
                        });
                        fs::write(&dest, serde_json::to_vec_pretty(&doc)?)?;
                        *exported.entry("Material").or_insert(0) += 1;
                    }
                }
                49 => {
                    let ta_dir = out.join("TextAsset");
                    fs::create_dir_all(&ta_dir)?;
                    for ta in cab.sf.extract_text_assets(&cab.raw) {
                        if ta.path_id == obj.path_id {
                            let base = sanitize_asset_filename(&ta.name, &fb);
                            let dest =
                                alloc_unique_path(&ta_dir, &base, obj.path_id, "", &mut used_names);
                            fs::write(&dest, &ta.data)?;
                            *exported.entry("TextAsset").or_insert(0) += 1;
                            break;
                        }
                    }
                }
                74 => {
                    let anim_dir = out.join("AnimationClip");
                    fs::create_dir_all(&anim_dir)?;
                    let tos = anim_tos
                        .as_ref()
                        .expect("anim_tos built when class 74 active");
                    match UnityAnimationClip::parse(&cab.sf, &cab.raw, obj, Some(&ws), tos) {
                        Ok(clip) => {
                            if clip.has_curves() || clip.duration > 0.0 {
                                let base = sanitize_asset_filename(&clip.name, &fb);
                                let dest = alloc_unique_path(
                                    &anim_dir,
                                    &base,
                                    obj.path_id,
                                    "anim",
                                    &mut used_names,
                                );
                                fs::write(&dest, export_anim_yaml(&clip))?;
                                *exported.entry("AnimationClip").or_insert(0) += 1;
                            }
                        }
                        Err(e) => {
                            if warnings < 5 {
                                eprintln!(
                                    "warn: AnimationClip '{}' (#{}): {e}",
                                    oname, obj.path_id
                                );
                            }
                            warnings += 1;
                        }
                    }
                }
                _ => {}
            }
        }
    }

    if wants_scene {
        let scene_res = export_scene_glb(&ws, &filter)?;
        let scene_p = out.join("scene.glb");
        fs::write(&scene_p, &scene_res.glb)?;
        println!(
            "Scene GLB -> {} ({}, meshes={}, textures={}, nodes={}, joints={}, animations={})",
            scene_p.display(),
            human_size(scene_res.glb.len() as u64),
            scene_res.mesh_count,
            scene_res.texture_count,
            scene_res.node_count,
            scene_res.joint_count,
            scene_res.animation_count
        );
    }

    let dt_ms = t0.elapsed().as_secs_f64() * 1000.0;
    let total_exp: usize = exported.values().sum();
    println!(
        "Exported {total_exp} asset(s) from {} .blk ({} CABs, {} .resS) -> {} in {dt_ms:.2} ms (skipped/warnings={warnings})",
        blks.len(),
        ws.files.len(),
        ws.resources.len(),
        out.display()
    );
    for (k, v) in exported {
        println!("  {k:12}: {v}");
    }
    Ok(())
}

fn cmd_scan_blks(args: &[String]) -> Result<()> {
    let mut blocks_dir: Option<PathBuf> = None;
    let mut out_json: Option<PathBuf> = None;
    let mut types_csv = String::new();
    let mut filter = String::new();
    let mut limit: usize = 25;

    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--out" => out_json = Some(PathBuf::from(require_arg(args, &mut i, "--out")?)),
            "--types" => types_csv = require_arg(args, &mut i, "--types")?.to_string(),
            "--filter" => filter = require_arg(args, &mut i, "--filter")?.to_string(),
            "--limit" => {
                limit = require_arg(args, &mut i, "--limit")?
                    .parse::<usize>()
                    .map_err(|e| OzError::InvalidFormat(format!("Invalid --limit: {e}")))?;
            }
            s if s.starts_with('-') => {
                return Err(OzError::InvalidFormat(format!("Unknown option: {s}")));
            }
            pos => {
                if blocks_dir.is_some() {
                    return Err(OzError::InvalidFormat(format!(
                        "Unexpected argument: {pos}"
                    )));
                }
                blocks_dir = Some(PathBuf::from(pos));
            }
        }
        i += 1;
    }

    let dir = blocks_dir
        .ok_or_else(|| OzError::InvalidFormat("scan-blks requires <blocks_dir>".into()))?;
    let class_filter = if types_csv.trim().is_empty() {
        None
    } else {
        Some(parse_class_filter_csv(&types_csv)?)
    };

    let summary = scan_blocks_dir(&dir, class_filter.as_ref(), &filter)?;
    let blks_per_s = if summary.elapsed_ms > 0.0 {
        summary.blk_count as f64 * 1000.0 / summary.elapsed_ms
    } else {
        0.0
    };
    println!(
        "Scanned {} .blk ({} CABs, {} objects) in {:.2} ms ({blks_per_s:.1} blks/s) — matched {} asset(s)",
        summary.blk_count,
        summary.cab_count,
        summary.object_count,
        summary.elapsed_ms,
        summary.assets.len()
    );
    let mut counts_sorted: Vec<_> = summary.class_counts.iter().collect();
    counts_sorted.sort_by(|a, b| b.1.cmp(a.1));
    if !counts_sorted.is_empty() {
        let top_str: Vec<String> = counts_sorted
            .iter()
            .take(10)
            .map(|(k, v)| format!("{k}={v}"))
            .collect();
        println!("Top classes: {}", top_str.join(", "));
    }

    if let Some(out_p) = out_json {
        if let Some(par) = out_p.parent() {
            fs::create_dir_all(par)?;
        }
        fs::write(&out_p, serde_json::to_vec_pretty(&summary)?)?;
        println!("Wrote index JSON -> {}", out_p.display());
    }

    let n_show = if limit == 0 {
        summary.assets.len()
    } else {
        limit.min(summary.assets.len())
    };
    for a in &summary.assets[..n_show] {
        match &a.container_path {
            Some(cp) => println!("  [{}] {} ({}) <- {cp}", a.class_name, a.name, a.blk),
            None => println!("  [{}] {} ({} #{})", a.class_name, a.name, a.blk, a.path_id),
        }
    }
    Ok(())
}

fn run(args: &[String]) -> Result<()> {
    let Some(cmd) = args.first().map(String::as_str) else {
        print_help();
        return Ok(());
    };
    let rest = &args[1..];
    match cmd {
        "--version" | "-V" => {
            println!("openzenless-rs {VERSION}");
            Ok(())
        }
        "--help" | "-h" | "help" => {
            print_help();
            Ok(())
        }
        "inspect" => cmd_inspect(rest),
        "blk-list" => cmd_blk_list(rest),
        "blk-unpack" => cmd_blk_unpack(rest),
        "export" => cmd_export(rest),
        "scan-blks" => cmd_scan_blks(rest),
        "pck-list" => cmd_pck_list(rest),
        "pck-extract" => cmd_pck_extract(rest),
        "audio-map" => cmd_audio_map(rest),
        "res-dat" => cmd_res_dat(rest),
        "textmap" => cmd_textmap(rest),
        "sophon" => cmd_sophon(rest),
        other => Err(OzError::InvalidFormat(format!("Unknown command: {other}"))),
    }
}

fn main() -> ExitCode {
    let args: Vec<String> = env::args().skip(1).collect();
    match run(&args) {
        Ok(()) => ExitCode::SUCCESS,
        Err(err) => {
            eprintln!("error: {err}");
            ExitCode::FAILURE
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_decimal_and_hex_u64_ids() {
        assert_eq!(
            parse_u64_id("16785335068205920427").unwrap(),
            16785335068205920427
        );
        assert_eq!(parse_u64_id("0xff").unwrap(), 255);
        assert!(parse_u64_id("not_a_num").is_err());
    }

    #[test]
    fn cli_version_and_help_succeed() {
        run(&["--version".to_string()]).unwrap();
        run(&["--help".to_string()]).unwrap();
    }

    #[test]
    fn phase2b_arg_validation_and_sanitization() {
        assert_eq!(sanitize_asset_filename("a/b:c*?", "fb"), "a_b_c__");
        assert_eq!(sanitize_asset_filename("...", "fallback"), "fallback");
        assert!(
            parse_class_filter_csv("Texture2D,Mesh,Sprite,AnimationClip")
                .unwrap()
                .contains(&74)
        );
        assert!(parse_class_filter_csv("NotAClass").is_err());
        assert!(run(&["export".to_string()]).is_err());
        assert!(run(&["scan-blks".to_string()]).is_err());
    }
}
