"""Batch and pipeline exporters for characters, animations, maps, fonts, assets, and audio."""
from __future__ import annotations

import concurrent.futures
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Sequence

from . import cdn_downloader
from . import config as cfg
from .containers import extract_bnk_wems, parse_akpk
from .indexer import (
    _emit,
    _retarget_cab_map_base,
    extract_english_textmap,
    find_english_textmap_blk,
    load_blk_bundle_hashes,
    load_character_index,
    load_curated_map_index,
    load_font_blocks,
    load_oz_character_index,
    load_oz_entities_index,
    load_oz_map_index,
    load_oz_media_index,
    load_shader_blocks,
    load_stage_index,
    load_stage_texture_blocks_for_dir,
    load_wwise_mapper,
    resolve_material_textures,
    sync_ondemand_blks_index,
)

_ACTIVE_PROCS_LOCK = threading.Lock()
_ACTIVE_PROCS: set[subprocess.Popen] = set()
_EXPORT_CANCEL = threading.Event()


def reset_export_cancel() -> None:
    """Clear any previous cooperative export cancellation signal."""
    _EXPORT_CANCEL.clear()


def is_export_cancelled() -> bool:
    """Return True if an active GUI/batch export has been cancelled."""
    return _EXPORT_CANCEL.is_set()


def cancel_active_exports() -> None:
    """Signal cooperative cancellation and terminate active exporter subprocesses."""
    _EXPORT_CANCEL.set()
    with _ACTIVE_PROCS_LOCK:
        procs = list(_ACTIVE_PROCS)
    for proc in procs:
        try:
            if proc.poll() is None:
                proc.terminate()
        except Exception:
            pass


def run_streaming_cmd(cmd: list[str], cwd: Path | None = None, env: dict | None = None, log_cb=None) -> int:
    if _EXPORT_CANCEL.is_set():
        _emit(log_cb, "[Cancelled] Export stopped before running command.")
        return 130
    _emit(log_cb, f"$ {' '.join(cmd)}")
    proc = subprocess.Popen(
        cmd,
        cwd=str(cwd) if cwd else None,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        **cfg.subprocess_no_window_kwargs(),
    )
    with _ACTIVE_PROCS_LOCK:
        _ACTIVE_PROCS.add(proc)
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            _emit(log_cb, line.rstrip("\n"))
            if _EXPORT_CANCEL.is_set():
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                _emit(log_cb, "[Cancelled] Subprocess terminated by user.")
                return 130
        rc = proc.wait()
        return 130 if _EXPORT_CANCEL.is_set() else rc
    finally:
        with _ACTIVE_PROCS_LOCK:
            _ACTIVE_PROCS.discard(proc)


def export_blk_asset_types(
    source_path: Path,
    out_dir: Path,
    types: list[str],
    export_mode: str = "Convert",
    name_filter: str = "",
    log_cb=None,
    map_op: str = "",
    map_name: str = "",
    diffuse_only: bool = False,
    skip_proxies: bool = False,
    stage_tokens: str = "",
    container_hash_file: Path | None = None,
    cab_filter: str = "",
    extra_cabs: str = "",
    group_assets: str = "ByType",
    skip_animations: bool = False,
) -> int:
    if not source_path.exists():
        raise FileNotFoundError(f"Source path not found: {source_path}")
    if export_mode == "Raw" and not cfg.CLI_EXE.exists():
        out_dir.mkdir(parents=True, exist_ok=True)
        blks = [source_path] if source_path.is_file() else sorted(source_path.rglob("*.blk"))
        if not blks:
            raise FileNotFoundError(f"No .blk files found under {source_path}")
        for b in blks:
            shutil.copy2(b, out_dir / b.name)
        _emit(log_cb, f"Copied {len(blks)} raw .blk container(s) -> {out_dir}")
        return 0
    if not cfg.CLI_EXE.exists() or not cfg.can_run_cli():
        try:
            from . import tools

            tools.ensure_extractor_tools(log_cb=log_cb)
        except Exception as exc:
            _emit(log_cb, f"[WARN] Automatic tool setup attempt finished with note: {exc}")
    if not cfg.CLI_EXE.exists():
        raise FileNotFoundError(f"AnimeStudio.CLI.exe not found at {cfg.CLI_EXE}")
    if not cfg.can_run_cli():
        raise FileNotFoundError("wine executable not found (install Wine via Tools & Dependencies or `openzenless setup-tools --wine`)")
    out_dir.mkdir(parents=True, exist_ok=True)
    extra_env: dict[str, str] = {}
    if diffuse_only:
        extra_env["AS_DIFFUSE_ONLY"] = "1"
    if skip_proxies:
        extra_env["AS_SKIP_PROXIES"] = "1"
    if stage_tokens:
        extra_env["AS_STAGE_TOKENS"] = stage_tokens
    if container_hash_file is not None:
        extra_env["AS_CONTAINER_HASH_FILE"] = cfg.to_cli_path(container_hash_file)
    if cab_filter:
        extra_env["AS_CAB_FILTER"] = cab_filter
    if extra_cabs:
        extra_env["AS_EXTRA_CABS"] = extra_cabs
    if skip_animations:
        extra_env["AS_SKIP_ANIMATIONS"] = "1"
    env = cfg.build_cli_env(extra_env)
    cmd = cfg.build_cli_cmd([
        cfg.to_cli_path(source_path),
        cfg.to_cli_path(out_dir),
        "--game", "ZZZ",
        "--types", *types,
        "--group_assets", group_assets or "ByType",
        "--export_type", export_mode,
    ])
    if map_op and map_name:
        cmd.extend(["--map_op", map_op, "--map_name", map_name])
    if name_filter.strip():
        cmd.extend(["--names", name_filter.strip()])
    return run_streaming_cmd(cmd, cwd=cfg.CLI_DIR, env=env, log_cb=log_cb)


_CHAR_PART_TOKENS = (
    "Ani", "Body", "Face", "Hair", "Eye", "Eyes", "Model", "ModelAvatar",
    "UI", "Weapon", "Cloth", "Skin", "Skill", "Common", "Effect", "NPC",
    "Player", "Story", "Timeline", "Mat", "Tex", "Mesh", "LOD", "Pose",
    "Show", "Walk", "Run", "Attack", "Idle", "Evade", "Switch", "QTE",
    "Ult", "Hit", "Die", "Gal", "Lobby", "Quest", "Cutscene", "Cam",
    "Camera", "Bone", "Rig", "Head", "Tail", "Wing", "Wings", "Hat",
    "Cape", "Coat", "Dress", "Shoe", "Shoes", "Glove", "Gloves",
    "Accessory", "Acc", "Prop", "Sticker", "Icon", "Portrait", "Card",
    "Bust", "Half", "Full", "Avatar", "Default", "Bip001", "Root",
)


def _char_base_short(char_name: str) -> str:
    parts = char_name.split("_")
    if char_name.startswith("Avatar_") and len(parts) >= 4:
        return "_".join(parts[3:])
    return char_name


def _char_short_name(char_name: str, all_chars=None) -> str:
    short = _char_base_short(char_name)
    neg_parts = []
    if all_chars:
        prefix = short + "_"
        for other in all_chars:
            other_short = _char_base_short(other)
            if other_short.startswith(prefix):
                sub = other_short[len(prefix):]
                if sub:
                    neg_parts.append(f"_{re.escape(sub)}(?:$|_)")
    neg = f"(?!{'|'.join(sorted(set(neg_parts)))})" if neg_parts else ""
    if "_" not in short:
        parts_pat = "|".join(_CHAR_PART_TOKENS)
        return f"(?:^|_){re.escape(short)}{neg}(?=$|_(?:{parts_pat})(?:$|_))"
    return f"(?:^|_){re.escape(short)}{neg}(?:$|_)"


def _zzz_cab_map_exists() -> bool:
    return (cfg.CLI_DIR / "Maps" / "ZZZ.bin").is_file()


def export_blks_batch(
    blk_paths: list[Path],
    out_dir: Path,
    types: list[str],
    export_mode: str = "Convert",
    name_filter: str = "",
    log_cb=None,
    use_cab_map: bool | None = None,
    diffuse_only: bool = False,
    skip_proxies: bool = False,
    stage_tokens: str = "",
    container_hash_file: Path | None = None,
    cab_filter: str = "",
    extra_cabs: str = "",
    group_assets: str = "ByType",
    skip_animations: bool = False,
) -> int:
    if not blk_paths:
        return 0
    cab_active = _zzz_cab_map_exists() if use_cab_map is None else (use_cab_map and _zzz_cab_map_exists())
    map_op = "CABMap" if cab_active else ""
    map_name = "ZZZ" if cab_active else ""
    if len(blk_paths) == 1:
        return export_blk_asset_types(
            blk_paths[0], out_dir, types=types, export_mode=export_mode,
            name_filter=name_filter, log_cb=log_cb,
            map_op=map_op, map_name=map_name, diffuse_only=diffuse_only, skip_proxies=skip_proxies,
            stage_tokens=stage_tokens, container_hash_file=container_hash_file,
            cab_filter=cab_filter, extra_cabs=extra_cabs, group_assets=group_assets,
            skip_animations=skip_animations,
        )
    if cab_active:
        with tempfile.NamedTemporaryFile("w", suffix=".blklist", delete=False, encoding="utf-8") as tf:
            for blk in blk_paths:
                tf.write(cfg.to_cli_path(blk) + "\n")
            list_path = Path(tf.name)
        try:
            return export_blk_asset_types(
                list_path, out_dir, types=types, export_mode=export_mode,
                name_filter=name_filter, log_cb=log_cb,
                map_op=map_op, map_name=map_name, diffuse_only=diffuse_only, skip_proxies=skip_proxies,
                stage_tokens=stage_tokens, container_hash_file=container_hash_file,
                cab_filter=cab_filter, extra_cabs=extra_cabs, group_assets=group_assets,
                skip_animations=skip_animations,
            )
        finally:
            list_path.unlink(missing_ok=True)
    stage_dir = Path(tempfile.mkdtemp(prefix="oz_stage_"))
    try:
        for blk in blk_paths:
            link = stage_dir / blk.name
            if not link.exists():
                try:
                    os.symlink(blk, link)
                except OSError:
                    try:
                        os.link(blk, link)
                    except OSError:
                        shutil.copy2(blk, link)
        return export_blk_asset_types(
            stage_dir, out_dir, types=types, export_mode=export_mode,
            name_filter=name_filter, log_cb=log_cb, diffuse_only=diffuse_only, skip_proxies=skip_proxies,
            stage_tokens=stage_tokens, container_hash_file=container_hash_file,
            cab_filter=cab_filter, extra_cabs=extra_cabs, group_assets=group_assets,
            skip_animations=skip_animations,
        )
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)


