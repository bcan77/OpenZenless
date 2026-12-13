# OpenZenless (`rust-v2`)

> Pure-Rust, zero-runtime-dependency rewrite branch of **OpenZenless** (`2.0.0-alpha.1` — Phase 1).
> Stable Python `v1.2.0` remains untouched on [`main`](https://github.com/bcan77/OpenZenless/tree/main).

## Phase 1 Scope (`oz-core` + `openzenless-rs`)

Phase 1 delivers the high-payoff binary parsing, hashing, container inspection/extraction, and manifest core in pure Rust (`868 KB` stripped release binary, zero external tools or Python venv required):

- **`oz_core::hash`** — Pure-Rust `xxh64`, Wwise FNV-1 (`64`-bit & `32`-bit, zero-alloc ASCII path), `ext_hash_hex`, and `FxU64Map` / `FxU64Set`.
- **`oz_core::containers`** — Container magic detection (`blk\0`, `UnityFS`, `AKPK`, `BKHD`, `RIFF`, `ELF`, `ZIP`, `global-metadata`), hex dump formatting, seek-only Wwise `.pck` (`AKPK`) header/table parser + streaming `.ozam`-mapped extractor, and `.bnk` (`BKHD` / `DIDX` / `DATA`) WEM extractor.
- **`oz_core::audio_map`** — Wire-compatible `.ozam` binary reader/writer (`flate2` / `miniz_oxide`), `VoiceData` JSONC parser, `BKHD v135` `HIRC` Event→WEM resolver, and `rayon`-parallel `.pck` scanner + 2-pass mapper.
- **`oz_core::res_dat`** — ZZZ `NapAssetBundleIndexAsset` (`Res.dat`) parser auto-detecting ZZZ `<=3.3` (44-byte) and `3.4+` (36-byte) layouts with sub-millisecond transitive `.blk` dependency closure resolution.
- **`oz_core::textmap`** — Bounds-checked ZZZ FlatBuffer localization `TextMap` decoder (raw and AnimeStudio-prefixed).
- **`oz_core::sophon`** — Pure-Rust Sophon CDN protobuf manifest decoder (`SophonAsset` / `SophonChunk`).
- **`openzenless-rs`** — Self-contained CLI exposing `inspect`, `pck-list`, `pck-extract`, `audio-map {stats,lookup,build}`, `res-dat`, `textmap`, and `sophon`.

## Measured Parity & Speedup vs Python `v1.2.0`

Verified on live ZZZ 3.3 / 3.4 files with 100% exact count parity (`assets`, `bundles`, `blocks`, `children`, `ext_hashes`):

| Workload | Python `v1.2.0` | Rust `rust-v2` | Speedup |
| :--- | ---: | ---: | ---: |
| ZZZ 3.4 `Res.dat` parse (`605,937` assets, `831,210` bundles, 36B stride) | `1154.6 ms` | **`222.05 ms`** | **5.2x** |
| ZZZ 3.3 `Res.dat` parse (`565,107` assets, `778,848` bundles, 44B stride) | `1565.8 ms` | **`200.29 ms`** | **7.8x** |
| Sophon manifest decode (`10,825` assets, `59,307` chunks) | `785.6 ms` | **`44.75 ms`** | **17.6x** |
| Parallel scan of `113` Audio `.pck` files (`85,463` EXT / `8,680` WEM) | `885.1 ms` | **`20.17 ms`** | **43.9x** |
| `.ozam` audio map load (`95,916` paths, `383,664` EXT keys) | `301.3 ms` | **`123.43 ms`** | **2.4x** |

## Build & Run

```bash
cargo test --workspace
cargo build --release --bin openzenless-rs

./target/release/openzenless-rs --version
./target/release/openzenless-rs res-dat path/to/Res.dat --resolve-path <u64>
./target/release/openzenless-rs audio-map stats --map path/to/oz_audio_map.ozam --root "/path/to/ZZZ"
./target/release/openzenless-rs pck-extract path/to/10123.pck --map path/to/oz_audio_map.ozam --out ./out
```

## Roadmap

- **Phase 1 (Done)**: `oz-core` parsers/hashes/audio map/Res.dat/TextMap/Sophon + `openzenless-rs` CLI
- **Phase 2**: Native `.blk` / UnityFS decryptor + `.png` / rigged `.glb` extractor (eliminating `AssetStudioModCLI` + headless Blender)
- **Phase 3**: Native `.wem` → `.wav` audio decoder (eliminating `vgmstream-cli`)
- **Phase 4**: `egui` + `wgpu` Desktop Studio UI + 3D viewport (OpenZenless `v2.0.0`)
