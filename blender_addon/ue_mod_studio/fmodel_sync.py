"""FModel JSON metadata loader, Material.uems sync, EFF-style Toggle Group & Hotkey helpers."""

from __future__ import annotations

import json
import os
import re
from typing import Dict, List, Optional, Tuple

import bmesh
import bpy
from mathutils import Vector

from . import properties as uems_props
from .preferences import ensure_bundled_importable, resolve_effective_paths


def ensure_core_importable(scene=None) -> str:
    return ensure_bundled_importable()


# ==================== UE Key Mapping & Modal Recorder Helpers ====================

BLENDER_TO_UE_KEY: Dict[str, str] = {
    "NUMPAD_0": "NumPadZero",
    "NUMPAD_1": "NumPadOne",
    "NUMPAD_2": "NumPadTwo",
    "NUMPAD_3": "NumPadThree",
    "NUMPAD_4": "NumPadFour",
    "NUMPAD_5": "NumPadFive",
    "NUMPAD_6": "NumPadSix",
    "NUMPAD_7": "NumPadSeven",
    "NUMPAD_8": "NumPadEight",
    "NUMPAD_9": "NumPadNine",
    "NUMPAD_ASTERIX": "Multiply",
    "NUMPAD_PLUS": "Add",
    "NUMPAD_MINUS": "Subtract",
    "NUMPAD_SLASH": "Divide",
    "NUMPAD_PERIOD": "Decimal",
    "ZERO": "Zero",
    "ONE": "One",
    "TWO": "Two",
    "THREE": "Three",
    "FOUR": "Four",
    "FIVE": "Five",
    "SIX": "Six",
    "SEVEN": "Seven",
    "EIGHT": "Eight",
    "NINE": "Nine",
    "F1": "F1",
    "F2": "F2",
    "F3": "F3",
    "F4": "F4",
    "F5": "F5",
    "F6": "F6",
    "F7": "F7",
    "F8": "F8",
    "F9": "F9",
    "F10": "F10",
    "F11": "F11",
    "F12": "F12",
    "LEFT_BRACKET": "LeftBracket",
    "RIGHT_BRACKET": "RightBracket",
    "SEMI_COLON": "Semicolon",
    "QUOTE": "Apostrophe",
    "COMMA": "Comma",
    "PERIOD": "Period",
    "SLASH": "Slash",
    "BACK_SLASH": "Backslash",
    "ACCENT_GRAVE": "Tilde",
    "MINUS": "Hyphen",
    "EQUAL": "Equals",
    "INSERT": "Insert",
    "HOME": "Home",
    "END": "End",
    "PAGE_UP": "PageUp",
    "PAGE_DOWN": "PageDown",
    "UP_ARROW": "Up",
    "DOWN_ARROW": "Down",
    "LEFT_ARROW": "Left",
    "RIGHT_ARROW": "Right",
    "TAB": "Tab",
    "SPACE": "SpaceBar",
    "BUTTON4MOUSE": "ThumbMouseButton",
    "BUTTON5MOUSE": "ThumbMouseButton2",
}
for _ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
    BLENDER_TO_UE_KEY[_ch] = _ch

_UE_KEY_DISPLAY: Dict[str, str] = {
    "None": "仅 UI",
    "NumPadZero": "Num 0",
    "NumPadOne": "Num 1",
    "NumPadTwo": "Num 2",
    "NumPadThree": "Num 3",
    "NumPadFour": "Num 4",
    "NumPadFive": "Num 5",
    "NumPadSix": "Num 6",
    "NumPadSeven": "Num 7",
    "NumPadEight": "Num 8",
    "NumPadNine": "Num 9",
    "Multiply": "Num *",
    "Add": "Num +",
    "Subtract": "Num -",
    "Divide": "Num /",
    "Decimal": "Num .",
    "Zero": "0",
    "One": "1",
    "Two": "2",
    "Three": "3",
    "Four": "4",
    "Five": "5",
    "Six": "6",
    "Seven": "7",
    "Eight": "8",
    "Nine": "9",
    "LeftBracket": "[",
    "RightBracket": "]",
    "Semicolon": ";",
    "Apostrophe": "'",
    "Comma": ",",
    "Period": ".",
    "Slash": "/",
    "Backslash": "\\",
    "Tilde": "~",
    "Hyphen": "-",
    "Equals": "=",
    "ThumbMouseButton": "侧键4",
    "ThumbMouseButton2": "侧键5",
}


def format_ue_hotkey(modifier: str, hotkey: str) -> str:
    hk = (hotkey or "").strip()
    if not hk or hk == "None":
        return "无按键 (仅 UI)"
    label = _UE_KEY_DISPLAY.get(hk, hk)
    mod = (modifier or "None").strip()
    if mod and mod != "None":
        return f"{mod} + {label}"
    return label


def classify_ue_key_event(event) -> Tuple[str, Optional[Tuple[str, str]]]:
    """Translate a Blender modal event into ('KEY', (modifier, ue_key)) / 'WAIT' / 'CANCEL' / 'CLEAR' / 'INVALID'."""
    etype = str(getattr(event, "type", "")).upper()
    val = str(getattr(event, "value", ""))
    if val != "PRESS":
        return "WAIT", None
    if etype in {
        "LEFT_CTRL", "RIGHT_CTRL", "LEFT_SHIFT", "RIGHT_SHIFT",
        "LEFT_ALT", "RIGHT_ALT", "OSKEY", "MOUSEMOVE", "INBETWEEN_MOUSEMOVE",
        "TIMER", "WINDOW_DEACTIVATE",
    }:
        return "WAIT", None
    has_alt = bool(getattr(event, "alt", False))
    has_ctrl = bool(getattr(event, "ctrl", False))
    has_shift = bool(getattr(event, "shift", False))
    if etype == "ESC" and not (has_alt or has_ctrl or has_shift):
        return "CANCEL", None
    if etype in ("BACK_SPACE", "DEL") and not (has_alt or has_ctrl or has_shift):
        return "CLEAR", ("None", "None")

    ue_key = BLENDER_TO_UE_KEY.get(etype)
    if not ue_key:
        return "INVALID", None

    # ModHub IsModifierPressed natively supports single modifiers: None / Alt / Ctrl / Shift
    modifier = "None"
    if has_alt:
        modifier = "Alt"
    elif has_ctrl:
        modifier = "Ctrl"
    elif has_shift:
        modifier = "Shift"
    return "KEY", (modifier, ue_key)


def pick_next_default_hotkey(scene) -> Tuple[str, str]:
    used = {(g.modifier, g.hotkey) for g in scene.uems.toggle_groups}
    for key in (
        "NumPadOne", "NumPadTwo", "NumPadThree", "NumPadFour", "NumPadFive",
        "NumPadSix", "NumPadSeven", "NumPadEight", "NumPadNine", "NumPadZero",
    ):
        if ("None", key) not in used:
            return "None", key
    return "None", "None"


# ==================== Material.uems Population & Viewport Preview ====================