def _merge_glbs(chunk_paths: list[Path], out_path: Path, log_cb=None) -> int:
    """Merge multiple binary glTF 2.0 (.glb) chunks while deduplicating images, samplers, and textures."""
    if not chunk_paths:
        return 1
    if len(chunk_paths) == 1:
        shutil.move(str(chunk_paths[0]), str(out_path))
        return 0

    def _remap_tex_refs(obj, tex_map: dict[int, int]):
        if isinstance(obj, dict):
            for k, v in obj.items():
                if k.endswith("Texture") and isinstance(v, dict) and "index" in v:
                    old_i = v["index"]
                    if old_i in tex_map:
                        v["index"] = tex_map[old_i]
                elif isinstance(v, (dict, list)):
                    _remap_tex_refs(v, tex_map)
        elif isinstance(obj, list):
            for item in obj:
                if isinstance(item, (dict, list)):
                    _remap_tex_refs(item, tex_map)

    merged: dict = {
        "asset": {"version": "2.0", "generator": "OpenZenless GLB Merger"},
        "scene": 0,
        "scenes": [{"nodes": []}],
    }
    ext_used: list[str] = []
    ext_req: list[str] = []
    nodes: list[dict] = []
    meshes: list[dict] = []
    materials: list[dict] = []
    textures: list[dict] = []
    images: list[dict] = []
    samplers: list[dict] = []
    accessors: list[dict] = []
    buffer_views: list[dict] = []
    skins: list[dict] = []
    animations: list[dict] = []
    cameras: list[dict] = []

    img_sha_to_idx: dict[str, int] = {}
    sampler_to_idx: dict[str, int] = {}
    tex_to_idx: dict[tuple, int] = {}
    seen_chunk_geo: set[tuple] = set()
    bin_parts: list[bytes] = []
    bin_len = 0

    def _mat4_from_nd(nd: dict) -> list[list[float]]:
        if "matrix" in nd:
            m = nd["matrix"]
            return [
                [float(m[0]), float(m[4]), float(m[8]), float(m[12])],
                [float(m[1]), float(m[5]), float(m[9]), float(m[13])],
                [float(m[2]), float(m[6]), float(m[10]), float(m[14])],
                [float(m[3]), float(m[7]), float(m[11]), float(m[15])],
            ]
        t = nd.get("translation") or (0.0, 0.0, 0.0)
        q = nd.get("rotation") or (0.0, 0.0, 0.0, 1.0)
        s = nd.get("scale") or (1.0, 1.0, 1.0)
        x, y, z, w = float(q[0]), float(q[1]), float(q[2]), float(q[3])
        sx, sy, sz = float(s[0]), float(s[1]), float(s[2])
        xx, yy, zz = x * x, y * y, z * z
        xy, xz, yz = x * y, x * z, y * z
        xw, yw, zw = x * w, y * w, z * w
        return [
            [(1.0 - 2.0 * (yy + zz)) * sx, (2.0 * (xy - zw)) * sy, (2.0 * (xz + yw)) * sz, float(t[0])],
            [(2.0 * (xy + zw)) * sx, (1.0 - 2.0 * (xx + zz)) * sy, (2.0 * (yz - xw)) * sz, float(t[1])],
            [(2.0 * (xz - yw)) * sx, (2.0 * (yz + xw)) * sy, (1.0 - 2.0 * (xx + yy)) * sz, float(t[2])],
            [0.0, 0.0, 0.0, 1.0],
        ]

    def _mat4_mul(a: list[list[float]], b: list[list[float]]) -> list[list[float]]:
        return [
            [
                a[r][0] * b[0][c] + a[r][1] * b[1][c] + a[r][2] * b[2][c] + a[r][3] * b[3][c]
                for c in range(4)
            ]
            for r in range(4)
        ]

    def _append_bin(raw_bytes: bytes) -> tuple[int, int]:
        nonlocal bin_len
        off = bin_len
        ln = len(raw_bytes)
        pad = (-ln) & 3
        bin_parts.append(raw_bytes)
        if pad:
            bin_parts.append(b"\x00" * pad)
        bin_len += ln + pad
        return off, ln

    for cidx, cp in enumerate(chunk_paths):
        raw = cp.read_bytes()
        magic, _ver, total_len = struct.unpack_from("<III", raw, 0)
        if magic != 0x46546C67:
            raise ValueError(f"Invalid GLB magic in {cp}")
        pos = 12
        jdata: dict = {}
        bdata = b""
        while pos + 8 <= min(total_len, len(raw)):
            clen, ctype = struct.unpack_from("<II", raw, pos)
            pos += 8
            payload = raw[pos : pos + clen]
            pos += clen
            if ctype == 0x4E4F534A:
                jdata = json.loads(payload.decode("utf-8"))
            elif ctype == 0x004E4942:
                bdata = payload

        if cidx == 0 and "asset" in jdata:
            merged["asset"] = jdata["asset"]
        for e in jdata.get("extensionsUsed", ()):
            if e not in ext_used:
                ext_used.append(e)
        for e in jdata.get("extensionsRequired", ()):
            if e not in ext_req:
                ext_req.append(e)

        c_bvs = jdata.get("bufferViews", [])
        samp_map: dict[int, int] = {}
        for i, s in enumerate(jdata.get("samplers", [])):
            sk = json.dumps(s, sort_keys=True)
            if sk not in sampler_to_idx:
                sampler_to_idx[sk] = len(samplers)
                samplers.append(s)
            samp_map[i] = sampler_to_idx[sk]

        img_bv_indices: set[int] = set()
        img_map: dict[int, int] = {}
        for i, im in enumerate(jdata.get("images", [])):
            im_copy = dict(im)
            if "bufferView" in im_copy:
                obv = im_copy["bufferView"]
                img_bv_indices.add(obv)
                bv = c_bvs[obv]
                boff = bv.get("byteOffset", 0)
                blen = bv.get("byteLength", 0)
                img_bytes = bdata[boff : boff + blen]
                sha = hashlib.sha256(img_bytes).hexdigest()
                if sha in img_sha_to_idx:
                    img_map[i] = img_sha_to_idx[sha]
                    continue
                noff, nlen = _append_bin(img_bytes)
                nbv_idx = len(buffer_views)
                buffer_views.append({"buffer": 0, "byteOffset": noff, "byteLength": nlen})
                im_copy["bufferView"] = nbv_idx
                n_idx = len(images)
                images.append(im_copy)
                img_sha_to_idx[sha] = n_idx
                img_map[i] = n_idx
            else:
                n_idx = len(images)
                images.append(im_copy)
                img_map[i] = n_idx

        tex_map: dict[int, int] = {}
        for i, tx in enumerate(jdata.get("textures", [])):
            tx_copy = dict(tx)
            if "source" in tx_copy and tx_copy["source"] in img_map:
                tx_copy["source"] = img_map[tx_copy["source"]]
            if "sampler" in tx_copy and tx_copy["sampler"] in samp_map:
                tx_copy["sampler"] = samp_map[tx_copy["sampler"]]
            tkey = (tx_copy.get("source"), tx_copy.get("sampler"), json.dumps(tx_copy.get("extensions"), sort_keys=True))
            if tkey not in tex_to_idx:
                tex_to_idx[tkey] = len(textures)
                textures.append(tx_copy)
            tex_map[i] = tex_to_idx[tkey]

        bv_map: dict[int, int] = {}
        for i, bv in enumerate(c_bvs):
            if i in img_bv_indices:
                continue
            boff = bv.get("byteOffset", 0)
            blen = bv.get("byteLength", 0)
            noff, nlen = _append_bin(bdata[boff : boff + blen])
            nbv = dict(bv)
            nbv["buffer"] = 0
            nbv["byteOffset"] = noff
            nbv["byteLength"] = nlen
            bv_map[i] = len(buffer_views)
            buffer_views.append(nbv)

        acc_base = len(accessors)
        for acc in jdata.get("accessors", []):
            ac = dict(acc)
            if "bufferView" in ac:
                ac["bufferView"] = bv_map[ac["bufferView"]]
            if "sparse" in ac and isinstance(ac["sparse"], dict):
                sp = dict(ac["sparse"])
                if "indices" in sp and isinstance(sp["indices"], dict) and "bufferView" in sp["indices"]:
                    sp["indices"] = dict(sp["indices"], bufferView=bv_map[sp["indices"]["bufferView"]])
                if "values" in sp and isinstance(sp["values"], dict) and "bufferView" in sp["values"]:
                    sp["values"] = dict(sp["values"], bufferView=bv_map[sp["values"]["bufferView"]])
                ac["sparse"] = sp
            accessors.append(ac)

        mat_base = len(materials)
        for mat in jdata.get("materials", []):
            mc = json.loads(json.dumps(mat))
            _remap_tex_refs(mc, tex_map)
            materials.append(mc)

        mesh_base = len(meshes)
        for mesh in jdata.get("meshes", []):
            ms = dict(mesh)
            new_prims = []
            for prim in mesh.get("primitives", []):
                pr = dict(prim)
                if "attributes" in pr:
                    pr["attributes"] = {k: v + acc_base for k, v in pr["attributes"].items()}
                if "indices" in pr:
                    pr["indices"] += acc_base
                if "material" in pr:
                    pr["material"] += mat_base
                if "targets" in pr:
                    pr["targets"] = [{k: v + acc_base for k, v in tg.items()} for tg in pr["targets"]]
                new_prims.append(pr)
            ms["primitives"] = new_prims
            meshes.append(ms)

        cam_base = len(cameras)
        cameras.extend(jdata.get("cameras", []))

        c_scenes = jdata.get("scenes", [])
        c_sidx = jdata.get("scene", 0)
        c_nodes = jdata.get("nodes", [])
        c_meshes = jdata.get("meshes", [])
        c_accs = jdata.get("accessors", [])
        skipped_mesh_nodes: set[int] = set()
        if not jdata.get("animations") and c_scenes and c_sidx < len(c_scenes):
            mesh_bounds: list[tuple[str, int, tuple[float, float, float] | None, tuple[float, float, float] | None]] = []
            for cm in c_meshes:
                bm = re.sub(r"(?:\.\d+|\s*\(\d+\))$", "", (cm.get("name") or "").lower()).strip()
                mins_l: list[list[float]] = []
                maxs_l: list[list[float]] = []
                tris = 0
                for pr in cm.get("primitives", []):
                    pa_idx = (pr.get("attributes") or {}).get("POSITION")
                    if pa_idx is not None and pa_idx < len(c_accs):
                        pa = c_accs[pa_idx]
                        if "min" in pa and "max" in pa:
                            mins_l.append(pa["min"])
                            maxs_l.append(pa["max"])
                    if "indices" in pr and pr["indices"] < len(c_accs):
                        tris += int(c_accs[pr["indices"]].get("count", 0)) // 3
                if mins_l:
                    lmin = (min(v[0] for v in mins_l), min(v[1] for v in mins_l), min(v[2] for v in mins_l))
                    lmax = (max(v[0] for v in maxs_l), max(v[1] for v in maxs_l), max(v[2] for v in maxs_l))
                else:
                    lmin, lmax = None, None
                mesh_bounds.append((bm, tris, lmin, lmax))

            ident4 = [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0], [0.0, 0.0, 0.0, 1.0]]
            stack = [(rn, ident4) for rn in reversed(c_scenes[c_sidx].get("nodes", []))]
            while stack:
                ni, pm = stack.pop()
                if ni < 0 or ni >= len(c_nodes):
                    continue
                cnd = c_nodes[ni]
                wm = _mat4_mul(pm, _mat4_from_nd(cnd))
                mi = cnd.get("mesh")
                if mi is not None and mi < len(mesh_bounds):
                    bm, tris, lmin, lmax = mesh_bounds[mi]
                    if tris > 0 and lmin is not None and lmax is not None:
                        xs = (lmin[0], lmax[0])
                        ys = (lmin[1], lmax[1])
                        zs = (lmin[2], lmax[2])
                        wxs: list[float] = []
                        wys: list[float] = []
                        wzs: list[float] = []
                        for cx in xs:
                            for cy in ys:
                                for cz in zs:
                                    wxs.append(wm[0][0] * cx + wm[0][1] * cy + wm[0][2] * cz + wm[0][3])
                                    wys.append(wm[1][0] * cx + wm[1][1] * cy + wm[1][2] * cz + wm[1][3])
                                    wzs.append(wm[2][0] * cx + wm[2][1] * cy + wm[2][2] * cz + wm[2][3])
                        gkey = (
                            bm, tris,
                            round(min(wxs), 4), round(min(wys), 4), round(min(wzs), 4),
                            round(max(wxs), 4), round(max(wys), 4), round(max(wzs), 4),
                        )
                        if gkey in seen_chunk_geo:
                            skipped_mesh_nodes.add(ni)
                        else:
                            seen_chunk_geo.add(gkey)
                for ch in reversed(cnd.get("children", [])):
                    stack.append((ch, wm))

        node_base = len(nodes)
        skin_base = len(skins)
        for ni, nd in enumerate(c_nodes):
            nc = dict(nd)
            if "children" in nc:
                nc["children"] = [c + node_base for c in nc["children"]]
            if ni in skipped_mesh_nodes:
                nc.pop("mesh", None)
            elif "mesh" in nc:
                nc["mesh"] += mesh_base
            if "skin" in nc:
                nc["skin"] += skin_base
            if "camera" in nc:
                nc["camera"] += cam_base
            nodes.append(nc)

        for sk in jdata.get("skins", []):
            sc = dict(sk)
            if "inverseBindMatrices" in sc:
                sc["inverseBindMatrices"] += acc_base
            if "skeleton" in sc:
                sc["skeleton"] += node_base
            if "joints" in sc:
                sc["joints"] = [j + node_base for j in sc["joints"]]
            skins.append(sc)

        for an in jdata.get("animations", []):
            ac = dict(an)
            if "samplers" in ac:
                ac["samplers"] = [
                    dict(sm, input=sm["input"] + acc_base, output=sm["output"] + acc_base)
                    for sm in ac["samplers"]
                ]
            if "channels" in ac:
                new_ch = []
                for ch in ac["channels"]:
                    cc = dict(ch)
                    if "target" in cc and isinstance(cc["target"], dict):
                        tg = dict(cc["target"])
                        if "node" in tg:
                            tg["node"] += node_base
                        cc["target"] = tg
                    new_ch.append(cc)
                ac["channels"] = new_ch
            animations.append(ac)

        if c_scenes and c_sidx < len(c_scenes):
            merged["scenes"][0]["nodes"].extend(n + node_base for n in c_scenes[c_sidx].get("nodes", []))

    if ext_used:
        merged["extensionsUsed"] = ext_used
    if ext_req:
        merged["extensionsRequired"] = ext_req
    for key, arr in (
        ("nodes", nodes), ("meshes", meshes), ("materials", materials),
        ("textures", textures), ("images", images), ("samplers", samplers),
        ("accessors", accessors), ("bufferViews", buffer_views),
        ("skins", skins), ("animations", animations), ("cameras", cameras),
    ):
        if arr:
            merged[key] = arr
    if bin_len > 0:
        merged["buffers"] = [{"byteLength": bin_len}]

    json_bytes = json.dumps(merged, separators=(",", ":")).encode("utf-8")
    jpad = (-len(json_bytes)) & 3
    if jpad:
        json_bytes += b" " * jpad
    bin_bytes = b"".join(bin_parts)
    has_bin = len(bin_bytes) > 0
    total_glb = 12 + 8 + len(json_bytes) + (8 + len(bin_bytes) if has_bin else 0)
    with out_path.open("wb") as fout:
        fout.write(struct.pack("<III", 0x46546C67, 2, total_glb))
        fout.write(struct.pack("<II", len(json_bytes), 0x4E4F534A))
        fout.write(json_bytes)
        if has_bin:
            fout.write(struct.pack("<II", len(bin_bytes), 0x004E4942))
            fout.write(bin_bytes)
    _emit(log_cb, f"Merged {len(chunk_paths)} GLB chunk(s) -> {out_path.name} ({len(images)} unique images, {len(nodes)} nodes)")
    cfg.release_os_memory()
    return 0


def _blender_convert_chunk(
    blender: str,
    char_dir: Path,
    char_name: str,
    fbxs: list[Path],
    objs: list[Path],
    out_glb: Path,
    mat_to_tex: dict[str, str],
    allow_fuzzy_fallback: bool,
    log_cb=None,
    anim_dir: Path | None = None,
    save_blend: Path | None = None,
    is_char: bool | None = None,
    blender_toon_shader: bool = True,
    glb_in: Path | None = None,
) -> int:
    try:
        max_anims = int(os.environ.get("OPENZENLESS_MAX_BAKED_ANIMS", "16"))
    except ValueError:
        max_anims = 16
    cfg_dict = {
        "fbxs": [str(p) for p in fbxs],
        "objs": [str(p) for p in objs],
        "glb_in": str(glb_in) if glb_in else "",
        "char_dir": str(char_dir),
        "char_name": char_name,
        "out_glb": str(out_glb),
        "save_blend": str(save_blend) if save_blend else "",
        "anim_dir": str(anim_dir) if (anim_dir and anim_dir.is_dir()) else "",
        "is_char": bool(is_char if is_char is not None else char_name.startswith(("Avatar_", "Monster_", "Boss_", "NPC_", "Bangboo_", "Pet_", "Weapon_"))),
        "blender_toon_shader": bool(blender_toon_shader),
        "mat_to_tex": mat_to_tex,
        "allow_fuzzy": bool(allow_fuzzy_fallback),
        "max_anims": max_anims,
    }
    blender_script = Path(__file__).with_name("blender_convert.py")
    if not blender_script.is_file():
        raise FileNotFoundError(f"Missing Blender conversion script: {blender_script}")
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as cf:
        json.dump(cfg_dict, cf)
        cfg_path = Path(cf.name)
    env = {**os.environ, **cfg.configure_gpu_env(apply=False), "OPENZENLESS_BLENDER_CFG": str(cfg_path)}
    try:
        return run_streaming_cmd(
            [blender, "--background", "--python-exit-code", "1", "--python", str(blender_script), "--", str(cfg_path)],
            env=env,
            log_cb=log_cb,
        )
    finally:
        cfg_path.unlink(missing_ok=True)


