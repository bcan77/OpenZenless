//! Zero-dependency hashing helpers (XXH64, Wwise FNV-1 64/32, and fast u64 hash maps).

use std::collections::{HashMap, HashSet};
use std::hash::{BuildHasherDefault, Hasher};

const FNV64_OFFSET: u64 = 0xCBF2_9CE4_8422_2325;
const FNV64_PRIME: u64 = 0x0100_0000_01B3;
const FNV32_OFFSET: u32 = 0x811C_9DC5;
const FNV32_PRIME: u32 = 0x0100_0193;

const XXH_P1: u64 = 0x9E37_79B1_85EB_CA87;
const XXH_P2: u64 = 0xC2B2_AE3D_27D4_EB4F;
const XXH_P3: u64 = 0x1656_67B1_9E37_79F9;
const XXH_P4: u64 = 0x85EB_CA77_C2B2_AE63;
const XXH_P5: u64 = 0x27D4_EB2F_1656_67C5;

/// Fast non-cryptographic hasher tuned for pre-hashed `u64` keys (e.g. XXH64 / FNV-1-64).
#[derive(Default)]
pub struct FxU64Hasher(u64);

impl Hasher for FxU64Hasher {
    #[inline]
    fn finish(&self) -> u64 {
        self.0
    }

    #[inline]
    fn write(&mut self, bytes: &[u8]) {
        let mut h = self.0;
        let (chunks, rem) = bytes.as_chunks::<8>();
        for chunk in chunks {
            let word = u64::from_le_bytes(*chunk);
            h = (h.rotate_left(5) ^ word).wrapping_mul(0x517C_C1B7_2722_0A95);
        }
        for &b in rem {
            h = (h.rotate_left(5) ^ u64::from(b)).wrapping_mul(0x517C_C1B7_2722_0A95);
        }
        self.0 = h;
    }

    #[inline]
    fn write_u64(&mut self, i: u64) {
        self.0 = (self.0.rotate_left(5) ^ i).wrapping_mul(0x517C_C1B7_2722_0A95);
    }
}

pub type FastU64Map<V> = HashMap<u64, V, BuildHasherDefault<FxU64Hasher>>;
pub type FastU64Set = HashSet<u64, BuildHasherDefault<FxU64Hasher>>;

/// Compute unsigned 64-bit Wwise FNV-1 hash over lowercased UTF-8 bytes.
#[inline]
pub fn wwise_fnv1_64(text: &str) -> u64 {
    let mut h = FNV64_OFFSET;
    if text.is_ascii() {
        for &b in text.as_bytes() {
            h = h.wrapping_mul(FNV64_PRIME) ^ u64::from(b.to_ascii_lowercase());
        }
    } else {
        for &b in text.to_lowercase().as_bytes() {
            h = h.wrapping_mul(FNV64_PRIME) ^ u64::from(b);
        }
    }
    h
}

/// Compute unsigned 32-bit Wwise FNV-1 hash over lowercased UTF-8 bytes.
#[inline]
pub fn wwise_fnv1_32(text: &str) -> u32 {
    let mut h = FNV32_OFFSET;
    if text.is_ascii() {
        for &b in text.as_bytes() {
            h = h.wrapping_mul(FNV32_PRIME) ^ u32::from(b.to_ascii_lowercase());
        }
    } else {
        for &b in text.to_lowercase().as_bytes() {
            h = h.wrapping_mul(FNV32_PRIME) ^ u32::from(b);
        }
    }
    h
}

/// Return lowercase 16-char hex Wwise External Source ID for `(rel_path, language)`.
pub fn ext_hash_hex(rel_path: &str, language: &str) -> String {
    let replaced = rel_path.replace('\\', "/");
    let mut norm = replaced.trim_matches('/');
    if norm.len() >= 4 && norm[norm.len() - 4..].eq_ignore_ascii_case(".wem") {
        norm = &norm[..norm.len() - 4];
    }
    let full = format!("{language}/{norm}.wem");
    format!("{:016x}", wwise_fnv1_64(&full))
}

