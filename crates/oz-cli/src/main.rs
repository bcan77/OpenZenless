//! Native zero-runtime-dependency Phase 1 CLI for OpenZenless (`openzenless-rs`).

use std::collections::{HashMap, HashSet};
use std::env;
use std::fs::{self, File};
use std::io::{BufReader, Read};
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::time::Instant;

use oz_core::audio_map::{
    build_audio_map_from_records, harvest_event_names, load_ozam, parse_voicedata_text,
    scan_audio_pcks, AudioMap,
};
use oz_core::containers::{
    detect_magic, extract_pck_entries, format_hex_dump, human_size, parse_akpk, parse_bnk,
    AkpkEntryKind,
};
use oz_core::hash::FastU64Set;
use oz_core::res_dat::NapResDat;
use oz_core::sophon::decode_sophon_manifest;
use oz_core::textmap::parse_zzz_flatbuffer_textmap;
use oz_core::{resolve_files_root, OzError, Result};

const VERSION: &str = env!("CARGO_PKG_VERSION");

fn print_help() {
    println!(
        "\
openzenless-rs {VERSION} (Phase 1 — zero-runtime-dependency core)

USAGE:
    openzenless-rs <COMMAND> [OPTIONS]

COMMANDS:
    inspect <file> [--hex <bytes>]
        Detect container magic, size, container summary, and optional hex dump.
    pck-list <file.pck> [--map <ozam>] [--limit <N>]
        List AKPK entry counts and sample/all entries (with optional .ozam path mapping).
    pck-extract <file.pck> --out <dir> [--map <ozam>] [--ext-only]
        Extract .bnk/.wem payloads from a Wwise .pck organized by .ozam paths.
    audio-map stats --map <ozam> [--root <game_root>]
        Inspect an .ozam map and optionally measure live .pck EXT coverage.
    audio-map lookup --map <ozam> <key...>
        Resolve one or more 16-hex EXT hashes or 32-bit WEM IDs.
    audio-map build --voicedata <file_or_dir>... --out <ozam> [--root <game_root>]
        Build an .ozam map directly from extracted VoiceData text files.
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
            if sources.is_empty() {
                return Err(OzError::InvalidFormat(
                    "audio-map build requires --voicedata <file_or_dir>".into(),
                ));
            }
            let out = out_path.ok_or_else(|| {
                OzError::InvalidFormat("audio-map build requires --out <ozam>".into())
            })?;

            let mut files = Vec::new();
            for s in &sources {
                collect_voicedata_files(s, &mut files);
            }
            let t0 = Instant::now();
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

            let amap = build_audio_map_from_records(
                &all_entries,
                &all_events,
                &local_ext,
                &local_wem,
                &sb_pcks,
                ev_map.as_ref(),
            );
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
}