def _convert_dir_to_glb(
    char_dir: Path,
    char_name: str,
    log_cb=None,
    out_glb: Path | None = None,
    anim_dir: Path | None = None,
    blender_toon_shader: bool = True,
    save_map_blend: bool = True,
) -> int:
    blender = cfg.find_blender()
    if not blender:
        try:
            from . import tools

            blender = tools.ensure_blender(log_cb=log_cb)
        except Exception as exc:
            _emit(log_cb, f"[WARN] Blender auto-install skipped: {exc}")
            blender = None
    if not blender:
        _emit(log_cb, "WARNING: blender not found in PATH; skipping GLB conversion.")
        return 0
    fbxs = sorted(char_dir.rglob("*.fbx"))
    objs = sorted(char_dir.rglob("*.obj"))
    def _filter_models(paths: list[Path]) -> list[Path]:
        non_col = [p for p in paths if not any(t in p.stem.lower() for t in ("_col_", "_proxy"))]
        return non_col if non_col else paths
    def _dedup_cab_models(paths: list[Path]) -> list[Path]:
        seen: set[tuple[str, str, str]] = set()
        out: list[Path] = []
        for p in paths:
            cab_dir = next((part for part in p.parts if part.startswith("CAB-") or part.startswith("BuildPlayer-")), None)
            if cab_dir is not None:
                key = (cab_dir.lower(), p.parent.name.lower(), p.name.lower())
                if key in seen:
                    continue
                seen.add(key)
            out.append(p)
        return out
    fbxs = _dedup_cab_models(_filter_models(fbxs))
    objs = _dedup_cab_models(_filter_models(objs))
    def _fbx_priority(p: Path) -> tuple[int, str]:
        parts_low = [pt.lower() for pt in p.parts]
        if "streaming" in parts_low:
            return (0, str(p))
        if "basescene" in parts_low:
            return (1, str(p))
        if any(pt.startswith("extrascene") for pt in parts_low):
            return (2, str(p))
        return (1, str(p))
    fbxs.sort(key=_fbx_priority)
    eff_anim_dir = (
        anim_dir
        if (anim_dir and anim_dir.is_dir() and any(anim_dir.rglob("*.anim")))
        else (
            char_dir / "AnimationClip"
            if ((char_dir / "AnimationClip").is_dir() and any((char_dir / "AnimationClip").rglob("*.anim")))
            else None
        )
    )
    is_char = char_name.startswith(("Avatar_", "Monster_", "Boss_", "NPC_", "Bangboo_", "Pet_", "Weapon_")) or (eff_anim_dir is not None)
    if is_char:
        fbxs = [p for p in fbxs if "Animations" not in p.parts and "AnimationClip" not in p.parts]
        objs = [p for p in objs if "Animations" not in p.parts and "AnimationClip" not in p.parts]
        non_anim_fbxs = [p for p in fbxs if "Animator" not in p.parts]
        if non_anim_fbxs:
            fbxs = non_anim_fbxs
    if not fbxs and not objs:
        _emit(log_cb, f"No FBX/OBJ models found in {char_dir}; skipping GLB conversion.")
        return 0
    glb_path = out_glb or (char_dir / f"{char_name}.glb")
    blend_path = glb_path.with_suffix(".blend") if (is_char or save_map_blend) else None
    cab_active = _zzz_cab_map_exists() and bool(fbxs)
    mat_to_tex, _, _ = ({}, [], []) if (cab_active and not is_char and not objs) else resolve_material_textures(char_dir)
    chunk_size = cfg.adaptive_blender_chunk_size()
    if is_char or len(fbxs) <= chunk_size:
        _emit(log_cb, f"Converting {len(fbxs)} FBX / {len(objs)} OBJ model(s) to GLB{' + .blend' if blend_path else ''} via Blender -> {glb_path.name}")
        return _blender_convert_chunk(
            blender, char_dir, char_name, fbxs, objs, glb_path, mat_to_tex,
            allow_fuzzy_fallback=(not cab_active or is_char), log_cb=log_cb,
            anim_dir=eff_anim_dir, save_blend=blend_path, is_char=is_char,
            blender_toon_shader=blender_toon_shader,
        )
    chunks = [fbxs[i : i + chunk_size] for i in range(0, len(fbxs), chunk_size)]
    max_w = min(len(chunks), cfg.adaptive_worker_count("blender", max_workers=4))
    _emit(log_cb, f"Converting {len(fbxs)} FBX model(s) in {len(chunks)} bounded Blender batch(es) (workers={max_w}) -> {glb_path.name}")
    tmp_dir = Path(tempfile.mkdtemp(prefix="oz_glb_chunks_"))
    log_lock = threading.Lock()

    def _safe_log(msg: str):
        if log_cb is not None:
            with log_lock:
                log_cb(msg)

    def _run_chunk(idx_cf: tuple[int, list[Path]]) -> tuple[int, int, Path]:
        idx, c_fbxs = idx_cf
        c_glb = tmp_dir / f"chunk_{idx:03d}.glb"
        _emit(_safe_log, f"[Batch {idx + 1}/{len(chunks)}] Converting {len(c_fbxs)} FBXs...")
        rc = _blender_convert_chunk(
            blender, char_dir, char_name, c_fbxs, [], c_glb, mat_to_tex,
            allow_fuzzy_fallback=(not cab_active), log_cb=_safe_log,
        )
        return idx, rc, c_glb

    try:
        results: dict[int, tuple[int, Path]] = {}
        if max_w > 1:
            with concurrent.futures.ThreadPoolExecutor(max_workers=max_w) as pool:
                for idx, rc, c_glb in pool.map(_run_chunk, enumerate(chunks)):
                    results[idx] = (rc, c_glb)
        else:
            for item in enumerate(chunks):
                idx, rc, c_glb = _run_chunk(item)
                results[idx] = (rc, c_glb)
        chunk_glbs: list[Path] = []
        for idx in range(len(chunks)):
            rc, c_glb = results[idx]
            if rc != 0 or not c_glb.is_file():
                return rc or 1
            chunk_glbs.append(c_glb)
        rc_merge = _merge_glbs(chunk_glbs, glb_path, log_cb=log_cb)
        if rc_merge == 0 and save_map_blend and blend_path is not None and (char_dir / "scene_lights.json").is_file():
            try:
                _emit(log_cb, f"Building lit Blender scene -> {blend_path.name}")
                rc_bl = _blender_convert_chunk(
                    blender, char_dir, char_name, [], [], glb_path, {},
                    allow_fuzzy_fallback=False, log_cb=log_cb,
                    save_blend=blend_path, is_char=False,
                    blender_toon_shader=blender_toon_shader, glb_in=glb_path,
                )
                if rc_bl != 0:
                    _emit(log_cb, f"WARN: map .blend creation exited with rc={rc_bl}; GLB remains intact.")
            except Exception as exc:
                _emit(log_cb, f"WARN: map .blend creation skipped: {exc}")
        return rc_merge
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _organize_character_stage(stage_dir: Path, dest: Path) -> None:
    """Arrange staged BySource character exports into canonical ByType folders."""
    tex_exts = {".png", ".tga", ".dds", ".jpg", ".jpeg", ".webp"}
    for p in sorted(stage_dir.rglob("*")):
        if not p.is_file():
            continue
        suf = p.suffix.lower()
        targets: list[Path] = []
        if suf in (".fbx", ".obj"):
            targets.append(dest / "Animator" / p.name)
        elif suf == ".json" and (p.parent.name == "Materials" or p.stem.startswith("MAT_")):
            targets.append(dest / "Material" / p.name)
            targets.append(dest / "Animator" / "Materials" / p.name)
        elif suf in tex_exts:
            targets.append(dest / "Texture2D" / p.name)
            targets.append(dest / "Animator" / p.name)
        elif suf in (".shader", ".txt"):
            targets.append(dest / "Shader" / p.name)
        elif suf == ".anim":
            targets.append(dest / "AnimationClip" / p.name)
        for dst in targets:
            if suf in tex_exts and dst.is_file():
                try:
                    if dst.stat().st_size > p.stat().st_size:
                        continue
                except OSError:
                    pass
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dst)


def collect_entry_required_blks(
    entry: dict,
    include_anims: bool = True,
    include_deps: bool = True,
) -> list[str]:
    """Collect unique referenced `.blk` names for a character/entity index record."""
    refs: list[str] = []
    seen: set[str] = set()

    def _add(val: str):
        if val:
            b = Path(str(val).replace("\\", "/")).name
            if b and b not in seen:
                seen.add(b)
                refs.append(b)

    _add(entry.get("prefab_blk", ""))
    for b in entry.get("mesh_blks") or ():
        _add(b)
    for b in entry.get("blocks") or ():
        _add(b)
    if include_deps:
        for b in entry.get("dep_blks") or ():
            _add(b)
    if include_anims:
        for b in entry.get("anim_blks") or ():
            _add(b)
    return refs


def collect_map_required_blks(stage_name: str, entry: dict) -> list[str]:
    """Collect unique referenced `.blk` names (base scene + streaming + dependencies) for an OZ map entry."""
    refs: list[str] = []
    seen: set[str] = set()

    def _add(val: str):
        if val:
            b = Path(str(val).replace("\\", "/")).name
            if b and b not in seen:
                seen.add(b)
                refs.append(b)

    st = entry.get("streaming") or {}
    if isinstance(st, dict):
        _add(st.get("manifest_blk", ""))
        for b in st.get("blks") or ():
            _add(b)
    bs = entry.get("base_scene") or {}
    if isinstance(bs, dict):
        _add(bs.get("blk", ""))
    for es in entry.get("extra_scenes") or ():
        if isinstance(es, dict):
            _add(es.get("blk", ""))
    for b in entry.get("dep_blks") or ():
        _add(b)
    if not refs and stage_name:
        for b in load_stage_index().get(stage_name, ()):
            _add(b)
    return refs


def ensure_required_blks(
    game_root: Path | None,
    blk_refs: Sequence[str],
    path_hashes: Sequence[int | str] = (),
    bundle_hashes: Sequence[int | str] = (),
    include_deps: bool = True,
    log_cb=None,
    label: str = "",
    sync_index: bool = True,
) -> list[Path]:
    """Resolve required `.blk` paths locally and auto-pull missing containers via HoYoverse CDN if enabled."""
    root = game_root or cfg.GAME_ROOT
    clean_refs: list[str] = []
    seen_ref: set[str] = set()
    for b in blk_refs:
        if not b:
            continue
        s = str(b).replace("\\", "/").strip()
        if s and s not in seen_ref:
            seen_ref.add(s)
            clean_refs.append(s)

    local_paths: list[Path] = []
    seen_local: set[Path] = set()
    missing_refs: list[str] = []
    for bref in clean_refs:
        rp = cfg.resolve_blk_path(root, bref)
        if rp is not None and rp.is_file():
            try:
                rrp = rp.resolve()
            except Exception:
                rrp = rp
            if rrp not in seen_local:
                seen_local.add(rrp)
                local_paths.append(rp)
        else:
            missing_refs.append(bref)

    pulled: list[Path] = []
    need_pull = bool(missing_refs) or (not local_paths and (bool(path_hashes) or bool(bundle_hashes)))
    if need_pull and cfg.is_auto_cdn_pull_enabled():
        tag = label or "export"
        _emit(
            log_cb,
            f"[CDN] {tag}: {len(missing_refs)}/{len(clean_refs)} .blk ref(s) missing locally — checking HoYoverse CDN ({cfg.get_cdn_region()})...",
        )
        try:
            pulled = cdn_downloader.resolve_and_download_targeted_blks(
                root,
                blk_names=missing_refs or clean_refs,
                path_hashes=path_hashes,
                bundle_hashes=bundle_hashes,
                include_deps=include_deps,
                log_cb=log_cb,
            )
        except Exception as exc:
            _emit(log_cb, f"[CDN] WARNING: targeted .blk pull failed ({exc}); continuing with local files.")

    all_paths: list[Path] = []
    seen_all: set[Path] = set()
    for p in (*local_paths, *pulled):
        if not p.is_file():
            continue
        try:
            rp = p.resolve()
        except Exception:
            rp = p
        if rp not in seen_all:
            seen_all.add(rp)
            all_paths.append(p)

    if sync_index and all_paths:
        if pulled or cfg.is_cdn_workspace_root(root) or not _zzz_cab_map_exists():
            sync_ondemand_blks_index(root, pulled or all_paths, log_cb=log_cb)
        else:
            common_base, _, _ = cfg.collect_ordered_blks_with_prio(root, use_cache=True)
            _retarget_cab_map_base(cfg.CLI_DIR / "Maps" / "ZZZ.bin", cfg.to_cli_path(common_base))
    return all_paths


def _find_sibling_weapon_entry(
    matched_name: str,
    all_entries: dict[str, dict],
) -> tuple[str, dict] | None:
    """Resolve an agent/skin's sibling `*_Weapon` entry when the base prefab lacks its weapon."""
    if not matched_name or not all_entries or "weapon" in matched_name.lower():
        return None
    by_low = {k.lower(): (k, v) for k, v in all_entries.items() if isinstance(v, dict)}
    cands = [f"{matched_name.lower()}_weapon", f"{matched_name.lower()}weapon"]
    for ck in cands:
        hit = by_low.get(ck)
        if hit and (hit[1].get("prefab_blk") or hit[1].get("prefab_cab")):
            return hit
    from . import catalog

    base_id = catalog.find_variant_bases(all_entries.keys()).get(matched_name)
    if base_id:
        for ck in (f"{base_id.lower()}_weapon", f"{base_id.lower()}weapon"):
            hit = by_low.get(ck)
            if hit and (hit[1].get("prefab_blk") or hit[1].get("prefab_cab")):
                return hit
    return None


def _models_contain_weapon(model_paths: list[Path]) -> bool:
    """Return True if any staged FBX/OBJ contains non-LOD3 weapon geometry."""
    for mp in model_paths:
        sl = mp.stem.lower()
        if "weapon" in sl and not sl.endswith("_lod3"):
            return True
        if mp.suffix.lower() == ".fbx":
            try:
                raw = mp.read_bytes()
            except OSError:
                continue
            for m in re.finditer(rb"([A-Za-z0-9_]*[Ww]eapon[A-Za-z0-9_]*)\x00\x01Geometry", raw):
                if not m.group(1).lower().endswith(b"_lod3"):
                    return True
    return False


