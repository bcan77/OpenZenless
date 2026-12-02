"""Automatic crash/error capture, PII-redacted diagnostics, and one-click GitHub Issue reporting."""
from __future__ import annotations

from collections import deque
import datetime
import getpass
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import sys
import threading
import time
import traceback
import urllib.parse

from . import config as cfg

MAX_SAVED_REPORTS = 30
DEDUPE_WINDOW_SECONDS = 10.0
MAX_GITHUB_URL_LEN = 6500

_BREADCRUMBS: deque[str] = deque(maxlen=80)
_BC_LOCK = threading.Lock()
_STATE_LOCK = threading.Lock()
_RECENT_FINGERPRINTS: dict[str, float] = {}
_HOOK_ACTIVE = threading.local()

_ORIG_SYS_EXCEPTHOOK = sys.excepthook
_ORIG_THREAD_EXCEPTHOOK = getattr(threading, "excepthook", None)
_QT_NOISE_SUBSTRINGS = (
    "propagateSizeHints",
    "QOpenGLWidget is not supported",
    "Wayland",
    "QXcbConnection",
    "setGeometry",
)


def _active_username() -> str:
    for env_key in ("USER", "USERNAME"):
        val = os.environ.get(env_key, "").strip()
        if len(val) >= 3:
            return val
    try:
        user = getpass.getuser().strip()
        if len(user) >= 3:
            return user
    except Exception:
        pass
    return ""


def sanitize_text(text: object) -> str:
    """Scrub local home directories and usernames from crash logs and tracebacks."""
    s = str(text or "")
    if not s:
        return ""
    try:
        home_raw = str(Path.home())
    except Exception:
        home_raw = ""
    if home_raw:
        home_posix = home_raw.replace("\\", "/")
        home_win = home_raw.replace("/", "\\")
        for variant in dict.fromkeys((home_raw, home_posix, home_win)):
            if len(variant) > 1:
                s = s.replace(variant, "<HOME>")
    user = _active_username()
    if user:
        esc_u = re.escape(user)
        s = re.sub(rf"(/home/|/Users/){esc_u}(?=[/\\:\s]|$)", r"\1<USER>", s)
        s = re.sub(rf"([A-Za-z]:[\\/]+Users[\\/]+){esc_u}(?=[/\\:\s]|$)", r"\1<USER>", s, flags=re.IGNORECASE)
    return s


def record_breadcrumb(message: str) -> None:
    """Append a timestamped redacted breadcrumb to the recent-action ring buffer."""
    cleaned = sanitize_text(message).strip()
    if not cleaned:
        return
    stamp = datetime.datetime.now().strftime("%H:%M:%S")
    with _BC_LOCK:
        _BREADCRUMBS.append(f"[{stamp}] {cleaned[:240]}")


def get_breadcrumbs(limit: int = 25) -> list[str]:
    """Return the most recent sanitized breadcrumbs."""
    with _BC_LOCK:
        items = list(_BREADCRUMBS)
    return items[-max(1, int(limit)):]


def _game_root_kind(game_root: Path | None) -> str:
    if not game_root:
        return "unset"
    try:
        if not game_root.exists():
            return "missing"
        if cfg.is_cdn_workspace_root(game_root):
            return "on_demand_cdn"
        files_root = cfg.resolve_files_root(game_root)
        return f"local ({cfg.detect_build_platform(game_root, files_root)})"
    except Exception:
        return "unknown"