def populate_material_from_parsed_mi(
    mat: bpy.types.Material,
    pmi,
    content_root: str = "",
    slot_name: str = "",
    original_mi_path: str = "",
    preserve_existing_overrides: bool = True,
) -> None:
    """Populate bpy.types.Material.uems from a ParsedMaterialInstance with full source texture inheritance."""
    ensure_core_importable()
    from core.fmodel_parser import infer_texture_import_settings
    from core.game_profiles import SILVER_PALACE_MIT_PRESETS

    mcfg = mat.uems
    prev_tex_files: Dict[str, Tuple[str, Optional[bpy.types.Image], bool, str, bool, str]] = {}
    if preserve_existing_overrides:
        for tp in mcfg.textures:
            if tp.source_file or tp.source_image:
                prev_tex_files[tp.param_name] = (
                    tp.source_file,
                    tp.source_image,
                    tp.use_custom_settings,
                    tp.compression_settings,
                    tp.srgb,
                    tp.lod_group,
                )

    uems_props._SUPPRESS_MIT_PRESET_CALLBACK = True
    uems_props._SUPPRESS_PARAM_CALLBACK = True
    uems_props._SUPPRESS_TEX_CALLBACK = True
    try:
        mcfg.is_configured = True
        if slot_name:
            mcfg.slot_name = slot_name
        elif not mcfg.slot_name:
            mcfg.slot_name = mat.name.split("__S", 1)[0].split(".", 1)[0]

        orig_mi = original_mi_path or getattr(pmi, "package_path", "") or mcfg.original_mi_path
        if orig_mi:
            mcfg.original_mi_path = orig_mi
        if pmi.parent_path:
            mcfg.parent_path = pmi.parent_path
        if pmi.parent_class in ("Material", "MaterialInstanceConstant"):
            mcfg.parent_class = pmi.parent_class

        if mcfg.original_mi_path:
            mcfg.mit_preset = "INHERIT_ORIG"
        else:
            base_parent = (pmi.parent_path or "").rsplit("/", 1)[-1].split(".", 1)[0]
            if base_parent in SILVER_PALACE_MIT_PRESETS:
                mcfg.mit_preset = base_parent
            else:
                mcfg.mit_preset = "CUSTOM"

        mcfg.scalars.clear()
        for sk, sv in sorted(pmi.scalars.items()):
            sp = mcfg.scalars.add()
            sp.name = sk
            sp.default_value = float(sv)
            sp.value = float(sv)
            sp.modified = False

        mcfg.vectors.clear()
        for vk, vv in sorted(pmi.vectors.items()):
            vp = mcfg.vectors.add()
            vp.name = vk
            rgba = (float(vv[0]), float(vv[1]), float(vv[2]), float(vv[3]))
            vp.default_value = rgba
            vp.value = rgba
            vp.modified = False

        mcfg.switches.clear()
        for bk, bv in sorted(pmi.switches.items()):
            sw = mcfg.switches.add()
            sw.name = bk
            sw.value = bool(bv)
            sw.modified = False

        mcfg.textures.clear()
        for tk, t_ue_path in sorted(pmi.textures.items()):
            tp = mcfg.textures.add()
            tp.param_name = tk
            tp.original_ue_path = t_ue_path
            comp, srgb, lod, src_tag = infer_texture_import_settings(tk, t_ue_path, content_root)
            tp.compression_settings = comp
            tp.srgb = srgb
            tp.lod_group = lod
            tp.inherited_source = src_tag
            tp.use_custom_settings = False
            if tk in prev_tex_files:
                sf, si, uc, c_ov, s_ov, l_ov = prev_tex_files[tk]
                tp.source_file = sf
                tp.source_image = si
                tp.use_custom_settings = uc
                if uc:
                    tp.compression_settings = c_ov
                    tp.srgb = s_ov
                    tp.lod_group = l_ov
    finally:
        uems_props._SUPPRESS_MIT_PRESET_CALLBACK = False
        uems_props._SUPPRESS_PARAM_CALLBACK = False
        uems_props._SUPPRESS_TEX_CALLBACK = False


def sync_viewport_preview_for_material(mat: bpy.types.Material) -> str:
    """Wire overridden PNG/Image textures (BaseMap, NormalMap, MRA Map) into Blender's Principled BSDF."""
    if mat is None:
        return "未选中材质。"
    mcfg = mat.uems
    mat.use_nodes = True
    nt = mat.node_tree
    bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
    if bsdf is None:
        out = next((n for n in nt.nodes if n.type == "OUTPUT_MATERIAL"), None)
        if out is None:
            out = nt.nodes.new("ShaderNodeOutputMaterial")
            out.location = (420, 0)
        bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
        bsdf.location = (100, 0)
        nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    def _get_img(tp) -> Optional[bpy.types.Image]:
        if tp.source_image is not None:
            return tp.source_image
        if tp.source_file:
            fp = bpy.path.abspath(tp.source_file)
            if os.path.isfile(fp):
                return bpy.data.images.load(fp, check_existing=True)
        return None

    updated = 0
    for tp in mcfg.textures:
        img = _get_img(tp)
        if img is None:
            continue
        pl = tp.param_name.lower()
        if any(k in pl for k in ("base", "diffuse", "albedo", "color")):
            tex = nt.nodes.get("UEMS_BaseMap") or nt.nodes.new("ShaderNodeTexImage")
            tex.name = "UEMS_BaseMap"
            tex.location = (-360, 260)
            tex.image = img
            try:
                img.colorspace_settings.name = "sRGB"
            except Exception:
                pass
            if "Base Color" in bsdf.inputs:
                nt.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
            updated += 1
        elif "normal" in pl:
            tex = nt.nodes.get("UEMS_NormalMap") or nt.nodes.new("ShaderNodeTexImage")
            tex.name = "UEMS_NormalMap"
            tex.location = (-740, -340)
            tex.image = img
            try:
                img.colorspace_settings.name = "Non-Color"
            except Exception:
                pass
            sep_n = nt.nodes.get("UEMS_N_Sep") or nt.nodes.new("ShaderNodeSeparateColor")
            sep_n.name = "UEMS_N_Sep"
            sep_n.location = (-460, -340)
            inv_g = nt.nodes.get("UEMS_N_InvG") or nt.nodes.new("ShaderNodeMath")
            inv_g.name = "UEMS_N_InvG"
            inv_g.operation = "SUBTRACT"
            inv_g.inputs[0].default_value = 1.0
            inv_g.location = (-300, -360)
            cmb_n = nt.nodes.get("UEMS_N_Cmb") or nt.nodes.new("ShaderNodeCombineColor")
            cmb_n.name = "UEMS_N_Cmb"
            cmb_n.location = (-140, -340)
            nmap = nt.nodes.get("UEMS_N_Map") or nt.nodes.new("ShaderNodeNormalMap")
            nmap.name = "UEMS_N_Map"
            nmap.location = (-10, -340)
            nt.links.new(tex.outputs["Color"], sep_n.inputs["Color"])
            nt.links.new(sep_n.outputs["Red"], cmb_n.inputs["Red"])
            nt.links.new(sep_n.outputs["Green"], inv_g.inputs[1])
            nt.links.new(inv_g.outputs["Value"], cmb_n.inputs["Green"])
            nt.links.new(sep_n.outputs["Blue"], cmb_n.inputs["Blue"])
            nt.links.new(cmb_n.outputs["Color"], nmap.inputs["Color"])
            if "Normal" in bsdf.inputs:
                nt.links.new(nmap.outputs["Normal"], bsdf.inputs["Normal"])
            updated += 1
        elif any(k in pl for k in ("mra", "orm", "arm")):
            tex = nt.nodes.get("UEMS_MRA") or nt.nodes.new("ShaderNodeTexImage")
            tex.name = "UEMS_MRA"
            tex.location = (-560, -20)
            tex.image = img
            try:
                img.colorspace_settings.name = "Non-Color"
            except Exception:
                pass
            sep = nt.nodes.get("UEMS_MRA_Sep") or nt.nodes.new("ShaderNodeSeparateColor")
            sep.name = "UEMS_MRA_Sep"
            sep.location = (-220, -20)
            nt.links.new(tex.outputs["Color"], sep.inputs["Color"])
            if "Metallic" in bsdf.inputs:
                nt.links.new(sep.outputs["Red"], bsdf.inputs["Metallic"])
            if "Roughness" in bsdf.inputs:
                nt.links.new(sep.outputs["Green"], bsdf.inputs["Roughness"])
            updated += 1

    if updated:
        return f"已刷新材质 '{mat.name}' 视口预览 ({updated} 张贴图)。"

    for vp in mcfg.vectors:
        if vp.modified and ("basecolor" in vp.name.lower() or "color" in vp.name.lower()):
            if "Base Color" in bsdf.inputs and not bsdf.inputs["Base Color"].is_linked:
                bsdf.inputs["Base Color"].default_value = (
                    min(1.0, vp.value[0]),
                    min(1.0, vp.value[1]),
                    min(1.0, vp.value[2]),
                    1.0,
                )
            break
    return f"已刷新材质 '{mat.name}' 视口预览。"


