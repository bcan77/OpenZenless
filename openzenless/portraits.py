"""Cached ZZZ character portrait, weapon icon, and metadata provider backed by Enka Network CDN and local game icons."""
from __future__ import annotations

from collections.abc import Sequence
import json
import os
import re
import shutil
import subprocess
import tempfile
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
    "GenesisFlare": "Genesis Flare",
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
    "Genesis Flare": "#f97316",
}

RANK_MAP: dict[int, str] = {4: "S", 3: "A", 2: "B"}
RANK_COLORS: dict[str, str] = {"S": "#f59e0b", "A": "#a855f7", "B": "#38bdf8"}

_SUNBRINGER_LOCAL_META: dict[str, str] = {
    "rank": "S",
    "rank_color": "#f59e0b",
    "element": "Genesis Flare",
    "element_color": "#f97316",
    "specialty": "Armorer",
    "accent": "#f97316",
}

LOCAL_CHARACTER_ICONS: dict[str, dict[str, str]] = {
    "belle": {
        "icon": "IconRoleGeneralBell",
        "cdn_url": f"{ENKA_IMG_BASE}/ui/zzz/IconRoleGeneralBell.png",
        "accent": "#38bdf8",
        "specialty": "Proxy",
    },
    "wise": {
        "icon": "IconRoleGeneralWise",
        "cdn_url": f"{ENKA_IMG_BASE}/ui/zzz/IconRoleGeneralWise.png",
        "accent": "#38bdf8",
        "specialty": "Proxy",
    },
    "sunbringer": {
        "icon": "IconRoleCircle1601",
        "cdn_url": f"{ENKA_IMG_BASE}/ui/zzz/IconRoleCircle1601.png",
        **_SUNBRINGER_LOCAL_META,
    },
    "sunbringermoonlit": {
        "icon": "IconRoleCircle1601_01",
        "cdn_url": f"{ENKA_IMG_BASE}/ui/zzz/IconRoleCircle1601_01.png",
        **_SUNBRINGER_LOCAL_META,
    },
    "lindverne": {
        "icon": "IconRoleCircle1602",
        "cdn_fallback": f"{ENKA_IMG_BASE}/ui/zzz/IconInterKnotRole1602.png",
        **_SUNBRINGER_LOCAL_META,
    },
    "lindvernemoonlit": {
        "icon": "IconRoleCircle1602_01",
        "cdn_fallback": f"{ENKA_IMG_BASE}/ui/zzz/IconInterKnotRole1602.png",
        **_SUNBRINGER_LOCAL_META,
    },
    "campuslead": {
        "icon": "IconRoleCircle1603",
        "cdn_fallback": f"{ENKA_IMG_BASE}/ui/zzz/IconInterKnotRole1603.png",
        **_SUNBRINGER_LOCAL_META,
    },
    "campusleadmoonlit": {
        "icon": "IconRoleCircle1603_01",
        "cdn_fallback": f"{ENKA_IMG_BASE}/ui/zzz/IconInterKnotRole1603.png",
        **_SUNBRINGER_LOCAL_META,
    },
    "kafka": {
        "icon": "IconRoleCircle1651",
        "cdn_url": f"{ENKA_IMG_BASE}/ui/zzz/IconRoleCircle1651.png",
        "rank": "S",
        "rank_color": "#f59e0b",
        "accent": "#c084fc",
    },
    "robin": {
        "icon": "IconRoleCircle1661",
        "cdn_url": f"{ENKA_IMG_BASE}/ui/zzz/IconRoleCircle1661.png",
        "rank": "S",
        "rank_color": "#f59e0b",
        "accent": "#60a5fa",
    },
    "robincosmic": {
        "icon": "IconRoleCircle1661_01",
        "cdn_url": f"{ENKA_IMG_BASE}/ui/zzz/IconRoleCircle1661_01.png",
        "rank": "S",
        "rank_color": "#f59e0b",
        "accent": "#60a5fa",
    },
    "misty": {
        "bundled": "misty_storyteller.png",
        "accent": "#38bdf8",
        "specialty": "Upcoming",
    },
}

LOCAL_WEAPON_ICONS: dict[str, dict[str, str]] = {
    "weapon_s_1601": {"icon": "Weapon_S_1601", "rank": "S", "rank_color": "#f59e0b", "accent": "#f59e0b"},
    "weapon_s_1651": {"icon": "Weapon_S_1651", "rank": "S", "rank_color": "#f59e0b", "accent": "#f59e0b"},
    "weapon_s_1661": {"icon": "Weapon_S_1661", "rank": "S", "rank_color": "#f59e0b", "accent": "#f59e0b"},
}