def _export_oz_entry(
    matched_name: str,
    entry: dict,
    all_entries: dict[str, dict],
    out_dir: Path | None = None,
    convert_glb: bool = False,
    log_cb=None,
    game_root: Path | None = None,
    export_shaders: bool = False,
    fallback_subdir: str = "",
    entity_category: str = "",
    blender_toon_shader: bool = True,
) -> int:
    root = game_root or cfg.GAME_ROOT
    req_blks = collect_entry_required_blks(entry, include_anims=True, include_deps=True)
    p_hashes = [h for h in [entry.get("prefab_key"), *(entry.get("anim_keys") or ())] if h]
    b_hashes = list(entry.get("bundle_hashes") or ())
    if req_blks or p_hashes or b_hashes:
        ensure_required_blks(
            root,
            req_blks,
            path_hashes=p_hashes,
            bundle_hashes=b_hashes,
            include_deps=True,
            log_cb=log_cb,
            label=matched_name,
            sync_index=True,
        )
        # Reload entry/all_entries in case on-demand CDN pull updated CAB/block pointers cleanly
        if entity_category:
            refreshed = load_oz_entities_index().get(entity_category) or {}
            if refreshed:
                all_entries = refreshed
                entry = refreshed.get(matched_name, entry)
        else:
            refreshed = load_oz_character_index()
            if refreshed:
                all_entries = refreshed
                entry = refreshed.get(matched_name, entry)
    base_out = out_dir or (cfg.FINAL_ROOT / "Exports")
    if fallback_subdir and base_out.name.lower() != fallback_subdir.lower():
        dest = base_out / fallback_subdir / matched_name
    else:
        dest = base_out / matched_name
    dest.mkdir(parents=True, exist_ok=True)
    stage_dir = Path(tempfile.mkdtemp(prefix="_oz_char_stage_", dir=dest))

    def _model_outputs() -> list[Path]:
        return [
            p for p in stage_dir.rglob("*")
            if p.is_file() and p.suffix.lower() in (".fbx", ".obj")
        ]

    def _find_variant() -> tuple[str, dict] | None:
        base_mesh = set(entry.get("mesh_blks") or [])
        name_low = matched_name.lower()
        best = None
        for key, cand in all_entries.items():
            if key == matched_name or not key.lower().startswith(name_low):
                continue
            cand_mesh = set(cand.get("mesh_blks") or [])
            if not cand_mesh or (len(base_mesh) > 1 and not (base_mesh & cand_mesh)):
                continue
            score = (len(cand_mesh), len(cand.get("extra_cabs") or []))
            if best is None or score > best[0]:
                best = (score, key, cand)
        return (best[1], best[2]) if best is not None else None

    def _export_prefab(cand_entry: dict, target_dir: Path | None = None, entry_label: str = "") -> int:
        prefab_path = cfg.resolve_blk_path(root, cand_entry.get("prefab_blk", ""))
        if prefab_path is None:
            return 1
        extra_cabs_str = ",".join(cand_entry.get("extra_cabs") or [])
        prefab_cab = cand_entry.get("prefab_cab", "")
        prefab_key = cand_entry.get("prefab_key", "")
        lbl = entry_label or matched_name
        _emit(
            log_cb,
            f"Exporting {lbl} ({prefab_path.name}, cab={prefab_cab}, "
            f"+{len(cand_entry.get('extra_cabs') or [])} SeparateMesh CABs) -> {dest}",
        )
        hash_file: Path | None = None
        try:
            if prefab_key:
                with tempfile.NamedTemporaryFile("w", suffix=".hashes", delete=False, encoding="utf-8") as hf:
                    hf.write(str(prefab_key) + "\n")
                    hash_file = Path(hf.name)
            types_list = ["GameObject"] + (["Shader"] if export_shaders else [])
            return export_blk_asset_types(
                prefab_path, target_dir or stage_dir,
                types=types_list,
                export_mode="Convert",
                log_cb=log_cb,
                map_op="CABMap",
                map_name="ZZZ",
                diffuse_only=False,
                skip_proxies=False,
                container_hash_file=hash_file,
                cab_filter=prefab_cab,
                extra_cabs=extra_cabs_str,
                group_assets="BySource",
                skip_animations=True,
            )
        finally:
            if hash_file is not None:
                hash_file.unlink(missing_ok=True)

    def _export_asset_map_blks(cand_entry: dict) -> int:
        blk_refs = [
            cand_entry.get("prefab_blk", ""),
            *(cand_entry.get("mesh_blks") or []),
            *(cand_entry.get("blocks") or []),
        ]
        resolved: list[Path] = []
        seen_p: set[Path] = set()
        for bref in blk_refs:
            rp = cfg.resolve_blk_path(root, bref)
            if rp is not None:
                try:
                    rrp = rp.resolve()
                except Exception:
                    rrp = rp
                if rrp not in seen_p:
                    seen_p.add(rrp)
                    resolved.append(rp)
        if not resolved:
            _emit(log_cb, f"ERROR: No .blk files resolved for {matched_name} under {root}")
            return 1
        _emit(log_cb, f"Exporting {matched_name} from {len(resolved)} .blk(s) (asset_map) -> {dest}")
        types_list = ["Animator", "Avatar", "Mesh", "Texture2D", "Material"]
        if export_shaders:
            types_list.append("Shader")
        pats = [rf"(?:^|_){re.escape(matched_name)}(?:$|_)", re.escape(matched_name)]
        rc = 1
        for pat in pats:
            rc = export_blks_batch(
                resolved, stage_dir,
                types=types_list,
                export_mode="Convert",
                name_filter=pat,
                log_cb=log_cb,
                diffuse_only=False,
                group_assets="BySource",
                skip_animations=True,
            )
            if _model_outputs():
                return rc
        return rc

    chosen_entry = entry
    last_rc = 0
    try:
        use_cabmap = bool(entry.get("prefab_cab")) and _zzz_cab_map_exists()
        model_outputs: list[Path] = []
        chosen_name = matched_name

        if use_cabmap:
            candidates: list[tuple[str, dict]] = [(matched_name, entry)]
            variant = _find_variant()
            if variant is not None:
                candidates.append(variant)
            for idx, (cand_name, cand_entry) in enumerate(candidates):
                last_rc = _export_prefab(cand_entry)
                model_outputs = _model_outputs()
                if model_outputs:
                    chosen_name, chosen_entry = cand_name, cand_entry
                    break
                if idx + 1 < len(candidates):
                    _emit(
                        log_cb,
                        f"WARNING: no mesh FBX/OBJ produced for {cand_name}; "
                        f"retrying with {candidates[idx + 1][0]}",
                    )
        else:
            last_rc = _export_asset_map_blks(entry)
            model_outputs = _model_outputs()

        if not model_outputs:
            _emit(
                log_cb,
                f"ERROR: no mesh FBX/OBJ produced for {matched_name}; "
                "the selected prefab contains no exportable mesh.",
            )
            return last_rc or 2
        if chosen_name != matched_name:
            _emit(log_cb, f"Using fallback prefab {chosen_name} for {matched_name}.")

        if not entity_category and use_cabmap and not _models_contain_weapon(model_outputs):
            sib_wpn = _find_sibling_weapon_entry(matched_name, all_entries)
            if sib_wpn is not None:
                wpn_id, wpn_entry = sib_wpn
                wpn_req = collect_entry_required_blks(wpn_entry, include_anims=False, include_deps=True)
                wpn_ph = [wpn_entry["prefab_key"]] if wpn_entry.get("prefab_key") else []
                wpn_bh = list(wpn_entry.get("bundle_hashes") or ())
                if wpn_req or wpn_ph or wpn_bh:
                    ensure_required_blks(
                        root,
                        wpn_req,
                        path_hashes=wpn_ph,
                        bundle_hashes=wpn_bh,
                        include_deps=True,
                        log_cb=log_cb,
                        label=wpn_id,
                        sync_index=False,
                    )
                wpn_stage = stage_dir / "_weapon_attach"
                wpn_stage.mkdir(parents=True, exist_ok=True)
                rc_wpn = _export_prefab(wpn_entry, target_dir=wpn_stage, entry_label=wpn_id)
                if rc_wpn == 0:
                    _emit(log_cb, f"Attached sibling weapon prefab {wpn_id} -> {matched_name}")
                else:
                    _emit(log_cb, f"WARNING: sibling weapon attach {wpn_id} returned rc={rc_wpn}")

        # Export AnimationClips first so Blender conversion can bake them into Actions & NLA tracks
        anim_entry = entry if (entry.get("anim_blks") or []) else chosen_entry
        anim_blks = [
            p for b in (anim_entry.get("anim_blks") or [])
            if (p := cfg.resolve_blk_path(root, b)) is not None
        ]
        if anim_blks:
            anim_keys = anim_entry.get("anim_keys") or []
            anim_hash_file: Path | None = None
            try:
                if anim_keys:
                    with tempfile.NamedTemporaryFile("w", suffix=".hashes", delete=False, encoding="utf-8") as ahf:
                        ahf.write("\n".join(str(k) for k in anim_keys) + "\n")
                        anim_hash_file = Path(ahf.name)
                rc_anim = export_blks_batch(
                    anim_blks, dest,
                    types=["AnimationClip"],
                    export_mode="Convert",
                    name_filter="" if anim_keys else re.escape(matched_name),
                    log_cb=log_cb,
                    use_cab_map=_zzz_cab_map_exists(),
                    container_hash_file=anim_hash_file,
                    group_assets="ByType",
                )
                if rc_anim != 0:
                    _emit(log_cb, f"WARNING: AnimationClip export returned rc={rc_anim} (some clips could not be decoded).")
            finally:
                if anim_hash_file is not None:
                    anim_hash_file.unlink(missing_ok=True)

        if convert_glb and last_rc == 0:
            rc_glb = _convert_dir_to_glb(
                stage_dir,
                matched_name,
                log_cb=log_cb,
                out_glb=dest / f"{matched_name}.glb",
                anim_dir=dest / "AnimationClip",
                blender_toon_shader=blender_toon_shader,
            )
            if rc_glb != 0:
                last_rc = rc_glb
        _organize_character_stage(stage_dir, dest)
        if export_shaders:
            _copy_or_extract_material_shaders(dest, root, log_cb=log_cb)
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)
    return last_rc


def export_character_full(
    char_name: str,
    out_dir: Path | None = None,
    convert_glb: bool = False,
    log_cb=None,
    game_root: Path | None = None,
    export_shaders: bool = False,
    blender_toon_shader: bool = True,
) -> int:
    oz_chars = load_oz_character_index()
    matched_name = None
    if oz_chars:
        matched_name = char_name if char_name in oz_chars else next(
            (k for k in oz_chars if k.lower() == char_name.lower()), None
        )
    if matched_name and cfg.can_run_cli():
        return _export_oz_entry(
            matched_name,
            oz_chars[matched_name],
            oz_chars,
            out_dir=out_dir,
            convert_glb=convert_glb,
            log_cb=log_cb,
            game_root=game_root,
            export_shaders=export_shaders,
            fallback_subdir="",
            blender_toon_shader=blender_toon_shader,
        )

    chars = load_character_index()
    blocks = chars.get(char_name)
    if blocks and cfg.can_run_cli():
        root_eff = game_root or cfg.GAME_ROOT
        resolved = ensure_required_blks(
            root_eff,
            blocks,
            include_deps=False,
            log_cb=log_cb,
            label=char_name,
            sync_index=True,
        )
        if resolved:
            dest = (out_dir or (cfg.FINAL_ROOT / "Exports")) / char_name
            char_short = _char_short_name(char_name, chars.keys())
            _emit(log_cb, f"Exporting {char_name} from {len(resolved)} .blk(s) via AnimeStudio.CLI (filter={char_short}) -> {dest}")
            types_list = ["Animator", "Avatar", "Mesh", "Texture2D", "Material"]
            if export_shaders:
                types_list.append("Shader")
            last_rc = export_blks_batch(
                resolved, dest,
                types=types_list,
                export_mode="Convert",
                name_filter=char_short,
                log_cb=log_cb,
                diffuse_only=False,
            )
            if _EXPORT_CANCEL.is_set():
                return 130
            rc_anim = export_blks_batch(
                resolved, dest,
                types=["AnimationClip"],
                export_mode="Convert",
                name_filter=char_short,
                log_cb=log_cb,
            )
            if rc_anim != 0 and not _EXPORT_CANCEL.is_set():
                _emit(log_cb, f"WARNING: AnimationClip export returned rc={rc_anim} (some clips could not be decoded).")
            if convert_glb and last_rc == 0 and not _EXPORT_CANCEL.is_set():
                rc_glb = _convert_dir_to_glb(
                    dest, char_name, log_cb=log_cb, anim_dir=dest / "AnimationClip",
                    blender_toon_shader=blender_toon_shader,
                )
                if rc_glb != 0:
                    last_rc = rc_glb
            return last_rc
    if not cfg.can_run_cli():
        raise FileNotFoundError(
            "AnimeStudio.CLI.exe or runtime is unavailable. Open Tools & Dependencies (or run `openzenless setup-tools`)."
        )
    raise KeyError(f"Character '{char_name}' not found in OZ index.")


_ENTITY_SUBDIR_MAP = {
    "monsters": "Monsters",
    "npcs": "NPCs",
    "weapons": "Weapons",
    "props": "Props",
}


def export_entity_full(
    entity_id: str,
    category: str = "",
    out_dir: Path | None = None,
    convert_glb: bool = False,
    log_cb=None,
    game_root: Path | None = None,
    export_shaders: bool = False,
    blender_toon_shader: bool = True,
) -> int:
    """Export any OZ indexed 3D entity (Monster, NPC, Weapon, Prop, or Character/Bangboo)."""
    cat_low = (category or "").strip().lower()
    if cat_low in ("characters", "character", "bangboo"):
        return export_character_full(
            entity_id, out_dir=out_dir, convert_glb=convert_glb,
            log_cb=log_cb, game_root=game_root, export_shaders=export_shaders,
            blender_toon_shader=blender_toon_shader,
        )
    ents = load_oz_entities_index()
    search_cats = [cat_low] if cat_low in ents else ["monsters", "npcs", "weapons", "props"]
    for ck in search_cats:
        cmap = ents.get(ck) or {}
        m = entity_id if entity_id in cmap else next((k for k in cmap if k.lower() == entity_id.lower()), None)
        if m is not None:
            return _export_oz_entry(
                m,
                cmap[m],
                cmap,
                out_dir=out_dir,
                convert_glb=convert_glb,
                log_cb=log_cb,
                game_root=game_root,
                export_shaders=export_shaders,
                fallback_subdir=_ENTITY_SUBDIR_MAP.get(ck, ""),
                entity_category=ck,
                blender_toon_shader=blender_toon_shader,
            )
    return export_character_full(
        entity_id, out_dir=out_dir, convert_glb=convert_glb,
        log_cb=log_cb, game_root=game_root, export_shaders=export_shaders,
        blender_toon_shader=blender_toon_shader,
    )


