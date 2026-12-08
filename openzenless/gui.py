"""PySide6 OpenIV-style desktop GUI for OpenZenless."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

from . import __version__, catalog, cdn_downloader, config as cfg, error_reporting, portraits, vfx
from .adb_import import (
    adb_connect_wireless,
    detect_remote_files_dir,
    detect_zzz_package,
    find_adb,
    list_adb_devices,
    pull_from_phone,
)
from .cdn_downloader import (
    DOWNLOAD_PROFILES,
    REGIONS,
    VOICE_LANGS,
)
from .containers import detect_magic, format_hex_dump, human_size, parse_akpk, parse_bnk, scan_blk_json
from .exporters import (
    cancel_active_exports,
    collect_entry_required_blks,
    collect_map_required_blks,
    export_audio_entries,
    export_audio_pck,
    export_blk_asset_types,
    export_character_animations_only,
    export_character_effects,
    export_character_family,
    export_character_full,
    export_data_pack,
    export_entity_animations_only,
    export_entity_full,
    export_fonts,
    export_full_game,
    export_game_shaders,
    export_map_lights,
    export_scene_effects,
    export_scene_map,
    export_spine_rig,
    export_texture_section,
    export_ui_sprite_group,
    export_vfx_prefab,
    reset_export_cancel,
    scan_audio_groups,
)
from .indexer import (
    build_asset_map,
    ensure_prebuilt_index_loaded,
    has_asset_map,
    invalidate_index_cache,
    load_character_index,
    load_character_names,
    load_curated_map_index,
    load_oz_character_index,
    load_oz_entities_index,
    load_oz_map_index,
    load_oz_media_index,
    load_stage_index,
    load_texture_sections,
    validate_and_repair_indexes,
)
from .tools import (
    ensure_adb,
    ensure_blender,
    ensure_extractor_tools,
    ensure_vgmstream,
    get_environment_status,
)
try:
    from .viewer3d import NativeViewerWidget
    _VIEWER_IMPORT_ERR = ""
except Exception as _viewer_exc:
    NativeViewerWidget = None  # type: ignore
    _VIEWER_IMPORT_ERR = str(_viewer_exc)


def launch_gui(root_path: Path):
    from PySide6.QtCore import QObject, QSize, Qt, QThread, QUrl, Signal
    from PySide6.QtGui import QAction, QColor, QDesktopServices, QFont, QGuiApplication, QIcon, QKeySequence, QPainter, QPainterPath, QPixmap, QShortcut
    from PySide6.QtWidgets import (
        QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout,
        QFrame, QGridLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
        QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox, QPlainTextEdit,
        QProgressBar, QPushButton, QSizePolicy, QSpinBox, QSplitter, QStackedWidget,
        QStatusBar, QTableWidget, QTableWidgetItem, QTabWidget, QTextBrowser,
        QToolButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
    )

    def _fit_to_screen(widget, pref_w: int, pref_h: int):
        scr = QGuiApplication.primaryScreen()
        if scr is not None:
            avail = scr.availableGeometry()
            w = min(pref_w, max(480, int(avail.width() * 0.94)))
            h = min(pref_h, max(400, int(avail.height() * 0.92)))
        else:
            w, h = pref_w, pref_h
        widget.resize(w, h)

    _detached_threads: list[QThread] = []

    def _retire_thread(th: QThread | None, wait_ms: int = 5000):
        if th is None or not th.isRunning():
            return
        th.wait(wait_ms)
        if th.isRunning():
            try:
                th.setParent(None)
            except Exception:
                pass
            _detached_threads.append(th)
            th.finished.connect(lambda t=th: _detached_threads.remove(t) if t in _detached_threads else None)

    class _PortraitSignals(QObject):
        catalog_ready = Signal(object)
        image_ready = Signal(str, str)

    class _ErrorReportSignals(QObject):
        report_ready = Signal(dict)

    def _esc(val: object) -> str:
        return str(val or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    def _make_circle_pixmap(pix: QPixmap, size: int, ring_color: str = "#f59e0b", fill_bg: str = "#111622") -> QPixmap:
        out = QPixmap(size, size)
        out.fill(Qt.transparent)
        p = QPainter(out)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        margin = 1.5
        rect_f = float(size) - 2.0 * margin
        clip_path = QPainterPath()
        clip_path.addEllipse(margin, margin, rect_f, rect_f)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(fill_bg))
        p.drawPath(clip_path)
        if not pix.isNull():
            scaled = pix.scaled(size, size, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
            sx = max(0, (scaled.width() - size) // 2)
            sy = max(0, (scaled.height() - size) // 2)
            p.save()
            p.setClipPath(clip_path)
            p.drawPixmap(0, 0, scaled, sx, sy, size, size)
            p.restore()
        pen = p.pen()
        c = QColor(ring_color)
        pen.setColor(c if c.isValid() else QColor("#f59e0b"))
        pen.setWidthF(1.75)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(2, 2, size - 4, size - 4)
        p.end()
        return out

    def _make_fallback_avatar(label: str, size: int, accent: str = "#f59e0b") -> QPixmap:
        words = [w for w in str(label or "?").replace("_", " ").replace("-", " ").split() if w and w[0].isalnum()]
        if len(words) >= 2:
            mono = (words[0][0] + words[1][0]).upper()
        elif words:
            mono = words[0][:2].upper()
        else:
            mono = "?"
        out = QPixmap(size, size)
        out.fill(Qt.transparent)
        p = QPainter(out)
        p.setRenderHint(QPainter.Antialiasing, True)
        bg_c = QColor(accent)
        if not bg_c.isValid():
            bg_c = QColor("#f59e0b")
        dark_fill = QColor(bg_c)
        dark_fill.setAlpha(42)
        p.setBrush(dark_fill)
        pen = p.pen()
        pen.setColor(bg_c)
        pen.setWidthF(1.75)
        p.setPen(pen)
        p.drawEllipse(2, 2, size - 4, size - 4)
        p.setFont(QFont("Inter, Segoe UI, sans-serif", max(8, int(size * 0.34)), QFont.Bold))
        p.setPen(bg_c.lighter(135))
        p.drawText(out.rect(), Qt.AlignCenter, mono)
        p.end()
        return out

    DARK_QSS = """
    QMainWindow, QWidget, QDialog {
        background-color: #0d1017; color: #e5e9f0;
        font-family: "Inter", "Segoe UI", "Noto Sans", sans-serif; font-size: 12px;
    }
    QLabel { background: transparent; color: #e5e9f0; }
    #headerBanner {
        background-color: #131722;
        border-bottom: 1px solid #22293a;
    }
    QFrame#modeTabs {
        background-color: #0a0d13;
        border: 1px solid #232b3e;
        border-radius: 9px;
        padding: 2px;
    }
    QPushButton#modeBtn {
        background-color: transparent; border: none; border-radius: 7px;
        padding: 5px 15px; color: #94a3b8; font-weight: 600; font-size: 12px;
    }
    QPushButton#modeBtn:hover { color: #e2e8f0; background-color: #161c2a; }
    QPushButton#modeBtn:checked {
        background-color: #223049; color: #ffffff;
    }
    QToolButton#menuBtn {
        background-color: #1b2232; border: 1px solid #2b3449; border-radius: 7px;
        padding: 4px 10px; color: #cbd5e1; font-weight: 700; font-size: 14px;
    }
    QToolButton#menuBtn:hover { background-color: #252f44; border-color: #f59e0b; color: #ffffff; }
    QToolButton#menuBtn::menu-indicator { image: none; width: 0px; }
    QMenu {
        background-color: #151a26; border: 1px solid #2c364d; border-radius: 8px;
        padding: 5px; color: #e5e9f0;
    }
    QMenu::item { padding: 6px 20px 6px 12px; border-radius: 5px; }
    QMenu::item:selected { background-color: #26354d; color: #ffffff; }
    QMenu::separator { height: 1px; background: #242c3f; margin: 4px 8px; }
    QMenu::indicator {
        width: 13px; height: 13px; border-radius: 3px;
        border: 1px solid #475569; background-color: #090c12;
        margin-left: 6px;
    }
    QMenu::indicator:checked {
        background-color: #f59e0b; border-color: #fbbf24;
    }
    QPushButton#statusPill {
        background-color: #192030; border: 1px solid #283248; border-radius: 9px;
        padding: 2px 10px; color: #cbd5e1; font-size: 11px; font-weight: 600;
    }
    QPushButton#statusPill:hover { border-color: #f59e0b; color: #fde68a; background-color: #212a3e; }
    QLabel#statusVerLbl {
        color: #64748b; font-size: 11px; padding: 0 4px;
    }
    QLineEdit, QComboBox, QSpinBox {
        background-color: #090c12; border: 1px solid #262f42; border-radius: 6px;
        padding: 5px 10px; color: #e5e9f0; min-height: 20px;
    }
    QLineEdit:focus, QComboBox:focus, QSpinBox:focus { border-color: #f59e0b; }
    QComboBox QAbstractItemView {
        background-color: #141822; border: 1px solid #2b3344; color: #e5e9f0;
        selection-background-color: #26354d; selection-color: #ffffff;
    }
    QSpinBox::up-button, QSpinBox::down-button {
        background-color: #1e2433; border-left: 1px solid #2b3344; width: 18px;
    }
    QSpinBox::up-button:hover, QSpinBox::down-button:hover { background-color: #283044; }
    QCheckBox { spacing: 8px; color: #e5e9f0; }
    QCheckBox:disabled { color: #5b6478; }
    QCheckBox::indicator {
        width: 15px; height: 15px; border-radius: 4px;
        border: 1px solid #475569; background-color: #090c12;
    }
    QCheckBox::indicator:hover { border-color: #f59e0b; }
    QCheckBox::indicator:checked {
        background-color: #f59e0b; border-color: #fbbf24;
    }
    QCheckBox::indicator:disabled {
        border-color: #222736; background-color: #141822;
    }
    QPushButton {
        background-color: #1a2130; border: 1px solid #2c364c; border-radius: 7px;
        padding: 5px 12px; color: #e5e9f0; font-weight: 500;
    }
    QPushButton:hover { background-color: #242d42; border-color: #f59e0b; }
    QPushButton:pressed { background-color: #141925; }
    QPushButton#viewerBtn { padding: 4px 8px; font-size: 11px; }
    QToolButton#sceneMenuBtn {
        background-color: #1a2130; border: 1px solid #2c364c; border-radius: 7px;
        padding: 4px 9px; color: #cbd5e1; font-size: 11px; font-weight: 600;
    }
    QToolButton#sceneMenuBtn:hover { background-color: #242d42; border-color: #f59e0b; color: #ffffff; }
    QToolButton#sceneMenuBtn::menu-indicator { image: none; width: 0px; }
    QPushButton:checked {
        background-color: #2c2212; border: 1px solid #f59e0b;
        color: #fde68a; font-weight: 700;
    }
    QPushButton:checked:hover {
        background-color: #3a2c16; border-color: #fbbf24; color: #ffffff;
    }
    QPushButton:disabled { color: #5b6478; background-color: #131722; border-color: #1f2534; }
    QPushButton#primaryBtn {
        background-color: #f59e0b; border: 1px solid #fbbf24; color: #0f1117; font-weight: 700;
    }
    QPushButton#primaryBtn:hover { background-color: #fbbf24; }
    QGroupBox {
        border: 1px solid #232b3e; border-radius: 7px; margin-top: 8px; padding-top: 10px;
        font-weight: 600; color: #9ca3af;
    }
    QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; }
    QFrame#sourceCard {
        background-color: #131722; border: 1px solid #262e42; border-radius: 8px;
    }
    QFrame#sourceCard:hover { border-color: #f59e0b; }
    QFrame#detailHero {
        background-color: #131824; border: 1px solid #253047; border-radius: 10px;
    }
    QFrame#statCard {
        background-color: #111622; border: 1px solid #1f2739; border-radius: 8px;
    }
    QLabel#badgePill {
        border-radius: 5px; padding: 2px 7px; font-size: 10px; font-weight: 700;
    }
    QTreeWidget, QListWidget, QTableWidget, QPlainTextEdit, QTextBrowser {
        background-color: #0a0d13; border: 1px solid #1f2636; border-radius: 7px;
        alternate-background-color: #10141d; gridline-color: #1a202e;
        selection-background-color: #24334d; selection-color: #ffffff;
    }
    QListWidget::item, QTreeWidget::item { padding: 3px 4px; }
    QHeaderView::section {
        background-color: #151a26; color: #94a3b8; border: none;
        border-right: 1px solid #1f2636; border-bottom: 1px solid #1f2636;
        padding: 6px 10px; font-weight: 600;
    }
    QTabWidget::pane { border: 1px solid #1f2636; border-radius: 7px; background-color: #0a0d13; }
    QTabBar::tab {
        background-color: #131722; color: #94a3b8; padding: 7px 14px;
        border: 1px solid #1f2636; border-bottom: none; border-top-left-radius: 7px; border-top-right-radius: 7px;
        margin-right: 2px;
    }
    QTabBar::tab:selected { background-color: #0a0d13; color: #f59e0b; font-weight: 600; }
    QStatusBar {
        background-color: #111520; border-top: 1px solid #22293a; color: #94a3b8;
        padding: 2px 6px; font-size: 11px;
    }
    QStatusBar::item { border: none; }
    QScrollBar:vertical { background: #0a0d13; width: 9px; border-radius: 4px; }
    QScrollBar::handle:vertical { background: #293246; border-radius: 4px; min-height: 24px; }
    QScrollBar::handle:vertical:hover { background: #475569; }
    QScrollBar:horizontal { background: #0a0d13; height: 9px; border-radius: 4px; }
    QScrollBar::handle:horizontal { background: #293246; border-radius: 4px; min-width: 24px; }
    QScrollBar::handle:horizontal:hover { background: #475569; }
    """

    class BlkInspectWorker(QThread):
        finished_ok = Signal(str, list, str)
        failed = Signal(str)

        def __init__(self, blk_path: Path):
            super().__init__()
            self.blk_path = blk_path

        def run(self):
            try:
                _dir, rows, log_text = scan_blk_json(self.blk_path)
                self.finished_ok.emit(str(self.blk_path), rows, log_text)
            except Exception as exc:
                self.failed.emit(str(exc))

    class AssetConvertWorker(QThread):
        finished_ok = Signal(str, str)
        failed = Signal(str)

        def __init__(self, blk_path: Path, asset_type: str, asset_name: str):
            super().__init__()
            self.blk_path = blk_path
            self.asset_type = asset_type
            self.asset_name = asset_name

        def run(self):
            try:
                if not cfg.can_run_cli():
                    self.failed.emit("AnimeStudio.CLI.exe or Wine runtime is not available.")
                    return
                out_dir = cfg.CACHE_DIR / "blk_convert" / self.blk_path.stem / self.asset_type
                out_dir.mkdir(parents=True, exist_ok=True)
                for ext in (".png", ".tga", ".fbx", ".wav", ".ogg", ".txt", ".bytes"):
                    cand = list(out_dir.rglob(f"{self.asset_name}{ext}"))
                    if cand:
                        self.finished_ok.emit(str(cand[0]), "cached")
                        return
                env = cfg.build_cli_env()
                cmd = cfg.build_cli_cmd([
                    cfg.to_cli_path(self.blk_path),
                    cfg.to_cli_path(out_dir),
                    "--game", "ZZZ",
                    "--types", self.asset_type,
                    "--names", self.asset_name,
                    "--group_assets", "ByType",
                    "--export_type", "Convert",
                ])
                proc = subprocess.run(
                    cmd, cwd=cfg.CLI_DIR, env=env, capture_output=True, text=True,
                    encoding="utf-8", errors="replace", timeout=180,
                    **cfg.subprocess_no_window_kwargs(),
                )
                files = [p for p in out_dir.rglob("*") if p.is_file() and self.asset_name.lower() in p.stem.lower()]
                if not files:
                    files = [p for p in out_dir.rglob("*") if p.is_file()]
                if not files:
                    self.failed.emit(f"No converted output (rc={proc.returncode}):\n{proc.stdout[-800:]}")
                    return
                self.finished_ok.emit(str(files[0]), proc.stdout[-800:])
            except Exception as exc:
                self.failed.emit(str(exc))

    class BatchExportWorker(QThread):
        log_line = Signal(str)
        finished_rc = Signal(int)
        failed = Signal(str)

        def __init__(self, fn):
            super().__init__()
            self.fn = fn

        def run(self):
            try:
                rc = self.fn(lambda line: self.log_line.emit(line))
                self.finished_rc.emit(int(rc or 0))
            except Exception as exc:
                self.failed.emit(str(exc))

    class AssetMapWorker(QThread):
        progress = Signal(int, str)
        log_line = Signal(str)
        finished_ok = Signal(dict)
        failed = Signal(str)

        def __init__(self, game_root: Path):
            super().__init__()
            self.game_root = game_root
            self.cancel_event = threading.Event()

        def run(self):
            try:
                if not cfg.CLI_EXE.is_file() or not cfg.NAP_MAP_FILE.is_file():
                    ensure_extractor_tools(
                        log_cb=lambda line: self.log_line.emit(line),
                        progress_cb=lambda pct, msg: self.progress.emit(min(pct, 25), msg),
                    )
                manifest = build_asset_map(
                    self.game_root,
                    log_cb=lambda line: self.log_line.emit(line),
                    progress_cb=lambda pct, msg: self.progress.emit(pct, msg),
                    cancel_event=self.cancel_event,
                )
                self.finished_ok.emit(manifest)
            except Exception as exc:
                self.failed.emit(str(exc))

    class AssetMapDialog(QDialog):
        def __init__(self, game_root: Path, parent=None):
            super().__init__(parent)
            self.game_root = game_root
            self.setWindowTitle("OpenZenless — Building Asset Map")
            _fit_to_screen(self, 680, 420)
            lay = QVBoxLayout(self)
            lay.setSpacing(10)

            title = QLabel("Indexing Game Assets Before Opening Viewer")
            title.setStyleSheet("font-size: 15px; font-weight: 700; color: #f59e0b;")
            lay.addWidget(title)

            self.status_lbl = QLabel(f"Scanning {cfg.resolve_files_root(game_root)}...")
            self.status_lbl.setStyleSheet("color: #94a3b8;")
            self.status_lbl.setWordWrap(True)
            lay.addWidget(self.status_lbl)

            self.pbar = QProgressBar()
            self.pbar.setRange(0, 100)
            self.pbar.setValue(0)
            lay.addWidget(self.pbar)

            self.log_box = QPlainTextEdit()
            self.log_box.setReadOnly(True)
            self.log_box.setFont(QFont("JetBrains Mono, Consolas, monospace", 10))
            lay.addWidget(self.log_box, 1)

            btns = QHBoxLayout()
            self.btn_skip = QPushButton("Use Quick Index")
            self.btn_skip.setToolTip("Cancel full AnimeStudio scan and open immediately with quick section index")
            self.btn_skip.clicked.connect(self._use_quick_index)
            btns.addStretch()
            btns.addWidget(self.btn_skip)
            lay.addLayout(btns)

            self.worker = AssetMapWorker(game_root)
            self.worker.progress.connect(self._on_progress)
            self.worker.log_line.connect(self.log_box.appendPlainText)
            self.worker.finished_ok.connect(self._on_done)
            self.worker.failed.connect(self._on_failed)
            self.worker.start()

        def _use_quick_index(self):
            self.btn_skip.setEnabled(False)
            self.btn_skip.setText("Finishing Quick Index...")
            self.worker.cancel_event.set()

        def _on_progress(self, pct: int, msg: str):
            self.pbar.setValue(pct)
            self.status_lbl.setText(msg)

        def _on_done(self, _manifest: dict):
            self.pbar.setValue(100)
            self.status_lbl.setText("Asset Map complete! Opening OpenZenless...")
            QApplication.processEvents()
            self.accept()

        def _on_failed(self, msg: str):
            self.status_lbl.setText(f"Mapping warning: {msg}")
            self.log_box.appendPlainText(f"[ERROR] {msg}")
            self.btn_skip.setEnabled(True)
            self.btn_skip.setText("Continue Anyway")

        def reject(self):
            if self.worker.isRunning():
                self.worker.cancel_event.set()
                _retire_thread(self.worker, 5000)
            super().reject()

        def closeEvent(self, event):
            if self.worker.isRunning():
                self.worker.cancel_event.set()
                _retire_thread(self.worker, 5000)
            super().closeEvent(event)

    class ExportDialog(QDialog):
        SCOPES = [
            ("character", "Whole Character / Bangboo (FBX + Textures + Optional GLB)"),
            ("animations", "Character Animations Only (AnimationClip / Animator)"),
            ("monster", "Monster / Boss (FBX + Textures + Optional GLB)"),
            ("npc", "NPC (FBX + Textures + Optional GLB)"),
            ("weapon", "W-Engine / Proxy Accessory / Prop (FBX + Optional GLB)"),
            ("map", "Curated Map (GLB Pipeline)"),
            ("stage", "Raw Stage (.blk Export / GLB)"),
            ("sprites", "UI Sprite Pack (Portraits, Mindscapes, Icons)"),
            ("spine", "Spine 2D Rig (.skel + .atlas + Texture2D)"),
            ("data", "Game Data Pack (Subtitles, .cloth, .human, Shaders)"),
            ("fonts", "Fonts (TTF / OTF from .blk)"),
            ("assets", "Custom Asset Types (Textures, Shaders, TextAsset, Mesh, ...)"),
            ("audio", "Wwise Audio (.pck / .bnk -> Auto-Named Voices / WAV)"),
            ("full", "Full Export (Characters + Maps + Fonts + Voices)"),
        ]

        def __init__(self, parent: "BlkExplorerWindow"):
            super().__init__(parent)
            self.parent_win = parent
            self.worker: BatchExportWorker | None = None
            self.setWindowTitle("OpenZenless — Batch & Pipeline Export")
            _fit_to_screen(self, 900, 680)
            lay = QVBoxLayout(self)

            tool_bar = QHBoxLayout()
            self.tool_status_lbl = QLabel()
            self.tool_status_lbl.setStyleSheet("color: #94a3b8; font-size: 11px;")
            self.btn_setup_tools = QPushButton("Tools & Auto-Install...")
            self.btn_setup_tools.setToolTip("Inspect and auto-install AnimeStudio.CLI, Wine, .NET 9, ADB, vgmstream & Blender")
            self.btn_setup_tools.clicked.connect(self._setup_tools)
            self.btn_locate_ext = QPushButton("Output Folder...")
            self.btn_locate_ext.setToolTip("Choose default export output folder scanned by 3D Viewer & catalog")
            self.btn_locate_ext.clicked.connect(self._locate_extractor)
            tool_bar.addWidget(self.tool_status_lbl, 1)
            tool_bar.addWidget(self.btn_setup_tools)
            tool_bar.addWidget(self.btn_locate_ext)
            lay.addLayout(tool_bar)

            form = QFormLayout()
            self.scope_combo = QComboBox()
            for key, label in self.SCOPES:
                self.scope_combo.addItem(label, key)
            self.scope_combo.currentIndexChanged.connect(self._on_scope_changed)
            form.addRow("Export Scope:", self.scope_combo)

            self.target_combo = QComboBox()
            self.target_combo.setEditable(True)
            form.addRow("Target (Char / Stage):", self.target_combo)

            src_row = QHBoxLayout()
            self.source_edit = QLineEdit()
            self.btn_browse_file = QPushButton("File...")
            self.btn_browse_file.setToolTip("Select a single .blk or .pck file")
            self.btn_browse_file.clicked.connect(self._browse_source_file)
            self.btn_browse_src = QPushButton("Dir...")
            self.btn_browse_src.setToolTip("Select a source folder")
            self.btn_browse_src.clicked.connect(self._browse_source)
            src_row.addWidget(self.source_edit, 1)
            src_row.addWidget(self.btn_browse_file)
            src_row.addWidget(self.btn_browse_src)
            form.addRow("Source (.blk/.pck/Dir):", src_row)

            out_row = QHBoxLayout()
            self.out_edit = QLineEdit(str(cfg.FINAL_ROOT / "Exports"))
            self.btn_browse_out = QPushButton("Browse...")
            self.btn_browse_out.clicked.connect(self._browse_out)
            out_row.addWidget(self.out_edit, 1)
            out_row.addWidget(self.btn_browse_out)
            form.addRow("Destination Folder:", out_row)

            self.types_edit = QLineEdit("Texture2D Sprite Shader TextAsset Font")
            form.addRow("Asset Types (space-sep):", self.types_edit)

            self.mode_combo = QComboBox()
            self.mode_combo.addItems(["Convert", "JSON", "Raw"])
            form.addRow("CLI Export Mode:", self.mode_combo)

            self.filter_edit = QLineEdit()
            self.filter_edit.setPlaceholderText("Optional asset name substring filter...")
            form.addRow("Name Filter:", self.filter_edit)
            lay.addLayout(form)

            opts = QGroupBox("Options")
            opts_lay = QGridLayout(opts)
            opts_lay.setHorizontalSpacing(14)
            opts_lay.setVerticalSpacing(8)
            self.chk_glb = QCheckBox("Convert Character to GLB + Facial Morphs (Blender)")
            self.chk_shaders = QCheckBox("Export Shaders && Materials")
            self.chk_extract_bnk = QCheckBox("Extract embedded .bnk SoundBanks")
            self.chk_extract_bnk.setChecked(True)
            self.chk_resume = QCheckBox("Resume Map Checkpoints")
            self.chk_resume.setChecked(True)
            self.chk_dry = QCheckBox("Dry Run (Preview Full Plan)")
            self.spin_workers = QSpinBox()
            self.spin_workers.setRange(1, 8)
            self.spin_workers.setValue(cfg.default_worker_count(4))
            workers_row = QHBoxLayout()
            workers_row.setContentsMargins(0, 0, 0, 0)
            workers_row.addWidget(QLabel("Map Workers:"))
            workers_row.addWidget(self.spin_workers)
            workers_row.addStretch()

            self.chk_wwise_map = QCheckBox("Auto-name && Organize Voices via AnimeWwise (nap.map)")
            self.chk_wwise_map.setChecked(True)
            self.chk_wav = QCheckBox("Decode .wem -> .wav (vgmstream-cli)")
            self.chk_wav.setChecked(cfg.VGMSTREAM_CLI.is_file())

            self.chk_inc_chars = QCheckBox("Include Characters")
            self.chk_inc_chars.setChecked(True)
            self.chk_inc_scenes = QCheckBox("Include Curated Maps")
            self.chk_inc_scenes.setChecked(True)
            self.chk_inc_fonts = QCheckBox("Include Fonts")
            self.chk_inc_fonts.setChecked(True)
            self.chk_inc_audio = QCheckBox("Include Audio (.pck)")
            self.chk_inc_audio.setChecked(True)

            opts_lay.addWidget(self.chk_glb, 0, 0)
            opts_lay.addWidget(self.chk_resume, 0, 1)
            opts_lay.addLayout(workers_row, 0, 2)
            opts_lay.addWidget(self.chk_wwise_map, 1, 0)
            opts_lay.addWidget(self.chk_wav, 1, 1)
            opts_lay.addWidget(self.chk_dry, 1, 2)
            opts_lay.addWidget(self.chk_shaders, 2, 0)
            opts_lay.addWidget(self.chk_extract_bnk, 2, 1)

            full_row = QHBoxLayout()
            full_row.setContentsMargins(0, 4, 0, 0)
            full_row.setSpacing(14)
            full_row.addWidget(QLabel("Full Export:"))
            full_row.addWidget(self.chk_inc_chars)
            full_row.addWidget(self.chk_inc_scenes)
            full_row.addWidget(self.chk_inc_fonts)
            full_row.addWidget(self.chk_inc_audio)
            full_row.addStretch()
            opts_lay.addLayout(full_row, 3, 0, 1, 3)
            lay.addWidget(opts)

            self.log_box = QPlainTextEdit()
            self.log_box.setReadOnly(True)
            self.log_box.setFont(QFont("JetBrains Mono, Consolas, monospace", 10))
            lay.addWidget(self.log_box, 1)

            btns = QHBoxLayout()
            self.btn_run = QPushButton("Run Export")
            self.btn_run.setObjectName("primaryBtn")
            self.btn_run.clicked.connect(self._start_export)
            self.btn_cancel = QPushButton("Cancel")
            self.btn_cancel.setEnabled(False)
            self.btn_cancel.clicked.connect(self._cancel_export)
            self.btn_close = QPushButton("Close")
            self.btn_close.clicked.connect(self._safe_close)
            btns.addStretch()
            btns.addWidget(self.btn_cancel)
            btns.addWidget(self.btn_run)
            btns.addWidget(self.btn_close)
            lay.addLayout(btns)

            self._refresh_tool_status()
            self._on_scope_changed()

        def _refresh_tool_status(self):
            cli_ok = cfg.CLI_EXE.is_file()
            rt_lbl = "Native" if cfg.is_windows() else ("OK" if cfg.find_wine() else "MISSING")
            vgm_ok = cfg.VGMSTREAM_CLI.is_file()
            adb_ok = find_adb() is not None
            bl_ok = cfg.find_blender() is not None
            self.tool_status_lbl.setText(
                f"Tools — CLI: {'OK' if cli_ok else 'MISSING'} | "
                f"Runtime: {rt_lbl} | "
                f"vgmstream: {'OK' if vgm_ok else 'MISSING'} | "
                f"ADB: {'OK' if adb_ok else 'Missing'} | "
                f"Blender: {'OK' if bl_ok else 'No'}"
            )

        def _setup_tools(self):
            if self.worker is not None and self.worker.isRunning():
                return
            dlg = ToolsManagerDialog(self.parent_win.game_root, self)
            dlg.exec()
            self._refresh_tool_status()
            self.parent_win._refresh_version_badge()

        def _locate_extractor(self):
            d = QFileDialog.getExistingDirectory(
                self, "Select Export Output Folder", str(cfg.FINAL_ROOT)
            )
            if d:
                self.parent_win.apply_output_root(Path(d))
                self.out_edit.setText(str(cfg.FINAL_ROOT / "Exports"))
                self._refresh_tool_status()
                self._on_scope_changed()

        def _browse_source_file(self):
            f, _ = QFileDialog.getOpenFileName(
                self, "Select Source Container (.blk / .pck)",
                str(self.parent_win.files_root),
                "ZZZ Containers (*.blk *.pck);;All Files (*)",
            )
            if f:
                self.source_edit.setText(f)

        def _browse_source(self):
            d = QFileDialog.getExistingDirectory(self, "Select Source Directory", str(self.parent_win.files_root))
            if d:
                self.source_edit.setText(d)

        def _browse_out(self):
            d = QFileDialog.getExistingDirectory(self, "Select Output Directory", self.out_edit.text() or str(cfg.FINAL_ROOT))
            if d:
                self.out_edit.setText(d)

        def _on_scope_changed(self):
            scope = self.scope_combo.currentData()
            self.target_combo.clear()
            chars = sorted(self.parent_win.char_blocks.keys())
            curated_maps = sorted(self.parent_win.curated_maps.keys())
            stages = sorted(self.parent_win.stage_blocks.keys())
            ents = self.parent_win.entities_index
            media = self.parent_win.media_index
            cur = self.parent_win.current_container
            if scope == "full":
                default_src = str(self.parent_win.game_root)
            elif scope == "audio":
                default_src = (
                    str(cur)
                    if (cur and cur.is_file() and cur.suffix.lower() in (".pck", ".bnk"))
                    else str(self.parent_win.files_root / "Audio")
                )
            else:
                default_src = (
                    str(cur)
                    if (cur and cur.is_file() and cur.suffix.lower() == ".blk")
                    else str(self.parent_win.files_root / "Blocks")
                )
            self.source_edit.setText(default_src)
            if self.target_combo.lineEdit():
                self.target_combo.lineEdit().setPlaceholderText("")
            uses_target = scope in (
                "character", "animations", "monster", "npc", "weapon",
                "map", "stage", "sprites", "spine", "data",
            )
            if scope in ("character", "animations"):
                self.target_combo.addItems(chars)
                if not chars and self.target_combo.lineEdit():
                    self.target_combo.lineEdit().setPlaceholderText("No characters mapped yet — configure Game Source or Rebuild Asset Map")
            elif scope == "monster":
                self.target_combo.addItems(sorted((ents.get("monsters") or {}).keys()))
            elif scope == "npc":
                self.target_combo.addItems(sorted((ents.get("npcs") or {}).keys()))
            elif scope == "weapon":
                w_classified = catalog.classify_weapons_props(ents.get("weapons") or {}, ents.get("props") or {})
                for eid, info in w_classified.items():
                    lbl = f"{info['display']} ({eid})" if eid.startswith("Weapon_") else eid
                    self.target_combo.addItem(lbl, eid)
            elif scope == "map":
                self.target_combo.addItem("all")
                self.target_combo.addItems(curated_maps)
            elif scope == "stage":
                self.target_combo.addItems(stages)
                if not stages and self.target_combo.lineEdit():
                    self.target_combo.lineEdit().setPlaceholderText("No stages mapped yet — configure Game Source or Rebuild Asset Map")
            elif scope == "sprites":
                self.target_combo.addItems(list((media.get("ui_sprites") or {}).keys()))
            elif scope == "spine":
                self.target_combo.addItems(sorted((media.get("spine") or {}).keys()))
            elif scope == "data":
                self.target_combo.addItems(list((media.get("data_packs") or {}).keys()))
            else:
                self.target_combo.addItem("(Uses Source Path)")

            self.target_combo.setEnabled(uses_target)
            allow_src = scope in ("fonts", "assets", "audio")
            self.source_edit.setEnabled(allow_src)
            self.btn_browse_file.setEnabled(allow_src)
            self.btn_browse_src.setEnabled(allow_src)

            self.types_edit.setEnabled(scope == "assets")
            self.mode_combo.setEnabled(scope == "assets")
            self.filter_edit.setEnabled(scope == "assets")
            self.chk_glb.setEnabled(scope in ("character", "monster", "npc", "weapon", "full"))
            self.chk_shaders.setEnabled(scope in ("character", "monster", "npc", "weapon", "map", "stage", "full"))
            self.chk_extract_bnk.setEnabled(scope in ("audio", "full"))
            self.chk_resume.setEnabled(scope in ("map", "stage", "full"))
            self.spin_workers.setEnabled(scope in ("map", "stage"))
            self.chk_dry.setEnabled(scope == "full")
            self.chk_wwise_map.setEnabled(scope in ("audio", "full"))
            self.chk_wav.setEnabled(scope in ("audio", "full"))
            for chk in (self.chk_inc_chars, self.chk_inc_scenes, self.chk_inc_fonts, self.chk_inc_audio):
                chk.setEnabled(scope == "full")

        def _cancel_export(self):
            if self.worker is not None and self.worker.isRunning():
                self.btn_cancel.setEnabled(False)
                self.log_box.appendPlainText("\n[Cancelling export...]")
                cancel_active_exports()

        def _start_export(self):
            if self.worker is not None and self.worker.isRunning():
                return
            scope = self.scope_combo.currentData()
            raw_txt = self.target_combo.currentText().strip()
            cur_idx = self.target_combo.currentIndex()
            if cur_idx >= 0 and raw_txt == self.target_combo.itemText(cur_idx) and self.target_combo.itemData(cur_idx):
                target = str(self.target_combo.itemData(cur_idx))
            elif raw_txt.endswith(")") and "(" in raw_txt:
                cand_id = raw_txt.rsplit("(", 1)[-1][:-1].strip()
                target = cand_id if cand_id.startswith("Weapon_") else raw_txt
            else:
                target = raw_txt
            src_text = self.source_edit.text().strip()
            src = Path(src_text) if src_text else Path(".")
            out_text = self.out_edit.text().strip()
            if not out_text:
                QMessageBox.warning(self, "Export Error", "Please specify a Destination Folder.")
                return
            if scope in ("character", "animations", "monster", "npc", "weapon", "map", "stage", "sprites", "spine", "data") and not target:
                QMessageBox.warning(self, "Export Error", f"Please select or enter a Target for '{scope}' export.")
                return
            if scope in ("assets", "audio") and (not src_text or not src.exists()):
                QMessageBox.warning(self, "Export Error", f"Source path does not exist:\n{src_text}")
                return
            inc_chars = self.chk_inc_chars.isChecked()
            inc_scenes = self.chk_inc_scenes.isChecked()
            inc_fonts = self.chk_inc_fonts.isChecked()
            inc_audio = self.chk_inc_audio.isChecked()
            if scope == "full" and not any((inc_chars, inc_scenes, inc_fonts, inc_audio)):
                QMessageBox.warning(self, "Export Error", "Select at least one Full Export scope.")
                return

            out = Path(out_text)
            cfg.record_export_dir(out)
            game_root = self.parent_win.game_root
            convert_glb = self.chk_glb.isChecked()
            export_shaders = self.chk_shaders.isChecked()
            extract_bnk = self.chk_extract_bnk.isChecked()
            resume = self.chk_resume.isChecked()
            dry_run = self.chk_dry.isChecked()
            workers = self.spin_workers.value()
            use_wwise = self.chk_wwise_map.isChecked()
            decode_wav = self.chk_wav.isChecked()
            types = [t for t in self.types_edit.text().split() if t]
            mode = self.mode_combo.currentText()
            flt = self.filter_edit.text().strip()

            reset_export_cancel()
            self.log_box.clear()
            self.btn_run.setEnabled(False)
            self.btn_cancel.setEnabled(True)

            def task(cb):
                if scope == "character":
                    return export_character_full(target, out_dir=out, convert_glb=convert_glb, log_cb=cb, game_root=game_root, export_shaders=export_shaders)
                if scope == "animations":
                    return export_character_animations_only(target, game_root, out, log_cb=cb)
                if scope in ("monster", "npc", "weapon"):
                    cat_map = {"monster": "monsters", "npc": "npcs", "weapon": "weapons" if target.startswith(("Weapon_", "Belle_", "Wise_")) else "props"}
                    return export_entity_full(target, category=cat_map[scope], out_dir=out, convert_glb=convert_glb, log_cb=cb, game_root=game_root, export_shaders=export_shaders)
                if scope in ("map", "stage"):
                    return export_scene_map(target, resume=resume, workers=workers, out_dir=out, log_cb=cb, game_root=game_root, export_shaders=export_shaders)
                if scope == "sprites":
                    return export_ui_sprite_group(target, game_root, out, log_cb=cb)
                if scope == "spine":
                    return export_spine_rig(target, game_root, out, log_cb=cb)
                if scope == "data":
                    return export_data_pack(target, game_root, out, log_cb=cb)
                if scope == "fonts":
                    return export_fonts(game_root, out / "Fonts", source_path=src if src.is_file() else None, log_cb=cb)
                if scope == "assets":
                    return export_blk_asset_types(src, out / "Assets", types or ["Texture2D"], mode, flt, log_cb=cb)
                if scope == "audio":
                    return export_audio_pck(
                        src, out / "Audio",
                        use_wwise_map=use_wwise, decode_wav=decode_wav, extract_bnk=extract_bnk, log_cb=cb,
                    )
                return export_full_game(
                    game_root, out,
                    include_chars=inc_chars, include_scenes=inc_scenes,
                    include_fonts=inc_fonts, include_audio=inc_audio,
                    convert_glb=convert_glb, use_wwise_map=use_wwise, decode_wav=decode_wav,
                    dry_run=dry_run, log_cb=cb, export_shaders=export_shaders,
                )

            self.worker = BatchExportWorker(task)
            self.worker.log_line.connect(self.log_box.appendPlainText)
            self.worker.finished_rc.connect(self._on_done)
            self.worker.failed.connect(self._on_err)
            self.worker.start()

        def _on_done(self, rc: int):
            self.btn_run.setEnabled(True)
            self.btn_cancel.setEnabled(False)
            self.log_box.appendPlainText(f"\n[Finished with exit code {rc}]")
            if rc == 0:
                self.parent_win.curated_maps = load_curated_map_index()
                self.parent_win._populate_basic_categories()
                self.parent_win.viewer_widget.refresh_catalog()

        def _on_err(self, msg: str):
            self.btn_run.setEnabled(True)
            self.btn_cancel.setEnabled(False)
            self.log_box.appendPlainText(f"\n[ERROR] {msg}")
            QMessageBox.warning(self, "Export Error", msg)

        def _safe_close(self):
            if self.worker is not None and self.worker.isRunning():
                QMessageBox.information(self, "Export Running", "Please wait for the current export to finish.")
                return
            self.accept()

        def closeEvent(self, event):
            if self.worker is not None and self.worker.isRunning():
                QMessageBox.information(self, "Export Running", "Please wait for the current export to finish.")
                event.ignore()
                return
            super().closeEvent(event)

    class PhoneImportWorker(QThread):
        log_line = Signal(str)
        progress_changed = Signal(int, str)
        finished_ok = Signal(str)
        failed = Signal(str)

        def __init__(
            self,
            dest_root: Path,
            serial: str,
            pkg: str,
            remote_files_dir: str,
            pull_files: bool,
            pull_apks: bool,
        ):
            super().__init__()
            self.dest_root = dest_root
            self.serial = serial
            self.pkg = pkg
            self.remote_files_dir = remote_files_dir
            self.pull_files = pull_files
            self.pull_apks = pull_apks
            self._cancel_event = threading.Event()

        def cancel(self):
            self._cancel_event.set()

        def run(self):
            try:
                out = pull_from_phone(
                    dest_root=self.dest_root,
                    serial=self.serial,
                    pkg=self.pkg,
                    remote_files_dir=self.remote_files_dir,
                    pull_files=self.pull_files,
                    pull_apks=self.pull_apks,
                    extract_apk_blocks=self.pull_apks,
                    log_cb=self.log_line.emit,
                    cancel_event=self._cancel_event,
                    progress_cb=self.progress_changed.emit,
                )
                self.finished_ok.emit(str(out))
            except Exception as ex:
                self.failed.emit(str(ex))

    class ToolsInstallWorker(QThread):
        log_line = Signal(str)
        progress_changed = Signal(int, str)
        finished_ok = Signal()
        failed = Signal(str)

        def __init__(self, fn):
            super().__init__()
            self.fn = fn
            self.cancel_event = threading.Event()

        def cancel(self):
            self.cancel_event.set()

        def run(self):
            try:
                self.fn(self.log_line.emit, self.progress_changed.emit, self.cancel_event)
                self.finished_ok.emit()
            except Exception as ex:
                self.failed.emit(str(ex))

    class ToolsManagerDialog(QDialog):
        def __init__(self, game_root: Path, parent=None):
            super().__init__(parent)
            self.game_root = game_root
            self._worker: ToolsInstallWorker | None = None
            self.setWindowTitle("OpenZenless — Environment & Tool Dependencies")
            _fit_to_screen(self, 860, 620)

            lay = QVBoxLayout(self)
            lay.setContentsMargins(16, 14, 16, 14)
            lay.setSpacing(10)

            title = QLabel("Cross-Device Compatibility, Build Info & Auto-Installers")
            title.setStyleSheet("font-size: 15px; font-weight: 700; color: #f59e0b;")
            lay.addWidget(title)

            self.env_summary = QLabel("")
            self.env_summary.setWordWrap(True)
            self.env_summary.setStyleSheet("color: #cbd5e1;")
            lay.addWidget(self.env_summary)

            self.build_summary = QLabel("")
            self.build_summary.setWordWrap(True)
            self.build_summary.setStyleSheet("color: #94a3b8; font-size: 11px;")
            lay.addWidget(self.build_summary)

            self.tools_table = QTableWidget(0, 3)
            self.tools_table.setHorizontalHeaderLabels(["Component", "Status", "Location / Notes"])
            self.tools_table.setAlternatingRowColors(True)
            self.tools_table.setSelectionMode(QAbstractItemView.NoSelection)
            self.tools_table.setEditTriggers(QTableWidget.NoEditTriggers)
            self.tools_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
            self.tools_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
            self.tools_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
            self.tools_table.verticalHeader().setVisible(False)
            self.tools_table.setMinimumHeight(210)
            lay.addWidget(self.tools_table)

            act_row = QHBoxLayout()
            self.btn_install_core = QPushButton("Auto-Install Core Tools")
            self.btn_install_core.setObjectName("primaryBtn")
            self.btn_install_core.setToolTip("Install AnimeStudio.CLI, Wine (Linux x64), .NET 9, AnimeWwise, vgmstream & ADB into user tools folder")
            self.btn_install_core.clicked.connect(lambda: self._run_task(
                "Installing Core Tools...",
                lambda lcb, pcb, ce: ensure_extractor_tools(
                    log_cb=lcb, progress_cb=pcb, install_adb=True,
                    install_wine=True, install_vgmstream=True, cancel_event=ce,
                ),
            ))
            self.btn_install_adb = QPushButton("Install ADB")
            self.btn_install_adb.clicked.connect(lambda: self._run_task(
                "Installing Google Android Platform-Tools (ADB)...",
                lambda lcb, pcb, ce: ensure_adb(log_cb=lcb, progress_cb=pcb, cancel_event=ce),
            ))
            self.btn_install_vgm = QPushButton("Install vgmstream")
            self.btn_install_vgm.clicked.connect(lambda: self._run_task(
                "Installing vgmstream-cli...",
                lambda lcb, pcb, ce: ensure_vgmstream(log_cb=lcb, progress_cb=pcb, cancel_event=ce),
            ))
            self.btn_install_blender = QPushButton("Install Blender 4.2")
            self.btn_install_blender.clicked.connect(lambda: self._run_task(
                "Installing portable Blender 4.2 LTS...",
                lambda lcb, pcb, ce: ensure_blender(log_cb=lcb, progress_cb=pcb, cancel_event=ce),
            ))
            self.btn_refresh = QPushButton("Refresh")
            self.btn_refresh.clicked.connect(self._refresh)
            for b in (
                self.btn_install_core, self.btn_install_adb,
                self.btn_install_vgm, self.btn_install_blender, self.btn_refresh,
            ):
                act_row.addWidget(b)
            act_row.addStretch()
            lay.addLayout(act_row)

            self.prog_lbl = QLabel("")
            self.prog_lbl.setStyleSheet("color: #93c5fd; font-weight: 600;")
            self.prog_lbl.setMinimumWidth(0)
            self.prog_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            self.prog_lbl.setVisible(False)
            lay.addWidget(self.prog_lbl)

            self.pbar = QProgressBar()
            self.pbar.setVisible(False)
            lay.addWidget(self.pbar)

            self.log_box = QPlainTextEdit()
            self.log_box.setReadOnly(True)
            self.log_box.setFont(QFont("JetBrains Mono, Consolas, monospace", 9))
            self.log_box.setPlaceholderText("Installer logs appear here...")
            lay.addWidget(self.log_box, 1)

            foot = QHBoxLayout()
            foot.addStretch()
            self.btn_cancel = QPushButton("Cancel")
            self.btn_cancel.setEnabled(False)
            self.btn_cancel.clicked.connect(self._cancel)
            self.btn_close = QPushButton("Close")
            self.btn_close.clicked.connect(self._safe_close)
            foot.addWidget(self.btn_cancel)
            foot.addWidget(self.btn_close)
            lay.addLayout(foot)

            self._refresh()

        def _refresh(self):
            st = get_environment_status()
            py_mods = ", ".join(f"{k}:{'OK' if ok else 'NO'}" for k, ok in st["python_modules"].items())
            hw = st.get("hardware") or {}
            hw_line = (
                f"<br><b>Hardware:</b> {hw.get('cpu_threads', '?')} threads &nbsp;|&nbsp; "
                f"{hw.get('ram_avail_gb', '?')}/{hw.get('ram_total_gb', '?')} GiB RAM free &nbsp;|&nbsp; "
                f"GPU: {hw.get('gpu_vendor', 'Unknown')} &nbsp;|&nbsp; "
                f"Adaptive Workers: index={hw.get('index_workers', '?')}, blender={hw.get('blender_workers', '?')} (chunk={hw.get('blender_chunk_size', '?')})"
                if hw else ""
            )
            self.env_summary.setText(
                f"<b>Host:</b> {st['os_detail']} ({st['arch']}, {st['display']}) &nbsp;|&nbsp; "
                f"<b>Python {st['python']}:</b> {py_mods}{hw_line}<br>"
                f"<b>Portable Tools Dir:</b> {st['tools_dir']}"
            )
            gv = cfg.collect_game_version(self.game_root)
            if gv["exists"]:
                self.build_summary.setText(
                    f"ZZZ Build: {gv['platform']} | Unity {gv['unity_version']} | res {gv['res_revision']} | "
                    f"{gv['blk_count']:,} .blk | {gv['pck_count']:,} .pck | Audio: {gv['audio_lang']}"
                )
            else:
                self.build_summary.setText(f"ZZZ Build: No build loaded ({gv['game_root']})")

            rows = st["tools"]
            self.tools_table.setRowCount(len(rows))
            for i, r in enumerate(rows):
                it0 = QTableWidgetItem(r["name"])
                it0.setToolTip(r["required_for"])
                it1 = QTableWidgetItem(r["status"])
                it1.setForeground(QColor("#4ade80" if r["ok"] else "#fbbf24"))
                it2 = QTableWidgetItem(r["path"] or r["hint"])
                self.tools_table.setItem(i, 0, it0)
                self.tools_table.setItem(i, 1, it1)
                self.tools_table.setItem(i, 2, it2)

        def _set_busy(self, busy: bool):
            for b in (
                self.btn_install_core, self.btn_install_adb,
                self.btn_install_vgm, self.btn_install_blender, self.btn_refresh, self.btn_close,
            ):
                b.setEnabled(not busy)
            self.btn_cancel.setEnabled(busy)
            self.pbar.setVisible(busy)
            self.prog_lbl.setVisible(busy)

        def _run_task(self, title: str, fn):
            if self._worker is not None and self._worker.isRunning():
                return
            self.log_box.clear()
            self.log_box.appendPlainText(title)
            self.prog_lbl.setText(title)
            self.pbar.setRange(0, 0)
            self._set_busy(True)
            self._worker = ToolsInstallWorker(fn)
            self._worker.log_line.connect(self.log_box.appendPlainText)
            self._worker.progress_changed.connect(self._on_prog)
            self._worker.finished_ok.connect(self._on_done)
            self._worker.failed.connect(self._on_fail)
            self._worker.start()

        def _on_prog(self, pct: int, msg: str):
            self.prog_lbl.setText(msg)
            if pct < 0:
                self.pbar.setRange(0, 0)
            else:
                self.pbar.setRange(0, 100)
                self.pbar.setValue(max(0, min(100, pct)))

        def _on_done(self):
            self._set_busy(False)
            self.log_box.appendPlainText("Done!")
            self._refresh()

        def _on_fail(self, msg: str):
            self._set_busy(False)
            self.log_box.appendPlainText(f"[ERROR] {msg}")
            self._refresh()
            QMessageBox.warning(self, "Tool Installation Warning", msg)

        def _cancel(self):
            if self._worker and self._worker.isRunning():
                self._worker.cancel()
                self.btn_cancel.setEnabled(False)
                self.prog_lbl.setText("Cancelling...")

        def _safe_close(self):
            if self._worker and self._worker.isRunning():
                return
            self.accept()

        def reject(self):
            if self._worker and self._worker.isRunning():
                self._worker.cancel()
                self._worker.wait(3000)
            super().reject()

        def closeEvent(self, event):
            if self._worker and self._worker.isRunning():
                self._worker.cancel()
                self._worker.wait(3000)
            super().closeEvent(event)

    class CdnInfoWorker(QThread):
        ready = Signal(dict)
        failed = Signal(str)

        def __init__(self, region: str):
            super().__init__()
            self.region = region

        def run(self):
            try:
                self.ready.emit(cdn_downloader.fetch_zzz_cdn_info(region=self.region, parse_game_manifest=True))
            except Exception as ex:
                self.failed.emit(str(ex))

    class CdnDownloadWorker(QThread):
        log_line = Signal(str)
        progress_changed = Signal(int, str)
        finished_ok = Signal(str)
        failed = Signal(str)

        def __init__(self, dest_root: Path, region: str, profile: str, voice_langs: list[str], workers: int, ignore_space: bool):
            super().__init__()
            self.dest_root = dest_root
            self.region = region
            self.profile = profile
            self.voice_langs = voice_langs
            self.workers = workers
            self.ignore_space = ignore_space
            self._cancel_event = threading.Event()

        def cancel(self):
            self._cancel_event.set()

        def run(self):
            try:
                out = cdn_downloader.download_pc_build(
                    dest_root=self.dest_root,
                    region=self.region,
                    profile=self.profile,
                    voice_langs=self.voice_langs,
                    workers=self.workers,
                    log_cb=self.log_line.emit,
                    progress_cb=self.progress_changed.emit,
                    cancel_event=self._cancel_event,
                    ignore_space_check=self.ignore_space,
                )
                self.finished_ok.emit(str(out))
            except Exception as ex:
                self.failed.emit(str(ex))

    class CdnDownloadDialog(QDialog):
        def __init__(self, parent=None, default_dest: Path | None = None):
            super().__init__(parent)
            self.setWindowTitle("Download ZZZ PC Build from Official HoYoverse CDN")
            _fit_to_screen(self, 740, 560)
            self.dest_root: Path = default_dest or (Path.home() / "OpenZenless_ZZZ_PC")
            self._info: dict | None = None
            self._info_worker: CdnInfoWorker | None = None
            self._dl_worker: CdnDownloadWorker | None = None

            lay = QVBoxLayout(self)
            lay.setContentsMargins(18, 16, 18, 16)
            lay.setSpacing(10)

            title = QLabel("Download Official Zenless Zone Zero PC Files (HoYoverse CDN)")
            title.setStyleSheet("font-size: 15px; font-weight: 700; color: #f59e0b;")
            lay.addWidget(title)

            desc = QLabel(
                "Downloads verified PC game assets directly from HoYoverse's official Sophon CDN. "
                "Supports resume across restarts and verifies MD5 checksums on every chunk."
            )
            desc.setWordWrap(True)
            desc.setStyleSheet("color: #94a3b8;")
            lay.addWidget(desc)

            form = QFormLayout()
            form.setSpacing(8)

            reg_row = QHBoxLayout()
            self.region_combo = QComboBox()
            for rkey, rmeta in REGIONS.items():
                self.region_combo.addItem(rmeta["label"], rkey)
            self.region_combo.currentIndexChanged.connect(self._probe_cdn)
            self.btn_refresh_info = QPushButton("Check Latest Build")
            self.btn_refresh_info.clicked.connect(self._probe_cdn)
            reg_row.addWidget(self.region_combo, 1)
            reg_row.addWidget(self.btn_refresh_info)
            form.addRow("Server Region:", reg_row)

            self.build_lbl = QLabel("Querying HoYoverse CDN...")
            self.build_lbl.setWordWrap(True)
            form.addRow("Live Build:", self.build_lbl)

            self.profile_combo = QComboBox()
            for pkey, plabel in DOWNLOAD_PROFILES.items():
                self.profile_combo.addItem(plabel, pkey)
            self.profile_combo.currentIndexChanged.connect(self._update_size_estimate)
            form.addRow("Download Scope:", self.profile_combo)

            voice_row = QHBoxLayout()
            self.voice_checks: dict[str, QCheckBox] = {}
            for code, label in VOICE_LANGS:
                chk = QCheckBox(label)
                chk.stateChanged.connect(self._update_size_estimate)
                self.voice_checks[code] = chk
                voice_row.addWidget(chk)
            voice_row.addStretch()
            form.addRow("Extra Voice Packs:", voice_row)

            w_row = QHBoxLayout()
            self.workers_spin = QSpinBox()
            self.workers_spin.setRange(1, 8)
            self.workers_spin.setValue(4)
            self.chk_skip_space = QCheckBox("Skip free disk space check")
            w_row.addWidget(self.workers_spin)
            w_row.addSpacing(12)
            w_row.addWidget(self.chk_skip_space)
            w_row.addStretch()
            form.addRow("Parallel Workers:", w_row)

            dest_row = QHBoxLayout()
            self.dest_edit = QLineEdit(str(self.dest_root))
            self.dest_edit.textChanged.connect(self._update_size_estimate)
            btn_dest = QPushButton("Browse...")
            btn_dest.clicked.connect(self._browse_dest)
            dest_row.addWidget(self.dest_edit, 1)
            dest_row.addWidget(btn_dest)
            form.addRow("Save To Folder:", dest_row)

            lay.addLayout(form)

            self.space_lbl = QLabel("")
            self.space_lbl.setWordWrap(True)
            lay.addWidget(self.space_lbl)

            self.status_lbl = QLabel("")
            self.status_lbl.setStyleSheet("color: #93c5fd; font-weight: 600;")
            self.status_lbl.setMinimumWidth(0)
            self.status_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            self.status_lbl.setVisible(False)
            lay.addWidget(self.status_lbl)

            self.pbar = QProgressBar()
            self.pbar.setVisible(False)
            lay.addWidget(self.pbar)

            self.log_box = QPlainTextEdit()
            self.log_box.setReadOnly(True)
            self.log_box.setMaximumBlockCount(3000)
            self.log_box.setFont(QFont("JetBrains Mono, Consolas, monospace", 9))
            self.log_box.setPlaceholderText("CDN manifest and download logs appear here...")
            lay.addWidget(self.log_box, 1)

            btn_row = QHBoxLayout()
            btn_row.addStretch()
            self.btn_cancel = QPushButton("Pause / Cancel")
            self.btn_cancel.setEnabled(False)
            self.btn_cancel.clicked.connect(self._cancel_dl)
            self.btn_close = QPushButton("Close")
            self.btn_close.clicked.connect(self.reject)
            self.btn_start = QPushButton("Start Download")
            self.btn_start.setObjectName("primaryBtn")
            self.btn_start.clicked.connect(self._start_dl)
            btn_row.addWidget(self.btn_cancel)
            btn_row.addWidget(self.btn_close)
            btn_row.addWidget(self.btn_start)
            lay.addLayout(btn_row)

            self._probe_cdn()

        def _browse_dest(self):
            start = self.dest_edit.text().strip() or str(Path.home())
            d = QFileDialog.getExistingDirectory(self, "Select Destination Folder", start)
            if d:
                self.dest_edit.setText(d)

        def _probe_cdn(self):
            if self._dl_worker and self._dl_worker.isRunning():
                return
            if self._info_worker and self._info_worker.isRunning():
                self._info_worker.wait(1500)
            reg = self.region_combo.currentData() or "global"
            self.build_lbl.setText(f"Querying HoYoverse CDN ({reg})...")
            self.build_lbl.setStyleSheet("color: #93c5fd;")
            self._info_worker = CdnInfoWorker(reg)
            self._info_worker.ready.connect(self._on_info_ready)
            self._info_worker.failed.connect(self._on_info_failed)
            self._info_worker.start()

        def _on_info_ready(self, info: dict):
            self._info = info
            self.build_lbl.setText(f"ZZZ PC v{info['version']} (build {info['build_id']})")
            self.build_lbl.setStyleSheet("color: #4ade80; font-weight: 600;")
            for idx in range(self.profile_combo.count()):
                pk = self.profile_combo.itemData(idx)
                st = info["profiles"].get(pk)
                if st:
                    gb = st["size"] / (1024 ** 3)
                    self.profile_combo.setItemText(idx, f"{DOWNLOAD_PROFILES[pk]} — {st['file_count']:,} files ({gb:.2f} GB)")
            for code, label in VOICE_LANGS:
                v = info["voices"].get(code)
                if v:
                    self.voice_checks[code].setText(f"{label} ({v['size'] / (1024 ** 3):.2f} GB)")
            self._update_size_estimate()

        def _on_info_failed(self, msg: str):
            self.build_lbl.setText(f"Could not query CDN: {msg}")
            self.build_lbl.setStyleSheet("color: #f87171;")

        def _update_size_estimate(self):
            dest = Path(self.dest_edit.text().strip() or str(Path.home() / "OpenZenless_ZZZ_PC")).expanduser()
            probe = dest
            while not probe.exists() and probe != probe.parent:
                probe = probe.parent
            try:
                free_gb = shutil.disk_usage(probe).free / (1024 ** 3)
            except OSError:
                free_gb = 0.0
            if not self._info:
                self.space_lbl.setText(f"Free disk space at destination: {free_gb:.1f} GB")
                self.space_lbl.setStyleSheet("color: #94a3b8;")
                return
            pk = self.profile_combo.currentData() or "assets"
            st = self._info["profiles"].get(pk) or {}
            need_bytes = int(st.get("size") or 0)
            n_files = int(st.get("file_count") or 0)
            for code, chk in self.voice_checks.items():
                if chk.isChecked() and code in self._info["voices"]:
                    need_bytes += int(self._info["voices"][code]["size"])
                    n_files += int(self._info["voices"][code]["file_count"])
            need_gb = need_bytes / (1024 ** 3)
            self.space_lbl.setText(
                f"Estimated download: {need_gb:.2f} GB ({n_files:,} files)  •  Free disk space: {free_gb:.1f} GB"
            )
            if free_gb > 0 and free_gb < need_gb * 1.03:
                self.space_lbl.setStyleSheet("color: #f87171;")
            else:
                self.space_lbl.setStyleSheet("color: #4ade80;")

        def _start_dl(self):
            if self._dl_worker and self._dl_worker.isRunning():
                return
            dest = Path(self.dest_edit.text().strip() or str(Path.home() / "OpenZenless_ZZZ_PC")).expanduser()
            reg = self.region_combo.currentData() or "global"
            prof = self.profile_combo.currentData() or "assets"
            langs = [c for c, chk in self.voice_checks.items() if chk.isChecked()]
            workers = self.workers_spin.value()

            self.log_box.clear()
            self.status_lbl.setText("Starting HoYoverse CDN download...")
            self.status_lbl.setStyleSheet("color: #93c5fd; font-weight: 600;")
            self.status_lbl.setVisible(True)
            self.pbar.setRange(0, 0)
            self.pbar.setVisible(True)
            self.btn_start.setEnabled(False)
            self.btn_refresh_info.setEnabled(False)
            self.btn_close.setEnabled(False)
            self.btn_cancel.setEnabled(True)

            self._dl_worker = CdnDownloadWorker(
                dest_root=dest,
                region=reg,
                profile=prof,
                voice_langs=langs,
                workers=workers,
                ignore_space=self.chk_skip_space.isChecked(),
            )
            self._dl_worker.log_line.connect(self.log_box.appendPlainText)
            self._dl_worker.progress_changed.connect(self._on_prog)
            self._dl_worker.finished_ok.connect(self._on_dl_ok)
            self._dl_worker.failed.connect(self._on_dl_fail)
            self._dl_worker.start()

        def _on_prog(self, pct: int, msg: str):
            self.status_lbl.setText(msg)
            self.status_lbl.setVisible(bool(msg))
            if pct < 0:
                self.pbar.setRange(0, 0)
            else:
                self.pbar.setRange(0, 100)
                self.pbar.setValue(max(0, min(100, pct)))

        def _cancel_dl(self):
            if self._dl_worker:
                self.status_lbl.setText("Pausing / cancelling download (progress saved)...")
                self.status_lbl.setStyleSheet("color: #fbbf24; font-weight: 600;")
                self._dl_worker.cancel()
                self.btn_cancel.setEnabled(False)

        def _reset_btns(self):
            self.pbar.setVisible(False)
            self.btn_start.setEnabled(True)
            self.btn_refresh_info.setEnabled(True)
            self.btn_close.setEnabled(True)
            self.btn_cancel.setEnabled(False)

        def _on_dl_ok(self, out_path: str):
            self._reset_btns()
            self.status_lbl.setStyleSheet("color: #4ade80; font-weight: 600;")
            self.dest_root = Path(out_path)
            self.accept()

        def _on_dl_fail(self, msg: str):
            self._reset_btns()
            self.status_lbl.setText(f"Stopped: {msg}")
            self.status_lbl.setStyleSheet("color: #f87171; font-weight: 600;")
            self.log_box.appendPlainText(f"ERROR: {msg}")
            QMessageBox.warning(self, "HoYoverse CDN Download", msg)

        def reject(self):
            if self._dl_worker and self._dl_worker.isRunning():
                self._dl_worker.cancel()
                _retire_thread(self._dl_worker, 5000)
            if self._info_worker and self._info_worker.isRunning():
                _retire_thread(self._info_worker, 2000)
            super().reject()

    class PhoneImportDialog(QDialog):
        def __init__(self, parent=None, default_dest: Path | None = None):
            super().__init__(parent)
            self.setWindowTitle("Load Zenless Zone Zero from Phone (ADB)")
            _fit_to_screen(self, 700, 520)
            self.dest_root: Path = default_dest or (Path.home() / "OpenZenless_ZZZ_Android")
            self._worker: PhoneImportWorker | None = None
            self._adb_worker: ToolsInstallWorker | None = None
            self._detected_pkg: str = "com.HoYoverse.Nap"
            self._devices: list[dict] = []

            lay = QVBoxLayout(self)
            lay.setContentsMargins(18, 16, 18, 16)
            lay.setSpacing(10)

            title = QLabel("Import ZZZ From Connected Android Phone (ADB)")
            title.setStyleSheet("font-size: 15px; font-weight: 700; color: #f59e0b;")
            lay.addWidget(title)

            dev_row = QHBoxLayout()
            dev_row.addWidget(QLabel("ADB Device:"))
            self.dev_combo = QComboBox()
            self.dev_combo.currentIndexChanged.connect(self._on_device_changed)
            dev_row.addWidget(self.dev_combo, 1)
            self.btn_install_adb = QPushButton("Auto-Install ADB")
            self.btn_install_adb.setObjectName("primaryBtn")
            self.btn_install_adb.setToolTip("Download & install portable Google Android Platform-Tools (`adb`) automatically")
            self.btn_install_adb.clicked.connect(self._auto_install_adb)
            dev_row.addWidget(self.btn_install_adb)
            self.btn_refresh = QPushButton("Refresh Devices")
            self.btn_refresh.clicked.connect(self._refresh_devices)
            dev_row.addWidget(self.btn_refresh)
            lay.addLayout(dev_row)

            wifi_row = QHBoxLayout()
            wifi_row.addWidget(QLabel("Wireless ADB:"))
            self.wifi_edit = QLineEdit()
            self.wifi_edit.setPlaceholderText("Optional phone IP:Port (e.g. 192.168.1.50:5555)")
            self.btn_wifi_connect = QPushButton("Connect")
            self.btn_wifi_connect.clicked.connect(self._connect_wireless)
            wifi_row.addWidget(self.wifi_edit, 1)
            wifi_row.addWidget(self.btn_wifi_connect)
            lay.addLayout(wifi_row)

            self.dev_status = QLabel("")
            self.dev_status.setWordWrap(True)
            lay.addWidget(self.dev_status)

            form = QFormLayout()
            form.setSpacing(8)
            self.remote_edit = QLineEdit()
            self.remote_edit.setPlaceholderText("/sdcard/Android/data/com.HoYoverse.Nap/files")
            form.addRow("Phone files/ Path:", self.remote_edit)

            dest_row = QHBoxLayout()
            self.dest_edit = QLineEdit(str(self.dest_root))
            btn_dest_browse = QPushButton("Browse...")
            btn_dest_browse.clicked.connect(self._browse_dest)
            dest_row.addWidget(self.dest_edit, 1)
            dest_row.addWidget(btn_dest_browse)
            form.addRow("Save To Folder:", dest_row)
            lay.addLayout(form)

            self.chk_files = QCheckBox("Pull game assets (Blocks/, Audio/, il2cpp/, revisions)")
            self.chk_files.setChecked(True)
            self.chk_apks = QCheckBox("Pull split APKs & extract base .blk packs (split_UnityDataAssetPack.apk)")
            self.chk_apks.setChecked(True)
            lay.addWidget(self.chk_files)
            lay.addWidget(self.chk_apks)

            self.transfer_status = QLabel("")
            self.transfer_status.setStyleSheet("color: #93c5fd; font-weight: 600;")
            self.transfer_status.setMinimumWidth(0)
            self.transfer_status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            self.transfer_status.setVisible(False)
            lay.addWidget(self.transfer_status)

            self.progress = QProgressBar()
            self.progress.setVisible(False)
            lay.addWidget(self.progress)

            self.log_box = QPlainTextEdit()
            self.log_box.setReadOnly(True)
            self.log_box.setMaximumBlockCount(2000)
            self.log_box.setFont(QFont("JetBrains Mono, Consolas, monospace", 9))
            self.log_box.setPlaceholderText("ADB transfer progress will appear here...")
            lay.addWidget(self.log_box, 1)

            btn_row = QHBoxLayout()
            self.btn_fallback_cdn = QPushButton("No Phone? Download PC Build (CDN)...")
            self.btn_fallback_cdn.setToolTip("Download official ZZZ PC build directly from HoYoverse CDN instead")
            self.btn_fallback_cdn.clicked.connect(self._fallback_to_cdn)
            btn_row.addWidget(self.btn_fallback_cdn)
            btn_row.addStretch()
            self.btn_cancel = QPushButton("Cancel")
            self.btn_cancel.setEnabled(False)
            self.btn_cancel.clicked.connect(self._cancel_pull)
            self.btn_close = QPushButton("Close")
            self.btn_close.clicked.connect(self.reject)
            self.btn_start = QPushButton("Start Pull")
            self.btn_start.setObjectName("primaryBtn")
            self.btn_start.clicked.connect(self._start_pull)
            btn_row.addWidget(self.btn_cancel)
            btn_row.addWidget(self.btn_close)
            btn_row.addWidget(self.btn_start)
            lay.addLayout(btn_row)

            self._refresh_devices()

        def _auto_install_adb(self):
            if self._adb_worker and self._adb_worker.isRunning():
                return
            self.log_box.clear()
            self.transfer_status.setText("Installing Google Android Platform-Tools (ADB)...")
            self.transfer_status.setStyleSheet("color: #93c5fd; font-weight: 600;")
            self.transfer_status.setVisible(True)
            self.progress.setRange(0, 0)
            self.progress.setVisible(True)
            self.btn_install_adb.setEnabled(False)
            self.btn_refresh.setEnabled(False)

            self._adb_worker = ToolsInstallWorker(
                lambda lcb, pcb, ce: ensure_adb(log_cb=lcb, progress_cb=pcb, cancel_event=ce)
            )
            self._adb_worker.log_line.connect(self.log_box.appendPlainText)
            self._adb_worker.progress_changed.connect(self._on_progress)
            self._adb_worker.finished_ok.connect(self._on_adb_installed)
            self._adb_worker.failed.connect(self._on_adb_failed)
            self._adb_worker.start()

        def _on_adb_installed(self):
            self.progress.setVisible(False)
            self.btn_install_adb.setEnabled(True)
            self.btn_refresh.setEnabled(True)
            self.transfer_status.setStyleSheet("color: #4ade80; font-weight: 600;")
            self._refresh_devices()

        def _on_adb_failed(self, msg: str):
            self.progress.setVisible(False)
            self.btn_install_adb.setEnabled(True)
            self.btn_refresh.setEnabled(True)
            self.transfer_status.setText(f"ADB install failed: {msg}")
            self.transfer_status.setStyleSheet("color: #f87171; font-weight: 600;")
            QMessageBox.warning(self, "ADB Install Failed", msg)

        def _connect_wireless(self):
            if not find_adb():
                QMessageBox.information(self, "ADB Required", "Click 'Auto-Install ADB' first before connecting wirelessly.")
                return
            target = self.wifi_edit.text().strip()
            ok, msg = adb_connect_wireless(target)
            self.log_box.appendPlainText(msg)
            if not ok:
                QMessageBox.warning(self, "Wireless ADB", msg)
            self._refresh_devices()

        def _fallback_to_cdn(self):
            dlg = CdnDownloadDialog(self)
            if dlg.exec() == QDialog.Accepted:
                self.dest_root = dlg.dest_root
                self.accept()

        def _browse_dest(self):
            start = self.dest_edit.text().strip() or str(Path.home())
            d = QFileDialog.getExistingDirectory(self, "Select Destination Folder", start)
            if d:
                self.dest_edit.setText(d)

        def _refresh_devices(self):
            self.dev_combo.blockSignals(True)
            self.dev_combo.clear()
            self._devices = []
            adb_exe = find_adb()
            self.btn_install_adb.setVisible(not bool(adb_exe))
            self.btn_wifi_connect.setEnabled(bool(adb_exe))
            if not adb_exe:
                self.dev_status.setText(
                    "ADB (`adb`) was not found. Click 'Auto-Install ADB' above to download portable Google Platform-Tools, "
                    "or use 'No Phone? Download PC Build (CDN)...' below."
                )
                self.dev_status.setStyleSheet("color: #f87171;")
                self.btn_start.setEnabled(False)
                self.dev_combo.blockSignals(False)
                return
            try:
                self._devices = list_adb_devices(adb=adb_exe)
            except Exception as ex:
                self.dev_status.setText(f"Failed to query ADB: {ex}")
                self.dev_status.setStyleSheet("color: #f87171;")
                self.btn_start.setEnabled(False)
                self.dev_combo.blockSignals(False)
                return

            for dev in self._devices:
                self.dev_combo.addItem(dev["label"], dev)
            self.dev_combo.blockSignals(False)

            if not self._devices:
                self.dev_status.setText(
                    "No ADB devices detected. Enable USB Debugging on your phone (or connect Wireless ADB), "
                    "or download the PC build directly via HoYoverse CDN below."
                )
                self.dev_status.setStyleSheet("color: #fbbf24;")
                self.btn_start.setEnabled(False)
                return
            self._on_device_changed(0)

        def _on_device_changed(self, idx: int):
            if idx < 0 or idx >= len(self._devices):
                self.btn_start.setEnabled(False)
                return
            dev = self._devices[idx]
            serial = dev["serial"]
            state = dev["state"]
            if state == "no_permissions":
                self.dev_status.setText(
                    f"Device {serial} has insufficient USB permissions (`no permissions`). "
                    "Add udev rules (e.g. install `android-udev`) or add your user to `plugdev`, replug USB, or connect via Wireless ADB."
                )
                self.dev_status.setStyleSheet("color: #f87171;")
                self.btn_start.setEnabled(False)
                return
            if state == "unauthorized":
                self.dev_status.setText(
                    f"Device {serial} is unauthorized. Unlock your phone and accept the 'Allow USB debugging?' prompt, then click Refresh Devices."
                )
                self.dev_status.setStyleSheet("color: #fbbf24;")
                self.btn_start.setEnabled(False)
                return
            if state != "device":
                self.dev_status.setText(f"Device {serial} is `{state}` and not ready for ADB transfer.")
                self.dev_status.setStyleSheet("color: #fbbf24;")
                self.btn_start.setEnabled(False)
                return

            pkg, apk_paths = detect_zzz_package(serial)
            if not pkg:
                self.dev_status.setText(
                    f"Connected to {serial}, but Zenless Zone Zero (`com.HoYoverse.Nap` / `com.miHoYo.Nap`) was not found on this device."
                )
                self.dev_status.setStyleSheet("color: #fbbf24;")
                self.btn_start.setEnabled(False)
                return

            self._detected_pkg = pkg
            remote_dir, msg = detect_remote_files_dir(serial, pkg)
            if remote_dir:
                self.remote_edit.setText(remote_dir)
                self.dev_status.setText(f"{pkg} ({len(apk_paths)} APKs). {msg}")
                self.dev_status.setStyleSheet("color: #4ade80;")
            else:
                if not self.remote_edit.text().strip():
                    self.remote_edit.setText(f"/sdcard/Download/{pkg}/files")
                self.dev_status.setText(f"Detected {pkg} ({len(apk_paths)} APKs). {msg}")
                self.dev_status.setStyleSheet("color: #fbbf24;")
            self.btn_start.setEnabled(True)

        def _start_pull(self):
            idx = self.dev_combo.currentIndex()
            if idx < 0 or idx >= len(self._devices):
                return
            if not self.chk_files.isChecked() and not self.chk_apks.isChecked():
                QMessageBox.information(self, "Nothing Selected", "Select at least one option to pull.")
                return
            dest = Path(self.dest_edit.text().strip() or str(Path.home() / "OpenZenless_ZZZ_Android")).expanduser()
            serial = self._devices[idx]["serial"]
            remote_dir = self.remote_edit.text().strip()

            self.log_box.clear()
            self.transfer_status.setText("Starting ADB import...")
            self.transfer_status.setStyleSheet("color: #93c5fd; font-weight: 600;")
            self.transfer_status.setVisible(True)
            self.progress.setRange(0, 0)
            self.progress.setVisible(True)
            self.btn_start.setEnabled(False)
            self.btn_refresh.setEnabled(False)
            self.btn_close.setEnabled(False)
            self.btn_fallback_cdn.setEnabled(False)
            self.btn_cancel.setEnabled(True)
            self.log_box.appendPlainText(
                f"Device: {serial} | Package: {self._detected_pkg} | Destination: {dest}"
            )

            self._worker = PhoneImportWorker(
                dest_root=dest,
                serial=serial,
                pkg=self._detected_pkg,
                remote_files_dir=remote_dir,
                pull_files=self.chk_files.isChecked(),
                pull_apks=self.chk_apks.isChecked(),
            )
            self._worker.log_line.connect(self.log_box.appendPlainText)
            self._worker.progress_changed.connect(self._on_progress)
            self._worker.finished_ok.connect(self._on_pull_ok)
            self._worker.failed.connect(self._on_pull_fail)
            self._worker.start()

        def _on_progress(self, pct: int, status_text: str):
            self.transfer_status.setText(status_text)
            self.transfer_status.setVisible(bool(status_text))
            if pct < 0:
                self.progress.setRange(0, 0)
            else:
                self.progress.setRange(0, 100)
                self.progress.setValue(max(0, min(100, pct)))

        def _cancel_pull(self):
            if self._worker:
                self.transfer_status.setText("Cancelling ADB transfer...")
                self.transfer_status.setStyleSheet("color: #fbbf24; font-weight: 600;")
                self.log_box.appendPlainText("Cancellation requested; stopping active ADB process...")
                self._worker.cancel()
                self.btn_cancel.setEnabled(False)

        def _reset_controls(self):
            self.progress.setVisible(False)
            self.btn_start.setEnabled(True)
            self.btn_refresh.setEnabled(True)
            self.btn_close.setEnabled(True)
            self.btn_fallback_cdn.setEnabled(True)
            self.btn_cancel.setEnabled(False)

        def _on_pull_ok(self, out_path: str):
            self._reset_controls()
            self.transfer_status.setStyleSheet("color: #4ade80; font-weight: 600;")
            self.dest_root = Path(out_path)
            self.accept()

        def _on_pull_fail(self, msg: str):
            self._reset_controls()
            self.transfer_status.setText(f"Failed: {msg}")
            self.transfer_status.setStyleSheet("color: #f87171; font-weight: 600;")
            self.log_box.appendPlainText(f"ERROR: {msg}")
            QMessageBox.warning(self, "ADB Import Failed", msg)

        def reject(self):
            for th in (self._worker, self._adb_worker):
                if th is not None and th.isRunning():
                    th.cancel()
                    th.wait(3000)
            super().reject()

    class GameRootDialog(QDialog):
        """Unified Game Data Source Manager for On-Demand CDN, Local Install, Bulk CDN, and Phone ADB."""

        def __init__(self, initial_root: Path, parent=None):
            super().__init__(parent)
            self.setWindowTitle("OpenZenless — Game Data Source Manager")
            _fit_to_screen(self, 680, 500)
            self.selected_root = initial_root

            lay = QVBoxLayout(self)
            lay.setContentsMargins(18, 16, 18, 16)
            lay.setSpacing(12)

            hdr_row = QHBoxLayout()
            hdr_row.setSpacing(8)
            title = QLabel("Game Sources")
            title.setStyleSheet("font-size: 16px; font-weight: 700; color: #f59e0b;")
            hdr_row.addWidget(title)
            hdr_row.addStretch()

            detected = cfg.scan_existing_game_installs()
            self.detected_combo = None
            self.btn_source_menu = QToolButton()
            self.btn_source_menu.setObjectName("menuBtn")
            self.btn_source_menu.setText("☰")
            self.btn_source_menu.setPopupMode(QToolButton.InstantPopup)
            self.btn_source_menu.setToolTip("Bulk CDN Download, Phone ADB, Detected Builds & Tools")
            src_menu = QMenu(self.btn_source_menu)
            act_bulk = QAction("Bulk HoYoverse CDN Download...", self)
            act_bulk.triggered.connect(self._download_from_cdn)
            src_menu.addAction(act_bulk)
            act_adb = QAction("Android Phone (USB / Wi-Fi ADB)...", self)
            act_adb.triggered.connect(self._load_from_phone)
            src_menu.addAction(act_adb)
            src_menu.addSeparator()
            if detected:
                det_menu = src_menu.addMenu(f"Detected Builds ({len(detected)})")
                for dp in detected:
                    fr = cfg.resolve_files_root(dp)
                    plat = "On-Demand CDN" if cfg.is_cdn_workspace_root(dp) else cfg.detect_build_platform(dp, fr)
                    act_det = QAction(f"[{plat}] {dp}", self)
                    act_det.triggered.connect(lambda _chk=False, p=str(dp): self.path_edit.setText(p))
                    det_menu.addAction(act_det)
            act_tools = QAction("Tools && Dependencies...", self)
            act_tools.triggered.connect(self._open_tools)
            src_menu.addAction(act_tools)
            self.btn_source_menu.setMenu(src_menu)
            hdr_row.addWidget(self.btn_source_menu)
            lay.addLayout(hdr_row)

            desc = QLabel(
                "Use zero-install On-Demand CDN streaming or point to a local ZZZ folder."
            )
            desc.setWordWrap(True)
            desc.setStyleSheet("color: #94a3b8; font-size: 11px;")
            lay.addWidget(desc)

            ws_box = QGroupBox("Active Workspace && On-Demand CDN")
            ws_lay = QVBoxLayout(ws_box)
            ws_lay.setSpacing(8)

            if cfg.is_valid_game_root(initial_root):
                start_val = str(initial_root)
            elif detected:
                start_val = str(detected[0])
            else:
                start_val = str(Path.home() / "OpenZenless_ZZZ_CDN")

            path_row = QHBoxLayout()
            path_row.addWidget(QLabel("Workspace:"))
            self.path_edit = QLineEdit(start_val)
            self.path_edit.setPlaceholderText("Select ZZZ folder or On-Demand CDN workspace...")
            self.path_edit.textChanged.connect(lambda _t: self._validate_path())
            btn_browse = QPushButton("Browse...")
            btn_browse.clicked.connect(self._browse)
            path_row.addWidget(self.path_edit, 1)
            path_row.addWidget(btn_browse)
            ws_lay.addLayout(path_row)

            cdn_opts = QHBoxLayout()
            self.chk_auto_cdn = QCheckBox("Auto-pull missing .blk from HoYoverse CDN (On-Demand)")
            self.chk_auto_cdn.setChecked(cfg.is_auto_cdn_pull_enabled())
            self.chk_auto_cdn.stateChanged.connect(lambda _s: self._validate_path())
            cdn_opts.addWidget(self.chk_auto_cdn, 1)
            cdn_opts.addWidget(QLabel("Server:"))
            self.cdn_region_combo = QComboBox()
            for rkey, rmeta in REGIONS.items():
                self.cdn_region_combo.addItem(rmeta["label"], rkey)
            cur_reg_idx = self.cdn_region_combo.findData(cfg.get_cdn_region())
            if cur_reg_idx >= 0:
                self.cdn_region_combo.setCurrentIndex(cur_reg_idx)
            cdn_opts.addWidget(self.cdn_region_combo)
            ws_lay.addLayout(cdn_opts)

            self.status_lbl = QLabel("")
            self.status_lbl.setWordWrap(True)
            self.status_lbl.setStyleSheet("font-size: 11px;")
            ws_lay.addWidget(self.status_lbl)
            lay.addWidget(ws_box)

            def _make_card(card_title: str, body: str, btn_label: str, slot, primary: bool = False) -> QFrame:
                card = QFrame()
                card.setObjectName("sourceCard")
                card.setMinimumHeight(124)
                c_lay = QVBoxLayout(card)
                c_lay.setContentsMargins(14, 12, 14, 12)
                c_lay.setSpacing(8)
                t_lbl = QLabel(card_title)
                t_lbl.setStyleSheet("font-size: 13px; font-weight: 700; color: #f59e0b;" if primary else "font-size: 13px; font-weight: 700; color: #e2e8f0;")
                b_lbl = QLabel(body)
                b_lbl.setWordWrap(True)
                b_lbl.setStyleSheet("color: #94a3b8; font-size: 11px;")
                c_lay.addWidget(t_lbl)
                c_lay.addWidget(b_lbl, 1)
                btn = QPushButton(btn_label)
                btn.setMinimumHeight(28)
                if primary:
                    btn.setObjectName("primaryBtn")
                btn.clicked.connect(slot)
                c_lay.addWidget(btn)
                return card

            cards_row = QHBoxLayout()
            cards_row.setSpacing(12)
            self.card_ondemand = _make_card(
                "On-Demand CDN (Zero-Install)",
                "Browse 196 characters & 320 maps immediately (0 GB upfront) and pull only required .blk files on export.",
                "Start On-Demand Mode",
                self._start_ondemand_mode,
                primary=True,
            )
            self.card_local = _make_card(
                "Local Installation (PC / Android)",
                "Select an existing ZenlessZoneZero Game folder or pulled Android files/ directory on disk.",
                "Browse Local Folder...",
                self._browse,
            )
            cards_row.addWidget(self.card_ondemand, 1)
            cards_row.addWidget(self.card_local, 1)
            lay.addLayout(cards_row, 1)

            btn_row = QHBoxLayout()
            btn_row.setSpacing(8)
            hint_lbl = QLabel("Bulk CDN, Phone ADB & Tools in ☰")
            hint_lbl.setStyleSheet("color: #64748b; font-size: 11px;")
            btn_row.addWidget(hint_lbl)
            btn_row.addStretch()
            self.btn_skip = QPushButton("Cancel")
            self.btn_skip.clicked.connect(self.reject)
            self.btn_continue = QPushButton("Use Selected Workspace")
            self.btn_continue.setObjectName("primaryBtn")
            self.btn_continue.clicked.connect(self._accept_root)
            btn_row.addWidget(self.btn_skip)
            btn_row.addWidget(self.btn_continue)
            lay.addLayout(btn_row)

            self._validate_path()

        def _browse(self):
            start = self.path_edit.text().strip() or str(Path.home())
            d = QFileDialog.getExistingDirectory(self, "Select ZZZ Game Installation", start)
            if d:
                self.path_edit.setText(d)

        def _start_ondemand_mode(self):
            cur = self.path_edit.text().strip()
            cur_p = Path(cur).expanduser() if cur else (Path.home() / "OpenZenless_ZZZ_CDN")
            if cur_p.exists() and cfg.is_valid_game_root(cur_p) and not cfg.is_cdn_workspace_root(cur_p):
                dest = Path.home() / "OpenZenless_ZZZ_CDN"
            else:
                dest = cur_p
            reg = str(self.cdn_region_combo.currentData() or "global")
            cdn_downloader.init_cdn_workspace(dest, region=reg)
            ensure_prebuilt_index_loaded()
            self.chk_auto_cdn.setChecked(True)
            self.path_edit.setText(str(dest))
            self._accept_root()

        def _load_from_phone(self):
            cur = self.path_edit.text().strip()
            default_dest = Path(cur) if (cur and not cur.endswith("_CDN")) else (Path.home() / "OpenZenless_ZZZ_Android")
            dlg = PhoneImportDialog(self, default_dest=default_dest)
            if dlg.exec() == QDialog.Accepted:
                self.path_edit.setText(str(dlg.dest_root))
                self._validate_path()

        def _download_from_cdn(self):
            cur = self.path_edit.text().strip()
            default_dest = Path(cur) if (cur and not cur.endswith("_CDN")) else (Path.home() / "OpenZenless_ZZZ_PC")
            dlg = CdnDownloadDialog(self, default_dest=default_dest)
            if dlg.exec() == QDialog.Accepted:
                self.path_edit.setText(str(dlg.dest_root))
                self._validate_path()

        def _open_tools(self):
            cur = Path(self.path_edit.text().strip() or str(self.selected_root))
            ToolsManagerDialog(cur, self).exec()

        def _validate_path(self):
            text = self.path_edit.text().strip()
            p = Path(text).expanduser() if text else None
            auto_cdn = self.chk_auto_cdn.isChecked()
            if p and cfg.is_cdn_workspace_root(p):
                fr = cfg.resolve_files_root(p)
                n_blk = len(list((fr / "Blocks").glob("*.blk"))) if (fr / "Blocks").is_dir() else 0
                self.status_lbl.setText(
                    f"Ready: On-Demand CDN Workspace ({n_blk:,} cached .blk) at {p}"
                )
                self.status_lbl.setStyleSheet("color: #4ade80;")
                self.btn_continue.setEnabled(True)
            elif p and cfg.is_valid_game_root(p):
                fr = cfg.resolve_files_root(p)
                plat = cfg.detect_build_platform(p, fr)
                extra = " (missing .blks will auto-pull via CDN)" if auto_cdn else ""
                self.status_lbl.setText(f"Detected valid ZZZ files ({plat}) at: {fr}{extra}")
                self.status_lbl.setStyleSheet("color: #4ade80;")
                self.btn_continue.setEnabled(True)
            elif p and auto_cdn:
                self.status_lbl.setText(
                    f"Ready for On-Demand CDN Mode — will initialize workspace at {p} with the bundled catalog."
                )
                self.status_lbl.setStyleSheet("color: #93c5fd;")
                self.btn_continue.setEnabled(True)
            else:
                self.status_lbl.setText(
                    "No ZZZ Blocks/ or .blk/.pck files detected yet. Choose one of the 4 sources below or enable On-Demand Mode."
                )
                self.status_lbl.setStyleSheet("color: #fbbf24;")
                self.btn_continue.setEnabled(False)

        def _accept_root(self):
            raw = self.path_edit.text().strip() or str(Path.home() / "OpenZenless_ZZZ_CDN")
            p = Path(raw).expanduser()
            auto_cdn = self.chk_auto_cdn.isChecked()
            reg = str(self.cdn_region_combo.currentData() or "global")
            cfg.set_cdn_preferences(auto_pull=auto_cdn, region=reg)
            if auto_cdn and not cfg.is_valid_game_root(p):
                cdn_downloader.init_cdn_workspace(p, region=reg)
            self.selected_root = p
            cfg.GAME_ROOT = p
            cfg.save_user_config({"game_root": str(p)})
            self.accept()

    def _open_crash_folder():
        cfg.CRASH_REPORTS_DIR.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(cfg.CRASH_REPORTS_DIR)))

    def _copy_and_open_github(markdown_text: str, gh_url: str, btn: QPushButton | None = None):
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(markdown_text)
        QDesktopServices.openUrl(QUrl(gh_url))
        if btn is not None:
            btn.setText("Opened GitHub (Copied!)")

    class ErrorReportDialog(QDialog):
        def __init__(self, report: dict, parent=None):
            super().__init__(parent)
            self.report = report
            self.setWindowTitle("OpenZenless — Unexpected Error Report")
            _fit_to_screen(self, 740, 560)
            lay = QVBoxLayout(self)
            lay.setContentsMargins(14, 14, 14, 14)
            lay.setSpacing(10)

            banner = QFrame()
            banner.setStyleSheet(
                "QFrame { background-color: #1d1520; border: 1px solid #ef4444; border-radius: 8px; }"
            )
            b_lay = QVBoxLayout(banner)
            b_lay.setContentsMargins(12, 10, 12, 10)
            b_lay.setSpacing(4)
            ttl = QLabel(str(report.get("title") or "Unexpected Error"))
            ttl.setWordWrap(True)
            ttl.setStyleSheet("color: #fca5a5; font-size: 14px; font-weight: 700; border: none; background: transparent;")
            b_lay.addWidget(ttl)
            md_path = str(report.get("md_path") or "")
            note_txt = (
                "An automatic redacted crash report was saved locally (home directory & username scrubbed)."
                + (f"\nSaved to: {md_path}" if md_path else "")
            )
            sub = QLabel(note_txt)
            sub.setWordWrap(True)
            sub.setStyleSheet("color: #cbd5e1; font-size: 11px; border: none; background: transparent;")
            b_lay.addWidget(sub)
            lay.addWidget(banner)

            self.preview = QPlainTextEdit()
            self.preview.setReadOnly(True)
            self.preview.setFont(QFont("Monospace", 9))
            self.preview.setPlainText(str(report.get("markdown") or error_reporting.format_report_markdown(report)))
            lay.addWidget(self.preview, 1)

            self.chk_auto = QCheckBox("Auto-open this dialog on unexpected errors")
            self.chk_auto.setChecked(cfg.is_auto_error_reporting_enabled())
            self.chk_auto.toggled.connect(cfg.set_auto_error_reporting)
            lay.addWidget(self.chk_auto)

            btn_row = QHBoxLayout()
            self.btn_github = QPushButton("Report on GitHub")
            self.btn_github.setObjectName("primaryBtn")
            self.btn_github.setToolTip("Copies full report to clipboard and opens a pre-filled GitHub Issue")
            self.btn_github.clicked.connect(
                lambda: _copy_and_open_github(
                    self.preview.toPlainText(),
                    str(self.report.get("github_url") or cfg.GITHUB_ISSUES_URL),
                    self.btn_github,
                )
            )
            self.btn_copy = QPushButton("Copy Report")
            self.btn_copy.clicked.connect(self._copy_report)
            self.btn_folder = QPushButton("Open Crash Folder")
            self.btn_folder.clicked.connect(_open_crash_folder)
            self.btn_close = QPushButton("Close")
            self.btn_close.clicked.connect(self.accept)
            btn_row.addWidget(self.btn_github)
            btn_row.addWidget(self.btn_copy)
            btn_row.addWidget(self.btn_folder)
            btn_row.addStretch()
            btn_row.addWidget(self.btn_close)
            lay.addLayout(btn_row)

        def _copy_report(self):
            cb = QApplication.clipboard()
            if cb is not None:
                cb.setText(self.preview.toPlainText())
            self.btn_copy.setText("Copied!")

    class CrashReportsDialog(QDialog):
        def __init__(self, parent=None):
            super().__init__(parent)
            self.setWindowTitle("OpenZenless — Report Bug & Crash Logs")
            _fit_to_screen(self, 860, 600)
            lay = QVBoxLayout(self)
            lay.setContentsMargins(14, 14, 14, 14)
            lay.setSpacing(10)

            top_row = QHBoxLayout()
            hdr = QLabel("Captured Crash & Error Logs (home directories and usernames automatically scrubbed)")
            hdr.setStyleSheet("color: #cbd5e1; font-size: 12px; font-weight: 600;")
            self.chk_auto = QCheckBox("Enable Auto Error Reporting")
            self.chk_auto.setChecked(cfg.is_auto_error_reporting_enabled())
            self.chk_auto.toggled.connect(cfg.set_auto_error_reporting)
            top_row.addWidget(hdr, 1)
            top_row.addWidget(self.chk_auto)
            lay.addLayout(top_row)

            split = QSplitter(Qt.Horizontal)
            self.report_list = QListWidget()
            self.report_list.currentRowChanged.connect(self._on_select)
            self.preview = QPlainTextEdit()
            self.preview.setReadOnly(True)
            self.preview.setFont(QFont("Monospace", 9))
            split.addWidget(self.report_list)
            split.addWidget(self.preview)
            split.setStretchFactor(0, 1)
            split.setStretchFactor(1, 2)
            lay.addWidget(split, 1)

            btn_row = QHBoxLayout()
            self.btn_report_sel = QPushButton("Report Selected on GitHub")
            self.btn_report_sel.setObjectName("primaryBtn")
            self.btn_report_sel.clicked.connect(self._report_selected)
            self.btn_new_bug = QPushButton("New Bug Report (GitHub)")
            self.btn_new_bug.clicked.connect(self._new_bug_report)
            self.btn_copy = QPushButton("Copy")
            self.btn_copy.clicked.connect(self._copy_preview)
            self.btn_folder = QPushButton("Open Folder")
            self.btn_folder.clicked.connect(_open_crash_folder)
            self.btn_clear = QPushButton("Clear Logs")
            self.btn_clear.clicked.connect(self._clear_logs)
            self.btn_close = QPushButton("Close")
            self.btn_close.clicked.connect(self.accept)
            btn_row.addWidget(self.btn_report_sel)
            btn_row.addWidget(self.btn_new_bug)
            btn_row.addWidget(self.btn_copy)
            btn_row.addWidget(self.btn_folder)
            btn_row.addWidget(self.btn_clear)
            btn_row.addStretch()
            btn_row.addWidget(self.btn_close)
            lay.addLayout(btn_row)

            self._reports: list[dict] = []
            self._reload_list()

        def _reload_list(self):
            self._reports = error_reporting.list_crash_reports(limit=30)
            self.report_list.clear()
            for rep in self._reports:
                ts = str(rep.get("timestamp") or "").replace(" UTC", "")
                ctx = str(rep.get("context") or "runtime")
                ttl = str(rep.get("title") or "Unexpected Error")
                self.report_list.addItem(QListWidgetItem(f"[{ts}] ({ctx}) {ttl[:60]}"))
            if self._reports:
                self.report_list.setCurrentRow(0)
                self.btn_report_sel.setEnabled(True)
                self.btn_copy.setEnabled(True)
            else:
                self.preview.setPlainText(
                    "No crash reports recorded yet.\n\n"
                    "Click 'New Bug Report (GitHub)' to submit diagnostics or feature feedback directly."
                )
                self.btn_report_sel.setEnabled(False)
                self.btn_copy.setEnabled(False)

        def _on_select(self, row: int):
            if 0 <= row < len(self._reports):
                rep = self._reports[row]
                self.preview.setPlainText(str(rep.get("markdown") or error_reporting.format_report_markdown(rep)))

        def _report_selected(self):
            row = self.report_list.currentRow()
            if 0 <= row < len(self._reports):
                rep = self._reports[row]
                _copy_and_open_github(
                    self.preview.toPlainText(),
                    str(rep.get("github_url") or error_reporting.build_github_issue_url(rep)),
                    self.btn_report_sel,
                )

        def _new_bug_report(self):
            rep = error_reporting.capture_error_report(
                title="Bug Report",
                message="Describe what happened and steps to reproduce:",
                context="manual",
                save=False,
            )
            _copy_and_open_github(rep["markdown"], rep["github_url"], self.btn_new_bug)

        def _copy_preview(self):
            cb = QApplication.clipboard()
            if cb is not None:
                cb.setText(self.preview.toPlainText())
            self.btn_copy.setText("Copied!")

        def _clear_logs(self):
            error_reporting.clear_crash_reports()
            self._reload_list()

    class BlkExplorerWindow(QMainWindow):
        _ErrorReportDialog = ErrorReportDialog
        _CrashReportsDialog = CrashReportsDialog
        def __init__(self, initial_root: Path):
            super().__init__()
            self.setWindowTitle("OpenZenless — ZZZ Proprietary File Explorer")
            if cfg.LOGO_ICON.is_file():
                self.setWindowIcon(QIcon(str(cfg.LOGO_ICON)))
            _fit_to_screen(self, 1500, 920)
            self.game_root = initial_root
            self.files_root = cfg.resolve_files_root(initial_root)
            self.current_dir: Path | None = None
            self.current_container: Path | None = None
            self.current_bnk_bytes: bytes | None = None
            self.current_bnk_parent: Path | None = None
            self.current_bnk_parent_offset: int = 0
            self.current_mode = "dir"
            self.all_rows: list[dict] = []
            self.hex_file: Path | None = None
            self.hex_offset = 0
            self.workers: list[QThread] = []

            self.stage_blocks = self._load_stage_blocks()
            self.curated_maps = load_curated_map_index()
            self.char_blocks = self._load_char_blocks()
            self.char_names = load_character_names()
            self.entities_index = load_oz_entities_index()
            self.media_index = load_oz_media_index()
            self.texture_sections = load_texture_sections()
            self.audio_groups_cache: list[dict] | None = None
            self.basic_all_items: list[dict] = []

            self.portrait_store = portraits.get_portrait_store()
            self.portrait_store.set_game_root(self.game_root)
            self.portrait_catalog = self.portrait_store.load_cached_catalog()
            self._pix_cache: dict[tuple[str, int, str], QPixmap] = {}
            self._url_tree_items: dict[str, list[QTreeWidgetItem]] = {}
            self._selected_portrait_url: str = ""
            self._closing_app = False
            self._err_dialog_open = False
            self.portrait_sigs = _PortraitSignals(self)
            self.portrait_sigs.catalog_ready.connect(self._on_portrait_catalog_ready)
            self.portrait_sigs.image_ready.connect(self._on_portrait_image_ready)

            self._build_ui()
            self._populate_tree()
            self._populate_basic_categories()
            self._refresh_version_badge()
            self.portrait_store.refresh_catalog_async(on_ready=self.portrait_sigs.catalog_ready.emit)
            if self.files_root.exists():
                self.open_directory(self.files_root)

        def _load_stage_blocks(self) -> dict[str, list[str]]:
            return load_stage_index()

        def _load_char_blocks(self) -> dict[str, list[str]]:
            return load_character_index()

        def _prune_workers(self):
            self.workers = [th for th in self.workers if th.isRunning()]

        def _track_worker(self, w: QThread):
            self._prune_workers()
            self.workers.append(w)
            w.finished.connect(self._prune_workers)

        def _build_ui(self):
            root_widget = QWidget()
            root_layout = QVBoxLayout(root_widget)
            root_layout.setContentsMargins(0, 0, 0, 0)
            root_layout.setSpacing(0)
            self.setCentralWidget(root_widget)

            header = QWidget()
            header.setObjectName("headerBanner")
            header.setFixedHeight(44)
            h_lay = QHBoxLayout(header)
            h_lay.setContentsMargins(12, 6, 12, 6)
            h_lay.setSpacing(10)

            logo_lbl = QLabel()
            if cfg.LOGO_HEADER.is_file():
                pix = QPixmap(str(cfg.LOGO_HEADER))
                if not pix.isNull():
                    logo_lbl.setPixmap(pix.scaledToHeight(24, Qt.SmoothTransformation))
            else:
                logo_lbl.setText("OpenZenless")
                logo_lbl.setStyleSheet("font-size: 16px; font-weight: 700; color: #f59e0b;")
            h_lay.addWidget(logo_lbl)

            mode_tabs = QFrame()
            mode_tabs.setObjectName("modeTabs")
            tab_lay = QHBoxLayout(mode_tabs)
            tab_lay.setContentsMargins(2, 2, 2, 2)
            tab_lay.setSpacing(2)

            self.btn_mode_basic = QPushButton("Basic")
            self.btn_mode_basic.setObjectName("modeBtn")
            self.btn_mode_basic.setCheckable(True)
            self.btn_mode_basic.setChecked(True)
            self.btn_mode_basic.clicked.connect(lambda: self._switch_mode(0))
            tab_lay.addWidget(self.btn_mode_basic)

            self.btn_mode_adv = QPushButton("Advanced")
            self.btn_mode_adv.setObjectName("modeBtn")
            self.btn_mode_adv.setCheckable(True)
            self.btn_mode_adv.clicked.connect(lambda: self._switch_mode(1))
            tab_lay.addWidget(self.btn_mode_adv)

            self.btn_mode_viewer = QPushButton("3D Viewer")
            self.btn_mode_viewer.setObjectName("modeBtn")
            self.btn_mode_viewer.setCheckable(True)
            self.btn_mode_viewer.setToolTip("Interactive 3D GLB + Catalog Viewer for exported Characters & Maps")
            self.btn_mode_viewer.clicked.connect(lambda: self._switch_mode(2))
            tab_lay.addWidget(self.btn_mode_viewer)

            h_lay.addWidget(mode_tabs)
            h_lay.addStretch()

            self.btn_batch_export = QPushButton("Export...")
            self.btn_batch_export.setObjectName("primaryBtn")
            self.btn_batch_export.setToolTip("Batch export characters, animations, scenes, fonts, audio, or full game (Ctrl+E)")
            self.btn_batch_export.clicked.connect(self.open_batch_export_dialog)
            h_lay.addWidget(self.btn_batch_export)

            self.btn_more = QToolButton()
            self.btn_more.setObjectName("menuBtn")
            self.btn_more.setText("☰")
            self.btn_more.setPopupMode(QToolButton.InstantPopup)
            self.btn_more.setToolTip("Menu: Game Sources, Asset Map, Tools, Settings & Docs")
            more_menu = QMenu(self.btn_more)
            self.act_sources = QAction("Game Sources...", self)
            self.act_sources.triggered.connect(self.choose_root_folder)
            more_menu.addAction(self.act_sources)
            more_menu.addSeparator()
            self.act_rebuild_map = QAction("Rebuild / Validate Asset Map...", self)
            self.act_rebuild_map.triggered.connect(self.rebuild_asset_map)
            more_menu.addAction(self.act_rebuild_map)
            self.act_tools = QAction("Tools && Dependencies...", self)
            self.act_tools.triggered.connect(self.show_version_dialog)
            more_menu.addAction(self.act_tools)
            self.act_output = QAction("Output Folder...", self)
            self.act_output.triggered.connect(self._choose_output_root)
            more_menu.addAction(self.act_output)
            more_menu.addSeparator()
            self.act_quick_guide = QAction("Quick Guide (F1)", self)
            self.act_quick_guide.triggered.connect(self.show_quick_guide_dialog)
            more_menu.addAction(self.act_quick_guide)
            self.act_docs = QAction("Documentation && Guides...", self)
            self.act_docs.triggered.connect(self.show_docs_dialog)
            more_menu.addAction(self.act_docs)
            more_menu.addSeparator()
            self.act_auto_error_report = QAction("Auto Error Reporting", self)
            self.act_auto_error_report.setCheckable(True)
            self.act_auto_error_report.setChecked(cfg.is_auto_error_reporting_enabled())
            self.act_auto_error_report.toggled.connect(self._toggle_auto_error_reporting)
            more_menu.addAction(self.act_auto_error_report)
            self.act_crash_reports = QAction("Report Bug && Crash Logs...", self)
            self.act_crash_reports.triggered.connect(self.show_crash_reports_dialog)
            more_menu.addAction(self.act_crash_reports)
            more_menu.addSeparator()
            self.act_about = QAction("About OpenZenless", self)
            self.act_about.triggered.connect(self.show_about_dialog)
            more_menu.addAction(self.act_about)
            self.btn_more.setMenu(more_menu)
            h_lay.addWidget(self.btn_more)

            root_layout.addWidget(header)

            self.mode_stack = QStackedWidget()
            root_layout.addWidget(self.mode_stack, 1)

            self.basic_page = self._build_basic_page()
            self.mode_stack.addWidget(self.basic_page)

            splitter = QSplitter(Qt.Horizontal)
            splitter.setContentsMargins(8, 8, 8, 8)
            self.mode_stack.addWidget(splitter)

            self.tree = QTreeWidget()
            self.tree.setHeaderLabels(["Game Archive / Virtual Bookmarks"])
            self.tree.itemExpanded.connect(self._on_tree_expanded)
            self.tree.itemClicked.connect(self._on_tree_clicked)
            splitter.addWidget(self.tree)

            center_box = QWidget()
            center_lay = QVBoxLayout(center_box)
            center_lay.setContentsMargins(0, 0, 0, 0)
            center_lay.setSpacing(6)

            nav_row = QHBoxLayout()
            nav_row.setSpacing(6)
            self.btn_up = QPushButton("Up")
            self.btn_up.setToolTip("Go to parent folder (Backspace)")
            self.btn_up.clicked.connect(self.go_up)
            nav_row.addWidget(self.btn_up)

            self.path_bar = QLineEdit()
            self.path_bar.setPlaceholderText("Path or container...")
            self.path_bar.returnPressed.connect(self._on_path_entered)
            nav_row.addWidget(self.path_bar, 1)

            self.btn_open_view = QPushButton("Open / View")
            self.btn_open_view.setToolTip("Open folder/container or view selected file (Enter)")
            self.btn_open_view.clicked.connect(self.open_selected_item)
            self.btn_open_view.setEnabled(False)
            nav_row.addWidget(self.btn_open_view)

            self.btn_export = QPushButton("Export Selected")
            self.btn_export.clicked.connect(self.export_selected_item)
            self.btn_export.setEnabled(False)
            nav_row.addWidget(self.btn_export)
            center_lay.addLayout(nav_row)

            filter_row = QHBoxLayout()
            filter_row.setSpacing(6)
            self.search_box = QLineEdit()
            self.search_box.setPlaceholderText("Filter... (Ctrl+F)")
            self.search_box.textChanged.connect(self._apply_filter)
            filter_row.addWidget(self.search_box, 1)

            self.type_filter = QComboBox()
            self.type_filter.setMinimumWidth(140)
            self.type_filter.addItem("All Types")
            self.type_filter.currentTextChanged.connect(self._apply_filter)
            filter_row.addWidget(self.type_filter)
            center_lay.addLayout(filter_row)

            QShortcut(QKeySequence("Ctrl+F"), self, activated=self._focus_search)
            QShortcut(QKeySequence("Ctrl+E"), self, activated=self.open_batch_export_dialog)
            QShortcut(QKeySequence("F5"), self, activated=self._refresh_current_view)
            QShortcut(QKeySequence(Qt.Key_F1), self, activated=self.show_quick_guide_dialog)

            self.table = QTableWidget(0, 4)
            self.table.setHorizontalHeaderLabels(["Name", "Type / Format", "Size", "Details / Path"])
            self.table.setAlternatingRowColors(True)
            self.table.setSelectionBehavior(QTableWidget.SelectRows)
            self.table.setEditTriggers(QTableWidget.NoEditTriggers)
            self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Interactive)
            self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
            self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
            self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
            self.table.setColumnWidth(0, 260)
            self.table.itemSelectionChanged.connect(self._on_table_selection)
            self.table.itemDoubleClicked.connect(self._on_table_double_click)
            QShortcut(QKeySequence(Qt.Key_Backspace), self.table, activated=self.go_up, context=Qt.WidgetWithChildrenShortcut)
            QShortcut(QKeySequence(Qt.Key_Return), self.table, activated=self.open_selected_item, context=Qt.WidgetWithChildrenShortcut)
            QShortcut(QKeySequence(Qt.Key_Enter), self.table, activated=self.open_selected_item, context=Qt.WidgetWithChildrenShortcut)
            center_lay.addWidget(self.table)
            splitter.addWidget(center_box)

            self.tabs = QTabWidget()
            self.props_view = QPlainTextEdit()
            self.props_view.setReadOnly(True)
            self.props_view.setFont(QFont("JetBrains Mono, Consolas, monospace", 10))
            self.tabs.addTab(self.props_view, "Properties / Dump")

            prev_w = QWidget()
            prev_lay = QVBoxLayout(prev_w)
            self.preview_info = QLabel("Select a Texture2D/Sprite inside a .blk to decode & preview.")
            self.preview_info.setWordWrap(True)
            self.btn_preview_tex = QPushButton("Decode & Preview Texture (CLI)")
            self.btn_preview_tex.clicked.connect(self.preview_selected_texture)
            self.btn_preview_tex.setVisible(False)
            self.btn_preview_tex.setEnabled(False)
            self.preview_img = QLabel()
            self.preview_img.setAlignment(Qt.AlignCenter)
            self.preview_img.setFrameShape(QFrame.StyledPanel)
            prev_lay.addWidget(self.preview_info)
            prev_lay.addWidget(self.btn_preview_tex)
            prev_lay.addWidget(self.preview_img, 1)
            self.tabs.addTab(prev_w, "Visual Preview")

            hex_w = QWidget()
            hex_lay = QVBoxLayout(hex_w)
            hex_bar = QHBoxLayout()
            self.hex_offset_edit = QLineEdit("0x0")
            self.hex_offset_edit.setMaximumWidth(140)
            self.hex_offset_edit.returnPressed.connect(self._jump_hex_offset)
            btn_go_hex = QPushButton("Jump Offset")
            btn_go_hex.clicked.connect(self._jump_hex_offset)
            btn_next_hex = QPushButton("Next 4 KB")
            btn_next_hex.clicked.connect(lambda: self._load_hex_chunk(self.hex_offset + 4096))
            btn_prev_hex = QPushButton("Prev 4 KB")
            btn_prev_hex.clicked.connect(lambda: self._load_hex_chunk(max(0, self.hex_offset - 4096)))
            hex_bar.addWidget(QLabel("Offset:"))
            hex_bar.addWidget(self.hex_offset_edit)
            hex_bar.addWidget(btn_go_hex)
            hex_bar.addWidget(btn_prev_hex)
            hex_bar.addWidget(btn_next_hex)
            hex_bar.addStretch()
            self.hex_view = QPlainTextEdit()
            self.hex_view.setReadOnly(True)
            self.hex_view.setFont(QFont("JetBrains Mono, Consolas, monospace", 10))
            hex_lay.addLayout(hex_bar)
            hex_lay.addWidget(self.hex_view, 1)
            self.tabs.addTab(hex_w, "Hex Viewer")

            splitter.addWidget(self.tabs)
            splitter.setSizes([250, 760, 490])

            self.viewer_page = self._build_viewer_page()
            self.mode_stack.addWidget(self.viewer_page)

            self.status = QStatusBar()
            self.status.setSizeGripEnabled(False)
            self.progress = QProgressBar()
            self.progress.setMaximumWidth(160)
            self.progress.setMaximumHeight(14)
            self.progress.setVisible(False)
            self.status.addPermanentWidget(self.progress)
            self.status_source_pill = QPushButton("Loading source...")
            self.status_source_pill.setObjectName("statusPill")
            self.status_source_pill.setCursor(Qt.PointingHandCursor)
            self.status_source_pill.clicked.connect(self.choose_root_folder)
            self.status.addPermanentWidget(self.status_source_pill)
            self.status_tools_pill = QPushButton("● Checking tools")
            self.status_tools_pill.setObjectName("statusPill")
            self.status_tools_pill.setCursor(Qt.PointingHandCursor)
            self.status_tools_pill.clicked.connect(self.show_version_dialog)
            self.status.addPermanentWidget(self.status_tools_pill)
            self.status_ver_lbl = QLabel(f"v{__version__}")
            self.status_ver_lbl.setObjectName("statusVerLbl")
            self.status.addPermanentWidget(self.status_ver_lbl)
            self.header_version_pill = self.status_source_pill
            self.setStatusBar(self.status)

        def _switch_mode(self, idx: int):
            prev_idx = self.mode_stack.currentIndex()
            error_reporting.record_breadcrumb(f"Switch tab -> {('Basic', 'Advanced', '3D Viewer')[idx]}")
            if prev_idx == 2 and idx != 2 and hasattr(self, "viewer_widget"):
                self.viewer_widget.unload_scene("left 3D Viewer")
            self.mode_stack.setCurrentIndex(idx)
            self.btn_mode_basic.setChecked(idx == 0)
            self.btn_mode_adv.setChecked(idx == 1)
            self.btn_mode_viewer.setChecked(idx == 2)
            if idx == 2:
                self.viewer_widget.refresh_catalog()

        def _focus_search(self):
            idx = self.mode_stack.currentIndex()
            if idx == 0:
                self.basic_search.setFocus()
                self.basic_search.selectAll()
            elif idx == 1:
                self.search_box.setFocus()
                self.search_box.selectAll()
            elif idx == 2 and hasattr(self, "viewer_widget") and hasattr(self.viewer_widget, "search_edit"):
                self.viewer_widget.search_edit.setFocus()
                self.viewer_widget.search_edit.selectAll()

        def _release_viewer_before_heavy_task(self, reason: str = "starting task"):
            if hasattr(self, "viewer_widget") and self.viewer_widget.has_loaded_scene():
                self.viewer_widget.unload_scene(reason)

        def _build_viewer_page(self) -> QWidget:
            if NativeViewerWidget is not None:
                self.viewer_widget = NativeViewerWidget(
                    choose_output_cb=self._choose_output_root,
                    game_root_cb=lambda: self.game_root,
                )
                return self.viewer_widget

            class _FallbackViewerWidget(QWidget):
                def __init__(self, parent=None):
                    super().__init__(parent)
                    self._worker: BatchExportWorker | None = None
                    lay = QVBoxLayout(self)
                    lay.setContentsMargins(28, 28, 28, 28)
                    lay.setSpacing(12)
                    title = QLabel("3D Viewer Dependencies Required")
                    title.setStyleSheet("font-size: 16px; font-weight: 700; color: #f59e0b;")
                    lay.addWidget(title)
                    msg = QLabel(
                        "The native OpenGL 3D Viewer requires `numpy`, `PyOpenGL`, and `pygltflib` "
                        "(plus system OpenGL drivers).\n\n"
                        f"Import error: {_VIEWER_IMPORT_ERR}"
                    )
                    msg.setWordWrap(True)
                    msg.setStyleSheet("color: #cbd5e1;")
                    lay.addWidget(msg)
                    self.btn_install = QPushButton("Install 3D Viewer Dependencies (numpy, PyOpenGL, pygltflib)")
                    self.btn_install.setObjectName("primaryBtn")
                    self.btn_install.clicked.connect(self._install_deps)
                    lay.addWidget(self.btn_install, alignment=Qt.AlignLeft)
                    self.log_box = QPlainTextEdit()
                    self.log_box.setReadOnly(True)
                    self.log_box.setVisible(False)
                    lay.addWidget(self.log_box, 1)
                    lay.addStretch()

                def _install_deps(self):
                    if self._worker and self._worker.isRunning():
                        return
                    self.btn_install.setEnabled(False)
                    self.log_box.setVisible(True)
                    self.log_box.clear()

                    def _task(cb):
                        cmd = [sys.executable, "-m", "pip", "install", "numpy", "PyOpenGL", "pygltflib"]
                        cb("$ " + " ".join(cmd))
                        proc = subprocess.Popen(
                            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8", errors="replace", bufsize=1,
                            **cfg.subprocess_no_window_kwargs(),
                        )
                        assert proc.stdout is not None
                        for ln in proc.stdout:
                            cb(ln.rstrip("\n"))
                        return proc.wait()

                    self._worker = BatchExportWorker(_task)
                    self._worker.log_line.connect(self.log_box.appendPlainText)
                    self._worker.finished_rc.connect(lambda rc: (
                        self.btn_install.setEnabled(True),
                        QMessageBox.information(
                            self, "3D Viewer Dependencies",
                            "Installed! Restart OpenZenless to enable the Native 3D Viewer."
                            if rc == 0 else f"pip exited with code {rc}; see log.",
                        ),
                    ))
                    self._worker.failed.connect(lambda err: (
                        self.btn_install.setEnabled(True),
                        self.log_box.appendPlainText(f"[ERROR] {err}"),
                    ))
                    self._worker.start()

                def unload_scene(self, _reason: str = ""):
                    pass

                def has_loaded_scene(self) -> bool:
                    return False

                def refresh_catalog(self):
                    pass

                def shutdown(self):
                    if self._worker and self._worker.isRunning():
                        self._worker.wait(2000)

            self.viewer_widget = _FallbackViewerWidget(self)
            return self.viewer_widget

        def _choose_output_root(self):
            d = QFileDialog.getExistingDirectory(self, "Select Export Output Root (containing Exports / Characters / Maps_Combined)", str(cfg.FINAL_ROOT))
            if d:
                self.apply_output_root(Path(d))

        def apply_output_root(self, new_root: Path):
            cfg.set_final_root(new_root)
            self._reload_indexes()
            self.viewer_widget.refresh_catalog()
            self.status.showMessage(f"Output Root set to {cfg.FINAL_ROOT}")

        def _build_basic_page(self) -> QWidget:
            page = QSplitter(Qt.Horizontal)
            page.setContentsMargins(8, 8, 8, 8)

            self.basic_cats = QListWidget()
            self.basic_cats.setMinimumWidth(165)
            self.basic_cats.setMaximumWidth(205)
            self.basic_cats.currentRowChanged.connect(self._on_basic_category_changed)
            page.addWidget(self.basic_cats)

            mid = QWidget()
            mid_lay = QVBoxLayout(mid)
            mid_lay.setContentsMargins(0, 0, 0, 0)
            mid_lay.setSpacing(6)
            top_filter_row = QHBoxLayout()
            top_filter_row.setSpacing(6)
            self.basic_search = QLineEdit()
            self.basic_search.setPlaceholderText("Search items... (Ctrl+F)")
            self.basic_search.textChanged.connect(self._filter_basic_items)
            top_filter_row.addWidget(self.basic_search, 3)

            self.basic_kind_combo = QComboBox()
            self.basic_kind_combo.setMinimumWidth(150)
            self.basic_kind_combo.setToolTip("Filter by detected type / category")
            self.basic_kind_combo.currentIndexChanged.connect(self._on_basic_kind_changed)
            top_filter_row.addWidget(self.basic_kind_combo, 2)
            mid_lay.addLayout(top_filter_row)

            self.basic_tree = QTreeWidget()
            self.basic_tree.setIconSize(QSize(26, 26))
            self.basic_tree.setHeaderLabels(["Name / Group", "Count / Status", "Identifier"])
            self.basic_tree.setAlternatingRowColors(True)
            self.basic_tree.setRootIsDecorated(True)
            self.basic_tree.setUniformRowHeights(True)
            self.basic_tree.setSelectionMode(QAbstractItemView.SingleSelection)
            self.basic_tree.setSortingEnabled(False)
            hdr = self.basic_tree.header()
            hdr.setSectionResizeMode(0, QHeaderView.Interactive)
            hdr.setSectionResizeMode(1, QHeaderView.ResizeToContents)
            hdr.setSectionResizeMode(2, QHeaderView.Stretch)
            self.basic_tree.setColumnWidth(0, 260)
            self.basic_tree.itemSelectionChanged.connect(self._on_basic_item_selected)
            self.basic_tree.itemDoubleClicked.connect(lambda _it, _col: self._basic_inspect_in_advanced())
            mid_lay.addWidget(self.basic_tree)
            page.addWidget(mid)

            detail = QWidget()
            detail.setMinimumWidth(340)
            detail.setMaximumWidth(455)
            d_lay = QVBoxLayout(detail)
            d_lay.setContentsMargins(6, 0, 0, 0)
            d_lay.setSpacing(8)

            self.basic_hero = QFrame()
            self.basic_hero.setObjectName("detailHero")
            hero_lay = QHBoxLayout(self.basic_hero)
            hero_lay.setContentsMargins(12, 10, 12, 10)
            hero_lay.setSpacing(12)

            self.basic_avatar_lbl = QLabel()
            self.basic_avatar_lbl.setFixedSize(70, 70)
            self.basic_avatar_lbl.setAlignment(Qt.AlignCenter)
            hero_lay.addWidget(self.basic_avatar_lbl)

            hero_meta = QVBoxLayout()
            hero_meta.setContentsMargins(0, 0, 0, 0)
            hero_meta.setSpacing(3)
            self.basic_title = QLabel("Select an item to inspect")
            self.basic_title.setStyleSheet("font-size: 15px; font-weight: 700; color: #f8fafc;")
            self.basic_title.setWordWrap(True)
            hero_meta.addWidget(self.basic_title)

            self.basic_subtitle = QLabel("")
            self.basic_subtitle.setStyleSheet("font-size: 11px; color: #94a3b8; font-family: 'JetBrains Mono', Consolas, monospace;")
            self.basic_subtitle.setMinimumWidth(0)
            self.basic_subtitle.setTextInteractionFlags(Qt.TextSelectableByMouse)
            hero_meta.addWidget(self.basic_subtitle)

            self.basic_badges_row = QHBoxLayout()
            self.basic_badges_row.setContentsMargins(0, 2, 0, 0)
            self.basic_badges_row.setSpacing(5)
            self.basic_badge_labels: list[QLabel] = []
            for _ in range(4):
                b_lbl = QLabel()
                b_lbl.setObjectName("badgePill")
                b_lbl.setVisible(False)
                self.basic_badges_row.addWidget(b_lbl)
                self.basic_badge_labels.append(b_lbl)
            self.basic_badges_row.addStretch()
            hero_meta.addLayout(self.basic_badges_row)
            hero_lay.addLayout(hero_meta, 1)
            d_lay.addWidget(self.basic_hero)

            stat_grid = QGridLayout()
            stat_grid.setContentsMargins(0, 0, 0, 0)
            stat_grid.setSpacing(6)
            self.stat_cards: list[tuple[QFrame, QLabel, QLabel]] = []
            for i in range(4):
                card = QFrame()
                card.setObjectName("statCard")
                c_lay = QVBoxLayout(card)
                c_lay.setContentsMargins(9, 6, 9, 6)
                c_lay.setSpacing(2)
                k_lbl = QLabel("—")
                k_lbl.setStyleSheet("font-size: 9px; font-weight: 700; color: #64748b;")
                v_lbl = QLabel("—")
                v_lbl.setStyleSheet("font-size: 12px; font-weight: 600; color: #e2e8f0;")
                v_lbl.setMinimumWidth(0)
                c_lay.addWidget(k_lbl)
                c_lay.addWidget(v_lbl)
                stat_grid.addWidget(card, i // 2, i % 2)
                self.stat_cards.append((card, k_lbl, v_lbl))
            d_lay.addLayout(stat_grid)

            self.basic_info = QTextBrowser()
            self.basic_info.setOpenExternalLinks(True)
            d_lay.addWidget(self.basic_info, 1)

            self.btn_basic_inspect = QPushButton("Inspect")
            self.btn_basic_inspect.setToolTip("Open raw containers / archive in Advanced Mode")
            self.btn_basic_inspect.clicked.connect(self._basic_inspect_in_advanced)
            self.btn_basic_inspect.setEnabled(False)
            self.btn_basic_view3d = QPushButton("3D Viewer")
            self.btn_basic_view3d.clicked.connect(self._basic_view_in_3d)
            self.btn_basic_view3d.setVisible(False)
            self.btn_basic_export1 = QPushButton("Export...")
            self.btn_basic_export1.setObjectName("primaryBtn")
            self.btn_basic_export1.clicked.connect(self._basic_export_primary)
            self.btn_basic_export1.setEnabled(False)
            self.btn_basic_export2 = QPushButton("Animations Only")
            self.btn_basic_export2.clicked.connect(self._basic_export_secondary)
            self.btn_basic_export2.setVisible(False)
            self.btn_basic_export_group = QPushButton("Export Family")
            self.btn_basic_export_group.clicked.connect(self._basic_export_group)
            self.btn_basic_export_group.setVisible(False)
            self.btn_basic_export_fx = QPushButton("Export FX")
            self.btn_basic_export_fx.clicked.connect(self._basic_export_fx)
            self.btn_basic_export_fx.setToolTip("Extract character/scene VFX prefabs and trigger events")
            self.btn_basic_export_fx.setVisible(False)
            self.chk_basic_shaders = QCheckBox("Export Shaders && Materials")
            self.chk_basic_toon_blend = QCheckBox("Blender Toon Shader")
            self.chk_basic_toon_blend.setChecked(True)
            self.chk_basic_toon_blend.setToolTip("Apply ZZZ_Toon_Shader node group and organized Bone Collections to the exported .blend file")
            self.chk_basic_bnk = QCheckBox("Extract .bnk SFX")
            self.chk_basic_bnk.setChecked(True)
            self.chk_basic_bnk.setVisible(False)

            btn_row1 = QHBoxLayout()
            btn_row1.setSpacing(6)
            btn_row1.addWidget(self.btn_basic_export1, 1)
            btn_row1.addWidget(self.btn_basic_view3d)
            d_lay.addLayout(btn_row1)

            btn_row2 = QHBoxLayout()
            btn_row2.setSpacing(6)
            btn_row2.addWidget(self.btn_basic_export2)
            btn_row2.addWidget(self.btn_basic_export_group)
            btn_row2.addWidget(self.btn_basic_export_fx)
            btn_row2.addWidget(self.btn_basic_inspect)
            btn_row2.addStretch()
            d_lay.addLayout(btn_row2)

            opt_row = QHBoxLayout()
            opt_row.setSpacing(12)
            opt_row.addWidget(self.chk_basic_shaders)
            opt_row.addWidget(self.chk_basic_toon_blend)
            opt_row.addWidget(self.chk_basic_bnk)
            opt_row.addStretch()
            d_lay.addLayout(opt_row)

            page.addWidget(detail)
            page.setSizes([185, 815, 420])
            page.setStretchFactor(0, 0)
            page.setStretchFactor(1, 3)
            page.setStretchFactor(2, 1)
            return page

        def _resolve_item_visual(self, r: dict) -> dict:
            cat = r.get("cat", "")
            accent_by_cat = {
                "characters": "#f59e0b",
                "bangboo": "#fb923c",
                "monsters": "#ef4444",
                "npcs": "#22c55e",
                "weapons": "#a855f7",
                "maps": "#38bdf8",
                "media2d": "#e879f9",
                "audio": "#2dd4bf",
                "fonts": "#94a3b8",
            }
            out = {
                "url": "",
                "accent": accent_by_cat.get(cat, "#94a3b8"),
                "rank": "",
                "rank_color": "#94a3b8",
                "element": "",
                "element_color": "#94a3b8",
                "specialty": "",
                "base_stats": {},
            }
            if cat == "characters":
                mids = tuple(r.get("family_member_ids") or ())
                meta = self.portrait_catalog.lookup_character(r.get("id", ""), mids)
                if meta:
                    out.update(meta)
                    out["url"] = meta.get("circle_url") or meta.get("portrait_url") or ""
                elif r.get("role") == "proxy":
                    out["accent"] = "#38bdf8"
            elif cat == "weapons" and not r.get("is_folder"):
                wmeta = self.portrait_catalog.lookup_weapon(r.get("id", ""))
                if wmeta:
                    out.update(wmeta)
                    out["url"] = wmeta.get("icon_url") or ""
                elif r.get("category_src") == "characters":
                    base_cid = (r.get("info") or {}).get("base") or r.get("id", "")
                    cmeta = self.portrait_catalog.lookup_character(base_cid)
                    if cmeta:
                        out.update(cmeta)
                        out["url"] = cmeta.get("circle_url") or cmeta.get("portrait_url") or ""
                elif r.get("kind_key") == "accessory":
                    out["accent"] = "#ec4899"
            return out

        def _pixmap_for_visual(self, vis: dict, label: str, size: int) -> tuple[QPixmap, str]:
            url = vis.get("url", "")
            accent = vis.get("accent") or "#f59e0b"
            if url:
                ck = (url, size, accent)
                if ck in self._pix_cache:
                    return self._pix_cache[ck], url
                local_p = self.portrait_store.get_cached_image_path(url)
                if local_p is not None:
                    raw = QPixmap(str(local_p))
                    if not raw.isNull():
                        circ = _make_circle_pixmap(raw, size, ring_color=accent)
                        self._pix_cache[ck] = circ
                        return circ, url
            fb_k = (f"fb:{label[:12]}", size, accent)
            if fb_k not in self._pix_cache:
                self._pix_cache[fb_k] = _make_fallback_avatar(label, size, accent=accent)
            return self._pix_cache[fb_k], url

        def _inspect_blk_sources(self, blocks: list[str]) -> tuple[int, int, int]:
            uniq: list[str] = []
            seen: set[str] = set()
            for b in blocks:
                bn = Path(str(b)).name
                if bn and bn.lower() not in seen:
                    seen.add(bn.lower())
                    uniq.append(b)
            found = 0
            total_bytes = 0
            for b in uniq[:250]:
                rp = cfg.resolve_blk_path(self.game_root, b)
                if rp is not None and rp.is_file():
                    found += 1
                    try:
                        total_bytes += rp.stat().st_size
                    except OSError:
                        pass
            return found, len(uniq), total_bytes

        def _on_portrait_catalog_ready(self, new_cat):
            self.portrait_catalog = new_cat
            self._pix_cache.clear()

            def _iter_nodes(item: QTreeWidgetItem):
                yield item
                for j in range(item.childCount()):
                    yield from _iter_nodes(item.child(j))

            for i in range(self.basic_tree.topLevelItemCount()):
                top = self.basic_tree.topLevelItem(i)
                for node in _iter_nodes(top):
                    r = node.data(0, Qt.UserRole)
                    if not isinstance(r, dict):
                        continue
                    if (r.get("is_folder") and not r.get("is_group_container")) or r.get("cat") not in ("characters", "weapons"):
                        continue
                    vis = self._resolve_item_visual(r)
                    pix, url = self._pixmap_for_visual(vis, r.get("name", "?"), 26)
                    node.setIcon(0, QIcon(pix))
                    if url:
                        self._url_tree_items.setdefault(url, []).append(node)
                        if self.portrait_store.get_cached_image_path(url) is None:
                            self.portrait_store.fetch_image_async(url, on_ready=self.portrait_sigs.image_ready.emit)
            self._on_basic_item_selected()

        def _on_portrait_image_ready(self, url: str, _path: str):
            for node in self._url_tree_items.get(url, ()):
                try:
                    r = node.data(0, Qt.UserRole)
                    if isinstance(r, dict):
                        vis = self._resolve_item_visual(r)
                        pix, _ = self._pixmap_for_visual(vis, r.get("name", "?"), 26)
                        node.setIcon(0, QIcon(pix))
                except RuntimeError:
                    pass
            if self._selected_portrait_url == url:
                self._on_basic_item_selected()

        def _populate_basic_categories(self):
            self.basic_cats.clear()
            oz_chars = load_oz_character_index()
            char_fams = catalog.build_character_tree(oz_chars, include_bangboo=False) if oz_chars else []
            char_cls = catalog.classify_characters(oz_chars) if oz_chars else {}
            n_char_weapons = sum(
                1 for info in char_cls.values()
                if info.get("kind") == "attachment" and "weapon" in info["id"].lower()
            )
            n_chars = len(char_fams) if char_fams else len(self.char_blocks)
            n_bangboo = len(catalog.classify_bangboo(oz_chars)) if oz_chars else 0
            n_monsters = len((self.entities_index.get("monsters") or {}))
            n_npcs = len((self.entities_index.get("npcs") or {}))
            n_weapons = len((self.entities_index.get("weapons") or {})) + len((self.entities_index.get("props") or {})) + n_char_weapons
            n_spine = len((self.media_index.get("spine") or {}))
            n_sprites = len((self.media_index.get("ui_sprites") or {}))
            n_clean_tex = sum(1 for k in self.texture_sections if catalog.is_texture_section(k))
            n_vfx = len(vfx.find_vfx_prefabs("", limit=200_000))
            pcks = list((self.files_root / "Audio").rglob("*.pck")) if (self.files_root / "Audio").exists() else []
            n_data = 1 + len((self.media_index.get("data_packs") or {}))
            entries = [
                ("characters", f"Characters ({n_chars})"),
                ("bangboo", f"Bangboo ({n_bangboo})"),
                ("monsters", f"Monsters & Bosses ({n_monsters})"),
                ("npcs", f"NPCs ({n_npcs})"),
                ("weapons", f"W-Engines & Props ({n_weapons})"),
                ("maps", f"Curated Maps ({len(self.curated_maps)})"),
                ("vfx", f"Effects / VFX ({n_vfx})"),
                ("media2d", f"UI, Sprites & Spine 2D ({n_sprites + n_spine + n_clean_tex})"),
                ("audio", f"Audio ({len(pcks)} .pck)"),
                ("fonts", f"Fonts & Game Data ({n_data})"),
            ]
            for key, label in entries:
                it = QListWidgetItem(label)
                it.setData(Qt.UserRole, key)
                self.basic_cats.addItem(it)
            self.basic_cats.setCurrentRow(0)

        def _on_basic_kind_changed(self):
            it = self.basic_cats.currentItem()
            if it and it.data(Qt.UserRole) == "audio":
                kf = self.basic_kind_combo.currentData()
                if kf == "mapped" and self.audio_groups_cache is None:
                    self.audio_groups_cache = scan_audio_groups(self.files_root / "Audio", use_wwise_map=True)
                    existing_ids = {r["id"] for r in self.basic_all_items}
                    for grp in self.audio_groups_cache:
                        gid = grp["group_key"]
                        if gid in existing_ids:
                            continue
                        self.basic_all_items.append({
                            "cat": "audio",
                            "subkind": "mapped_group",
                            "kind_key": "mapped",
                            "name": grp["label"],
                            "status": f"{grp['count']} entries • {human_size(grp['total_size'])}",
                            "id": gid,
                            "entries": grp["entries"],
                            "pck_paths": grp["pck_paths"],
                            "count": grp["count"],
                            "bnk_count": grp["bnk_count"],
                        })
            self._filter_basic_items()

        def _on_basic_category_changed(self, row: int):
            it = self.basic_cats.item(row)
            if not it:
                return
            cat = it.data(Qt.UserRole)
            items: list[dict] = []
            glb_roots = cfg.get_export_search_roots()
            self.basic_kind_combo.blockSignals(True)
            self.basic_kind_combo.clear()

            if cat == "characters":
                for label, key in (
                    ("Playable Agents & Proxies (default)", "playable"),
                    ("Playable Agents", "agent"),
                    ("Proxies (Belle & Wise)", "proxy"),
                    ("Has Skins / Alt Forms", "multi"),
                    ("Companions & Weapons", "companions"),
                    ("Limited / Model only", "limited_model"),
                    ("Needs attention / Empty stubs", "issues"),
                    ("All Characters", "all"),
                ):
                    self.basic_kind_combo.addItem(label, key)
                self.basic_kind_combo.setVisible(True)
                oz_chars = load_oz_character_index()
                if oz_chars:
                    families = catalog.build_character_tree(oz_chars, include_bangboo=False)

                    def _build_char_tree_rows(
                        nodes: list[dict],
                        family_display: str,
                        prefer_tree_label: bool = False,
                    ) -> tuple[list[dict], list[str], list[str]]:
                        rows_out: list[dict] = []
                        tokens_out: list[str] = []
                        ids_out: list[str] = []
                        for node in nodes:
                            cid = node["id"]
                            sub_rows, sub_toks, sub_ids = _build_char_tree_rows(
                                node.get("tree_children") or [],
                                family_display,
                                prefer_tree_label=prefer_tree_label,
                            )
                            fallback_lbl = node.get("tree_label") or node["short_label"]
                            cname = fallback_lbl if prefer_tree_label else (self.char_names.get(cid) or fallback_lbl)
                            c_glb = catalog.find_exported_glb(cid, glb_roots) is not None
                            c_st = catalog.char_status_text(node)
                            if sub_rows:
                                c_st = f"{c_st} • {len(sub_rows)} sub"
                            if c_glb:
                                c_st = f"{c_st} • GLB Ready"
                            rec = oz_chars.get(cid) or {}
                            c_blks = [b for b in [rec.get("prefab_blk", ""), *(rec.get("mesh_blks") or [])] if b]
                            node_toks = [cname.lower(), node["display"].lower(), cid.lower(), family_display.lower()]
                            full_nm = catalog.char_full_name(cid)
                            if full_nm:
                                node_toks.append(full_nm.lower())
                            sig_sub = catalog.get_agent_signature_wengine(cid)
                            if sig_sub:
                                node_toks.extend([sig_sub[0].lower(), sig_sub[1].lower()])
                            all_node_toks = node_toks + sub_toks
                            desc_ids = [cid, *sub_ids]
                            rows_out.append({
                                "cat": "characters",
                                "name": cname,
                                "status": c_st,
                                "id": cid,
                                "blocks": c_blks,
                                "kind_key": node["kind"],
                                "role": "agent",
                                "issues": node["issues"],
                                "info": node,
                                "children": sub_rows,
                                "family_member_ids": desc_ids if len(desc_ids) > 1 else [],
                                "search_extra": " ".join(all_node_toks),
                            })
                            tokens_out.extend(all_node_toks)
                            ids_out.extend(desc_ids)
                        return rows_out, tokens_out, ids_out

                    for grp in families:
                        pinfo = grp["primary_info"]
                        pid = grp["primary_id"]
                        is_multi_persona = bool(grp.get("is_multi_persona"))
                        child_rows, child_search_tokens, _ = _build_char_tree_rows(
                            grp.get("tree_children") or [],
                            grp["family_display"],
                            prefer_tree_label=is_multi_persona,
                        )
                        p_blks = [b for b in [oz_chars[pid].get("prefab_blk", ""), *(oz_chars[pid].get("mesh_blks") or [])] if b]
                        child_search_tokens.append(grp["family_display"].lower())
                        for mid in grp["member_ids"]:
                            full_nm = catalog.char_full_name(mid)
                            if full_nm:
                                child_search_tokens.append(full_nm.lower())
                        sig_w = catalog.get_agent_signature_wengine(pid)
                        if sig_w:
                            child_search_tokens.extend([sig_w[0].lower(), sig_w[1].lower()])

                        if is_multi_persona:
                            stat_parts = [f"{len(child_rows)} personas"]
                            if grp["skin_count"]:
                                stat_parts.append(f"{grp['skin_count']} skin{'s' if grp['skin_count'] > 1 else ''}")
                            if grp["attachment_count"]:
                                stat_parts.append(f"{grp['attachment_count']} wpn/part")
                            items.append({
                                "cat": "characters",
                                "name": grp.get("group_label") or grp["family_display"],
                                "status": " • ".join(stat_parts),
                                "id": pid,
                                "blocks": p_blks,
                                "is_folder": True,
                                "is_group_container": True,
                                "kind_key": pinfo["kind"],
                                "role": grp["role"],
                                "primary_info": pinfo,
                                "info": pinfo,
                                "group_meta": grp,
                                "issues": grp["issues"],
                                "children": child_rows,
                                "family_member_ids": grp["member_ids"],
                                "search_extra": " ".join(child_search_tokens),
                            })
                        else:
                            p_name = self.char_names.get(pid) or grp["display"]
                            has_glb = catalog.find_exported_glb(pid, glb_roots) is not None
                            stat_parts = [catalog.CHAR_KIND_LABELS.get(pinfo["kind"], pinfo["kind"])]
                            if grp["skin_count"]:
                                stat_parts.append(f"{grp['skin_count']} skin{'s' if grp['skin_count'] > 1 else ''}")
                            if grp["alt_count"]:
                                stat_parts.append(f"{grp['alt_count']} alt")
                            if grp["companion_count"]:
                                stat_parts.append(f"{grp['companion_count']} comp")
                            if grp["attachment_count"]:
                                stat_parts.append(f"{grp['attachment_count']} wpn/part")
                            if pinfo["anim_count"]:
                                stat_parts.append(f"{pinfo['anim_count']} anims")
                            if has_glb:
                                stat_parts.append("GLB Ready")
                            items.append({
                                "cat": "characters",
                                "name": p_name,
                                "status": " • ".join(stat_parts),
                                "id": pid,
                                "blocks": p_blks,
                                "kind_key": pinfo["kind"],
                                "role": grp["role"],
                                "primary_info": pinfo,
                                "info": pinfo,
                                "issues": grp["issues"],
                                "children": child_rows,
                                "family_member_ids": grp["member_ids"],
                                "search_extra": " ".join(child_search_tokens),
                            })
                else:
                    for cid in sorted(self.char_blocks):
                        has_glb = catalog.find_exported_glb(cid, glb_roots) is not None
                        items.append({
                            "cat": "characters",
                            "name": self.char_names.get(cid) or catalog.display_name(cid),
                            "status": f"{len(self.char_blocks[cid])} .blk" + (" • GLB Ready" if has_glb else ""),
                            "id": cid,
                            "blocks": self.char_blocks[cid],
                            "kind_key": "character",
                            "role": "agent",
                            "primary_info": {"kind": "character"},
                            "issues": [],
                            "children": [],
                            "family_member_ids": [cid],
                        })

            elif cat == "bangboo":
                for label, key in (
                    ("Playable / Full Bangboo (default)", "valid"),
                    ("All Bangboo", "all"),
                    ("Needs attention", "issues"),
                ):
                    self.basic_kind_combo.addItem(label, key)
                self.basic_kind_combo.setVisible(True)
                oz_chars = load_oz_character_index()
                bmap = catalog.classify_bangboo(oz_chars)
                for bid, info in bmap.items():
                    e = oz_chars.get(bid) or {}
                    blks = [b for b in [e.get("prefab_blk", ""), *(e.get("mesh_blks") or [])] if b]
                    has_glb = catalog.find_exported_glb(bid, glb_roots) is not None
                    st_parts = ["Bangboo", f"{len(blks)} .blk"]
                    if info["anim_count"]:
                        st_parts.append(f"{info['anim_count']} anims")
                    if has_glb:
                        st_parts.append("GLB Ready")
                    items.append({
                        "cat": "bangboo",
                        "name": info["display"],
                        "status": " • ".join(st_parts),
                        "id": bid,
                        "blocks": blks,
                        "kind_key": info["kind"],
                        "issues": info["issues"],
                        "info": info,
                    })

            elif cat == "monsters":
                for label, key in (
                    ("All Monsters & Bosses", "all"),
                    ("Bosses", "boss"),
                    ("Elites", "elite"),
                    ("Regular Enemies", "enemy"),
                    ("Has Animations", "animated"),
                ):
                    self.basic_kind_combo.addItem(label, key)
                self.basic_kind_combo.setVisible(True)
                raw_m = self.entities_index.get("monsters") or {}
                cmap = catalog.classify_monsters(raw_m)
                _m_lbl = {"boss": "Boss", "elite": "Elite", "enemy": "Monster"}
                for mid, info in cmap.items():
                    e = raw_m.get(mid) or {}
                    blks = e.get("blocks") or e.get("mesh_blks") or []
                    has_glb = catalog.find_exported_glb(mid, glb_roots) is not None
                    st_parts = [_m_lbl.get(info["kind"], "Monster"), f"{len(blks)} .blk"]
                    if info["anim_count"]:
                        st_parts.append(f"{info['anim_count']} anims")
                    if has_glb:
                        st_parts.append("GLB Ready")
                    items.append({
                        "cat": "monsters",
                        "name": info["display"],
                        "status": " • ".join(st_parts),
                        "id": mid,
                        "blocks": blks,
                        "kind_key": info["kind"],
                        "anim_count": info["anim_count"],
                        "info": info,
                    })

            elif cat == "npcs":
                for label, key in (
                    ("Named NPCs (default)", "named"),
                    ("All NPCs", "all"),
                    ("Bangboo NPCs", "bangboo_npc"),
                    ("Combat / Soldier NPCs", "combat_npc"),
                    ("Interactables & Markers", "object_npc"),
                    ("Numeric / Crowd NPCs", "numeric"),
                    ("Has Animations", "animated"),
                ):
                    self.basic_kind_combo.addItem(label, key)
                self.basic_kind_combo.setVisible(True)
                raw_n = self.entities_index.get("npcs") or {}
                cmap = catalog.classify_npcs(raw_n)
                _n_lbl = {
                    "named": "Named NPC",
                    "bangboo_npc": "Bangboo NPC",
                    "combat_npc": "Combat NPC",
                    "object_npc": "Interactable / Marker",
                    "numeric": "Numeric NPC",
                }
                for nid, info in cmap.items():
                    e = raw_n.get(nid) or {}
                    blks = e.get("blocks") or e.get("mesh_blks") or []
                    has_glb = catalog.find_exported_glb(nid, glb_roots) is not None
                    st_parts = [_n_lbl.get(info["kind"], "NPC"), f"{len(blks)} .blk"]
                    if info["anim_count"]:
                        st_parts.append(f"{info['anim_count']} anims")
                    if has_glb:
                        st_parts.append("GLB Ready")
                    items.append({
                        "cat": "npcs",
                        "name": info["display"],
                        "status": " • ".join(st_parts),
                        "id": nid,
                        "blocks": blks,
                        "kind_key": info["kind"],
                        "anim_count": info["anim_count"],
                        "info": info,
                    })

            elif cat == "weapons":
                for label, key in (
                    ("W-Engines, Weapons & Accessories (default)", "gear"),
                    ("All W-Engines & Props", "all"),
                    ("W-Engines", "wengine"),
                    ("Character Weapons", "char_weapon"),
                    ("Proxy Accessories (Belle / Wise)", "accessory"),
                    ("Items", "item"),
                    ("Devices & Interactables", "device"),
                    ("Destructibles", "destruction"),
                    ("Game Props", "prop"),
                ):
                    self.basic_kind_combo.addItem(label, key)
                self.basic_kind_combo.setVisible(True)
                raw_w = self.entities_index.get("weapons") or {}
                raw_p = self.entities_index.get("props") or {}
                wmap = catalog.classify_weapons_props(raw_w, raw_p)
                grouped: dict[str, list[dict]] = {}
                for eid, info in wmap.items():
                    src_d = raw_w if info["category_src"] == "weapons" else raw_p
                    e = src_d.get(eid) or {}
                    blks = e.get("blocks") or e.get("mesh_blks") or []
                    has_glb = catalog.find_exported_glb(eid, glb_roots) is not None
                    st_parts = [info["group_label"]]
                    if info.get("wengine_owner"):
                        st_parts.append(info["wengine_owner"])
                    st_parts.append(f"{len(blks)} .blk")
                    if has_glb:
                        st_parts.append("GLB Ready")
                    st = " • ".join(st_parts)
                    s_extra = f"{info['group_label'].lower()} {info.get('wengine_name', '').lower()} {info.get('wengine_owner', '').lower()}".strip()
                    grouped.setdefault(info["group_label"], []).append({
                        "cat": "weapons",
                        "name": info["display"],
                        "status": st,
                        "id": eid,
                        "blocks": blks,
                        "kind_key": info["kind"],
                        "category_src": info["category_src"],
                        "info": info,
                        "search_extra": s_extra,
                    })
                oz_chars = load_oz_character_index()
                if oz_chars:
                    char_cls = catalog.classify_characters(oz_chars)
                    for cid, cinfo in sorted(char_cls.items(), key=lambda kv: kv[1]["display"].lower()):
                        if cinfo.get("kind") != "attachment" or "weapon" not in cid.lower():
                            continue
                        ce = oz_chars.get(cid) or {}
                        cblks = [b for b in [ce.get("prefab_blk", ""), *(ce.get("mesh_blks") or [])] if b]
                        has_glb = catalog.find_exported_glb(cid, glb_roots) is not None
                        owner_lbl = cinfo.get("family_display") or ""
                        st_parts = ["Character Weapon"]
                        if owner_lbl:
                            st_parts.append(owner_lbl)
                        st_parts.append(f"{len(cblks)} .blk")
                        if has_glb:
                            st_parts.append("GLB Ready")
                        base_id = cinfo.get("base") or cid
                        s_extra = f"character weapon {owner_lbl.lower()} {catalog.char_full_name(base_id).lower()} {cid.lower()}".strip()
                        grouped.setdefault("Character Weapons", []).append({
                            "cat": "weapons",
                            "name": cinfo["display"],
                            "status": " • ".join(st_parts),
                            "id": cid,
                            "blocks": cblks,
                            "kind_key": "char_weapon",
                            "category_src": "characters",
                            "info": {
                                **cinfo,
                                "kind": "char_weapon",
                                "group_label": "Character Weapons",
                                "wengine_owner": owner_lbl,
                                "category_src": "characters",
                            },
                            "search_extra": s_extra,
                        })
                for glabel, children in grouped.items():
                    kinds = sorted({c["kind_key"] for c in children})
                    items.append({
                        "cat": "weapons",
                        "is_folder": True,
                        "name": glabel,
                        "status": f"{len(children)} item(s)",
                        "id": f"group:{glabel}",
                        "blocks": [],
                        "kind_key": kinds[0] if len(kinds) == 1 else "all",
                        "sub_kinds": set(kinds),
                        "children": children,
                        "search_extra": " ".join(f"{c['name'].lower()} {c['id'].lower()} {c.get('search_extra', '')}" for c in children),
                    })

            elif cat == "maps":
                for label, key in (
                    ("Curated maps (default)", "curated"),
                    ("Open areas, hubs & bosses", "top"),
                    ("All stages & maps", "all"),
                    ("Open areas (streaming)", "open"),
                    ("Hubs / city", "hub"),
                    ("Combat stages", "combat"),
                    ("Boss arenas", "boss"),
                    ("Zero Abyss / Complex rooms", "zero"),
                    ("NPC worksites", "npc"),
                    ("VR / training", "vr"),
                    ("Minigames", "minigame"),
                    ("Internal / test", "internal"),
                ):
                    self.basic_kind_combo.addItem(label, key)
                self.basic_kind_combo.setVisible(True)
                all_stages = self.stage_blocks or {}
                oz_maps = load_oz_map_index()
                minfo = catalog.classify_maps(oz_maps) if oz_maps else {}
                names = sorted(set(all_stages) | set(self.curated_maps), key=lambda n: (n.lower().replace("_streaming", ""), "_streaming" in n.lower()))
                for st in names:
                    info = minfo.get(st)
                    blks = self.curated_maps.get(st) or all_stages.get(st, [])
                    has_glb = catalog.find_exported_glb(st, glb_roots) is not None
                    if info:
                        status = catalog.map_status_text(info) + f" • {len(blks)} .blk"
                        disp = catalog.map_display_name(st, info)
                        cat_key = info["category"]
                    else:
                        status = f"{len(blks)} .blk"
                        disp, cat_key = st, "hub"
                    if has_glb:
                        status += " • GLB Ready"
                    items.append({
                        "cat": cat, "name": st if disp == st else f"{disp}", "status": status, "id": st,
                        "blocks": blks, "kind_key": cat_key, "issues": (info or {}).get("issues", []),
                        "curated": st in self.curated_maps, "info": info,
                    })

            elif cat == "vfx":
                for label, key in (
                    ("All Effects", "all"),
                    ("Character Combat", "combat"),
                    ("Trails & Slashes", "trail"),
                    ("Scene & Ambient (Loop)", "loop"),
                    ("Story & Event", "story"),
                ):
                    self.basic_kind_combo.addItem(label, key)
                self.basic_kind_combo.setVisible(True)
                ready_vfx: set[str] = set()
                for gr in glb_roots:
                    er = vfx.effects_root(gr)
                    if er.is_dir():
                        for m in er.glob("*/vfx_bundle.json"):
                            ready_vfx.add(m.parent.name.lower())
                for rec in vfx.find_vfx_prefabs("", limit=200_000):
                    enm = rec["name"]
                    el = enm.lower()
                    if any(t in el for t in ("_trail", "_slash", "_hit", "_weapon")):
                        kk = "trail"
                    elif "loop" in el or "stage_" in el or "scene_" in el:
                        kk = "loop"
                    elif any(t in el for t in ("_cs_", "mainplot", "quest", "story", "cutscene")):
                        kk = "story"
                    else:
                        kk = "combat"
                    st = Path(rec.get("blk") or "").name or "indexed"
                    if vfx.sanitize_name(enm).lower() in ready_vfx:
                        st += " • Ready"
                    items.append({
                        "cat": "vfx",
                        "name": enm,
                        "status": st,
                        "id": enm,
                        "blocks": [rec["blk"]] if rec.get("blk") else [],
                        "kind_key": kk,
                        "vfx_rec": rec,
                    })

            elif cat == "media2d":
                for label, key in (
                    ("Curated 2D (Sprites, Spine & Clean Sections)", "curated2d"),
                    ("UI Sprite Packs", "sprite_pack"),
                    ("Spine 2D Rigs (.skel + .atlas)", "spine"),
                    ("Texture2D Sections (clean)", "tex_clean"),
                    ("All Raw Sections (incl. VoiceBlocks / Data)", "tex_all"),
                ):
                    self.basic_kind_combo.addItem(label, key)
                self.basic_kind_combo.setVisible(True)
                sprite_children: list[dict] = []
                for skey, sinfo in (self.media_index.get("ui_sprites") or {}).items():
                    blks = sinfo.get("blks") or []
                    sprite_children.append({
                        "cat": "media2d",
                        "subkind": "sprite_pack",
                        "kind_key": "sprite_pack",
                        "name": sinfo.get("label", skey),
                        "status": f"{sinfo.get('count', 0):,} sprites • {len(blks)} .blk",
                        "id": skey,
                        "blocks": blks,
                        "samples": sinfo.get("samples") or [],
                        "search_extra": f"ui sprite pack {skey.lower()}",
                    })
                if sprite_children:
                    items.append({
                        "cat": "media2d",
                        "is_folder": True,
                        "subkind": "sprite_pack",
                        "name": "UI Sprite Packs",
                        "status": f"{len(sprite_children)} item(s)",
                        "id": "group:ui_sprites",
                        "blocks": [],
                        "kind_key": "sprite_pack",
                        "sub_kinds": {"sprite_pack"},
                        "children": sprite_children,
                        "search_extra": " ".join(f"{c['name'].lower()} {c['id'].lower()}" for c in sprite_children),
                    })

                spine_children: list[dict] = []
                for rkey, rinfo in sorted((self.media_index.get("spine") or {}).items(), key=lambda kv: kv[0].lower()):
                    blks = rinfo.get("blks") or []
                    n_sk = len(rinfo.get("skel_names") or [])
                    n_at = len(rinfo.get("atlas_names") or [])
                    spine_children.append({
                        "cat": "media2d",
                        "subkind": "spine",
                        "kind_key": "spine",
                        "name": rinfo.get("name", rkey),
                        "status": f"{n_sk} skel / {n_at} atlas • {len(blks)} .blk",
                        "id": rkey,
                        "blocks": blks,
                        "samples": [*(rinfo.get("skel_names") or []), *(rinfo.get("atlas_names") or [])],
                        "search_extra": f"spine 2d {rkey.lower()}",
                    })
                if spine_children:
                    items.append({
                        "cat": "media2d",
                        "is_folder": True,
                        "subkind": "spine",
                        "name": "Spine 2D Rigs",
                        "status": f"{len(spine_children)} item(s)",
                        "id": "group:spine",
                        "blocks": [],
                        "kind_key": "spine",
                        "sub_kinds": {"spine"},
                        "children": spine_children,
                        "search_extra": " ".join(f"{c['name'].lower()} {c['id'].lower()}" for c in spine_children),
                    })

                tex_children: list[dict] = []
                for sec, info in sorted(self.texture_sections.items()):
                    blks = info.get("blocks", [])
                    is_clean = catalog.is_texture_section(sec)
                    tex_children.append({
                        "cat": "media2d",
                        "subkind": "texture_section",
                        "kind_key": "tex_clean" if is_clean else "tex_noise",
                        "name": sec,
                        "status": f"{len(blks)} .blk",
                        "id": sec,
                        "blocks": blks,
                        "samples": info.get("samples", []),
                        "search_extra": f"texture section {sec.lower()}",
                    })
                if tex_children:
                    tex_sub_kinds = {c["kind_key"] for c in tex_children}
                    items.append({
                        "cat": "media2d",
                        "is_folder": True,
                        "subkind": "texture_section",
                        "name": "Texture2D Sections",
                        "status": f"{len(tex_children)} item(s)",
                        "id": "group:texture_sections",
                        "blocks": [],
                        "kind_key": "tex_clean" if "tex_clean" in tex_sub_kinds else "tex_noise",
                        "sub_kinds": tex_sub_kinds,
                        "children": tex_children,
                        "search_extra": " ".join(f"{c['name'].lower()} {c['id'].lower()}" for c in tex_children),
                    })

            elif cat == "audio":
                for label, key in (
                    ("Audio Archives (.pck)", "pck"),
                    ("Mapped Voices, Music & SoundBanks (nap.map)", "mapped"),
                ):
                    self.basic_kind_combo.addItem(label, key)
                self.basic_kind_combo.setVisible(True)
                audio_root = self.files_root / "Audio"
                if audio_root.exists():
                    for pck in sorted(audio_root.rglob("*.pck")):
                        rel = str(pck.relative_to(audio_root))
                        items.append({
                            "cat": cat,
                            "subkind": "pck",
                            "kind_key": "pck",
                            "name": pck.name,
                            "status": human_size(pck.stat().st_size),
                            "id": rel,
                            "path": str(pck),
                        })
                if self.audio_groups_cache:
                    for grp in self.audio_groups_cache:
                        items.append({
                            "cat": "audio",
                            "subkind": "mapped_group",
                            "kind_key": "mapped",
                            "name": grp["label"],
                            "status": f"{grp['count']} entries • {human_size(grp['total_size'])}",
                            "id": grp["group_key"],
                            "entries": grp["entries"],
                            "pck_paths": grp["pck_paths"],
                            "count": grp["count"],
                            "bnk_count": grp["bnk_count"],
                        })

            elif cat == "fonts":
                font_blks = []
                f_idx = cfg.CACHE_DIR / "asset_map" / "fonts_index_auto.json"
                if f_idx.is_file():
                    try:
                        font_blks = json.loads(f_idx.read_text(encoding="utf-8", errors="ignore")).get("blocks") or []
                    except Exception:
                        font_blks = []
                items.append({
                    "cat": "fonts",
                    "subkind": "fonts_all",
                    "name": "All Game Fonts (TTF / OTF)",
                    "status": f"{len(font_blks)} indexed .blk" if font_blks else "AnimeStudio CLI",
                    "id": "fonts_all",
                    "blocks": font_blks,
                })
                shader_blks = []
                s_idx = cfg.CACHE_DIR / "asset_map" / "shaders_index_auto.json"
                if s_idx.is_file():
                    try:
                        shader_blks = json.loads(s_idx.read_text(encoding="utf-8", errors="ignore")).get("blocks") or []
                    except Exception:
                        shader_blks = []
                items.append({
                    "cat": "fonts",
                    "subkind": "shaders_all",
                    "name": "In-Game Shaders (.shader)",
                    "status": f"{len(shader_blks)} indexed .blk" if shader_blks else "AnimeStudio CLI",
                    "id": "shaders_all",
                    "blocks": shader_blks,
                })
                for dk, dp in (self.media_index.get("data_packs") or {}).items():
                    blks = dp.get("blks") or []
                    items.append({
                        "cat": "fonts",
                        "subkind": "data_pack",
                        "pack_key": dk,
                        "name": dp.get("label", dk),
                        "status": f"{dp.get('count', 0):,} assets • {len(blks)} .blk",
                        "id": dk,
                        "blocks": blks,
                        "samples": dp.get("samples") or [],
                    })

            if cat in ("fonts",):
                self.basic_kind_combo.setVisible(False)
            self.basic_kind_combo.setCurrentIndex(0)
            self.basic_kind_combo.blockSignals(False)
            self.basic_all_items = items
            self._filter_basic_items()

        def _filter_basic_items(self):
            q = self.basic_search.text().strip().lower()
            kf = self.basic_kind_combo.currentData() if self.basic_kind_combo.isVisible() else "all"

            def _row_matches_q(row_d: dict, include_extra: bool = True) -> bool:
                if not q:
                    return True
                if (
                    q in row_d["name"].lower()
                    or q in row_d["id"].lower()
                    or q in row_d["status"].lower()
                ):
                    return True
                return include_extra and (q in row_d.get("search_extra", ""))

            def _row_tree_matches_q(row_d: dict) -> bool:
                if _row_matches_q(row_d, include_extra=True):
                    return True
                return any(_row_tree_matches_q(c) for c in row_d.get("children", ()))

            def _has_kind_recursive(row_d: dict, match_fn) -> bool:
                if match_fn(row_d):
                    return True
                return any(_has_kind_recursive(c, match_fn) for c in row_d.get("children", ()))

            def _kind_ok(r: dict) -> bool:
                if kf in (None, "all"):
                    return True
                if kf == "curated":
                    return bool(r.get("curated", True))
                if kf == "top":
                    return bool(r.get("curated", True)) and r.get("kind_key") in catalog.MAP_TOP_CATEGORIES
                if kf == "playable":
                    return (r.get("primary_info") or {}).get("kind", r.get("kind_key")) != "stub"
                if kf == "agent":
                    return r.get("role") == "agent" and r.get("kind_key") in ("character", "limited", "model")
                if kf == "proxy":
                    return r.get("role") == "proxy"
                if kf == "multi":
                    return bool(r.get("children"))
                if kf == "companions":
                    return _has_kind_recursive(r, lambda n: (n.get("info") or {}).get("kind") in ("companion", "attachment"))
                if kf == "limited_model":
                    return _has_kind_recursive(r, lambda n: (n.get("info") or n).get("kind_key", (n.get("info") or {}).get("kind")) in ("limited", "model"))
                if kf == "issues":
                    return bool(r.get("issues"))
                if kf == "valid":
                    return r.get("kind_key") == "bangboo"
                if kf == "animated":
                    return int(r.get("anim_count") or 0) > 0
                if kf == "gear":
                    return bool(r.get("sub_kinds", {r.get("kind_key")}) & {"wengine", "char_weapon", "accessory"})
                if kf == "curated2d":
                    return bool(r.get("sub_kinds", {r.get("kind_key")}) & {"sprite_pack", "spine", "tex_clean"})
                if kf == "tex_all":
                    return bool(r.get("sub_kinds", {r.get("kind_key")}) & {"tex_clean", "tex_noise"})
                if "sub_kinds" in r:
                    return kf in r["sub_kinds"]
                return r.get("kind_key") == kf

            def _visible_children(parent_r: dict) -> tuple[list[dict], bool]:
                ch_list = parent_r.get("children") or []
                if not ch_list:
                    return [], False
                if kf == "companions":
                    ch_list = [
                        c for c in ch_list
                        if _has_kind_recursive(c, lambda n: (n.get("info") or {}).get("kind") in ("companion", "attachment"))
                    ]
                elif kf == "issues":
                    ch_list = [c for c in ch_list if c.get("issues") or any(sc.get("issues") for sc in c.get("children", ()))]
                elif kf == "limited_model":
                    ch_list = [
                        c for c in ch_list
                        if _has_kind_recursive(c, lambda n: (n.get("info") or {}).get("kind") in ("limited", "model"))
                    ]
                elif kf == "curated2d":
                    ch_list = [c for c in ch_list if c.get("kind_key") in ("sprite_pack", "spine", "tex_clean")]
                elif kf == "tex_all":
                    ch_list = [c for c in ch_list if c.get("kind_key") in ("tex_clean", "tex_noise")]
                elif parent_r.get("is_folder") and not parent_r.get("is_group_container") and kf not in (None, "all", "gear", "curated2d", "tex_all"):
                    ch_list = [c for c in ch_list if c.get("kind_key") == kf]
                auto_expand = (bool(parent_r.get("is_folder")) and not parent_r.get("is_group_container")) and (
                    len(ch_list) <= 45
                    or kf in ("sprite_pack", "wengine", "char_weapon", "accessory", "item", "device", "destruction")
                )
                if not q:
                    return ch_list, auto_expand
                matched = [c for c in ch_list if _row_tree_matches_q(c)]
                if matched:
                    return matched, True
                if _row_matches_q(parent_r, include_extra=False):
                    return ch_list, bool(parent_r.get("is_folder"))
                return ch_list, bool(parent_r.get("is_folder"))

            self._url_tree_items = {}
            self.basic_tree.clear()
            fetch_budget = 110
            first_item: QTreeWidgetItem | None = None
            to_expand: list[QTreeWidgetItem] = []

            def _apply_node_icon(node: QTreeWidgetItem, row_d: dict):
                nonlocal fetch_budget
                if (row_d.get("is_folder") and not row_d.get("is_group_container")) or row_d.get("cat") not in ("characters", "weapons"):
                    return
                vis = self._resolve_item_visual(row_d)
                pix, url = self._pixmap_for_visual(vis, row_d.get("name", "?"), 26)
                node.setIcon(0, QIcon(pix))
                if url:
                    self._url_tree_items.setdefault(url, []).append(node)
                    if fetch_budget > 0 and self.portrait_store.get_cached_image_path(url) is None:
                        fetch_budget -= 1
                        self.portrait_store.fetch_image_async(url, on_ready=self.portrait_sigs.image_ready.emit)

            def _build_tree_node(row_d: dict) -> QTreeWidgetItem:
                node = QTreeWidgetItem([row_d["name"], row_d["status"], row_d["id"]])
                node.setData(0, Qt.UserRole, row_d)
                _apply_node_icon(node, row_d)
                vis_children, expand_node = _visible_children(row_d)
                for c in vis_children:
                    node.addChild(_build_tree_node(c))
                if expand_node and vis_children:
                    to_expand.append(node)
                return node

            shown_count = 0
            truncated_vfx = False
            for r in self.basic_all_items:
                if not _kind_ok(r):
                    continue
                if q and not _row_tree_matches_q(r):
                    continue
                if r.get("cat") == "vfx" and shown_count >= 500:
                    truncated_vfx = True
                    continue
                top = _build_tree_node(r)
                self.basic_tree.addTopLevelItem(top)
                shown_count += 1
                if first_item is None:
                    first_item = top
            if truncated_vfx:
                hint_row = {
                    "cat": "vfx",
                    "is_folder": True,
                    "name": "Showing first 500 matches — type in Search to filter all 70k+ VFX",
                    "status": f"500 / {len(self.basic_all_items):,}",
                    "id": "",
                    "blocks": [],
                }
                hint_node = QTreeWidgetItem([hint_row["name"], hint_row["status"], ""])
                hint_node.setData(0, Qt.UserRole, hint_row)
                self.basic_tree.addTopLevelItem(hint_node)
            for exp_node in to_expand:
                exp_node.setExpanded(True)
            if first_item is not None:
                self.basic_tree.setCurrentItem(first_item)
            self._on_basic_item_selected()

        def _selected_basic_item(self) -> dict | None:
            it = self.basic_tree.currentItem()
            return it.data(0, Qt.UserRole) if it else None

        def _set_hero_badges(self, badges: list[tuple[str, str, str]]):
            shown = list(badges[:len(self.basic_badge_labels)])
            for idx, lbl in enumerate(self.basic_badge_labels):
                if idx < len(shown):
                    text, bg, fg = shown[idx]
                    lbl.setText(str(text))
                    lbl.setStyleSheet(
                        f"background-color: {bg}; color: {fg}; border: 1px solid {fg}; "
                        "border-radius: 5px; padding: 2px 7px; font-size: 10px; font-weight: 700;"
                    )
                    lbl.setVisible(True)
                else:
                    lbl.setVisible(False)

        def _set_stat_cards(self, cards_data: list[tuple[str, str]]):
            padded = list(cards_data[:4])
            while len(padded) < 4:
                padded.append(("—", "—"))
            for (frame, k_lbl, v_lbl), (title, val) in zip(self.stat_cards, padded):
                k_lbl.setText(str(title).upper())
                v_lbl.setText(str(val))
                frame.setToolTip(f"{title}: {val}")

        def _on_basic_item_selected(self):
            r = self._selected_basic_item()
            if not r:
                self._selected_portrait_url = ""
                self.basic_avatar_lbl.setPixmap(_make_fallback_avatar("OZ", 70, "#475569"))
                self.basic_hero.setStyleSheet("QFrame#detailHero { background-color: #131824; border: 1px solid #253047; border-radius: 10px; }")
                self.basic_title.setText("Select an item to inspect")
                self.basic_subtitle.setText("")
                self._set_hero_badges([])
                self._set_stat_cards([])
                self.basic_info.setHtml("<p style='color:#64748b;'>Choose an entry on the left to inspect metadata, export status, and files.</p>")
                self.btn_basic_inspect.setEnabled(False)
                self.btn_basic_view3d.setVisible(False)
                self.btn_basic_export1.setEnabled(False)
                self.btn_basic_export2.setVisible(False)
                self.btn_basic_export_group.setVisible(False)
                self.btn_basic_export_fx.setVisible(False)
                self.chk_basic_shaders.setVisible(False)
                self.chk_basic_toon_blend.setVisible(False)
                self.chk_basic_bnk.setVisible(False)
                return

            cat = r["cat"]
            is_folder = bool(r.get("is_folder"))
            is_group_ctr = bool(r.get("is_group_container"))
            can_inspect = (not is_folder) and (
                bool(r.get("blocks")) or bool(r.get("path")) or bool(r.get("pck_paths")) or cat == "fonts"
            )
            self.btn_basic_inspect.setEnabled(can_inspect)
            self.btn_basic_view3d.setVisible((not is_folder) and cat in ("characters", "bangboo", "monsters", "npcs", "weapons", "maps", "vfx"))
            self.btn_basic_view3d.setText("Preview in 3D Viewer" if cat == "vfx" else "3D Viewer")
            self.btn_basic_export1.setEnabled(not is_folder)
            self.btn_basic_export2.setVisible((not is_folder) and cat in ("characters", "bangboo", "monsters", "npcs", "maps"))
            mem_ids = r.get("family_member_ids") or []
            self.btn_basic_export_group.setVisible(cat == "characters" and len(mem_ids) > 1)
            self.btn_basic_export_fx.setVisible((not is_folder) and cat in ("characters", "maps"))
            self.chk_basic_shaders.setVisible(cat in ("characters", "bangboo", "monsters", "npcs", "weapons", "maps") and (not is_folder or is_group_ctr))
            self.chk_basic_toon_blend.setVisible(cat in ("characters", "bangboo", "monsters", "npcs", "weapons") and (not is_folder or is_group_ctr))
            self.chk_basic_bnk.setVisible(cat == "audio")

            vis = self._resolve_item_visual(r)
            accent = vis.get("accent") or "#f59e0b"
            c_acc = QColor(accent)
            border_hex = c_acc.name() if c_acc.isValid() else "#253047"
            self.basic_hero.setStyleSheet(
                f"QFrame#detailHero {{ background-color: #131824; border: 1px solid {border_hex}; border-radius: 10px; }}"
            )
            av_pix, p_url = self._pixmap_for_visual(vis, r["name"], 70)
            self._selected_portrait_url = p_url
            if p_url and self.portrait_store.get_cached_image_path(p_url) is None:
                self.portrait_store.fetch_image_async(p_url, on_ready=self.portrait_sigs.image_ready.emit)
            self.basic_avatar_lbl.setPixmap(av_pix)

            self.basic_title.setText(r["name"])
            self.basic_subtitle.setText(
                f"CHARACTER FAMILY  •  {len(mem_ids)} models" if is_group_ctr else f"{cat.upper()}  •  {r['id']}"
            )

            info = r.get("info")
            badges: list[tuple[str, str, str]] = []
            if vis.get("rank"):
                r_col = vis.get("rank_color") or "#f59e0b"
                badges.append((f"{vis['rank']}-Rank", "#251d10" if vis["rank"] == "S" else "#201730", r_col))
            if vis.get("element"):
                e_col = vis.get("element_color") or "#38bdf8"
                badges.append((vis["element"], "#132033", e_col))
            if vis.get("specialty"):
                badges.append((vis["specialty"], "#1b2232", "#cbd5e1"))
            if cat == "characters" and info and len(badges) < 3:
                k_lbl = catalog.CHAR_KIND_LABELS.get(info["kind"], info["kind"])
                if k_lbl.lower() not in {b[0].lower() for b in badges}:
                    badges.append((k_lbl, "#182030", "#e2e8f0"))
            elif cat == "maps" and info:
                badges.append((catalog.MAP_CATEGORY_LABELS.get(info["category"], info["category"]), "#132334", "#7dd3fc"))
            elif cat in ("bangboo", "monsters", "npcs", "weapons") and info and not vis.get("specialty"):
                kind_lbl = {
                    "wengine": "W-Engine",
                    "accessory": "Accessory",
                    "destruction": "Destructible",
                }.get(str(info.get("kind") or cat).lower(), str(info.get("kind") or cat).title())
                badges.append((kind_lbl, "#1b2232", "#cbd5e1"))
            elif cat == "vfx":
                badges.append((str(r.get("kind_key") or "VFX").title(), "#251d30", "#c084fc"))
            elif cat in ("media2d", "audio", "fonts"):
                badges.append((str(r.get("subkind") or cat).replace("_", " ").title(), "#1b2232", "#cbd5e1"))
            self._set_hero_badges(badges)

            blocks = r.get("blocks") or []
            req_chk_blks: list[str] = []
            if cat in ("characters", "bangboo") and not is_folder:
                oz_rec = load_oz_character_index().get(r["id"])
                if isinstance(oz_rec, dict):
                    req_chk_blks = collect_entry_required_blks(oz_rec, include_anims=True, include_deps=True)
            elif cat in ("monsters", "npcs", "weapons") and not is_folder:
                src_k = r.get("category_src") if cat == "weapons" else cat
                if src_k == "characters":
                    oz_rec = load_oz_character_index().get(r["id"])
                else:
                    oz_rec = (self.entities_index.get(src_k or cat) or {}).get(r["id"])
                if isinstance(oz_rec, dict):
                    req_chk_blks = collect_entry_required_blks(oz_rec, include_anims=True, include_deps=True)
            elif cat == "maps" and not is_folder:
                oz_rec = load_oz_map_index().get(r["id"])
                if isinstance(oz_rec, dict):
                    req_chk_blks = collect_map_required_blks(r["id"], oz_rec)
            blocks = req_chk_blks or list(blocks)
            found_blk, total_blk, blk_bytes = self._inspect_blk_sources(blocks)
            src_stat = f"{found_blk}/{total_blk} .blk ({human_size(blk_bytes)})" if total_blk else "Catalog entry"

            stats: list[tuple[str, str]] = []
            extra_rows: list[tuple[str, str]] = []
            sig_w = None

            if info and cat == "characters" and is_group_ctr:
                gmeta = r.get("group_meta") or {}
                sig_w = catalog.get_agent_signature_wengine(r["id"])
                personas_n = len(r.get("children") or [])
                stats = [
                    ("Personas", f"{personas_n} selectable"),
                    ("Skins / Outfits", f"{int(gmeta.get('skin_count', 0))} casual skins"),
                    ("Weapons / Parts", f"{int(gmeta.get('attachment_count', 0))} parts"),
                    ("Signature W-Engine", sig_w[1] if sig_w else f"{len(mem_ids)} total models"),
                ]
                extra_rows.append(("Family Group", f"{info.get('family_display', r['name'])} ({len(mem_ids)} member(s))"))
                extra_rows.append(("Note", "Expand this group to export a persona or casual skin individually, or use Export Entire Family."))
                if sig_w:
                    extra_rows.append(("Signature W-Engine", f"{sig_w[1]} ({sig_w[0]})"))
            elif info and cat == "characters":
                sig_w = catalog.get_agent_signature_wengine(r["id"]) if not is_folder else None
                anim_src = f" (from {info['anim_inherited_from']})" if info.get("anim_inherited_from") else ""
                stats = [
                    ("Meshes / Blocks", f"{info['mesh_count']} mesh • {len(blocks)} .blk"),
                    ("Animations", f"{info['anim_count']} clips"),
                    ("Local Sources", src_stat),
                    ("Signature W-Engine", sig_w[1] if sig_w else (f"Family ({len(mem_ids)})" if len(mem_ids) > 1 else (info.get("base") or "Standalone"))),
                ]
                if info.get("base"):
                    extra_rows.append(("Base Variant", info["base"]))
                if info.get("family_display") and len(mem_ids) > 1:
                    extra_rows.append(("Family Group", f"{info['family_display']} ({len(mem_ids)} member(s))"))
                if sig_w:
                    extra_rows.append(("Signature W-Engine", f"{sig_w[1]} ({sig_w[0]})"))
                if anim_src:
                    extra_rows.append(("Animation Rig", info["anim_inherited_from"]))
            elif info and cat in ("bangboo", "monsters", "npcs", "weapons"):
                w_owner = info.get("wengine_owner") or ""
                raw_kind = str(info.get("kind") or cat)
                kind_lbl = {
                    "wengine": "W-Engine",
                    "char_weapon": "Character Weapon",
                    "accessory": "Proxy Accessory",
                    "item": "Item",
                    "device": "Device",
                    "destruction": "Destructible",
                    "prop": "Prop",
                    "bangboo": "Bangboo",
                }.get(raw_kind.lower(), raw_kind.title())
                if cat == "weapons" and vis.get("rank"):
                    kind_lbl = f"{vis['rank']}-Rank W-Engine"
                mesh_n = int(info.get("mesh_count") or 0)
                slot3 = (
                    ("Specialty", vis["specialty"])
                    if (cat == "weapons" and vis.get("specialty") and mesh_n == 0)
                    else ("Meshes", f"{mesh_n} mesh .blk")
                )
                stats = [
                    ("Type", kind_lbl),
                    ("Signature Agent" if w_owner else "Animations", w_owner or f"{info.get('anim_count', 0)} clips"),
                    slot3,
                    ("Local Sources", src_stat),
                ]
                if cat == "weapons" and w_owner:
                    extra_rows.append(("Signature Agent", w_owner))
                    extra_rows.append(("Animations", f"{info.get('anim_count', 0)} clips"))
            elif info and cat == "maps":
                ex_list: list[str] = []
                if info.get("extra_scenes"):
                    oz_m = load_oz_map_index().get(r["id"]) or {}
                    ex_list = [
                        str(e.get("cab") or e.get("blk") or "")
                        for e in (oz_m.get("extra_scenes") or ())
                        if isinstance(e, dict)
                    ]
                sec_str = f"{info['sectors']} ({(info['coverage'] or 0) * 100:.0f}%)" if info.get("sectors") else "Single Scene"
                stats = [
                    ("Category", catalog.MAP_CATEGORY_LABELS.get(info["category"], info["category"])),
                    ("Sectors", sec_str),
                    ("Layers", f"{len(ex_list)} extra" if ex_list else (f"Layer of {info['layer_of']}" if info.get("layer_of") else "Base Scene")),
                    ("Local Sources", src_stat),
                ]
                if info.get("layer_of"):
                    extra_rows.append(("Layer Of", info["layer_of"]))
                if info.get("variant_of"):
                    extra_rows.append(("Duplicate Of", info["variant_of"]))
                if ex_list:
                    extra_rows.append(("Extra Layers", ", ".join(ex_list[:8])))
            elif cat == "vfx":
                vrec = r.get("vfx_rec") or {}
                stats = [
                    ("Type", str(r.get("kind_key") or "VFX").title()),
                    ("Prefab Name", r["id"]),
                    ("Container .blk", Path(str(vrec.get("blk") or "")).name or "—"),
                    ("Local Sources", src_stat),
                ]
                if vrec.get("cab"):
                    extra_rows.append(("Root CAB", str(vrec["cab"])))
            elif cat == "audio":
                if r.get("subkind") == "mapped_group":
                    pcks = r.get("pck_paths") or []
                    stats = [
                        ("Audio Entries", f"{r.get('count', 0):,}"),
                        ("SoundBanks", f"{r.get('bnk_count', 0):,} .bnk"),
                        ("Archives", f"{len(pcks)} .pck"),
                        ("Status", r["status"]),
                    ]
                    extra_rows.append(("Archives", ", ".join(Path(p).name for p in pcks[:10])))
                else:
                    pck_p = Path(r.get("path") or "")
                    pck_sz = human_size(pck_p.stat().st_size) if pck_p.is_file() else r["status"]
                    stats = [
                        ("Container", "AKPK (.pck)"),
                        ("Size", pck_sz),
                        ("Location", pck_p.parent.name if pck_p else "—"),
                        ("Extract SFX", ".bnk WEM enabled" if self.chk_basic_bnk.isChecked() else "Direct"),
                    ]
                    extra_rows.append(("File Path", str(pck_p)))
            else:
                stats = [
                    ("Subcategory", str(r.get("subkind") or cat).replace("_", " ").title()),
                    ("Items / Entries", str(len(r.get("children") or [])) if is_folder else r["status"]),
                    ("Blocks", f"{len(blocks)} indexed"),
                    ("Local Sources", src_stat),
                ]
            self._set_stat_cards(stats)

            if cat in ("characters", "bangboo", "monsters", "npcs", "weapons"):
                btn_lbls = {
                    "characters": "Export Character",
                    "bangboo": "Export Bangboo",
                    "monsters": "Export Monster",
                    "npcs": "Export NPC",
                    "weapons": "Export 3D Model",
                }
                self.btn_basic_export1.setText(btn_lbls[cat])
                self.btn_basic_export2.setText("Animations Only")
                if len(mem_ids) > 1:
                    self.btn_basic_export_group.setText(f"Family ({len(mem_ids)})")
            elif cat == "maps":
                self.btn_basic_export1.setText("Export Map (GLB)")
                self.btn_basic_export2.setText("Export Lights")
            elif cat == "vfx":
                self.btn_basic_export1.setText("Export Effect")
            elif cat == "media2d":
                sk = r.get("subkind")
                self.btn_basic_export1.setText(
                    "Export Sprite Pack" if sk == "sprite_pack"
                    else "Export Spine 2D Rig" if sk == "spine"
                    else "Export Texture2Ds"
                )
            elif cat == "audio":
                self.btn_basic_export1.setText("Extract Mapped Group" if r.get("subkind") == "mapped_group" else "Unpack .pck Audio")
            elif cat == "fonts":
                sk = r.get("subkind")
                self.btn_basic_export1.setText(
                    "Export All Shaders" if sk == "shaders_all"
                    else "Export Data Pack" if sk == "data_pack"
                    else "Export All Fonts"
                )

            exp_dir = {
                "characters": cfg.FINAL_ROOT / "Characters" / r["id"],
                "bangboo": cfg.FINAL_ROOT / "Exports" / r["id"],
                "monsters": cfg.FINAL_ROOT / "Exports" / "Monsters" / r["id"],
                "npcs": cfg.FINAL_ROOT / "Exports" / "NPCs" / r["id"],
                "weapons": (
                    cfg.FINAL_ROOT / "Characters" / r["id"]
                    if r.get("category_src") == "characters"
                    else cfg.FINAL_ROOT / "Exports" / ("Weapons" if r.get("category_src") == "weapons" else "Props") / r["id"]
                ),
            }.get(cat)
            glb_ready = None
            sidecar_ready = None
            if (not is_folder) and cat in ("characters", "bangboo", "monsters", "npcs", "weapons", "maps"):
                glb_ready = catalog.find_exported_glb(r["id"], cfg.get_export_search_roots())
            elif (not is_folder) and cat == "vfx":
                sidecar_ready = self._find_exported_sidecar("vfx", r["id"])

            html_parts = [
                "<style>"
                "body{color:#cbd5e1;font-size:12px;margin:0;}"
                ".box{background:#101521;border:1px solid #1f2739;border-radius:6px;padding:8px 10px;margin-bottom:8px;}"
                ".ok{background:#0f2419;border:1px solid #1e4631;color:#86efac;}"
                ".warn{background:#271d0f;border:1px solid #593e18;color:#fcd34d;}"
                ".hdr{color:#94a3b8;font-size:10px;font-weight:700;text-transform:uppercase;margin-bottom:4px;}"
                "table{width:100%;border-collapse:collapse;}"
                "td{padding:2px 4px;vertical-align:top;}"
                ".k{color:#64748b;width:115px;font-weight:600;}"
                ".v{color:#e2e8f0;}"
                ".mono{font-family:'JetBrains Mono',Consolas,monospace;font-size:11px;color:#93c5fd;}"
                "</style>"
            ]

            if glb_ready is not None:
                html_parts.append(
                    f"<div class='box ok'><b>&#10003; Ready in 3D Viewer</b> &mdash; <span class='mono'>{_esc(glb_ready.name)}</span></div>"
                )
            elif sidecar_ready is not None:
                html_parts.append(
                    f"<div class='box ok'><b>&#10003; Ready in 3D Viewer</b> &mdash; <span class='mono'>{_esc(sidecar_ready.parent.name)}/{_esc(sidecar_ready.name)}</span></div>"
                )
            elif total_blk > 0 and found_blk == total_blk:
                html_parts.append(
                    f"<div class='box'><b>Ready offline</b> &mdash; all {total_blk} container(s) ({_esc(human_size(blk_bytes))}) present locally.</div>"
                )
            elif total_blk > 0:
                html_parts.append(
                    f"<div class='box warn'><b>{found_blk}/{total_blk} .blk on disk</b> &mdash; missing containers auto-pull via On-Demand CDN if enabled.</div>"
                )

            bstats = vis.get("base_stats") or {}
            if any(bstats.get(k, 0) > 0 for k in ("hp", "atk", "def", "impact")):
                html_parts.append(
                    "<div class='box'><div class='hdr'>Agent Base Stats (Lv.1)</div>"
                    "<table><tr>"
                    f"<td><span class='k'>HP</span><br><b>{bstats.get('hp', 0):,}</b></td>"
                    f"<td><span class='k'>ATK</span><br><b>{bstats.get('atk', 0):,}</b></td>"
                    f"<td><span class='k'>DEF</span><br><b>{bstats.get('def', 0):,}</b></td>"
                    f"<td><span class='k'>Impact</span><br><b>{bstats.get('impact', 0):,}</b></td>"
                    "</tr></table></div>"
                )

            if extra_rows:
                rows_html = "".join(f"<tr><td class='k'>{_esc(k)}</td><td class='v'>{_esc(v)}</td></tr>" for k, v in extra_rows)
                html_parts.append(f"<div class='box'><div class='hdr'>Details</div><table>{rows_html}</table></div>")

            children = r.get("children") or []
            if children:
                ch_items = "".join(
                    f"<li><b>{_esc(c.get('name'))}</b> <span style='color:#64748b;'>({_esc(c.get('status'))})</span></li>"
                    for c in children[:18]
                )
                more = f"<div style='color:#64748b;margin-top:3px;'>... and {len(children) - 18} more</div>" if len(children) > 18 else ""
                lbl = "Subgroup Items" if is_folder else "Skins / Variants / Companions"
                html_parts.append(
                    f"<div class='box'><div class='hdr'>{lbl} ({len(children)})</div>"
                    f"<ul style='margin:2px 0 0 16px;padding:0;'>{ch_items}</ul>{more}</div>"
                )

            if r.get("samples"):
                s_items = "".join(f"<li class='mono'>{_esc(s)}</li>" for s in r["samples"][:14])
                html_parts.append(f"<div class='box'><div class='hdr'>Sample Assets</div><ul style='margin:2px 0 0 16px;padding:0;'>{s_items}</ul></div>")

            if exp_dir and exp_dir.exists():
                files = sorted(str(p.relative_to(exp_dir)) for p in exp_dir.rglob("*") if p.is_file())
                if files:
                    n_glb = sum(1 for f in files if f.lower().endswith(".glb"))
                    n_anim = sum(1 for f in files if f.lower().endswith(".anim"))
                    n_blend = sum(1 for f in files if f.lower().endswith(".blend"))
                    summary = f"{len(files)} file(s): {n_glb} .glb, {n_blend} .blend, {n_anim} .anim"
                    f_items = "".join(f"<li class='mono'>{_esc(f)}</li>" for f in files[:20])
                    html_parts.append(
                        f"<div class='box'><div class='hdr'>Exported Output &mdash; {_esc(summary)}</div>"
                        f"<ul style='margin:2px 0 0 16px;padding:0;'>{f_items}</ul></div>"
                    )

            issues = r.get("issues") or []
            if issues:
                iss_items = "".join(f"<li>{_esc(iss)}</li>" for iss in issues)
                html_parts.append(f"<div class='box warn'><div class='hdr'>Detected Notes</div><ul style='margin:2px 0 0 16px;padding:0;'>{iss_items}</ul></div>")

            if blocks:
                blk_preview = ", ".join(_esc(b) for b in blocks[:24])
                tail = f" <span style='color:#64748b;'>(+{len(blocks) - 24} more)</span>" if len(blocks) > 24 else ""
                html_parts.append(
                    f"<div class='box'><div class='hdr'>Container Blocks ({len(blocks)})</div>"
                    f"<div class='mono'>{blk_preview}{tail}</div></div>"
                )

            self.basic_info.setHtml("".join(html_parts))

        def _basic_inspect_in_advanced(self):
            r = self._selected_basic_item()
            if not r or r.get("is_folder"):
                return
            cat = r["cat"]
            self._switch_mode(1)
            if cat in ("characters", "bangboo", "monsters", "npcs", "weapons", "maps", "vfx", "media2d"):
                self._open_block_group(f"{cat.title()}: {r['name']}", r.get("blocks", []))
            elif cat == "audio":
                if r.get("path"):
                    self.open_akpk(Path(r["path"]))
                elif r.get("pck_paths"):
                    self.open_akpk(Path(r["pck_paths"][0]))
            elif cat == "fonts":
                if r.get("blocks"):
                    self._open_block_group(f"Fonts / Data: {r['name']}", r.get("blocks", []))
                else:
                    self.open_directory(self.files_root / "Blocks")

        def _run_basic_export(self, title: str, fn) -> int:
            self._release_viewer_before_heavy_task("starting export")
            reset_export_cancel()
            error_reporting.record_breadcrumb(f"Start export: {title}")
            running = [True]
            done_rc = [1]

            class _ExportProgressDialog(QDialog):
                def reject(self_dlg):
                    if running[0]:
                        _req_cancel()
                        return
                    super().reject()

                def closeEvent(self_dlg, ev):
                    if running[0]:
                        _req_cancel()
                        ev.ignore()
                        return
                    super().closeEvent(ev)

            dlg = _ExportProgressDialog(self)
            dlg.setWindowTitle(title)
            dlg.resize(760, 440)
            lay = QVBoxLayout(dlg)
            log = QPlainTextEdit()
            log.setReadOnly(True)
            log.setFont(QFont("JetBrains Mono, Consolas, monospace", 10))
            lay.addWidget(log, 1)

            btn_row = QHBoxLayout()
            btn_row.addStretch()
            btn_cancel = QPushButton("Cancel")
            btn_close = QPushButton("Close")
            btn_close.setEnabled(False)
            btn_row.addWidget(btn_cancel)
            btn_row.addWidget(btn_close)
            lay.addLayout(btn_row)

            def _req_cancel():
                if not running[0] or not btn_cancel.isEnabled():
                    return
                cancel_active_exports()
                btn_cancel.setEnabled(False)
                btn_cancel.setText("Cancelling...")
                log.appendPlainText("\n[Cancelling active export — waiting for active step to finish...]")

            def _on_fin(rc: int):
                running[0] = False
                done_rc[0] = int(rc)
                btn_cancel.setEnabled(False)
                btn_close.setEnabled(True)
                log.appendPlainText(f"\n[Done rc={rc}]")

            def _on_fail(err: str):
                running[0] = False
                btn_cancel.setEnabled(False)
                btn_close.setEnabled(True)
                log.appendPlainText(f"\n[ERROR] {err}")
                if "cancelled" not in str(err).lower():
                    rep = error_reporting.capture_error_report(
                        title=f"Export failed: {title}",
                        message=err,
                        context="export",
                        details=err,
                    )
                    if not rep.get("deduplicated") and cfg.is_auto_error_reporting_enabled():
                        self._present_error_report(rep, parent=dlg)

            btn_cancel.clicked.connect(_req_cancel)
            btn_close.clicked.connect(dlg.accept)

            w = BatchExportWorker(fn)
            w.log_line.connect(log.appendPlainText)
            w.finished_rc.connect(_on_fin)
            w.failed.connect(_on_fail)
            self._track_worker(w)
            w.start()
            dlg.exec()
            try:
                w.log_line.disconnect(log.appendPlainText)
                w.finished_rc.disconnect(_on_fin)
                w.failed.disconnect(_on_fail)
            except Exception:
                pass
            if w.isRunning():
                cancel_active_exports()
                _retire_thread(w, wait_ms=3000)
            self.viewer_widget.refresh_catalog()
            self._refresh_version_badge()
            self._on_basic_item_selected()
            return int(done_rc[0])

        @staticmethod
        def _find_exported_sidecar(kind: str, item_id: str) -> Path | None:
            sname = vfx.sanitize_name(item_id)
            if kind == "vfx":
                for gr in cfg.get_export_search_roots():
                    cand = vfx.effects_root(gr) / sname / "vfx_bundle.json"
                    if cand.is_file():
                        return cand
            return None

        def _basic_view_in_3d(self):
            r = self._selected_basic_item()
            if not r or r.get("is_folder"):
                return
            cat = r["cat"]
            if cat == "vfx":
                bundle_p = self._find_exported_sidecar("vfx", r["id"])
                if bundle_p is None:
                    out_dir = cfg.FINAL_ROOT
                    rc = self._run_basic_export(
                        f"Exporting VFX {r['id']}",
                        lambda cb: export_vfx_prefab(
                            r["id"], game_root=self.game_root, out_root=out_dir, log_cb=cb,
                        ),
                    )
                    if rc == 0:
                        bundle_p = self._find_exported_sidecar("vfx", r["id"])
                if bundle_p is not None and bundle_p.is_file():
                    self._switch_mode(2)
                    self.viewer_widget.load_vfx_preview(bundle_p)
                else:
                    QMessageBox.information(self, "3D Viewer", f"Could not export VFX {r['id']}.")
                return
            if cat not in ("characters", "bangboo", "monsters", "npcs", "weapons", "maps"):
                return
            glb_p = catalog.find_exported_glb(r["id"], cfg.get_export_search_roots())
            if glb_p is None:
                out_dir = cfg.FINAL_ROOT / "Exports"
                cfg.record_export_dir(out_dir)
                export_shaders = self.chk_basic_shaders.isChecked()
                if cat in ("characters", "bangboo"):
                    rc = self._run_basic_export(
                        f"Exporting {r['name']} for 3D Viewer",
                        lambda cb: export_character_full(
                            r["id"], out_dir=out_dir, convert_glb=True, log_cb=cb,
                            game_root=self.game_root, export_shaders=export_shaders,
                        ),
                    )
                elif cat in ("monsters", "npcs", "weapons"):
                    ent_cat = r.get("category_src") if cat == "weapons" else cat
                    rc = self._run_basic_export(
                        f"Exporting {r['name']} for 3D Viewer",
                        lambda cb: export_entity_full(
                            r["id"], category=ent_cat, out_dir=out_dir, convert_glb=True, log_cb=cb,
                            game_root=self.game_root, export_shaders=export_shaders,
                        ),
                    )
                else:
                    rc = self._run_basic_export(
                        f"Exporting Map {r['id']} for 3D Viewer",
                        lambda cb: export_scene_map(
                            r["id"], resume=True, workers=cfg.default_worker_count(4),
                            out_dir=out_dir, log_cb=cb, game_root=self.game_root, export_shaders=export_shaders,
                        ),
                    )
                if rc == 0:
                    glb_p = catalog.find_exported_glb(r["id"], cfg.get_export_search_roots())
            if glb_p is not None and glb_p.is_file():
                self._switch_mode(2)
                self.viewer_widget.load_model(glb_p)
            else:
                QMessageBox.information(
                    self, "3D Viewer",
                    f"Could not find an exported .glb for {r['name']}. Ensure Blender is installed so FBX/OBJ converts to GLB.",
                )

        def _basic_export_primary(self):
            r = self._selected_basic_item()
            if not r or r.get("is_folder"):
                return
            cat = r["cat"]
            out = QFileDialog.getExistingDirectory(self, "Select Export Destination", str(cfg.FINAL_ROOT / "Exports"))
            if not out:
                return
            out_dir = Path(out)
            cfg.record_export_dir(out_dir)
            export_shaders = self.chk_basic_shaders.isChecked()
            toon_blend = self.chk_basic_toon_blend.isChecked()
            extract_bnk = self.chk_basic_bnk.isChecked()
            if cat in ("characters", "bangboo"):
                self._run_basic_export(
                    f"Exporting {r['name']}",
                    lambda cb: export_character_full(
                        r["id"], out_dir=out_dir, convert_glb=True, log_cb=cb,
                        game_root=self.game_root, export_shaders=export_shaders,
                        blender_toon_shader=toon_blend,
                    ),
                )
            elif cat in ("monsters", "npcs", "weapons"):
                ent_cat = r.get("category_src") if cat == "weapons" else cat
                self._run_basic_export(
                    f"Exporting {r['name']}",
                    lambda cb: export_entity_full(
                        r["id"], category=ent_cat, out_dir=out_dir, convert_glb=True,
                        log_cb=cb, game_root=self.game_root, export_shaders=export_shaders,
                        blender_toon_shader=toon_blend,
                    ),
                )
            elif cat == "maps":
                self._run_basic_export(
                    f"Exporting Map {r['id']}",
                    lambda cb: export_scene_map(
                        r["id"], resume=True, workers=cfg.default_worker_count(4),
                        out_dir=out_dir, log_cb=cb, game_root=self.game_root, export_shaders=export_shaders,
                    ),
                )
            elif cat == "vfx":
                self._run_basic_export(
                    f"Exporting Effect {r['id']}",
                    lambda cb: export_vfx_prefab(
                        r["id"], game_root=self.game_root, out_root=out_dir, log_cb=cb,
                    ),
                )
            elif cat == "media2d":
                sk = r.get("subkind")
                if sk == "sprite_pack":
                    self._run_basic_export(
                        f"Exporting UI Pack: {r['name']}",
                        lambda cb: export_ui_sprite_group(r["id"], self.game_root, out_dir, log_cb=cb),
                    )
                elif sk == "spine":
                    self._run_basic_export(
                        f"Exporting Spine 2D: {r['name']}",
                        lambda cb: export_spine_rig(r["id"], self.game_root, out_dir, log_cb=cb),
                    )
                else:
                    self._run_basic_export(
                        f"Exporting Texture2D: {r['name']}",
                        lambda cb: export_texture_section(r["id"], r.get("blocks", []), self.game_root, out_dir, log_cb=cb),
                    )
            elif cat == "audio":
                if r.get("subkind") == "mapped_group":
                    self._run_basic_export(
                        f"Extracting Audio: {r['name']}",
                        lambda cb: export_audio_entries(
                            r.get("entries", []), out_dir / "Audio",
                            decode_wav=cfg.VGMSTREAM_CLI.is_file(), extract_bnk=extract_bnk, log_cb=cb,
                        ),
                    )
                else:
                    self._run_basic_export(
                        f"Unpacking {r['name']} (AnimeWwise Auto-Named)",
                        lambda cb: export_audio_pck(
                            Path(r["path"]), out_dir / "Audio",
                            use_wwise_map=True, decode_wav=cfg.VGMSTREAM_CLI.is_file(),
                            extract_bnk=extract_bnk, log_cb=cb,
                        ),
                    )
            elif cat == "fonts":
                sk = r.get("subkind")
                if sk == "shaders_all":
                    self._run_basic_export(
                        "Exporting In-Game Shaders (.shader)",
                        lambda cb: export_game_shaders(out_dir / "Shaders", game_root=self.game_root, log_cb=cb),
                    )
                elif sk == "data_pack":
                    self._run_basic_export(
                        f"Exporting {r['name']}",
                        lambda cb: export_data_pack(r["pack_key"], self.game_root, out_dir, log_cb=cb),
                    )
                else:
                    self._run_basic_export(
                        "Exporting Fonts",
                        lambda cb: export_fonts(self.game_root, out_dir / "Fonts", log_cb=cb),
                    )

        def _basic_export_secondary(self):
            r = self._selected_basic_item()
            if not r or r.get("is_folder") or r["cat"] not in ("characters", "bangboo", "monsters", "npcs", "maps"):
                return
            cat = r["cat"]
            prompt = "Select Map Lights Destination" if cat == "maps" else "Select Animations Destination"
            out = QFileDialog.getExistingDirectory(self, prompt, str(cfg.FINAL_ROOT / "Exports"))
            if not out:
                return
            out_dir = Path(out)
            cfg.record_export_dir(out_dir)
            if cat == "maps":
                glb_p = catalog.find_exported_glb(r["id"], [out_dir, *cfg.get_export_search_roots()])
                map_dir = glb_p.parent if glb_p is not None else (out_dir / r["id"])
                self._run_basic_export(
                    f"Exporting Map Lights: {r['name']}",
                    lambda cb: export_map_lights(r["id"], map_dir, game_root=self.game_root, log_cb=cb),
                )
            elif cat in ("characters", "bangboo"):
                self._run_basic_export(
                    f"Exporting Animations: {r['name']}",
                    lambda cb: export_character_animations_only(r["id"], self.game_root, out_dir, log_cb=cb),
                )
            else:
                self._run_basic_export(
                    f"Exporting Animations: {r['name']}",
                    lambda cb: export_entity_animations_only(r["id"], self.game_root, out_dir, category=cat, log_cb=cb),
                )

        def _basic_export_group(self):
            r = self._selected_basic_item()
            if not r or r["cat"] != "characters":
                return
            mem_ids = r.get("family_member_ids") or []
            if len(mem_ids) <= 1:
                return
            out = QFileDialog.getExistingDirectory(self, "Select Family Export Destination", str(cfg.FINAL_ROOT / "Exports"))
            if not out:
                return
            out_dir = Path(out)
            cfg.record_export_dir(out_dir)
            export_shaders = self.chk_basic_shaders.isChecked()
            toon_blend = self.chk_basic_toon_blend.isChecked()
            self._run_basic_export(
                f"Exporting Family: {r['name']} ({len(mem_ids)} members)",
                lambda cb: export_character_family(
                    mem_ids, out_dir, convert_glb=True, log_cb=cb,
                    game_root=self.game_root, export_shaders=export_shaders,
                    blender_toon_shader=toon_blend,
                ),
            )

        def _basic_export_fx(self):
            r = self._selected_basic_item()
            if not r or r.get("is_folder") or r["cat"] not in ("characters", "maps"):
                return
            out = QFileDialog.getExistingDirectory(self, "Select FX Destination", str(cfg.FINAL_ROOT))
            if not out:
                return
            out_dir = Path(out)
            cfg.record_export_dir(out_dir)
            cat = r["cat"]
            if cat == "characters":
                glb_p = catalog.find_exported_glb(r["id"], [out_dir, *cfg.get_export_search_roots()])
                char_dir = glb_p.parent if glb_p is not None else (out_dir / r["id"])
                self._run_basic_export(
                    f"Exporting Character FX: {r['name']}",
                    lambda cb: export_character_effects(
                        r["id"], char_dir, game_root=self.game_root, out_root=out_dir, log_cb=cb,
                    ),
                )
            else:
                glb_p = catalog.find_exported_glb(r["id"], [out_dir, *cfg.get_export_search_roots()])
                map_dir = glb_p.parent if glb_p is not None else (out_dir / r["id"])
                self._run_basic_export(
                    f"Exporting Scene FX: {r['name']}",
                    lambda cb: export_scene_effects(
                        r["id"], map_dir, game_root=self.game_root, out_root=out_dir, log_cb=cb,
                    ),
                )

        def _refresh_current_view(self):
            self._refresh_version_badge()
            if self.current_mode == "dir" and self.current_dir and self.current_dir.exists():
                self.open_directory(self.current_dir)

        def _refresh_version_badge(self):
            v = cfg.collect_game_version(self.game_root)
            reg = str(v.get("cdn_region") or "global").upper()
            if v["blk_count"] == 0 and (v.get("cdn_workspace") or v.get("auto_cdn_pull")):
                src_txt = f"CDN ({reg}) • On-Demand"
            else:
                cdn_tag = " +CDN" if v.get("auto_cdn_pull") else ""
                src_txt = f"{v['platform']} • {v['blk_count']:,} .blk{cdn_tag}"
            self.status_source_pill.setText(src_txt)
            pull_str = f"Enabled ({reg})" if v.get("auto_cdn_pull") else "Disabled"
            self.status_source_pill.setToolTip(
                f"Platform: {v['platform']}\n"
                f"Unity: {v['unity_version']}  |  res_revision: {v['res_revision']}\n"
                f"Local .blk containers: {v['blk_count']:,}\n"
                f"On-Demand CDN Pull: {pull_str}\n"
                f"Game Root: {v['game_root']}\n\n"
                "Click to configure or switch Game Source"
            )
            if v["cli_ready"]:
                tools_txt = "● CLI Ready" if cfg.is_windows() else "● CLI+Wine"
                tools_color = "#86efac"
                tools_note = "AnimeStudio.CLI is ready for extraction & asset indexing."
            elif not v["cli_exists"]:
                tools_txt = "● CLI Missing"
                tools_color = "#fca5a5"
                tools_note = "AnimeStudio.CLI is missing. Click to download/configure tools."
            else:
                tools_txt = "● Wine Missing"
                tools_color = "#fcd34d"
                tools_note = "Wine is required to run AnimeStudio.CLI on Linux/macOS. Click to setup."
            self.status_tools_pill.setText(tools_txt)
            self.status_tools_pill.setStyleSheet(f"color: {tools_color};")
            self.status_tools_pill.setToolTip(f"{tools_note}\n\nClick to manage Tools & Dependencies")
            if hasattr(self, "status_ver_lbl"):
                self.status_ver_lbl.setText(f"v{__version__}")

        def show_version_dialog(self):
            ToolsManagerDialog(self.game_root, self).exec()
            self._refresh_version_badge()

        def show_quick_guide_dialog(self):
            dlg = QDialog(self)
            dlg.setWindowTitle("OpenZenless — Quick Guide")
            _fit_to_screen(dlg, 720, 600)
            lay = QVBoxLayout(dlg)
            lay.setContentsMargins(16, 14, 16, 14)
            lay.setSpacing(10)

            hdr = QHBoxLayout()
            hdr.setSpacing(8)
            title = QLabel("OpenZenless Quick Guide")
            title.setStyleSheet("font-size: 16px; font-weight: 700; color: #f59e0b;")
            ver_lbl = QLabel(f"v{__version__}")
            ver_lbl.setStyleSheet("color: #64748b; font-size: 11px; font-weight: 600;")
            hdr.addWidget(title)
            hdr.addStretch()
            hdr.addWidget(ver_lbl)
            lay.addLayout(hdr)

            view = QTextBrowser()
            view.setOpenExternalLinks(True)
            view.setHtml(
                "<style>"
                "body{color:#cbd5e1;font-size:12px;margin:0;}"
                ".card{background-color:#111622;margin-bottom:8px;}"
                ".st{color:#f8fafc;font-size:13px;font-weight:700;margin-bottom:4px;}"
                ".n{color:#f59e0b;font-weight:800;}"
                "code{background-color:#1c2334;color:#fde68a;font-family:'JetBrains Mono',Consolas,monospace;font-size:11px;padding:1px 4px;}"
                "ul{margin:4px 0 0 18px;padding:0;}"
                "li{margin-bottom:3px;}"
                "table.keys{width:100%;border-collapse:collapse;margin-top:4px;}"
                "table.keys td{padding:3px 6px;border-bottom:1px solid #1c2436;}"
                "</style>"
                "<table width='100%' cellspacing='0' cellpadding='10' class='card'><tr><td>"
                "<div class='st'><span class='n'>1. </span>Pick a Game Source</div>"
                "Open <code>&#9776; &rarr; Game Sources...</code> or click the bottom-right <b>Source Pill</b>:<ul>"
                "<li><b>On-Demand CDN:</b> Browse immediately (0 GB upfront) and pull required <code>.blk</code> files automatically on export.</li>"
                "<li><b>Local PC / Android:</b> Point to <code>ZenlessZoneZero Game/</code> or extracted mobile <code>files/</code>.</li>"
                "<li><b>Bulk CDN &amp; Phone ADB:</b> Inside Game Sources, open its <code>&#9776;</code> menu to download full builds, pull via ADB, or setup tools.</li>"
                "</ul></td></tr></table>"
                "<table width='100%' cellspacing='0' cellpadding='10' class='card'><tr><td>"
                "<div class='st'><span class='n'>2. </span>Browse &amp; Inspect (Basic Mode)</div><ul>"
                "<li>Explore <b>9 categories</b> (Characters, Bangboo, Monsters, NPCs, W-Engines &amp; Props, Curated Maps, 2D Media, Audio, Fonts &amp; Data).</li>"
                "<li>Filter with <code>Ctrl+F</code> and the type dropdown; view Enka portraits, Rank/Element/Specialty badges, Lv.1 stats, and local <code>.blk</code> sizes.</li>"
                "<li>Click the bottom-right <b>Tools Pill</b> anytime to check or install <code>AnimeStudio.CLI</code>, <code>Wine</code>, <code>vgmstream</code>, <code>ADB</code>, or <code>Blender</code>.</li>"
                "</ul></td></tr></table>"
                "<table width='100%' cellspacing='0' cellpadding='10' class='card'><tr><td>"
                "<div class='st'><span class='n'>3. </span>Export Assets</div><ul>"
                "<li>Click the primary amber button on any item for one-click export, or <code>Export...</code> (<code>Ctrl+E</code>) for batch jobs.</li>"
                "<li>Active exports stream live logs and can be stopped safely via <b>Cancel</b>.</li>"
                "</ul></td></tr></table>"
                "<table width='100%' cellspacing='0' cellpadding='10' class='card'><tr><td>"
                "<div class='st'><span class='n'>4. </span>Native 3D Viewer</div><ul>"
                "<li>Switch to <b>3D Viewer</b> (or click <b>3D Viewer</b> on any Basic Mode model).</li>"
                "<li>Toolbar: <b>Toon</b> + Lighting Preset, <b>Skybox</b>, <b>Textures</b>, <b>Wire</b>, <b>Fly</b> (<code>F</code>), <b>Skeleton</b>, <b>Weapons</b>, <b>Reset</b>, <b>Screenshot</b>, and <code>Scene &#9662;</code>. Active toggles glow <b>amber</b>.</li>"
                "<li>Camera: Drag to orbit &bull; Scroll to zoom &bull; <code>F</code> toggles Fly Cam (<code>WASD</code> / <code>Q</code> / <code>E</code> / <code>Shift</code>).</li>"
                "</ul></td></tr></table>"
                "<table width='100%' cellspacing='0' cellpadding='10' class='card'><tr><td>"
                "<div class='st'><span class='n'>5. </span>Shortcuts &amp; Advanced Mode</div>"
                "<table class='keys'>"
                "<tr><td><code>F1</code></td><td>Open Quick Guide</td>"
                "<td><code>Ctrl+F</code></td><td>Focus search in active tab</td></tr>"
                "<tr><td><code>Ctrl+E</code></td><td>Open Batch Export wizard</td>"
                "<td><code>F5</code></td><td>Refresh current view &amp; status bar</td></tr>"
                "<tr><td><code>Backspace</code> / <code>Enter</code></td><td>Up / Open in Advanced Mode</td>"
                "<td><code>F</code> / <code>R</code></td><td>Fly Cam / Reset Camera in 3D Viewer</td></tr>"
                "</table></td></tr></table>"
            )
            lay.addWidget(view, 1)

            open_docs = [False]
            btn_row = QHBoxLayout()
            btn_full_docs = QPushButton("Full Documentation...")
            btn_full_docs.clicked.connect(lambda: (open_docs.__setitem__(0, True), dlg.accept()))
            btn_ok = QPushButton("Got it")
            btn_ok.setObjectName("primaryBtn")
            btn_ok.clicked.connect(dlg.accept)
            btn_row.addWidget(btn_full_docs)
            btn_row.addStretch()
            btn_row.addWidget(btn_ok)
            lay.addLayout(btn_row)
            dlg.exec()
            if open_docs[0]:
                self.show_docs_dialog()

        def show_docs_dialog(self):
            dlg = QDialog(self)
            dlg.setWindowTitle("OpenZenless — Documentation & Guides")
            _fit_to_screen(dlg, 920, 680)
            lay = QVBoxLayout(dlg)
            tabs = QTabWidget()
            doc_pages = [
                ("Quick Guide", cfg.APP_DIR / "docs" / "QUICK_GUIDE.md"),
                ("Overview", cfg.DOC_FILE),
                ("GUI Guide", cfg.APP_DIR / "docs" / "GUI.md"),
                ("CLI Reference", cfg.APP_DIR / "docs" / "CLI.md"),
                ("PC Guide", cfg.APP_DIR / "docs" / "PC_GUIDE.md"),
                ("Mobile ADB", cfg.APP_DIR / "docs" / "MOBILE_EXTRACTION.md"),
            ]
            for label, doc_path in doc_pages:
                view = QTextBrowser()
                view.setOpenExternalLinks(True)
                if doc_path.is_file():
                    view.setMarkdown(doc_path.read_text(encoding="utf-8", errors="replace"))
                else:
                    view.setPlainText(f"Documentation file not found:\n{doc_path}")
                tabs.addTab(view, label)
            lay.addWidget(tabs, 1)
            btn_close = QPushButton("Close")
            btn_close.clicked.connect(dlg.accept)
            lay.addWidget(btn_close, alignment=Qt.AlignRight)
            dlg.exec()

        def _toggle_auto_error_reporting(self, checked: bool):
            cfg.set_auto_error_reporting(checked)
            error_reporting.record_breadcrumb(f"Auto error reporting -> {'on' if checked else 'off'}")

        def _present_error_report(self, report: dict, parent=None):
            if self._closing_app or self._err_dialog_open:
                return
            if os.environ.get("QT_QPA_PLATFORM", "").lower() == "offscreen" and not getattr(self, "_allow_offscreen_err_dlg", False):
                return
            self._err_dialog_open = True
            try:
                ErrorReportDialog(report, parent or self).exec()
            finally:
                self._err_dialog_open = False
                if hasattr(self, "act_auto_error_report"):
                    self.act_auto_error_report.blockSignals(True)
                    self.act_auto_error_report.setChecked(cfg.is_auto_error_reporting_enabled())
                    self.act_auto_error_report.blockSignals(False)

        def show_crash_reports_dialog(self):
            CrashReportsDialog(self).exec()
            if hasattr(self, "act_auto_error_report"):
                self.act_auto_error_report.blockSignals(True)
                self.act_auto_error_report.setChecked(cfg.is_auto_error_reporting_enabled())
                self.act_auto_error_report.blockSignals(False)

        def show_about_dialog(self):
            v = cfg.collect_game_version(self.game_root)
            QMessageBox.about(
                self,
                "About OpenZenless",
                (
                    f"<h3>OpenZenless v{__version__}</h3>"
                    "<p>Native cross-platform Zenless Zone Zero asset explorer, extractor, and 3D viewer.</p>"
                    f"<p><b>Source:</b> {v['platform']} ({v['blk_count']:,} .blk) • Unity {v['unity_version']}<br>"
                    f"<b>Game Root:</b> {v['game_root']}<br>"
                    f"<b>Output Root:</b> {cfg.FINAL_ROOT}</p>"
                    "<p><a href='https://github.com/bcan77/OpenZenless'>github.com/bcan77/OpenZenless</a></p>"
                ),
            )

        def _populate_tree(self):
            self.tree.clear()
            if self.files_root.exists():
                plat = cfg.detect_build_platform(self.game_root, self.files_root)
                lbl = f"Game Files ({plat})" if plat != "Unknown" else "Game Files (Root)"
                root_item = QTreeWidgetItem(self.tree, [lbl])
                root_item.setData(0, Qt.UserRole, ("dir", str(self.files_root)))
                root_item.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
                root_item.setExpanded(True)
                self._populate_dir_node(root_item, self.files_root)

            for pc_data in (
                self.game_root / "ZenlessZoneZero_Data",
                self.game_root / "ZenlessZoneZero Game" / "ZenlessZoneZero_Data",
                self.files_root.parent if self.files_root.name == "StreamingAssets" else Path("/nonexistent"),
            ):
                if pc_data.exists() and pc_data.name == "ZenlessZoneZero_Data":
                    pc_item = QTreeWidgetItem(self.tree, ["ZenlessZoneZero_Data (PC)"])
                    pc_item.setData(0, Qt.UserRole, ("dir", str(pc_data)))
                    pc_item.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
                    break

            apk_dir = self.game_root / "APKs" / "extracted"
            if apk_dir.exists():
                apk_item = QTreeWidgetItem(self.tree, ["APKs (extracted)"])
                apk_item.setData(0, Qt.UserRole, ("dir", str(apk_dir)))
                apk_item.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)

            if self.stage_blocks:
                st_root = QTreeWidgetItem(self.tree, [f"Stages ({len(self.stage_blocks)})"])
                for st in sorted(self.stage_blocks.keys()):
                    ch = QTreeWidgetItem(st_root, [f"{st} ({len(self.stage_blocks[st])} blks)"])
                    ch.setData(0, Qt.UserRole, ("stage", st))

            if self.char_blocks:
                ch_root = QTreeWidgetItem(self.tree, [f"Characters ({len(self.char_blocks)})"])
                for cname in sorted(self.char_blocks.keys()):
                    ch = QTreeWidgetItem(ch_root, [f"{cname} ({len(self.char_blocks[cname])} blks)"])
                    ch.setData(0, Qt.UserRole, ("char", cname))

        def _populate_dir_node(self, item: QTreeWidgetItem, path: Path):
            if item.childCount() > 0:
                return
            try:
                dirs = sorted([p for p in path.iterdir() if p.is_dir()], key=lambda p: p.name.lower())
            except OSError:
                return
            for d in dirs[:400]:
                child = QTreeWidgetItem(item, [d.name])
                child.setData(0, Qt.UserRole, ("dir", str(d)))
                child.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)

        def _on_tree_expanded(self, item: QTreeWidgetItem):
            meta = item.data(0, Qt.UserRole)
            if meta and meta[0] == "dir":
                self._populate_dir_node(item, Path(meta[1]))

        def _on_tree_clicked(self, item: QTreeWidgetItem, _col: int):
            meta = item.data(0, Qt.UserRole)
            if not meta:
                return
            kind, val = meta
            if kind == "dir":
                self.open_directory(Path(val))
            elif kind == "stage":
                self._open_block_group(f"Stage: {val}", self.stage_blocks.get(val, []))
            elif kind == "char":
                self._open_block_group(f"Character: {val}", self.char_blocks.get(val, []))

        def _reload_indexes(self):
            invalidate_index_cache()
            if hasattr(self, "portrait_store"):
                self.portrait_store.set_game_root(self.game_root)
            self.stage_blocks = self._load_stage_blocks()
            self.curated_maps = load_curated_map_index()
            self.char_blocks = self._load_char_blocks()
            self.char_names = load_character_names()
            self.entities_index = load_oz_entities_index()
            self.media_index = load_oz_media_index()
            self.audio_groups_cache = None
            self._populate_tree()
            self._populate_basic_categories()
            self._refresh_version_badge()

        def rebuild_asset_map(self):
            error_reporting.record_breadcrumb("Open Asset Map maintenance")
            self._release_viewer_before_heavy_task("rebuilding asset map")
            box = QMessageBox(self)
            box.setWindowTitle("Asset Map & Index Maintenance")
            box.setText("Choose how to update or verify the asset catalog indexes:")
            box.setInformativeText(
                "• Incremental Refresh: scans only changed/new .blk containers.\n"
                "• Full Rescan: clears cached scan records and rebuilds from scratch.\n"
                "• Validate & Repair: audits existing indexes and repairs leaks/deps without rescanning."
            )
            btn_inc = box.addButton("Incremental Refresh", QMessageBox.AcceptRole)
            btn_full = box.addButton("Full Rescan", QMessageBox.DestructiveRole)
            btn_val = box.addButton("Validate & Repair Indexes", QMessageBox.ActionRole)
            btn_cancel = box.addButton("Cancel", QMessageBox.RejectRole)
            box.setDefaultButton(btn_inc)
            box.exec()
            clicked = box.clickedButton()
            if clicked is None or clicked == btn_cancel:
                return
            if clicked == btn_val:
                self._run_basic_export(
                    "Validate & Repair Asset Indexes",
                    lambda cb: (validate_and_repair_indexes(game_root=self.game_root, fix=True, log_cb=cb), 0)[1],
                )
                self._reload_indexes()
                return

            has_local_blks = self.files_root.exists() and any(self.files_root.rglob("*.blk"))
            if not has_local_blks:
                QMessageBox.information(
                    self,
                    "No Local .blk Containers",
                    "No local .blk containers were found in the active Game Source.\n\n"
                    "Keeping the existing prebuilt/cached asset index intact.",
                )
                return

            force_full = clicked == btn_full
            map_dir = cfg.CACHE_DIR / "asset_map"
            to_unlink = [
                "manifest.json",
                "zzz_assets_map.json",
                "oz_maps_index.json",
                "oz_characters_index.json",
                "oz_entities_index.json",
                "oz_media_index.json",
                "character_index_auto.json",
                "stage_index_auto.json",
                "fonts_index_auto.json",
                "shaders_index_auto.json",
            ]
            if force_full:
                to_unlink.extend(["oz_index_records.jsonl", "oz_index_blk_state.json"])

            backup_dir = map_dir / "_backup_prev"
            if backup_dir.exists():
                shutil.rmtree(backup_dir, ignore_errors=True)
            backed_up = False
            for fname in to_unlink:
                p = map_dir / fname
                if p.exists():
                    try:
                        backup_dir.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(p, backup_dir / fname)
                        backed_up = True
                        p.unlink()
                    except OSError:
                        pass

            invalidate_index_cache()
            dlg_rc = AssetMapDialog(self.game_root, self).exec()
            if (dlg_rc != QDialog.Accepted or not has_asset_map(self.game_root)) and backed_up and backup_dir.exists():
                for bp in backup_dir.iterdir():
                    if bp.is_file():
                        try:
                            shutil.copy2(bp, map_dir / bp.name)
                        except OSError:
                            pass
                invalidate_index_cache()
                self.status.showMessage("Asset Map rebuild cancelled — restored previous index")
            shutil.rmtree(backup_dir, ignore_errors=True)
            self._reload_indexes()

        def choose_root_folder(self):
            dlg = GameRootDialog(self.game_root, self)
            if dlg.exec() == QDialog.Accepted:
                self.game_root = dlg.selected_root
                self.files_root = cfg.resolve_files_root(self.game_root)
                error_reporting.record_breadcrumb(f"Selected workspace root ({cfg.detect_build_platform(self.game_root, self.files_root)})")
                has_blks = any(self.files_root.rglob("*.blk")) if self.files_root.exists() else False
                if not has_asset_map(self.game_root) and has_blks:
                    AssetMapDialog(self.game_root, self).exec()
                self._reload_indexes()
                if self.files_root.exists():
                    self.open_directory(self.files_root)

        def go_up(self):
            if self.current_mode == "bnk" and self.current_bnk_parent and self.current_bnk_parent.is_file():
                self.open_akpk(self.current_bnk_parent)
            elif self.current_mode in ("blk", "akpk", "bnk") and self.current_container:
                self.open_directory(self.current_container.parent)
            elif self.current_dir and self.current_dir.parent != self.current_dir:
                self.open_directory(self.current_dir.parent)

        def _on_path_entered(self):
            p = Path(self.path_bar.text().strip())
            if p.is_dir():
                self.open_directory(p)
            elif p.is_file():
                if p.suffix.lower() == ".blk":
                    self.open_blk(p)
                elif p.suffix.lower() == ".pck":
                    self.open_akpk(p)
                elif p.suffix.lower() == ".bnk":
                    self.open_bnk(p, str(p))

        def open_directory(self, path: Path):
            self.current_mode = "dir"
            self.current_dir = path
            self.current_container = None
            self.path_bar.setText(str(path))
            rows = []
            try:
                entries = sorted(path.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
            except OSError as exc:
                QMessageBox.warning(self, "Read Error", str(exc))
                return
            for p in entries[:5000]:
                if p.is_dir():
                    rows.append({"name": p.name, "type": "Folder", "size": -1, "details": str(p), "path": str(p), "is_dir": True})
                else:
                    magic, _ = detect_magic(p)
                    st = p.stat()
                    rows.append({"name": p.name, "type": magic, "size": st.st_size, "details": str(p), "path": str(p), "is_dir": False})
            self._set_rows(rows)
            self.status.showMessage(f"Folder: {path} ({len(rows)} items)")

        def _open_block_group(self, label: str, blk_names: list[str]):
            self.current_mode = "group"
            self.current_container = None
            self.path_bar.setText(label)
            blocks_dir = self.files_root / "Blocks"
            rows = []
            seen: set[str] = set()
            for bn in blk_names:
                p = cfg.resolve_blk_path(self.game_root, str(bn))
                disp_name = p.name if p is not None else os.path.basename(str(bn))
                key_n = str(p) if p is not None else disp_name
                if key_n in seen:
                    continue
                seen.add(key_n)
                if p is not None and p.exists():
                    magic, _ = detect_magic(p)
                    rows.append({"name": p.name, "type": magic, "size": p.stat().st_size, "details": str(p), "path": str(p), "is_dir": False})
                else:
                    cand = blocks_dir / os.path.basename(str(bn))
                    rows.append({"name": os.path.basename(str(bn)), "type": "Missing .blk", "size": -1, "details": str(cand), "path": str(cand), "is_dir": False})
            self._set_rows(rows)
            self.status.showMessage(f"{label} — {len(rows)} .blk files")

        def _set_rows(self, rows: list[dict]):
            self.all_rows = rows
            types = sorted({r["type"] for r in rows})
            self.type_filter.blockSignals(True)
            self.type_filter.clear()
            self.type_filter.addItem("All Types")
            self.type_filter.addItems(types)
            self.type_filter.blockSignals(False)
            self._apply_filter()

        def _apply_filter(self):
            q = self.search_box.text().strip().lower()
            tf = self.type_filter.currentText()
            filtered = [
                r for r in self.all_rows
                if (tf == "All Types" or r["type"] == tf)
                and (not q or q in r["name"].lower() or q in r["type"].lower() or q in r.get("details", "").lower())
            ]
            self.table.setSortingEnabled(False)
            self.table.setRowCount(len(filtered))
            for i, r in enumerate(filtered):
                it_name = QTableWidgetItem(r["name"])
                it_name.setData(Qt.UserRole, r)
                if r.get("is_dir"):
                    it_name.setForeground(QColor("#fbbf24"))
                elif r["type"].startswith("ZZZ BLK"):
                    it_name.setForeground(QColor("#60a5fa"))
                elif r["type"].startswith("Wwise"):
                    it_name.setForeground(QColor("#34d399"))
                it_type = QTableWidgetItem(r["type"])
                it_size = QTableWidgetItem(human_size(r["size"]))
                it_size.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                it_det = QTableWidgetItem(r.get("details", ""))
                self.table.setItem(i, 0, it_name)
                self.table.setItem(i, 1, it_type)
                self.table.setItem(i, 2, it_size)
                self.table.setItem(i, 3, it_det)
            self.table.setSortingEnabled(True)

        def _selected_row(self) -> dict | None:
            sel = self.table.selectedItems()
            if not sel:
                return None
            it = self.table.item(sel[0].row(), 0)
            return it.data(Qt.UserRole) if it else None

        def _on_table_selection(self):
            r = self._selected_row()
            if not r:
                self.btn_open_view.setEnabled(False)
                self.btn_export.setEnabled(False)
                self.btn_preview_tex.setVisible(False)
                self.btn_preview_tex.setEnabled(False)
                return
            p = Path(r["path"])
            self.btn_open_view.setEnabled(True)
            self.btn_export.setEnabled(self.current_mode in ("blk", "akpk", "bnk") or p.is_file())
            is_blk_tex = (
                self.current_mode == "blk"
                and r["type"] in ("Texture2D", "Sprite")
                and cfg.can_run_cli()
            )
            self.btn_preview_tex.setVisible(is_blk_tex)
            self.btn_preview_tex.setEnabled(is_blk_tex)

            if self.current_mode in ("dir", "group") and p.is_file():
                ext = p.suffix.lower()
                if ext in (".png", ".jpg", ".jpeg", ".bmp", ".webp"):
                    pix = QPixmap(str(p))
                    if not pix.isNull():
                        self.preview_info.setText(f"{p.name} — {pix.width()} x {pix.height()} px")
                        self.preview_img.setPixmap(pix.scaled(480, 480, Qt.KeepAspectRatio, Qt.SmoothTransformation))
                        self.tabs.setCurrentIndex(1)
                if ext in (".txt", ".json", ".md", ".xml", ".ini", ".cfg", ".log", ".py", ".sh", ".csv", ".yaml", ".yml"):
                    try:
                        self.props_view.setPlainText(p.read_text(encoding="utf-8", errors="replace")[:200_000])
                    except Exception as exc:
                        self.props_view.setPlainText(f"Failed to read file: {exc}")
                else:
                    magic, head = detect_magic(p)
                    info = [
                        f"File: {p.name}",
                        f"Path: {p}",
                        f"Size: {p.stat().st_size:,} bytes ({human_size(p.stat().st_size)})",
                        f"Detected Format: {magic}",
                        f"Magic Hex (16B): {' '.join(f'{b:02X}' for b in head[:16])}",
                    ]
                    if ext == ".pck" and head[:4] == b"AKPK":
                        ak = parse_akpk(p)
                        info.append(f"AKPK Version: {ak.get('version')}, Header Size: {ak.get('header_size')}")
                        info.append(f"Embedded Audio Entries: {len(ak.get('entries', []))}")
                    self.props_view.setPlainText("\n".join(info))
                self.hex_file = p
                self._load_hex_chunk(0)
            elif self.current_mode == "blk" and p.is_file():
                try:
                    self.props_view.setPlainText(p.read_text(encoding="utf-8", errors="replace")[:200_000])
                except Exception as exc:
                    self.props_view.setPlainText(f"Failed to read JSON: {exc}")
                self.hex_file = p
                self._load_hex_chunk(0)
            elif self.current_mode == "akpk":
                info = [
                    f"Entry: {r['name']}",
                    f"Type: {r['type']}",
                    f"ID: {r.get('id')}",
                    f"Offset in .pck: 0x{r['offset']:X} ({r['offset']:,})",
                    f"Size: {r['size']:,} bytes ({human_size(r['size'])})",
                    f"Language ID: {r.get('lang_id')}",
                ]
                if r["type"] == "Wwise BNK":
                    info.append("Hint: Double-click or click Open/View to inspect embedded DIDX/DATA WEM streams.")
                self.props_view.setPlainText("\n".join(info))
                if self.current_container and self.current_container.exists():
                    self.hex_file = self.current_container
                    self._load_hex_chunk(r["offset"])
            elif self.current_mode == "bnk":
                info = [
                    f"Embedded WEM: {r['name']}",
                    f"WEM ID: {r.get('id')}",
                    f"Offset in .bnk: 0x{r['offset']:X} ({r['offset']:,})",
                    f"Size: {r['size']:,} bytes ({human_size(r['size'])})",
                ]
                self.props_view.setPlainText("\n".join(info))
                if self.current_container and self.current_container.exists():
                    self.hex_file = self.current_container
                    self._load_hex_chunk(self.current_bnk_parent_offset + r["offset"])

        def open_selected_item(self):
            r = self._selected_row()
            if not r:
                return
            p = Path(r["path"])
            if r.get("is_dir"):
                self.open_directory(p)
            elif self.current_mode == "akpk" and r["type"] == "Wwise BNK" and self.current_container and self.current_container.is_file():
                with self.current_container.open("rb") as fh:
                    fh.seek(r["offset"])
                    raw_bnk = fh.read(r["size"])
                self.open_bnk(
                    raw_bnk,
                    f"{self.current_container} :: {r['name']}",
                    parent_pck=self.current_container,
                    parent_offset=r["offset"],
                )
            elif p.is_file() and p.suffix.lower() == ".blk" and self.current_mode in ("dir", "group"):
                self.open_blk(p)
            elif p.is_file() and p.suffix.lower() == ".pck" and self.current_mode == "dir":
                self.open_akpk(p)
            elif p.is_file() and p.suffix.lower() == ".bnk" and self.current_mode == "dir":
                self.open_bnk(p, str(p))
            elif self.current_mode == "blk" and r["type"] in ("Texture2D", "Sprite"):
                self.preview_selected_texture()
            elif p.is_file() and p.suffix.lower() in (".png", ".jpg", ".jpeg", ".bmp", ".webp"):
                self.tabs.setCurrentIndex(1)
            elif p.is_file() and p.suffix.lower() in (".txt", ".json", ".md", ".xml", ".ini", ".cfg", ".log", ".py", ".sh", ".csv", ".yaml", ".yml"):
                self.tabs.setCurrentIndex(0)
            else:
                self.tabs.setCurrentIndex(2)

        def _on_table_double_click(self, _item: QTableWidgetItem):
            self.open_selected_item()

        def _load_hex_chunk(self, offset: int):
            if not self.hex_file or not self.hex_file.is_file():
                return
            self.hex_offset = max(0, offset)
            self.hex_offset_edit.setText(f"0x{self.hex_offset:X}")
            try:
                with self.hex_file.open("rb") as fh:
                    fh.seek(self.hex_offset)
                    chunk = fh.read(4096)
                self.hex_view.setPlainText(format_hex_dump(chunk, self.hex_offset))
            except OSError as exc:
                self.hex_view.setPlainText(f"Hex read error: {exc}")

        def _jump_hex_offset(self):
            s = self.hex_offset_edit.text().strip()
            try:
                off = int(s, 16) if s.lower().startswith("0x") else int(s)
                self._load_hex_chunk(off)
            except ValueError:
                QMessageBox.warning(self, "Invalid Offset", f"Could not parse offset: {s}")

        def open_akpk(self, pck_path: Path):
            parsed = parse_akpk(pck_path)
            if parsed.get("error"):
                QMessageBox.warning(self, "AKPK Parse Error", parsed["error"])
                return
            self.current_mode = "akpk"
            self.current_container = pck_path
            self.current_bnk_bytes = None
            self.current_bnk_parent = None
            self.current_bnk_parent_offset = 0
            self.path_bar.setText(str(pck_path))
            rows = [{
                "name": e["name"],
                "type": e["type"],
                "size": e["size"],
                "details": f"offset=0x{e['offset']:X} lang={e['lang_id']}",
                "path": str(pck_path),
                "offset": e["offset"],
                "id": e["id"],
                "lang_id": e["lang_id"],
            } for e in parsed["entries"]]
            self._set_rows(rows)
            self.status.showMessage(f"AKPK: {pck_path.name} — {len(rows)} embedded audio entries")

        def open_bnk(self, bnk_source: Path | bytes, label: str, parent_pck: Path | None = None, parent_offset: int = 0):
            raw = bnk_source.read_bytes() if isinstance(bnk_source, Path) else bnk_source
            parsed = parse_bnk(raw)
            if parsed.get("error"):
                QMessageBox.warning(self, "BNK Parse Error", parsed["error"])
                return
            self.current_mode = "bnk"
            self.current_bnk_bytes = raw
            self.current_bnk_parent = parent_pck
            self.current_bnk_parent_offset = parent_offset
            self.current_container = parent_pck or (bnk_source if isinstance(bnk_source, Path) else None)
            self.path_bar.setText(label)
            rows = [{
                "name": e["name"],
                "type": e["type"],
                "size": e["size"],
                "details": f"bnk_id={parsed.get('bank_id')} chunks={','.join(parsed.get('chunks', []))} offset=0x{e['offset']:X}",
                "path": str(self.current_container or label),
                "offset": e["offset"],
                "id": e["id"],
            } for e in parsed["entries"]]
            self._set_rows(rows)
            self.status.showMessage(f"BNK SoundBank ({len(rows)} embedded WEM streams)")

        def load_selected_blk(self):
            r = self._selected_row()
            if r and Path(r["path"]).suffix.lower() == ".blk":
                self.open_blk(Path(r["path"]))

        def open_blk(self, blk_path: Path):
            self.progress.setRange(0, 0)
            self.progress.setVisible(True)
            self.status.showMessage(f"Loading {blk_path.name} via AnimeStudio.CLI...")
            w = BlkInspectWorker(blk_path)
            w.finished_ok.connect(self._on_blk_loaded)
            w.failed.connect(self._on_worker_error)
            self._track_worker(w)
            w.start()

        def _on_blk_loaded(self, blk_str: str, rows: list, _log: str):
            self.progress.setVisible(False)
            blk_path = Path(blk_str)
            self.current_mode = "blk"
            self.current_container = blk_path
            self.path_bar.setText(blk_str)
            for r in rows:
                r["details"] = f"{blk_path.name} :: {r['type']}"
            self._set_rows(rows)
            self.status.showMessage(f"Loaded {blk_path.name}: {len(rows)} assets")

        def preview_selected_texture(self):
            r = self._selected_row()
            if not r or not self.current_container:
                return
            self.progress.setRange(0, 0)
            self.progress.setVisible(True)
            self.status.showMessage(f"Decoding {r['name']}...")
            w = AssetConvertWorker(self.current_container, r["type"], r["name"])
            w.finished_ok.connect(self._on_tex_ready)
            w.failed.connect(self._on_worker_error)
            self._track_worker(w)
            w.start()

        def _on_tex_ready(self, img_path: str, _log: str):
            self.progress.setVisible(False)
            pix = QPixmap(img_path)
            if pix.isNull():
                self.preview_info.setText(f"Extracted {img_path}, but QPixmap could not decode it.")
                return
            self.preview_info.setText(f"{Path(img_path).name} — {pix.width()} x {pix.height()} px")
            self.preview_img.setPixmap(pix.scaled(460, 460, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            self.tabs.setCurrentIndex(1)
            self.status.showMessage(f"Previewed {Path(img_path).name}")

        def export_selected_item(self):
            r = self._selected_row()
            if not r:
                return
            out_dir = QFileDialog.getExistingDirectory(self, "Select Export Destination", str(cfg.FINAL_ROOT))
            if not out_dir:
                return
            dest_root = Path(out_dir)
            if self.current_mode == "akpk" and self.current_container:
                dest = dest_root / r["name"]
                with self.current_container.open("rb") as src:
                    src.seek(r["offset"])
                    dest.write_bytes(src.read(r["size"]))
                self.status.showMessage(f"Exported {dest}")
            elif self.current_mode == "bnk" and self.current_bnk_bytes is not None:
                dest = dest_root / r["name"]
                dest.write_bytes(self.current_bnk_bytes[r["offset"] : r["offset"] + r["size"]])
                self.status.showMessage(f"Extracted BNK WEM -> {dest}")
            elif self.current_mode == "blk" and self.current_container:
                shutil.copy2(r["path"], dest_root / Path(r["path"]).name)
                self.status.showMessage(f"Copied JSON to {dest_root}")
            else:
                p = Path(r["path"])
                if p.is_file():
                    shutil.copy2(p, dest_root / p.name)
                    self.status.showMessage(f"Copied {p.name} to {dest_root}")

        def open_batch_export_dialog(self):
            self._release_viewer_before_heavy_task("starting export")
            dlg = ExportDialog(self)
            dlg.exec()

        def closeEvent(self, event):
            self._closing_app = True
            cancel_active_exports()
            for w in list(self.workers):
                _retire_thread(w, wait_ms=2500)
            if hasattr(self, "viewer_widget"):
                self.viewer_widget.shutdown()
            super().closeEvent(event)

        def _on_worker_error(self, msg: str):
            self.progress.setVisible(False)
            self.status.showMessage("Error")
            rep = error_reporting.capture_error_report(
                title="Background worker failed",
                message=msg,
                context="worker",
                details=msg,
            )
            if cfg.is_auto_error_reporting_enabled() and not rep.get("deduplicated") and os.environ.get("QT_QPA_PLATFORM", "").lower() != "offscreen":
                self._present_error_report(rep)
            else:
                QMessageBox.warning(self, "BlkExplorer Error", msg)

    cfg.ensure_stdio_handles()
    cfg.configure_gpu_env()
    safe_gl = cfg.should_use_safe_opengl()
    from PySide6.QtGui import QSurfaceFormat
    if safe_gl:
        QApplication.setAttribute(Qt.AA_UseSoftwareOpenGL, True)
    fmt = QSurfaceFormat()
    fmt.setRenderableType(QSurfaceFormat.OpenGL)
    fmt.setProfile(QSurfaceFormat.CompatibilityProfile)
    fmt.setDepthBufferSize(24)
    fmt.setSamples(0 if safe_gl else 4)
    fmt.setSwapInterval(1)
    QSurfaceFormat.setDefaultFormat(fmt)
    if cfg.is_windows():
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("OpenZenless.App")
        except Exception:
            pass
    app = QApplication(sys.argv)
    app.setApplicationName("OpenZenless")
    app.setDesktopFileName("OpenZenless")
    if cfg.LOGO_ICON.is_file():
        app.setWindowIcon(QIcon(str(cfg.LOGO_ICON)))
    app.setStyleSheet(DARK_QSS)

    active_win: list[BlkExplorerWindow | None] = [None]
    app_closing = [False]
    err_sigs = _ErrorReportSignals(app)

    def _dispatch_error_report(rep: dict):
        if app_closing[0]:
            return
        w_ref = active_win[0]
        if w_ref is not None:
            w_ref._present_error_report(rep)
        elif os.environ.get("QT_QPA_PLATFORM", "").lower() != "offscreen":
            ErrorReportDialog(rep).exec()

    err_sigs.report_ready.connect(_dispatch_error_report, Qt.QueuedConnection)
    error_reporting.install_global_error_hooks(on_report=err_sigs.report_ready.emit, include_qt=True)

    should_index = True
    if not cfg.has_saved_game_root() or not cfg.is_valid_game_root(root_path):
        dlg = GameRootDialog(root_path)
        if dlg.exec() == QDialog.Accepted:
            root_path = dlg.selected_root
        else:
            should_index = False
    files_root = cfg.resolve_files_root(root_path)
    if should_index and not has_asset_map(root_path) and files_root.exists():
        has_containers = any(files_root.rglob("*.blk")) or any(files_root.rglob("*.pck"))
        if has_containers:
            AssetMapDialog(root_path).exec()
    win = BlkExplorerWindow(root_path)
    active_win[0] = win
    win.show()
    win.raise_()
    win.activateWindow()
    rc = app.exec()
    app_closing[0] = True
    win._closing_app = True
    for th in list(_detached_threads):
        if th.isRunning():
            th.wait(5000)
    sys.exit(rc)