_AVATAR_STEM_RE = re.compile(r"^avatar_(?:male|female)_size\d+_(.+)$", re.I)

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

    @staticmethod
    def _extract_char_stem(char_key: str) -> str:
        c = str(char_key or "").strip().lower()
        m = _AVATAR_STEM_RE.match(c)
        raw = m.group(1) if m else c.rsplit("_", 1)[-1]
        for sfx in ("_weapon", "_cockpit", "_floater", "_mecha", "_vehicle", "_sr"):
            if raw.endswith(sfx):
                raw = raw[: -len(sfx)]
                break
        return raw.replace("_", "")

    @classmethod
    def _candidate_stems(cls, char_key: str) -> list[str]:
        c = str(char_key or "").strip().lower()
        if not c:
            return []
        out: list[str] = []
        m = _AVATAR_STEM_RE.match(c)
        if m:
            tail = m.group(1)
            for cand in (tail.replace("_", ""), tail.split("_", 1)[0]):
                if cand and cand not in out:
                    out.append(cand)
        last = c.rsplit("_", 1)[-1]
        if last and last not in out:
            out.append(last)
        return out

    @staticmethod
    def _local_char_entry(stem: str) -> dict | None:
        raw = LOCAL_CHARACTER_ICONS.get(stem)
        if raw is None:
            return None
        if raw.get("bundled"):
            url = f"bundled://{raw['bundled']}"
        elif raw.get("cdn_url"):
            url = raw["cdn_url"]
        elif raw.get("icon"):
            url = f"local://{raw['icon']}.png"
        else:
            url = ""
        return {
            "rank": raw.get("rank", ""),
            "rank_color": raw.get("rank_color", "#94a3b8"),
            "element": raw.get("element", ""),
            "element_color": raw.get("element_color", "#94a3b8"),
            "specialty": raw.get("specialty", ""),
            "accent": raw.get("accent", "#94a3b8"),
            "circle_url": url,
            "portrait_url": url,
            "weapon_id": None,
            "base_stats": {},
        }

    @staticmethod
    def _local_weapon_entry(weapon_key: str) -> dict | None:
        raw = LOCAL_WEAPON_ICONS.get(weapon_key.lower())
        if raw is None:
            return None
        return {
            "rank": raw.get("rank", ""),
            "rank_color": raw.get("rank_color", "#94a3b8"),
            "specialty": "",
            "accent": raw.get("accent", "#f59e0b"),
            "icon_url": f"local://{raw['icon']}.png",
        }

    def lookup_character(self, char_key: str, member_ids: tuple[str, ...] = ()) -> dict | None:
        """Resolve Enka metadata/portrait URLs (or local in-game icons) for a character key or family."""
        key_s = str(char_key or "").strip()
        key_stem = self._extract_char_stem(key_s) if key_s else ""
        local_exact = self._local_char_entry(key_stem) if key_stem else None

        # Exact Enka match on primary key first; preserve distinct local persona/skin icon if present.
        if key_s:
            enka_exact = self._chars_by_name.get(key_s.lower()) or self._chars_by_stem.get(key_s.rsplit("_", 1)[-1].lower())
            if enka_exact is not None:
                if local_exact is not None and (key_stem.endswith("moonlit") or key_stem in ("lindverne", "campuslead", "robincosmic")):
                    return {
                        **enka_exact,
                        "circle_url": local_exact["circle_url"],
                        "portrait_url": local_exact["portrait_url"],
                    }
                return enka_exact
        if local_exact is not None:
            return local_exact

        for candidate in (char_key, *member_ids):
            c = str(candidate or "").strip()
            if not c:
                continue
            cl = c.lower()
            hit = self._chars_by_name.get(cl)
            if hit is not None:
                return hit
            stems = self._candidate_stems(c)
            for stem in stems:
                hit = self._chars_by_stem.get(stem)
                if hit is not None:
                    return hit
            for stem in stems:
                for prefix, entry in self._char_stem_prefixes:
                    if stem.startswith(prefix):
                        return entry

        # Local icon fallback (exact stem, then longest known local stem prefix across key/family)
        local_prefixes = sorted(LOCAL_CHARACTER_ICONS.keys(), key=len, reverse=True)
        for candidate in (char_key, *member_ids):
            c = str(candidate or "").strip()
            if not c:
                continue
            st = self._extract_char_stem(c)
            hit = self._local_char_entry(st)
            if hit is not None:
                return hit
            for lp in local_prefixes:
                if st.startswith(lp):
                    return self._local_char_entry(lp)
        return None

    def lookup_weapon(self, weapon_key: str) -> dict | None:
        """Resolve Enka or local in-game W-Engine rank, specialty, and icon URL."""
        k = str(weapon_key or "").strip().lower()
        if not k:
            return None
        return self._weapons_by_code.get(k) or self._local_weapon_entry(k)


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
    """Disk-cached non-blocking downloader for Enka ZZZ metadata & PNG portraits (+ local game icons)."""

    def __init__(self, cache_dir: Path | None = None):
        self.cache_dir = Path(cache_dir) if cache_dir is not None else (cfg.CACHE_DIR / "portraits")
        self.img_dir = self.cache_dir / "img"
        self.local_dir = self.cache_dir / "local"
        self.avatars_file = self.cache_dir / "avatars.json"
        self.weapons_file = self.cache_dir / "weapons.json"
        self._lock = threading.Lock()
        self._local_lock = threading.Lock()
        self._refreshing = False
        self._local_extracting = False
        self._local_attempted_key: tuple[str, str] | None = None
        self._inflight_urls: set[str] = set()
        self._net_sem = threading.Semaphore(4)
        self._game_root: Path | None = None

    def set_game_root(self, game_root: Path | None):
        """Point local portrait extractor at ``game_root`` and allow fresh extraction on root switches."""
        new_root = Path(game_root) if game_root is not None else None
        if new_root != self._game_root:
            self._game_root = new_root
            self._local_attempted_key = None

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

    @staticmethod
    def _existing_nonempty(path: Path) -> Path | None:
        try:
            if path.is_file() and path.stat().st_size > 0:
                return path
        except OSError:
            pass
        return None

    def get_cached_image_path(self, url: str) -> Path | None:
        s = str(url or "").strip()
        if not s:
            return None
        if s.startswith("bundled://"):
            fname = Path(s.removeprefix("bundled://")).name
            return self._existing_nonempty(cfg.ASSETS_DIR / "portraits" / fname) if fname else None
        if s.startswith("local://"):
            fname = Path(s.removeprefix("local://")).name
            return self._existing_nonempty(self.local_dir / fname) if fname else None
        fname = Path(s.split("?", 1)[0]).name
        if not fname:
            return None
        for candidate_dir in (self.img_dir, self.local_dir):
            hit = self._existing_nonempty(candidate_dir / fname)
            if hit is not None:
                return hit
        return None

    @staticmethod
    def _cdn_fallback_for_icon(fname: str) -> str:
        stem = Path(fname).stem
        for d in (*LOCAL_CHARACTER_ICONS.values(), *LOCAL_WEAPON_ICONS.values()):
            if d.get("icon") == stem:
                return d.get("cdn_fallback") or d.get("cdn_url") or ""
        return ""

    @staticmethod
    def _has_local_icon_stem(stem: str) -> bool:
        return any(
            d.get("icon") == stem
            for d in (*LOCAL_CHARACTER_ICONS.values(), *LOCAL_WEAPON_ICONS.values())
        )

    def extract_local_icons(
        self,
        game_root: Path | None = None,
        icon_names: Sequence[str] | None = None,
    ) -> dict[str, Path]:
        """Extract missing local portrait/weapon Texture2D PNGs from indexed ``.blk`` containers."""
        root = Path(game_root) if game_root is not None else (self._game_root or cfg.GAME_ROOT)
        targets = set(icon_names) if icon_names is not None else {
            *(d["icon"] for d in LOCAL_CHARACTER_ICONS.values() if d.get("icon")),
            *(d["icon"] for d in LOCAL_WEAPON_ICONS.values() if d.get("icon")),
        }
        missing = {nm for nm in targets if not (self.local_dir / f"{nm}.png").is_file()}
        extracted: dict[str, Path] = {}
        if not missing or not root or not cfg.can_run_cli():
            return extracted

        records_file = cfg.CACHE_DIR / "asset_map" / "oz_index_records.jsonl"
        if not records_file.is_file():
            return extracted

        blk_to_icons: dict[Path, set[str]] = {}
        try:
            with records_file.open("r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    if '"Texture2D"' not in line:
                        continue
                    if not any(nm in line for nm in missing):
                        continue
                    try:
                        obj = json.loads(line)
                    except Exception:
                        continue
                    if obj.get("type") != "Texture2D":
                        continue
                    nm = str(obj.get("name") or "")
                    if nm not in missing:
                        continue
                    blk_path = cfg.resolve_blk_path(root, str(obj.get("blk") or ""))
                    if blk_path is not None and blk_path.is_file():
                        blk_to_icons.setdefault(blk_path, set()).add(nm)
        except OSError as exc:
            _LOG.debug("Failed scanning %s for local portrait icons: %s", records_file, exc)
            return extracted

        if not blk_to_icons:
            return extracted

        self.local_dir.mkdir(parents=True, exist_ok=True)
        tmp_dir = Path(tempfile.mkdtemp(prefix="oz_local_icons_"))
        try:
            for blk_path, wanted in sorted(blk_to_icons.items()):
                sub_out = tmp_dir / blk_path.stem
                sub_out.mkdir(parents=True, exist_ok=True)
                cmd = cfg.build_cli_cmd([
                    cfg.to_cli_path(blk_path),
                    cfg.to_cli_path(sub_out),
                    "--game", "ZZZ",
                    "--types", "Texture2D",
                ])
                subprocess.run(
                    cmd,
                    cwd=str(cfg.CLI_DIR),
                    env=cfg.build_cli_env(),
                    capture_output=True,
                    **cfg.subprocess_no_window_kwargs(),
                )
                for png in sub_out.rglob("*.png"):
                    if png.stem in wanted and png.is_file() and png.stat().st_size > 64:
                        dest = self.local_dir / f"{png.stem}.png"
                        _atomic_write_bytes(dest, png.read_bytes())
                        extracted[png.stem] = dest
        except Exception as exc:
            _LOG.debug("Local portrait extraction failed: %s", exc)
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)
        return extracted

    def fetch_image_async(self, url: str, on_ready=None):
        """Fetch an Enka portrait PNG (or extract a ``local://`` game icon) on a bounded worker thread."""
        s = str(url or "").strip()
        if not s:
            return
        cached = self.get_cached_image_path(s)
        if cached is not None:
            if callable(on_ready):
                on_ready(s, str(cached))
            return
        if s.startswith("bundled://"):
            return
        if s.startswith("local://"):
            fname = Path(s.removeprefix("local://")).name
            if not fname:
                return
            attempt_key = (str(self._game_root or cfg.GAME_ROOT or ""), str(cfg.CACHE_DIR))
            fb_url = self._cdn_fallback_for_icon(fname)
            dest = self.local_dir / fname
            with self._lock:
                if s in self._inflight_urls:
                    return
                self._inflight_urls.add(s)

            def _local_worker():
                try:
                    should_extract = False
                    with self._local_lock:
                        if not self._local_extracting and self._local_attempted_key != attempt_key:
                            self._local_extracting = True
                            should_extract = True
                    if should_extract:
                        try:
                            out = self.extract_local_icons(self._game_root)
                            with self._local_lock:
                                self._local_attempted_key = attempt_key
                            if callable(on_ready):
                                for nm, p in out.items():
                                    on_ready(f"local://{nm}.png", str(p))
                        finally:
                            with self._local_lock:
                                self._local_extracting = False
                    if self.get_cached_image_path(s) is None and fb_url:
                        with self._net_sem:
                            if self.get_cached_image_path(s) is None:
                                raw = _http_get_bytes(fb_url, timeout=12.0)
                                if len(raw) > 64:
                                    _atomic_write_bytes(dest, raw)
                                    if callable(on_ready):
                                        on_ready(s, str(dest))
                except Exception as exc:
                    _LOG.debug("Local/fallback icon fetch failed for %s: %s", s, exc)
                finally:
                    with self._lock:
                        self._inflight_urls.discard(s)

            threading.Thread(target=_local_worker, daemon=True, name="oz-portrait-local").start()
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
                    try:
                        raw = _http_get_bytes(s, timeout=12.0)
                        if len(raw) > 64:
                            _atomic_write_bytes(dest, raw)
                            if callable(on_ready):
                                on_ready(s, str(dest))
                            return
                    except Exception as exc:
                        _LOG.debug("Portrait image fetch failed for %s: %s", s, exc)
                    stem = Path(fname).stem
                    if self._has_local_icon_stem(stem):
                        out = self.extract_local_icons(self._game_root, icon_names=[stem])
                        found = out.get(stem)
                        if found is not None and callable(on_ready):
                            on_ready(s, str(found))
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
