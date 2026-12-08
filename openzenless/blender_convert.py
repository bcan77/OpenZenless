"""Standalone Blender script for ZZZ FBX/OBJ -> GLB and pre-rigged .blend conversion."""
from __future__ import annotations

import json as _json
import math as _bmath
import os
import re as _re
import sys
import zlib as _zlib
from pathlib import Path as _Path

import bpy
import numpy as _np
from mathutils import Matrix as _Mat, Quaternion as _Quat, Vector as _Vec


def _load_blender_cfg() -> dict:
    cfg_env = os.environ.get("OPENZENLESS_BLENDER_CFG", "").strip()
    if cfg_env and os.path.isfile(cfg_env):
        with open(cfg_env, "r", encoding="utf-8") as _fh:
            return _json.load(_fh)
    if "--" in sys.argv:
        _idx = sys.argv.index("--")
        if _idx + 1 < len(sys.argv) and os.path.isfile(sys.argv[_idx + 1]):
            with open(sys.argv[_idx + 1], "r", encoding="utf-8") as _fh:
                return _json.load(_fh)
    raise RuntimeError("Missing OPENZENLESS_BLENDER_CFG path for blender_convert.py")


_CFG = _load_blender_cfg()

bpy.ops.wm.read_factory_settings(use_empty=True)
sc = bpy.context.scene
sc.render.threads_mode = 'AUTO'
try:
    _cp = bpy.context.preferences.addons['cycles'].preferences
    for _bt in ('OPTIX', 'CUDA', 'HIP', 'ONEAPI'):
        try:
            _cp.compute_device_type = _bt
            _cp.get_devices()
            if any(d.type != 'CPU' for d in _cp.devices):
                for _d in _cp.devices:
                    _d.use = (_d.type != 'CPU')
                break
        except Exception:
            pass
except Exception:
    pass

hold = bpy.data.collections.new('Hold')
hold.use_fake_user = True
_canonical_img_names = {}

def _img_key(img):
    fp = getattr(img, 'filepath', '') or ''
    if fp:
        try:
            ap = bpy.path.abspath(fp)
            if os.path.isfile(ap):
                return 'file:' + os.path.basename(ap).lower() + ':' + str(os.path.getsize(ap))
        except Exception:
            pass
    nm = os.path.splitext(os.path.basename(fp or img.name))[0].lower()
    nm = _re.sub(r'(?:\.[0-9]+|\s*\([0-9]+\))$', '', nm)
    return 'stem:' + nm

def _mat_nodes_ok(m):
    if m is None or not m.node_tree:
        return False
    return bpy.app.version >= (5, 0, 0) or bool(getattr(m, 'use_nodes', False))

def _dedup_imgs():
    remap = {}
    for img in list(bpy.data.images):
        if img.name in ('Render Result', 'Viewer Node'):
            continue
        k = _img_key(img)
        cname = _canonical_img_names.get(k)
        canon = bpy.data.images.get(cname) if cname else None
        if canon is None:
            _canonical_img_names[k] = img.name
        elif canon != img:
            remap[img] = canon
    if remap:
        for mat in bpy.data.materials:
            if not _mat_nodes_ok(mat):
                continue
            for nd in mat.node_tree.nodes:
                if nd.type == 'TEX_IMAGE' and nd.image in remap:
                    nd.image = remap[nd.image]
        for dup in remap:
            try:
                bpy.data.images.remove(dup, do_unlink=True)
            except Exception:
                pass

def _stash():
    for o in list(sc.collection.objects):
        sc.collection.objects.unlink(o)
        hold.objects.link(o)
    for c in list(sc.collection.children):
        sc.collection.children.unlink(c)
        hold.children.link(c)

def _fbx_import_call(fp, global_scale=None, auto_orient=False):
    kw = {'filepath': fp}
    if global_scale is not None:
        kw['global_scale'] = float(global_scale)
    try:
        rna = bpy.ops.import_scene.fbx.get_rna_type().properties
        if 'ignore_leaf_bones' in rna:
            kw['ignore_leaf_bones'] = False
        if auto_orient:
            if 'automatic_bone_orientation' in rna:
                kw['automatic_bone_orientation'] = True
            elif 'use_automatic_bone_orientation' in rna:
                kw['use_automatic_bone_orientation'] = True
    except Exception:
        pass
    bpy.ops.import_scene.fbx(**kw)

fbxs = _CFG.get('fbxs') or []
objs = _CFG.get('objs') or []
_glb_in = _CFG.get('glb_in', '')
_char_dir = _CFG.get('char_dir', '')
_char_name = _CFG.get('char_name', '')
_out_glb = _CFG.get('out_glb', '')
_save_blend = _CFG.get('save_blend', '')
_anim_dir = _CFG.get('anim_dir', '')
_is_char_dir = bool(_CFG.get('is_char', False))
_use_toon_blend = bool(_CFG.get('blender_toon_shader', True))
_mat_to_tex = _CFG.get('mat_to_tex') or {}
_allow_fuzzy_base = bool(_CFG.get('allow_fuzzy', False))
_max_anims = int(_CFG.get('max_anims', 32))


def _organize_bone_collections(arm_obj):
    """Group armature bones into clean Body / Face / Hair & Cloth / Weapons / Helpers collections."""
    if arm_obj is None or not getattr(arm_obj, 'data', None):
        return
    arm = arm_obj.data
    if not hasattr(arm, 'collections'):
        return
    cols = {}
    for _cname in ('Body', 'Face', 'Hair & Cloth', 'Weapons', 'Helpers'):
        cols[_cname] = arm.collections.get(_cname) or arm.collections.new(_cname)
    for _b in arm.bones:
        _bl = _b.name.lower()
        if any(k in _bl for k in ('collider', 'camerabasepoint', 'hairshadow', '_lod', 'weaponstartpoint', 'branch_04_center', 'normal_03_origin')):
            _tgt = cols['Helpers']
        elif any(k in _bl for k in ('weapon', 'wis_', 'wp_', 'sword', 'blade', 'scabbard', 'gun')):
            _tgt = cols['Weapons']
        elif any(k in _bl for k in ('face', 'eye', 'brow', 'ebr', 'mouth', 'mth', 'lip', 'cheek', 'tongue', 'jaw', 'ear')):
            _tgt = cols['Face']
        elif any(k in _bl for k in ('hair', 'skirt', 'cloth', 'ribbon', 'cape', 'coat', 'sleeve', 'tail', 'tie', 'scarf', 'ponytail', 'ahoge')):
            _tgt = cols['Hair & Cloth']
        else:
            _tgt = cols['Body']
        _tgt.assign(_b)
    try:
        cols['Helpers'].is_visible = False
    except Exception:
        pass


def _get_or_create_zzz_toon_group():
    """Build a reusable ZZZ_Toon_Shader node group mixing Principled PBR with crisp Eevee cel shading."""
    ng = bpy.data.node_groups.get('ZZZ_Toon_Shader')
    if ng is not None:
        return ng
    ng = bpy.data.node_groups.new('ZZZ_Toon_Shader', 'ShaderNodeTree')
    if hasattr(ng, 'interface'):
        ng.interface.new_socket(name='Base Color', in_out='INPUT', socket_type='NodeSocketColor').default_value = (1.0, 1.0, 1.0, 1.0)
        ng.interface.new_socket(name='Normal', in_out='INPUT', socket_type='NodeSocketVector')
        ng.interface.new_socket(name='Emission Color', in_out='INPUT', socket_type='NodeSocketColor').default_value = (0.0, 0.0, 0.0, 1.0)
        _es_in = ng.interface.new_socket(name='Emission Strength', in_out='INPUT', socket_type='NodeSocketFloat')
        _es_in.default_value = 0.0
        _es_in.min_value = 0.0
        _tm_in = ng.interface.new_socket(name='Toon Mix', in_out='INPUT', socket_type='NodeSocketFloat')
        _tm_in.default_value = 0.85
        _tm_in.min_value = 0.0
        _tm_in.max_value = 1.0
        ng.interface.new_socket(name='BSDF', in_out='OUTPUT', socket_type='NodeSocketShader')
    else:
        ng.inputs.new('NodeSocketColor', 'Base Color').default_value = (1.0, 1.0, 1.0, 1.0)
        ng.inputs.new('NodeSocketVector', 'Normal')
        ng.inputs.new('NodeSocketColor', 'Emission Color').default_value = (0.0, 0.0, 0.0, 1.0)
        ng.inputs.new('NodeSocketFloat', 'Emission Strength').default_value = 0.0
        ng.inputs.new('NodeSocketFloat', 'Toon Mix').default_value = 0.85
        ng.outputs.new('NodeSocketShader', 'BSDF')

    nodes = ng.nodes
    links = ng.links
    n_in = nodes.new('NodeGroupInput')
    n_out = nodes.new('NodeGroupOutput')
    n_diff = nodes.new('ShaderNodeBsdfDiffuse')
    n_s2rgb = nodes.new('ShaderNodeShaderToRGB')
    n_ramp = nodes.new('ShaderNodeValToRGB')
    n_ramp.color_ramp.elements[0].position = 0.36
    n_ramp.color_ramp.elements[0].color = (0.68, 0.66, 0.74, 1.0)
    n_ramp.color_ramp.elements[1].position = 0.42
    n_ramp.color_ramp.elements[1].color = (1.0, 1.0, 1.0, 1.0)
    n_mul = nodes.new('ShaderNodeMix')
    n_mul.data_type = 'RGBA'
    n_mul.blend_type = 'MULTIPLY'
    n_mul.inputs[0].default_value = 1.0

    # Subtle Fresnel rim tint on cel pass
    n_fres = nodes.new('ShaderNodeLayerWeight')
    n_fres.inputs['Blend'].default_value = 0.25
    n_rim_ramp = nodes.new('ShaderNodeValToRGB')
    n_rim_ramp.color_ramp.elements[0].position = 0.74
    n_rim_ramp.color_ramp.elements[0].color = (0.0, 0.0, 0.0, 1.0)
    n_rim_ramp.color_ramp.elements[1].position = 0.86
    n_rim_ramp.color_ramp.elements[1].color = (0.14, 0.16, 0.22, 1.0)
    n_add_rim = nodes.new('ShaderNodeMix')
    n_add_rim.data_type = 'RGBA'
    n_add_rim.blend_type = 'ADD'
    n_add_rim.inputs[0].default_value = 1.0

    n_toon_em = nodes.new('ShaderNodeEmission')
    n_toon_em.inputs['Strength'].default_value = 1.0
    n_princ = nodes.new('ShaderNodeBsdfPrincipled')
    n_princ.inputs['Roughness'].default_value = 0.65
    n_mix_sh = nodes.new('ShaderNodeMixShader')
    n_glow_em = nodes.new('ShaderNodeEmission')
    n_add_sh = nodes.new('ShaderNodeAddShader')

    links.new(n_in.outputs['Normal'], n_diff.inputs['Normal'])
    links.new(n_in.outputs['Normal'], n_princ.inputs['Normal'])
    links.new(n_in.outputs['Base Color'], n_princ.inputs['Base Color'])
    links.new(n_diff.outputs['BSDF'], n_s2rgb.inputs['Shader'])
    links.new(n_s2rgb.outputs['Color'], n_ramp.inputs['Fac'])
    links.new(n_in.outputs['Base Color'], n_mul.inputs[6])
    links.new(n_ramp.outputs['Color'], n_mul.inputs[7])
    links.new(n_fres.outputs['Fresnel'], n_rim_ramp.inputs['Fac'])
    links.new(n_mul.outputs[2], n_add_rim.inputs[6])
    links.new(n_rim_ramp.outputs['Color'], n_add_rim.inputs[7])
    links.new(n_add_rim.outputs[2], n_toon_em.inputs['Color'])

    links.new(n_in.outputs['Toon Mix'], n_mix_sh.inputs['Fac'])
    links.new(n_princ.outputs['BSDF'], n_mix_sh.inputs[1])
    links.new(n_toon_em.outputs['Emission'], n_mix_sh.inputs[2])

    links.new(n_in.outputs['Emission Color'], n_glow_em.inputs['Color'])
    links.new(n_in.outputs['Emission Strength'], n_glow_em.inputs['Strength'])
    links.new(n_mix_sh.outputs['Shader'], n_add_sh.inputs[0])
    links.new(n_glow_em.outputs['Emission'], n_add_sh.inputs[1])
    links.new(n_add_sh.outputs['Shader'], n_out.inputs['BSDF'])
    return ng


