"""Unity Light, Transform hierarchy, and RenderSettings extractor for ZZZ maps."""
from __future__ import annotations

import json
import math
import subprocess
import tempfile
from pathlib import Path
import struct

from . import config as cfg
from . import vfx
from .indexer import load_oz_map_index


def _emit(log_cb, msg: str) -> None:
    if log_cb is not None:
        log_cb(msg)


def _quat_to_mat3(q: list[float] | tuple[float, ...]) -> list[list[float]]:
    """Convert xyzw quaternion to 3x3 rotation matrix."""
    x, y, z, w = float(q[0]), float(q[1]), float(q[2]), float(q[3])
    n = math.sqrt(x * x + y * y + z * z + w * w)
    if n > 1e-8:
        x /= n
        y /= n
        z /= n
        w /= n
    else:
        x = y = z = 0.0
        w = 1.0
    xx, yy, zz = x * x, y * y, z * z
    xy, xz, yz = x * y, x * z, y * z
    wx, wy, wz = w * x, w * y, w * z
    return [
        [1.0 - 2.0 * (yy + zz), 2.0 * (xy - wz), 2.0 * (xz + wy)],
        [2.0 * (xy + wz), 1.0 - 2.0 * (xx + zz), 2.0 * (yz - wx)],
        [2.0 * (xz - wy), 2.0 * (yz + wx), 1.0 - 2.0 * (xx + yy)],
    ]


def _trs_unity_mat4(
    pos: list[float] | tuple[float, ...],
    rot_xyzw: list[float] | tuple[float, ...],
    scale: list[float] | tuple[float, ...],
) -> list[list[float]]:
    """Build 4x4 local TRS matrix in Unity coordinates."""
    r3 = _quat_to_mat3(rot_xyzw)
    sx, sy, sz = float(scale[0]), float(scale[1]), float(scale[2])
    return [
        [r3[0][0] * sx, r3[0][1] * sy, r3[0][2] * sz, float(pos[0])],
        [r3[1][0] * sx, r3[1][1] * sy, r3[1][2] * sz, float(pos[1])],
        [r3[2][0] * sx, r3[2][1] * sy, r3[2][2] * sz, float(pos[2])],
        [0.0, 0.0, 0.0, 1.0],
    ]


def _mat4_mul(a: list[list[float]], b: list[list[float]]) -> list[list[float]]:
    return [
        [
            a[i][0] * b[0][j] + a[i][1] * b[1][j] + a[i][2] * b[2][j] + a[i][3] * b[3][j]
            for j in range(4)
        ]
        for i in range(4)
    ]


def parse_unity_light_raw(data: bytes) -> dict | None:
    """Parse a raw Unity `Light` component `.dat` buffer into normalized light metadata."""
    if len(data) < 56:
        return None
    _go_fid, go_pid = struct.unpack_from("<iq", data, 0)
    enabled = bool(data[12])
    if not enabled:
        return None
    ltype_i, _shape_i = struct.unpack_from("<2i", data, 16)
    r, g, b, _a, intensity, rng, spot_angle = struct.unpack_from("<7f", data, 24)
    if not all(math.isfinite(v) for v in (r, g, b, intensity, rng, spot_angle)):
        return None
    if intensity <= 0.01 or (r + g + b) < 0.01:
        return None
    ltype = {0: "spot", 1: "directional", 2: "point", 3: "area"}.get(ltype_i, "point")
    r_c = max(0.0, min(2.0, float(r)))
    g_c = max(0.0, min(2.0, float(g)))
    b_c = max(0.0, min(2.0, float(b)))
    inten_c = max(0.05, min(50.0, float(intensity)))
    rng_c = max(0.25, min(250.0, float(rng)))
    spot_c = max(5.0, min(175.0, float(spot_angle)))
    return {
        "go_path_id": int(go_pid),
        "type": ltype,
        "color": [round(r_c, 3), round(g_c, 3), round(b_c, 3)],
        "intensity": round(inten_c, 3),
        "range": round(rng_c, 3),
        "spot_angle": round(spot_c, 2),
    }


