<div align="center">
  <img src="assets/OpenZenless_Header.png" alt="OpenZenless Logo" width="520" />

  <h3>Asset viewer, exporter and organiser all-in-one for Zenless Zone Zero.</h3>

  <p>
    Browse <code>.blk</code>, <code>.pck</code>, and <code>.bnk</code> archives locally or pull individual Agents, W-Engines, Maps, and English Subtitles on demand directly from HoYoverse CDN — zero 75 GB full install required, or from your own game copy!
  </p>

  <p>
    <a href="https://github.com/bcan77/OpenZenless/releases">
      <img src="https://img.shields.io/github/v/release/bcan77/OpenZenless?include_prereleases&style=for-the-badge&color=F59E0B&label=Latest%20Build" alt="Latest Build" />
    </a>
    <a href="https://github.com/bcan77/OpenZenless/releases">
      <img src="https://img.shields.io/github/downloads/bcan77/OpenZenless/total?style=for-the-badge&color=10B981&label=Downloads" alt="Downloads" />
    </a>
    <img src="https://img.shields.io/badge/Platforms-Linux%20%7C%20Windows-1E293B?style=for-the-badge" alt="Platforms Linux and Windows" />
    <img src="https://img.shields.io/badge/Python-3.10%2B-3776AB?style=for-the-badge&logo=python&logoColor=white" alt="Python 3.10+" />
    <img src="https://img.shields.io/badge/PySide6%20%2B%20OpenGL%204.6-41CD52?style=for-the-badge&logo=qt&logoColor=white" alt="PySide6 + OpenGL 4.6" />
    <img src="https://img.shields.io/badge/Blender-.blend%20%2F%20.glb-EA7600?style=for-the-badge&logo=blender&logoColor=white" alt="Blender Export" />
    <a href="LICENSE">
      <img src="https://img.shields.io/badge/License-Apache%202.0-8B5CF6?style=for-the-badge" alt="Apache 2.0 License" />
    </a>
  </p>

  <p>
    <a href="#-highlights">Highlights</a> •
    <a href="#-asset-coverage">Asset Coverage</a> •
    <a href="#-workspaces--3d-viewer">Workspaces &amp; 3D Viewer</a> •
    <a href="#-architecture">Architecture</a> •
    <a href="#-screenshots">Screenshots</a> •
    <a href="#-quick-start">Quick Start</a> •
    <a href="#-data-sources">Data Sources</a> •
    <a href="#-cli-examples">CLI</a> •
    <a href="#-docs">Docs</a>
  </p>
</div>

---

> [!WARNING]
> **RELEASE NOTES:** Development is currently slowed down as the program basically can do everything and OpenZenless will not be moving to a mass-release system where updates are slower but there is more (and more polished) content on each update, please do not be worried about game version compatability, as the latest version (v1 and above) currently support the latest revision/patch of the game.

---

## <img src="https://raw.githubusercontent.com/bcan77/OpenZenless-assets/main/stickers/08.gif" width="48" align="absmiddle" alt="" /> Highlights

<table>
  <tr>
    <td width="50%" valign="top">
      <h4> Supporting all types of assets from characters, to literal bangboo!</h4>
      Ships with the prebuilt <strong>OZ v5 Index Snapshot</strong> (<code>assets/prebuilt_index.zip</code>) and automatic <code>Res.dat</code> bundle-hash mapping. Export a single Agent, W-Engine, Boss, or Curated Map directly from the game, ready to export!
    </td>
    <td width="50%" valign="top">
      <h4> Built-in <code>asset</code> viewer on the UI</h4>
      Allows the user to view their exported assets to verify their quality and take a look at them without needing software like Blender.
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <h4>Automatic Sorting and Categorisation</h4>
      Built on the <code>OpenZenless v5 Viewer/Indexer</code>, the UI allows the user to easily export any asset needed without searching for specific blocks, and makes for a seamless import-to-result experience. The exported files are also categorised like mass audio exports auto-sorting to their respective characters!
    </td>
    <td width="50%" valign="top">
      <h4> FlatBuffer TextMap, Subtitles &amp; Wwise Audio</h4>
      Built-in ZZZ FlatBuffer English TextMap decoder (<strong>439K+</strong> strings) unlocking real English cutscene &amp; dialogue subtitles, <strong>108+ named S/A/B-Rank W-Engines</strong> with signature owners, plus <code>AnimeWwise</code> + parallel <code>vgmstream-cli</code> WAV decoding.
    </td>
  </tr>