def read_textures_from_shader_nodes(mat: bpy.types.Material) -> str:
    """Pull already-linked Image Texture nodes from Blender Shader Editor into Material.uems.textures."""
    if mat is None or not mat.use_nodes or mat.node_tree is None:
        return "当前材质没有启用节点树。"

    ensure_core_importable()
    from core.fmodel_parser import infer_texture_import_settings

    nt = mat.node_tree
    bsdf = next((n for n in nt.nodes if n.type == "BSDF_PRINCIPLED"), None)
    found: Dict[str, bpy.types.Image] = {}

    def _trace_image(sock, depth=0) -> Optional[bpy.types.Image]:
        if depth > 6 or not sock or not sock.is_linked:
            return None
        node = sock.links[0].from_node
        if node.type == "TEX_IMAGE" and node.image is not None:
            return node.image
        for inp in node.inputs:
            if inp.is_linked:
                res = _trace_image(inp, depth + 1)
                if res is not None:
                    return res
        return None

    if bsdf is not None:
        bc_img = _trace_image(bsdf.inputs.get("Base Color"))
        if bc_img is not None:
            found["BaseMap"] = bc_img
        nm_img = _trace_image(bsdf.inputs.get("Normal"))
        if nm_img is not None:
            found["NormalMap"] = nm_img
        mr_img = _trace_image(bsdf.inputs.get("Roughness")) or _trace_image(bsdf.inputs.get("Metallic"))
        if mr_img is not None:
            found["MRA Map"] = mr_img

    if not found:
        return "节点树中未发现连接到 Base Color / Normal / Roughness 的图片节点。"

    mcfg = mat.uems
    if mcfg.mode == "reuse_original":
        mcfg.mode = "new_instance"
    mcfg.is_configured = True

    uems_props._SUPPRESS_TEX_CALLBACK = True
    count = 0
    try:
        for pname, img in found.items():
            tp = next((t for t in mcfg.textures if t.param_name.lower() == pname.lower()), None)
            if tp is None and pname == "MRA Map":
                tp = next((t for t in mcfg.textures if "mask" in t.param_name.lower() or "mra" in t.param_name.lower()), None)
            if tp is None:
                tp = mcfg.textures.add()
                tp.param_name = pname
                comp, srgb, lod, tag = infer_texture_import_settings(pname)
                tp.compression_settings = comp
                tp.srgb = srgb
                tp.lod_group = lod
                tp.inherited_source = tag
            tp.source_image = img
            raw_fp = img.filepath_raw or img.filepath
            abs_fp = bpy.path.abspath(raw_fp) if raw_fp else ""
            if abs_fp and os.path.isfile(abs_fp):
                tp.source_file = abs_fp
            count += 1
    finally:
        uems_props._SUPPRESS_TEX_CALLBACK = False
    return f"已从节点树读取 {count} 张贴图到 '{mat.name}'。"


def import_mi_json_to_material(context, mat: bpy.types.Material, mi_json_path: str) -> str:
    """EFF-style single-material FModel MI_*.json importer right inside Material Properties."""
    ensure_core_importable(context.scene)
    from core.fmodel_parser import infer_content_root_from_export_file, parse_material_instance_json
    from .psk_importer import _setup_blender_material_nodes

    mi_abs = bpy.path.abspath(mi_json_path)
    pmi = parse_material_instance_json(mi_abs)
    paths = resolve_effective_paths(context)
    content_root = infer_content_root_from_export_file(mi_abs) or str(paths.get("fmodel_content_dir", ""))

    populate_material_from_parsed_mi(
        mat,
        pmi,
        content_root=content_root,
        original_mi_path=pmi.package_path,
        preserve_existing_overrides=False,
    )
    bound_tex = _setup_blender_material_nodes(mat, pmi, content_root)
    return (
        f"已导入原版材质 '{pmi.name}': {len(pmi.textures)} 贴图槽 / "
        f"{len(pmi.scalars)} 标量 / {len(pmi.vectors)} 颜色 (视口绑定 {bound_tex} 张图)"
    )


def apply_mit_preset_to_material_cfg(
    mcfg,
    preset_key: str,
    mod_id: str = "",
    mat_name: str = "",
    reset_params: bool = False,
) -> str:
    """Apply INHERIT_ORIG or a verified Silver Palace MIT_* template onto Material.uems."""
    ensure_core_importable()
    from core.game_profiles import SILVER_PALACE_MIT_PRESETS

    mcfg.is_configured = True
    if preset_key == "INHERIT_ORIG":
        mcfg.parent_class = "MaterialInstanceConstant"
        if mcfg.original_mi_path:
            mcfg.parent_path = mcfg.original_mi_path
        return "已设为继承当前原版材质 (保留全部未改贴图与参数)"

    preset = SILVER_PALACE_MIT_PRESETS.get(preset_key)
    if not preset:
        return f"未知母材质模板: {preset_key}"

    mcfg.parent_class = preset.get("parent_class", "MaterialInstanceConstant")
    mcfg.parent_path = preset["parent_path"]

    uems_props._SUPPRESS_PARAM_CALLBACK = True
    uems_props._SUPPRESS_TEX_CALLBACK = True
    try:
        if reset_params:
            mcfg.textures.clear()
            mcfg.scalars.clear()
            mcfg.switches.clear()

        existing_tex = {tp.param_name for tp in mcfg.textures}
        for tdef in preset.get("textures", []):
            if tdef["param_name"] not in existing_tex:
                tp = mcfg.textures.add()
                tp.param_name = tdef["param_name"]
                tp.compression_settings = tdef.get("compression_settings", "TC_BC7")
                tp.srgb = bool(tdef.get("srgb", True))
                tp.lod_group = "TEXTUREGROUP_Character"
                tp.inherited_source = "preset"

        existing_sc = {sp.name for sp in mcfg.scalars}
        for sk, sv in preset.get("scalars", {}).items():
            if sk not in existing_sc:
                sp = mcfg.scalars.add()
                sp.name = sk
                sp.default_value = float(sv)
                sp.value = float(sv)
                sp.modified = False
    finally:
        uems_props._SUPPRESS_PARAM_CALLBACK = False
        uems_props._SUPPRESS_TEX_CALLBACK = False

    return f"已应用官方母模板 {preset_key} -> '{mat_name or mcfg.slot_name}'"


