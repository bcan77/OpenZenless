# OpenZenless (`rust-v2`)

> Pure-Rust, zero-runtime-dependency rewrite branch of **OpenZenless** (`2.0.0-alpha.1` — Phase 2a).
> Stable Python `v1.2.0` remains untouched on [`main`](https://github.com/bcan77/OpenZenless/tree/main).

## Phase 1 + Phase 2a Scope (`oz-core` + `openzenless-rs`)

Delivers binary parsing, hashing, `.pck`/`.bnk` audio mapping/extraction, ZZZ `mhy0`/`mhy1` `.blk` decryption, Oodle/LZ4 decompression, and Unity `SerializedFile` `TextAsset` extraction in a single pure-Rust native binary (zero Wine, `.NET`, `AnimeStudio.CLI`, or Python venv required):

- **`oz_core::mhy`** — Pure-Rust ZZZ `mhy0`/`mhy1` `.blk` decryptor (S-Box/ShiftRow scrambling + AES-128-ECB + ZZZ PRGA RC4 + parallel Oodle/`oozextract` & LZ4 block decompression).
- **`oz_core::unity`** — Pure-Rust Unity `SerializedFile` (`CAB-*`) table-of-contents parser and `TextAsset` / object-name extractor.
- **`oz_core::audio_map`** — End-to-end standalone `.ozam` audio map builder directly from ZZZ `Blocks/` (`VoiceData` `.blk` decryption -> `Wwise EXT` 64-bit FNV-1 + 2-pass legacy recovery + SoundBank `HIRC` 32-bit WEM resolution -> wire-compatible `.ozam`).
- **`oz_core::containers`** — Magic detection, hex dump formatting, seek-only Wwise `.pck` (`AKPK`) header/table parser + streaming `.ozam`-mapped extractor, and `.bnk` (`BKHD` / `DIDX` / `DATA`) WEM extractor.
- **`oz_core::res_dat`** — ZZZ `NapAssetBundleIndexAsset` (`Res.dat`) parser auto-detecting ZZZ `<=3.3` (44-byte) and `3.4+` (36-byte) layouts with sub-millisecond transitive `.blk` dependency resolution.
- **`oz_core::hash`, `textmap`, `sophon`** — Pure-Rust `xxh64`, Wwise FNV-1 (`64`/`32`), FlatBuffer `TextMap` decoder, and Sophon CDN protobuf manifest decoder.
- **`openzenless-rs`** — Self-contained CLI exposing `inspect`, `blk-list`, `blk-unpack`, `pck-list`, `pck-extract`, `audio-map {stats,lookup,build}`, `res-dat`, `textmap`, and `sophon`.

## Measured Live ZZZ 3.3 / 3.4 Results

- **Decrypt & inspect `4243375213.blk`** (`336` `mhy1`/Oodle bundles, `341` CAB files): **`177.16 ms`**
- **Decrypt & inspect `2837526243.blk`** (`42.78 MB` `Res.dat` CAB bundle): **`136.95 ms`**
- **Full native `.ozam` audio map build from ZZZ 3.4 `--root`** (`95,916` paths, `383,664` EXT keys, `85,361 / 85,463` = **`99.88%`** coverage, zero Wine/.NET): **`1.93 s`** (load `.ozam` in `45.77 ms`, parallel scan of `113` `.pck` files in `11.96–20.17 ms`)
- **ZZZ 3.4 `Res.dat` (`605,937` assets, 36B stride)**: **`222.05 ms`** (`5.2x` faster than Python `1154.6 ms`)
- **ZZZ 3.3 `Res.dat` (`565,107` assets, 44B stride)**: **`200.29 ms`** (`7.8x` faster than Python `1565.8 ms`)
- **Sophon manifest (`10,825` assets, `59,307` chunks)**: **`44.75 ms`** (`17.6x` faster than Python `785.6 ms`)

## Build & Run

```bash
cargo test --workspace
cargo build --release --bin openzenless-rs

./target/release/openzenless-rs blk-list "/path/to/Blocks/4243375213.blk" --objects --limit 10
./target/release/openzenless-rs audio-map build --root "/path/to/ZZZ" --out ./oz_audio_map.ozam
./target/release/openzenless-rs res-dat path/to/Res.dat --resolve-path <u64>
./target/release/openzenless-rs pck-extract path/to/10123.pck --map ./oz_audio_map.ozam --out ./out
```

## Roadmap

- **Phase 1 (Done)**: `oz-core` parsers/hashes/audio map/Res.dat/TextMap/Sophon + `openzenless-rs` CLI
- **Phase 2a (Done)**: Pure-Rust ZZZ `mhy0`/`mhy1` `.blk` decryptor + Oodle/LZ4 + Unity `SerializedFile` `TextAsset` extractor + zero-Wine `.ozam` builder
- **Phase 2b**: Native `Texture2D` (ASTC/BCn -> `.png`), `Mesh` / `AnimationClip` -> rigged `.glb` extractor
- **Phase 3**: Native `.wem` → `.wav` audio decoder (eliminating `vgmstream-cli`)
- **Phase 4**: `egui` + `wgpu` Desktop Studio UI + 3D viewport (OpenZenless `v2.0.0`)