</table>

---

## <img src="https://raw.githubusercontent.com/bcan77/OpenZenless-assets/main/stickers/04.gif" width="42" align="absmiddle" alt="" /> Asset Coverage

Powered by the **OZ v5 Indexer** (`AnimeStudio.CLI`, `openzenless/indexer.py`, `openzenless/catalog.py`) and the prebuilt snapshot, OpenZenless supports both **PC (Windows / HoYoverse CDN)** and **Android** (including split APKs) across **9 organized categories**:

| Category | Catalog Organization | Export Outputs & Highlights |
| :--- | :--- | :--- |
| **Characters** | 65+ playable families grouping base Agents, skins, alt forms (*Soldier 0 - Anby*, *SP Billy*, *Aria Robot*), companions, attachment counts (`wpn/part`) & signature W-Engine cross-search | `.fbx` + textures, pre-rigged `.blend` & `.glb` with 60 fps baked animations & morphs, **Animations Only**, or one-click **Export Family** |
| **Bangboo** | Playable & full Bangboo rigs paired with normalized animation clips | Whole Bangboo (`.fbx` / `.glb`) & animations |
| **Monsters & Bosses** | Sorted into **Bosses**, **Elites**, and **Regular Enemies** with animation filters | Full enemy/boss models (`.fbx` / `.glb`) & combat animations |
| **NPCs** | Categorized into **Named NPCs**, **Bangboo NPCs**, **Combat / Soldier NPCs**, **Interactables & Markers**, and **Numeric / Crowd NPCs** | Full NPC rigs (`.fbx` / `.glb`) & normalized `NPC_*_Ani_*` animations |
| **W-Engines & Props** | **108+ official named W-Engines** grouped by **S-Rank / A-Rank / B-Rank** with signature owners, Belle/Wise Accessories, Items, Devices, Destructibles & categorized Prop subgroups | 3D `.fbx` / `.glb` & textures |
| **Curated Maps & Stages** | Filtered playable/overworld maps with streaming `extra_scenes` & `BaseScene` merged, separated cleanly from internal test stages | Multi-worker parallel map pipeline with resume checkpoints & combined `.glb` |
| **UI, Sprites & Spine 2D** | Collapsible folder tree covering **15 curated UI Sprite Packs** (Portraits, W-Engines, Story Comics, Namecards, Drive Discs, Stickers, Chrome, etc.), **Spine 2D Rigs**, and cleaned `Texture2D` sections | Organized PNGs, `.skel` + `.atlas` Spine bundles & split-APK-safe textures |
| **Audio (`.pck` & `.bnk`)** | Raw Wwise `AKPK` `.pck` archives and RIFF `.bnk` (`BKHD`/`DIDX`/`DATA`) SoundBanks | `AnimeWwise` (`nap.map`) auto-naming & voice grouping, embedded `.bnk` WEM extraction & parallel `.wem → .wav` decoding via `vgmstream-cli` |
| **Fonts & Game Data** | `.ttf` / `.otf` Fonts, **Cutscene & Dialogue Subtitles** (`cutscene_subtitles_en.json/.txt`, `dialogue_subtitles_en.json` + timing JSONs), **English TextMap (`textmap_en`)**, `.cloth`, `.human`, Dialogue Graphs, Level/Combat Configs & Unity Shaders | Direct indexed extraction without scanning unrelated `.blk` containers |

---

## 🎮 Workspaces & 3D Viewer

