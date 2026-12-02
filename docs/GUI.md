# OpenZenless GUI Guide

## Top Chrome & Mode Tabs
- **Basic | Advanced | 3D Viewer**: Switch between the curated asset browser, the OpenIV-style raw archive/hex/CLI inspector, and the native OpenGL 4.6 3D Viewer.
- **Export... (`Ctrl+E`)**: Open the Batch & Pipeline Export wizard across Characters, Animations Only, Monsters & Bosses, NPCs, W-Engines & Props, Curated Maps, Raw Stages, UI Sprite Packs, Spine 2D Rigs, Game Data Packs (`subtitles`, `textmap_en`, `.cloth`, `.human`, Shaders), Fonts, Custom Asset Types, Wwise Audio, or Full Export.
- **`☰` Sandwich Menu**:
  - **Game Sources...**: Configure On-Demand HoYoverse CDN or a Local PC/Android folder cleanly, with a **`☰`** menu inside for Bulk CDN Download, Phone ADB Import, Detected Builds, and Tools & Dependencies.
  - **Rebuild / Validate Asset Map...**: Choose **Incremental Refresh**, **Full Rescan**, or non-destructive **Validate & Repair Indexes**.
  - **Tools & Dependencies...**: Inspect and auto-install portable `AnimeStudio.CLI`, `Wine`, `.NET 9`, `AnimeWwise`, `vgmstream-cli`, `ADB`, and `Blender`.
  - **Output Folder...**: Change the destination root scanned for exports and `.glb` models.
  - **Quick Guide (F1)**: Opens the concise built-in 5-step walkthrough & keyboard shortcut card.
  - **Documentation & Guides...**: Browse `Quick Guide`, `Overview`, `GUI Guide`, `CLI Reference`, `PC Guide`, and `Mobile ADB` in a tabbed viewer.
  - **Auto Error Reporting**: Toggle automatic capture & reporting prompts for uncaught Python/worker/fatal Qt errors (enabled by default).
  - **Report Bug & Crash Logs...**: Inspect saved redacted crash logs (home paths and OS usernames are scrubbed automatically), copy Markdown reports, or open a pre-filled GitHub Issue with one click.
  - **About OpenZenless**: Displays active build and environment info.

## Bottom Status Bar
- Left side displays active operation status and progress.
- Right side holds compact clickable status pills:
  - **Source Pill** (e.g., `Android • 5,859 .blk +CDN` or `CDN (GLOBAL) • On-Demand`): Click to open **Game Sources**; hover for Unity version, `res_revision`, and build details.
  - **Tools Pill** (`● CLI+Wine` / `● CLI Ready` / `● CLI Missing` / `● Wine Missing`): Click to open **Tools & Dependencies**.
  - **Version Tag**: Displays the running OpenZenless version.

## Basic Mode (`Ctrl+F` focuses category search)
1. Pick any of the **9 Categories**:
   - **Characters** (multi-level families grouping base Agents, skins, alt forms, personas like **Sunbringer(s)**, companions, attachment counts, and signature W-Engine search; auto-supports ZZZ 3.4+ `Res.dat` schemas)
   - **Bangboo**
   - **Monsters & Bosses** (Boss / Elite / Regular Enemy / Animated filters)
   - **NPCs** (Named / Bangboo / Combat / Interactables & Markers / Numeric filters)
   - **W-Engines & Props** (108+ official named S/A/B-Rank W-Engines with owners, Belle/Wise Accessories, Items, Devices, Destructibles & Game Props)
   - **Curated Maps** (playable/overworld maps vs streaming/combat/zero/minigame filters)
   - **UI, Sprites & Spine 2D** (collapsible folders for 15 curated UI Sprite Packs, Spine 2D Rigs & Texture2D Sections)
   - **Audio** (`.pck` archives and lazy `AnimeWwise` mapped voice/BGM groups)
   - **Fonts & Game Data** (`Fonts`, `subtitles`, `textmap_en`, `cloth_configs`, `human_configs`, `story_graphs`, `game_configs`, `shaders`)
2. Use the search bar + type filter dropdown to narrow entries. Circular character/W-Engine portraits and official element/specialty/rank metadata load asynchronously from the local Enka Network CDN cache (`~/.local/share/openzenless/cache/portraits/`).
3. The slim right inspector shows the hero portrait card, Rank/Element/Specialty badges, a 2×2 metric grid (`Meshes`, `Animations`, on-disk `.blk` size, and `Signature W-Engine` / `Owner` / `Sectors`), Lv.1 base stats, export readiness, and **3D Viewer** / **Export** actions (with safe **Cancel** during runs).

## Advanced Mode (`Ctrl+F` filters table, `F5` refreshes)
1. Browse `Blocks/`, `Audio/`, `il2cpp/Metadata/`, `Video/`, extracted APKs, or Stage/Character virtual bookmarks on the left.
2. Select items in the center table (`Backspace` goes up a level, `Enter` or double-click opens/previews):
   - **`.pck` (`AKPK`) & `.bnk` (`BKHD`)**: Browse embedded `.bnk` and `.wem` audio streams directly.
   - **`.blk`**: Dump Unity asset JSONs via `AnimeStudio.CLI.exe` and preview decoded `Texture2D`/`Sprite` images.
   - **Text/JSON/Images/Binaries**: Inspect text/JSON, visual previews, or a **4 KB paged Hex Viewer** with `0x...` offset jump.

## Native 3D Viewer Mode (`Ctrl+F` filters `.glb` catalog)
- Embedded hardware-accelerated **`QOpenGLWidget` (OpenGL 4.6 CompatibilityProfile)** with GPU vertex-shader bone skinning — zero external HTTP server or browser engine.
- **Single Top Toolbar & `Scene ▾` Menu**:
  - **Direct Controls**: **Toon**, **Lighting Preset** (7 calibrated ZZZ `WeatherConfig`/LUT presets), **Skybox**, **Textures**, **Wire**, **Fly (`F`)**, **Skeleton**, **Weapons** (shown when attached), **Reset**, and **Screenshot** (PNG export). Active checkable toggles glow amber.
  - **`Scene ▾` Menu**: **Open `.glb` / `.obj`...**, **Load `.anim`...**, **Refresh Catalog**, **Output Folder...**, checkable **Distance Culling** & **Zoom LOD (Low VRAM)** toggles, and **Unload Scene**.
  - **Fly Cam (`F`)**: `WASD`/Arrows to move, `Q`/`C` down, `E`/`Space` up, `Shift` fast, `Ctrl` slow, `R`/`Home` reset camera.
  - **Animation Strip**: Automatically appears at the bottom of the viewport when `.anim` clips are available to play and scrub.
