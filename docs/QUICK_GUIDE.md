# OpenZenless Quick Guide

A 60-second walkthrough of the essentials so you can browse, preview in 3D, and export **Zenless Zone Zero** assets right away.

---

## 1. Pick a Game Source (`☰ → Game Sources...` or bottom-right pill)
- **On-Demand CDN (Zero-Install):** Start immediately with **0 GB upfront**. Browse the full catalog and let OpenZenless automatically download only the exact `.blk` containers needed for what you export.
- **Local PC / Android Build:** Point **Workspace** to your `ZenlessZoneZero Game/` folder (PC) or pulled `com.HoYoverse.Nap/files/` folder (Android).
- **Bulk Download & Phone ADB:** Open the **`☰`** menu inside **Game Sources** to access **Bulk HoYoverse CDN Download**, **Android Phone (USB / Wi-Fi ADB)**, auto-detected builds, and **Tools & Dependencies**.

## 2. Browse & Inspect in Basic Mode
- Pick any of the **9 categories** on the left (**Characters**, **Bangboo**, **Monsters & Bosses**, **NPCs**, **W-Engines & Props**, **Curated Maps**, **UI, Sprites & Spine 2D**, **Audio**, **Fonts & Game Data**).
- Press **`Ctrl+F`** to filter by name, ID, skin, or signature W-Engine, and refine with the category dropdown.
- Circular portraits (with local/bundled fallbacks for Proxies, ZZZ 3.4+ Agents, and Storyteller/upcoming models), rank/element/specialty badges, Lv.1 stats, dependency `.blk` disk sizes, and export readiness load automatically in the right inspector.
- Click the **Source Pill** or **Tools Pill** in the bottom status bar anytime for quick environment status & setup.
- Unexpected crashes or worker failures are automatically scrubbed of local paths/usernames and saved via **Auto Error Reporting** (`☰ → Report Bug & Crash Logs...`) with one-click GitHub Issue submission.

## 3. Export Assets
- **Single-Item Export:** Select an item in **Basic Mode** and click the primary amber action button (e.g. **Export Character**, **Export Map (GLB)**, **Export 3D Model**, **Unpack `.pck` Audio**).
- **Batch / Pipeline Export (`Export...` or `Ctrl+E`):** Export multiple characters, animations, curated maps, raw stages, data packs (`subtitles`, `textmap_en`, `.cloth`, `.human`, shaders), fonts, voices, or a full export.
- Active exports stream live progress logs and can be stopped cleanly via **Cancel**.

## 4. Native 3D Viewer
- Click **3D Viewer** on the top tab bar (or click the **3D Viewer** button on any Basic Mode model to jump straight in).
- **Top Toolbar Controls:** **Toon** shader toggle + calibrated **Lighting Preset**, **Skybox**, **Textures**, **Wire**, **Fly** (`F`), **Skeleton**, **Weapons** (shown when attached), **Reset**, and **Screenshot** (PNG export). Active toggles glow **amber**.
- **`Scene ▾` Menu:** Open external `.glb`/`.obj` files, load `.anim` clips, refresh catalog, switch Output Folder, toggle Distance Culling / Zoom LOD, or unload a scene to free RAM/VRAM.
- **Animation Strip:** Appears at the bottom when `.anim` clips exist so you can play and scrub animations.
- **Camera Controls:** Drag to orbit/look • Scroll to zoom • **`F`** toggles **Fly Cam** (`WASD`/Arrows move, `Q`/`E` down/up, `Shift` fast, `Ctrl` slow) • **`R`** or **`Home`** resets framing.

## 5. Advanced Mode & Shortcuts
- Switch to **Advanced** to inspect raw directories, `.pck` (`AKPK`) / `.bnk` (`BKHD`) audio archives, `.blk` asset dumps, visual texture previews, and a paged Hex Viewer.

| Shortcut | Action |
|---|---|
| `F1` | Open this **Quick Guide** |
| `Ctrl+F` | Focus search in the active tab (**Basic**, **Advanced**, or **3D Viewer**) |
| `Ctrl+E` | Open **Batch & Pipeline Export** |
| `F5` | Refresh current directory & status bar |
| `Enter` / `Double-Click` | Open folder, `.pck`, `.bnk`, or inspect `.blk` (**Advanced**) |
| `Backspace` | Go up one folder / container (**Advanced**) |
| `F` | Toggle **Fly Cam** (**3D Viewer**) |
| `R` / `Home` | **Reset Camera** (**3D Viewer**) |
