"""Cached ZZZ character portrait, weapon icon, and metadata provider backed by Enka Network CDN."""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.request
from pathlib import Path

from . import config as cfg

ENKA_AVATARS_URL = "https://raw.githubusercontent.com/EnkaNetwork/API-docs/master/store/zzz/avatars.json"
ENKA_WEAPONS_URL = "https://raw.githubusercontent.com/EnkaNetwork/API-docs/master/store/zzz/weapons.json"
ENKA_IMG_BASE = "https://enka.network"
CACHE_TTL_SECONDS = 7 * 24 * 3600

ELEMENT_LABELS: dict[str, str] = {
    "Elec": "Electric",
    "Physics": "Physical",
    "Fire": "Fire",
    "Ice": "Ice",
    "Ether": "Ether",
    "FireFrost": "Frost",
    "AuricEther": "Auric Ink",
    "Lumen": "Lumen",
    "Wind": "Wind",
    "ZhenZhenAssault": "Honed Edge",
}

ELEMENT_COLORS: dict[str, str] = {
    "Electric": "#38bdf8",
    "Physical": "#eab308",
    "Fire": "#f97316",
    "Ice": "#67e8f9",
    "Frost": "#60a5fa",
    "Ether": "#c084fc",
    "Auric Ink": "#a855f7",
    "Lumen": "#fde047",
    "Wind": "#34d399",
    "Honed Edge": "#fb7185",
}

RANK_MAP: dict[int, str] = {4: "S", 3: "A", 2: "B"}
RANK_COLORS: dict[str, str] = {"S": "#f59e0b", "A": "#a855f7", "B": "#38bdf8"}

_LOG = cfg.get_logger(__name__)


def _abs_enka_url(rel: str | None) -> str:
    s = str(rel or "").strip()
    if not s:
        return ""
    if s.startswith("http://") or s.startswith("https://"):
        return s
    return f"{ENKA_IMG_BASE}{s if s.startswith('/') else '/' + s}"


def _valid_hex_color(value: object, fallback: str) -> str:
    s = str(value or "").strip()
    if len(s) in (4, 7) and s.startswith("#"):
        return s
    return fallback


