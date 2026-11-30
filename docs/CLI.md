# OpenZenless CLI Reference

Run commands via `./run.sh <subcommand>`, `run.bat <subcommand>`, or `python3 openzenless.py <subcommand>` (or `openzenless <subcommand>` after `pip install -e .`).

Pass `-V` or `--version` to print OpenZenless's own version.

## `gui` — Launch Desktop Application
```bash
./run.sh gui [--root /path/to/ZZZ_Build]
```

## `version` — Check Game Build & Tool Health
```bash
./run.sh version [--root /path/to/ZZZ_Build] [--json]
```
Reads `psoversioncode`, `base_revision`, `res_revision`, `data_revision`, `audio_revision`, `.blk`/`.pck` counts, CDN preferences, and `AnimeStudio.CLI.exe` / `Wine` readiness.

## `inspect` — Binary Magic, AKPK Summary & Hex Dump
```bash
./run.sh inspect <file> [--offset 0x0] [--length 256]
```

## `unpack-pck` — Extract Raw Entries from a Wwise `.pck`
```bash
./run.sh unpack-pck <file.pck> <out_dir> [--limit N]
```

## `scan-blk` — Dump Unity Asset JSONs from a `.blk`
```bash
./run.sh scan-blk <file.blk> [--out-dir /path/to/out] [--types Texture2D Material Shader]
```

## `setup-tools` — Check or Auto-Install Portable Tools
```bash
./run.sh setup-tools --check [--json]
./run.sh setup-tools --all
./run.sh setup-tools [--adb] [--vgmstream] [--wine] [--dotnet] [--blender]
```

## `pull-phone` — Pull Android ZZZ Build via ADB
```bash
./run.sh pull-phone [--dest ~/OpenZenless_ZZZ_Android] [--serial SERIAL] [--pkg com.HoYoverse.Nap] [--remote-dir DIR] [--no-files] [--no-apks] [--no-extract-apk-blocks] [--no-auto-install-adb]
```

## `download-pc` (`download-cdn`) — Download or Query HoYoverse PC CDN
```bash
# Query live sizes & manifests without downloading
./run.sh download-pc --info [--region global|cn]

# Pull only dependencies for one character, entity, or map (or explicit .blk filenames)
./run.sh download-pc --target Avatar_Female_Size03_Sunbringer --dest ~/OpenZenless_ZZZ_CDN
./run.sh download-pc --blks 1689060529.blk --dest ~/OpenZenless_ZZZ_CDN

# Bulk PC build download
./run.sh download-pc --profile assets --langs en-us [--workers 4] [--ignore-space-check] --dest ~/OpenZenless_ZZZ_PC
```

## `index` — Build, Upgrade, or Validate & Repair OZ Indexes
```bash
./run.sh index [--root /path/to/ZZZ_Build] [--force] [--workers N] [--supplementary]
./run.sh index --validate [--root /path/to/ZZZ_Build]
```

## `export` — Scoped & Full Pipeline Exports
Shared CDN flags for export scopes: `--no-cdn-pull`, `--cdn-region global|cn`, `--no-bnk`.

```bash
# Characters & Bangboo (FBX + textures + optional pre-rigged Blender .glb & .blend)
./run.sh export character --name Avatar_Female_Size03_Sunbringer [--glb] [--out-dir ./Exports]
./run.sh export animations --name Avatar_Female_Size03_Sunbringer --out-dir ./Exports

# Monsters, NPCs, W-Engines & Props
./run.sh export monster --name Monster_NotoriousPompey [--glb] --out-dir ./Exports
./run.sh export npc --name NPC_Eous [--glb] --out-dir ./Exports
./run.sh export weapon --name Weapon_S_1191 [--glb] --out-dir ./Exports
./run.sh export prop --name Item_PropName [--glb] --out-dir ./Exports

# Curated Maps & Raw Stages
./run.sh export map --name FortuneHIA [--workers 4] [--no-resume] --out-dir ./Exports
./run.sh export map --name all --workers 4 --out-dir ./Exports
./run.sh export stage --name Stage_ConstructionSite_2_3 --out-dir ./Exports

# 2D Media & Game Data Packs (subtitles, textmap_en, cloth_configs, human_configs, story_graphs, game_configs, shaders)
./run.sh export spine --name SpineRigName --out-dir ./Exports
./run.sh export sprites --name portraits --out-dir ./Exports
./run.sh export data --name subtitles --out-dir ./Exports
./run.sh export data --name textmap_en --out-dir ./Exports

# Fonts, Custom Asset Types & Wwise Audio
./run.sh export fonts [--source /path/to/Blocks_or_file.blk] --out-dir ./Exports
./run.sh export assets --types Texture2D Shader --mode Convert [--filter UI] --out-dir ./Exports
./run.sh export audio [--source /path/to/Audio_or_file.pck] [--wav] [--no-wwise-map] [--no-bnk] [--limit 0] --out-dir ./Exports

# Full export (Characters + Curated Maps + Fonts + Voices)
./run.sh export full [--glb] [--wav] [--skip-chars] [--skip-scenes] [--skip-fonts] [--skip-audio] [--dry-run] --out-dir ./Exports
```
