//! Pure-Rust zero-runtime-dependency core for OpenZenless Phase 2c.

pub mod anim;
pub mod audio_map;
pub mod containers;
pub mod hash;
pub mod indexer;
pub mod mesh;
pub mod mhy;
pub mod res_dat;
pub mod sophon;
pub mod textmap;
pub mod texture;
pub mod unity;

use std::fmt;
use std::io;
use std::path::{Path, PathBuf};

/// Unified error type returned by `oz-core` parsers and builders.
#[derive(Debug)]
pub enum OzError {
    Io(io::Error),
    InvalidFormat(String),
    Json(serde_json::Error),
}

impl fmt::Display for OzError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            OzError::Io(e) => write!(f, "I/O error: {e}"),
            OzError::InvalidFormat(msg) => write!(f, "Invalid format: {msg}"),
            OzError::Json(e) => write!(f, "JSON error: {e}"),
        }
    }
}

impl std::error::Error for OzError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            OzError::Io(e) => Some(e),
            OzError::Json(e) => Some(e),
            OzError::InvalidFormat(_) => None,
        }
    }
}

impl From<io::Error> for OzError {
    fn from(value: io::Error) -> Self {
        OzError::Io(value)
    }
}

impl From<serde_json::Error> for OzError {
    fn from(value: serde_json::Error) -> Self {
        OzError::Json(value)
    }
}

pub type Result<T> = std::result::Result<T, OzError>;

/// Resolve the active `files` / `StreamingAssets` root from a PC, Android, or direct game directory.
pub fn resolve_files_root(game_root: &Path) -> PathBuf {
    let candidates = [
        game_root.join("com.HoYoverse.Nap").join("files"),
        game_root.join("com.miHoYo.Nap").join("files"),
        game_root.join("files"),
        game_root
            .join("ZenlessZoneZero_Data")
            .join("StreamingAssets"),
        game_root
            .join("ZenlessZoneZero Game")
            .join("ZenlessZoneZero_Data")
            .join("StreamingAssets"),
        game_root
            .join("ZenlessZoneZero")
            .join("ZenlessZoneZero_Data")
            .join("StreamingAssets"),
        game_root.join("StreamingAssets"),
    ];
    for cand in &candidates {
        if cand.exists() {
            return cand.clone();
        }
    }
    if game_root.join("Blocks").exists() || game_root.join("Audio").exists() {
        return game_root.to_path_buf();
    }
    if let Some(name) = game_root.file_name().and_then(|s| s.to_str()) {
        if matches!(name, "Blocks" | "Audio") {
            if let Some(parent) = game_root.parent() {
                if parent.join("Blocks").exists() || parent.join("Audio").exists() {
                    return parent.to_path_buf();
                }
            }
        }
    }
    game_root.to_path_buf()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use std::time::{SystemTime, UNIX_EPOCH};

    #[test]
    fn resolve_files_root_handles_android_and_direct_layouts() {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let tmp = std::env::temp_dir().join(format!("oz_root_test_{nanos}"));
        let audio = tmp.join("com.HoYoverse.Nap").join("files").join("Audio");
        fs::create_dir_all(&audio).unwrap();

        assert_eq!(
            resolve_files_root(&tmp),
            tmp.join("com.HoYoverse.Nap").join("files")
        );
        assert_eq!(
            resolve_files_root(&audio),
            tmp.join("com.HoYoverse.Nap").join("files")
        );

        let _ = fs::remove_dir_all(&tmp);
    }
}