#[inline]
fn xxh_round(acc: u64, lane: u64) -> u64 {
    acc.wrapping_add(lane.wrapping_mul(XXH_P2))
        .rotate_left(31)
        .wrapping_mul(XXH_P1)
}

#[inline]
fn xxh_merge(acc: u64, val: u64) -> u64 {
    (acc ^ xxh_round(0, val))
        .wrapping_mul(XXH_P1)
        .wrapping_add(XXH_P4)
}

/// Compute standard 64-bit XXH64 (used by Unity/ZZZ for AssetBundle container hashes).
pub fn xxh64(data: &[u8], seed: u64) -> u64 {
    let n = data.len();
    let mut off = 0usize;
    let mut h: u64;

    if n >= 32 {
        let mut v1 = seed.wrapping_add(XXH_P1).wrapping_add(XXH_P2);
        let mut v2 = seed.wrapping_add(XXH_P2);
        let mut v3 = seed;
        let mut v4 = seed.wrapping_sub(XXH_P1);

        let limit = n - 32;
        while off <= limit {
            v1 = xxh_round(
                v1,
                u64::from_le_bytes(data[off..off + 8].try_into().unwrap()),
            );
            v2 = xxh_round(
                v2,
                u64::from_le_bytes(data[off + 8..off + 16].try_into().unwrap()),
            );
            v3 = xxh_round(
                v3,
                u64::from_le_bytes(data[off + 16..off + 24].try_into().unwrap()),
            );
            v4 = xxh_round(
                v4,
                u64::from_le_bytes(data[off + 24..off + 32].try_into().unwrap()),
            );
            off += 32;
        }
        h = v1
            .rotate_left(1)
            .wrapping_add(v2.rotate_left(7))
            .wrapping_add(v3.rotate_left(12))
            .wrapping_add(v4.rotate_left(18));
        h = xxh_merge(h, v1);
        h = xxh_merge(h, v2);
        h = xxh_merge(h, v3);
        h = xxh_merge(h, v4);
    } else {
        h = seed.wrapping_add(XXH_P5);
    }

    h = h.wrapping_add(n as u64);

    while off + 8 <= n {
        let lane = u64::from_le_bytes(data[off..off + 8].try_into().unwrap());
        h ^= xxh_round(0, lane);
        h = h.rotate_left(27).wrapping_mul(XXH_P1).wrapping_add(XXH_P4);
        off += 8;
    }
    while off + 4 <= n {
        let lane = u64::from(u32::from_le_bytes(data[off..off + 4].try_into().unwrap()));
        h ^= lane.wrapping_mul(XXH_P1);
        h = h.rotate_left(23).wrapping_mul(XXH_P2).wrapping_add(XXH_P3);
        off += 4;
    }
    while off < n {
        h ^= u64::from(data[off]).wrapping_mul(XXH_P5);
        h = h.rotate_left(11).wrapping_mul(XXH_P1);
        off += 1;
    }

    h ^= h >> 33;
    h = h.wrapping_mul(XXH_P2);
    h ^= h >> 29;
    h = h.wrapping_mul(XXH_P3);
    h ^= h >> 32;
    h
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn xxh64_matches_python_oracle() {
        assert_eq!(xxh64(b"", 0), 0xef46_db37_51d8_e999);
        assert_eq!(xxh64(b"abc", 0), 0x44bc_2cf5_ad77_0999);
        assert_eq!(
            xxh64(
                b"Assets/Share/Characters/Avatar_Female_Size02_Anby.prefab",
                0
            ),
            0xd6c9_30cb_4168_161c
        );
    }

    #[test]
    fn wwise_fnv1_matches_python_oracle() {
        assert_eq!(
            wwise_fnv1_64("English(EN)/Ex/VO_Test/Line_01.wem"),
            0xb99f_c6b4_331a_6f94
        );
        assert_eq!(wwise_fnv1_32("Play_VO_Test"), 0x4a09_f25a);
        assert_eq!(
            ext_hash_hex("\\Ex\\VO_Test\\Line_01.wem", "English(EN)"),
            "b99fc6b4331a6f94"
        );
    }
}