def sync_object_from_fmodel_json(context, obj, mesh_json_path: str, skel_json_path: str = "") -> str:
    """Parse FModel SK/Skeleton/MI/Texture JSONs and populate obj.uems AND each slot's Material.uems."""
    ensure_core_importable(context.scene)
    from core.fmodel_parser import (
        infer_content_root_from_export_file,
        parse_material_instance_json,
        parse_skeletal_mesh_json,
        parse_skeleton_json,
        resolve_ue_path_to_fmodel_json,
    )

    mesh_json_path = bpy.path.abspath(mesh_json_path)
    parsed_mesh = parse_skeletal_mesh_json(mesh_json_path)

    cfg = obj.uems
    cfg.is_configured = True
    cfg.fmodel_mesh_json = mesh_json_path
    if parsed_mesh.package_path:
        cfg.target_ue_path = parsed_mesh.package_path
    elif not cfg.target_ue_path:
        from core.fmodel_parser import infer_ue_path_from_export_file
        cfg.target_ue_path = infer_ue_path_from_export_file(mesh_json_path)
    if context.scene.uems.game_id == "SilverPalace":
        from .source_slots import remember_json
        remember_json(obj, parsed_mesh)
    cfg.skeleton_ue_path = parsed_mesh.skeleton_path
    cfg.physics_asset_ue_path = parsed_mesh.physics_asset_path
    cfg.original_postprocess_bp = parsed_mesh.postprocess_bp_path
    cfg.preserve_vertex_colors = parsed_mesh.has_vertex_colors

    paths = resolve_effective_paths(context)
    content_root = infer_content_root_from_export_file(mesh_json_path) or str(paths["fmodel_content_dir"])

    skel_path_abs = bpy.path.abspath(skel_json_path) if skel_json_path else ""
    if not skel_path_abs or not os.path.isfile(skel_path_abs):
        if parsed_mesh.skeleton_path and content_root:
            found = resolve_ue_path_to_fmodel_json(parsed_mesh.skeleton_path, content_root)
            if found:
                skel_path_abs = found
        if not skel_path_abs:
            candidate = os.path.splitext(mesh_json_path)[0] + "_Skeleton.json"
            if os.path.isfile(candidate):
                skel_path_abs = candidate

    bone_count = 0
    if skel_path_abs and os.path.isfile(skel_path_abs):
        cfg.fmodel_skel_json = skel_path_abs
        parsed_skel = parse_skeleton_json(skel_path_abs)
        cfg.reference_bones_json = json.dumps(parsed_skel.bones, ensure_ascii=False)
        bone_count = len(parsed_skel.bones)

    # Populate Material.uems directly on each Blender material slot (guaranteeing unique datablocks!)
    mi_resolved = 0
    seen_mat_ptrs = set()
    for slot in parsed_mesh.material_slots:
        idx = slot.slot_index
        if idx >= len(obj.material_slots):
            continue
        mslot = obj.material_slots[idx]
        if context.scene.uems.game_id == "SilverPalace" and mslot.material:
            current = mslot.material.uems
            if current.mode != "reuse_original" or (
                    current.original_mi_path and current.original_mi_path != slot.material_path):
                # A shortened or edited object is not a positional copy of the source.
                continue
        if mslot.material is None:
            m = bpy.data.materials.new(name=slot.slot_name or f"Slot_{idx}")
            m.use_nodes = True
            mslot.material = m
        elif mslot.material.as_pointer() in seen_mat_ptrs:
            dup = mslot.material.copy()
            dup.name = f"{mslot.material.name.split('__S', 1)[0]}__S{idx:02d}"
            mslot.material = dup
        mat = mslot.material
        seen_mat_ptrs.add(mat.as_pointer())

        mcfg = mat.uems
        mcfg.is_configured = True
        mcfg.slot_name = slot.slot_name
        mcfg.original_mi_path = slot.material_path

        mi_json = resolve_ue_path_to_fmodel_json(slot.material_path, content_root) if content_root else None
        if mi_json:
            try:
                pmi = parse_material_instance_json(mi_json)
                mi_resolved += 1
                populate_material_from_parsed_mi(
                    mat,
                    pmi,
                    content_root=content_root,
                    slot_name=slot.slot_name,
                    original_mi_path=slot.material_path,
                    preserve_existing_overrides=True,
                )
            except Exception:
                pass

    return (
        f"已同步 '{parsed_mesh.name}': {len(parsed_mesh.material_slots)} 材质槽 "
        f"(解析 {mi_resolved} 个原版 MI), {bone_count} 根参考骨骼"
    )


def apply_material_preview_in_blender(obj, slot_cfg) -> str:
    """Backward-compatible wrapper: preview either a Material or legacy UEMS_MaterialSlotConfig."""
    if isinstance(slot_cfg, bpy.types.Material):
        return sync_viewport_preview_for_material(slot_cfg)
    if obj and obj.type == "MESH":
        idx = getattr(slot_cfg, "slot_index", -1)
        if 0 <= idx < len(obj.material_slots) and obj.material_slots[idx].material is not None:
            return sync_viewport_preview_for_material(obj.material_slots[idx].material)
    return "未找到对应材质槽。"


# ==================== EFF-Style Toggle Group Operations (Mesh & Material) ====================

def _toggle_member_key(item):
    tobj = getattr(item, "target_object", None)
    if tobj is not None:
        return ("OBJ", tobj.as_pointer())
    mat = getattr(item, "material", None)
    if mat is not None:
        return ("MAT", mat.as_pointer())
    sidx = int(getattr(item, "slot_index", -1))
    if sidx >= 0:
        return ("IDX", sidx)
    sname = (getattr(item, "slot_name", "") or "").strip()
    return ("NAME", sname)