def _apply_zzz_toon_shader_to_blend():
    """Wrap character materials with `ZZZ_Toon_Shader` inside `.blend` while preserving alpha & maps."""
    ng = _get_or_create_zzz_toon_group()
    wrapped = 0
    for mat in bpy.data.materials:
        if not _mat_nodes_ok(mat):
            continue
        nt = mat.node_tree
        bsdf = next((n for n in nt.nodes if n.type == 'BSDF_PRINCIPLED'), None)
        out_nd = next((n for n in nt.nodes if n.type == 'OUTPUT_MATERIAL'), None)
        if bsdf is None or out_nd is None:
            continue
        if any(n.type == 'GROUP' and n.node_tree == ng for n in nt.nodes):
            continue
        # Leave explicit semi-transparent glass/FX blends on Principled BSDF
        if getattr(mat, 'blend_method', '') == 'BLEND' or (bsdf.inputs['Alpha'].is_linked and any(
            getattr(lk.from_node, 'type', '') != 'MATH' for lk in bsdf.inputs['Alpha'].links
        )):
            continue
        grp = nt.nodes.new('ShaderNodeGroup')
        grp.node_tree = ng
        if bsdf.inputs['Base Color'].is_linked:
            nt.links.new(bsdf.inputs['Base Color'].links[0].from_socket, grp.inputs['Base Color'])
        else:
            grp.inputs['Base Color'].default_value = tuple(bsdf.inputs['Base Color'].default_value)
        if 'Normal' in bsdf.inputs and bsdf.inputs['Normal'].is_linked:
            nt.links.new(bsdf.inputs['Normal'].links[0].from_socket, grp.inputs['Normal'])
        if 'Emission Color' in bsdf.inputs:
            if bsdf.inputs['Emission Color'].is_linked:
                nt.links.new(bsdf.inputs['Emission Color'].links[0].from_socket, grp.inputs['Emission Color'])
            else:
                grp.inputs['Emission Color'].default_value = tuple(bsdf.inputs['Emission Color'].default_value)
        if 'Emission Strength' in bsdf.inputs:
            grp.inputs['Emission Strength'].default_value = float(bsdf.inputs['Emission Strength'].default_value)
        nt.links.new(grp.outputs['BSDF'], out_nd.inputs['Surface'])
        wrapped += 1
    if wrapped:
        print(f'Applied ZZZ_Toon_Shader node group to {wrapped} Blender material(s)', flush=True)


def _apply_scene_lights_and_world(base_dir):
    """Spawn Blender Sun/Point/Spot lights and World ambient lighting from `scene_lights.json`."""
    sl_path = ''
    for _cand_dir in (base_dir, os.path.dirname(_out_glb) if _out_glb else '', os.path.dirname(_save_blend) if _save_blend else ''):
        if _cand_dir:
            _cp = os.path.join(_cand_dir, 'scene_lights.json')
            if os.path.isfile(_cp):
                sl_path = _cp
                break
    if not sl_path:
        return 0
    try:
        with open(sl_path, 'r', encoding='utf-8') as _fh:
            doc = _json.load(_fh)
    except Exception:
        return 0

    # Measure scene extent in Blender so Unity meter coordinates snap to 0.01 vs 1.0 accurately
    bmin = _Vec((1e9, 1e9, 1e9))
    bmax = _Vec((-1e9, -1e9, -1e9))
    has_mesh = False
    for o in bpy.data.objects:
        if o.type == 'MESH' and o.bound_box:
            has_mesh = True
            for corner in o.bound_box:
                wc = o.matrix_world @ _Vec(corner)
                for k in range(3):
                    if wc[k] < bmin[k]: bmin[k] = wc[k]
                    if wc[k] > bmax[k]: bmax[k] = wc[k]
    sc_rad = (bmax - bmin).length * 0.5 if has_mesh else 10.0
    lt_rad = float(((doc.get('bounds') or {}).get('radius')) or 1.0)
    scale = 1.0
    if lt_rad > 5.0 and 0.002 < (sc_rad / lt_rad) < 0.08:
        scale = 0.01

    col_lights = bpy.data.collections.get('Scene_Lights') or bpy.data.collections.new('Scene_Lights')
    if col_lights.name not in bpy.context.scene.collection.children:
        bpy.context.scene.collection.children.link(col_lights)

    spawned = 0
    for idx, dl in enumerate(doc.get('directional') or ()):
        ldata = bpy.data.lights.new(name=f'ZZZ_Sun_{idx}', type='SUN')
        lcol = dl.get('color') or [1.0, 0.96, 0.9]
        ldata.color = (float(lcol[0]), float(lcol[1]), float(lcol[2]))
        ldata.energy = max(0.5, min(8.0, float(dl.get('intensity') or 2.0) * 1.6))
        lobj = bpy.data.objects.new(name=ldata.name, object_data=ldata)
        col_lights.objects.link(lobj)
        d = dl.get('dir') or [0.3, -0.8, 0.4]
        # glTF (gx, gy, gz) -> Blender Z-up (gx, -gz, gy)
        bdir = _Vec((float(d[0]), -float(d[2]), float(d[1])))
        if bdir.length > 1e-5:
            lobj.rotation_euler = bdir.to_track_quat('-Z', 'Y').to_euler()
        spawned += 1

    for idx, lt in enumerate((doc.get('lights') or ())[:160]):
        ltype = 'SPOT' if lt.get('type') == 'spot' else 'POINT'
        ldata = bpy.data.lights.new(name=f'ZZZ_{ltype}_{idx:03d}', type=ltype)
        lcol = lt.get('color') or [1.0, 0.95, 0.88]
        ldata.color = (float(lcol[0]), float(lcol[1]), float(lcol[2]))
        inten = float(lt.get('intensity') or 1.0)
        rng = float(lt.get('range') or 4.0) * scale
        ldata.energy = max(1.0, min(5000.0, inten * (20.0 if scale >= 0.5 else 0.35) * max(1.0, rng)))
        if hasattr(ldata, 'shadow_soft_size'):
            ldata.shadow_soft_size = max(0.02, 0.15 * scale)
        if ltype == 'SPOT':
            ldata.spot_size = _bmath.radians(max(10.0, min(165.0, float(lt.get('spot_angle') or 60.0))))
            ldata.spot_blend = 0.35
        lobj = bpy.data.objects.new(name=ldata.name, object_data=ldata)
        col_lights.objects.link(lobj)
        p = lt.get('pos') or [0.0, 0.0, 0.0]
        lobj.location = (float(p[0]) * scale, -float(p[2]) * scale, float(p[1]) * scale)
        if ltype == 'SPOT':
            d = lt.get('dir') or [0.0, -1.0, 0.0]
            bdir = _Vec((float(d[0]), -float(d[2]), float(d[1])))
            if bdir.length > 1e-5:
                lobj.rotation_euler = bdir.to_track_quat('-Z', 'Y').to_euler()
        spawned += 1

    rs = doc.get('render_settings') or {}
    amb = rs.get('ambient_sky') or [0.55, 0.62, 0.75]
    world = bpy.context.scene.world or bpy.data.worlds.new('ZZZ_World')
    bpy.context.scene.world = world
    if hasattr(world, 'node_tree') or hasattr(world, 'use_nodes'):
        if hasattr(world, 'use_nodes'):
            world.use_nodes = True
        wt = world.node_tree
        if wt:
            bg = next((n for n in wt.nodes if n.type == 'BACKGROUND'), None)
            if bg is not None:
                bg.inputs[0].default_value = (float(amb[0]), float(amb[1]), float(amb[2]), 1.0)
                bg.inputs[1].default_value = 0.35

    print(f'Spawned {spawned} Blender lights (scale={scale}) from {sl_path}', flush=True)
    return spawned


if _glb_in and os.path.isfile(_glb_in) and not fbxs and not objs:
    bpy.ops.import_scene.gltf(filepath=_glb_in)
    _apply_scene_lights_and_world(_char_dir)
    if _save_blend:
        try:
            bpy.ops.file.pack_all()
        except Exception as _pe:
            print(f'WARN pack_all: {_pe}', flush=True)
        bpy.ops.wm.save_as_mainfile(filepath=_save_blend, compress=True)
        print(f'Saved pre-lit Blender map -> {_save_blend}', flush=True)
    sys.stdout.flush()
    os._exit(0)

_obj_import_rank = {}
def _import_fbx(fp, rank=0):
    before = set(bpy.data.objects)
    _fbx_import_call(fp, auto_orient=False)
    new = [o for o in bpy.data.objects if o not in before]
    if _is_char_dir:
        arms = [o for o in new if o.type == 'ARMATURE']
        if arms:
            ascale = min((max(abs(float(v)) for v in o.matrix_world.to_scale()) for o in arms), default=1.0)
            if 0.0 < ascale < 0.1:
                for o in new:
                    bpy.data.objects.remove(o, do_unlink=True)
                _fbx_import_call(fp, global_scale=1.0 / ascale, auto_orient=False)
                new = [o for o in bpy.data.objects if o not in before]
                print(f'Normalized FBX scale {ascale:.4f} -> 1.0: {fp}', flush=True)
    for o in new:
        _obj_import_rank[o.as_pointer()] = rank

for idx, fp in enumerate(fbxs, 1):
    try:
        _import_fbx(fp, idx)
        _stash()
    except Exception as _e:
        print(f'SKIP FBX {fp}: {_e}', flush=True)
    if idx % 50 == 0:
        _dedup_imgs()
    if idx % 250 == 0:
        print(f'Imported FBX {idx}/{len(fbxs)} (unique images={len(bpy.data.images)})', flush=True)

_imported_objs = False
_need_objs = objs and (
    not any(o.type == 'MESH' for o in bpy.data.objects)
    or (_is_char_dir and not any(k in o.name.lower() for o in bpy.data.objects if o.type == 'MESH' for k in ('body', 'face', 'hair')))
)
if _need_objs:
    _imported_objs = True
    if _is_char_dir:
        _sep = [p for p in objs if os.path.basename(p).lower().startswith('separatemesh_')]
        if _sep:
            _sep_low = ' '.join(os.path.basename(p).lower() for p in _sep)
            objs = [p for p in objs if p in _sep or os.path.splitext(os.path.basename(p))[0].lower() not in _sep_low]
    for idx, fp in enumerate(objs, 1):
        if _is_char_dir or os.path.basename(fp).lower().startswith('separatemesh_'):
            bpy.ops.wm.obj_import(filepath=fp, forward_axis='Y', up_axis='Z')
        else:
            bpy.ops.wm.obj_import(filepath=fp)
        _stash()
        if idx % 250 == 0:
            print(f'Imported OBJ {idx}/{len(objs)}', flush=True)

sc.collection.children.link(hold)
_dedup_imgs()

if any(o.type == 'ARMATURE' for o in bpy.data.objects) and (_anim_dir or _save_blend):
    _is_char_dir = True

def _mat_has_img(m):
    if not _mat_nodes_ok(m):
        return False
    return any(n.type == 'TEX_IMAGE' and getattr(n, 'image', None) is not None for n in m.node_tree.nodes)

def _is_greybox_mat(m):
    if m is None:
        return False
    ml = m.name.lower()
    if 'shadowproxy' in ml:
        return True
    if (ml == 'lit' or ml.startswith('lit.') or ml == 'unlit' or ml.startswith('unlit.') or 'mihoyo_unlit_unlit' in ml) and not _mat_has_img(m):
        return True
    return False

def _is_proxy_obj(obj):
    cur = obj
    while cur is not None:
        nl = cur.name.lower()
        if _re.search(r'(?:_col(?:$|_|lider)|_proxy(?:$|_|\s|\.|[0-9])|_hairshadow(?:$|_|\s|\.|[0-9])|^volumetricfog|^scenepropcollider_|^blockout_|^stage_.*_ld$|^sm_merged_bp_|^napmesh,)', nl):
            return True
        cur = cur.parent
    if obj.type == 'MESH' and obj.data and obj.data.materials:
        non_none = [m for m in obj.data.materials if m is not None]
        if non_none and all(_is_greybox_mat(m) for m in non_none):
            return True
    return False

_mesh_objs = [o for o in bpy.data.objects if o.type == 'MESH' and o.data]
_non_proxy = [o for o in _mesh_objs if not _is_proxy_obj(o)]
if _non_proxy:
    for o in _mesh_objs:
        if o not in _non_proxy:
            bpy.data.objects.remove(o, do_unlink=True)

