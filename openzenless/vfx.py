"""ZZZ VFX / Particle & AnimatorEventPattern extraction, parsing, and deterministic evaluation."""
from __future__ import annotations

import json
import math
import re
import shutil
import struct
import subprocess
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

from . import config as cfg
from . import indexer

LogCb = Callable[[str], None]

_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9_.-]+")
_UTILITY_VFX_TEX_RE = re.compile(
    r"(?:^|_)(?:mask|noise|dissolve|disslove|distort|diortion|ramp|lut|vat|normal|bump|flow|uv)(?:_|$|[0-9])",
    re.IGNORECASE,
)
_VISIBLE_VFX_TEX_HINTS = ("flare", "glow", "spark", "trail", "slash", "beam", "ring", "fire", "hit", "star")


def _is_utility_vfx_tex(stem: str) -> bool:
    """Return True if texture stem is a VFX mask/noise/distortion lookup rather than a visible sprite."""
    if not _UTILITY_VFX_TEX_RE.search(stem or ""):
        return False
    low = (stem or "").lower()
    return not any(h in low for h in _VISIBLE_VFX_TEX_HINTS)


def _is_black_bg_opaque_png(path: Path) -> bool:
    """Return True when a PNG has solid alpha (>=250) and dark edges (opaque black-background additive map)."""
    if not path.is_file():
        return False
    try:
        from PIL import Image
        import numpy as np

        with Image.open(path) as im:
            arr = np.asarray(im.convert("RGBA"))
        if arr.size == 0 or int(arr[..., 3].min()) < 250:
            return False
        top = arr[0, :, :3]
        bot = arr[-1, :, :3]
        lft = arr[:, 0, :3]
        rgt = arr[:, -1, :3]
        border_lum = float(
            np.mean([top.mean(), bot.mean(), lft.mean(), rgt.mean()]) / 255.0
        )
        return border_lum < 0.25
    except Exception:
        return False

# Caches keyed by oz_index_records.jsonl size/mtime
_EFF_PREFAB_CACHE: tuple[tuple[int, int], list[dict]] | None = None
_EVPAT_CACHE: tuple[tuple[int, int], list[dict]] | None = None


def _emit(log_cb: LogCb | None, msg: str) -> None:
    if log_cb is not None:
        log_cb(msg)


def sanitize_name(name: str) -> str:
    clean = _SAFE_NAME_RE.sub("_", (name or "").strip()).strip("._")
    return clean or "unnamed"


def effects_root(out_root: Path | None = None) -> Path:
    base = Path(out_root) if out_root is not None else Path(cfg.FINAL_ROOT)
    if base.name.lower() == "effects":
        return base
    return base / "Effects"


# ---------------------------------------------------------------------------
# OdinSerializer binary parser for ZZZ AnimatorEventPattern_*_Effect.dat
# ---------------------------------------------------------------------------

def _read_odin_string(buf: bytes, pos: int) -> tuple[str, int]:
    if pos + 5 > len(buf):
        raise EOFError("Truncated Odin string header")
    char_size = buf[pos]
    char_len = struct.unpack_from("<I", buf, pos + 1)[0]
    pos += 5
    if char_len > 1_000_000:
        raise ValueError(f"Unreasonable Odin string length {char_len}")
    if char_size == 1:
        end = pos + char_len * 2
        if end > len(buf):
            raise EOFError("Truncated Odin UTF-16LE string")
        return buf[pos:end].decode("utf-16le", errors="replace"), end
    end = pos + char_len
    if end > len(buf):
        raise EOFError("Truncated Odin UTF-8 string")
    return buf[pos:end].decode("utf-8", errors="replace"), end


def parse_odin_monobehaviour_raw(data: bytes) -> dict:
    """Decode OdinSerializer AOT payload from a raw Unity MonoBehaviour `.dat`."""
    if len(data) < 40:
        return {}
    try:
        nlen = struct.unpack_from("<I", data, 28)[0]
    except struct.error:
        return {}
    if nlen > 4096:
        return {}
    pos = 32 + ((nlen + 3) & ~3)
    if pos + 8 > len(data):
        return {}
    if struct.unpack_from("<I", data, pos)[0] == 0:
        pos += 4
    if pos + 4 > len(data):
        return {}
    byte_len = struct.unpack_from("<I", data, pos)[0]
    pos += 4
    end = min(len(data), pos + byte_len)
    if byte_len <= 0 or pos >= len(data):
        return {}

    type_names: dict[int, str] = {}
    root: dict = {}
    stack: list[tuple[str | None, object]] = [("_root", root)]

    def _put(name: str | None, val: object) -> None:
        cur = stack[-1][1]
        if isinstance(cur, list):
            cur.append(val)
        elif isinstance(cur, dict):
            if name:
                cur[name] = val
            else:
                cur.setdefault("_items", []).append(val)
                cur["_"] = val

    def _read_type(q: int) -> tuple[str | None, int]:
        if q >= end:
            return None, q
        t = data[q]
        if t == 0x2F:  # TypeName
            tid = struct.unpack_from("<i", data, q + 1)[0]
            tnm, nq = _read_odin_string(data, q + 5)
            type_names[tid] = tnm
            return tnm, nq
        if t == 0x30:  # TypeID
            tid = struct.unpack_from("<i", data, q + 1)[0]
            return type_names.get(tid), q + 5
        return None, q

    while pos < end:
        tag = data[pos]
        pos += 1
        if tag in (0x01, 0x02, 0x03, 0x04):
            nm: str | None = None
            if tag in (0x01, 0x03):
                nm, pos = _read_odin_string(data, pos)
            tnm, pos = _read_type(pos)
            if tag in (0x01, 0x02):
                if pos + 4 > end:
                    break
                pos += 4  # nodeId
            node: dict = {"_type": tnm} if tnm else {}
            _put(nm, node)
            stack.append((nm, node))
        elif tag == 0x05:  # EndOfNode
            if len(stack) > 1:
                stack.pop()
        elif tag == 0x06:  # StartOfArray
            if pos + 8 > end:
                break
            pos += 8  # int64 count
            nm, _ = stack.pop()
            lst: list = []
            parent = stack[-1][1]
            if isinstance(parent, dict):
                parent[nm or "_"] = lst
            elif isinstance(parent, list) and parent:
                parent[-1] = lst
            stack.append((nm, lst))
        elif tag == 0x07:  # EndOfArray
            pass
        elif tag in (0x08, 0x09):  # PrimitiveArray
            if tag == 0x08:
                nm, pos = _read_odin_string(data, pos)
            else:
                nm = None
            if pos + 8 > end:
                break
            cnt, elem_sz = struct.unpack_from("<ii", data, pos)
            pos += 8 + max(0, cnt) * max(0, elem_sz)
            _put(nm, None)
        elif tag in (0x0A, 0x0B):  # InternalReference
            if tag == 0x0A:
                nm, pos = _read_odin_string(data, pos)
            else:
                nm = None
            pos += 4
            _put(nm, None)
        elif tag in (0x0C, 0x0D, 0x17, 0x18, 0x19, 0x1A):  # ExtRefIdx / int32 / uint32
            if tag in (0x0C, 0x17, 0x19):
                nm, pos = _read_odin_string(data, pos)
            else:
                nm = None
            if pos + 4 > end:
                break
            fmt = "<I" if tag in (0x19, 0x1A) else "<i"
            val = struct.unpack_from(fmt, data, pos)[0]
            pos += 4
            _put(nm, val)
        elif tag in (0x0E, 0x0F, 0x10):  # ExtRefGuid / ExternalString
            if tag == 0x0E:
                nm, pos = _read_odin_string(data, pos)
                pos += 16
                _put(nm, None)
            elif tag == 0x0F:
                nm, pos = _read_odin_string(data, pos)
                val, pos = _read_odin_string(data, pos)
                _put(nm, val)
            else:
                val, pos = _read_odin_string(data, pos)
                _put(None, val)
        elif tag in (0x11, 0x12, 0x13, 0x14, 0x2B, 0x2C):  # sbyte/byte/bool
            if tag in (0x11, 0x13, 0x2B):
                nm, pos = _read_odin_string(data, pos)
            else:
                nm = None
            if pos + 1 > end:
                break
            b = data[pos]
            pos += 1
            _put(nm, bool(b) if tag in (0x2B, 0x2C) else b)
        elif tag in (0x15, 0x16, 0x29, 0x2A):  # short / ushort / char (2 bytes)
            if tag in (0x15, 0x29):
                nm, pos = _read_odin_string(data, pos)
            else:
                nm = None
            if pos + 2 > end:
                break
            val = struct.unpack_from("<H", data, pos)[0]
            pos += 2
            _put(nm, val)
        elif tag in (0x1B, 0x1C, 0x1D, 0x1E):  # int64 / uint64
            if tag in (0x1B, 0x1D):
                nm, pos = _read_odin_string(data, pos)
            else:
                nm = None
            if pos + 8 > end:
                break
            val = struct.unpack_from("<q" if tag < 0x1D else "<Q", data, pos)[0]
            pos += 8
            _put(nm, val)
        elif tag in (0x1F, 0x20):  # float32
            if tag == 0x1F:
                nm, pos = _read_odin_string(data, pos)
            else:
                nm = None
            if pos + 4 > end:
                break
            val = struct.unpack_from("<f", data, pos)[0]
            pos += 4
            _put(nm, float(val) if math.isfinite(val) else 0.0)
        elif tag in (0x21, 0x22):  # float64
            if tag == 0x21:
                nm, pos = _read_odin_string(data, pos)
            else:
                nm = None
            if pos + 8 > end:
                break
            val = struct.unpack_from("<d", data, pos)[0]
            pos += 8
            _put(nm, float(val) if math.isfinite(val) else 0.0)
        elif tag in (0x23, 0x24, 0x25, 0x26):  # decimal / guid (16 bytes)
            if tag in (0x23, 0x25):
                nm, pos = _read_odin_string(data, pos)
            else:
                nm = None
            if pos + 16 > end:
                break
            pos += 16
            _put(nm, None)
        elif tag in (0x27, 0x28):  # string
            if tag == 0x27:
                nm, pos = _read_odin_string(data, pos)
            else:
                nm = None
            val, pos = _read_odin_string(data, pos)
            _put(nm, val)
        elif tag in (0x2D, 0x2E):  # null
            if tag == 0x2D:
                nm, pos = _read_odin_string(data, pos)
            else:
                nm = None
            _put(nm, None)
        elif tag == 0x31:  # EndOfStream
            break
        else:
            break
    return root