def export_character_family(
    member_ids: list[str],
    out_dir: Path,
    convert_glb: bool = True,
    log_cb=None,
    game_root: Path | None = None,
    export_shaders: bool = False,
    blender_toon_shader: bool = True,
) -> int:
    """Export every member (base + skins + alt forms + companions) in a character family."""
    clean_ids = [m for m in dict.fromkeys(member_ids) if m]
    if not clean_ids:
        return 1
    first_rc = 0
    for idx, cid in enumerate(clean_ids, 1):
        if _EXPORT_CANCEL.is_set():
            _emit(log_cb, "[Cancelled] Family export stopped by user.")
            return 130
        _emit(log_cb, f"[{idx}/{len(clean_ids)}] Exporting family member {cid}...")
        try:
            rc = export_character_full(
                cid, out_dir=out_dir, convert_glb=convert_glb,
                log_cb=log_cb, game_root=game_root, export_shaders=export_shaders,
                blender_toon_shader=blender_toon_shader,
            )
        except Exception as exc:
            _emit(log_cb, f"[ERROR] Family member {cid} failed: {exc}")
            rc = 1
        if rc != 0 and first_rc == 0:
            first_rc = rc
    return 130 if _EXPORT_CANCEL.is_set() else first_rc


def _export_oz_anims_entry(
    matched_name: str,
    entry: dict,
    game_root: Path,
    dest_dir: Path,
    log_cb=None,
    entity_category: str = "",
) -> int | None:
    anim_keys = entry.get("anim_keys") or []
    anim_blks = ensure_required_blks(
        game_root,
        entry.get("anim_blks") or [],
        path_hashes=anim_keys,
        bundle_hashes=entry.get("bundle_hashes") or [],
        include_deps=False,
        log_cb=log_cb,
        label=f"{matched_name} animations",
        sync_index=True,
    )
    if entity_category:
        ref = (load_oz_entities_index().get(entity_category) or {}).get(matched_name)
    else:
        ref = load_oz_character_index().get(matched_name)
    if isinstance(ref, dict):
        entry = ref
        anim_keys = entry.get("anim_keys") or anim_keys
        resolved_ref = [
            p for b in (entry.get("anim_blks") or [])
            if (p := cfg.resolve_blk_path(game_root, b)) is not None
        ]
        if resolved_ref:
            anim_blks = resolved_ref
    if not anim_blks:
        return None
    dest_dir.mkdir(parents=True, exist_ok=True)
    anim_hash_file: Path | None = None
    try:
        if anim_keys:
            with tempfile.NamedTemporaryFile("w", suffix=".hashes", delete=False, encoding="utf-8") as ahf:
                ahf.write("\n".join(str(k) for k in anim_keys) + "\n")
                anim_hash_file = Path(ahf.name)
        _emit(
            log_cb,
            f"Exporting animations for {matched_name} from {len(anim_blks)} .blk(s) "
            f"({len(anim_keys) or '?'} keys) -> {dest_dir}",
        )
        return export_blks_batch(
            anim_blks,
            dest_dir,
            types=["AnimationClip"],
            export_mode="Convert",
            name_filter="" if anim_keys else re.escape(matched_name),
            log_cb=log_cb,
            use_cab_map=_zzz_cab_map_exists(),
            container_hash_file=anim_hash_file,
            group_assets="ByType",
        )
    finally:
        if anim_hash_file is not None:
            anim_hash_file.unlink(missing_ok=True)


def export_entity_animations_only(
    entity_id: str,
    game_root: Path,
    out_dir: Path,
    category: str = "",
    log_cb=None,
) -> int:
    cat_low = (category or "").strip().lower()
    if cat_low in ("characters", "character", "bangboo"):
        return export_character_animations_only(entity_id, game_root, out_dir, log_cb=log_cb)
    ents = load_oz_entities_index()
    search_cats = [cat_low] if cat_low in ents else ["monsters", "npcs", "weapons", "props"]
    for ck in search_cats:
        cmap = ents.get(ck) or {}
        m = entity_id if entity_id in cmap else next((k for k in cmap if k.lower() == entity_id.lower()), None)
        if m is not None:
            sub = _ENTITY_SUBDIR_MAP.get(ck, "")
            dest_dir = (out_dir / sub / m) if (sub and out_dir.name.lower() != sub.lower()) else (out_dir / m)
            rc = _export_oz_anims_entry(m, cmap[m], game_root, dest_dir, log_cb=log_cb, entity_category=ck)
            if rc is not None:
                return rc
            raise ValueError(f"No animation blocks indexed for {m}")
    return export_character_animations_only(entity_id, game_root, out_dir, log_cb=log_cb)


def export_character_animations_only(
    char_name: str,
    game_root: Path,
    out_dir: Path,
    log_cb=None,
) -> int:
    oz_chars = load_oz_character_index()
    matched_name = None
    if oz_chars:
        matched_name = char_name if char_name in oz_chars else next(
            (k for k in oz_chars if k.lower() == char_name.lower()), None
        )
    if matched_name:
        rc = _export_oz_anims_entry(matched_name, oz_chars[matched_name], game_root, out_dir / matched_name, log_cb=log_cb)
        if rc is not None:
            return rc

    chars = load_character_index()
    blocks = chars.get(char_name)
    if not blocks:
        raise KeyError(f"Character '{char_name}' not found in character index.")
    resolved = ensure_required_blks(
        game_root,
        blocks,
        include_deps=False,
        log_cb=log_cb,
        label=f"{char_name} animations",
        sync_index=True,
    )
    if not resolved:
        raise FileNotFoundError(f"No .blk files found for '{char_name}' under {cfg.resolve_files_root(game_root)}")

    dest_dir = out_dir / char_name
    dest_dir.mkdir(parents=True, exist_ok=True)
    char_short = _char_short_name(char_name, chars.keys())
    _emit(log_cb, f"Exporting animations only for {char_name} (filter={char_short}) from {len(resolved)} .blk file(s) -> {dest_dir}")
    return export_blks_batch(
        resolved,
        dest_dir,
        types=["AnimationClip", "Animator", "Avatar"],
        export_mode="Convert",
        name_filter=char_short,
        log_cb=log_cb,
    )


def export_scene_map(
    stage_name: str | None,
    resume: bool = True,
    workers: int = 1,
    out_dir: Path | None = None,
    log_cb=None,
    game_root: Path | None = None,
    export_shaders: bool = False,
) -> int:
    _ = resume
    if _EXPORT_CANCEL.is_set():
        return 130
    oz_maps = load_oz_map_index()
    if oz_maps and cfg.can_run_cli():
        oz_targets: list[tuple[str, dict]] = []
        if not stage_name or stage_name.lower() == "all":
            oz_targets = list(oz_maps.items())
        elif stage_name in oz_maps:
            oz_targets = [(stage_name, oz_maps[stage_name])]
        else:
            ci_match = next((k for k in oz_maps if k.lower() == stage_name.lower()), None)
            if ci_match is not None:
                oz_targets = [(ci_match, oz_maps[ci_match])]
        if oz_targets:
            root = game_root or cfg.GAME_ROOT
            base_out = out_dir or (cfg.FINAL_ROOT / "Exports")
            map_types = ["GameObject"] + (["Shader"] if export_shaders else [])
            log_lock = threading.Lock()

            def _safe_log(msg: str):
                if log_cb is not None:
                    with log_lock:
                        log_cb(msg)

            def _export_one_oz_map(sname: str, entry: dict) -> int:
                if _EXPORT_CANCEL.is_set():
                    return 130
                req_blks = collect_map_required_blks(sname, entry)
                st_pre = entry.get("streaming") or {}
                p_hashes = (st_pre.get("hashes") or ()) if isinstance(st_pre, dict) else ()
                b_hashes = list(entry.get("bundle_hashes") or ())
                if not b_hashes:
                    primary_blks: list[str] = []
                    bs_pre = entry.get("base_scene") or {}
                    if isinstance(bs_pre, dict) and bs_pre.get("blk"):
                        primary_blks.append(Path(str(bs_pre["blk"]).replace("\\", "/")).name)
                    for es_pre in entry.get("extra_scenes") or ():
                        if isinstance(es_pre, dict) and es_pre.get("blk"):
                            primary_blks.append(Path(str(es_pre["blk"]).replace("\\", "/")).name)
                    if isinstance(st_pre, dict) and st_pre.get("manifest_blk"):
                        primary_blks.append(Path(str(st_pre["manifest_blk"]).replace("\\", "/")).name)
                    if primary_blks:
                        blk_bh_map = load_blk_bundle_hashes()
                        seen_bh: set[str] = set()
                        for pb in primary_blks:
                            for bh in blk_bh_map.get(pb.lower(), ()):
                                bhs = str(bh)
                                if bhs and bhs not in seen_bh:
                                    seen_bh.add(bhs)
                                    b_hashes.append(bhs)
                if req_blks or p_hashes or b_hashes:
                    ensure_required_blks(
                        root,
                        req_blks,
                        path_hashes=p_hashes,
                        bundle_hashes=b_hashes,
                        include_deps=True,
                        log_cb=_safe_log,
                        label=f"map {sname}",
                        sync_index=True,
                    )
                    ref_m = load_oz_map_index().get(sname)
                    if isinstance(ref_m, dict):
                        entry = ref_m
                if _EXPORT_CANCEL.is_set():
                    return 130
                if not _zzz_cab_map_exists():
                    _emit(_safe_log, f"WARNING: CABMap ZZZ.bin not available for {sname}; skipping.")
                    return 1
                dest = base_out / sname
                dest.mkdir(parents=True, exist_ok=True)
                rc = 0
                st = entry.get("streaming")
                bs = entry.get("base_scene")
                extra_scenes = [
                    es for es in (entry.get("extra_scenes") or ())
                    if isinstance(es, dict) and es.get("blk")
                ]
                has_st = isinstance(st, dict) and bool(st.get("blks")) and bool(st.get("hashes"))
                has_bs = isinstance(bs, dict) and bool(bs.get("blk"))

                def _do_streaming() -> int:
                    if _EXPORT_CANCEL.is_set():
                        return 130
                    stream_blks = [
                        p for b in st["blks"]
                        if (p := cfg.resolve_blk_path(root, b)) is not None
                    ]
                    if not stream_blks:
                        return 0
                    _emit(
                        _safe_log,
                        f"Exporting {sname} Streaming ({len(st['hashes'])} sectors across {len(stream_blks)} .blk(s)) -> {dest / 'Streaming'}",
                    )
                    hash_file: Path | None = None
                    try:
                        with tempfile.NamedTemporaryFile("w", suffix=".hashes", delete=False, encoding="utf-8") as hf:
                            hf.write("\n".join(str(h) for h in st["hashes"]) + "\n")
                            hash_file = Path(hf.name)
                        return export_blks_batch(
                            stream_blks,
                            dest / "Streaming",
                            types=map_types,
                            export_mode="Convert",
                            log_cb=_safe_log,
                            use_cab_map=True,
                            diffuse_only=(not export_shaders),
                            skip_proxies=True,
                            container_hash_file=hash_file,
                            group_assets="BySource",
                            skip_animations=True,
                        )
                    finally:
                        if hash_file is not None:
                            hash_file.unlink(missing_ok=True)

                def _do_basescene() -> int:
                    if _EXPORT_CANCEL.is_set():
                        return 130
                    bs_path = cfg.resolve_blk_path(root, bs["blk"])
                    if bs_path is None:
                        return 0
                    _emit(
                        _safe_log,
                        f"Exporting {sname} BaseScene ({bs_path.name}, cab={bs.get('cab', '')}) -> {dest / 'BaseScene'}",
                    )
                    return export_blk_asset_types(
                        bs_path,
                        dest / "BaseScene",
                        types=map_types,
                        export_mode="Convert",
                        log_cb=_safe_log,
                        map_op="CABMap",
                        map_name="ZZZ",
                        diffuse_only=(not export_shaders),
                        skip_proxies=True,
                        cab_filter=bs.get("cab", ""),
                        group_assets="BySource",
                        skip_animations=True,
                    )

                def _do_extrascene(idx: int, es: dict) -> int:
                    if _EXPORT_CANCEL.is_set():
                        return 130
                    es_path = cfg.resolve_blk_path(root, es["blk"])
                    if es_path is None:
                        return 0
                    sub_dir = dest / f"ExtraScene_{idx}"
                    _emit(
                        _safe_log,
                        f"Exporting {sname} ExtraScene_{idx} ({es_path.name}, cab={es.get('cab', '')}) -> {sub_dir}",
                    )
                    return export_blk_asset_types(
                        es_path,
                        sub_dir,
                        types=map_types,
                        export_mode="Convert",
                        log_cb=_safe_log,
                        map_op="CABMap",
                        map_name="ZZZ",
                        diffuse_only=(not export_shaders),
                        skip_proxies=True,
                        cab_filter=es.get("cab", ""),
                        group_assets="BySource",
                        skip_animations=True,
                    )

                sub_count = int(has_st) + int(has_bs) + len(extra_scenes)
                if workers > 1 and len(oz_targets) == 1 and sub_count >= 2:
                    with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, sub_count)) as subpool:
                        subfuts = []
                        if has_st:
                            subfuts.append(subpool.submit(_do_streaming))
                        if has_bs:
                            subfuts.append(subpool.submit(_do_basescene))
                        for idx, es in enumerate(extra_scenes):
                            subfuts.append(subpool.submit(_do_extrascene, idx, es))
                        for sfut in subfuts:
                            rc_sub = sfut.result()
                            if rc_sub != 0 and rc == 0:
                                rc = rc_sub
                else:
                    if has_st:
                        rc_st = _do_streaming()
                        if rc_st != 0:
                            rc = rc_st
                    if has_bs and not _EXPORT_CANCEL.is_set():
                        rc_bs = _do_basescene()
                        if rc_bs != 0:
                            rc = rc_bs
                    for idx, es in enumerate(extra_scenes):
                        if _EXPORT_CANCEL.is_set():
                            return 130
                        rc_es = _do_extrascene(idx, es)
                        if rc_es != 0 and rc == 0:
                            rc = rc_es

                if _EXPORT_CANCEL.is_set():
                    return 130
                try:
                    from . import lighting

                    lighting.extract_map_lights(sname, dest, game_root=root, log_cb=_safe_log)
                except Exception as exc:
                    _emit(_safe_log, f"WARN map lighting extract skipped for {sname}: {exc}")
                if rc == 0 or list(dest.rglob("*.fbx")):
                    rc_glb = _convert_dir_to_glb(dest, sname, log_cb=_safe_log)
                    if rc_glb != 0:
                        rc = rc_glb
                if export_shaders:
                    _copy_or_extract_material_shaders(dest, root, log_cb=_safe_log)
                return rc

            last_rc = 0
            if workers > 1 and len(oz_targets) > 1:
                with concurrent.futures.ThreadPoolExecutor(max_workers=min(workers, len(oz_targets))) as pool:
                    futs = [pool.submit(_export_one_oz_map, sname, entry) for sname, entry in oz_targets]
                    for fut in concurrent.futures.as_completed(futs):
                        rc_one = fut.result()
                        if rc_one != 0:
                            last_rc = rc_one
            else:
                for sname, entry in oz_targets:
                    if _EXPORT_CANCEL.is_set():
                        return 130
                    rc_one = _export_one_oz_map(sname, entry)
                    if rc_one != 0:
                        last_rc = rc_one
            return 130 if _EXPORT_CANCEL.is_set() else last_rc

    stages = load_curated_map_index()
    if cfg.can_run_cli() and stages:
        files_root = cfg.resolve_files_root(game_root or cfg.GAME_ROOT)
        blocks_dir = files_root / "Blocks"
        targets = (
            [(stage_name, stages[stage_name])]
            if stage_name and stage_name.lower() != "all" and stage_name in stages
            else list(stages.items()) if (not stage_name or stage_name.lower() == "all") else []
        )
        if targets:
            base_out = out_dir or (cfg.FINAL_ROOT / "Exports")
            last_rc = 0
            for sname, blocks in targets:
                if _EXPORT_CANCEL.is_set():
                    return 130
                resolved = ensure_required_blks(
                    game_root or cfg.GAME_ROOT,
                    blocks,
                    include_deps=True,
                    log_cb=log_cb,
                    label=sname,
                    sync_index=True,
                )
                if not resolved:
                    continue
                dest = base_out / sname
                cab_active = _zzz_cab_map_exists()
                _emit(
                    log_cb,
                    f"Exporting map {sname} ({len(resolved)} .blk(s)) via AnimeStudio.CLI "
                    f"({'CABMap' if cab_active else 'fallback'} mode) -> {dest}",
                )
                if cab_active:
                    map_types = ["GameObject"]
                    if export_shaders:
                        map_types.append("Shader")
                    clean_stage = re.sub(r"^(?:Stage|Env|Scene|Map)_", "", sname)
                    st_toks = [t.lower() for t in clean_stage.split("_") if len(t) >= 3 and not t.isdigit()]
                    stage_tokens_str = ",".join(st_toks)
                    rc = export_blks_batch(
                        resolved, dest,
                        types=map_types,
                        export_mode="Convert",
                        name_filter="",
                        log_cb=log_cb,
                        use_cab_map=True,
                        diffuse_only=(not export_shaders),
                        skip_proxies=True,
                        stage_tokens=stage_tokens_str,
                    )
                else:
                    map_types = ["Mesh", "Texture2D", "GameObject", "Animator", "Material"]
                    if export_shaders:
                        map_types.append("Shader")
                    rc = export_blks_batch(
                        resolved, dest,
                        types=map_types,
                        export_mode="Convert",
                        name_filter="",
                        log_cb=log_cb,
                        use_cab_map=False,
                    )
                    _mat_map, mat_blks, mat_texs = resolve_material_textures(dest)
                    tex_blk_names, tex_pat = load_stage_texture_blocks_for_dir(sname, dest)
                    all_tex_blks = list(dict.fromkeys(mat_blks + tex_blk_names))[:96]
                    if all_tex_blks and not _EXPORT_CANCEL.is_set():
                        seen_names = {p.name for p in resolved}
                        extra_tex = [
                            blocks_dir / os.path.basename(b)
                            for b in all_tex_blks
                            if os.path.basename(b) not in seen_names and (blocks_dir / os.path.basename(b)).is_file()
                        ]
                        if extra_tex:
                            extra_pat = tex_pat
                            if mat_texs:
                                mat_re = "|".join(re.escape(t) for t in mat_texs[:300])
                                extra_pat = f"(?:{tex_pat})|(?:^(?:{mat_re})$)" if tex_pat else f"^(?:{mat_re})$"
                            _emit(log_cb, f"Exporting shared map Texture2Ds ({len(extra_tex)} .blk(s), {len(_mat_map)} Material PathIDs resolved) -> {dest}")
                            export_blks_batch(
                                extra_tex, dest,
                                types=["Texture2D"],
                                export_mode="Convert",
                                name_filter=extra_pat,
                                log_cb=log_cb,
                                use_cab_map=False,
                            )
                if _EXPORT_CANCEL.is_set():
                    return 130
                if rc == 0 or (dest.exists() and (any(dest.rglob("*.fbx")) or any(dest.rglob("*.obj")))):
                    rc_glb = _convert_dir_to_glb(dest, sname, log_cb=log_cb)
                    if rc_glb != 0:
                        rc = rc_glb
                if rc != 0:
                    last_rc = rc
            return 130 if _EXPORT_CANCEL.is_set() else last_rc
    if not cfg.can_run_cli():
        raise FileNotFoundError(
            "AnimeStudio.CLI.exe or runtime is unavailable. Open Tools & Dependencies (or run `openzenless setup-tools`)."
        )
    raise KeyError(f"Map or stage '{stage_name}' not found in OZ index.")