if _is_char_dir and _non_proxy:
    _has_full_hair = any(
        _re.search(r'(?:^|_)hair(?:\.[0-9]+)?$', o.name.lower())
        for o in _non_proxy
    )
    if _has_full_hair:
        for o in list(_non_proxy):
            if '_parthair' in o.name.lower():
                bpy.data.objects.remove(o, do_unlink=True)
                _non_proxy.remove(o)

if not _is_char_dir and _non_proxy:
    _seen_geo = set()
    _dup_removed = 0
    bpy.context.view_layer.update()
    for o in sorted(_non_proxy, key=lambda _o: _obj_import_rank.get(_o.as_pointer(), 999999)):
        if not o.data or len(o.data.vertices) == 0:
            continue
        _bm = _re.sub(r'(?:\.[0-9]+|\s*\([0-9]+\))$', '', o.data.name.lower()).strip()
        _mw = o.matrix_world
        _pts = [_mw @ _Vec(c) for c in o.bound_box]
        _gkey = (
            _bm, len(o.data.vertices), len(o.data.polygons),
            round(min(p.x for p in _pts), 4), round(min(p.y for p in _pts), 4), round(min(p.z for p in _pts), 4),
            round(max(p.x for p in _pts), 4), round(max(p.y for p in _pts), 4), round(max(p.z for p in _pts), 4),
        )
        if _gkey in _seen_geo:
            bpy.data.objects.remove(o, do_unlink=True)
            _dup_removed += 1
        else:
            _seen_geo.add(_gkey)
    if _dup_removed:
        print(f'Deduplicated {_dup_removed} exact co-planar duplicate mesh(es)', flush=True)

# Rig & Armature Unification for pre-rigged animation use
_master_arm = None
if _is_char_dir:
    _helper_re = _re.compile(
        r'(?:hitcollider|wallcollider|camerabasepoint|hudpoint|faceshadowpoint|hairshadow|fx_root|_lod[0-9]+|foretwist old|normal_03_origin|set_tail_end|branch_04_center|^ctr_[a-z]_|^root$)'
    )
    for _eo in list(bpy.data.objects):
        if _eo.type == 'EMPTY' and not _eo.children and _helper_re.search(_eo.name.lower()):
            bpy.data.objects.remove(_eo, do_unlink=True)

    _arms = [o for o in bpy.data.objects if o.type == 'ARMATURE' and o.data]
    if _arms:
        def _arm_score(_a):
            _bips = sum(1 for _b in _a.data.bones if 'bip' in _b.name.lower() and not _re.search(r'\.[0-9]+$', _b.name))
            return (_bips, len(_a.data.bones), -len(_a.name))
        _master_arm = max(_arms, key=_arm_score)

        # Strip .001 / .002 suffixes on master armature where base name is free
        for _b in list(_master_arm.data.bones):
            _bn_clean = _re.sub(r'\.[0-9]+$', '', _b.name)
            if _bn_clean != _b.name and _bn_clean not in _master_arm.data.bones:
                _b.name = _bn_clean

        # Merge missing bones from secondary armatures into master armature
        _sec_arms = [a for a in _arms if a != _master_arm]
        if _sec_arms:
            _bpy_active = bpy.context.view_layer.objects
            _bpy_active.active = _master_arm
            bpy.ops.object.mode_set(mode='EDIT')
            _ebones = _master_arm.data.edit_bones
            _inv_mw = _master_arm.matrix_world.inverted()
            for _sa in _sec_arms:
                _to_master = _inv_mw @ _sa.matrix_world
                _sa_parent_bone = None
                for _cand_nm in (
                    _re.sub(r'\.[0-9]+$', '', _sa.name),
                    _re.sub(r'\.[0-9]+$', '', _sa.parent.name) if _sa.parent else '',
                ):
                    if _cand_nm and _cand_nm in _ebones:
                        _sa_parent_bone = _cand_nm
                        break
                _pending = []
                for _sb in _sa.data.bones:
                    _clean = _re.sub(r'\.[0-9]+$', '', _sb.name)
                    if _clean not in _ebones:
                        _eb = _ebones.new(_clean)
                        _eb.head = _to_master @ _sb.head_local
                        _eb.tail = _to_master @ _sb.tail_local
                        if (_eb.tail - _eb.head).length < 1e-5:
                            _eb.tail = _eb.head + _Vec((0.0, 0.01, 0.0))
                        _eb.matrix = _to_master @ _sb.matrix_local
                        _p_clean = _re.sub(r'\.[0-9]+$', '', _sb.parent.name) if _sb.parent else _sa_parent_bone
                        _pending.append((_eb.name, _p_clean))
                for _bname, _pname in _pending:
                    if _pname and _pname in _ebones:
                        _ebones[_bname].parent = _ebones[_pname]
            bpy.ops.object.mode_set(mode='OBJECT')

        # Rebind every mesh to _master_arm and clean .001 vertex groups
        _master_bone_names = set(_master_arm.data.bones.keys())
        _char_meshes = [o for o in bpy.data.objects if o.type == 'MESH' and o.data]
        bpy.context.view_layer.update()
        for _mo in _char_meshes:
            _par = _mo.parent
            if (
                _par is not None
                and _par.type == 'ARMATURE'
                and _par.parent is not None
                and len(_mo.vertex_groups) > 0
                and len(_mo.data.vertices) > 0
            ):
                _mpi = _mo.matrix_parent_inverse
                _mpi_err = sum(
                    abs(_mpi[_r][_c] - (1.0 if _r == _c else 0.0))
                    for _r in range(4)
                    for _c in range(4)
                )
                if _mpi_err > 1e-3:
                    _vg_clean = {_re.sub(r'\.[0-9]+$', '', _vg.name) for _vg in _mo.vertex_groups}
                    _matched_b = [
                        _b for _b in _par.data.bones
                        if _re.sub(r'\.[0-9]+$', '', _b.name) in _vg_clean
                    ] or list(_par.data.bones)
                    if _matched_b:
                        _bctr = sum((_par.matrix_world @ _b.head_local for _b in _matched_b), _Vec((0.0, 0.0, 0.0))) / len(_matched_b)
                        _bb_pts = [_Vec(_c) for _c in _mo.bound_box]
                        _lctr = sum(_bb_pts, _Vec((0.0, 0.0, 0.0))) / len(_bb_pts)
                        _d_cur = ((_mo.matrix_world @ _lctr) - _bctr).length
                        _d_fix = (((_par.matrix_world @ _mo.matrix_basis) @ _lctr) - _bctr).length
                        if _d_fix < _d_cur:
                            _mo.matrix_parent_inverse = _Mat.Identity(4)
                            bpy.context.view_layer.update()
                            print(
                                f'Fixed nested-armature matrix_parent_inverse on {_mo.name}: '
                                f'bone dist {_d_cur:.3f} -> {_d_fix:.3f}',
                                flush=True,
                            )
        for _mo in _char_meshes:
            _mw = _mo.matrix_world.copy()
            if _mo.parent != _master_arm:
                _mo.parent = _master_arm
                _mo.matrix_world = _mw
            # Clean duplicate .001 vertex group suffixes and merge weights
            _vgs = list(_mo.vertex_groups)
            for _vg in _vgs:
                _base = _re.sub(r'\.[0-9]+$', '', _vg.name)
                if _base != _vg.name and _base in _master_bone_names:
                    _dst_vg = _mo.vertex_groups.get(_base)
                    if _dst_vg is None:
                        _vg.name = _base
                    elif _dst_vg != _vg:
                        for _v in _mo.data.vertices:
                            for _g in _v.groups:
                                if _g.group == _vg.index:
                                    _dst_vg.add([_v.index], _g.weight, 'ADD')
                        _mo.vertex_groups.remove(_vg)
            # Ensure no vertices in rigged meshes are completely unweighted (avoids Blender glTF 'neutral_bone')
            if len(_mo.vertex_groups) > 0 and len(_mo.data.vertices) > 0:
                _valid_vg_map = {_vg.index: _vg for _vg in _mo.vertex_groups if _vg.name in _master_bone_names}
                _vg_totals = {}
                _unweighted = []
                for _v in _mo.data.vertices:
                    _wsum = 0.0
                    for _g in _v.groups:
                        if _g.group in _valid_vg_map and _g.weight > 0.0:
                            _wsum += _g.weight
                            _vg_totals[_g.group] = _vg_totals.get(_g.group, 0.0) + _g.weight
                    if _wsum < 1e-4:
                        _unweighted.append(_v.index)
                if _unweighted:
                    _ml = _mo.name.lower()
                    _fbone = None
                    if any(k in _ml for k in ('face', 'head', 'hair', 'eye', 'teeth', 'mouth', 'brow', 'lash')):
                        _fbone = next((_bn for _bn in ('Bip001 Head', 'Bip002 Head', 'Bip003 Head', 'Head') if _bn in _master_bone_names), None)
                    if not _fbone and _vg_totals:
                        _fbone = _valid_vg_map[max(_vg_totals, key=_vg_totals.get)].name
                    if not _fbone:
                        _fbone = next((_bn for _bn in ('Bip001 Pelvis', 'Bip002 Pelvis', 'Bip003 Pelvis', 'Bip001 Spine2', 'Bip002 Spine2', 'Bip003 Spine2', 'Bip001', 'Bip002', 'Bip003') if _bn in _master_bone_names), None)
                    if not _fbone and _master_arm.data.bones:
                        _fbone = _master_arm.data.bones[0].name
                    if _fbone:
                        _fvg = _mo.vertex_groups.get(_fbone) or _mo.vertex_groups.new(name=_fbone)
                        _fvg.add(_unweighted, 1.0, 'REPLACE')
                        print(f'Bound {len(_unweighted)} unweighted vertices on {_mo.name} -> {_fbone}', flush=True)
            # Deduplicate / retarget ARMATURE modifiers to _master_arm
            _kept_mod = None
            for _mod in list(_mo.modifiers):
                if _mod.type == 'ARMATURE':
                    if _kept_mod is None:
                        _mod.object = _master_arm
                        _kept_mod = _mod
                    else:
                        _mo.modifiers.remove(_mod)
            if _kept_mod is None and len(_mo.vertex_groups) > 0:
                _mod = _mo.modifiers.new(name='Armature', type='ARMATURE')
                _mod.object = _master_arm

        # Auto-bind unrigged fallback meshes (e.g. SeparateMesh OBJ or unskinned weapon)
        _donor_meshes = [o for o in _char_meshes if len(o.vertex_groups) >= 8]
        _donor_mesh = max(_donor_meshes, key=lambda o: len(o.data.vertices), default=None)
        for _mo in _char_meshes:
            if len(_mo.vertex_groups) > 0 or len(_mo.data.vertices) == 0:
                continue
            _nl = _mo.name.lower()
            _bound = False
            if any(k in _nl for k in ('weapon', 'sword', 'blade', 'gun', 'hammer', 'staff', 'bow')):
                _wbone = next((_bn for _bn in ('Weapon_R', 'Weapon_L', 'Bip001 Prop1', 'Bip002 Prop1', 'Bip003 Prop1', 'Bip001 R Hand', 'Bip002 R Hand', 'Bip003 R Hand', 'Bip001 L Hand', 'Bip002 L Hand', 'Bip003 L Hand') if _bn in _master_bone_names), None)
                if _wbone:
                    _vg = _mo.vertex_groups.new(name=_wbone)
                    _vg.add(list(range(len(_mo.data.vertices))), 1.0, 'REPLACE')
                    _bound = True
            if not _bound and _donor_mesh is not None and _donor_mesh != _mo:
                try:
                    for _o in bpy.data.objects:
                        _o.select_set(False)
                    _donor_mesh.select_set(True)
                    _mo.select_set(True)
                    bpy.context.view_layer.objects.active = _mo
                    bpy.ops.object.data_transfer(
                        use_reverse_transfer=False,
                        data_type='VGROUP_WEIGHTS',
                        layers_select_src='ALL',
                        layers_select_dst='NAME',
                        vert_mapping='POLYINTERP_NEAREST',
                    )
                    _bound = len(_mo.vertex_groups) > 0
                except Exception:
                    pass
            if not _bound:
                _fbone = next((_bn for _bn in ('Bip001 Head', 'Bip002 Head', 'Bip003 Head', 'Bip001 Spine2', 'Bip002 Spine2', 'Bip003 Spine2', 'Bip001 Pelvis', 'Bip002 Pelvis', 'Bip003 Pelvis', 'Bip001', 'Bip002', 'Bip003') if _bn in _master_bone_names), None)
                if not _fbone and _master_arm.data.bones:
                    _fbone = _master_arm.data.bones[0].name
                if _fbone:
                    _vg = _mo.vertex_groups.new(name=_fbone)
                    _vg.add(list(range(len(_mo.data.vertices))), 1.0, 'REPLACE')
            if len(_mo.vertex_groups) > 0 and not any(_m.type == 'ARMATURE' for _m in _mo.modifiers):
                _mod = _mo.modifiers.new(name='Armature', type='ARMATURE')
                _mod.object = _master_arm

        for _sa in _sec_arms:
            try:
                bpy.data.objects.remove(_sa, do_unlink=True)
            except Exception:
                pass

        try:
            _master_arm.name = _char_name or 'Armature'
            if _master_arm.data:
                _master_arm.data.name = f'{_char_name}_Rig' if _char_name else 'Rig'
            _master_arm.show_in_front = True
            _master_arm.data.display_type = 'OCTAHEDRAL'
        except Exception:
            pass
        print(f'Unified rig on {_master_arm.name}: {len(_master_arm.data.bones)} bones, {len(_char_meshes)} bound meshes', flush=True)