def resolve_flag_slot_indices(obj, flag, obj_to_slot_indices: Optional[Dict[int, List[int]]] = None) -> List[int]:
    """Resolve matching Blender material slot index(es) on obj (or merged export mesh) for a toggle member/flag."""
    tobj = getattr(flag, "target_object", None)
    if tobj is not None:
        if obj_to_slot_indices is not None:
            found = obj_to_slot_indices.get(tobj.as_pointer())
            if found is not None:
                return list(found)
            # Name fallback if object pointer changed
            for k_obj_name, slots in obj_to_slot_indices.items():
                if isinstance(k_obj_name, str) and k_obj_name == tobj.name:
                    return list(slots)
            return []
        # Single-object fallback when exporting tobj directly
        if obj is not None and obj == tobj:
            return list(range(len(obj.material_slots)))
        return []

    if obj is None or obj.type != "MESH":
        return []
    mat = getattr(flag, "material", None)
    if mat is not None:
        found = [i for i, ms in enumerate(obj.material_slots) if ms.material == mat]
        if found:
            return found
    sidx = int(getattr(flag, "slot_index", -1))
    if sidx >= 0 and obj_to_slot_indices is not None and ("source", sidx) in obj_to_slot_indices:
        return list(obj_to_slot_indices["source", sidx])
    if 0 <= sidx < len(obj.material_slots):
        return [sidx]
    sname = (getattr(flag, "slot_name", "") or "").strip()
    if sname:
        found = [
            i for i, ms in enumerate(obj.material_slots)
            if (ms.material and (ms.material.name == sname or ms.material.uems.slot_name == sname))
            or ms.name == sname
        ]
        if found:
            return found
    return []


def sync_toggle_group_states_to_members(group) -> None:
    """Ensure every state in group.states has slot_flags aligned 1-to-1 with group.members."""
    if not group.members:
        # Backward compatibility: if old group has slot_flags but no members, promote them into members
        if group.states and group.states[0].slot_flags:
            for sf in group.states[0].slot_flags:
                mb = group.members.add()
                mb.target_object = getattr(sf, "target_object", None)
                mb.material = sf.material
                mb.slot_index = sf.slot_index
                mb.slot_name = sf.slot_name
        else:
            return

    for st_idx, st in enumerate(group.states):
        prev_by_key = {}
        for sf in st.slot_flags:
            prev_by_key[_toggle_member_key(sf)] = sf.visible

        st.slot_flags.clear()
        for mb in group.members:
            sf = st.slot_flags.add()
            sf.target_object = getattr(mb, "target_object", None)
            sf.material = mb.material
            sf.slot_index = mb.slot_index
            if sf.target_object is not None:
                sf.slot_name = sf.target_object.name
            elif mb.material is not None:
                sf.slot_name = mb.material.name
            else:
                sf.slot_name = mb.slot_name
            key = _toggle_member_key(mb)
            if key in prev_by_key:
                sf.visible = prev_by_key[key]
            else:
                # Default: state 0 visible, state 1 hidden for instant 2-state toggle UX!
                sf.visible = (st_idx == 0)


def add_member_object_to_group(group, target_obj: bpy.types.Object) -> bool:
    """Add a Mesh object (EFF-style) to group.members if not already present and sync all states."""
    if target_obj is None or target_obj.type != "MESH":
        return False
    if any(getattr(m, "target_object", None) == target_obj for m in group.members):
        return False
    mb = group.members.add()
    mb.target_object = target_obj
    mb.slot_index = -1
    mb.slot_name = target_obj.name
    sync_toggle_group_states_to_members(group)
    return True


def add_selected_meshes_to_group(context, group) -> int:
    """Add all currently selected Mesh objects to group.members."""
    added = 0
    sel = [o for o in getattr(context, "selected_objects", []) if o is not None and o.type == "MESH"]
    act = getattr(context, "active_object", None)
    if act is not None and act.type == "MESH" and act not in sel:
        sel.insert(0, act)
    for o in sel:
        if add_member_object_to_group(group, o):
            added += 1
    return added


def add_member_material_to_group(group, mat: Optional[bpy.types.Material], slot_index: int = -1, slot_name: str = "") -> bool:
    """Add a material to group.members if not already present and sync all states."""
    if mat is not None:
        if any(getattr(m, "target_object", None) is None and m.material == mat for m in group.members):
            return False
        mb = group.members.add()
        mb.material = mat
        mb.slot_index = slot_index
        mb.slot_name = mat.name
    else:
        if any(getattr(m, "target_object", None) is None and m.material is None and m.slot_index == slot_index for m in group.members):
            return False
        mb = group.members.add()
        mb.slot_index = slot_index
        mb.slot_name = slot_name or f"Slot_{slot_index}"
    sync_toggle_group_states_to_members(group)
    return True


def remove_member_from_group(group, member_idx: int) -> None:
    if 0 <= member_idx < len(group.members):
        group.members.remove(member_idx)
        sync_toggle_group_states_to_members(group)


def capture_viewport_visibility_to_state(context, group, state) -> str:
    """EFF-style: capture current Blender viewport visibility of group's mesh members into state."""
    if not group.members:
        add_selected_meshes_to_group(context, group)
    sync_toggle_group_states_to_members(group)
    captured_shown = 0
    captured_hidden = 0
    for sf in state.slot_flags:
        tobj = getattr(sf, "target_object", None)
        if tobj is not None:
            is_vis = (not tobj.hide_get()) and (not tobj.hide_viewport)
            sf.visible = is_vis
            if is_vis:
                captured_shown += 1
            else:
                captured_hidden += 1
    if captured_shown + captured_hidden == 0:
        return "当前切换组中没有网格部件（请先点击「+所选网格」添加网格）。"
    return f"已捕获视口显隐到「{state.name}」: 显示 {captured_shown} / 隐藏 {captured_hidden} 个网格"


def apply_toggle_state_preview(obj, state) -> str:
    """Preview a Toggle State directly in Blender viewport (supports both mesh objects and material slots)."""
    mesh_shown = 0
    mesh_hidden = 0
    mat_flags = []

    for sf in state.slot_flags:
        tobj = getattr(sf, "target_object", None)
        if tobj is not None:
            if "uems_preview_prev_hide" not in tobj:
                tobj["uems_preview_prev_hide"] = int(bool(tobj.hide_get()))
            tobj.hide_viewport = False
            tobj.hide_set(not bool(sf.visible))
            if sf.visible:
                mesh_shown += 1
            else:
                mesh_hidden += 1
        else:
            mat_flags.append(sf)

    parts_msg = []
    if mesh_shown + mesh_hidden > 0:
        parts_msg.append(f"网格显示 {mesh_shown} / 隐藏 {mesh_hidden}")

    if mat_flags and obj is not None and obj.type == "MESH" and obj.data is not None:
        hidden_indices = set()
        shown_indices = set()
        for sf in mat_flags:
            indices = resolve_flag_slot_indices(obj, sf)
            if sf.visible:
                shown_indices.update(indices)
            else:
                hidden_indices.update(indices)
        hidden_indices -= shown_indices

        mesh = obj.data
        if obj.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")

        hidden_polys = 0
        for poly in mesh.polygons:
            is_hidden = poly.material_index in hidden_indices
            poly.hide = is_hidden
            if is_hidden:
                hidden_polys += 1

        for idx, mslot in enumerate(obj.material_slots):
            mat = mslot.material
            if mat is None:
                continue
            c = mat.diffuse_color
            mat.diffuse_color = (c[0], c[1], c[2], 0.05 if idx in hidden_indices else 1.0)

        mesh.update()
        parts_msg.append(f"隐藏 {len(hidden_indices)} 个材质槽 ({hidden_polys} 面)")

    if not parts_msg:
        return "当前状态没有可预览的网格或材质成员。"
    return f"预览状态「{state.name}」: " + "，".join(parts_msg)