def _resolve_unique_blks(game_root: Path, blk_refs: list[str]) -> list[Path]:
    resolved: list[Path] = []
    seen: set[Path] = set()
    for b in blk_refs:
        rp = cfg.resolve_blk_path(game_root, str(b))
        if rp is None:
            continue
        try:
            rrp = rp.resolve()
        except Exception:
            rrp = rp
        if rrp not in seen:
            seen.add(rrp)
            resolved.append(rp)
    return resolved


def export_fonts(
    game_root: Path,
    out_dir: Path,
    source_path: Path | None = None,
    log_cb=None,
) -> int:
    """Export Font (TTF/OTF) assets from cached font blocks (or fallback to Blocks/)."""
    if source_path is not None and source_path.is_file():
        return export_blk_asset_types(source_path, out_dir, ["Font"], "Convert", log_cb=log_cb)
    font_refs = load_font_blocks()
    resolved = (
        ensure_required_blks(game_root, font_refs, include_deps=False, log_cb=log_cb, label="fonts", sync_index=False)
        if font_refs
        else []
    )
    if resolved:
        _emit(log_cb, f"Exporting Fonts from {len(resolved)} indexed .blk(s) -> {out_dir}")
        return export_blks_batch(resolved, out_dir, ["Font"], "Convert", log_cb=log_cb)
    src = source_path if (source_path is not None and source_path.exists()) else (cfg.resolve_files_root(game_root) / "Blocks")
    return export_blk_asset_types(src, out_dir, ["Font"], "Convert", log_cb=log_cb)


def export_texture_section(
    sec_name: str,
    blks: list[str],
    game_root: Path,
    out_dir: Path,
    log_cb=None,
) -> int:
    """Export Texture2D & Sprite assets for a texture_sections_index section (split-APK safe)."""
    resolved = ensure_required_blks(game_root, blks, include_deps=False, log_cb=log_cb, label=sec_name, sync_index=False)
    if not resolved:
        raise FileNotFoundError(f"No .blk files found for section '{sec_name}' under {game_root}")
    dest = out_dir / sec_name.replace("/", "_")
    _emit(log_cb, f"Exporting section {sec_name} ({len(resolved)} .blk(s)) -> {dest}")
    return export_blks_batch(resolved, dest, ["Texture2D", "Sprite"], "Convert", log_cb=log_cb)


def export_spine_rig(
    rig_name: str,
    game_root: Path,
    out_dir: Path,
    log_cb=None,
) -> int:
    """Export paired Spine 2D .skel / .atlas TextAssets and textures."""
    spine_map = load_oz_media_index().get("spine") or {}
    key = rig_name if rig_name in spine_map else next((k for k in spine_map if k.lower() == rig_name.lower()), None)
    if key is None:
        raise KeyError(f"Spine rig '{rig_name}' not found in oz_media_index.json")
    info = spine_map[key]
    resolved = ensure_required_blks(
        game_root, list(info.get("blks") or []), include_deps=False, log_cb=log_cb, label=f"Spine {key}", sync_index=False
    )
    if not resolved:
        raise FileNotFoundError(f"No .blk files resolved for Spine rig '{key}' under {game_root}")
    stem = info.get("name") or key
    dest = out_dir / "Spine" / stem
    _emit(log_cb, f"Exporting Spine 2D rig {stem} from {len(resolved)} .blk(s) -> {dest}")
    return export_blks_batch(
        resolved,
        dest,
        types=["TextAsset", "Texture2D"],
        export_mode="Convert",
        name_filter=rf"(?i)^{re.escape(stem)}(?:\.|_|$)",
        log_cb=log_cb,
    )


def export_ui_sprite_group(
    group_key: str,
    game_root: Path,
    out_dir: Path,
    log_cb=None,
) -> int:
    """Export a curated UI Sprite bucket (portraits, mindscapes, W-Engines, icons, etc.)."""
    ui_map = load_oz_media_index().get("ui_sprites") or {}
    key = group_key if group_key in ui_map else next((k for k in ui_map if k.lower() == group_key.lower()), None)
    if key is None:
        raise KeyError(f"UI Sprite pack '{group_key}' not found in oz_media_index.json")
    info = ui_map[key]
    resolved = ensure_required_blks(
        game_root, list(info.get("blks") or []), include_deps=False, log_cb=log_cb, label=f"Sprites {key}", sync_index=False
    )
    if not resolved:
        raise FileNotFoundError(f"No .blk files resolved for UI Sprite pack '{key}' under {game_root}")
    dest = out_dir / "UI_Sprites" / key
    _emit(log_cb, f"Exporting UI Sprite pack '{info.get('label', key)}' ({len(resolved)} .blk(s)) -> {dest}")
    return export_blks_batch(
        resolved,
        dest,
        types=["Sprite", "Texture2D"],
        export_mode="Convert",
        name_filter=str(info.get("name_pattern") or ""),
        log_cb=log_cb,
    )


def export_data_pack(
    pack_key: str,
    game_root: Path,
    out_dir: Path,
    log_cb=None,
) -> int:
    """Export an indexed TextAsset/Shader data pack (subtitles, textmap_en, .cloth, .human, dialogue graphs, shaders)."""
    data_map = load_oz_media_index().get("data_packs") or {}
    key = pack_key if pack_key in data_map else next((k for k in data_map if k.lower() == pack_key.lower()), None)
    if key is None:
        if pack_key.lower() == "textmap_en":
            key = "textmap_en"
            info = {"label": "English Game Text & Dialogue (TextMap)", "blks": [], "types": ["TextAsset"], "name_pattern": ""}
        else:
            raise KeyError(f"Data pack '{pack_key}' not found in oz_media_index.json")
    else:
        info = data_map[key]
    blks = list(info.get("blks") or [])
    if not blks and key == "shaders":
        blks = load_shader_blocks()
    dest = out_dir / "Data" / key

    if key == "subtitles":
        dest.mkdir(parents=True, exist_ok=True)
        non_data_blks = [b for b in blks if "/data/" not in str(b).replace("\\", "/").lower()]
        data_blks = [b for b in blks if "/data/" in str(b).replace("\\", "/").lower()]
        resolved_timing = (
            ensure_required_blks(
                game_root, non_data_blks, include_deps=False, log_cb=log_cb, label="Data subtitles", sync_index=False
            )
            if non_data_blks
            else []
        )
        if data_blks and find_english_textmap_blk(game_root) is None:
            ensure_required_blks(
                game_root, data_blks, include_deps=False, log_cb=log_cb, label="Data subtitles (TextMap)", sync_index=False
            )
        rc_timing = 0
        timing_files: list[Path] = []
        if resolved_timing:
            timing_dir = dest / "timing_json"
            _emit(log_cb, f"Exporting Subtitle timing JSONs ({len(resolved_timing)} .blk(s)) -> {timing_dir}")
            rc_timing = export_blks_batch(
                resolved_timing,
                timing_dir,
                types=["TextAsset"],
                export_mode="Convert",
                name_filter=r"(?i)(?:subtitle|^C\d{2,3}_CS\d{2,3})",
                log_cb=log_cb,
            )
            timing_files = [p for p in timing_dir.rglob("*") if p.is_file()]
        kv, en_blk = extract_english_textmap(game_root, log_cb=log_cb)
        wrote_tm = False
        if kv:
            cs_groups: dict[str, dict[str, str]] = {}
            dialogue_lines: dict[str, str] = {}
            txt_lines: list[str] = []
            for k in sorted(kv):
                v = kv[k]
                if k.startswith(("CS_", "Cutscene")) or re.match(r"^CS\d", k):
                    parts = k.split("_")
                    grp_k = "_".join(parts[:3]) if len(parts) >= 3 else parts[0]
                    cs_groups.setdefault(grp_k, {})[k] = v
                elif k.startswith(("Main_", "GalGame_", "PartnerTalk_", "Side_", "Companion_", "Comic_")) and v:
                    dialogue_lines[k] = v
            (dest / "cutscene_subtitles_en.json").write_text(
                json.dumps(cs_groups, indent=2, ensure_ascii=False), encoding="utf-8"
            )
            for grp_k in sorted(cs_groups):
                txt_lines.append(f"=== {grp_k} ===")
                for lk, lv in cs_groups[grp_k].items():
                    txt_lines.append(f"{lk}: {lv}")
                txt_lines.append("")
            (dest / "cutscene_subtitles_en.txt").write_text("\n".join(txt_lines), encoding="utf-8")
            (dest / "dialogue_subtitles_en.json").write_text(
                json.dumps(dialogue_lines, indent=2, ensure_ascii=False), encoding="utf-8"
            )
            wrote_tm = True
            cs_total = sum(len(g) for g in cs_groups.values())
            _emit(
                log_cb,
                f"Decoded English subtitles from {en_blk.name if en_blk else 'TextMap'}: "
                f"{cs_total:,} cutscene lines + {len(dialogue_lines):,} dialogue lines -> {dest}",
            )
        if wrote_tm or timing_files:
            return 0
        return rc_timing or 1

    if key == "textmap_en":
        dest.mkdir(parents=True, exist_ok=True)
        kv, en_blk = extract_english_textmap(game_root, log_cb=log_cb)
        if not kv:
            _emit(log_cb, "[WARN] Could not locate or decode English TextMap in Blocks/Data/*.blk.")
            return 1
        out_json = dest / "textmap_en.json"
        out_json.write_text(json.dumps(dict(sorted(kv.items())), indent=2, ensure_ascii=False), encoding="utf-8")
        _emit(log_cb, f"Exported {len(kv):,} English TextMap entries ({en_blk.name if en_blk else 'TextMap'}) -> {out_json}")
        return 0

    resolved = ensure_required_blks(
        game_root, blks, include_deps=False, log_cb=log_cb, label=f"Data {key}", sync_index=False
    )
    if not resolved:
        raise FileNotFoundError(f"No .blk files resolved for data pack '{key}' under {game_root}")
    types = list(info.get("types") or ["TextAsset"])
    _emit(log_cb, f"Exporting Data Pack '{info.get('label', key)}' ({len(resolved)} .blk(s)) -> {dest}")
    return export_blks_batch(
        resolved,
        dest,
        types=types,
        export_mode="Convert",
        name_filter=str(info.get("name_pattern") or ""),
        log_cb=log_cb,
    )