def _has_base_tex(mat):
    if not _mat_nodes_ok(mat):
        return False
    for nd in mat.node_tree.nodes:
        if nd.type == 'TEX_IMAGE' and nd.image is not None:
            for lk in nd.outputs[0].links:
                if lk.to_socket.name == 'Base Color':
                    return True
    return False

def _img_alpha_stats(img):
    if img is None or img.depth not in (32, 64, 128) or not img.has_data:
        return (1.0, 1.0)
    try:
        px = img.pixels
        n = len(px)
        step = max(4, (n // 4096) * 4)
        vals = [px[i] for i in range(3, n, step)]
        if vals:
            return (min(vals), sum(vals) / len(vals))
    except Exception:
        pass
    return (1.0, 1.0)

def _img_has_alpha(img):
    min_a, _mean_a = _img_alpha_stats(img)
    return min_a < 0.98

# Scan PNGs and Material JSONs across both _char_dir and its parent for diffuse & normal maps
_png_roots = [_char_dir]
if os.path.isdir(os.path.join(os.path.dirname(_char_dir), 'Texture2D')):
    _png_roots.append(os.path.dirname(_char_dir))
_all_pngs = []
_all_mat_jsons = []
for _pr in _png_roots:
    for _p in sorted(_Path(_pr).rglob('*.png')):
        _all_pngs.append(str(_p))
    for _mp in sorted(_Path(_pr).rglob('*.json')):
        if _mp.parent.name in ('Material', 'Materials') or _mp.stem.startswith('MAT_'):
            _all_mat_jsons.append(_mp)

_png_by_stem = {}
for _p in _all_pngs:
    _st = os.path.splitext(os.path.basename(_p))[0].lower()
    _prev = _png_by_stem.get(_st)
    if _prev is None or os.path.getsize(_p) > os.path.getsize(_prev):
        _png_by_stem[_st] = _p

_mat_diff_json = dict(_mat_to_tex)
_mat_norm_json = {}
_mat_emis_json = {}
_mat_meta_json = {}
_DIFF_SLOTS = ('_MainTex', '_BaseMap', '_BaseColorMap', '_Diffuse', '_Albedo', '_MainTex0', '_BaseColor', '_ColorMap')
_NORM_SLOTS = ('_LightTex', '_BumpMap', '_NormalMap', '_NormalTex', '_Normal')
_EMIS_SLOTS = ('_EmissionMap', '_EmissiveTex', '_EmissiveMap', '_GlowTex', '_EmitTex')
for _mp in _all_mat_jsons:
    try:
        _md = _json.loads(_mp.read_text(encoding='utf-8', errors='ignore'))
    except Exception:
        continue
    _sp = _md.get('m_SavedProperties') or {}
    _tenv = _sp.get('m_TexEnvs') or {}
    _fl = _sp.get('m_Floats') or {}
    _cols = _sp.get('m_Colors') or {}
    _sh = str(((_md.get('m_Shader') or {}).get('Name')) or '').lower()
    _mkeys = [_mp.stem.lower()]
    if _md.get('m_Name'):
        _mkeys.append(str(_md['m_Name']).lower())
    if isinstance(_fl, dict):
        _raw_clip = float(_fl.get('_AlphaClip', 0.0)) >= 0.5
        _cutoff = float(_fl.get('_Cutoff', 0.5))
        _raw_blend = float(_fl.get('_Blend', 0.0)) >= 0.5
        _is_trans_sh = 'transparent' in _sh
        if _is_trans_sh and _raw_clip and _cutoff >= 0.95:
            _raw_clip = False
            _is_blend = True
        else:
            _is_blend = _raw_blend or _is_trans_sh or ('water' in _sh)
        _metallic = float(_fl.get('_Metallic', 0.0))
        _smoothness = float(_fl.get('_Smoothness', 0.5))
        _has_metal_map = False
        _blinds_tex = ''
        if isinstance(_tenv, dict):
            _mg_entry = _tenv.get('_MetallicGlossMap')
            _mt_mg = (_mg_entry.get('m_Texture') or {}) if isinstance(_mg_entry, dict) else {}
            if isinstance(_mt_mg, dict) and (_mt_mg.get('Name') or '').strip() and not _mt_mg.get('IsNull', False):
                _has_metal_map = True
            _bl_entry = _tenv.get('_BlindsTex')
            _mt_bl = (_bl_entry.get('m_Texture') or {}) if isinstance(_bl_entry, dict) else {}
            if isinstance(_mt_bl, dict) and (_mt_bl.get('Name') or '').strip() and not _mt_bl.get('IsNull', False):
                _blinds_tex = (_mt_bl.get('Name') or '').strip().lower()
        _em_col = None
        if isinstance(_cols, dict):
            for _ec_k in ('_EmissionColor', '_EmissiveColor', '_GlowColor'):
                _ec_v = _cols.get(_ec_k)
                if isinstance(_ec_v, dict) and all(c in _ec_v for c in ('r', 'g', 'b')):
                    _er, _eg, _eb = float(_ec_v['r']), float(_ec_v['g']), float(_ec_v['b'])
                    if max(_er, _eg, _eb) > 0.05:
                        _em_col = [min(1.0, max(0.0, _er)), min(1.0, max(0.0, _eg)), min(1.0, max(0.0, _eb))]
                        break
        _em_str = float(_fl.get('_EmissionIntensity') or _fl.get('_EmissionStrength') or _fl.get('_BloomFactor') or 0.0)
        _meta_rec = {
            'shader': _sh,
            'alpha_clip': _raw_clip,
            'cutoff': _cutoff,
            'blend': _is_blend,
            'double_sided': float(_fl.get('_Cull', 2.0)) < 0.5,
            'metallic': _metallic,
            'smoothness': _smoothness,
            'has_metallic_map': _has_metal_map,
            'blinds_tex': _blinds_tex,
            'emissive_color': _em_col,
            'emissive_strength': _em_str,
        }
        for _mk in _mkeys:
            _mat_meta_json.setdefault(_mk, _meta_rec)
    if not isinstance(_tenv, dict):
        continue
    for _sl in _DIFF_SLOTS:
        _tv = _tenv.get(_sl)
        if isinstance(_tv, dict):
            _mt = _tv.get('m_Texture') or {}
            _tn = (_mt.get('Name') or '').strip().lower()
            if _tn and not _mt.get('IsNull', False):
                for _mk in _mkeys:
                    _mat_diff_json.setdefault(_mk, _tn)
                break
    for _sl in _NORM_SLOTS:
        _tv = _tenv.get(_sl)
        if isinstance(_tv, dict):
            _mt = _tv.get('m_Texture') or {}
            _tn = (_mt.get('Name') or '').strip().lower()
            if _tn and not _mt.get('IsNull', False):
                if _sl == '_LightTex' and (
                    any(k in _tn for k in ('lightmap', 'ramp', 'sdf', 'shadow'))
                    or not _tn.endswith(('_n', '_norm', '_normal', '_bump'))
                ):
                    continue
                for _mk in _mkeys:
                    _mat_norm_json.setdefault(_mk, _tn)
                break
    for _sl in _EMIS_SLOTS:
        _tv = _tenv.get(_sl)
        if isinstance(_tv, dict):
            _mt = _tv.get('m_Texture') or {}
            _tn = (_mt.get('Name') or '').strip().lower()
            if _tn and not _mt.get('IsNull', False):
                for _mk in _mkeys:
                    _mat_emis_json.setdefault(_mk, _tn)
                break

_allow_fuzzy = _allow_fuzzy_base or _imported_objs
if _allow_fuzzy and _png_by_stem:
    diffuse_pngs = [
        (_st, _p) for _st, _p in _png_by_stem.items()
        if not _st.endswith(('_n', '_m', '_a', '_e', '_h', '_b', '_ao', '_occ', '_rough', '_metal', '_spec', '_ramp', '_lightmap', '_lm', '_norm', '_normal', '_bump', '_mask', '_sdf', '_data', '_rm'))
    ]
    _img_cache = {}
    _mat_cache = {}
    def _pick_tex(name):
        raw_nl = _re.sub(r'\.[0-9]+$', '', name.lower())
        nl = _re.sub(r'\s*\[[^\]]+\]$', '', raw_nl)
        nl = _re.sub(r'\s*\([0-9]+\)$', '', nl).strip()
        nl = _re.sub(r'^separatemesh_.*?_model_', '', nl)
        nl = _re.sub(r'^separatemesh_avatar_[^_]+_[^_]+_[^_]+_', '', nl)
        nl = _re.sub(r'_(?:lod[0-9]+|model)$', '', nl)
        m_body = _re.search(r'_body_([0-9]+)(?:_[0-9]+)?$', nl)
        m_num = _re.search(r'_([0-9]+)$', nl)
        num_suf = m_body.group(1) if m_body else (m_num.group(1) if m_num else None)
        nl_base = _re.sub(r'_[0-9]+$', '', nl)
        mat_cands = [raw_nl, nl, 'mat_' + nl, nl_base, 'mat_' + nl_base]
        if m_body:
            m_bprefix = _re.search(r'^(.+_body_[0-9]+)_[0-9]+$', nl)
            if m_bprefix:
                bp = m_bprefix.group(1)
                mat_cands.extend([bp, 'mat_' + bp])
        for _ck in mat_cands:
            _exact = _mat_diff_json.get(_ck)
            if _exact and _exact in _png_by_stem:
                return _png_by_stem[_exact]
        toks = [t for t in nl_base.split('_') if t]
        best_p, best_s = None, 0
        for st, fp in diffuse_pngs:
            if any(k in st for k in ('decal', 'floodlight', '_eff')) and not any(k in nl for k in ('decal', 'floodlight', 'eff', 'light')):
                continue
            sc_val = 0
            map_bonus = (40 if (num_suf and f'_map{num_suf}' in st) else 0)
            if st == nl + '_d' or st == nl_base + '_d' or st == nl:
                sc_val = 1000
            elif len(nl) >= 6 and st.startswith(nl + '_'):
                sc_val = 800 + (20 if st.endswith('_d') else 0) + map_bonus
            elif len(nl_base) >= 6 and st.startswith(nl_base + '_'):
                sc_val = 500 + (20 if st.endswith('_d') else 0) + map_bonus
            elif len(toks) >= 3:
                for k in range(len(toks), 2, -1):
                    pref = '_'.join(toks[:k])
                    if st.startswith(pref + '_'):
                        sc_val = 100 + k * 10 + (10 if st.endswith('_d') else 0) + map_bonus
                        break
            if sc_val > best_s:
                best_s, best_p = sc_val, fp
        return best_p

    def _make_mat(fp, obj_name=''):
        nl = (os.path.basename(fp) + ' ' + obj_name).lower()
        is_sky = bool(_re.search(r'(?:^|[_\s.])(skybox|skydome|sky_?dome|sky_?sphere|sky_?plane|sky|cloud|dome|backdrop)(?:$|[_\s.0-9])', nl))
        is_cutout = any(t in nl for t in ('hair', 'lash', 'leaf', 'tree', 'plant', 'bush', 'grass', 'foliage', 'shadow'))
        key = (fp, is_sky, is_cutout)
        if key in _mat_cache:
            return _mat_cache[key]
        img = _img_cache.get(fp)
        if img is None:
            img = bpy.data.images.load(fp, check_existing=True)
            _img_cache[fp] = img
        mat = bpy.data.materials.new(name=os.path.splitext(os.path.basename(fp))[0])
        mat.diffuse_color = (1.0, 1.0, 1.0, 1.0)
        if bpy.app.version < (5, 0, 0) and hasattr(mat, 'use_nodes'):
            mat.use_nodes = True
        nt = mat.node_tree
        bsdf = next((n for n in nt.nodes if n.type == 'BSDF_PRINCIPLED'), None) or nt.nodes.new('ShaderNodeBsdfPrincipled')
        tex = nt.nodes.new('ShaderNodeTexImage')
        tex.image = img
        nt.links.new(tex.outputs['Color'], bsdf.inputs['Base Color'])
        _obj_clean = _re.sub(r'\.[0-9]+$', '', obj_name.lower())
        _gm = _mat_meta_json.get(_obj_clean) or _mat_meta_json.get('mat_' + _obj_clean)
        _min_a, _mean_a = _img_alpha_stats(img)
        if _gm is not None:
            if _gm['alpha_clip'] and _min_a < 0.98:
                nt.links.new(tex.outputs['Alpha'], bsdf.inputs['Alpha'])
                if hasattr(mat, 'blend_method'):
                    mat.blend_method = 'CLIP'
                if hasattr(mat, 'alpha_threshold'):
                    mat.alpha_threshold = _gm['cutoff']
            elif _gm['blend'] and _min_a < 0.98:
                nt.links.new(tex.outputs['Alpha'], bsdf.inputs['Alpha'])
                if hasattr(mat, 'blend_method'):
                    mat.blend_method = 'BLEND'
            if _gm['double_sided']:
                mat.use_backface_culling = False
        else:
            is_trans_hint = is_sky or any(t in nl for t in ('decal', 'glass', 'eff', 'fx', 'floodlight'))
            has_real_cutout = is_cutout and (_min_a < 0.25 and _mean_a < 0.96)
            if (is_trans_hint and _min_a < 0.98) or has_real_cutout:
                nt.links.new(tex.outputs['Alpha'], bsdf.inputs['Alpha'])
                if hasattr(mat, 'blend_method'):
                    mat.blend_method = 'CLIP' if (has_real_cutout or 'decal' in nl) else 'BLEND'
                if hasattr(mat, 'alpha_threshold'):
                    mat.alpha_threshold = 0.45
        if is_sky or is_cutout:
            mat.use_backface_culling = False
        _mat_cache[key] = mat
        return mat

    if diffuse_pngs:
        for o in bpy.data.objects:
            if o.type != 'MESH' or not o.data:
                continue
            if o.data.materials:
                for _si in range(len(o.data.materials)):
                    _om = o.data.materials[_si]
                    if _has_base_tex(_om):
                        continue
                    _mn = _om.name if _om else ''
                    _pn = o.parent.name if o.parent else ''
                    _fp = (_pick_tex(_mn) if _mn else None) or _pick_tex(o.name) or _pick_tex(o.data.name) or (_pick_tex(_pn) if _pn else None)
                    if _fp:
                        o.data.materials[_si] = _make_mat(_fp, o.name)
            else:
                _pn = o.parent.name if o.parent else ''
                _fp = _pick_tex(o.name) or _pick_tex(o.data.name) or (_pick_tex(_pn) if _pn else None)
                if _fp:
                    o.data.materials.append(_make_mat(_fp, o.name))

_dedup_imgs()

# Material polish + Normal Map (_LightTex / *_N.png) wiring + duplicate Alpha removal
_norm_img_cache = {}
def _find_normal_png(mat_name, base_img):
    ml_clean = _re.sub(r'\.[0-9]+$', '', mat_name.lower())
    for _ck in (ml_clean, 'mat_' + ml_clean):
        _nhit = _mat_norm_json.get(_ck)
        if _nhit and _nhit in _png_by_stem:
            return _png_by_stem[_nhit]
    if base_img is not None:
        bfp = getattr(base_img, 'filepath', '') or base_img.name
        bst = os.path.splitext(os.path.basename(bfp))[0].lower()
        bst = _re.sub(r'\.[0-9]+$', '', bst)
        for _cand_st in (
            (_re.sub(r'_(?:d|diff|diffuse|albedo)$', '_n', bst) if bst.endswith(('_d', '_diff', '_diffuse', '_albedo')) else bst + '_n'),
            bst + '_normal',
        ):
            if _cand_st in _png_by_stem:
                return _png_by_stem[_cand_st]
    return None

def _wire_alpha_clip(nt, src_sock, bsdf, cutoff):
    """Build a Math GREATER_THAN node so glTF exports alphaMode=MASK + alphaCutoff on Blender 4.2+/5.x."""
    math_nd = nt.nodes.new('ShaderNodeMath')
    math_nd.operation = 'GREATER_THAN'
    math_nd.inputs[1].default_value = float(cutoff)
    nt.links.new(src_sock, math_nd.inputs[0])
    nt.links.new(math_nd.outputs[0], bsdf.inputs['Alpha'])


_lit_interior_img_cache = {}
_glass_alpha_img_cache = {}


def _make_lit_interior_img(src_img, blinds_stem=''):
    """Composite dark raw Lit_Interior room atlas with a daytime window-sky glass reflection veil."""
    if src_img is None:
        return src_img
    _w, _h = int(src_img.size[0]), int(src_img.size[1])
    if _w <= 0 or _h <= 0:
        return src_img
    _ckey = (src_img.as_pointer(), blinds_stem or '')
    if _ckey in _lit_interior_img_cache:
        return _lit_interior_img_cache[_ckey]
    try:
        _arr = _np.empty(_w * _h * 4, dtype=_np.float32)
        src_img.pixels.foreach_get(_arr)
        _arr = _arr.reshape(-1, 4)
    except Exception:
        _lit_interior_img_cache[_ckey] = src_img
        return src_img
    if float(_arr[:, :3].mean()) >= 0.32:
        _lit_interior_img_cache[_ckey] = src_img
        return src_img
    _glass_tint = _np.array([120.0 / 255.0, 134.0 / 255.0, 145.0 / 255.0], dtype=_np.float32)
    _bp = _png_by_stem.get(blinds_stem) if blinds_stem else None
    if _bp and os.path.isfile(_bp):
        _existed = any(getattr(_im, 'filepath', '') == _bp for _im in bpy.data.images)
        _bi = None
        try:
            _bi = bpy.data.images.load(_bp, check_existing=True)
            _bw, _bh = int(_bi.size[0]), int(_bi.size[1])
            if _bw > 0 and _bh > 0:
                _barr = _np.empty(_bw * _bh * 4, dtype=_np.float32)
                _bi.pixels.foreach_get(_barr)
                _barr = _barr.reshape(-1, 4)
                _glass_tint = _np.clip(_barr[:, :3].mean(axis=0), 0.0, 1.0).astype(_np.float32)
        except Exception:
            pass
        finally:
            if _bi is not None and not _existed and _bi.users == 0:
                try:
                    bpy.data.images.remove(_bi, do_unlink=True)
                except Exception:
                    pass
    _rgb = _np.clip(_arr[:, :3], 0.0, 1.0)
    _room_lift = _np.clip(_np.power(_rgb, 0.72) * 1.15, 0.0, 1.0)
    _comp = _np.clip(_room_lift * 0.52 + _glass_tint * 0.48, 0.0, 1.0)
    _out = _np.ones_like(_arr, dtype=_np.float32)
    _out[:, :3] = _comp
    _new_img = bpy.data.images.new(name=f'{src_img.name}_dayglass', width=_w, height=_h, alpha=True)
    _new_img.colorspace_settings.name = 'sRGB'
    _new_img.file_format = 'PNG'
    _new_img.pixels.foreach_set(_out.ravel())
    _new_img.pack()
    _lit_interior_img_cache[_ckey] = _new_img
    return _new_img


def _make_glass_alpha_img(src_img, alpha_val=0.28):
    """Replace an all-zero alpha channel on transparent glass textures with uniform translucency."""
    if src_img is None:
        return src_img
    _w, _h = int(src_img.size[0]), int(src_img.size[1])
    if _w <= 0 or _h <= 0:
        return src_img
    _ckey = (src_img.as_pointer(), round(float(alpha_val), 3))
    if _ckey in _glass_alpha_img_cache:
        return _glass_alpha_img_cache[_ckey]
    try:
        _arr = _np.empty(_w * _h * 4, dtype=_np.float32)
        src_img.pixels.foreach_get(_arr)
        _arr = _arr.reshape(-1, 4).copy()
    except Exception:
        _glass_alpha_img_cache[_ckey] = src_img
        return src_img
    _arr[:, 3] = float(alpha_val)
    _new_img = bpy.data.images.new(name=f'{src_img.name}_glass', width=_w, height=_h, alpha=True)
    _new_img.colorspace_settings.name = 'sRGB'
    _new_img.file_format = 'PNG'
    _new_img.pixels.foreach_set(_arr.ravel())
    _new_img.pack()
    _glass_alpha_img_cache[_ckey] = _new_img
    return _new_img

for mat in bpy.data.materials:
    if not _mat_nodes_ok(mat):
        continue
    nt = mat.node_tree
    bsdf = next((n for n in nt.nodes if n.type == 'BSDF_PRINCIPLED'), None)
    ml = mat.name.lower()
    _ml_clean = _re.sub(r'\.[0-9]+$', '', ml)
    _gm = _mat_meta_json.get(_ml_clean) or _mat_meta_json.get('mat_' + _ml_clean)
    is_cutout_m = any(t in ml for t in ('hair', 'lash', 'leaf', 'tree', 'plant', 'bush', 'grass', 'foliage'))
    is_trans_m = any(t in ml for t in ('sky', 'decal', 'glass', 'fx', 'eff'))

    # Clean Alpha links using Unity Material JSONs / FBX transparency flags so ZZZ mask alpha channels stay OPAQUE
    if bsdf and 'Alpha' in bsdf.inputs:
        _alpha_def = float(bsdf.inputs['Alpha'].default_value)
        _fbx_trans = 1.0 - _alpha_def
        _fbx_clip_cutoff = (
            max(0.05, min(0.90, (_fbx_trans - 0.001) / 0.008))
            if (0.0012 <= _fbx_trans <= 0.0090)
            else None
        )
        _fbx_is_blend = (0.015 <= _fbx_trans <= 0.030)
        for _lk in list(bsdf.inputs['Alpha'].links):
            _src_sock = _lk.from_socket
            _src_img = getattr(_lk.from_node, 'image', None)
            _min_a, _mean_a = _img_alpha_stats(_src_img)
            if not _is_char_dir:
                if _gm is not None:
                    if _gm['alpha_clip'] and _min_a < 0.98:
                        nt.links.remove(_lk)
                        _wire_alpha_clip(nt, _src_sock, bsdf, _gm['cutoff'])
                        if hasattr(mat, 'blend_method'):
                            mat.blend_method = 'CLIP'
                        if hasattr(mat, 'alpha_threshold'):
                            mat.alpha_threshold = _gm['cutoff']
                        mat.use_backface_culling = False
                    elif _gm['blend'] and _min_a < 0.98:
                        if _mean_a < 0.02 and _src_img is not None and getattr(_lk.from_node, 'type', '') == 'TEX_IMAGE':
                            _g_img = _make_glass_alpha_img(_src_img, 0.28)
                            _lk.from_node.image = _g_img
                            if 'Base Color' in bsdf.inputs and bsdf.inputs['Base Color'].is_linked:
                                _bnode = bsdf.inputs['Base Color'].links[0].from_node
                                if getattr(_bnode, 'type', '') == 'TEX_IMAGE' and getattr(_bnode, 'image', None) == _src_img:
                                    _bnode.image = _g_img
                        if hasattr(mat, 'blend_method'):
                            mat.blend_method = 'BLEND'
                        mat.use_backface_culling = False
                    else:
                        nt.links.remove(_lk)
                elif _fbx_clip_cutoff is not None and _min_a < 0.98:
                    nt.links.remove(_lk)
                    _wire_alpha_clip(nt, _src_sock, bsdf, _fbx_clip_cutoff)
                    if hasattr(mat, 'blend_method'):
                        mat.blend_method = 'CLIP'
                    if hasattr(mat, 'alpha_threshold'):
                        mat.alpha_threshold = _fbx_clip_cutoff
                    mat.use_backface_culling = False
                elif _fbx_is_blend and _min_a < 0.98:
                    if hasattr(mat, 'blend_method'):
                        mat.blend_method = 'BLEND'
                    mat.use_backface_culling = False
                else:
                    nt.links.remove(_lk)
            elif _gm is not None:
                if _gm['alpha_clip'] and _min_a < 0.98:
                    if hasattr(mat, 'blend_method'):
                        mat.blend_method = 'CLIP'
                    if hasattr(mat, 'alpha_threshold'):
                        mat.alpha_threshold = _gm['cutoff']
                elif _gm['blend'] and _min_a < 0.98:
                    if hasattr(mat, 'blend_method'):
                        mat.blend_method = 'BLEND'
                else:
                    nt.links.remove(_lk)
            elif is_trans_m and _min_a < 0.98:
                pass
            elif is_cutout_m and _min_a < 0.25 and _mean_a < 0.96:
                if hasattr(mat, 'blend_method'):
                    mat.blend_method = 'CLIP'
                if hasattr(mat, 'alpha_threshold'):
                    mat.alpha_threshold = 0.45
            else:
                nt.links.remove(_lk)
        if _fbx_clip_cutoff is not None or _fbx_is_blend:
            bsdf.inputs['Alpha'].default_value = 1.0
        if not bsdf.inputs['Alpha'].is_linked:
            if float(bsdf.inputs['Alpha'].default_value) < 0.99:
                if hasattr(mat, 'blend_method'):
                    mat.blend_method = 'BLEND'
                mat.use_backface_culling = False
            elif hasattr(mat, 'blend_method'):
                mat.blend_method = 'OPAQUE'
    if _gm is not None and _gm['double_sided']:
        mat.use_backface_culling = False

    # Find linked Base Color image
    base_img = None
    _bn = None
    if bsdf and 'Base Color' in bsdf.inputs and bsdf.inputs['Base Color'].is_linked:
        _bn = bsdf.inputs['Base Color'].links[0].from_node
        if _bn.type == 'TEX_IMAGE':
            base_img = _bn.image
    if not _is_char_dir and _gm is not None and 'lit_interior' in _gm.get('shader', '') and base_img is not None and _bn is not None:
        _new_win_img = _make_lit_interior_img(base_img, _gm.get('blinds_tex', ''))
        if _new_win_img is not base_img:
            _bn.image = _new_win_img
            base_img = _new_win_img

    # Wire tangent Normal map on rigged characters/entities and chrome `lit_specialspec` map props (e.g. statues)
    if (_is_char_dir or (_gm is not None and 'lit_specialspec' in (_gm.get('shader') or ''))) and bsdf and 'Normal' in bsdf.inputs:
        _nfp = _find_normal_png(mat.name, base_img)
        if _nfp:
            _nimg = _norm_img_cache.get(_nfp)
            if _nimg is None:
                _nimg = bpy.data.images.load(_nfp, check_existing=True)
                try:
                    _nimg.colorspace_settings.name = 'Non-Color'
                except Exception:
                    pass
                _norm_img_cache[_nfp] = _nimg
            _nm_node = next((n for n in nt.nodes if n.type == 'NORMAL_MAP'), None)
            if _nm_node is None:
                _nm_node = nt.nodes.new('ShaderNodeNormalMap')
            if 'Strength' in _nm_node.inputs:
                _nm_node.inputs['Strength'].default_value = 0.75
            _ntex = next((n for n in nt.nodes if n.type == 'TEX_IMAGE' and n.image == _nimg), None)
            if _ntex is None:
                _ntex = nt.nodes.new('ShaderNodeTexImage')
                _ntex.image = _nimg
            nt.links.new(_ntex.outputs['Color'], _nm_node.inputs['Color'])
            nt.links.new(_nm_node.outputs['Normal'], bsdf.inputs['Normal'])
        else:
            for _dnm in [n for n in nt.nodes if n.type == 'NORMAL_MAP']:
                if 'Color' in _dnm.inputs and not _dnm.inputs['Color'].is_linked:
                    nt.nodes.remove(_dnm)

    # Remove unlinked orphan TEX_IMAGE nodes (keep connected Base Color / Alpha / Normal nodes)
    for nd in list(nt.nodes):
        if nd.type == 'TEX_IMAGE' and not any(out.is_linked for out in nd.outputs):
            nt.nodes.remove(nd)

    if bsdf:
        if _is_char_dir:
            _rough = 0.42 if any(t in ml for t in ('weapon', 'blade', 'metal', 'armor')) else 0.65
            _metal = 0.0
            _spec = 0.50 if any(t in ml for t in ('weapon', 'blade', 'metal', 'armor')) else 0.35
        else:
            _rough = 0.92
            _metal = 0.0
            _spec = 0.05
            if _gm is not None:
                _sh_m = _gm.get('shader') or ''
                if 'lit_specialspec' in _sh_m:
                    _metal = 0.90
                    _rough = 0.22
                    _spec = 0.65
                elif (not _gm.get('has_metallic_map')) and (not bsdf.inputs['Base Color'].is_linked) and float(_gm.get('metallic', 0.0)) >= 0.5:
                    _metal = min(0.95, float(_gm['metallic']))
                    _rough = max(0.12, min(0.92, 1.0 - float(_gm.get('smoothness', 0.5))))
                    _spec = 0.60
                elif 'lit_interior' in _sh_m or ('transparent' in _sh_m and _gm.get('blend')):
                    _rough = 0.18
                    _spec = 0.65
        if 'Roughness' in bsdf.inputs and not bsdf.inputs['Roughness'].is_linked:
            bsdf.inputs['Roughness'].default_value = _rough
        if 'Metallic' in bsdf.inputs and not bsdf.inputs['Metallic'].is_linked:
            bsdf.inputs['Metallic'].default_value = _metal
        for _sp_k in ('Specular IOR Level', 'Specular'):
            if _sp_k in bsdf.inputs and not bsdf.inputs[_sp_k].is_linked:
                bsdf.inputs[_sp_k].default_value = _spec
    if bsdf and 'Emission Color' in bsdf.inputs and not bsdf.inputs['Emission Color'].is_linked:
        _ec = bsdf.inputs['Emission Color'].default_value
        _em_tex_fp = None
        _ml_clean = _re.sub(r'\.[0-9]+$', '', mat.name.lower())
        for _ck in (_ml_clean, 'mat_' + _ml_clean):
            _ehit = _mat_emis_json.get(_ck)
            if _ehit and _ehit in _png_by_stem:
                _em_tex_fp = _png_by_stem[_ehit]
                break
        if _em_tex_fp is None and base_img is not None:
            _bfp = getattr(base_img, 'filepath', '') or base_img.name
            _bst = _re.sub(r'\.[0-9]+$', '', os.path.splitext(os.path.basename(_bfp))[0].lower())
            _e_cand = _re.sub(r'_(?:d|diff|diffuse|albedo)$', '_e', _bst) if _bst.endswith(('_d', '_diff', '_diffuse', '_albedo')) else (_bst + '_e')
            if _e_cand in _png_by_stem:
                _em_tex_fp = _png_by_stem[_e_cand]
        _is_neon_mat = any(t in ml for t in ('neon', 'hologram', 'screen', 'monitor', 'billboard', 'led', 'sign_light', 'glow', 'emiss'))
        _gm_ecol = _gm.get('emissive_color') if _gm is not None else None
        _gm_estr = float(_gm.get('emissive_strength') or 0.0) if _gm is not None else 0.0
        if _em_tex_fp:
            _eimg = bpy.data.images.load(_em_tex_fp, check_existing=True)
            _etex = nt.nodes.new('ShaderNodeTexImage')
            _etex.image = _eimg
            nt.links.new(_etex.outputs['Color'], bsdf.inputs['Emission Color'])
            if 'Emission Strength' in bsdf.inputs:
                bsdf.inputs['Emission Strength'].default_value = max(1.4, _gm_estr)
        elif _is_neon_mat or (_gm_ecol is not None):
            if bsdf.inputs['Base Color'].is_linked:
                nt.links.new(bsdf.inputs['Base Color'].links[0].from_socket, bsdf.inputs['Emission Color'])
            elif _gm_ecol is not None:
                bsdf.inputs['Emission Color'].default_value = (float(_gm_ecol[0]), float(_gm_ecol[1]), float(_gm_ecol[2]), 1.0)
            if 'Emission Strength' in bsdf.inputs:
                bsdf.inputs['Emission Strength'].default_value = max(1.6, _gm_estr) if _is_neon_mat else max(1.0, _gm_estr)
        elif bsdf.inputs['Base Color'].is_linked or max(float(_ec[0]), float(_ec[1]), float(_ec[2])) <= 0.02:
            if 'Emission Strength' in bsdf.inputs:
                bsdf.inputs['Emission Strength'].default_value = 0.0
            bsdf.inputs['Emission Color'].default_value = (0.0, 0.0, 0.0, 1.0)
        elif 'Emission Strength' in bsdf.inputs:
            bsdf.inputs['Emission Strength'].default_value = 1.0
    if bsdf and bsdf.inputs['Base Color'].is_linked:
        dc = mat.diffuse_color
        if any(abs(float(dc[k]) - 1.0) > 0.02 for k in range(3)):
            src_sock = bsdf.inputs['Base Color'].links[0].from_socket
            if src_sock.node.type != 'MIX':
                mx = nt.nodes.new('ShaderNodeMix')
                mx.data_type = 'RGBA'
                mx.blend_type = 'MULTIPLY'
                mx.inputs[0].default_value = 1.0
                mx.inputs[7].default_value = (float(dc[0]), float(dc[1]), float(dc[2]), 1.0)
                nt.links.new(src_sock, mx.inputs[6])
                nt.links.new(mx.outputs[2], bsdf.inputs['Base Color'])
    if any(t in ml for t in ('hair', 'lash', 'leaf', 'tree', 'plant', 'bush', 'grass', 'foliage', 'sky', 'decal')):
        mat.use_backface_culling = False

# Bake exported Unity .anim AnimationClips into Blender Actions & NLA Tracks
_baked_actions = []
if _is_char_dir and _master_arm is not None and _anim_dir and os.path.isdir(_anim_dir):
    _anim_files = sorted(_Path(_anim_dir).rglob('*.anim'))
    if _anim_files:
        _non_eff = [
            _p for _p in _anim_files
            if not _p.stem.lower().startswith('eff_') and _p.stem.lower() != 'take 001'
        ]
        if _non_eff:
            _anim_files = _non_eff

        def _anim_prio(_p):
            _nl = _p.stem.lower()
            _rank = 5
            if 'idle' in _nl or 'maincity' in _nl:
                _rank = 0
            elif any(k in _nl for k in ('stand', 'walk', 'run', 'sprint')):
                _rank = 1
            elif any(k in _nl for k in ('attack', 'skill', 'special', 'ultimate')):
                _rank = 2
            elif any(k in _nl for k in ('appear', 'win', 'select', 'switch')):
                _rank = 3
            try:
                _huge = 0 if _p.stat().st_size <= 80 * 1024 * 1024 else 1
            except OSError:
                _huge = 0
            return (_rank, _huge, len(_nl), _nl)
        _anim_files.sort(key=_anim_prio)
        _anim_budget = max(1, _max_anims)
        _anim_scan_limit = max(_anim_budget * 3, 48)

        try:
            from bpy_extras import anim_utils as _anim_utils
        except Exception:
            _anim_utils = None
        import math as _math

        def _euler_deg_to_quat(vals):
            out = []
            for ex, ey, ez in vals:
                rx = _math.radians(ex) * 0.5
                ry = _math.radians(ey) * 0.5
                rz = _math.radians(ez) * 0.5
                cx, sx = _math.cos(rx), _math.sin(rx)
                cy, sy = _math.cos(ry), _math.sin(ry)
                cz, sz = _math.cos(rz), _math.sin(rz)
                out.append((
                    cy * sx * cz + sy * cx * sz,
                    sy * cx * cz - cy * sx * sz,
                    cy * cx * sz - sy * sx * cz,
                    cy * cx * cz + sy * sx * sz,
                ))
            return out

        def _decimate_pairs(_ts, _vs, max_keys=120):
            if max_keys > 0 and len(_ts) > max_keys:
                _step = max(1, len(_ts) // 90)
                _idx = list(range(0, len(_ts) - 1, _step)) + [len(_ts) - 1]
                return [_ts[j] for j in _idx], [_vs[j] for j in _idx]
            return _ts, _vs

        def _load_unity_anim_fast(apath):
            cname = apath.stem
            rot_c, eul_c, pos_c, bs_c = {}, {}, {}, {}
            sec_maps = {1: rot_c, 2: eul_c, 3: pos_c}
            leaf_counts = {1: {}, 2: {}, 3: {}}
            leaf_entries = {1: [], 2: [], 3: []}
            section = 0  # 0=none, 1=rot, 2=eul, 3=pos, 4=float
            sec_indent = 0
            cur_t, cur_v, ct, cur_attr = [], [], None, ''

            def _flush_float():
                nonlocal cur_t, cur_v, ct, cur_attr
                if section == 4 and cur_t and cur_attr.startswith('blendShape.'):
                    bs_k = cur_attr[11:].strip()
                    if bs_k:
                        ta, va = _decimate_pairs(cur_t, cur_v, 120)
                        bs_c[bs_k] = (ta, va)
                cur_t, cur_v, ct, cur_attr = [], [], None, ''

            with open(apath, 'rb') as _fh:
                for raw in _fh:
                    s = raw.lstrip(b' \t')
                    if not s or s.startswith((b'\r', b'\n')):
                        continue
                    indent = len(raw) - len(s)
                    b0 = s[0]

                    if section and indent <= sec_indent and b0 != 45:
                        _flush_float()
                        section = 0

                    if section == 0:
                        if b0 == 109:  # 'm'
                            if s.startswith(b'm_Name:') and cname == apath.stem:
                                v = s[7:].strip().strip(b'\'"').decode('utf-8', errors='ignore')
                                if v:
                                    cname = v
                            elif s.startswith(b'm_RotationCurves:'):
                                section = 0 if b'[]' in s else 1
                                sec_indent = indent
                                cur_t, cur_v, ct, cur_attr = [], [], None, ''
                            elif s.startswith(b'm_EulerCurves:'):
                                section = 0 if b'[]' in s else 2
                                sec_indent = indent
                                cur_t, cur_v, ct, cur_attr = [], [], None, ''
                            elif s.startswith(b'm_PositionCurves:'):
                                section = 0 if b'[]' in s else 3
                                sec_indent = indent
                                cur_t, cur_v, ct, cur_attr = [], [], None, ''
                            elif s.startswith(b'm_FloatCurves:'):
                                section = 0 if b'[]' in s else 4
                                sec_indent = indent
                                cur_t, cur_v, ct, cur_attr = [], [], None, ''
                        continue

                    if b0 == 45:
                        if s.startswith(b'- curve:'):
                            _flush_float()
                            continue
                        s = s[1:].lstrip(b' \t')
                        if not s:
                            continue
                        b0 = s[0]

                    if b0 == 116 and s.startswith(b'time:'):
                        try:
                            ct = float(s[5:])
                        except ValueError:
                            ct = None
                    elif b0 == 118 and ct is not None and s.startswith(b'value:'):
                        if section == 4:
                            try:
                                _fv = float(s[6:].strip())
                                cur_t.append(ct)
                                cur_v.append(_fv)
                            except ValueError:
                                pass
                            ct = None
                            continue
                        _lb, _rb = s.find(b'{'), s.rfind(b'}')
                        if _lb >= 0 and _rb > _lb:
                            x = y = z = 0.0
                            w = 1.0
                            parsed_any = False
                            for _pt in s[_lb + 1:_rb].split(b','):
                                if b':' not in _pt:
                                    continue
                                _kb, _vb = _pt.split(b':', 1)
                                _ks = _kb.strip()
                                try:
                                    _fv = float(_vb)
                                except ValueError:
                                    continue
                                parsed_any = True
                                if _ks == b'x':
                                    x = _fv
                                elif _ks == b'y':
                                    y = _fv
                                elif _ks == b'z':
                                    z = _fv
                                elif _ks == b'w':
                                    w = _fv
                            if parsed_any:
                                cur_t.append(ct)
                                if section == 1:
                                    cur_v.append((x, y, z, w))
                                else:
                                    cur_v.append((x, y, z))
                        ct = None
                    elif section == 4 and b0 == 97 and s.startswith(b'attribute:'):
                        cur_attr = s[10:].strip().strip(b'\'"').decode('utf-8', errors='ignore')
                    elif b0 == 112 and s.startswith(b'path:'):
                        if section == 4:
                            continue
                        rp = s[5:].strip().strip(b'\'"').decode('utf-8', errors='ignore')
                        if cur_t:
                            ta, va = _decimate_pairs(cur_t, cur_v, 120)
                            sec_maps[section][rp] = (ta, va)
                            lf = rp.rsplit('/', 1)[-1]
                            if lf:
                                _lc = leaf_counts[section]
                                _lc[lf] = _lc.get(lf, 0) + 1
                                leaf_entries[section].append((lf, ta, va))
                        cur_t, cur_v, ct = [], [], None

            _flush_float()
            for _sid, _cmap in sec_maps.items():
                _lc = leaf_counts[_sid]
                for _lf, _ta, _va in leaf_entries[_sid]:
                    if _lc.get(_lf, 0) == 1 and _lf not in _cmap:
                        _cmap[_lf] = (_ta, _va)
            for k, (ta, ev) in eul_c.items():
                if k not in rot_c and ev:
                    rot_c[k] = (ta, _euler_deg_to_quat(ev))
            return cname, rot_c, pos_c, bs_c

        # Build bone lookup table (names, paths, CRC32 hashes, and raw local rest transforms)
        _arm_scale = sum(abs(float(v)) for v in _master_arm.matrix_world.to_scale()) / 3.0
        _pos_scale = (1.0 / _arm_scale) if (0.005 < _arm_scale < 0.2) else 1.0
        _prefixes = ['', 'Bone_Root/', 'Root/', 'Root/Bone_Root/', f'{_char_name}_Model/', f'{_char_name}/', 'Model/']
        _bip_roots = {
            _m.group(0).lower()
            for _b in _master_arm.data.bones
            if (_m := _re.fullmatch(r'bip\d+', _re.sub(r'\.[0-9]+$', '', _b.name), _re.I))
        }
        _allow_bip_canon = len(_bip_roots) <= 1
        _bone_records = []
        for _b in _master_arm.data.bones:
            pts = []
            cur = _b
            while cur is not None:
                pts.append(cur.name)
                cur = cur.parent
            pts.reverse()
            cands = [_b.name]
            for k in range(len(pts)):
                sub = '/'.join(pts[k:])
                sub_clean = _re.sub(r'\.[0-9]+(?=/|$)', '', sub)
                _sub_vars = (sub, sub_clean) if sub_clean != sub else (sub,)
                for _sv in _sub_vars:
                    for _pf in _prefixes:
                        full_sub = _pf + _sv
                        cands.append(full_sub)
                        cands.append(f'path_{_zlib.crc32(full_sub.encode("utf-8"))}')
                if _allow_bip_canon:
                    _canon_sub = _re.sub(r'\bbip\d+\b', 'Bip001', sub_clean, flags=_re.I)
                    if _canon_sub != sub_clean:
                        for _pf in _prefixes:
                            _full_c = _pf + _canon_sub
                            cands.append(_full_c)
                            cands.append(f'path_{_zlib.crc32(_full_c.encode("utf-8"))}')
            loc_m = (_b.parent.matrix_local.inverted() @ _b.matrix_local) if _b.parent else _b.matrix_local
            rest_q = loc_m.to_quaternion()
            inv_rest_q = rest_q.inverted()
            rest_t = loc_m.translation.copy()
            _bone_records.append((_b.name, list(dict.fromkeys(cands)), rest_q, inv_rest_q, rest_t))

        if _master_arm.animation_data is None:
            _master_arm.animation_data_create()
        try:
            bpy.context.scene.render.fps = 60
            bpy.context.scene.render.fps_base = 1.0
        except Exception:
            pass

        _sk_meshes = []
        for _mo in bpy.data.objects:
            if _mo.type == 'MESH' and _mo.data and getattr(_mo.data, 'shape_keys', None):
                _kb_lookup = {}
                for _kb in _mo.data.shape_keys.key_blocks:
                    _kbn = _kb.name
                    if _kbn == 'Basis':
                        continue
                    _kb_lookup[_kbn] = _kbn
                    _kb_lookup[_kbn.lower()] = _kbn
                    _kbn_clean = _re.sub(r'\.[0-9]+$', '', _kbn)
                    _kb_lookup.setdefault(_kbn_clean.lower(), _kbn)
                    _kb_lookup.setdefault(str(_zlib.crc32(_kbn.encode('utf-8')) & 0xFFFFFFFF), _kbn)
                    _kb_lookup.setdefault(str(_zlib.crc32(_kbn_clean.encode('utf-8')) & 0xFFFFFFFF), _kbn)
                    _kb_lookup.setdefault(str(_zlib.crc32(f'blendShape.{_kbn_clean}'.encode('utf-8')) & 0xFFFFFFFF), _kbn)
                if _kb_lookup:
                    _sk_meshes.append((_mo.data.shape_keys, _kb_lookup))

        for _ap in _anim_files[:_anim_scan_limit]:
            if len(_baked_actions) >= _anim_budget:
                break
            try:
                _cname, _rot_c, _pos_c, _bs_c = _load_unity_anim_fast(_ap)
                if not _rot_c and not _pos_c and not _bs_c:
                    continue
                _short_name = _cname
                if _char_name and _short_name.startswith(_char_name + '_Ani_'):
                    _short_name = _short_name[len(_char_name) + 5:]
                elif _char_name and _short_name.startswith(_char_name + '_'):
                    _short_name = _short_name[len(_char_name) + 1:]
                _act = bpy.data.actions.new(name=_short_name or _cname)
                _act.use_fake_user = True
                _slot = None
                if hasattr(_act, 'slots') and _anim_utils is not None:
                    _slot = _act.slots.new('OBJECT', _master_arm.name)
                    _master_arm.animation_data.action = _act
                    _master_arm.animation_data.action_slot = _slot
                    _fcurves = _anim_utils.action_ensure_channelbag_for_slot(_act, _slot).fcurves
                else:
                    _fcurves = _act.fcurves

                _bone_tracks = []
                for _bname, _cands, _rq, _inv_rq, _rt in _bone_records:
                    _rc_hit = next((_rot_c[_c] for _c in _cands if _c in _rot_c), None)
                    _pc_hit = next((_pos_c[_c] for _c in _cands if _c in _pos_c), None)
                    if _rc_hit is None and _pc_hit is None:
                        continue
                    _bname_q = _bname.replace('\\', '\\\\').replace('"', '\\"')
                    _dqs = None
                    if _rc_hit is not None:
                        _ts, _qvs = _rc_hit
                        _prev_q = None
                        _rows = []
                        for _t, (_qx, _qy, _qz, _qw) in zip(_ts, _qvs):
                            _uq = _Quat((_qw, _qx, -_qy, -_qz))
                            _dq = _inv_rq @ _uq
                            if _prev_q is not None and _prev_q.dot(_dq) < 0.0:
                                _dq = -_dq
                            _prev_q = _dq
                            _rows.append((1.0 + _t * 60.0, _dq))
                        _dqs = _rows
                        _dp = f'pose.bones["{_bname_q}"].rotation_quaternion'
                        for _ci, _attr_i in enumerate((0, 1, 2, 3)):
                            _fc = _fcurves.new(data_path=_dp, index=_attr_i)
                            _fc.keyframe_points.add(len(_rows))
                            _co = []
                            for _fr, _dq in _rows:
                                _co.append(_fr)
                                _co.append(float(_dq[_attr_i]))
                            _fc.keyframe_points.foreach_set('co', _co)
                            _fc.update()

                    if _pc_hit is not None:
                        _pts, _pvs = _pc_hit
                        _is_root_bone = bool(_re.fullmatch(r'bip\d+(?: pelvis)?|root|bone_root', _bname.lower()))
                        if not _is_root_bone:
                            _max_pd = max(
                                (_Vec((-_px * _pos_scale, _py * _pos_scale, _pz * _pos_scale)) - _rt).length
                                for _px, _py, _pz in _pvs[::max(1, len(_pvs) // 8)]
                            ) if _pvs else 0.0
                            _include_pos = _max_pd > 1e-3
                        else:
                            _include_pos = True
                        if _include_pos and _pvs:
                            _prows = []
                            for _t, (_px, _py, _pz) in zip(_pts, _pvs):
                                _up = _Vec((-_px * _pos_scale, _py * _pos_scale, _pz * _pos_scale))
                                _dl = _inv_rq @ (_up - _rt)
                                _prows.append((1.0 + _t * 60.0, _dl))
                            _dp = f'pose.bones["{_bname_q}"].location'
                            for _ci in (0, 1, 2):
                                _fc = _fcurves.new(data_path=_dp, index=_ci)
                                _fc.keyframe_points.add(len(_prows))
                                _co = []
                                for _fr, _dl in _prows:
                                    _co.append(_fr)
                                    _co.append(float(_dl[_ci]))
                                _fc.keyframe_points.foreach_set('co', _co)
                                _fc.update()
                    _bone_tracks.append((_bname, _dqs))

                if len(_fcurves) > 0:
                    _tr = _master_arm.animation_data.nla_tracks.new()
                    _tr.name = _act.name
                    _st = _tr.strips.new(_act.name, 1, _act)
                    if hasattr(_st, 'action_slot') and _slot is not None:
                        _st.action_slot = _slot
                    _tr.mute = True
                    _baked_actions.append((_act, _slot))
                else:
                    bpy.data.actions.remove(_act, do_unlink=True)

                # Bake matching blendShape curves onto mesh Shape Keys
                if _bs_c and _sk_meshes:
                    for _sk_idx, (_sk, _kb_lookup) in enumerate(_sk_meshes):
                        _bs_hits = []
                        for _bsk, (_bts, _bvs) in _bs_c.items():
                            _kbn = _kb_lookup.get(_bsk) or _kb_lookup.get(_bsk.lower())
                            if _kbn is not None and _bts and _bvs:
                                _bs_hits.append((_kbn, _bts, _bvs))
                        if not _bs_hits:
                            continue
                        if _sk.animation_data is None:
                            _sk.animation_data_create()
                        _face_anm = f'{_short_name or _cname}_Face' + (f'_{_sk_idx}' if _sk_idx else '')
                        _fact = bpy.data.actions.new(name=_face_anm)
                        _fact.use_fake_user = True
                        _fslot = None
                        if hasattr(_fact, 'slots') and _anim_utils is not None:
                            _fslot = _fact.slots.new('KEY', _sk.name)
                            _sk.animation_data.action = _fact
                            _sk.animation_data.action_slot = _fslot
                            _ffcurves = _anim_utils.action_ensure_channelbag_for_slot(_fact, _fslot).fcurves
                        else:
                            _ffcurves = _fact.fcurves
                        for _kbn, _bts, _bvs in _bs_hits:
                            _max_b = max((abs(float(v)) for v in _bvs), default=1.0)
                            _div = 100.0 if _max_b > 1.5 else 1.0
                            _kbn_q = _kbn.replace('\\', '\\\\').replace('"', '\\"')
                            _fc = _ffcurves.new(data_path=f'key_blocks["{_kbn_q}"].value')
                            _fc.keyframe_points.add(len(_bts))
                            _co = []
                            for _t, _v in zip(_bts, _bvs):
                                _co.append(1.0 + _t * 60.0)
                                _co.append(max(0.0, min(1.0, float(_v) / _div)))
                            _fc.keyframe_points.foreach_set('co', _co)
                            _fc.update()
                        _ftr = _sk.animation_data.nla_tracks.new()
                        _ftr.name = _fact.name
                        _fst = _ftr.strips.new(_fact.name, 1, _fact)
                        if hasattr(_fst, 'action_slot') and _fslot is not None:
                            _fst.action_slot = _fslot
                        _ftr.mute = True
                        _sk.animation_data.action = None
            except Exception as _ae:
                print(f'WARN anim bake {_ap.name}: {_ae}', flush=True)

        _master_arm.animation_data.action = None
        for _pb in _master_arm.pose.bones:
            _pb.rotation_quaternion = (1.0, 0.0, 0.0, 0.0)
            _pb.location = (0.0, 0.0, 0.0)
            _pb.scale = (1.0, 1.0, 1.0)
        print(f'Baked {len(_baked_actions)} animation Action(s) onto {_master_arm.name}', flush=True)

try:
    bpy.data.orphans_purge(do_local_ids=True, do_linked_ids=True, do_recursive=True)
except Exception:
    pass

# Export GLB (preserving raw Unity bone axes for OpenZenless 3D Viewer & embedded Actions/Morphs)
_gltf_kw = {'filepath': _out_glb, 'export_format': 'GLB'}
if _is_char_dir:
    try:
        _grna = bpy.ops.export_scene.gltf.get_rna_type().properties
        if 'export_skins' in _grna:
            _gltf_kw['export_skins'] = True
        if 'export_morph' in _grna:
            _gltf_kw['export_morph'] = True
        if 'export_morph_normal' in _grna:
            _gltf_kw['export_morph_normal'] = True
        if _baked_actions:
            if 'export_animations' in _grna:
                _gltf_kw['export_animations'] = True
            if 'export_force_sampling' in _grna:
                _gltf_kw['export_force_sampling'] = False
            if 'export_animation_mode' in _grna:
                _gltf_kw['export_animation_mode'] = 'ACTIONS'
            elif 'export_nla_strips' in _grna:
                _gltf_kw['export_nla_strips'] = True
    except Exception:
        pass
bpy.ops.export_scene.gltf(**_gltf_kw)

# Convert master armature bone orientations to clean Blender limb-aligned orientations + conjugate Actions & save .blend
if _save_blend:
    if _master_arm is not None and fbxs:
        try:
            _raw_mats = {b.name: b.matrix_local.copy() for b in _master_arm.data.bones}
            _raw_parents = {b.name: (b.parent.name if b.parent else None) for b in _master_arm.data.bones}
            _before_tmp = set(bpy.data.objects)
            _raw_s = sum(abs(float(v)) for v in _master_arm.matrix_world.to_scale()) / 3.0
            _imp_s = None
            try:
                _fbx_import_call(fbxs[0], auto_orient=True)
                _tmp_new = [o for o in bpy.data.objects if o not in _before_tmp]
                _tmp_arms = [o for o in _tmp_new if o.type == 'ARMATURE']
                if _tmp_arms:
                    _ts = min((max(abs(float(v)) for v in o.matrix_world.to_scale()) for o in _tmp_arms), default=1.0)
                    if 0.0 < _ts < 0.1 and _raw_s > 0.2:
                        for o in _tmp_new:
                            bpy.data.objects.remove(o, do_unlink=True)
                        _fbx_import_call(fbxs[0], global_scale=1.0 / _ts, auto_orient=True)
                        _tmp_new = [o for o in bpy.data.objects if o not in _before_tmp]
                        _tmp_arms = [o for o in _tmp_new if o.type == 'ARMATURE']
                _auto_arm = max(_tmp_arms, key=lambda a: len(a.data.bones), default=None) if _tmp_arms else None
                if _auto_arm is not None:
                    _auto_info = {
                        _re.sub(r'\.[0-9]+$', '', b.name): (b.head_local.copy(), b.tail_local.copy(), b.matrix_local.copy())
                        for b in _auto_arm.data.bones
                    }
                    bpy.context.view_layer.objects.active = _master_arm
                    bpy.ops.object.mode_set(mode='EDIT')
                    for _eb in _master_arm.data.edit_bones:
                        _ai = _auto_info.get(_eb.name)
                        if _ai is not None:
                            _eb.head = _ai[0]
                            _eb.tail = _ai[1]
                            if (_eb.tail - _eb.head).length < 1e-5:
                                _eb.tail = _eb.head + _Vec((0.0, 0.02, 0.0))
                            try:
                                _, _roll = _ai[2].to_3x3().to_quaternion(), 0.0
                                _eb.align_roll((_ai[2].to_3x3() @ _Vec((0.0, 0.0, 1.0))))
                            except Exception:
                                pass
                    bpy.ops.object.mode_set(mode='OBJECT')

                    # Conjugate all baked rotation_quaternion & location FCurves from raw axes -> auto axes
                    _D_q = {}
                    _D_loc = {}
                    for _b in _master_arm.data.bones:
                        _rm = _raw_mats.get(_b.name)
                        if _rm is None:
                            continue
                        _D_q[_b.name] = (_b.matrix_local.to_3x3().inverted() @ _rm.to_3x3()).to_quaternion()
                        _pn = _raw_parents.get(_b.name)
                        _rp = _raw_mats.get(_pn) if _pn else None
                        if _rp is not None:
                            _D_loc[_b.name] = (_b.matrix_local.to_3x3().inverted() @ _rp.to_3x3()) @ _rm.to_3x3().inverted()
                        else:
                            _D_loc[_b.name] = _b.matrix_local.to_3x3().inverted()

                    if _baked_actions:
                        from bpy_extras import anim_utils as _anim_utils
                    for _act, _slot in _baked_actions:
                        _fcs = _anim_utils.action_ensure_channelbag_for_slot(_act, _slot).fcurves if (hasattr(_act, 'slots') and _slot is not None) else _act.fcurves
                        _by_bone_q = {}
                        _by_bone_p = {}
                        for _fc in _fcs:
                            _dp = _fc.data_path
                            if _dp.startswith('pose.bones[') and _dp.endswith('].rotation_quaternion'):
                                _bn = _json.loads(_dp[len('pose.bones['):-len('].rotation_quaternion')])
                                _by_bone_q.setdefault(_bn, {})[_fc.array_index] = _fc
                            elif _dp.startswith('pose.bones[') and _dp.endswith('].location'):
                                _bn = _json.loads(_dp[len('pose.bones['):-len('].location')])
                                _by_bone_p.setdefault(_bn, {})[_fc.array_index] = _fc
                        for _bn, _imap in _by_bone_q.items():
                            _dq_conv = _D_q.get(_bn)
                            if _dq_conv is None or len(_imap) != 4:
                                continue
                            _dq_inv = _dq_conv.inverted()
                            _npts = len(_imap[0].keyframe_points)
                            _bufs = []
                            for _ci in range(4):
                                _arr = [0.0] * (_npts * 2)
                                _imap[_ci].keyframe_points.foreach_get('co', _arr)
                                _bufs.append(_arr)
                            for _ki in range(_npts):
                                _vi = _ki * 2 + 1
                                _q = _Quat((_bufs[0][_vi], _bufs[1][_vi], _bufs[2][_vi], _bufs[3][_vi]))
                                _nq = _dq_conv @ _q @ _dq_inv
                                for _ci in range(4):
                                    _bufs[_ci][_vi] = float(_nq[_ci])
                            for _ci in range(4):
                                _imap[_ci].keyframe_points.foreach_set('co', _bufs[_ci])
                                _imap[_ci].update()
                        for _bn, _imap in _by_bone_p.items():
                            _rm = _raw_mats.get(_bn)
                            _b_final = _master_arm.data.bones.get(_bn)
                            if _rm is None or _b_final is None or len(_imap) != 3:
                                continue
                            _M_p = _b_final.matrix_local.to_3x3().inverted() @ _rm.to_3x3()
                            _npts = len(_imap[0].keyframe_points)
                            _bufs = []
                            for _ci in range(3):
                                _arr = [0.0] * (_npts * 2)
                                _imap[_ci].keyframe_points.foreach_get('co', _arr)
                                _bufs.append(_arr)
                            for _ki in range(_npts):
                                _vi = _ki * 2 + 1
                                _v = _M_p @ _Vec((_bufs[0][_vi], _bufs[1][_vi], _bufs[2][_vi]))
                                for _ci in range(3):
                                    _bufs[_ci][_vi] = float(_v[_ci])
                            for _ci in range(3):
                                _imap[_ci].keyframe_points.foreach_set('co', _bufs[_ci])
                                _imap[_ci].update()
            finally:
                for o in [obj for obj in bpy.data.objects if obj not in _before_tmp and obj != _master_arm]:
                    try:
                        bpy.data.objects.remove(o, do_unlink=True)
                    except Exception:
                        pass
                try:
                    bpy.data.orphans_purge(do_local_ids=True, do_linked_ids=True, do_recursive=True)
                except Exception:
                    pass
        except Exception as _be:
            print(f'WARN auto-orient .blend step: {_be}', flush=True)

    if _master_arm is not None:
        try:
            _organize_bone_collections(_master_arm)
        except Exception as _bce:
            print(f'WARN bone collections: {_bce}', flush=True)

    if _is_char_dir and _use_toon_blend:
        try:
            _apply_zzz_toon_shader_to_blend()
        except Exception as _tse:
            print(f'WARN ZZZ_Toon_Shader: {_tse}', flush=True)
    elif not _is_char_dir:
        try:
            _apply_scene_lights_and_world(_char_dir)
        except Exception as _sle:
            print(f'WARN scene lights .blend: {_sle}', flush=True)

    try:
        bpy.ops.file.pack_all()
    except Exception as _pe:
        print(f'WARN pack_all: {_pe}', flush=True)
    bpy.ops.wm.save_as_mainfile(filepath=_save_blend, compress=True)
    print(f'Saved pre-rigged Blender project -> {_save_blend}', flush=True)