def reset_toggle_preview(obj=None) -> str:
    """Restore all meshes hidden by toggle preview + restore polygon hiding on active mesh."""
    restored_objs = 0
    for o in bpy.data.objects:
        if "uems_preview_prev_hide" in o:
            prev_h = bool(o["uems_preview_prev_hide"])
            try:
                o.hide_set(prev_h)
            except Exception:
                pass
            del o["uems_preview_prev_hide"]
            restored_objs += 1

    if obj is not None and obj.type == "MESH" and obj.data is not None:
        mesh = obj.data
        if obj.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        for poly in mesh.polygons:
            poly.hide = False
        for mslot in obj.material_slots:
            if mslot.material is not None:
                c = mslot.material.diffuse_color
                mslot.material.diffuse_color = (c[0], c[1], c[2], 1.0)
        mesh.update()
    if restored_objs > 0:
        return f"已恢复 {restored_objs} 个网格的原始显隐状态。"
    return "已恢复全部显示。"


# ==================== Legacy Helpers (Kept for Compatibility) ====================

def apply_mit_preset_to_slot(slot_cfg, preset_key: str, mod_id: str = "my_custom_mod", reset_params: bool = False) -> str:
    return apply_mit_preset_to_material_cfg(slot_cfg, preset_key, mod_id=mod_id, reset_params=reset_params)


def _prepare_mod_slots(context, obj):
    """For bound meshes, restore missing native slots before an explicit add/borrow operation."""
    if context.scene.uems.game_id != "SilverPalace" or not obj.uems.target_ue_path:
        return [], {}
    ensure_core_importable(context.scene)
    from .source_slots import read_source_slots
    from .exporter import _compact_and_reorder_mesh_materials
    rows = read_source_slots(obj)
    names = [sn for sn, _ in rows]
    mats = list(obj.data.materials)
    if len(mats) >= len(rows) and all(
            mats[i] and mats[i].uems.mode == "reuse_original"
            and mats[i].uems.original_mi_path == path
            and mats[i].uems.slot_name in {sn, path.rsplit("/", 1)[-1]}
            for i, (sn, path) in enumerate(rows)):
        return names, {}
    if obj.mode != "OBJECT" or obj.data.users > 1 or any(ms.link != "DATA" for ms in obj.material_slots):
        raise ValueError("补齐原版材质槽需要物体模式、单用户网格及数据关联的材质。")
    active = obj.active_material_index
    mapping = _compact_and_reorder_mesh_materials(
        obj.data, vanilla_slot_order=names, source_slots=rows, temp_materials=[], reserved=[],
        preserve_unused=True)
    obj.active_material_index = mapping.get(active, 0)
    return names, mapping


def _move_faces(obj, mapping):
    if not mapping:
        return
    if obj.mode == "EDIT":
        bm = bmesh.from_edit_mesh(obj.data)
        for face in bm.faces:
            face.material_index = mapping.get(face.material_index, face.material_index)
        bmesh.update_edit_mesh(obj.data, loop_triangles=False, destructive=False)
    else:
        for poly in obj.data.polygons:
            if poly.material_index in mapping:
                poly.material_index = mapping[poly.material_index]
        obj.data.update()


def add_new_mod_material_slot(context, obj, slot_name: str, preset_key: str = "MIT_CharacterPBR") -> str:
    """Create a brand-new Blender Material slot configured with Material.uems inheriting an MIT_* template."""
    ensure_core_importable(context.scene)
    from core.game_profiles import is_silverpalace_vanilla_slot_name, pick_always_visible_slot_name

    if obj is None or obj.type != "MESH":
        raise ValueError("请先选中一个 Mesh 物体。")

    vanilla_slots, _ = _prepare_mod_slots(context, obj)
    if not vanilla_slots and context.scene.uems.game_id == "SilverPalace":
        vanilla_slots = [ms.material.uems.slot_name for ms in obj.material_slots if ms.material
                         and is_silverpalace_vanilla_slot_name(ms.material.uems.slot_name)]

    clean_name = (slot_name or "Mod_Part").strip().replace(" ", "_")
    mat = bpy.data.materials.new(name=clean_name)
    mat.use_nodes = True
    obj.data.materials.append(mat)
    new_idx = len(obj.material_slots) - 1
    obj.active_material_index = new_idx

    safe_ue_slot = (
        clean_name
        if (not vanilla_slots or is_silverpalace_vanilla_slot_name(clean_name))
        else (pick_always_visible_slot_name(vanilla_slots) or clean_name)
    )

    mcfg = mat.uems
    mcfg.is_configured = True
    mcfg.slot_name = safe_ue_slot
    uems_props._SUPPRESS_MIT_PRESET_CALLBACK = True
    try:
        mcfg.mode = "new_instance"
        mcfg.mit_preset = preset_key if preset_key != "CUSTOM" else "CUSTOM"
    finally:
        uems_props._SUPPRESS_MIT_PRESET_CALLBACK = False

    if preset_key and preset_key != "CUSTOM":
        apply_mit_preset_to_material_cfg(mcfg, preset_key, mod_id=context.scene.uems.mod_id, mat_name=clean_name, reset_params=True)

    slot_note = f", UE槽名={safe_ue_slot}" if safe_ue_slot != clean_name else ""
    return f"已新建材质槽 [{new_idx}] {clean_name} (模板: {preset_key}{slot_note})"


def convert_all_slots_to_new_mi(context, obj, only_non_placeholder: bool = False) -> str:
    """Convert all material slots on obj to new_instance inheriting their original game MI (or MIT template)."""
    ensure_core_importable(context.scene)
    from core.game_profiles import infer_mit_preset_for_slot

    if obj is None or obj.type != "MESH":
        raise ValueError("请先选中一个 Mesh 物体。")

    if context.scene.uems.game_id == "SilverPalace":
        if only_non_placeholder:
            return "原版材质已保留，已有的独立材质无需转换。"
        _prepare_mod_slots(context, obj)
        if obj.mode != "OBJECT":
            raise ValueError("批量转换材质请使用物体模式。")
        used = {p.material_index for p in obj.data.polygons}
        move = {}
        for i in sorted(used):
            mat = obj.material_slots[i].material
            if not mat or mat.uems.mode != "reuse_original":
                continue
            clone_inherit_scene_material(context, obj, mat, copy_overrides=True)
            move[i] = obj.active_material_index
        _move_faces(obj, move)
        return f"已追加 {len(move)} 个独立继承材质，保留全部原版材质引用。"

    converted = 0
    for idx, mslot in enumerate(obj.material_slots):
        mat = mslot.material
        if mat is None:
            continue
        mcfg = mat.uems
        if only_non_placeholder and mcfg.mode == "reuse_original":
            continue
        mcfg.is_configured = True
        mcfg.mode = "new_instance"
        if mcfg.original_mi_path:
            mcfg.mit_preset = "INHERIT_ORIG"
            mcfg.parent_path = mcfg.original_mi_path
            mcfg.parent_class = "MaterialInstanceConstant"
        else:
            preset_key = infer_mit_preset_for_slot(mcfg.slot_name or mat.name, mcfg.parent_path)
            mcfg.mit_preset = preset_key
            apply_mit_preset_to_material_cfg(mcfg, preset_key, mod_id=context.scene.uems.mod_id, mat_name=mat.name, reset_params=False)
        converted += 1

    return f"已将 {converted} 个材质槽切换为新建继承材质"


