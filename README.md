# OpenZenless (`rust-v2`)

> Pure-Rust + statically linked HoYo ACL v2 rewrite branch of **OpenZenless** (`2.0.0-alpha.3` — **Phase 2c**).
> Stable Python `v1.4.1` remains on [`main`](https://github.com/bcan77/OpenZenless/tree/main) and auto-uses `openzenless-rs` when bundled.

## Phase 1 + Phase 2a + Phase 2b + Phase 2c Scope (`oz-acl` + `oz-core` + `openzenless-rs`)

Delivers binary parsing, hashing, `.pck`/`.bnk` audio mapping/extraction, ZZZ `mhy0`/`mhy1` `.blk` decryption, Oodle/LZ4 decompression, parallel block scanning, native Unity asset extraction (`Texture2D` / `Sprite` / `Mesh` / `Material` / `TextAsset` / `AnimationClip`), and animated `--scene` `.glb` export in a single self-contained binary (zero Wine, `.NET`, `AnimeStudio.CLI`, or Python venv required):

- **`oz-acl`** — Statically compiled HoYo-patched ACL v2 + RTM C++17 decompression bridge (`ZZZACLClip` split `qvvf` transform + HoYo `float1f` scalar tracks, inline and streamed `.resS` quality-tier databases, cross-compiles cleanly to Linux and Windows GNU).
- **`oz_core::anim`** — Native ZZZ `AnimationClip` (`class_id == 74`) parser & decoder (`ZZZACLClip`, `StreamedClip`, `DenseClip`, `ConstantClip`, and legacy curves), workspace bone-path & blend-shape CRC32 resolver, Unity YAML `.anim` exporter, and glTF 2.0 `animations[]` embedding (`translation`, `rotation`, `scale`, morph `weights`).
- **`oz_core::mhy`** — Pure-Rust ZZZ `mhy0`/`mhy1` `.blk` decryptor (S-Box/ShiftRow scrambling + AES-128-ECB + ZZZ PRGA RC4 + parallel Oodle/`oozextract` & LZ4 block decompression).
- **`oz_core::unity`** — Pure-Rust Unity `SerializedFile` (`CAB-*`) parser (`BinReader`, `PPtr`, `StreamingInfo`, `SerializedType`, `FileIdentifier` externals), Rayon-parallel `UnityWorkspace` (`CAB`/`.resS` resolution), `AssetBundle`, `GameObject`, `Transform`, `MeshFilter`, `MeshRenderer`, ZZZ `SkinnedMeshRenderer`, ZZZ `Material`, and `TextAsset` extraction.
- **`oz_core::texture`** — Pure-Rust ZZZ `Texture2D` & `Sprite` decoder (`ASTC 4x4–12x12`, `BC1`–`BC7`, `ETC1`/`ETC2`/`EAC`, `PVRTC`, `ATC`, Unity Crunch, uncompressed/half/float formats), row flip, sprite atlas cropping, and PNG encoder.
- **`oz_core::mesh`** — Pure-Rust ZZZ `Mesh` parser (`SubMesh`, `BlendShapeData`, `m_BindPose`, `VertexData`, `CompressedMesh`, `.resS` buffers) exporting `.obj`, standalone `.glb`, and hierarchical/skinned/animated `--scene` `scene.glb` with embedded PNG textures, PBR materials, morph targets, and glTF 2.0 `animations[]`.
- **`oz_core::indexer`** — Rayon-parallel `scan-blks` indexer across entire `Blocks/` directories with `AssetBundle` path resolution and class/name filters.
- **`oz_core::audio_map`** — End-to-end standalone `.ozam` audio map builder directly from ZZZ `Blocks/` (`VoiceData` `.blk` decryption -> `Wwise EXT` 64-bit FNV-1 + 2-pass legacy recovery + SoundBank `HIRC` 32-bit WEM resolution -> wire-compatible `.ozam`).
- **`oz_core::containers`** — Magic detection, hex dump formatting, seek-only Wwise `.pck` (`AKPK`) header/table parser + streaming `.ozam`-mapped extractor, and `.bnk` (`BKHD` / `DIDX` / `DATA`) WEM extractor.
- **`oz_core::res_dat`** — ZZZ `NapAssetBundleIndexAsset` (`Res.dat`) parser auto-detecting ZZZ `<=3.3` (44-byte) and `3.4+` (36-byte) layouts with sub-millisecond transitive `.blk` dependency resolution.
- **`oz_core::hash`, `textmap`, `sophon`** — Pure-Rust `xxh64`, Wwise FNV-1 (`64`/`32`), FlatBuffer `TextMap` decoder, and Sophon CDN protobuf manifest decoder.
- **`openzenless-rs`** — Self-contained CLI exposing `inspect`, `blk-list`, `blk-unpack`, `export`, `scan-blks`, `pck-list`, `pck-extract`, `audio-map {stats,lookup,build}`, `res-dat`, `textmap`, and `sophon`.

## Measured Live ZZZ 3.3 / 3.4 Results

- **JaneDoe `AnimationClip` -> `.anim` YAML (`3243840919.blk`, 46 ACL v2 clips, 28 CABs, 11 `.resS`)**: **`1.775 s`** (`1774.70 ms`, `0` skipped/warnings, `0` unresolved bone paths).
- **Anbi `AnimationClip` -> `.anim` YAML (`2547500901.blk` + `623450756.blk`, 47 clips, 160 CABs, 27 `.resS`)**: **`1.401 s`** (`1400.72 ms`, `0` skipped/warnings). Across 10 CRC-matched clips (`1,425` rotation, `1,425` position, `1,425` scale curves) vs `AnimeStudio.CLI.exe`: `max_stop_diff = 0.000000000`, `max_rot_diff = 0.000000000`, `max_pos_diff = 0.000000001`, `max_scale_diff = 0.000000000`.
- **Animated Ellen `--scene` GLB (`1360592847.blk` + `3768400358.blk`, `--filter Ellen --scene`)**: **`630.56 ms`** (`0` skipped/warnings), producing an `11.15 MB` valid glTF 2.0 `scene.glb` (`meshes=7`, `textures=2`, `nodes=2970`, `joints=157`, `animations=16`, `3,441` channels, `max_quat_norm_err=1.26e-7`).
- **Bit-for-Bit Texture & Mesh Parity**: 9/9 ZZZ 3.4 PNGs (`Lindverne_Body_Map1_{A,D,M,N}`, `Lindverne_Body_Map2_{A,D,M,N}`, `Lindverne_Face_D`) matched `AnimeStudio.CLI.exe` with **`100.00%` exact RGBA bytes (`max_diff = 0`)**; `Avatar_Female_Size02_EllenOnCampus_LOD3` matched geometry identically (`3,262` vertices, `3,098` triangles).
- **Multi-`.blk` `--scene` GLB (`1360592847.blk` + `3768400358.blk`)**: **`1.663 s`** (`1658.12 ms`), `39` assets (`19` Material, `7` Mesh, `13` Texture2D), producing a `6.31 MB` valid glTF v2 `scene.glb` (`meshes=7`, `textures=2`, `nodes=6650`, `joints=157`).
- **Full 6,164-`.blk` ZZZ 3.4 Parallel Scan (`scan-blks`)**: Scanned **`6,164` `.blk` files (`752,195` CABs, `68,500,858` objects)** in **`124.51 s`** (**`49.5 blks/s`**).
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

./target/release/openzenless-rs export "/path/to/Blocks/1360592847.blk" --out ./out --scene
./target/release/openzenless-rs export "/path/to/Blocks/3243840919.blk" --types AnimationClip --out ./out
./target/release/openzenless-rs scan-blks "/path/to/Blocks" --types Mesh,Texture2D,Material,AnimationClip --filter Ellen --limit 30
./target/release/openzenless-rs blk-list "/path/to/Blocks/4243375213.blk" --objects --limit 10
./target/release/openzenless-rs audio-map build --root "/path/to/ZZZ" --out ./oz_audio_map.ozam
./target/release/openzenless-rs res-dat path/to/Res.dat --resolve-path <u64>
./target/release/openzenless-rs pck-extract path/to/10123.pck --map ./oz_audio_map.ozam --out ./out
```

## Roadmap

- **Phase 1 (Done)**: `oz-core` parsers/hashes/audio map/Res.dat/TextMap/Sophon + `openzenless-rs` CLI
- **Phase 2a (Done)**: Pure-Rust ZZZ `mhy0`/`mhy1` `.blk` decryptor + Oodle/LZ4 + Unity `SerializedFile` `TextAsset` extractor + zero-Wine `.ozam` builder
- **Phase 2b (Done)**: Pure-Rust Unity engine replacing `AnimeStudio.CLI` (`Texture2D` / `Sprite` -> PNG, `Mesh` / `SkinnedMeshRenderer` / `Material` / `--scene` -> `.glb`/`.obj`, Rayon `scan-blks`)
- **Phase 2c (Done)**: Native ZZZ `AnimationClip` + HoYo ACL v2 decoder (`oz-acl` + `oz_core::anim` -> Unity `.anim` YAML & animated `--scene` `.glb`)
- **Phase 3**: Native `.wem` → `.wav` audio decoder (eliminating `vgmstream-cli`)
- **Phase 4**: `egui` + `wgpu` Desktop Studio UI + 3D viewport (OpenZenless `v2.0.0`)