class PortraitCatalog:
    """In-memory index over cached Enka Network `avatars.json` and `weapons.json` documents."""

    def __init__(self, avatars_doc: dict | None = None, weapons_doc: dict | None = None):
        self._chars_by_name: dict[str, dict] = {}
        self._chars_by_stem: dict[str, dict] = {}
        self._char_stem_prefixes: list[tuple[str, dict]] = []
        self._weapons_by_code: dict[str, dict] = {}

        if isinstance(avatars_doc, dict):
            for raw in avatars_doc.values():
                if not isinstance(raw, dict):
                    continue
                name = str(raw.get("Name") or "").strip()
                if not name:
                    continue
                norm = self._normalize_char(raw)
                self._chars_by_name[name.lower()] = norm
                stem = name.rsplit("_", 1)[-1].lower()
                if stem:
                    self._chars_by_stem.setdefault(stem, norm)
            self._char_stem_prefixes = sorted(
                ((st, entry) for st, entry in self._chars_by_stem.items() if len(st) >= 4),
                key=lambda kv: -len(kv[0]),
            )

        if isinstance(weapons_doc, dict):
            for raw in weapons_doc.values():
                if not isinstance(raw, dict):
                    continue
                norm_w = self._normalize_weapon(raw)
                item_name = str(raw.get("ItemName") or "").strip()
                if item_name.startswith("Item_") and item_name.endswith("_Name"):
                    code = item_name[5:-5].lower()
                    if code:
                        self._weapons_by_code[code] = norm_w
                img_path = str(raw.get("ImagePath") or "").strip()
                if img_path:
                    stem = Path(img_path).stem.lower()
                    if stem:
                        self._weapons_by_code.setdefault(stem, norm_w)

    @property
    def is_empty(self) -> bool:
        return not (self._chars_by_name or self._weapons_by_code)

    @staticmethod
    def _normalize_char(raw: dict) -> dict:
        rarity_num = int(raw.get("Rarity") or 0)
        rank = RANK_MAP.get(rarity_num, "")
        rank_color = RANK_COLORS.get(rank, "#94a3b8")
        elems = [ELEMENT_LABELS.get(str(e), str(e)) for e in (raw.get("ElementTypes") or ()) if e]
        element = " / ".join(elems)
        element_color = ELEMENT_COLORS.get(elems[0], "#94a3b8") if elems else "#94a3b8"
        specialty = str(raw.get("ProfessionType") or "")
        colors = raw.get("Colors") if isinstance(raw.get("Colors"), dict) else {}
        accent = _valid_hex_color(colors.get("Mindscape") or colors.get("Accent"), rank_color)
        bp = raw.get("BaseProps") if isinstance(raw.get("BaseProps"), dict) else {}
        wid_raw = raw.get("WeaponId")
        weapon_id = int(wid_raw) if isinstance(wid_raw, (int, float)) else None
        return {
            "rank": rank,
            "rank_color": rank_color,
            "element": element,
            "element_color": element_color,
            "specialty": specialty,
            "accent": accent,
            "circle_url": _abs_enka_url(raw.get("CircleIcon")),
            "portrait_url": _abs_enka_url(raw.get("Image")),
            "weapon_id": weapon_id,
            "base_stats": {
                "hp": int(bp.get("11101") or 0),
                "atk": int(bp.get("12101") or 0),
                "def": int(bp.get("13101") or 0),
                "impact": int(bp.get("12201") or 0),
            },
        }

    @staticmethod
    def _normalize_weapon(raw: dict) -> dict:
        rarity_num = int(raw.get("Rarity") or 0)
        rank = RANK_MAP.get(rarity_num, "")
        rank_color = RANK_COLORS.get(rank, "#94a3b8")
        return {
            "rank": rank,
            "rank_color": rank_color,
            "specialty": str(raw.get("ProfessionType") or ""),
            "accent": rank_color,
            "icon_url": _abs_enka_url(raw.get("ImagePath")),
        }

    def lookup_character(self, char_key: str, member_ids: tuple[str, ...] = ()) -> dict | None:
        """Resolve Enka metadata/portrait URLs for a character key or any family alias."""
        for candidate in (char_key, *member_ids):
            c = str(candidate or "").strip()
            if not c:
                continue
            cl = c.lower()
            hit = self._chars_by_name.get(cl)
            if hit is not None:
                return hit
            stem = cl.rsplit("_", 1)[-1]
            hit = self._chars_by_stem.get(stem)
            if hit is not None:
                return hit
            for prefix, entry in self._char_stem_prefixes:
                if stem.startswith(prefix):
                    return entry
        return None

    def lookup_weapon(self, weapon_key: str) -> dict | None:
        """Resolve Enka W-Engine rank, specialty, and icon URL."""
        k = str(weapon_key or "").strip().lower()
        if not k:
            return None
        return self._weapons_by_code.get(k)


def _atomic_write_bytes(dest: Path, data: bytes):
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + f".tmp.{threading.get_ident()}")
    tmp.write_bytes(data)
    os.replace(tmp, dest)