def collapse_original_slots_to_placeholders(context, obj, slot_indices: Optional[List[int]] = None) -> str:
    """Collapse selected or non-Mod material slots into hidden 1mm triangles inside pelvis."""
    if obj is None or obj.type != "MESH":
        raise ValueError("请先选中一个 Mesh 物体。")
    if obj.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")

    mod_owned_set = {
        i for i, ms in enumerate(obj.material_slots)
        if ms.material is not None and (ms.material.name.startswith("Mod_") or ms.material.uems.mode == "new_instance")
    }
    target_indices = (
        [i for i in range(len(obj.material_slots)) if i not in mod_owned_set]
        if slot_indices is None
        else [i for i in slot_indices if 0 <= i < len(obj.material_slots)]
    )
    if not target_indices:
        return "没有需要缩为占位的原版材质槽。"

    anchor_vg_idx = -1
    for pref in ("pelvis", "Bip001_Pelvis", "Pelvis", "Hips", "root"):
        vg = obj.vertex_groups.get(pref)
        if vg is not None:
            anchor_vg_idx = vg.index
            break
    if anchor_vg_idx == -1 and len(obj.vertex_groups) > 0:
        anchor_vg_idx = 0

    anchor_pos = Vector((0.0, 0.0, 0.85))
    arm_obj = obj.parent if (obj.parent and obj.parent.type == "ARMATURE") else None
    if arm_obj is None:
        for mod in obj.modifiers:
            if mod.type == "ARMATURE" and mod.object and mod.object.type == "ARMATURE":
                arm_obj = mod.object
                break
    if arm_obj is not None:
        for bname in ("pelvis", "Bip001_Pelvis", "Pelvis", "Hips", "root"):
            b = arm_obj.data.bones.get(bname)
            if b is not None:
                anchor_pos = obj.matrix_world.inverted() @ (arm_obj.matrix_world @ b.head_local)
                break

    bm = bmesh.new()
    bm.from_mesh(obj.data)
    target_set = set(target_indices)
    bmesh.ops.delete(bm, geom=[f for f in bm.faces if f.material_index in target_set], context="FACES_ONLY")
    loose_e = [e for e in bm.edges if len(e.link_faces) == 0]
    if loose_e:
        bmesh.ops.delete(bm, geom=loose_e, context="EDGES")
    loose_v = [v for v in bm.verts if len(v.link_faces) == 0]
    if loose_v:
        bmesh.ops.delete(bm, geom=loose_v, context="VERTS")

    deform_layer = bm.verts.layers.deform.verify()
    shape_layers = list(bm.verts.layers.shape.values())
    uv_layers = list(bm.loops.layers.uv.values())
    tri_size = 0.001
    for k, slot_idx in enumerate(sorted(target_indices)):
        base = anchor_pos + Vector((0.0, 0.0, k * 0.0001))
        v0 = bm.verts.new(base)
        v1 = bm.verts.new(base + Vector((tri_size, 0.0, 0.0)))
        v2 = bm.verts.new(base + Vector((0.0, tri_size, 0.0)))
        for pv in (v0, v1, v2):
            for sl in shape_layers:
                pv[sl] = pv.co.copy()
        if anchor_vg_idx >= 0:
            v0[deform_layer][anchor_vg_idx] = 1.0
            v1[deform_layer][anchor_vg_idx] = 1.0
            v2[deform_layer][anchor_vg_idx] = 1.0
        face = bm.faces.new((v0, v1, v2))
        face.material_index = slot_idx
        for loop in face.loops:
            for uvl in uv_layers:
                loop[uvl].uv = (0.0, 0.0)

    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()
    for idx in target_set:
        if idx < len(obj.material_slots) and obj.material_slots[idx].material is not None:
            obj.material_slots[idx].material.uems.mode = "reuse_original"
    return f"已将 {len(target_indices)} 个原版材质槽缩为隐藏占位三角 (1mm)。"


def auto_pair_dual_target_path(obj) -> str:
    """Auto-pair Silver Palace protagonist Body01 <-> State01_Body01 extra_target_ue_paths."""
    if obj is None or obj.type != "MESH":
        raise ValueError("请先选中一个 Mesh 物体。")
    cfg = obj.uems
    primary = (cfg.target_ue_path or "").strip()
    if not primary:
        raise ValueError("当前物体尚未绑定主替换 UE 路径。")

    if "_C_State01_Body01" in primary:
        paired = primary.replace("_C_State01_Body01", "_C_Body01")
    elif "_C_Body01" in primary:
        paired = primary.replace("_C_Body01", "_C_State01_Body01")
    else:
        raise ValueError(f"当前路径不含 '_C_Body01' 或 '_C_State01_Body01': {primary}")

    existing = [x.strip() for x in cfg.extra_target_ue_paths.replace(";", ",").replace("\n", ",").split(",") if x.strip()]
    if paired not in existing:
        existing.append(paired)
    cfg.extra_target_ue_paths = ", ".join(existing)
    return f"已自动配对双形态路径: {paired}"


def list_scene_configured_game_materials() -> List[Tuple[bpy.types.Material, str]]:
    """Return all Blender materials in the scene that carry valid game UE MI paths, paired with owner hint."""
    owners: Dict[int, List[str]] = {}
    for o in bpy.data.objects:
        if o.type != "MESH" or o.data is None:
            continue
        for ms in o.material_slots:
            if ms.material is not None:
                lst = owners.setdefault(ms.material.as_pointer(), [])
                if o.name not in lst:
                    lst.append(o.name)

    results: List[Tuple[bpy.types.Material, str]] = []
    for m in bpy.data.materials:
        if not hasattr(m, "uems"):
            continue
        mc = m.uems
        orig = (mc.original_mi_path or "").strip()
        pp = (mc.parent_path or "").strip()
        if orig.startswith("/Game/") or pp.startswith("/Game/"):
            owner_str = ", ".join(owners.get(m.as_pointer(), [])[:2]) or "场景材质"
            results.append((m, owner_str))
    results.sort(key=lambda pair: (pair[1].lower(), pair[0].name.lower()))
    return results


