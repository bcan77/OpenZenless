//! Parallel pure-Rust whole-game `.blk` indexer (`scan-blks`).

use std::collections::{BTreeMap, HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::time::Instant;

use rayon::prelude::*;
use serde::Serialize;

use crate::mhy::parse_blk_bundles;
use crate::unity::{cab_basename_lower, class_id_name, SerializedFile, UnityAssetBundle};
use crate::{OzError, Result};

/// Indexed Unity asset record discovered inside a `.blk` container.
#[derive(Debug, Clone, Serialize)]
pub struct ScannedAsset {
    pub blk: String,
    pub cab: String,
    pub path_id: i64,
    pub class_id: i32,
    pub class_name: String,
    pub name: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub container_path: Option<String>,
}

/// Summary report emitted by `scan_blocks_dir`.
#[derive(Debug, Clone, Serialize)]
pub struct BlkScanSummary {
    pub blk_count: usize,
    pub cab_count: usize,
    pub object_count: usize,
    pub elapsed_ms: f64,
    pub class_counts: BTreeMap<String, usize>,
    pub assets: Vec<ScannedAsset>,
}

fn collect_blk_files(root: &Path, out: &mut Vec<PathBuf>) -> Result<()> {
    if root.is_file() {
        if root
            .extension()
            .and_then(|e| e.to_str())
            .is_some_and(|e| e.eq_ignore_ascii_case("blk"))
        {
            out.push(root.to_path_buf());
        }
        return Ok(());
    }
    if !root.is_dir() {
        return Err(OzError::InvalidFormat(format!(
            "Blocks path does not exist: {}",
            root.display()
        )));
    }
    for entry in fs::read_dir(root)? {
        let p = entry?.path();
        if p.is_dir() {
            collect_blk_files(&p, out)?;
        } else if p
            .extension()
            .and_then(|e| e.to_str())
            .is_some_and(|e| e.eq_ignore_ascii_case("blk"))
        {
            out.push(p);
        }
    }
    Ok(())
}

/// Parallel Rayon scan of all `.blk` files under `blocks_dir`.
pub fn scan_blocks_dir(
    blocks_dir: &Path,
    class_filter: Option<&HashSet<i32>>,
    name_filter: &str,
) -> Result<BlkScanSummary> {
    let t0 = Instant::now();
    let mut blks = Vec::new();
    collect_blk_files(blocks_dir, &mut blks)?;
    blks.sort();
    let blk_count = blks.len();
    let filter_lc = name_filter.trim().to_ascii_lowercase();

    struct PerBlkOut {
        cabs: usize,
        total_objs: usize,
        counts: BTreeMap<String, usize>,
        assets: Vec<ScannedAsset>,
    }

    let per_blk: Vec<PerBlkOut> = blks
        .par_iter()
        .filter_map(|blk_path| {
            let raw = fs::read(blk_path).ok()?;
            let bundles = parse_blk_bundles(&raw).ok()?;
            let blk_name = blk_path
                .file_name()
                .and_then(|s| s.to_str())
                .unwrap_or("")
                .to_string();

            let mut out = PerBlkOut {
                cabs: 0,
                total_objs: 0,
                counts: BTreeMap::new(),
                assets: Vec::new(),
            };

            for bundle in bundles {
                for entry in bundle.files {
                    let base = cab_basename_lower(&entry.path);
                    if base.ends_with(".ress") || base.ends_with(".resource") {
                        continue;
                    }
                    let Ok(sf) = SerializedFile::parse(&entry.data) else {
                        continue;
                    };
                    out.cabs += 1;
                    out.total_objs += sf.objects.len();

                    // Build local PathID -> AssetBundle path map when AssetBundle present
                    let mut ab_paths: HashMap<i64, String> = HashMap::new();
                    for obj in &sf.objects {
                        if obj.class_id == 142 {
                            if let Ok(ab) = UnityAssetBundle::parse(&sf, &entry.data, obj) {
                                for (k, pptr) in ab.container {
                                    if pptr.file_id == 0 && !pptr.is_null() {
                                        ab_paths.insert(pptr.path_id, k);
                                    }
                                }
                            }
                        }
                    }

                    for obj in &sf.objects {
                        let cname = class_id_name(obj.class_id);
                        *out.counts.entry(cname.to_string()).or_insert(0) += 1;
                        if let Some(cf) = class_filter {
                            if !cf.contains(&obj.class_id) {
                                continue;
                            }
                        }
                        let cpath = ab_paths.get(&obj.path_id).cloned();
                        let name = sf.read_object_name(&entry.data, obj).unwrap_or_default();
                        if !filter_lc.is_empty() {
                            let name_hit = name.to_ascii_lowercase().contains(&filter_lc);
                            let path_hit = cpath
                                .as_deref()
                                .is_some_and(|p| p.to_ascii_lowercase().contains(&filter_lc));
                            if !name_hit && !path_hit {
                                continue;
                            }
                        }
                        if name.is_empty() && cpath.is_none() && class_filter.is_none() {
                            continue;
                        }
                        out.assets.push(ScannedAsset {
                            blk: blk_name.clone(),
                            cab: base.clone(),
                            path_id: obj.path_id,
                            class_id: obj.class_id,
                            class_name: cname.to_string(),
                            name,
                            container_path: cpath,
                        });
                    }
                }
            }
            Some(out)
        })
        .collect();

    let mut cab_count = 0usize;
    let mut object_count = 0usize;
    let mut class_counts: BTreeMap<String, usize> = BTreeMap::new();
    let mut assets = Vec::new();
    for part in per_blk {
        cab_count += part.cabs;
        object_count += part.total_objs;
        for (k, v) in part.counts {
            *class_counts.entry(k).or_insert(0) += v;
        }
        assets.extend(part.assets);
    }

    Ok(BlkScanSummary {
        blk_count,
        cab_count,
        object_count,
        elapsed_ms: t0.elapsed().as_secs_f64() * 1000.0,
        class_counts,
        assets,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    #[test]
    fn scan_blocks_dir_handles_empty_directory_and_missing_path() {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let tmp = std::env::temp_dir().join(format!("oz_blk_scan_{nanos}"));
        fs::create_dir_all(&tmp).unwrap();
        let summary = scan_blocks_dir(&tmp, None, "").unwrap();
        assert_eq!(summary.blk_count, 0);
        assert_eq!(summary.object_count, 0);
        assert!(scan_blocks_dir(&tmp.join("does_not_exist"), None, "").is_err());
        let _ = fs::remove_dir_all(&tmp);
    }
}