def parse_unity_render_settings_raw(data: bytes) -> dict:
    """Extract ambient sky/ground colors and fog parameters from a Unity `RenderSettings` `.dat`."""
    res: dict = {
        "ambient_sky": [0.55, 0.62, 0.75],
        "ambient_ground": [0.22, 0.24, 0.28],
        "fog_enabled": False,
        "fog_color": [0.5, 0.5, 0.5],
    }
    if len(data) < 0x54:
        return res

    def _valid_rgb(vals: tuple[float, float, float]) -> bool:
        return all(math.isfinite(x) and 0.0 <= x <= 2.0 for x in vals) and sum(vals) > 0.02

    # Unity serialized RenderSettings header:
    # 0x00 m_Fog(bool+3pad), 0x04 m_FogColor(4f), 0x14 m_FogMode(i), 0x18 density, 0x1c start, 0x20 end,
    # 0x24 m_AmbientSkyColor(4f), 0x34 m_AmbientEquatorColor(4f), 0x44 m_AmbientGroundColor(4f)
    res["fog_enabled"] = bool(data[0] & 1)
    fog_rgb = struct.unpack_from("<3f", data, 0x04)
    if _valid_rgb(fog_rgb):
        res["fog_color"] = [round(min(1.0, max(0.0, float(v))), 3) for v in fog_rgb]
    sky_rgb = struct.unpack_from("<3f", data, 0x24)
    if _valid_rgb(sky_rgb):
        res["ambient_sky"] = [round(min(1.5, max(0.0, float(v))), 3) for v in sky_rgb]
    grd_rgb = struct.unpack_from("<3f", data, 0x44)
    if _valid_rgb(grd_rgb):
        res["ambient_ground"] = [round(min(1.5, max(0.0, float(v))), 3) for v in grd_rgb]
    return res


def resolve_transform_world(
    go_pid: int,
    tr_by_go: dict[int, dict],
    tr_by_pid: dict[int, dict],
) -> tuple[list[float], list[float]] | None:
    """Resolve `(pos_gltf, dir_gltf)` for a GameObject PathID via its Unity Transform parent chain."""
    cur = tr_by_go.get(go_pid)
    if cur is None:
        return None
    chain: list[dict] = []
    seen: set[int] = set()
    node: dict | None = cur
    for _ in range(64):
        if node is None:
            break
        chain.append(node)
        fpid = int(node.get("father_path_id") or 0)
        if fpid == 0 or fpid in seen:
            break
        seen.add(fpid)
        node = tr_by_pid.get(fpid)
    if not chain:
        return None

    world: list[list[float]] = [
        [1.0, 0.0, 0.0, 0.0],
        [0.0, 1.0, 0.0, 0.0],
        [0.0, 0.0, 1.0, 0.0],
        [0.0, 0.0, 0.0, 1.0],
    ]
    for tnode in reversed(chain):
        lpos = tnode.get("local_pos") or (0.0, 0.0, 0.0)
        lrot = tnode.get("local_rot") or (0.0, 0.0, 0.0, 1.0)
        lscl = tnode.get("local_scale") or (1.0, 1.0, 1.0)
        world = _mat4_mul(world, _trs_unity_mat4(lpos, lrot, lscl))

    ux, uy, uz = float(world[0][3]), float(world[1][3]), float(world[2][3])
    if not all(math.isfinite(v) for v in (ux, uy, uz)):
        return None
    fx, fy, fz = float(world[0][2]), float(world[1][2]), float(world[2][2])
    fn = math.sqrt(fx * fx + fy * fy + fz * fz)
    if fn > 1e-6:
        fx /= fn
        fy /= fn
        fz /= fn
    else:
        fx, fy, fz = 0.0, -1.0, 0.0
    pos_gltf = [round(-ux, 4), round(uy, 4), round(uz, 4)]
    dir_gltf = [round(-fx, 4), round(fy, 4), round(fz, 4)]
    return pos_gltf, dir_gltf