def _http_get_bytes(url: str, timeout: float = 10.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": cfg.http_user_agent()})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


class PortraitStore:
    """Disk-cached non-blocking downloader for Enka ZZZ metadata & PNG portraits."""

    def __init__(self, cache_dir: Path | None = None):
        self.cache_dir = Path(cache_dir) if cache_dir is not None else (cfg.CACHE_DIR / "portraits")
        self.img_dir = self.cache_dir / "img"
        self.avatars_file = self.cache_dir / "avatars.json"
        self.weapons_file = self.cache_dir / "weapons.json"
        self._lock = threading.Lock()
        self._refreshing = False
        self._inflight_urls: set[str] = set()
        self._net_sem = threading.Semaphore(4)

    def _read_json(self, path: Path) -> dict | None:
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
            return data if isinstance(data, dict) else None
        except Exception as exc:
            _LOG.debug("Failed reading portrait cache %s: %s", path, exc)
            return None

    def load_cached_catalog(self) -> PortraitCatalog:
        return PortraitCatalog(
            avatars_doc=self._read_json(self.avatars_file),
            weapons_doc=self._read_json(self.weapons_file),
        )

    def _needs_refresh(self) -> bool:
        now = time.time()
        for p in (self.avatars_file, self.weapons_file):
            if not p.is_file():
                return True
            try:
                if (now - p.stat().st_mtime) > CACHE_TTL_SECONDS:
                    return True
            except OSError:
                return True
        return False

    def refresh_catalog_async(self, on_ready=None, force: bool = False):
        """Fetch/refresh Enka `avatars.json` & `weapons.json` on a daemon thread."""
        if not force and not self._needs_refresh():
            return
        with self._lock:
            if self._refreshing:
                return
            self._refreshing = True

        def _worker():
            try:
                av_doc = self._read_json(self.avatars_file)
                wp_doc = self._read_json(self.weapons_file)
                changed = False
                for url, target in ((ENKA_AVATARS_URL, self.avatars_file), (ENKA_WEAPONS_URL, self.weapons_file)):
                    try:
                        raw = _http_get_bytes(url, timeout=10.0)
                        parsed = json.loads(raw.decode("utf-8"))
                        if isinstance(parsed, dict) and parsed:
                            _atomic_write_bytes(target, raw)
                            if target == self.avatars_file:
                                av_doc = parsed
                            else:
                                wp_doc = parsed
                            changed = True
                    except Exception as exc:
                        _LOG.debug("Enka catalog fetch skipped for %s: %s", url, exc)
                if changed and callable(on_ready):
                    on_ready(PortraitCatalog(av_doc, wp_doc))
            finally:
                with self._lock:
                    self._refreshing = False

        threading.Thread(target=_worker, daemon=True, name="oz-portrait-catalog").start()

    def get_cached_image_path(self, url: str) -> Path | None:
        s = str(url or "").strip()
        if not s:
            return None
        fname = Path(s.split("?", 1)[0]).name
        if not fname:
            return None
        p = self.img_dir / fname
        try:
            if p.is_file() and p.stat().st_size > 0:
                return p
        except OSError:
            pass
        return None

    def fetch_image_async(self, url: str, on_ready=None):
        """Fetch an Enka portrait PNG to local disk cache on a bounded daemon thread."""
        s = str(url or "").strip()
        if not s:
            return
        cached = self.get_cached_image_path(s)
        if cached is not None:
            if callable(on_ready):
                on_ready(s, str(cached))
            return
        fname = Path(s.split("?", 1)[0]).name
        if not fname:
            return
        dest = self.img_dir / fname
        with self._lock:
            if s in self._inflight_urls:
                return
            self._inflight_urls.add(s)

        def _worker():
            try:
                with self._net_sem:
                    cached_now = self.get_cached_image_path(s)
                    if cached_now is not None:
                        if callable(on_ready):
                            on_ready(s, str(cached_now))
                        return
                    raw = _http_get_bytes(s, timeout=12.0)
                    if len(raw) > 64:
                        _atomic_write_bytes(dest, raw)
                        if callable(on_ready):
                            on_ready(s, str(dest))
            except Exception as exc:
                _LOG.debug("Portrait image fetch failed for %s: %s", s, exc)
            finally:
                with self._lock:
                    self._inflight_urls.discard(s)

        threading.Thread(target=_worker, daemon=True, name="oz-portrait-img").start()


_DEFAULT_STORE: PortraitStore | None = None


def get_portrait_store() -> PortraitStore:
    global _DEFAULT_STORE
    if _DEFAULT_STORE is None:
        _DEFAULT_STORE = PortraitStore()
    return _DEFAULT_STORE