def clone_inherit_scene_material(
    context,
    target_obj: bpy.types.Object,
    source_mat: bpy.types.Material,
    slot_index: int = -1,
    new_name: str = "",
    copy_overrides: bool = False,
) -> Tuple[bpy.types.Material, str]:
    """Clone ANY configured game material in the scene (same or another character!) as a clean inherited new_instance.

    Preserves the borrowed game MI as parent_path/original_mi_path so untouched textures & parameters
    automatically inherit from the game MI natively at zero pak cost, while letting the user override
    only the textures/params they change.
    """
    if target_obj is None or target_obj.type != "MESH":
        raise ValueError("请先选中一个 Mesh 物体。")
    if source_mat is None:
        raise ValueError("请选择要借用的源材质。")

    src_uems = getattr(source_mat, "uems", None)
    orig_mi = (getattr(src_uems, "original_mi_path", "") or "").strip() if src_uems else ""
    src_parent = (getattr(src_uems, "parent_path", "") or "").strip() if src_uems else ""
    effective_parent = orig_mi if orig_mi.startswith("/Game/") else src_parent
    if not effective_parent.startswith("/Game/"):
        raise ValueError(f"源材质 '{source_mat.name}' 尚未绑定有效的 /Game/... 原版 MI 或父材质路径。")

    _, remap = _prepare_mod_slots(context, target_obj)
    slot_index = remap.get(slot_index, slot_index)
    cloned = source_mat.copy()
    clean_base = re.sub(r"[^A-Za-z0-9_]+", "_", (new_name or f"Mod_{source_mat.name}").strip()).strip("_") or "Mod_Borrowed"
    cloned.name = clean_base

    uems_props._SUPPRESS_MIT_PRESET_CALLBACK = True
    uems_props._SUPPRESS_PARAM_CALLBACK = True
    uems_props._SUPPRESS_TEX_CALLBACK = True
    try:
        mc = cloned.uems
        mc.is_configured = True
        mc.mode = "new_instance"
        mc.original_mi_path = effective_parent
        mc.parent_path = effective_parent
        mc.parent_class = "MaterialInstanceConstant"
        mc.mit_preset = "INHERIT_ORIG"
        mc.target_mi_path = ""
        if not copy_overrides:
            for tp in mc.textures:
                tp.source_file = ""
                tp.source_image = None
                tp.target_ue_path = ""
            for sp in mc.scalars:
                sp.value = sp.default_value
                sp.modified = False
            for vp in mc.vectors:
                vp.value = tuple(vp.default_value)
                vp.modified = False
            for sw in mc.switches:
                sw.modified = False
    finally:
        uems_props._SUPPRESS_MIT_PRESET_CALLBACK = False
        uems_props._SUPPRESS_PARAM_CALLBACK = False
        uems_props._SUPPRESS_TEX_CALLBACK = False

    if context.scene.uems.game_id == "SilverPalace":
        # Replace face usage, never overwrite a source material or a source slot.
        count = len(target_obj.material_slots)
        target_obj.data.materials.append(cloned)
        target_obj.active_material_index = count
        if 0 <= slot_index < count:
            _move_faces(target_obj, {slot_index: count})
    elif 0 <= slot_index < len(target_obj.material_slots):
        target_obj.material_slots[slot_index].material = cloned
        target_obj.active_material_index = slot_index
    else:
        target_obj.data.materials.append(cloned)
        target_obj.active_material_index = len(target_obj.material_slots) - 1

    parent_short = effective_parent.rsplit("/", 1)[-1]
    return cloned, f"已借用并继承 '{parent_short}' -> 新建独立材质 '{cloned.name}'（未改贴图与参数自动继承原版）。"


def separate_selected_faces_to_toggle_group(
    context,
    group_name: str = "",
    part_name: str = "",
    target_group_index: int = -1,
    icon_id: str = "clothes",
    ui_style: str = "card",
) -> str:
    """In Edit Mode, separate selected faces into a new Armature-bound mesh part and register it into a ToggleGroup.

    In Object Mode, directly registers the currently selected mesh objects into a new or existing ToggleGroup.
    """
    act = getattr(context, "active_object", None)
    if act is None or act.type != "MESH":
        raise ValueError("请先选中一个角色 Mesh 物体。")

    created_objs: List[bpy.types.Object] = []
    if act.mode == "EDIT":
        import bmesh

        bm = bmesh.from_edit_mesh(act.data)
        sel_faces = [f for f in bm.faces if f.select]
        if not sel_faces:
            raise ValueError("编辑模式下请先选中要分离的网格面！")
        if len(sel_faces) == len(bm.faces):
            raise ValueError("当前选中了全部面，请只选中要拆出的局部部件面（或在物体模式直接建切换组）。")

        before = set(bpy.data.objects.keys())
        bpy.ops.mesh.separate(type="SELECTED")
        bpy.ops.object.mode_set(mode="OBJECT")
        after = set(bpy.data.objects.keys())
        new_names = sorted(after - before)
        for nm in new_names:
            no = bpy.data.objects.get(nm)
            if no is not None and no.type == "MESH":
                created_objs.append(no)
        if not created_objs:
            raise ValueError("分离网格失败，未产生新部件物体。")

        # Rename & preserve Armature parent/modifier cleanly
        new_obj = created_objs[0]
        clean_part = (part_name or "").strip() or f"{act.name.split('.', 1)[0]}_{group_name or 'Part'}"
        new_obj.name = clean_part
        if act.parent and act.parent.type == "ARMATURE":
            new_obj.parent = act.parent
            new_obj.matrix_parent_inverse = act.matrix_parent_inverse.copy()
            if not any(m.type == "ARMATURE" and m.object == act.parent for m in new_obj.modifiers):
                amod = new_obj.modifiers.new(name="Armature", type="ARMATURE")
                amod.object = act.parent
        # Clear duplicated primary target_ue_path on separated part so primary stays unambiguously the main body!
        if hasattr(new_obj, "uems") and (act.uems.target_ue_path or "").startswith("/Game/"):
            new_obj.uems.is_configured = False
            new_obj.uems.target_ue_path = ""

        # Keep both original mesh & newly separated part selected for immediate export readiness
        bpy.ops.object.select_all(action="DESELECT")
        act.select_set(True)
        for no in created_objs:
            no.select_set(True)
        context.view_layer.objects.active = act
        target_meshes = created_objs
    else:
        target_meshes = [o for o in context.selected_objects if o is not None and o.type == "MESH"]
        if not target_meshes:
            target_meshes = [act]

    s = context.scene.uems
    if 0 <= target_group_index < len(s.toggle_groups):
        g = s.toggle_groups[target_group_index]
        added = 0
        for mo in target_meshes:
            if add_member_object_to_group(g, mo):
                added += 1
        s.active_toggle_group_index = target_group_index
        return f"已分离并加入切换组 '{g.group_name}'（新增 {added} 个部件: {', '.join(o.name for o in target_meshes)}）。"

    g = s.toggle_groups.add()
    idx = len(s.toggle_groups) - 1
    g.group_id = f"group_{idx}"
    g.group_name = (group_name or "").strip() or (target_meshes[0].name if target_meshes else f"切换组 {idx + 1}")
    g.icon_id = icon_id or "clothes"
    if hasattr(g, "ui_style"):
        g.ui_style = ui_style or "card"
    mod_k, hk = pick_next_default_hotkey(context.scene)
    g.modifier = mod_k
    g.hotkey = hk
    g.default_state = 0

    for mo in target_meshes:
        add_member_object_to_group(g, mo)

    st_show = g.states.add()
    st_show.name = "显示"
    st_hide = g.states.add()
    st_hide.name = "隐藏"
    sync_toggle_group_states_to_members(g)
    for sf in st_show.slot_flags:
        sf.visible = True
    for sf in st_hide.slot_flags:
        sf.visible = False

    s.active_toggle_group_index = idx
    return (
        f"已分离并创建切换组 '{g.group_name}'（热键 {format_ue_hotkey(g.modifier, g.hotkey)}，"
        f"部件: {', '.join(o.name for o in target_meshes)}）。"
    )