### 1. Basic Mode — Curated Asset Studio
- Collapsible tree views across all 9 categories with live search (including **Agent ↔ Signature W-Engine** matching), category sub-filters, block/attachment/animation counts, and local vs. on-demand CDN readiness status.
- One-click **Export Whole Character / Entity**, **Export Animations Only**, **Export Family**, **Export Data Pack**, optional **Include Shaders** & **Extract `.bnk` WEMs**, **View in 3D Viewer**, and **Open in Advanced Mode**.
- Compact top-bar **Source Pill** and **Manage Data Sources** dialog uniting local folders, On-Demand CDN, Android ADB, and Full PC CDN downloads.

### 2. Advanced Mode — Archive & Hex Inspector
- OpenIV-style explorer over `Blocks/`, `Audio/`, `il2cpp/Metadata/`, `Video/`, extracted split APKs, and virtual Stage/Character bookmarks.
- Inspect **Wwise `.pck` (`AKPK`)** packages and **`.bnk` SoundBanks**, dump Unity asset JSONs via `AnimeStudio.CLI.exe`, preview PNG/JPG/WebP textures, or read binaries in a **4 KB paged Hex + ASCII viewer** with `0x...` offset jumps.
- Live **Build & Environment Check** pill showing `psoversioncode`, `base` / `res` / `data` / `audio` revisions, container counts, and tool health.

### 3. Native GPU 3D Viewer
- Pure native **`QOpenGLWidget` (OpenGL 4.6 CompatibilityProfile)** with `4x` MSAA, `16x` anisotropic filtering, automatic discrete GPU PRIME offload (NVIDIA / AMD / Intel), `GL_MAX_TEXTURE_SIZE` downscaling, Wayland/XWayland GLX alignment, and automatic/manual `--safe-gl` software fallback.
- **Attached Weapons Enabled by Default**: Character weapons (`sm.is_weapon`) render automatically on model load with a live **Weapons** toolbar toggle to inspect with or without gear.
- **Accurate Toon Hair, Eyes & Materials**: Reads companion Unity `Material` JSON properties (`_AlphaClip`, `_Cutoff`, `_Blend`, `_Cull`, shader variants) so ZZZ diffuse textures packing shader masks in alpha stay crisp and opaque rather than hollow or translucent.
- **GPU Vertex-Shader Bone Skinning** (`GL_RGBA32F` bone palette) with real-time Unity `AnimationClip` playback, timeline scrubbing, and VBO software fallback on older drivers.
- **7 Game-Calibrated ZZZ Toon Shader Presets** (`assets/toon_presets/`): `Outdoors (Day)` • `Sunrise (Dawn)` • `Sunset (Dusk)` • `In-Building (Indoor)` • `Night (Neon City)` • `Overcast / Rainy` • `Studio (Agent UI)` — paired with an **Atmospheric Skybox Dome Shader**.
- **WASD Fly & Orbit Camera**:
  - `WASD` / Arrows — Move • `Q` / `C` — Down • `E` / `Space` — Up • `Shift` — Fast • `Ctrl` — Slow
  - `F` — Toggle Fly / Orbit • `R` / `Home` — Reset Camera • Toolbar toggles for **Weapons**, **Wireframe**, **Textures**, **Skybox**, **Fly Cam**, **Toon Shader**, **Culling**, and **Zoom LOD**

---

## 🔧 Architecture

```mermaid
flowchart LR
    A["Data Sources<br/>(Local PC / Android ADB / On-Demand CDN)"] --> B["OZ v5 Indexer &amp; TextMap<br/>(indexer.py + FlatBuffer + prebuilt_index.zip)"]
    B --> C["OpenZenless Core<br/>(PySide6 GUI + CLI + Catalog)"]
    C --> D["Basic Mode<br/>(9 Categories + Filters + CDN Status)"]
    C --> E["Advanced Mode<br/>(AKPK / BNK / JSON / Hex)"]
    C --> F["Native 3D Viewer<br/>(OpenGL 4.6 + GPU Skinning + Toon + Weapons)"]
    C --> G["Exporters &amp; Auto-Rigger<br/>(AnimeStudio.CLI + Blender + AnimeWwise + vgmstream)"]
    G --> H["Outputs<br/>(.blend/.glb + Subtitles + Audio WAV + Maps + 2D)"]
    H --> F
```