def _collect_lights_from_asset_dir(
    asset_dir: Path,
    dir_lights_out: list[dict],
    local_lights_out: list[dict],
    render_settings_out: list[dict],
) -> None:
    """Parse Transform, Light, and RenderSettings `.dat` files from a single extracted folder."""
    tr_dir = asset_dir / "Transform"
    lt_dir = asset_dir / "Light"
    rs_dir = asset_dir / "RenderSettings"

    if rs_dir.is_dir():
        for rf in sorted(rs_dir.glob("*.dat"))[:1]:
            try:
                render_settings_out.append(parse_unity_render_settings_raw(rf.read_bytes()))
            except OSError:
                pass

    if not lt_dir.is_dir() or not tr_dir.is_dir():
        return

    trs: list[tuple[int, dict]] = []
    tr_by_go: dict[int, dict] = {}
    ref_pids: set[int] = set()
    for tf in tr_dir.glob("*.dat"):
        try:
            tr = vfx.parse_unity_transform_raw(tf.read_bytes())
        except OSError:
            continue
        if not tr:
            continue
        tr_by_go[tr["go_path_id"]] = tr
        num = 0
        if "#" in tf.stem:
            try:
                num = int(tf.stem.rsplit("#", 1)[1])
            except ValueError:
                num = 0
        trs.append((num, tr))
        for cid in tr.get("children_path_ids") or ():
            if cid:
                ref_pids.add(int(cid))
        if tr.get("father_path_id"):
            ref_pids.add(int(tr["father_path_id"]))

    tr_by_pid: dict[int, dict] = {}
    if trs:
        trs.sort(key=lambda pair: pair[0])
        deltas: list[int] = [0]
        if ref_pids and (max(ref_pids) - min(ref_pids)) <= max(len(trs) * 8, 256):
            d0 = trs[0][0] - min(ref_pids)
            d1 = trs[-1][0] - max(ref_pids)
            cand_d = set(range(d0 - 8, d0 + 9)) | set(range(d1 - 4, d1 + 5)) | {0}
            deltas = sorted(cand_d)
        best_d, best_ok, best_bad = 0, -1, 10**9
        for d in deltas:
            cand = {num - d: tr for num, tr in trs if num}
            ok = bad = 0
            for pid, tr in cand.items():
                fp = tr.get("father_path_id") or 0
                if fp and fp in cand:
                    if pid in (cand[fp].get("children_path_ids") or ()):
                        ok += 1
                    else:
                        bad += 1
            if (ok - bad, ok) > (best_ok - best_bad, best_ok):
                best_d, best_ok, best_bad = d, ok, bad
        if best_ok > best_bad * 2 or (best_ok == 0 and best_bad == 0):
            tr_by_pid = {num - best_d: tr for num, tr in trs if num}

    for lf in sorted(lt_dir.glob("*.dat")):
        try:
            parsed = parse_unity_light_raw(lf.read_bytes())
        except OSError:
            continue
        if not parsed:
            continue
        resolved = resolve_transform_world(parsed["go_path_id"], tr_by_go, tr_by_pid)
        if resolved is None:
            continue
        pos_gltf, dir_gltf = resolved
        if parsed["type"] != "directional" and max(abs(float(v)) for v in pos_gltf) > 10000.0:
            continue
        item = {
            "type": parsed["type"],
            "pos": pos_gltf,
            "dir": dir_gltf,
            "color": parsed["color"],
            "intensity": parsed["intensity"],
            "range": parsed["range"],
            "spot_angle": parsed["spot_angle"],
        }
        if parsed["type"] == "directional":
            dir_lights_out.append(item)
        else:
            local_lights_out.append(item)