def _infer_audio_lang_hint(pck: Path) -> str:
    norm = str(pck).replace("\\", "/")
    if "/En/" in norm:
        return "English"
    if pck.parent.name in ("En", "Jp", "Cn", "Kr"):
        return pck.parent.name
    return "SFX"


def _resolve_wem_dest(
    out_dir: Path,
    lang_hint: str,
    pck_stem: str,
    entry_name: str,
    mapper,
    multi_pck: bool,
    bank_stem: str = "",
) -> tuple[Path, bool]:
    stem = Path(entry_name).stem.lower()
    is_wem = entry_name.lower().endswith(".wem")
    res = mapper.get_key(stem, addLang=True) if (mapper and is_wem) else None
    if res:
        rel_path, raw_lang = res[0], (res[1] or lang_hint)
        lang = raw_lang.split("(")[0].strip() if "(" in raw_lang else raw_lang
        return out_dir / lang / (rel_path.replace("\\", "/").lstrip("/") + ".wem"), True
    if bank_stem:
        return out_dir / lang_hint / "SoundBanks" / pck_stem / bank_stem / entry_name, False
    if mapper is not None:
        return out_dir / lang_hint / "_Unresolved" / pck_stem / entry_name, False
    sub_out = out_dir / pck_stem if multi_pck else out_dir
    return sub_out / entry_name, False


def _decode_wav_jobs(wav_jobs: list[tuple[Path, Path]]) -> None:
    if not wav_jobs:
        return
    def _decode_one(job: tuple[Path, Path]):
        w_src, w_dst = job
        proc = subprocess.run(
            [str(cfg.VGMSTREAM_CLI), "-o", str(w_dst), str(w_src)],
            capture_output=True, text=True,
            encoding="utf-8", errors="replace",
            **cfg.subprocess_no_window_kwargs(),
        )
        if proc.returncode == 0 and w_dst.is_file():
            w_src.unlink(missing_ok=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=cfg.adaptive_worker_count("audio", max_workers=12)) as pool:
        list(pool.map(_decode_one, wav_jobs))


def _ensure_audio_tools(need_map: bool, decode_wav: bool, log_cb=None) -> bool:
    """Auto-install AnimeWwise nap.map / vgmstream-cli when needed and return effective decode_wav flag."""
    if need_map and not cfg.NAP_MAP_FILE.is_file():
        try:
            from . import tools

            tools.ensure_extractor_tools(log_cb=log_cb, install_wine=False, install_vgmstream=False)
        except Exception as exc:
            _emit(log_cb, f"[WARN] AnimeWwise auto-fetch note: {exc}")
    if decode_wav and not cfg.VGMSTREAM_CLI.is_file():
        try:
            from . import tools

            tools.ensure_vgmstream(log_cb=log_cb)
        except Exception as exc:
            _emit(log_cb, f"[WARN] vgmstream auto-install note: {exc}")
    if decode_wav and not cfg.VGMSTREAM_CLI.is_file():
        _emit(log_cb, f"WARNING: vgmstream-cli not found at {cfg.VGMSTREAM_CLI}; keeping .wem files.")
        return False
    return decode_wav


def export_audio_pck(
    source_path: Path,
    out_dir: Path,
    limit: int = 0,
    use_wwise_map: bool = True,
    decode_wav: bool = False,
    extract_bnk: bool = True,
    log_cb=None,
) -> int:
    if not source_path.exists():
        raise FileNotFoundError(f"Audio source not found: {source_path}")
    is_single_bnk = source_path.is_file() and source_path.suffix.lower() == ".bnk"
    pcks = [] if is_single_bnk else ([source_path] if source_path.is_file() else sorted(source_path.rglob("*.pck")))
    if not is_single_bnk and not pcks:
        raise FileNotFoundError(f"No .pck files found in {source_path}")
    decode_wav = _ensure_audio_tools(use_wwise_map, decode_wav, log_cb=log_cb)
    mapper = None
    if use_wwise_map:
        _emit(log_cb, f"Loading AnimeWwise map: {cfg.NAP_MAP_FILE.name}...")
        mapper = load_wwise_mapper()
        if mapper is None:
            _emit(log_cb, "WARNING: nap.map not found; falling back to raw AKPK filenames.")

    out_dir.mkdir(parents=True, exist_ok=True)
    total = 0
    mapped_count = 0
    bnk_wem_count = 0

    if is_single_bnk:
        raw = source_path.read_bytes()
        lang_hint = _infer_audio_lang_hint(source_path)
        wems = extract_bnk_wems(raw)
        wav_jobs: list[tuple[Path, Path]] = []
        for wid, wbytes in wems:
            if _EXPORT_CANCEL.is_set():
                return 130
            dest, is_map = _resolve_wem_dest(
                out_dir, lang_hint, source_path.stem, f"{wid}.wem", mapper, False, bank_stem=source_path.stem
            )
            if is_map:
                mapped_count += 1
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(wbytes)
            if decode_wav:
                wav_jobs.append((dest, dest.with_suffix(".wav")))
        if not _EXPORT_CANCEL.is_set():
            _decode_wav_jobs(wav_jobs)
        _emit(log_cb, f"Extracted {len(wems)} embedded WEM(s) from {source_path.name} (mapped: {mapped_count})")
        return 130 if _EXPORT_CANCEL.is_set() else 0

    for pck in pcks:
        if _EXPORT_CANCEL.is_set():
            return 130
        ak = parse_akpk(pck)
        if ak.get("error"):
            _emit(log_cb, f"SKIP {pck.name}: {ak['error']}")
            continue
        entries = ak["entries"][:limit] if limit > 0 else ak["entries"]
        lang_hint = _infer_audio_lang_hint(pck)
        wav_jobs: list[tuple[Path, Path]] = []
        pck_bnk_wems = 0
        with pck.open("rb") as src:
            for e in entries:
                if _EXPORT_CANCEL.is_set():
                    return 130
                src.seek(e["offset"])
                raw = src.read(e["size"])
                is_bnk = e["name"].lower().endswith(".bnk") or raw[:4] == b"BKHD"
                if extract_bnk and is_bnk:
                    wems = extract_bnk_wems(raw)
                    if wems:
                        bank_stem = Path(e["name"]).stem
                        for wid, wbytes in wems:
                            dest, is_map = _resolve_wem_dest(
                                out_dir, lang_hint, pck.stem, f"{wid}.wem", mapper, len(pcks) > 1, bank_stem=bank_stem
                            )
                            if is_map:
                                mapped_count += 1
                            dest.parent.mkdir(parents=True, exist_ok=True)
                            dest.write_bytes(wbytes)
                            if decode_wav:
                                wav_jobs.append((dest, dest.with_suffix(".wav")))
                        pck_bnk_wems += len(wems)
                        bnk_wem_count += len(wems)
                        continue
                dest, is_map = _resolve_wem_dest(
                    out_dir, lang_hint, pck.stem, e["name"], mapper, len(pcks) > 1
                )
                if is_map:
                    mapped_count += 1
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(raw)
                if decode_wav and dest.suffix.lower() == ".wem":
                    wav_jobs.append((dest, dest.with_suffix(".wav")))
        if not _EXPORT_CANCEL.is_set():
            _decode_wav_jobs(wav_jobs)
        total += len(entries)
        _emit(
            log_cb,
            f"Unpacked {len(entries)} entries (+{pck_bnk_wems} .bnk WEMs) from {pck.name} "
            f"(mapped so far: {mapped_count})",
        )
    _emit(
        log_cb,
        f"Total audio entries extracted: {total} (+{bnk_wem_count} embedded .bnk WEMs, AnimeWwise mapped: {mapped_count})",
    )
    return 130 if _EXPORT_CANCEL.is_set() else 0


def scan_audio_groups(audio_root: Path, use_wwise_map: bool = True) -> list[dict]:
    """Fast AKPK header scan grouping mapped WEMs and SoundBanks by category/voice pack."""
    if not audio_root.exists():
        return []
    pcks = [audio_root] if audio_root.is_file() else sorted(audio_root.rglob("*.pck"))
    if not pcks:
        return []
    mapper = load_wwise_mapper() if use_wwise_map else None
    groups: dict[str, dict] = {}
    for pck in pcks:
        ak = parse_akpk(pck)
        if ak.get("error"):
            continue
        lang_hint = _infer_audio_lang_hint(pck)
        pck_str = str(pck)
        for e in ak.get("entries", ()):
            ename = e["name"]
            is_bnk = ename.lower().endswith(".bnk") or e.get("type") == "Wwise BNK"
            stem = Path(ename).stem.lower()
            res = mapper.get_key(stem, addLang=True) if (mapper and ename.lower().endswith(".wem")) else None
            if res:
                rel_path, raw_lang = res[0], (res[1] or lang_hint)
                lang = raw_lang.split("(")[0].strip() if "(" in raw_lang else raw_lang
                rel_unix = rel_path.replace("\\", "/").lstrip("/")
                parts = [p for p in rel_unix.split("/") if p]
                g_sub = "/".join(parts[:2]) if len(parts) >= 2 else (parts[0] if parts else "Misc")
                gkey = f"{lang}/{g_sub}"
                label = f"{lang} — {g_sub}"
                rel_dest = f"{lang}/{rel_unix}.wem"
            elif is_bnk:
                gkey = f"_bnk/{pck.stem}"
                label = f"SoundBanks (.bnk) — {pck.stem}"
                rel_dest = f"{lang_hint}/SoundBanks/{pck.stem}/{ename}"
            else:
                gkey = f"_unresolved/{lang_hint}/{pck.stem}"
                label = f"Unresolved SFX — {pck.stem} ({lang_hint})"
                rel_dest = f"{lang_hint}/_Unresolved/{pck.stem}/{ename}"
            grp = groups.setdefault(gkey, {
                "group_key": gkey,
                "label": label,
                "pck_paths": set(),
                "entries": [],
                "count": 0,
                "bnk_count": 0,
                "total_size": 0,
            })
            grp["pck_paths"].add(pck_str)
            grp["entries"].append((pck_str, int(e["offset"]), int(e["size"]), rel_dest, is_bnk))
            grp["count"] += 1
            if is_bnk:
                grp["bnk_count"] += 1
            grp["total_size"] += int(e["size"])
    out = []
    for gkey, grp in sorted(groups.items(), key=lambda kv: (kv[0].startswith("_"), kv[1]["label"].lower())):
        out.append({
            "group_key": grp["group_key"],
            "label": grp["label"],
            "pck_paths": sorted(grp["pck_paths"]),
            "entries": grp["entries"],
            "count": grp["count"],
            "bnk_count": grp["bnk_count"],
            "total_size": grp["total_size"],
        })
    return out


def export_audio_entries(
    entries: list[tuple],
    out_dir: Path,
    decode_wav: bool = False,
    extract_bnk: bool = True,
    log_cb=None,
) -> int:
    """Extract a selected list of ``(pck_path, offset, size, rel_dest, is_bnk)`` audio entries."""
    if not entries:
        return 0
    decode_wav = _ensure_audio_tools(extract_bnk, decode_wav, log_cb=log_cb)
    out_dir.mkdir(parents=True, exist_ok=True)
    mapper = load_wwise_mapper() if extract_bnk else None
    by_pck: dict[str, list[tuple[int, int, str, bool]]] = {}
    for pck_s, off, sz, rel_d, is_bnk in entries:
        by_pck.setdefault(pck_s, []).append((off, sz, rel_d, bool(is_bnk)))
    wav_jobs: list[tuple[Path, Path]] = []
    written = 0
    for pck_s, jobs in by_pck.items():
        pck = Path(pck_s)
        if not pck.is_file():
            continue
        lang_hint = _infer_audio_lang_hint(pck)
        with pck.open("rb") as src:
            for off, sz, rel_d, is_bnk in jobs:
                src.seek(off)
                raw = src.read(sz)
                if extract_bnk and (is_bnk or raw[:4] == b"BKHD"):
                    wems = extract_bnk_wems(raw)
                    if wems:
                        b_stem = Path(rel_d).stem
                        for wid, wbytes in wems:
                            dest, _ = _resolve_wem_dest(
                                out_dir, lang_hint, pck.stem, f"{wid}.wem", mapper, False, bank_stem=b_stem
                            )
                            dest.parent.mkdir(parents=True, exist_ok=True)
                            dest.write_bytes(wbytes)
                            written += 1
                            if decode_wav:
                                wav_jobs.append((dest, dest.with_suffix(".wav")))
                        continue
                dest = out_dir / rel_d.lstrip("/")
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(raw)
                written += 1
                if decode_wav and dest.suffix.lower() == ".wem":
                    wav_jobs.append((dest, dest.with_suffix(".wav")))
    _decode_wav_jobs(wav_jobs)
    _emit(log_cb, f"Extracted {written} audio file(s) -> {out_dir}")
    return 0