def _extract_vec3(obj: object, default: tuple[float, float, float] = (0.0, 0.0, 0.0)) -> tuple[float, float, float]:
    if not isinstance(obj, dict):
        return default
    if all(k in obj for k in ("x", "y", "z")):
        return (float(obj["x"] or 0.0), float(obj["y"] or 0.0), float(obj["z"] or 0.0))
    items = obj.get("_items")
    if isinstance(items, list) and len(items) >= 3:
        return (float(items[0] or 0.0), float(items[1] or 0.0), float(items[2] or 0.0))
    if isinstance(items, list) and len(items) == 1:
        v = float(items[0] or 0.0)
        return (v, v, v)
    return default


@dataclass
class EffectTrigger:
    anim_state: str
    effect_name: str
    normalized_time: float = 0.0
    frame: int = 0
    frame_length: int = 0
    max_frame: bool = False
    attach_bone: str = ""
    follow_attach: bool = True
    pos_offset: tuple[float, float, float] = (0.0, 0.0, 0.0)
    rot_offset: tuple[float, float, float] = (0.0, 0.0, 0.0)
    scale: tuple[float, float, float] = (1.0, 1.0, 1.0)

    def trigger_time(self, clip_duration: float, fps: float = 60.0) -> float:
        if 0.0 < self.normalized_time <= 1.0:
            return float(self.normalized_time) * max(clip_duration, 0.001)
        if self.frame > 0:
            return min(max(clip_duration, 0.001), self.frame / max(fps, 1.0))
        return 0.0


def parse_animator_event_pattern_raw(data: bytes) -> dict[str, list[EffectTrigger]]:
    """Parse ZZZ `AnimatorEventPattern_*_Effect.dat` into `{anim_state: [EffectTrigger, ...]}`."""
    tree = parse_odin_monobehaviour_raw(data)
    patterns = tree.get("patterns")
    if not isinstance(patterns, list):
        return {}
    out: dict[str, list[EffectTrigger]] = {}
    for pat in patterns:
        if not isinstance(pat, dict):
            continue
        state_name = str(pat.get("name") or "").strip()
        if not state_name:
            continue
        entries = pat.get("entries")
        if not isinstance(entries, list):
            continue
        triggers: list[EffectTrigger] = []
        for ent in entries:
            if not isinstance(ent, dict):
                continue
            eff_name = str(ent.get("EffectPatternName") or "").strip()
            if not eff_name:
                continue
            attach = str(
                ent.get("AttachPointName")
                or ent.get("FollowAttachPointName")
                or ""
            ).strip()
            pos_off = (0.0, 0.0, 0.0)
            rot_off = (0.0, 0.0, 0.0)
            cpr = ent.get("EffectConfigPosRot")
            if isinstance(cpr, dict):
                tgt_opt = cpr.get("TargetOption")
                if isinstance(tgt_opt, dict) and not attach:
                    attach = str(
                        tgt_opt.get("AttachPoint")
                        or tgt_opt.get("PointName")
                        or tgt_opt.get("NodePoint")
                        or ""
                    ).strip()
                off_grp = cpr.get("Offset")
                if isinstance(off_grp, dict):
                    pos_off = _extract_vec3(off_grp.get("PositionOffset"), (0.0, 0.0, 0.0))
                    rot_off = _extract_vec3(off_grp.get("AngleOffset"), (0.0, 0.0, 0.0))
            sx = float(ent.get("OverrideScaleX") or 1.0)
            sy = float(ent.get("OverrideScaleY") or 1.0)
            sz = float(ent.get("OverrideScaleZ") or 1.0)
            trig = EffectTrigger(
                anim_state=state_name,
                effect_name=eff_name,
                normalized_time=float(ent.get("normalizedTime") or 0.0),
                frame=int(ent.get("frame") or 0),
                frame_length=int(ent.get("frameLength") or 0),
                max_frame=bool(ent.get("maxFrame")),
                attach_bone=attach,
                follow_attach=bool(ent.get("FollowAttachPoint", True)),
                pos_offset=pos_off,
                rot_offset=rot_off,
                scale=(sx if sx > 0 else 1.0, sy if sy > 0 else 1.0, sz if sz > 0 else 1.0),
            )
            triggers.append(trig)
        if triggers:
            out.setdefault(state_name, []).extend(triggers)
    return out


def _norm_anim_state_token(name: str) -> str:
    s = name.strip()
    if "_Ani_" in s:
        s = s.split("_Ani_", 1)[1]
    s = re.sub(r"^Avatar_(?:Female|Male)_Size[0-9]+_", "", s, flags=re.IGNORECASE)
    s = re.sub(r"^Bangboo_", "", s, flags=re.IGNORECASE)
    s = re.sub(r"^Monster_", "", s, flags=re.IGNORECASE)
    return s.lower()


def match_anim_clip_triggers(
    clip_name: str,
    events_map: dict[str, list[dict | EffectTrigger]],
) -> list[dict]:
    """Match an `.anim` clip name to effect trigger dicts from `effect_events.json`."""
    if not clip_name or not events_map:
        return []
    clip_low = clip_name.strip().lower()
    clip_tok = _norm_anim_state_token(clip_name)
    exact: list[dict] = []
    fuzzy: list[tuple[int, list[dict]]] = []

    for state_name, trigs in events_map.items():
        if not trigs:
            continue
        items = [asdict(t) if isinstance(t, EffectTrigger) else dict(t) for t in trigs]
        st_low = state_name.lower()
        st_tok = re.sub(r"^[a-z0-9]+?(?:mainstory)?_", "", st_low) if "_" in st_low else st_low
        if st_low == clip_low or st_low == clip_tok or st_tok == clip_tok:
            exact.extend(items)
            continue
        # Match Strip _Start / _End / prefix overlap
        if clip_tok and (st_low.endswith("_" + clip_tok) or st_tok == clip_tok):
            exact.extend(items)
            continue
        if clip_tok and len(clip_tok) >= 6 and (clip_tok in st_low or (len(st_tok) >= 6 and st_tok in clip_tok)):
            score = len(st_tok) if st_tok in clip_tok else len(clip_tok)
            fuzzy.append((score, items))
    if exact:
        return exact
    if fuzzy:
        fuzzy.sort(key=lambda x: -x[0])
        return fuzzy[0][1]
    return []


# ---------------------------------------------------------------------------
# Unity Transform / ParticleSystem / ParticleRenderer / Material parsers
# ---------------------------------------------------------------------------

def _safe_f(val: float, default: float = 0.0, lo: float = -1e4, hi: float = 1e4) -> float:
    if not math.isfinite(val):
        return default
    return max(lo, min(hi, float(val)))


def parse_unity_transform_raw(data: bytes) -> dict | None:
    """Parse a stripped Unity Transform `.dat` (68+ bytes)."""
    if len(data) < 64:
        return None
    go_fid, go_pid = struct.unpack_from("<iq", data, 0)
    rx, ry, rz, rw = struct.unpack_from("<4f", data, 12)
    px, py, pz = struct.unpack_from("<3f", data, 28)
    sx, sy, sz = struct.unpack_from("<3f", data, 40)
    n_ch = struct.unpack_from("<i", data, 52)[0]
    children: list[int] = []
    pos = 56
    if 0 <= n_ch <= 512 and pos + n_ch * 12 + 12 <= len(data):
        for _ in range(n_ch):
            _cf, cpid = struct.unpack_from("<iq", data, pos)
            pos += 12
            if cpid:
                children.append(int(cpid))
    father_pid = 0
    if pos + 12 <= len(data):
        _ff, father_pid = struct.unpack_from("<iq", data, pos)
    elif len(data) >= 12:
        _ff, father_pid = struct.unpack_from("<iq", data, len(data) - 12)
    return {
        "go_file_id": int(go_fid),
        "go_path_id": int(go_pid),
        "local_rot": [
            _safe_f(rx, 0.0, -2.0, 2.0),
            _safe_f(ry, 0.0, -2.0, 2.0),
            _safe_f(rz, 0.0, -2.0, 2.0),
            _safe_f(rw, 1.0, -2.0, 2.0),
        ],
        "local_pos": [_safe_f(px), _safe_f(py), _safe_f(pz)],
        "local_scale": [_safe_f(sx, 1.0, 0.001, 1000.0), _safe_f(sy, 1.0, 0.001, 1000.0), _safe_f(sz, 1.0, 0.001, 1000.0)],
        "children_path_ids": children,
        "father_path_id": int(father_pid),
    }