def collect_diagnostics() -> dict[str, str]:
    """Collect lightweight, non-blocking runtime diagnostics safe to run inside a crash handler."""
    from . import __version__

    qt_ver = "unavailable"
    py_qt = sys.modules.get("PySide6.QtCore")
    if py_qt is not None:
        qt_ver = str(getattr(py_qt, "__version__", "") or getattr(py_qt, "qVersion", lambda: "loaded")())
    tools_ok = {
        "cli": cfg.CLI_EXE.is_file(),
        "vgmstream": cfg.VGMSTREAM_CLI.is_file(),
        "blender": shutil.which("blender") is not None,
    }
    return {
        "app_version": f"v{__version__}",
        "python": platform.python_version(),
        "platform": f"{platform.system()} {platform.release()}".strip(),
        "arch": platform.machine() or "unknown",
        "qt_version": qt_ver,
        "safe_gl": "yes" if cfg.should_use_safe_opengl() else "no",
        "game_root_kind": _game_root_kind(cfg.GAME_ROOT),
        "tools_ok": ", ".join(f"{k}={'ok' if v else 'missing'}" for k, v in tools_ok.items()),
    }


def _compute_fingerprint(context: str, title: str, tb_text: str) -> str:
    tb_tail = "\n".join(line.strip() for line in tb_text.splitlines()[-4:] if line.strip())
    seed = f"{context}|{title}|{tb_tail or ''}"
    return hashlib.sha256(seed.encode("utf-8", errors="ignore")).hexdigest()[:10]


def format_report_markdown(report: dict) -> str:
    """Render a crash/error report dictionary into sanitized GitHub-flavored Markdown."""
    diag = report.get("diagnostics") or {}
    lines = [
        f"## {report.get('title') or 'Unexpected Error'}",
        "",
        f"**Context:** `{report.get('context') or 'runtime'}`  ",
        f"**Report ID:** `{report.get('id') or 'unknown'}`  ",
        f"**Timestamp (UTC):** `{report.get('timestamp') or ''}`",
        "",
    ]
    msg = str(report.get("message") or "").strip()
    if msg:
        lines.extend(["### Summary", "", "```text", msg, "```", ""])

    lines.extend([
        "### Environment",
        "",
        "| Field | Value |",
        "|---|---|",
        f"| Version | `{diag.get('app_version', '?')}` |",
        f"| Platform | `{diag.get('platform', '?')} ({diag.get('arch', '?')})` |",
        f"| Python / Qt | `{diag.get('python', '?')}` / `{diag.get('qt_version', '?')}` |",
        f"| Safe OpenGL | `{diag.get('safe_gl', '?')}` |",
        f"| Game Source | `{diag.get('game_root_kind', '?')}` |",
        f"| Tools | `{diag.get('tools_ok', '?')}` |",
        "",
    ])

    tb = str(report.get("traceback") or "").strip()
    if tb:
        lines.extend(["### Traceback / Details", "", "```text", tb, "```", ""])

    crumbs = list(report.get("breadcrumbs") or ())
    if crumbs:
        lines.extend(["### Recent Actions", "", "```text", *crumbs, "```", ""])
    return "\n".join(lines).strip() + "\n"


def build_github_issue_url(report: dict) -> str:
    """Build a pre-filled GitHub Issue URL safely clamped below URL length limits."""
    raw_title = str(report.get("title") or "Unexpected Error").strip().replace("\n", " ")
    issue_title = f"[Bug] {raw_title}"[:120]
    body = str(report.get("markdown") or format_report_markdown(report))

    def _encode(b_text: str) -> str:
        qs = urllib.parse.urlencode({"title": issue_title, "labels": "bug,auto-report", "body": b_text})
        return f"{cfg.GITHUB_ISSUES_URL}?{qs}"

    url = _encode(body)
    if len(url) <= MAX_GITHUB_URL_LEN:
        return url

    note = "\n\n_(Truncated to fit URL length — full redacted report copied to clipboard / saved locally.)_\n"
    lo, hi = 200, len(body)
    best = _encode(body[:lo] + note)
    while lo <= hi:
        mid = (lo + hi) // 2
        cand = _encode(body[:mid].rstrip() + note)
        if len(cand) <= MAX_GITHUB_URL_LEN:
            best = cand
            lo = mid + 1
        else:
            hi = mid - 1
    return best