def export_full_game(
    game_root: Path,
    out_dir: Path,
    include_chars: bool = True,
    include_scenes: bool = True,
    include_fonts: bool = True,
    include_audio: bool = True,
    convert_glb: bool = False,
    use_wwise_map: bool = True,
    decode_wav: bool = False,
    dry_run: bool = False,
    log_cb=None,
    export_shaders: bool = False,
) -> int:
    files_root = cfg.resolve_files_root(game_root)
    chars = sorted(load_character_index().keys())
    maps = sorted(load_curated_map_index().keys())

    blocks_dir = files_root / "Blocks"
    audio_dir = files_root / "Audio"
    if not audio_dir.exists() and files_root.exists() and any(files_root.rglob("*.pck")):
        audio_dir = files_root
    has_pcks = audio_dir.exists() and any(audio_dir.rglob("*.pck"))
    has_cli = cfg.can_run_cli()
    can_source_blks = has_cli and (blocks_dir.exists() or cfg.is_auto_cdn_pull_enabled())

    chars_ready = include_chars and bool(chars) and can_source_blks
    scenes_ready = include_scenes and bool(maps) and can_source_blks
    fonts_ready = include_fonts and can_source_blks
    audio_ready = include_audio and has_pcks

    def _status_str(enabled: bool, ready: bool, detail: str, missing_reason: str) -> str:
        if not enabled:
            return "SKIPPED"
        return f"{detail} (READY)" if ready else f"{detail} (UNAVAILABLE: {missing_reason})"

    cli_or_blk_reason = (
        "missing AnimeStudio.CLI.exe or runtime"
        if not has_cli
        else "no local Blocks/ directory and On-Demand CDN pull disabled"
    )
    char_reason = "no character index found" if not chars else cli_or_blk_reason
    map_reason = "no curated maps found in index" if not maps else cli_or_blk_reason
    font_reason = cli_or_blk_reason

    _emit(log_cb, "=== OpenZenless Full Export Plan ===")
    _emit(log_cb, f"Game Root   : {files_root} ({'OK' if files_root.exists() else 'CDN / Virtual'})")
    _emit(log_cb, f"Output Root : {out_dir}")
    _emit(log_cb, f"Characters  : {_status_str(include_chars, chars_ready, f'{len(chars)} (GLB={convert_glb})', char_reason)}")
    _emit(log_cb, f"Curated Maps: {_status_str(include_scenes, scenes_ready, f'{len(maps)}', map_reason)}")
    _emit(log_cb, f"Fonts       : {_status_str(include_fonts, fonts_ready, 'Blocks/*.blk', font_reason)}")
    _emit(log_cb, f"Audio (.pck): {_status_str(include_audio, audio_ready, f'AnimeWwise={use_wwise_map}, WAV={decode_wav}', 'no .pck files found')}")
    if dry_run:
        _emit(log_cb, "[DRY RUN] No files were modified.")
        return 0

    if not files_root.exists() and not cfg.is_auto_cdn_pull_enabled():
        _emit(log_cb, f"[ERROR] Game root does not exist: {files_root}")
        return 1

    out_dir.mkdir(parents=True, exist_ok=True)
    ran_any = False
    had_errors = False

    if include_chars:
        if not chars_ready:
            _emit(log_cb, f"[SKIP] Characters: {char_reason}")
        else:
            ran_any = True
            for idx, ch in enumerate(chars, 1):
                if _EXPORT_CANCEL.is_set():
                    return 130
                _emit(log_cb, f"[{idx}/{len(chars)}] Exporting character {ch}...")
                try:
                    rc = export_character_full(
                        ch, out_dir=out_dir / "Characters", convert_glb=convert_glb, log_cb=log_cb,
                        game_root=game_root, export_shaders=export_shaders,
                    )
                    if rc == 130 or _EXPORT_CANCEL.is_set():
                        return 130
                    if rc != 0:
                        had_errors = True
                        _emit(log_cb, f"[WARN] Character {ch} exited with code {rc}")
                except Exception as exc:
                    had_errors = True
                    _emit(log_cb, f"[ERROR] Character {ch} failed: {exc}")

    if include_scenes and not _EXPORT_CANCEL.is_set():
        if not scenes_ready:
            _emit(log_cb, f"[SKIP] Curated Maps: {map_reason}")
        else:
            ran_any = True
            _emit(log_cb, "Exporting curated maps...")
            try:
                rc = export_scene_map(
                    "all", resume=True, workers=1, out_dir=out_dir / "Maps_Combined",
                    log_cb=log_cb, game_root=game_root, export_shaders=export_shaders,
                )
                if rc == 130 or _EXPORT_CANCEL.is_set():
                    return 130
                if rc != 0:
                    had_errors = True
                    _emit(log_cb, f"[WARN] Curated Maps exited with code {rc}")
            except Exception as exc:
                had_errors = True
                _emit(log_cb, f"[ERROR] Curated Maps failed: {exc}")

    if include_fonts and not _EXPORT_CANCEL.is_set():
        if not fonts_ready:
            _emit(log_cb, f"[SKIP] Fonts: {font_reason}")
        else:
            ran_any = True
            _emit(log_cb, "Exporting all Fonts...")
            try:
                rc = export_fonts(game_root, out_dir / "Fonts", log_cb=log_cb)
                if rc == 130 or _EXPORT_CANCEL.is_set():
                    return 130
                if rc != 0:
                    had_errors = True
                    _emit(log_cb, f"[WARN] Fonts export exited with code {rc}")
            except Exception as exc:
                had_errors = True
                _emit(log_cb, f"[ERROR] Fonts export failed: {exc}")

    if include_audio and not _EXPORT_CANCEL.is_set():
        if not audio_ready:
            _emit(log_cb, f"[SKIP] Audio: no .pck files found under {files_root}")
        else:
            ran_any = True
            _emit(log_cb, "Unpacking & organizing Wwise .pck archives...")
            try:
                rc = export_audio_pck(
                    audio_dir, out_dir / "Audio",
                    use_wwise_map=use_wwise_map, decode_wav=decode_wav, log_cb=log_cb,
                )
                if rc == 130 or _EXPORT_CANCEL.is_set():
                    return 130
                if rc != 0:
                    had_errors = True
            except Exception as exc:
                had_errors = True
                _emit(log_cb, f"[ERROR] Audio export failed: {exc}")

    if _EXPORT_CANCEL.is_set():
        return 130
    if not ran_any:
        _emit(log_cb, "=== Full Export Finished (no stages were runnable with current source/tool configuration) ===")
        return 1
    _emit(log_cb, f"=== Full Export Complete{' (with warnings/errors)' if had_errors else ''} ===")
    return 1 if had_errors else 0


def export_vfx_prefab(
    eff_name: str,
    game_root: Path | None = None,
    out_root: Path | None = None,
    force: bool = False,
    log_cb=None,
) -> int:
    """Export a single `Eff_*` prefab into `<out_root>/Effects/<name>/vfx_bundle.json`."""
    from . import vfx

    out = vfx.export_vfx_prefab(
        eff_name, game_root=game_root, out_root=out_root, force=force, log_cb=log_cb
    )
    return 0 if out is not None and out.is_file() else 1


def export_character_effects(
    char_name: str,
    char_dir: Path,
    game_root: Path | None = None,
    out_root: Path | None = None,
    max_effects: int = 24,
    log_cb=None,
) -> int:
    """Extract character AnimatorEventPattern triggers and VFX bundles into `char_dir/effect_events.json`."""
    from . import vfx

    out = vfx.export_character_effects(
        char_name,
        char_dir,
        game_root=game_root,
        out_root=out_root,
        max_effects=max_effects,
        log_cb=log_cb,
    )
    return 0 if out is not None and out.is_file() else 1


def export_scene_effects(
    map_name: str,
    map_dir: Path,
    game_root: Path | None = None,
    out_root: Path | None = None,
    max_effects: int = 16,
    log_cb=None,
) -> int:
    """Extract ambient `Eff_*` VFX prefabs for a map into `map_dir/scene_effects.json`."""
    from . import vfx

    out = vfx.export_scene_effects(
        map_name,
        map_dir,
        game_root=game_root,
        out_root=out_root,
        max_effects=max_effects,
        log_cb=log_cb,
    )
    return 0 if out is not None and out.is_file() else 1


def _copy_or_extract_material_shaders(
    asset_dir: Path,
    game_root: Path | None = None,
    log_cb=None,
) -> int:
    """Copy matching cached `.shader` sources referenced by exported Material JSONs into `<asset_dir>/Shader`."""
    _ = game_root
    asset_dir = Path(asset_dir)
    if not asset_dir.is_dir():
        return 0
    shader_refs: set[str] = set()
    for jf in asset_dir.rglob("*.json"):
        if jf.name.lower() in ("shaders_index.json", "scene_lights.json", "effect_events.json", "scene_effects.json"):
            continue
        try:
            doc = json.loads(jf.read_text(encoding="utf-8", errors="ignore"))
        except Exception:
            continue
        if not isinstance(doc, dict):
            continue
        sh_obj = doc.get("m_Shader")
        if isinstance(sh_obj, dict):
            nm = str(sh_obj.get("Name") or sh_obj.get("m_Name") or "").strip()
            if nm and not nm.startswith("Hidden/"):
                shader_refs.add(nm)
    if not shader_refs:
        return 0

    cand_dirs: list[Path] = []
    for gr in cfg.get_export_search_roots():
        sd = gr / "Shaders"
        if sd.is_dir():
            cand_dirs.append(sd)
    sh_by_stem: dict[str, Path] = {}
    for sd in cand_dirs:
        for sp in sd.rglob("*.shader"):
            sh_by_stem.setdefault(sp.stem.lower(), sp)

    if not sh_by_stem:
        _emit(
            log_cb,
            f"Note: {len(shader_refs)} shader(s) referenced in materials; extract full cache via Fonts & Game Data -> In-Game Shaders (.shader).",
        )
        return 0

    out_sd = asset_dir / "Shader"
    copied = 0
    for nm in sorted(shader_refs):
        san = re.sub(r"[^A-Za-z0-9_.-]+", "_", nm).strip("_").lower()
        tail = nm.rsplit("/", 1)[-1].lower()
        hit = sh_by_stem.get(san) or sh_by_stem.get(tail)
        if hit is None:
            hit = next((p for st, p in sh_by_stem.items() if san in st or st.endswith(f"_{tail}")), None)
        if hit is not None and hit.is_file():
            out_sd.mkdir(parents=True, exist_ok=True)
            dst = out_sd / hit.name
            if not dst.exists():
                shutil.copy2(hit, dst)
            copied += 1
    if copied:
        _emit(log_cb, f"Matched {copied}/{len(shader_refs)} referenced .shader source(s) -> {out_sd}")
    return copied


def export_map_lights(
    map_name: str,
    map_dir: Path,
    game_root: Path | None = None,
    max_lights: int = 512,
    log_cb=None,
) -> int:
    """Extract Unity Light & RenderSettings data for a map into `<map_dir>/scene_lights.json`."""
    from . import lighting

    out = lighting.extract_map_lights(
        map_name,
        map_dir,
        game_root=game_root,
        max_lights=max_lights,
        log_cb=log_cb,
    )
    return 0 if out is not None and out.is_file() else 1


def export_game_shaders(
    out_dir: Path,
    game_root: Path | None = None,
    shader_filter: str = "",
    log_cb=None,
) -> int:
    """Batch-export decompiled Unity `.shader` files across indexed shader blocks into `<out_dir>/Shaders`."""
    if not cfg.can_run_cli():
        raise FileNotFoundError(
            "AnimeStudio.CLI.exe or runtime is unavailable. Open Tools & Dependencies (or run `openzenless setup-tools`)."
        )
    root = Path(game_root) if game_root else cfg.GAME_ROOT
    blk_refs: list[str] = list(load_shader_blocks())
    rec_p = cfg.CACHE_DIR / "asset_map" / "oz_index_records.jsonl"
    if rec_p.is_file():
        try:
            with rec_p.open("r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    if '"Shader"' not in line:
                        continue
                    try:
                        rec = json.loads(line)
                    except Exception:
                        continue
                    if rec.get("type") == "Shader" and rec.get("blk"):
                        blk_refs.append(str(rec["blk"]))
        except OSError:
            pass

    resolved = _resolve_unique_blks(root, blk_refs)
    if not resolved:
        _emit(log_cb, "No local Shader .blk files found to extract.")
        return 1

    # Smallest blocks first so shader extraction yields quick progress
    resolved.sort(key=lambda p: p.stat().st_size if p.is_file() else 0)
    dest_base = Path(out_dir)
    dest = dest_base if dest_base.name.lower() == "shaders" else (dest_base / "Shaders")
    dest.mkdir(parents=True, exist_ok=True)
    _emit(log_cb, f"Extracting in-game Shaders across {len(resolved)} .blk(s) -> {dest}")

    chunk_size = 6
    name_pat = re.escape(shader_filter.strip()) if shader_filter.strip() else ""
    for i in range(0, len(resolved), chunk_size):
        if _EXPORT_CANCEL.is_set():
            return 130
        batch = resolved[i : i + chunk_size]
        _emit(log_cb, f"Shader batch {i // chunk_size + 1}/{(len(resolved) + chunk_size - 1) // chunk_size} ({len(batch)} .blk)...")
        export_blks_batch(
            batch,
            dest,
            types=["Shader"],
            export_mode="Convert",
            name_filter=name_pat,
            log_cb=log_cb,
            use_cab_map=False,
            group_assets="ByType",
            skip_animations=True,
        )

    shader_files = sorted(dest.rglob("*.shader"))
    index_entries: list[dict] = []
    hdr_re = re.compile(r'^\s*Shader\s+"([^"]+)"', re.MULTILINE)
    pass_re = re.compile(r'^\s*Name\s+"([^"]+)"', re.MULTILINE)
    for sp in shader_files:
        try:
            txt = sp.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            txt = ""
        m_sh = hdr_re.search(txt[:4000])
        passes = pass_re.findall(txt[:32000])
        index_entries.append({
            "file": str(sp.relative_to(dest)),
            "shader": m_sh.group(1) if m_sh else sp.stem,
            "passes": list(dict.fromkeys(passes)),
            "size": sp.stat().st_size if sp.is_file() else 0,
        })
    (dest / "shaders_index.json").write_text(
        json.dumps({"count": len(index_entries), "shaders": index_entries}, indent=2),
        encoding="utf-8",
    )
    _emit(log_cb, f"Exported {len(shader_files)} .shader file(s) -> {dest}")
    return 0 if shader_files else 1