def parse_unity_gameobject_raw(data: bytes) -> dict | None:
    """Parse Unity GameObject Raw `.dat` for component PathIDs and `m_Name`."""
    if len(data) < 16:
        return None
    n_comp = struct.unpack_from("<i", data, 0)[0]
    if not (0 <= n_comp <= 256) or 4 + n_comp * 12 + 8 > len(data):
        return None
    comp_pids: list[int] = []
    pos = 4
    for _ in range(n_comp):
        _fid, pid = struct.unpack_from("<iq", data, pos)
        pos += 12
        comp_pids.append(int(pid))
    # m_Layer (4B) + m_Name length (4B)
    pos += 4
    if pos + 4 > len(data):
        return {"component_path_ids": comp_pids, "name": ""}
    nlen = struct.unpack_from("<I", data, pos)[0]
    pos += 4
    name = ""
    if nlen <= 1024 and pos + nlen <= len(data):
        name = data[pos : pos + nlen].decode("utf-8", errors="ignore")
    return {"component_path_ids": comp_pids, "name": name}


def parse_particle_system_raw(data: bytes) -> dict | None:
    """Heuristically extract core timing, color, speed, size, and emission from Unity ParticleSystem `.dat`."""
    if len(data) < 96:
        return None
    go_fid, go_pid = struct.unpack_from("<iq", data, 0)
    # Unity ParticleSystem header after m_GameObject(12):
    # lengthInSec (float) at 0x0c or 0x10 depending on Unity version; loop bool follows
    c0, c1, c2, c3, c4 = struct.unpack_from("<5f", data, 12)
    length_sec = 5.0
    for cand in (c4, c3, c2, c1, c0):
        if math.isfinite(cand) and 0.15 <= cand <= 60.0 and cand != 1.0:
            length_sec = float(cand)
            break
    else:
        for cand in (c4, c3, c2, c1, c0):
            if math.isfinite(cand) and 0.15 <= cand <= 60.0:
                length_sec = float(cand)
                break

    # Scan for reasonable InitialModule scalars (lifetime, speed, size) and color
    # Look for normalized RGBA quadruples in 0x100..min(len, 0x900) where R,G,B in [0..4], A in [0.02..1.0]
    rgba = [1.0, 1.0, 1.0, 0.85]
    matched_mmg = False

    def _is_clean_float(v: float) -> bool:
        return math.isfinite(v) and (v == 0.0 or abs(v) >= 1e-4)

    for off in range(0x80, min(len(data) - 204, 0x1600), 4):
        mode_u32 = struct.unpack_from("<I", data, off)[0]
        if mode_u32 > 4:
            continue
        gmode = struct.unpack_from("<I", data, off + 196)[0]
        nck, nak, pad = data[off + 200], data[off + 201], struct.unpack_from("<H", data, off + 202)[0]
        if gmode <= 2 and 2 <= nck <= 8 and 2 <= nak <= 8 and pad == 0:
            c0 = struct.unpack_from("<H", data, off + 164)[0]
            a0 = struct.unpack_from("<H", data, off + 180)[0]
            if c0 == 0 or a0 == 0:
                mc = struct.unpack_from("<4f", data, off + 4)
                k0 = struct.unpack_from("<4f", data, off + 36)
                if all(_is_clean_float(x) and -0.01 <= x <= 20.0 for x in mc + k0):
                    src = k0 if (mode_u32 in (1, 3) and (k0[0] + k0[1] + k0[2]) > 0.05 and k0[3] >= 0.05) else mc
                    r, g, b, a = (max(0.0, float(v)) for v in src)
                    mx = max(1.0, r, g, b)
                    rgba = [
                        round(r / mx, 3),
                        round(g / mx, 3),
                        round(b / mx, 3),
                        round(max(0.05, min(1.0, a)), 3),
                    ]
                    matched_mmg = True
                    break

    if not matched_mmg:
        fallback_rgba = None

        def _is_valid_rgba(r: float, g: float, b: float, a: float) -> bool:
            return (
                all(_is_clean_float(v) for v in (r, g, b, a))
                and 0.0 <= r <= 3.5 and 0.0 <= g <= 3.5 and 0.0 <= b <= 3.5
                and 0.05 <= a <= 1.0
                and (r + g + b) > 0.05
                and not (r == 1.0 and g == 1.0 and b == 1.0 and a == 1.0)
            )

        # Note: In Unity ParticleSystem, MinMaxGradient stores maxColor + minColor (floats)
        scan_end = min(len(data) - 16, 0x700)
        for off in range(0x40, scan_end, 4):
            r, g, b, a = struct.unpack_from("<4f", data, off)
            if not _is_valid_rgba(r, g, b, a):
                continue
            if r == 0.0 and off + 4 <= len(data) - 16 and _is_valid_rgba(*struct.unpack_from("<4f", data, off + 4)):
                continue
            mx = max(1.0, r, g, b)
            cand = [round(r / mx, 3), round(g / mx, 3), round(b / mx, 3), round(a, 3)]
            if r > 0.0 or g > 0.0:
                rgba = cand
                break
            if fallback_rgba is None:
                fallback_rgba = cand
        else:
            if fallback_rgba is not None:
                rgba = fallback_rgba

    # Looping heuristic: early byte flags after 0x38
    looping = True
    for off in range(0x28, min(len(data), 0x48)):
        # If there's an explicit byte block 00 00 01 00 etc., default looping=True unless length_sec <= 2.5 and prewarm=0
        pass
    if length_sec <= 1.8:
        looping = False

    # Derive sane physical bounds for ZZZ combat VFX
    start_lifetime = max(0.15, min(2.5, length_sec * 0.45))
    start_speed = 0.8
    start_size = 0.25
    emission_rate = 18.0
    # Scan floats for plausible non-1.0 speed / size / emission values in mid-buffer
    mid_floats = []
    for off in range(0x80, min(len(data) - 4, 0x600), 4):
        v = struct.unpack_from("<f", data, off)[0]
        if math.isfinite(v) and 0.02 <= v <= 60.0 and abs(v - 1.0) > 1e-4 and abs(v - 5.0) > 1e-4:
            mid_floats.append(v)
    small_vals = [v for v in mid_floats if 0.04 <= v <= 1.5]
    if small_vals:
        start_size = round(min(0.8, max(0.08, small_vals[0])), 3)
    spd_vals = [v for v in mid_floats if 0.2 <= v <= 12.0]
    if len(spd_vals) >= 2:
        start_speed = round(min(6.0, spd_vals[1]), 3)

    return {
        "go_file_id": int(go_fid),
        "go_path_id": int(go_pid),
        "length_in_sec": round(length_sec, 3),
        "looping": looping,
        "start_lifetime": round(start_lifetime, 3),
        "start_speed": start_speed,
        "start_size": start_size,
        "start_color": rgba,
        "emission_rate": emission_rate,
        "burst_count": 6 if not looping else 0,
        "shape_radius": 0.12,
        "shape_angle": 25.0,
        "gravity": 0.0,
    }


def parse_particle_renderer_raw(data: bytes) -> dict | None:
    """Parse Unity ParticleSystemRenderer `.dat` for render mode, material/mesh PPtr hints."""
    if len(data) < 120:
        return None
    go_fid, go_pid = struct.unpack_from("<iq", data, 0)
    enabled = bool(data[12]) if len(data) > 12 else True
    # Collect candidate external PPtrs (small non-negative fileID, 64-bit pathID)
    mat_cnt = struct.unpack_from("<I", data, 0x40)[0] if len(data) > 0x50 else 0
    material_pptrs: list[tuple[int, int]] = []
    if 1 <= mat_cnt <= 8 and 0x44 + mat_cnt * 12 <= len(data):
        for i in range(mat_cnt):
            fid, pid = struct.unpack_from("<iq", data, 0x44 + i * 12)
            if pid != 0:
                material_pptrs.append((int(fid), int(pid)))
    # RenderMode usually sits around 0x88..0x98 as uint16/int32 in {0..4}; 4 == Mesh
    render_mode = 0
    if len(data) >= 0x92:
        rm = struct.unpack_from("<H", data, 0x8E)[0]
        if 0 <= rm <= 4:
            render_mode = rm
    mesh_pptr: tuple[int, int] | None = None
    if len(data) >= 0xFC:
        for off in (0xEC, 0xE8, 0xF0, 0xF4):
            if off + 12 <= len(data):
                mf, mp = struct.unpack_from("<iq", data, off)
                if 1 <= mf <= 64 and abs(mp) > 10000:
                    mesh_pptr = (int(mf), int(mp))
                    break
    return {
        "go_file_id": int(go_fid),
        "go_path_id": int(go_pid),
        "enabled": enabled,
        "render_mode": render_mode,
        "material_pptrs": material_pptrs,
        "mesh_pptr": list(mesh_pptr) if mesh_pptr else None,
    }