def extract_map_lights(
    map_name: str,
    map_dir: Path,
    game_root: Path | None = None,
    max_lights: int = 512,
    log_cb=None,
) -> Path | None:
    """Extract Unity `Light` & `RenderSettings` from map `.blk`s into `<map_dir>/scene_lights.json`."""
    if not cfg.can_run_cli():
        return None
    root = Path(game_root) if game_root else cfg.GAME_ROOT
    if not root:
        return None
    files_root = cfg.resolve_files_root(root)
    maps_idx = load_oz_map_index()
    entry = maps_idx.get(map_name)
    if entry is None:
        ci = next((k for k in maps_idx if k.lower() == map_name.lower()), None)
        if ci is not None:
            map_name = ci
            entry = maps_idx[ci]
    if not isinstance(entry, dict):
        _emit(log_cb, f"Map '{map_name}' not found in OZ map index.")
        return None

    # Collect (blk_path, cab_name, group_mode) extraction targets without PathID collisions.
    targets: list[tuple[Path, str, str]] = []
    seen_targets: set[tuple[Path, str]] = set()

    def _add_target(blk_ref: str, cab: str, group_mode: str) -> None:
        if not blk_ref:
            return
        bp = cfg.resolve_blk_path(root, blk_ref)
        if bp is None or not bp.is_file():
            bp_alt = files_root / "Blocks" / Path(str(blk_ref).replace("\\", "/")).name
            bp = bp_alt if bp_alt.is_file() else None
        if bp is None or not bp.is_file():
            return
        key = (bp.resolve(), cab)
        if key not in seen_targets:
            seen_targets.add(key)
            targets.append((bp, cab, group_mode))

    bs = entry.get("base_scene")
    if isinstance(bs, dict):
        _add_target(str(bs.get("blk") or ""), str(bs.get("cab") or ""), "ByType")
    for es in entry.get("extra_scenes") or ():
        if isinstance(es, dict):
            _add_target(str(es.get("blk") or ""), str(es.get("cab") or ""), "ByType")

    st = entry.get("streaming")
    if isinstance(st, dict):
        st_blks = [str(b) for b in (st.get("blks") or ()) if b]
        st_cabs = [str(c) for c in (st.get("cabs") or ()) if c]
        if len(st_blks) == len(st_cabs) and st_blks:
            for b, c in list(zip(st_blks, st_cabs))[:8]:
                _add_target(b, c, "ByType")
        else:
            for b in st_blks[:8]:
                _add_target(b, "", "BySource")

    if not targets:
        _emit(log_cb, f"No resolvable .blk files for map {map_name} lighting.")
        return None

    _emit(log_cb, f"Extracting map lights for {map_name} across {len(targets)} scene source(s)...")
    dir_lights: list[dict] = []
    local_lights: list[dict] = []
    render_settings_list: list[dict] = []

    with tempfile.TemporaryDirectory(prefix="oz_lights_") as td:
        tmp = Path(td)
        for idx, (bp, cab, gmode) in enumerate(targets):
            out_sub = tmp / f"s_{idx}"
            out_sub.mkdir(parents=True, exist_ok=True)
            env = cfg.build_cli_env({"AS_CAB_FILTER": cab} if cab else None)
            cmd = cfg.build_cli_cmd([
                cfg.to_cli_path(bp),
                cfg.to_cli_path(out_sub),
                "--game", "ZZZ",
                "--types", "Light", "Transform", "RenderSettings",
                "--group_assets", gmode,
                "--export_type", "Raw",
            ])
            try:
                subprocess.run(
                    cmd,
                    cwd=str(cfg.CLI_DIR),
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=90,
                    **cfg.subprocess_no_window_kwargs(),
                )
            except Exception as exc:
                _emit(log_cb, f"WARN light extract {bp.name}: {exc}")
                continue

            if gmode == "ByType":
                _collect_lights_from_asset_dir(out_sub, dir_lights, local_lights, render_settings_list)
            else:
                if (out_sub / "Light").is_dir():
                    _collect_lights_from_asset_dir(out_sub, dir_lights, local_lights, render_settings_list)
                for cab_dir in sorted(out_sub.iterdir()):
                    if cab_dir.is_dir() and cab_dir.name not in ("Light", "Transform", "RenderSettings"):
                        _collect_lights_from_asset_dir(cab_dir, dir_lights, local_lights, render_settings_list)

    if not dir_lights and not local_lights and not render_settings_list:
        _emit(log_cb, f"No Unity lights found in {map_name}.")
        return None

    # Deduplicate spatial overlaps while keeping strongest lights
    local_lights.sort(key=lambda l: -(float(l["intensity"]) * min(float(l["range"]), 30.0)))
    dedup_local: list[dict] = []
    seen_pos: set[tuple[int, int, int, str]] = set()
    for lt in local_lights:
        px, py, pz = lt["pos"]
        pkey = (round(px * 4.0), round(py * 4.0), round(pz * 4.0), lt["type"])
        if pkey in seen_pos:
            continue
        seen_pos.add(pkey)
        dedup_local.append(lt)
        if len(dedup_local) >= max_lights:
            break

    dedup_dir: list[dict] = []
    if dir_lights:
        dir_lights.sort(key=lambda l: -float(l["intensity"]))
        dedup_dir = dir_lights[:4]

    all_pts = [lt["pos"] for lt in dedup_local if "pos" in lt]
    if all_pts:
        def _pct(vals: list[float], q: float) -> float:
            k = (len(vals) - 1) * (q / 100.0)
            f = math.floor(k)
            c = min(len(vals) - 1, f + 1)
            return vals[f] + (vals[c] - vals[f]) * (k - f)

        bmin: list[float] = []
        bmax: list[float] = []
        for axis in range(3):
            col = sorted(float(p[axis]) for p in all_pts)
            if len(col) >= 10:
                bmin.append(_pct(col, 5.0))
                bmax.append(_pct(col, 95.0))
            else:
                bmin.append(col[0])
                bmax.append(col[-1])
        ctr = [(bmin[a] + bmax[a]) * 0.5 for a in range(3)]
        rad = math.sqrt(sum((bmax[a] - bmin[a]) ** 2 for a in range(3))) * 0.5
        bounds = {
            "min": [round(float(v), 3) for v in bmin],
            "max": [round(float(v), 3) for v in bmax],
            "center": [round(float(v), 3) for v in ctr],
            "radius": round(max(rad, 1.0), 3),
        }
    else:
        bounds = {"min": [0.0, 0.0, 0.0], "max": [0.0, 0.0, 0.0], "center": [0.0, 0.0, 0.0], "radius": 1.0}

    rs_merged = render_settings_list[0] if render_settings_list else parse_unity_render_settings_raw(b"")
    doc = {
        "map": map_name,
        "render_settings": rs_merged,
        "directional": dedup_dir,
        "lights": dedup_local,
        "bounds": bounds,
    }
    map_dir = Path(map_dir)
    map_dir.mkdir(parents=True, exist_ok=True)
    out_p = map_dir / "scene_lights.json"
    out_p.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    _emit(
        log_cb,
        f"Saved map lights -> {out_p} ({len(dedup_dir)} directional, {len(dedup_local)} local lights)",
    )
    return out_p