def _atomic_write_text(dest: Path, text: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f"{dest.name}.tmp.{threading.get_ident()}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, dest)


def _prune_old_reports(out_dir: Path, max_reports: int = MAX_SAVED_REPORTS) -> None:
    try:
        stems: dict[str, list[Path]] = {}
        for p in out_dir.iterdir():
            if p.is_file() and p.name.startswith("report_") and p.suffix.lower() in (".json", ".md"):
                stems.setdefault(p.stem, []).append(p)
        ordered = sorted(
            stems.values(),
            key=lambda paths: max((p.stat().st_mtime for p in paths), default=0.0),
            reverse=True,
        )
        for grp in ordered[max(1, int(max_reports)):]:
            for old in grp:
                old.unlink(missing_ok=True)
    except OSError:
        pass


def capture_error_report(
    *,
    exc_info=None,
    title: str = "",
    message: str = "",
    context: str = "runtime",
    details: str = "",
    save: bool = True,
    reports_dir: Path | None = None,
) -> dict:
    """Capture, redact, deduplicate, and optionally persist a structured crash/error report."""
    tb_raw = ""
    exc_title = ""
    exc_msg = ""
    if exc_info is not None:
        if isinstance(exc_info, BaseException):
            exc_info = (type(exc_info), exc_info, exc_info.__traceback__)
        if isinstance(exc_info, tuple) and len(exc_info) == 3 and exc_info[1] is not None:
            exc_cls, exc_val, _ = exc_info
            exc_title = f"{exc_cls.__name__}: {exc_val}"
            exc_msg = str(exc_val)
            tb_raw = "".join(traceback.format_exception(*exc_info))

    clean_title = sanitize_text(title or exc_title or "Unexpected Error").splitlines()[0][:160]
    clean_msg = sanitize_text(message or exc_msg or clean_title)
    clean_tb = sanitize_text(details or tb_raw)
    fp = _compute_fingerprint(context, clean_title, clean_tb or clean_msg)

    now_mono = time.monotonic()
    deduplicated = False
    with _STATE_LOCK:
        prev = _RECENT_FINGERPRINTS.get(fp)
        if prev is not None and (now_mono - prev) < DEDUPE_WINDOW_SECONDS:
            deduplicated = True
        else:
            _RECENT_FINGERPRINTS[fp] = now_mono

    now_utc = datetime.datetime.now(datetime.timezone.utc)
    stamp = now_utc.strftime("%Y%m%d_%H%M%SZ")
    report_id = f"{stamp}_{fp}"

    report: dict = {
        "id": report_id,
        "timestamp": now_utc.strftime("%Y-%m-%d %H:%M:%S UTC"),
        "fingerprint": fp,
        "context": str(context or "runtime"),
        "title": clean_title,
        "message": clean_msg,
        "traceback": clean_tb,
        "diagnostics": collect_diagnostics(),
        "breadcrumbs": get_breadcrumbs(),
        "deduplicated": deduplicated,
        "md_path": "",
        "json_path": "",
    }
    report["markdown"] = format_report_markdown(report)
    report["github_url"] = build_github_issue_url(report)

    if save and not deduplicated:
        out_dir = Path(reports_dir) if reports_dir is not None else cfg.CRASH_REPORTS_DIR
        md_path = out_dir / f"report_{report_id}.md"
        json_path = out_dir / f"report_{report_id}.json"
        report["md_path"] = str(md_path)
        report["json_path"] = str(json_path)
        try:
            _atomic_write_text(md_path, report["markdown"])
            _atomic_write_text(json_path, json.dumps(report, indent=2))
            _prune_old_reports(out_dir)
        except OSError:
            pass
    return report


def list_crash_reports(limit: int = 20, reports_dir: Path | None = None) -> list[dict]:
    """Return newest saved crash report records from ``reports_dir``."""
    out_dir = Path(reports_dir) if reports_dir is not None else cfg.CRASH_REPORTS_DIR
    if not out_dir.is_dir():
        return []
    reports: list[dict] = []
    json_files = sorted(out_dir.glob("report_*.json"), key=lambda p: p.name, reverse=True)
    for jp in json_files[:max(1, int(limit))]:
        try:
            doc = json.loads(jp.read_text(encoding="utf-8", errors="ignore"))
            if isinstance(doc, dict):
                doc.setdefault("json_path", str(jp))
                reports.append(doc)
        except Exception:
            continue
    return reports


def clear_crash_reports(reports_dir: Path | None = None) -> int:
    """Delete saved crash report `.json`/`.md` files and return the count removed."""
    out_dir = Path(reports_dir) if reports_dir is not None else cfg.CRASH_REPORTS_DIR
    if not out_dir.is_dir():
        return 0
    removed = 0
    for fp in list(out_dir.glob("report_*")):
        if fp.is_file() and fp.suffix.lower() in (".json", ".md"):
            try:
                fp.unlink()
                removed += 1
            except OSError:
                pass
    return removed


def install_global_error_hooks(on_report=None, include_qt: bool = False) -> None:
    """Install thread-safe uncaught Python, worker-thread, and optional Qt fatal error hooks."""

    def _emit_report(rep: dict) -> None:
        if callable(on_report) and not rep.get("deduplicated") and cfg.is_auto_error_reporting_enabled():
            try:
                on_report(rep)
            except Exception:
                pass

    def _sys_hook(exc_type, exc_val, exc_tb):
        if issubclass(exc_type, (KeyboardInterrupt, SystemExit)):
            _ORIG_SYS_EXCEPTHOOK(exc_type, exc_val, exc_tb)
            return
        if getattr(_HOOK_ACTIVE, "busy", False):
            _ORIG_SYS_EXCEPTHOOK(exc_type, exc_val, exc_tb)
            return
        _HOOK_ACTIVE.busy = True
        try:
            rep = capture_error_report(exc_info=(exc_type, exc_val, exc_tb), context="unhandled")
            _emit_report(rep)
        finally:
            _HOOK_ACTIVE.busy = False
        _ORIG_SYS_EXCEPTHOOK(exc_type, exc_val, exc_tb)

    sys.excepthook = _sys_hook

    if hasattr(threading, "excepthook"):
        def _thread_hook(args):
            if issubclass(args.exc_type, (KeyboardInterrupt, SystemExit)):
                if _ORIG_THREAD_EXCEPTHOOK is not None:
                    _ORIG_THREAD_EXCEPTHOOK(args)
                return
            if getattr(_HOOK_ACTIVE, "busy", False):
                if _ORIG_THREAD_EXCEPTHOOK is not None:
                    _ORIG_THREAD_EXCEPTHOOK(args)
                return
            _HOOK_ACTIVE.busy = True
            try:
                tname = getattr(getattr(args, "thread", None), "name", "thread")
                rep = capture_error_report(
                    exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
                    context=f"thread:{tname}",
                )
                _emit_report(rep)
            finally:
                _HOOK_ACTIVE.busy = False
            if _ORIG_THREAD_EXCEPTHOOK is not None:
                _ORIG_THREAD_EXCEPTHOOK(args)

        threading.excepthook = _thread_hook

    if include_qt:
        try:
            from PySide6.QtCore import QtMsgType, qInstallMessageHandler

            def _qt_msg_handler(msg_type, _ctx, msg):
                if msg_type == QtMsgType.QtFatalMsg or (
                    msg_type == QtMsgType.QtCriticalMsg
                    and not any(tok in msg for tok in _QT_NOISE_SUBSTRINGS)
                ):
                    if getattr(_HOOK_ACTIVE, "busy", False):
                        return
                    _HOOK_ACTIVE.busy = True
                    try:
                        kind = "qt_fatal" if msg_type == QtMsgType.QtFatalMsg else "qt_critical"
                        rep = capture_error_report(
                            title=f"Qt {kind.replace('_', ' ').title()}",
                            message=msg,
                            context=kind,
                            details=msg,
                        )
                        _emit_report(rep)
                    finally:
                        _HOOK_ACTIVE.busy = False

            qInstallMessageHandler(_qt_msg_handler)
        except Exception:
            pass