def parse_vfx_material_json(mat_json: dict, mat_name: str = "") -> dict:
    """Extract texture names, tint color, additive/alpha blend, and UV scroll from Unity VFX Material JSON."""
    sp = mat_json.get("m_SavedProperties") if isinstance(mat_json, dict) else {}
    if not isinstance(sp, dict):
        sp = {}
    tex_envs = sp.get("m_TexEnvs") or {}
    colors = sp.get("m_Colors") or {}
    floats = sp.get("m_Floats") or {}

    diffuse_tex = ""
    mask_tex = ""
    if isinstance(tex_envs, dict):
        for slot in ("_MainTex", "_BaseMap", "_BaseTex", "_AlbedoTex", "_DiffuseTex"):
            entry = tex_envs.get(slot)
            if isinstance(entry, dict):
                nm = str(((entry.get("m_Texture") or {}).get("Name") or "")).strip()
                if nm:
                    diffuse_tex = nm
                    break
        if not diffuse_tex:
            for k, entry in tex_envs.items():
                if not isinstance(entry, dict):
                    continue
                nm = str(((entry.get("m_Texture") or {}).get("Name") or "")).strip()
                if nm and "noise" not in k.lower() and "dissolve" not in k.lower() and "distort" not in k.lower():
                    diffuse_tex = nm
                    break
        for slot in ("_MaskTex", "_MaskMap", "_AlphaTex", "_DissolveMap", "_DissloveTex"):
            entry = tex_envs.get(slot)
            if isinstance(entry, dict):
                nm = str(((entry.get("m_Texture") or {}).get("Name") or "")).strip()
                if nm:
                    mask_tex = nm
                    break

    tint = [1.0, 1.0, 1.0, 1.0]
    if isinstance(colors, dict):
        for slot in ("_TintColor", "_Color", "_BaseColor", "_MainColor", "_Color01", "_EmissionColor"):
            c = colors.get(slot)
            if isinstance(c, dict) and all(k in c for k in ("r", "g", "b")):
                r, g, b, a = float(c["r"]), float(c["g"]), float(c["b"]), float(c.get("a", 1.0))
                if (r + g + b) > 0.01 or slot != "_EmissionColor":
                    mx = max(1.0, r, g, b)
                    tint = [round(r / mx, 3), round(g / mx, 3), round(b / mx, 3), round(max(0.05, min(1.0, a)), 3)]
                    break

    uv_scroll = [0.0, 0.0]
    if isinstance(floats, dict):
        us = float(floats.get("_MainTexSpeedU") or floats.get("_USpeed") or floats.get("_SpeedU") or 0.0)
        vs = float(floats.get("_MainTexSpeedV") or floats.get("_VSpeed") or floats.get("_SpeedV") or 0.0)
        if us or vs:
            uv_scroll = [_safe_f(us, 0.0, -20.0, 20.0), _safe_f(vs, 0.0, -20.0, 20.0)]
    if uv_scroll == [0.0, 0.0] and isinstance(colors, dict):
        for slot in ("_MainTexSpeed", "_Speed", "_UVSpeed", "_FlowSpeed"):
            c = colors.get(slot)
            if isinstance(c, dict):
                us, vs = float(c.get("r", 0.0)), float(c.get("g", 0.0))
                if abs(us) > 1e-4 or abs(vs) > 1e-4:
                    uv_scroll = [_safe_f(us, 0.0, -20.0, 20.0), _safe_f(vs, 0.0, -20.0, 20.0)]
                    break

    dst_blend = float(floats.get("_DstBlend", 0.0)) if isinstance(floats, dict) else 0.0
    mlow = (mat_name or str(mat_json.get("m_Name") or "")).lower()
    additive = (abs(dst_blend - 1.0) < 0.05) or any(
        t in mlow for t in ("add", "glow", "flash", "flare", "spark", "beam", "slash")
    )
    if any(t in mlow for t in ("smoke", "dust", "decal", "distortion", "diortion")):
        additive = False

    return {
        "name": mat_name or str(mat_json.get("m_Name") or ""),
        "diffuse_tex": diffuse_tex,
        "mask_tex": mask_tex,
        "tint": tint,
        "blend_mode": "ADDITIVE" if additive else "ALPHA",
        "uv_scroll": uv_scroll,
        "double_sided": True,
    }


# ---------------------------------------------------------------------------
# ZZZ VFX Index Queries & Dependency Bundle Resolution
# ---------------------------------------------------------------------------