---

## 📸 Screenshots

<details open>
  <summary><strong>GUI Previews (Basic Mode • Native 3D Viewer • Advanced Mode • Batch Export • Game Sources)</strong></summary>

  ### Basic Mode (Curated Asset Browser, Enka Portraits & Inspector)
  ![OpenZenless Basic Mode](docs/screenshots/basic_mode.png)

  ### Native 3D Viewer (OpenGL 4.6, Toon Shaders & Weapons)
  ![OpenZenless Native 3D Viewer](docs/screenshots/viewer_3d.png)

  ### Advanced Mode (OpenIV-Style Container & Hex Inspector)
  ![OpenZenless Advanced Mode](docs/screenshots/advanced_mode.png)

  ### Batch & Pipeline Export Wizard
  ![OpenZenless Batch Export](docs/screenshots/batch_export.png)

  ### Game Sources (On-Demand CDN, Local Builds, Bulk CDN & ADB)
  ![OpenZenless Game Sources](docs/screenshots/game_sources.png)
</details>

---

## <img src="https://raw.githubusercontent.com/bcan77/OpenZenless-assets/main/stickers/10.gif" width="42" align="absmiddle" alt="" /> Quick Start

Download the latest Nightly or Stable release from [**GitHub Releases**](https://github.com/bcan77/OpenZenless/releases).

### Option A — Windows x64 Portable Launcher (`.exe`)
Download `OpenZenless-*-x86_64.exe` and double-click to launch:
- Self-extracting native Win32 launcher that auto-provisions an isolated Python virtual environment, installs dependencies (`PySide6`, `PyOpenGL`, `Pillow`, `zstandard`), and runs `AnimeStudio.CLI.exe` **natively without Wine**.
- Built-in launcher flags (from Command Prompt / PowerShell):
  - `--safe-gl` — Force software OpenGL rendering if your GPU driver fails to initialize GL contexts
  - `--repair` — Re-extract the application payload and rebuild the local virtual environment
  - `--setup-only` — Provision environment & exit
  - `--console` — Attach a live diagnostic console window

### Option B — Linux x86_64 AppImage (`.AppImage`)
```bash
chmod +x OpenZenless-*-x86_64.AppImage

# Launch GUI (auto-bootstraps user-space venv under ~/.local/share/openzenless/venv on first run)
./OpenZenless-*-x86_64.AppImage

# Or run CLI commands directly
./OpenZenless-*-x86_64.AppImage setup-tools --check
./OpenZenless-*-x86_64.AppImage version
```
> Tested across **Ubuntu / Debian** (even without `python3-venv` or `pip`), **Fedora**, **Arch / CachyOS**, **SteamOS / Steam Deck**, and **Wayland / X11** (auto-selects `xcb` + `PYOPENGL_PLATFORM=glx` when XWayland is available).

### Option C — Run from Source (Linux, Windows, macOS)
```bash
# Linux / macOS
./run.sh

# Windows (auto-discovers Python, filters WindowsApps stubs, bootstraps uv/venv + VC++ runtime check)
run.bat
```

<details>
  <summary><strong>Portable Toolchain &amp; Automatic Provisioning</strong></summary>

  OpenZenless automatically provisions required extractors on demand (or interactively via the **Tools &amp; Dependencies** dialog / `./run.sh setup-tools --all`) into `~/.local/share/openzenless/tools/` (`%LOCALAPPDATA%\OpenZenless\tools\` on Windows):

  | Tool | Auto-Installed? | Used For |
  | :--- | :--- | :--- |
  | `AnimeStudio.CLI.exe` | Yes *(self-contained `win-x64`, patched `SeparateMesh` &amp; `bonePathHash` support)* | `.blk` indexing, meshes, textures, animations &amp; shaders |
  | `Wine WoW64` / Native | Yes *(Linux x86_64)* / Native on Windows | Running `AnimeStudio.CLI.exe` cleanly on Linux |
  | `.NET 9 SDK` (`dotnet`) | Yes *(official `dotnet-install`)* | Optional source builds of `AnimeStudio.CLI` |
  | `AnimeWwise` (`nap.map`) | Yes *(GitHub archive fallback)* | Auto-naming &amp; grouping extracted Wwise voice/music/SFX |
  | `vgmstream-cli` | Yes *(official GitHub release)* | Parallel `.wem → .wav` audio decoding |
  | `adb` (Platform-Tools) | Yes *(official Google zip)* | Pulling ZZZ builds over USB or Wireless ADB |
  | `blender` *(optional)* | Yes *(portable Blender LTS on x64)* | Generating rigged `.blend` &amp; animated `.glb` exports |
  | `x86_64-w64-mingw32-g++` *(optional)* | System package | Compiling native `AnimeStudio.ACL.ZZZV2.dll` for ACL animations |
</details>

---

## 📂 Data Sources

Open **Manage Data Sources** on first launch (or click the top-bar source pill anytime) to choose how OpenZenless feeds your exports:

1. **Targeted On-Demand CDN (Zero Full Install Required)** — Uses the bundled **OZ v5 Prebuilt Index** and fetches only the exact `.blk` / `.pck` dependencies needed when you export a Character, W-Engine, Map, Subtitle pack, or Audio bank.
2. **Pull from Android Phone (USB or Wireless ADB)** — Auto-installs `adb` if needed, detects `com.HoYoverse.Nap` / `com.miHoYo.Nap`, streams files with live speed/ETA progress, pulls split APKs, and unpacks base `.blk` containers from `split_UnityDataAssetPack.apk`. *(See the [Mobile Extraction Guide](docs/MOBILE_EXTRACTION.md) for Shizuku/Android 13–15 steps.)*
3. **Download PC Build from HoYoverse CDN** — Queries live **Global** (`nap_global`) or **CN** (`nap_cn`) Sophon manifests with selectable profiles (`assets`, `blocks`, `full`), optional voice languages (`en-us`, `ja-jp`, `zh-cn`, `ko-kr`), MD5 chunk verification, and resume checkpoints.
4. **Use an Existing Local Android or PC Install** — Point directly to `com.HoYoverse.Nap/files/`, `ZenlessZoneZero Game/`, or `StreamingAssets/` *(see [PC Copy Guide](docs/PC_GUIDE.md))*, with incremental `.blk` state tracking and automatic `validate_and_repair_indexes()` recovery.

---

## 💻 CLI Examples

```bash
# Check OS, display backend, Python deps & external tools — or install all portable tools
./run.sh setup-tools --check
./run.sh setup-tools --all

# Inspect ZZZ build revisions, container counts & validate/repair OZ indexes without rescanning
./run.sh version
./run.sh index --validate

# Query live HoYoverse CDN sizes or pull only the blocks needed for one character/map
./run.sh download-pc --info
./run.sh download-pc --target Avatar_Female_Size03_Sunbringer --dest ~/OpenZenless_ZZZ_CDN

# Pull from an Android device over ADB
./run.sh pull-phone --dest ~/OpenZenless_ZZZ_Android

# Export pre-rigged character / animations / W-Engine / boss / curated map (.fbx + Blender .glb + .blend)
./run.sh export character --name Avatar_Female_Size03_Sunbringer --glb --out-dir ./Exports
./run.sh export animations --name Avatar_Female_Size03_Sunbringer --out-dir ./Exports
./run.sh export weapon --name Weapon_S_1191 --glb --out-dir ./Exports
./run.sh export monster --name Monster_NotoriousPompey --glb --out-dir ./Exports
./run.sh export map --name FortuneHIA --workers 4 --out-dir ./Exports

# Export English Cutscene/Dialogue Subtitles, full TextMap EN JSON, UI Sprites, Spine 2D & Wwise Audio
./run.sh export data --name subtitles --out-dir ./Exports
./run.sh export data --name textmap_en --out-dir ./Exports
./run.sh export spine --name SpineRigName --out-dir ./Exports
./run.sh export sprites --name portraits --out-dir ./Exports
./run.sh export fonts --out-dir ./Exports
./run.sh export audio --wav --out-dir ./Exports
```

<details>
  <summary><strong>Environment Variables</strong></summary>

  | Variable | Default | Description |
  | :--- | :--- | :--- |
  | `ZZZ_GAME_ROOT` | Saved config (`~/.config/openzenless` / `%APPDATA%\OpenZenless`) | Override ZZZ PC or Android build root path |
  | `ZZZ_FINAL_OUTPUT` | `~/OpenZenless_Output` | Default destination folder for exports & 3D Viewer scanning |
  | `ZZZ_BLK_EXPLORER_CACHE` | `~/.local/share/openzenless/cache` | Cache directory for OZ v5 asset maps, TextMap names & previews |
  | `ANIMESTUDIO_CLI` | Auto-detected in portable `tools/` | Explicit path override for `AnimeStudio.CLI.exe` |
  | `OPENZENLESS_AUTO_CDN_PULL` | `1` | Set to `0` to disable automatic on-demand HoYoverse CDN block pulls |
  | `OPENZENLESS_CDN_REGION` | `global` | HoYoverse CDN region (`global` or `cn`) |
  | `OPENZENLESS_GPU` | Auto discrete GPU PRIME offload | Set to `igpu`, `cpu`, `0`, or `off` to disable discrete GPU offload |
  | `OPENZENLESS_SAFE_GL` | `0` | Set to `1` to force software OpenGL rendering (`QT_OPENGL=software`) |
  | `OPENZENLESS_WAYLAND` | Auto XWayland (`xcb`) when X11 is active | Set to `1` to force native Wayland Qt backend |
  | `OPENZENLESS_WORKERS` | Auto | Override concurrent indexer/exporter worker count |
  | `OPENZENLESS_MAX_TEX_DIM` | Auto | Clamp maximum texture dimension uploaded to the 3D Viewer |
  | `OPENZENLESS_MAX_BAKED_ANIMS` | `16` | Maximum animation Actions baked per Blender character export |
  | `OPENZENLESS_NO_AUTO_INSTALL` | `0` | Set to `1` to skip automatic venv package provisioning on startup |
</details>

---

## 📚 Docs

- **[GUI Guide](docs/GUI.md)** — Walkthrough of Basic Mode, Advanced Mode, 3D Viewer, Batch Export & shortcuts (`Ctrl+F`, `Ctrl+E`, `F5`)
- **[CLI Reference](docs/CLI.md)** — Full command reference for `gui`, `version`, `inspect`, `unpack-pck`, `scan-blk`, `pull-phone`, `download-pc`, `setup-tools`, `index` & `export`
- **[Mobile (Android) Extraction Guide](docs/MOBILE_EXTRACTION.md)** — Pulling `com.HoYoverse.Nap` via built-in ADB, manual ADB, or Shizuku
- **[PC Copy Guide](docs/PC_GUIDE.md)** — Using OpenZenless directly with a Windows PC installation of ZZZ
- **[Brand Assets](assets/README.md)** — Logos and header image specifications

---

## 🙏 Credits & Legal

- Powered by community tooling including **AnimeStudio**, **AnimeWwise**, **vgmstream**, **Blender**, and **PySide6 / PyOpenGL**.
- **License:** Distributed under the [Apache License 2.0](LICENSE).
- **Disclaimer:** OpenZenless is an independent, fan-made tool for viewing and exporting assets from your own copy of *Zenless Zone Zero*. It is not affiliated with, endorsed by, or associated with HoYoverse / miHoYo. All game assets remain the property of their respective copyright holders.