def _index_jsonl_stat() -> tuple[int, int] | None:
    p = cfg.CACHE_DIR / "asset_map" / "oz_index_records.jsonl"
    try:
        st = p.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _scan_eff_and_evpat_index() -> tuple[list[dict], list[dict]]:
    global _EFF_PREFAB_CACHE, _EVPAT_CACHE
    st_key = _index_jsonl_stat()
    if (
        st_key is not None
        and _EFF_PREFAB_CACHE is not None and _EFF_PREFAB_CACHE[0] == st_key
        and _EVPAT_CACHE is not None and _EVPAT_CACHE[0] == st_key
    ):
        return _EFF_PREFAB_CACHE[1], _EVPAT_CACHE[1]

    p = cfg.CACHE_DIR / "asset_map" / "oz_index_records.jsonl"
    if not p.is_file():
        return [], []
    eff_best: dict[str, dict] = {}
    evpats: list[dict] = []
    seen_ev: set[tuple[str, str]] = set()
    with p.open("r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            if '"Eff_' not in line and '"AnimatorEventPattern_' not in line:
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue
            ty = rec.get("type") or ""
            nm = rec.get("name") or ""
            if ty == "GameObject" and nm.startswith("Eff_"):
                # Prefer unique or newer-looking entries with valid blk/key
                prev = eff_best.get(nm)
                if prev is None or (rec.get("key") and not prev.get("key")):
                    eff_best[nm] = {
                        "name": nm,
                        "blk": str(rec.get("blk") or ""),
                        "cab": str(rec.get("cab") or ""),
                        "key": str(rec.get("key") or ""),
                    }
            elif ty == "MonoBehaviour" and nm.startswith("AnimatorEventPattern_") and nm.endswith("_Effect"):
                k = (nm, str(rec.get("cab") or ""))
                if k not in seen_ev:
                    seen_ev.add(k)
                    evpats.append({
                        "name": nm,
                        "blk": str(rec.get("blk") or ""),
                        "cab": str(rec.get("cab") or ""),
                        "key": str(rec.get("key") or ""),
                    })

    eff_list = sorted(eff_best.values(), key=lambda x: x["name"])
    ev_list = sorted(evpats, key=lambda x: x["name"])
    if st_key is not None:
        _EFF_PREFAB_CACHE = (st_key, eff_list)
        _EVPAT_CACHE = (st_key, ev_list)
    return eff_list, ev_list


def find_vfx_prefabs(query: str = "", limit: int = 500) -> list[dict]:
    """Return indexed `Eff_*` GameObject prefabs matching optional substring query."""
    eff_list, _ = _scan_eff_and_evpat_index()
    q = query.strip().lower()
    if not q:
        return eff_list[:limit]
    res = [e for e in eff_list if q in e["name"].lower()]
    return res[:limit]


def find_character_effect_patterns(char_name: str) -> list[dict]:
    """Find `AnimatorEventPattern_*_Effect` records matching a ZZZ character key."""
    _, ev_list = _scan_eff_and_evpat_index()
    if not char_name or not ev_list:
        return []
    toks = _char_search_tokens(char_name)
    exact: list[dict] = []
    related: list[dict] = []
    clow = char_name.lower()
    for ev in ev_list:
        nl = ev["name"].lower()
        if f"_{clow}_" in nl or nl == f"animatoreventpattern_{clow}_effect":
            exact.append(ev)
        elif any(f"_{t}_" in nl or f"_{t}mainstory_" in nl or nl.startswith(f"animatoreventpattern_{t}_") for t in toks):
            related.append(ev)
    # Put combat Effect patterns ahead of _MainCity/_UI/_NPC/_Spotlight
    def _prio(item: dict) -> tuple[int, str]:
        nl = item["name"].lower()
        if any(s in nl for s in ("_ui_", "_npc_", "_maincity_", "_spotlight_")):
            return (1, nl)
        return (0, nl)

    merged = exact + [r for r in related if r not in exact]
    merged.sort(key=_prio)
    return merged


def _char_search_tokens(char_name: str) -> list[str]:
    base = re.sub(r"^Avatar_(?:Female|Male)_Size[0-9]+_", "", char_name, flags=re.IGNORECASE)
    base = re.sub(r"_(?:NPC|MainCity|UI|Combat|MainStory)$", "", base, flags=re.IGNORECASE)
    # Strip outfit suffixes like Moonlit / Casual / Spring / Coat / Summer / Formal
    stripped = re.sub(r"(?:Moonlit|Casual|Formal|Summer|Spring|Winter|Traversing|Cosmic)$", "", base, flags=re.IGNORECASE)
    toks: list[str] = []
    for t in (base, stripped):
        tl = t.strip().lower()
        if tl and len(tl) >= 3 and tl not in toks:
            toks.append(tl)
    return toks


def find_scene_vfx_prefabs(map_name: str, limit: int = 32) -> list[dict]:
    """Find `Eff_*` ambient/prop effect prefabs associated with a map/stage name."""
    eff_list, _ = _scan_eff_and_evpat_index()
    if not map_name or not eff_list:
        return []
    core = re.sub(r"^(?:Stage_|Map_)", "", map_name, flags=re.IGNORECASE)
    parts = [p.lower() for p in re.split(r"[_-]+", core) if len(p) >= 4]
    if core.lower() not in parts and len(core) >= 4:
        parts.insert(0, core.lower())
    hits: list[dict] = []
    for ev in eff_list:
        nl = ev["name"].lower()
        if any(f"_{p}_" in nl or f"stage_{p}_" in nl or nl.startswith(f"eff_{p}_") for p in parts):
            hits.append(ev)
    hits.sort(key=lambda e: (0 if "loop" in e["name"].lower() else 1, e["name"]))
    return hits[:limit]


def load_res_dat_graph(game_root: Path | None) -> dict | None:
    """Load `local_res.dat` raw bundle dependency graph (plus 1-hop/2-hop helper)."""
    root = game_root or cfg.GAME_ROOT
    if not root:
        return None
    files_root = cfg.resolve_files_root(Path(root))
    blk_path = files_root / "Blocks" / indexer.NAP_INDEX_BLK_NAME
    if not blk_path.is_file():
        return None
    raw = indexer.extract_nap_res_dat(blk_path)
    if not raw:
        return None
    mv = memoryview(raw)
    n_len, = struct.unpack_from("<i", mv, 0)
    pos = (4 + max(0, n_len) + 3) & ~3
    n_assets, = struct.unpack_from("<i", mv, pos)
    pos += 4
    assets_start = pos
    pos += n_assets * 12
    n_bundles, = struct.unpack_from("<i", mv, pos)
    pos += 4
    bundles_start = pos
    bs, bfmt, n_blocks, blocks_start, n_children, children_start = indexer._detect_nap_bundle_layout(
        mv, bundles_start, n_bundles
    )
    blocks = [
        f"{bh}.blk"
        for bh, _loc in struct.iter_unpack("<QB", mv[blocks_start : blocks_start + n_blocks * 9])
    ]
    bundle_meta = list(struct.iter_unpack(bfmt, mv[bundles_start : bundles_start + n_bundles * bs]))
    children_arr = mv[children_start : children_start + n_children * 4].cast("I")
    mask64 = (1 << 64) - 1
    ph_to_bundle = {
        ph & mask64: b_idx
        for b_idx, ph in struct.iter_unpack("<Iq", mv[assets_start : assets_start + n_assets * 12])
    }
    bhname_to_bundle = {row[1]: b_idx for b_idx, row in enumerate(bundle_meta)}
    return {
        "blocks": blocks,
        "n_blocks": n_blocks,
        "bundle_meta": bundle_meta,
        "n_bundles": n_bundles,
        "children_arr": children_arr,
        "n_children": n_children,
        "ph_to_bundle": ph_to_bundle,
        "bhname_to_bundle": bhname_to_bundle,
    }


def collect_dep_bundles_hops(
    graph: dict,
    path_hashes: list[int | str] | tuple[int | str, ...] = (),
    bundle_hashes: list[int | str] | tuple[int | str, ...] = (),
    hops: int = 2,
) -> tuple[list[str], list[str]]:
    """Collect unique `(blks, bhashes)` within `hops` of root bundles in `local_res.dat`."""
    ph_to_b = graph["ph_to_bundle"]
    bh_to_b = graph["bhname_to_bundle"]
    meta = graph["bundle_meta"]
    children = graph["children_arr"]
    blocks = graph["blocks"]
    n_blocks = graph["n_blocks"]
    n_bundles = graph["n_bundles"]
    n_children = graph["n_children"]
    mask64 = (1 << 64) - 1

    roots: list[int] = []
    for k in path_hashes:
        if k is None or k == "":
            continue
        try:
            u = int(k) & mask64
        except ValueError:
            continue
        b = ph_to_b.get(u)
        if b is not None and b < n_bundles and b not in roots:
            roots.append(b)
    for bh in bundle_hashes:
        if bh is None or bh == "":
            continue
        try:
            u = int(bh) & mask64
        except ValueError:
            continue
        b = bh_to_b.get(u)
        if b is not None and b < n_bundles and b not in roots:
            roots.append(b)

    visited = set(roots)
    frontier = list(roots)
    for _ in range(max(0, hops)):
        nxt: list[int] = []
        for b in frontier:
            _bi, _bh, _h, _off, cs, ce, *_ = meta[b]
            if ce <= cs or ce > n_children:
                continue
            for ci in range(cs, ce):
                db = children[ci]
                if db < n_bundles and db not in visited:
                    visited.add(db)
                    nxt.append(db)
        frontier = nxt
        if not frontier:
            break

    blks = sorted({blocks[meta[b][0]] for b in visited if meta[b][0] < n_blocks})
    bhashes = sorted({str(meta[b][1]) for b in visited})
    return blks, bhashes


def _resolve_blk_path(files_root: Path, blk_ref: str) -> Path | None:
    norm = str(blk_ref).replace("\\", "/").lstrip("/")
    cand = files_root / norm
    if cand.is_file():
        return cand
    bn = Path(norm).name
    cand2 = files_root / "Blocks" / bn
    if cand2.is_file():
        return cand2
    return None


def _parse_obj_bounds(obj_path: Path) -> tuple[float, tuple[float, float, float]]:
    mn = [1e9, 1e9, 1e9]
    mx = [-1e9, -1e9, -1e9]
    n_v = 0
    with obj_path.open("r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            if line.startswith("v "):
                parts = line.split()
                if len(parts) >= 4:
                    x, y, z = float(parts[1]), float(parts[2]), float(parts[3])
                    mn[0] = min(mn[0], x); mn[1] = min(mn[1], y); mn[2] = min(mn[2], z)
                    mx[0] = max(mx[0], x); mx[1] = max(mx[1], y); mx[2] = max(mx[2], z)
                    n_v += 1
    if n_v == 0:
        return 1.0, (0.0, 0.0, 0.0)
    span = max(mx[0] - mn[0], mx[1] - mn[1], mx[2] - mn[2], 0.01)
    ctr = ((mn[0] + mx[0]) * 0.5, (mn[1] + mx[1]) * 0.5, (mn[2] + mx[2]) * 0.5)
    return span, ctr


def _map_bhashes_to_asset_names(
    graph: dict | None,
    target_bhashes: set[str],
) -> dict[str, set[str]]:
    """Map dependency bundle hashes to lowercase Texture2D/Mesh/AnimationClip asset names."""
    out: dict[str, set[str]] = {}
    if not target_bhashes:
        return out
    idx_jsonl = cfg.CACHE_DIR / "asset_map" / "oz_index_records.jsonl"
    if not idx_jsonl.is_file():
        return out
    ph_to_b = graph["ph_to_bundle"] if graph else {}
    meta = graph["bundle_meta"] if graph else ()
    n_bundles = graph["n_bundles"] if graph else 0
    mask64 = (1 << 64) - 1

    with idx_jsonl.open("r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            if not any(t in line for t in ('"Texture2D"', '"Mesh"', '"AnimationClip"', '"Material"')):
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue
            ty = rec.get("type") or ""
            if ty not in ("Texture2D", "Mesh", "AnimationClip", "Material"):
                continue
            nm = str(rec.get("name") or "").strip().lower()
            if not nm:
                continue
            key_s = str(rec.get("key") or "").strip()
            if not key_s:
                continue
            matched_bh = ""
            if key_s in target_bhashes:
                matched_bh = key_s
            elif ph_to_b:
                try:
                    bi = ph_to_b.get(int(key_s) & mask64)
                    if bi is not None and bi < n_bundles:
                        cand_bh = str(meta[bi][1])
                        if cand_bh in target_bhashes:
                            matched_bh = cand_bh
                except ValueError:
                    pass
            if matched_bh:
                out.setdefault(matched_bh, set()).add(nm)
    return out


def _collect_dir_materials(search_dir: Path) -> list[dict]:
    """Parse all VFX Material JSONs in `search_dir` once for pooled filtering."""
    mats: list[dict] = []
    seen: set[str] = set()
    for jp in sorted(search_dir.rglob("*.json")):
        if jp.parent.name not in ("Materials", "Material") and not jp.stem.lower().startswith("eff_"):
            continue
        try:
            mjson = json.loads(jp.read_text(encoding="utf-8", errors="ignore"))
        except Exception:
            continue
        if not isinstance(mjson, dict) or "m_SavedProperties" not in mjson:
            continue
        parsed_mat = parse_vfx_material_json(mjson, jp.stem)
        mkey = parsed_mat["name"].lower()
        if mkey in seen:
            continue
        seen.add(mkey)
        parsed_mat["_stem_low"] = jp.stem.lower()
        mats.append(parsed_mat)
    return mats


def _build_vfx_bundle_from_dirs(
    eff_name: str,
    eff_dir: Path,
    raw_dir: Path,
    dep_dir: Path,
    allowed_names: set[str] | None = None,
    preparsed_dep_mats: list[dict] | None = None,
    allow_unfiltered_dep_fallback: bool = True,
) -> dict:
    """Assemble `vfx_bundle.json` and copy/dedup filtered textures, meshes, and anims into `eff_dir`."""
    tex_dir = eff_dir / "textures"
    mesh_dir = eff_dir / "meshes"
    anim_dir = eff_dir / "anims"
    tex_dir.mkdir(parents=True, exist_ok=True)
    mesh_dir.mkdir(parents=True, exist_ok=True)
    anim_dir.mkdir(parents=True, exist_ok=True)

    filter_active = bool(allowed_names)
    eff_tokens = {
        tok for tok in re.split(r"[_-]+", eff_name.lower())
        if len(tok) >= 4 and tok not in ("eff", "attack", "mainstory", "skill", "trail", "flash", "loop")
    }

    # 1. Select relevant Material JSONs (all from raw_dir; filtered from dep_dir)
    raw_mats = _collect_dir_materials(raw_dir)
    dep_mats = preparsed_dep_mats if preparsed_dep_mats is not None else _collect_dir_materials(dep_dir)
    mat_list: list[dict] = []
    seen_mats: set[str] = set()
    ref_tex_names: set[str] = set()

    def _add_mat(parsed_mat: dict) -> None:
        mkey = parsed_mat["name"].lower()
        if mkey in seen_mats:
            return
        seen_mats.add(mkey)
        copy_mat = {k: v for k, v in parsed_mat.items() if k != "_stem_low"}
        mat_list.append(copy_mat)
        if copy_mat["diffuse_tex"]:
            ref_tex_names.add(copy_mat["diffuse_tex"].lower())
        if copy_mat["mask_tex"]:
            ref_tex_names.add(copy_mat["mask_tex"].lower())

    for rm in raw_mats:
        _add_mat(rm)

    for dm in dep_mats:
        if not filter_active:
            _add_mat(dm)
            continue
        dt = (dm.get("diffuse_tex") or "").lower()
        mt = (dm.get("mask_tex") or "").lower()
        st_l = (dm.get("_stem_low") or "").lower()
        if (dt and dt in allowed_names) or (mt and mt in allowed_names) or (st_l and st_l in allowed_names):
            _add_mat(dm)

    # Fallback if allowed_names didn't match any dep file
    fallback_tok_filter = False
    if filter_active and not mat_list and not any(
        p.stem.lower() in allowed_names
        for p in (*dep_dir.rglob("*.png"), *dep_dir.rglob("*.obj"))
    ):
        filter_active = False
        fallback_tok_filter = not allow_unfiltered_dep_fallback
        if allow_unfiltered_dep_fallback:
            for dm in dep_mats:
                _add_mat(dm)
        elif eff_tokens:
            for dm in dep_mats:
                dt = (dm.get("diffuse_tex") or "").lower()
                st_l = (dm.get("_stem_low") or "").lower()
                if any(t in dt or t in st_l for t in eff_tokens):
                    _add_mat(dm)

    allowed_tex = (set(allowed_names or ()) | ref_tex_names) if filter_active else set()
    allowed_assets = set(allowed_names or ()) if filter_active else set()

    def _dep_tex_wanted(stem_low: str) -> bool:
        if filter_active:
            return stem_low in allowed_tex
        if fallback_tok_filter and eff_tokens:
            return any(t in stem_low for t in eff_tokens)
        return not fallback_tok_filter

    def _dep_asset_wanted(stem_low: str) -> bool:
        if filter_active:
            return stem_low in allowed_assets
        if fallback_tok_filter and eff_tokens:
            return any(t in stem_low for t in eff_tokens)
        return not fallback_tok_filter

    # 2. Copy filtered textures, meshes, and anims cleanly
    tex_map: dict[str, str] = {}
    for p in sorted(raw_dir.rglob("*.png")):
        dst = tex_dir / p.name
        if not dst.exists():
            shutil.copy2(p, dst)
        tex_map[p.stem.lower()] = f"textures/{p.name}"
    for p in sorted(dep_dir.rglob("*.png")):
        if not _dep_tex_wanted(p.stem.lower()):
            continue
        dst = tex_dir / p.name
        if not dst.exists():
            shutil.copy2(p, dst)
        tex_map[p.stem.lower()] = f"textures/{p.name}"

    for m in mat_list:
        m["diffuse_rel"] = tex_map.get((m.get("diffuse_tex") or "").lower()) or ""
        m["mask_rel"] = tex_map.get((m.get("mask_tex") or "").lower()) or ""

    mesh_list: list[dict] = []
    seen_meshes: set[str] = set()
    for is_raw, op in [*[(True, p) for p in sorted(raw_dir.rglob("*.obj"))], *[(False, p) for p in sorted(dep_dir.rglob("*.obj"))]]:
        if not is_raw and not _dep_asset_wanted(op.stem.lower()):
            continue
        if op.name.lower() in seen_meshes:
            continue
        seen_meshes.add(op.name.lower())
        dst = mesh_dir / op.name
        if not dst.exists():
            shutil.copy2(op, dst)
        span, ctr = _parse_obj_bounds(dst)
        mesh_list.append({
            "name": op.stem,
            "obj": f"meshes/{op.name}",
            "span": round(span, 3),
            "center": [round(v, 3) for v in ctr],
        })

    anim_files: list[str] = []
    seen_anims: set[str] = set()
    for is_raw, ap in [*[(True, p) for p in sorted(raw_dir.rglob("*.anim"))], *[(False, p) for p in sorted(dep_dir.rglob("*.anim"))]]:
        if not is_raw and not _dep_asset_wanted(ap.stem.lower()):
            continue
        if ap.name.lower() in seen_anims:
            continue
        seen_anims.add(ap.name.lower())
        dst = anim_dir / ap.name
        if not dst.exists():
            shutil.copy2(ap, dst)
        anim_files.append(f"anims/{ap.name}")

    # Parse raw Transforms, ParticleSystems, ParticleSystemRenderers
    transforms: dict[int, dict] = {}
    td = raw_dir / "Transform"
    if td.is_dir():
        for dp in sorted(td.glob("*.dat")):
            tr = parse_unity_transform_raw(dp.read_bytes())
            if tr:
                transforms[tr["go_path_id"]] = tr

    renderers: dict[int, dict] = {}
    prd = raw_dir / "ParticleSystemRenderer"
    if prd.is_dir():
        for dp in sorted(prd.glob("*.dat")):
            pr = parse_particle_renderer_raw(dp.read_bytes())
            if pr and pr["enabled"]:
                renderers[pr["go_path_id"]] = pr

    emitters: list[dict] = []
    psd = raw_dir / "ParticleSystem"
    prefab_mats = [m for m in mat_list if m["diffuse_rel"] or m["tint"] != [1.0, 1.0, 1.0, 1.0]] or mat_list
    tex_rels = list(tex_map.values())
    visible_tex_rels = [t for t in tex_rels if not _is_utility_vfx_tex(Path(t).stem)] or tex_rels
    visible_mats = [
        m for m in prefab_mats
        if not (m.get("diffuse_rel") and _is_utility_vfx_tex(Path(m["diffuse_rel"]).stem))
    ] or prefab_mats

    black_bg_cache: dict[str, bool] = {}

    def _eff_blend_mode(mat_d: dict, trel: str) -> str:
        if mat_d.get("blend_mode") == "ADDITIVE":
            return "ADDITIVE"
        if trel:
            if trel not in black_bg_cache:
                black_bg_cache[trel] = _is_black_bg_opaque_png(eff_dir / trel)
            if black_bg_cache[trel]:
                return "ADDITIVE"
        return mat_d.get("blend_mode", "ADDITIVE")

    if psd.is_dir():
        for idx, dp in enumerate(sorted(psd.glob("*.dat"))):
            ps = parse_particle_system_raw(dp.read_bytes())
            if not ps:
                continue
            gpid = ps["go_path_id"]
            tr = transforms.get(gpid) or {}
            pr = renderers.get(gpid) or {}
            mat = visible_mats[idx % len(visible_mats)] if visible_mats else {}
            tex_rel = mat.get("diffuse_rel") or (visible_tex_rels[idx % len(visible_tex_rels)] if visible_tex_rels else "")
            if tex_rel and _is_utility_vfx_tex(Path(tex_rel).stem) and visible_tex_rels:
                tex_rel = visible_tex_rels[idx % len(visible_tex_rels)]
            tint = mat.get("tint") or ps["start_color"]
            # Combine start_color & material tint softly
            sc = ps["start_color"]
            combined_rgba = [
                round(min(1.0, max(0.05, sc[0] * tint[0])), 3),
                round(min(1.0, max(0.05, sc[1] * tint[1])), 3),
                round(min(1.0, max(0.05, sc[2] * tint[2])), 3),
                round(min(1.0, max(0.15, sc[3] * tint[3])), 3),
            ]
            lpos = list(tr.get("local_pos") or [0.0, 0.0, 0.0])
            if math.sqrt(sum(float(v) * float(v) for v in lpos[:3])) > 5.0:
                lpos = [0.0, 0.0, 0.0]
            rmode = int(pr.get("render_mode", 0))
            mesh_rel = ""
            if rmode == 4 and mesh_list:
                mesh_rel = mesh_list[idx % len(mesh_list)]["obj"]
            emitters.append({
                "id": dp.stem,
                "local_pos": lpos,
                "local_rot": tr.get("local_rot") or [0.0, 0.0, 0.0, 1.0],
                "local_scale": tr.get("local_scale") or [1.0, 1.0, 1.0],
                "duration": ps["length_in_sec"],
                "looping": ps["looping"],
                "start_lifetime": ps["start_lifetime"],
                "start_speed": ps["start_speed"],
                "start_size": round(max(0.08, min(0.75, float(ps["start_size"]))), 3),
                "color": combined_rgba,
                "emission_rate": round(min(18.0, float(ps["emission_rate"])), 3),
                "burst_count": ps["burst_count"],
                "shape_radius": ps["shape_radius"],
                "shape_angle": ps["shape_angle"],
                "gravity": ps["gravity"],
                "render_mode": rmode,
                "blend_mode": _eff_blend_mode(mat, tex_rel),
                "uv_scroll": mat.get("uv_scroll", [0.0, 0.0]),
                "texture": tex_rel,
                "mesh": mesh_rel,
            })

    # Fallback: mesh-only / decal VFX with no ParticleSystem or mesh assets in bundle
    mesh_render_items: list[dict] = []
    if mesh_list:
        for idx, me in enumerate(mesh_list):
            mat = visible_mats[idx % len(visible_mats)] if visible_mats else {}
            tex_rel = mat.get("diffuse_rel") or (visible_tex_rels[idx % len(visible_tex_rels)] if visible_tex_rels else "")
            if tex_rel and _is_utility_vfx_tex(Path(tex_rel).stem) and visible_tex_rels:
                tex_rel = visible_tex_rels[idx % len(visible_tex_rels)]
            mesh_render_items.append({
                "name": me["name"],
                "obj": me["obj"],
                "span": me["span"],
                "texture": tex_rel,
                "blend_mode": _eff_blend_mode(mat, tex_rel),
                "tint": mat.get("tint", [1.0, 0.85, 0.65, 0.85]),
                "uv_scroll": mat.get("uv_scroll", [0.4, 0.0]),
            })

    # If neither ParticleSystems nor Meshes were found, still synthesize a clean billboard flash/glow emitter from any textures
    if not emitters and not mesh_render_items and visible_tex_rels:
        mat = visible_mats[0] if visible_mats else {}
        trel0 = visible_tex_rels[0]
        emitters.append({
            "id": "FallbackGlow",
            "local_pos": [0.0, 0.0, 0.0],
            "local_rot": [0.0, 0.0, 0.0, 1.0],
            "local_scale": [1.0, 1.0, 1.0],
            "duration": 1.2,
            "looping": "loop" in eff_name.lower(),
            "start_lifetime": 0.65,
            "start_speed": 0.5,
            "start_size": 0.45,
            "color": mat.get("tint", [1.0, 0.85, 0.55, 0.85]),
            "emission_rate": 12.0,
            "burst_count": 4,
            "shape_radius": 0.15,
            "shape_angle": 30.0,
            "gravity": 0.0,
            "render_mode": 0,
            "blend_mode": _eff_blend_mode(mat, trel0),
            "uv_scroll": [0.0, 0.0],
            "texture": trel0,
            "mesh": "",
        })

    max_dur = 1.5
    for em in emitters:
        max_dur = max(max_dur, float(em.get("duration") or 1.5))

    bundle = {
        "name": eff_name,
        "duration": round(max_dur, 3),
        "looping": any(bool(em.get("looping")) for em in emitters) or ("loop" in eff_name.lower()),
        "emitters": emitters,
        "mesh_items": mesh_render_items,
        "materials": mat_list,
        "textures": sorted(set(tex_rels)),
        "anims": anim_files,
    }
    (eff_dir / "vfx_bundle.json").write_text(json.dumps(bundle, indent=2), encoding="utf-8")
    return bundle


def export_vfx_batch(
    eff_names: list[str],
    game_root: Path | None = None,
    out_root: Path | None = None,
    parsed_res: dict | None = None,
    force: bool = False,
    log_cb: LogCb | None = None,
) -> dict[str, Path]:
    """Export one or more `Eff_*` prefabs into `<out_root>/Effects/<name>/vfx_bundle.json`."""
    if not eff_names or not cfg.can_run_cli():
        return {}
    root = game_root or cfg.GAME_ROOT
    if not root:
        return {}
    files_root = cfg.resolve_files_root(Path(root))
    dest_root = effects_root(out_root)
    dest_root.mkdir(parents=True, exist_ok=True)

    eff_index = {e["name"]: e for e in find_vfx_prefabs("", limit=200_000)}
    result: dict[str, Path] = {}
    todo: list[dict] = []
    for nm in dict.fromkeys(n.strip() for n in eff_names if n and n.strip()):
        ed = dest_root / sanitize_name(nm)
        bj = ed / "vfx_bundle.json"
        if not force and bj.is_file():
            result[nm] = bj
            continue
        rec = eff_index.get(nm)
        if rec:
            todo.append(rec)

    if not todo:
        return result

    graph = parsed_res or load_res_dat_graph(Path(root))
    tmp = Path(tempfile.mkdtemp(prefix="oz_vfx_exp_"))
    env_base = cfg.build_cli_env()

    try:
        # 1. Extract Raw components from each prefab's exact root CAB (very fast!)
        raw_by_name: dict[str, Path] = {}
        dep_blks_all: set[str] = set()
        dep_bhashes_all: set[str] = set()
        bhashes_by_eff: dict[str, set[str]] = {}

        for rec in todo:
            nm = rec["name"]
            blk_p = _resolve_blk_path(files_root, rec["blk"])
            if blk_p is None:
                continue
            rdir = tmp / "raw" / sanitize_name(nm)
            rdir.mkdir(parents=True, exist_ok=True)
            env_cab = cfg.build_cli_env({"AS_CAB_FILTER": rec["cab"]} if rec["cab"] else None)
            cmd = cfg.build_cli_cmd([
                cfg.to_cli_path(blk_p),
                cfg.to_cli_path(rdir),
                "--game", "ZZZ",
                "--types", "GameObject", "Transform", "ParticleSystem", "ParticleSystemRenderer", "MeshRenderer", "MeshFilter",
                "--group_assets", "ByType",
                "--export_type", "Raw",
            ])
            subprocess.run(
                cmd, cwd=str(cfg.CLI_DIR), env=env_cab,
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90,
                **cfg.subprocess_no_window_kwargs(),
            )
            raw_by_name[nm] = rdir
            if graph is not None and rec.get("key"):
                blks_h, bh_h = collect_dep_bundles_hops(graph, path_hashes=[rec["key"]], hops=2)
                dep_blks_all.update(blks_h)
                bh_set = set(bh_h)
                dep_bhashes_all.update(bh_set)
                bhashes_by_eff[nm] = bh_set
            else:
                dep_blks_all.add(blk_p.name)

        # 2. Extract Material / Texture2D / Mesh / AnimationClip dependencies ONCE in a single pooled pass
        shared_dep_dir = tmp / "deps"
        shared_dep_dir.mkdir(parents=True, exist_ok=True)
        blk_paths = [_resolve_blk_path(files_root, b) for b in sorted(dep_blks_all)]
        valid_blks = [p for p in blk_paths if p is not None]
        if valid_blks:
            _emit(log_cb, f"Extracting VFX dependencies for {len(raw_by_name)} effect(s) from {len(valid_blks)} blk(s)...")
            blklist = tmp / "vfx_deps.blklist"
            blklist.write_text("\n".join(cfg.to_cli_path(p) for p in valid_blks), encoding="utf-8")
            extra_env = dict(env_base)
            if dep_bhashes_all:
                hfile = tmp / "vfx_hashes.txt"
                hfile.write_text("\n".join(sorted(dep_bhashes_all)), encoding="utf-8")
                extra_env["AS_CONTAINER_HASH_FILE"] = cfg.to_cli_path(hfile)
            cmd_dep = cfg.build_cli_cmd([
                cfg.to_cli_path(blklist),
                cfg.to_cli_path(shared_dep_dir),
                "--game", "ZZZ",
                "--types", "Material", "Texture2D", "Mesh", "AnimationClip",
                "--group_assets", "ByType",
                "--export_type", "Convert",
            ])
            subprocess.run(
                cmd_dep, cwd=str(cfg.CLI_DIR), env=extra_env,
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240,
                **cfg.subprocess_no_window_kwargs(),
            )

        # 3. Map each bundle hash to its own asset names & pre-parse shared Material JSONs once
        bh_to_names = _map_bhashes_to_asset_names(graph, dep_bhashes_all) if dep_bhashes_all else {}
        preparsed_dep_mats = _collect_dir_materials(shared_dep_dir)

        for rec in todo:
            nm = rec["name"]
            rdir = raw_by_name.get(nm)
            if rdir is None:
                continue
            ed = dest_root / sanitize_name(nm)
            ed.mkdir(parents=True, exist_ok=True)
            allowed_names: set[str] = set()
            for bh in bhashes_by_eff.get(nm, ()):
                allowed_names.update(bh_to_names.get(bh, ()))
            _build_vfx_bundle_from_dirs(
                nm,
                ed,
                rdir,
                shared_dep_dir,
                allowed_names=allowed_names or None,
                preparsed_dep_mats=preparsed_dep_mats,
                allow_unfiltered_dep_fallback=(len(todo) == 1),
            )
            result[nm] = ed / "vfx_bundle.json"
            _emit(log_cb, f"Exported VFX bundle: {nm}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    return result


def export_vfx_prefab(
    eff_name: str,
    game_root: Path | None = None,
    out_root: Path | None = None,
    force: bool = False,
    log_cb: LogCb | None = None,
) -> Path | None:
    """Export a single `Eff_*` prefab into `<out_root>/Effects/<name>/vfx_bundle.json`."""
    res = export_vfx_batch([eff_name], game_root=game_root, out_root=out_root, force=force, log_cb=log_cb)
    return res.get(eff_name)


def export_character_effects(
    char_name: str,
    char_dir: Path,
    game_root: Path | None = None,
    out_root: Path | None = None,
    max_effects: int = 24,
    log_cb: LogCb | None = None,
) -> Path | None:
    """Extract `AnimatorEventPattern_*_Effect` triggers + referenced `Eff_*` VFX bundles for a character."""
    if not cfg.can_run_cli():
        return None
    root = Path(game_root) if game_root else cfg.GAME_ROOT
    if not root:
        return None
    files_root = cfg.resolve_files_root(root)
    patterns = find_character_effect_patterns(char_name)
    if not patterns:
        _emit(log_cb, f"No AnimatorEventPattern_*_Effect entries indexed for {char_name}")
        return None

    char_dir = Path(char_dir)
    char_dir.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="oz_evpat_"))
    merged_events: dict[str, list[dict]] = {}
    eff_counts: dict[str, int] = {}

    try:
        for pat in patterns:
            blk_p = _resolve_blk_path(files_root, pat["blk"])
            if blk_p is None:
                continue
            od = tmp / sanitize_name(pat["name"])
            od.mkdir(parents=True, exist_ok=True)
            env = cfg.build_cli_env({"AS_CAB_FILTER": pat["cab"]} if pat.get("cab") else None)
            cmd = cfg.build_cli_cmd([
                cfg.to_cli_path(blk_p),
                cfg.to_cli_path(od),
                "--game", "ZZZ",
                "--types", "MonoBehaviour",
                "--names", pat["name"],
                "--group_assets", "ByType",
                "--export_type", "Raw",
            ])
            subprocess.run(
                cmd, cwd=str(cfg.CLI_DIR), env=env,
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90,
                **cfg.subprocess_no_window_kwargs(),
            )
            for dat in od.rglob("*.dat"):
                parsed = parse_animator_event_pattern_raw(dat.read_bytes())
                for st, trigs in parsed.items():
                    lst = merged_events.setdefault(st, [])
                    for tr in trigs:
                        lst.append(asdict(tr))
                        eff_counts[tr.effect_name] = eff_counts.get(tr.effect_name, 0) + 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    if not merged_events:
        _emit(log_cb, f"No effect triggers parsed from EventPatterns for {char_name}")
        return None

    # Prioritize core Attack/Trail/Flash/Slash/Aura effects up to max_effects
    def _eff_prio(nm: str) -> tuple[int, int, str]:
        nl = nm.lower()
        kind_rank = 0 if any(k in nl for k in ("trail", "slash", "weapon", "flash", "fire", "aura")) else (1 if "dust" in nl or "smoke" in nl else 2)
        return (kind_rank, -eff_counts.get(nm, 0), nl)

    top_effs = sorted(eff_counts.keys(), key=_eff_prio)[:max_effects]
    exported_map = export_vfx_batch(
        top_effs,
        game_root=root,
        out_root=out_root,
        log_cb=log_cb,
    )

    ev_json = {
        "character": char_name,
        "effects_root": str(effects_root(out_root)),
        "exported_effects": {k: str(v) for k, v in exported_map.items()},
        "states": merged_events,
    }
    out_path = char_dir / "effect_events.json"
    out_path.write_text(json.dumps(ev_json, indent=2), encoding="utf-8")
    _emit(log_cb, f"Saved {len(merged_events)} effect states ({len(exported_map)} VFX bundles) -> {out_path.name}")
    return out_path


def export_scene_effects(
    map_name: str,
    map_dir: Path,
    game_root: Path | None = None,
    out_root: Path | None = None,
    max_effects: int = 16,
    log_cb: LogCb | None = None,
) -> Path | None:
    """Extract `Eff_*` ambient/prop VFX prefabs matching a map/stage and write `scene_effects.json`."""
    if not cfg.can_run_cli():
        return None
    root = Path(game_root) if game_root else cfg.GAME_ROOT
    if not root:
        return None
    recs = find_scene_vfx_prefabs(map_name, limit=max_effects)
    if not recs:
        _emit(log_cb, f"No scene Eff_* prefabs indexed for {map_name}")
        return None

    eff_names = [r["name"] for r in recs]
    exported = export_vfx_batch(eff_names, game_root=root, out_root=out_root, log_cb=log_cb)
    entries = []
    for nm, bpath in exported.items():
        entries.append({
            "effect_name": nm,
            "bundle": str(bpath),
            "position": [0.0, 0.0, 0.0],
            "rotation": [0.0, 0.0, 0.0],
            "scale": [1.0, 1.0, 1.0],
            "loop": True,
        })
    map_dir = Path(map_dir)
    map_dir.mkdir(parents=True, exist_ok=True)
    out_path = map_dir / "scene_effects.json"
    out_path.write_text(
        json.dumps({"map": map_name, "effects_root": str(effects_root(out_root)), "items": entries}, indent=2),
        encoding="utf-8",
    )
    _emit(log_cb, f"Saved {len(entries)} scene effect(s) -> {out_path.name}")
    return out_path


# ---------------------------------------------------------------------------
# Deterministic Pure-Python Particle Simulator (safe for backward/forward scrub)
# ---------------------------------------------------------------------------

def _hash_u32(x: int) -> int:
    x = (x ^ 61) ^ (x >> 16)
    x = (x + (x << 3)) & 0xFFFFFFFF
    x = x ^ (x >> 4)
    x = (x * 0x27D4EB2D) & 0xFFFFFFFF
    x = x ^ (x >> 15)
    return x


def _rand01(seed: int) -> float:
    return (_hash_u32(seed) & 0xFFFFFF) / 16777216.0


def evaluate_emitter_particles(
    emitter: dict,
    local_t: float,
    seed: int = 1,
) -> list[tuple[tuple[float, float, float], tuple[float, float, float], float, tuple[float, float, float, float]]]:
    """Deterministically evaluate active particles `[((x,y,z), (vx,vy,vz), size, (r,g,b,a)), ...]` at `local_t`."""
    if local_t < 0.0:
        return []
    duration = max(0.1, float(emitter.get("duration") or 1.5))
    looping = bool(emitter.get("looping", True))
    if not looping and local_t > duration + float(emitter.get("start_lifetime") or 0.6):
        return []

    life = max(0.08, float(emitter.get("start_lifetime") or 0.6))
    rate = max(1.0, min(60.0, float(emitter.get("emission_rate") or 16.0)))
    burst = max(0, min(32, int(emitter.get("burst_count") or 0)))
    spd = float(emitter.get("start_speed") or 0.8)
    base_sz = max(0.03, float(emitter.get("start_size") or 0.25))
    col = emitter.get("color") or [1.0, 1.0, 1.0, 0.85]
    r0, g0, b0, a0 = float(col[0]), float(col[1]), float(col[2]), float(col[3])
    rad = max(0.0, float(emitter.get("shape_radius") or 0.12))
    ang_rad = math.radians(max(1.0, min(175.0, float(emitter.get("shape_angle") or 25.0))))
    grav = float(emitter.get("gravity") or 0.0)
    lp = emitter.get("local_pos") or [0.0, 0.0, 0.0]
    ls = emitter.get("local_scale") or [1.0, 1.0, 1.0]
    ox, oy, oz = float(lp[0]), float(lp[1]), float(lp[2])
    s_mul = max(0.1, min(4.0, (abs(float(ls[0])) + abs(float(ls[1])) + abs(float(ls[2]))) / 3.0))

    spawns: list[tuple[float, int]] = []
    # Continuous spawns over sliding window [local_t - life, local_t]
    dt_step = 1.0 / rate
    t_win_start = max(0.0, local_t - life)
    idx0 = max(0, int(math.floor(t_win_start / dt_step)))
    idx1 = int(math.floor(local_t / dt_step))
    max_total_t = duration if not looping else 1e9
    for idx in range(idx0, min(idx1 + 1, idx0 + 64)):
        ts = idx * dt_step
        if ts <= max_total_t and ts <= local_t and (local_t - ts) <= life:
            spawns.append((ts, idx * 97 + seed * 131))
    # Burst spawns at loop boundaries
    if burst > 0:
        cycle = int(local_t // duration) if looping else 0
        for cy in range(max(0, cycle - 1), cycle + 1):
            tb = cy * duration
            if 0.0 <= local_t - tb <= life:
                for bi in range(burst):
                    spawns.append((tb, 50_000 + cy * 313 + bi * 29 + seed * 17))

    out: list[tuple[tuple[float, float, float], tuple[float, float, float], float, tuple[float, float, float, float]]] = []
    for ts, pid in spawns:
        age = local_t - ts
        u = age / life
        if not (0.0 <= u <= 1.0):
            continue
        phi = _rand01(pid + 1) * 2.0 * math.pi
        rr = math.sqrt(_rand01(pid + 2)) * rad
        tilt = _rand01(pid + 3) * ang_rad
        v_mag = spd * (0.65 + 0.70 * _rand01(pid + 4))
        sz = base_sz * s_mul * (0.7 + 0.6 * _rand01(pid + 5)) * (0.55 + 0.75 * math.sin(u * math.pi))

        sx0 = ox + rr * math.cos(phi)
        sy0 = oy
        sz0 = oz + rr * math.sin(phi)
        vx = math.sin(tilt) * math.cos(phi) * v_mag
        vy = math.cos(tilt) * v_mag
        vz = math.sin(tilt) * math.sin(phi) * v_mag

        px = sx0 + vx * age
        py = sy0 + vy * age - 0.5 * grav * age * age
        pz = sz0 + vz * age
        fade = math.sin(min(1.0, max(0.0, u)) * math.pi) ** 0.75
        out.append(((px, py, pz), (vx, vy - grav * age, vz), sz, (r0, g0, b0, a0 * fade)))
    return out
