"""Validation, UE-safe FBX export, Material.uems & ToggleGroup manifest generation, and headless Cook."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from typing import Dict, List, Optional, Tuple

import bpy

from .fmodel_sync import (
    ensure_core_importable,
    resolve_flag_slot_indices,
    sync_toggle_group_states_to_members,
)
from .preferences import get_bundled_root, get_embedded_python, resolve_effective_paths


def resolve_export_selection(context, fallback_obj=None) -> Tuple[Optional[bpy.types.Object], List[bpy.types.Object]]:
    """Resolve currently selected Mesh objects for single-mesh or EFF-style multi-mesh merge export.

    Returns (config_obj, selected_meshes), where config_obj provides UE target/skeleton/physics paths.
    """
    sel_meshes = [o for o in getattr(context, "selected_objects", []) if o is not None and o.type == "MESH"]
    act = getattr(context, "active_object", None)
    if act is not None and act.type == "MESH":
        if act in sel_meshes:
            sel_meshes.remove(act)
        sel_meshes.insert(0, act)
    if not sel_meshes and fallback_obj is not None and fallback_obj.type == "MESH":
        sel_meshes = [fallback_obj]
    if not sel_meshes:
        return None, []

    # Prefer active object if configured with UE path, else first configured selected mesh, else active/first
    config_obj = None
    for o in sel_meshes:
        if getattr(o, "uems", None) and (o.uems.target_ue_path or "").startswith("/Game/"):
            config_obj = o
            break
    if config_obj is None:
        config_obj = sel_meshes[0]
    return config_obj, sel_meshes


def _compute_mesh_toggle_signature(obj, toggle_groups) -> tuple:
    """Compute canonical toggle-membership signature for obj across all scene toggle_groups."""
    sig = []
    for gi, g in enumerate(toggle_groups):
        sync_toggle_group_states_to_members(g)
        flags_for_obj = []
        for si, st in enumerate(g.states):
            for sf in st.slot_flags:
                if getattr(sf, "target_object", None) == obj:
                    flags_for_obj.append((si, bool(sf.visible)))
                    break
        if flags_for_obj:
            sig.append((gi, tuple(flags_for_obj)))
    return tuple(sig)


def _compact_and_reorder_mesh_materials(
    mesh_data,
    preferred_order_ptrs: Optional[List[int]] = None,
    cloned_mat_ptrs: Optional[set] = None,
    vanilla_slot_order: Optional[List[str]] = None,
    source_slots=None,
    temp_materials=None,
    reserved=None,
    preserve_unused=False,
) -> dict:
    """Strip 0-face material slots and reorder slots preserving exact vanilla slot indices 0..V-1.

    Order guarantee (prevents Silver Palace CharShow UI / MIEffect / PawnPartMaterialVisibilityGroupConfig bugs):
      1. One primary reuse_original material per vanilla slot_name at exact index 0..V-1
         (prefers non-cloned original; falls back to cloned original if the vanilla slot is toggleable).
      2. Remaining non-cloned reuse_original materials.
      3. Mod-owned new_instance / override_instance materials (strictly at indices >= V so game UI never hides Mod Body!).
      4. Extra toggle-cloned reuse_original materials (strictly after).

    Returns {old_slot_index: new_slot_index} mapping for all used slots.
    """
    old_indices = [p.material_index for p in mesh_data.polygons]
    old_mats = list(mesh_data.materials)
    used_old = list(range(len(old_mats))) if preserve_unused else sorted(set(old_indices))
    pref_rank = {ptr: i for i, ptr in enumerate(preferred_order_ptrs or [])}
    cloned_set = cloned_mat_ptrs or set()

    def _mat_slot_name(mat) -> str:
        if mat is None:
            return ""
        mc = getattr(mat, "uems", None)
        sn = (getattr(mc, "slot_name", "") or "").strip() if mc else ""
        if sn:
            return sn
        return mat.name.split("__TG", 1)[0].split("__", 1)[0].split(".", 1)[0]

    # Step 1: Claim one exact primary slot per vanilla slot name in exact vanilla order 0..V-1
    vanilla_claimed: List[int] = []
    claimed_set: set = set()
    if vanilla_slot_order:
        for slot_index, vsn in enumerate(vanilla_slot_order):
            best_i = None
            best_rank = None
            for old_i in used_old:
                if old_i in claimed_set:
                    continue
                mat = old_mats[old_i] if 0 <= old_i < len(old_mats) else None
                if mat is None:
                    continue
                mode = getattr(getattr(mat, "uems", None), "mode", "reuse_original")
                if mode != "reuse_original":
                    continue
                if source_slots:
                    expected = source_slots[slot_index][1]
                    if mat.uems.original_mi_path.strip() != expected:
                        continue
                    # PSK names may be MI object names. Ambiguous pairs require exact names.
                    if _mat_slot_name(mat) != vsn and not (
                        _mat_slot_name(mat) == expected.rsplit("/", 1)[-1]
                        and sum(path == expected for _, path in source_slots) == 1
                    ):
                        continue
                elif _mat_slot_name(mat) != vsn:
                    continue
                is_clone = mat.as_pointer() in cloned_set
                rank = (1 if is_clone else 0, pref_rank.get(mat.as_pointer(), 5000 + old_i), old_i)
                if best_rank is None or rank < best_rank:
                    best_rank = rank
                    best_i = old_i
            if best_i is None and source_slots:
                # An empty slot is metadata only. No extra vertices, faces or draw sections.
                mat = bpy.data.materials.new(f"UEMS_Reserved_{slot_index}")
                temp_materials.append(mat)
                mat.uems.mode = "reuse_original"
                mat.uems.slot_name = vsn
                mat.uems.original_mi_path = source_slots[slot_index][1]
                mat.uems.is_configured = True
                best_i = len(old_mats)
                old_mats.append(mat)
                reserved.append(slot_index)
            if best_i is not None:
                vanilla_claimed.append(best_i)
                claimed_set.add(best_i)

    # Step 2: Sort all remaining used slots cleanly:
    #   tier 0 = non-cloned reuse_original, tier 1 = new_instance (Mod Body/Nails), tier 2 = extra toggle clones
    def _rem_sort_key(old_i: int):
        mat = old_mats[old_i] if 0 <= old_i < len(old_mats) else None
        if mat is None:
            return (3, 9999, old_i)
        ptr = mat.as_pointer()
        mode = getattr(getattr(mat, "uems", None), "mode", "reuse_original")
        is_clone = ptr in cloned_set
        if mode == "reuse_original" and not is_clone:
            return (0, pref_rank.get(ptr, 5000 + old_i), old_i)
        if mode != "reuse_original":
            return (1, pref_rank.get(ptr, 5000 + old_i), old_i)
        return (2, pref_rank.get(ptr, 5000 + old_i), old_i)

    remaining = sorted((i for i in used_old if i not in claimed_set), key=_rem_sort_key)
    if preserve_unused:
        remaining.sort()
    ordered_old = vanilla_claimed + remaining
    remap = {old_i: new_i for new_i, old_i in enumerate(ordered_old)}

    mesh_data.materials.clear()
    for old_i in ordered_old:
        mesh_data.materials.append(old_mats[old_i] if 0 <= old_i < len(old_mats) else None)
    for p, oi in zip(mesh_data.polygons, old_indices):
        p.material_index = remap.get(oi, 0)
    mesh_data.update()
    return remap


def _build_temp_merged_export_mesh(
    context,
    config_obj: bpy.types.Object,
    source_meshes: List[bpy.types.Object],
    include_toggles: bool,
    toggle_groups,
) -> Tuple[bpy.types.Object, dict, List[bpy.types.Material]]:
    """Non-destructively build a temporary merged Mesh from 1+ source meshes with compacted/reordered materials.

    When include_toggles=True and multiple meshes share the same Blender Material while belonging to
    different toggle states, automatically clones per-signature temporary materials (inheriting Material.uems)
    so UE assigns independent SkeletalMesh sections without duplicating reused game MI assets.

    Returns (merged_obj, obj_to_slot_indices, temp_cloned_materials).
    """
    scene = context.scene
    prev_active = context.view_layer.objects.active
    prev_selected = list(context.selected_objects)
    prev_mode = prev_active.mode if (prev_active and hasattr(prev_active, "mode")) else "OBJECT"
    # Canonical UV channel names (UV0 + EXTRAUV0 etc.) & Color Attribute from config_obj (fallback to first mesh that has them)
    canon_uv_names: List[str] = []
    canon_col_name = None
    canon_col_domain = "CORNER"
    canon_col_type = "BYTE_COLOR"
    game_id = getattr(getattr(scene, "uems", None), "game_id", "SilverPalace")
    source_slots = []
    if game_id == "SilverPalace":
        ensure_core_importable(scene)
        from .source_slots import read_source_slots
        source_slots = read_source_slots(config_obj)
    canon_default_rgba = [0.5, 0.5, 0.5, 0.5] if game_id == "SilverPalace" else [1.0, 1.0, 1.0, 1.0]
    for o in [config_obj] + [m for m in source_meshes if m != config_obj]:
        if len(o.data.uv_layers) > len(canon_uv_names):
            canon_uv_names = [u.name for u in o.data.uv_layers]
        if canon_col_name is None and len(o.data.color_attributes) > 0:
            ca = o.data.color_attributes[0]
            canon_col_name = ca.name
            canon_col_domain = ca.domain
            canon_col_type = ca.data_type
            # Sample average color so padded sub-meshes match anime outline alpha (~0.5, never A=255!)
            if len(ca.data) > 0:
                step = max(1, len(ca.data) // 512)
                samples = [ca.data[i].color for i in range(0, len(ca.data), step)]
                n_s = float(len(samples))
                avg = [sum(c[ch] for c in samples) / n_s for ch in range(4)]
                if game_id == "SilverPalace" and avg[3] > 0.85:
                    avg[3] = 0.5
                canon_default_rgba = avg
    canon_uv0 = canon_uv_names[0] if canon_uv_names else None

    # Preferred material order comes from config_obj's existing material slots
    preferred_order_ptrs = [
        ms.material.as_pointer() for ms in config_obj.material_slots if ms.material is not None
    ]

    # Map (orig_mat_ptr, toggle_sig) -> effective Blender material (original for first sig, cloned for extra sigs)
    mat_by_key = {}
    first_sig_for_mat = {}
    config_sig = None
    temp_cloned_mats: List[bpy.types.Material] = []
    cloned_mat_ptrs = set()
    clone_counter = {}

    # Track which effective materials each source object uses (only slots with >0 faces!)
    src_obj_used_mats = {}
    temp_copies: List[bpy.types.Object] = []
    temp_copy_meshes: List[bpy.types.Mesh] = []
    base_mtx = config_obj.matrix_world.copy()
    base_mtx_inv = base_mtx.inverted()

    try:
        if prev_active and prev_mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        for src in source_meshes:
            if src is None or src.type != "MESH" or src.data is None or len(src.data.polygons) == 0:
                continue

            sig = _compute_mesh_toggle_signature(src, toggle_groups) if include_toggles else ()
            if src == config_obj:
                config_sig = sig

            cp_data = src.data.copy()
            cp = src.copy()
            cp.data = cp_data
            cp.name = f"__uems_merge_tmp_{src.name}"
            cp.hide_viewport = False
            scene.collection.objects.link(cp)
            cp.hide_set(False)

            # Bake relative world transform difference into mesh data so join() aligns perfectly
            rel_mtx = base_mtx_inv @ src.matrix_world
            if any(abs(rel_mtx[r][c] - (1.0 if r == c else 0.0)) > 1e-5 for r in range(4) for c in range(4)):
                cp_data.transform(rel_mtx)
            cp.matrix_world = base_mtx

            # Normalize UV0 + secondary UV layers (e.g. EXTRAUV0) so join() aligns all UV channels cleanly!
            if canon_uv_names and len(cp_data.uv_layers) > 0:
                for u_idx, target_uv_name in enumerate(canon_uv_names):
                    if u_idx < len(cp_data.uv_layers):
                        if cp_data.uv_layers[u_idx].name != target_uv_name:
                            cp_data.uv_layers[u_idx].name = target_uv_name
                    else:
                        new_uv = cp_data.uv_layers.new(name=target_uv_name)
                        # Copy UV0 coordinates into padded secondary UV so shader UV1 sampling never collapses to (0,0)
                        src_uv0 = cp_data.uv_layers[0]
                        n_loops = len(src_uv0.data)
                        if n_loops > 0:
                            uv_buf = [0.0] * (n_loops * 2)
                            src_uv0.data.foreach_get("uv", uv_buf)
                            new_uv.data.foreach_set("uv", uv_buf)

            # Normalize Color Attribute so join() never leaves black (0,0,0,0) or blown-out A=1.0 vertex colors
            if canon_col_name:
                if len(cp_data.color_attributes) == 0:
                    ca = cp_data.color_attributes.new(name=canon_col_name, type=canon_col_type, domain=canon_col_domain)
                    n_items = len(ca.data)
                    ca.data.foreach_set("color", canon_default_rgba * n_items)
                elif cp_data.color_attributes[0].name != canon_col_name:
                    cp_data.color_attributes[0].name = canon_col_name

            # Unhide all polygons on temporary export copy
            for p in cp_data.polygons:
                p.hide = False

            # Strip 0-face slots on this copy and disambiguate shared materials across different toggle signatures
            old_poly_mats = [p.material_index for p in cp_data.polygons]
            used_slot_indices = sorted(set(old_poly_mats))
            old_slot_mats = list(cp_data.materials)

            new_slot_mats = []
            slot_remap = {}
            used_eff_mats_for_src = []
            for oi in used_slot_indices:
                orig_m = old_slot_mats[oi] if 0 <= oi < len(old_slot_mats) else None
                if orig_m is None:
                    eff_m = None
                else:
                    mptr = orig_m.as_pointer()
                    key = (mptr, sig)
                    if key in mat_by_key:
                        eff_m = mat_by_key[key]
                    elif mptr not in first_sig_for_mat:
                        first_sig_for_mat[mptr] = sig
                        mat_by_key[key] = orig_m
                        eff_m = orig_m
                    else:
                        # Same Blender material used by a mesh with a DIFFERENT toggle visibility signature!
                        # Clone temporary material keeping identical Material.uems so UE gives it its own section.
                        idx_k = clone_counter.get(mptr, 0) + 1
                        clone_counter[mptr] = idx_k
                        if source_slots and orig_m.uems.mode == "reuse_original":
                            # Extra visibility sections need only a distinct FBX name and the same MI reference.
                            cloned = bpy.data.materials.new("UEMS_Section")
                            cloned.uems.is_configured = True
                            cloned.uems.mode = "reuse_original"
                            cloned.uems.original_mi_path = orig_m.uems.original_mi_path
                        else:
                            cloned = orig_m.copy()
                        clean_tag = re.sub(r"[^A-Za-z0-9_]+", "_", src.name).strip("_")[:18] or f"P{idx_k}"
                        cloned.name = f"{orig_m.name}__TG{idx_k}_{clean_tag}"
                        # Keep original UE MaterialSlotName (do NOT append __TG{k}: Silver Palace's
                        # PawnPartMaterialVisibilityGroupConfig hides any slot_name outside its whitelist).
                        if hasattr(cloned, "uems"):
                            orig_sn = (getattr(orig_m.uems, "slot_name", "") or "").strip() if hasattr(orig_m, "uems") else ""
                            cloned.uems.slot_name = orig_sn or orig_m.name.split("__S", 1)[0].split(".", 1)[0]
                        temp_cloned_mats.append(cloned)
                        cloned_mat_ptrs.add(cloned.as_pointer())
                        mat_by_key[key] = cloned
                        eff_m = cloned
                slot_remap[oi] = len(new_slot_mats)
                new_slot_mats.append(eff_m)
                if eff_m is not None:
                    used_eff_mats_for_src.append(eff_m)

            cp_data.materials.clear()
            for m in new_slot_mats:
                cp_data.materials.append(m)
            for p, oi in zip(cp_data.polygons, old_poly_mats):
                p.material_index = slot_remap[oi]
            cp_data.update()

            src_obj_used_mats[src] = used_eff_mats_for_src
            temp_copies.append(cp)
            temp_copy_meshes.append(cp_data)

        if not temp_copies:
            raise ValueError("所选网格为空（没有任何多边形面可导出）。")

        # Join all temporary copies into temp_copies[0] (non-destructive!)
        merged = temp_copies[0]
        if len(temp_copies) > 1:
            bpy.ops.object.select_all(action="DESELECT")
            for cp in temp_copies:
                cp.select_set(True)
            context.view_layer.objects.active = merged
            bpy.ops.object.join()
            temp_copies = [merged]
            # Immediately free orphaned source copy mesh datablocks so cloned materials drop refcount cleanly
            for md in temp_copy_meshes[1:]:
                if md and md.users == 0:
                    bpy.data.meshes.remove(md)

        reserved = []
        if source_slots:
            vanilla_slot_order = [sn for sn, _ in source_slots]
        else:
            ensure_core_importable(scene)
            vanilla_slot_order, _ = _collect_vanilla_slot_info(config_obj, config_obj)

        _compact_and_reorder_mesh_materials(
            merged.data,
            preferred_order_ptrs=preferred_order_ptrs,
            cloned_mat_ptrs=cloned_mat_ptrs,
            vanilla_slot_order=vanilla_slot_order,
            source_slots=source_slots,
            temp_materials=temp_cloned_mats,
            reserved=reserved,
        )
        if source_slots:
            merged["_uems_export_layout"] = json.dumps([source_slots, reserved])

        # Ensure merged object carries config_obj's uems metadata & shared Armature binding
        arm = find_armature_for_mesh(config_obj)
        if arm is None:
            for o in source_meshes:
                arm = find_armature_for_mesh(o)
                if arm is not None:
                    break
        if arm is not None:
            merged.parent = arm
            merged.matrix_parent_inverse = config_obj.matrix_parent_inverse.copy()
            has_arm_mod = any(m.type == "ARMATURE" and m.object == arm for m in merged.modifiers)
            if not has_arm_mod:
                amod = merged.modifiers.new(name="Armature", type="ARMATURE")
                amod.object = arm

        # Build exact {src_obj_ptr / src_obj_name: [merged_slot_indices]} lookup for EFF mesh-visibility toggles
        mat_ptr_to_slot = {}
        for si, ms in enumerate(merged.material_slots):
            if ms.material is not None:
                mat_ptr_to_slot[ms.material.as_pointer()] = si

        obj_to_slot_indices = {}
        for src, eff_mats in src_obj_used_mats.items():
            slots = sorted({mat_ptr_to_slot[m.as_pointer()] for m in eff_mats if m.as_pointer() in mat_ptr_to_slot})
            obj_to_slot_indices[src.as_pointer()] = slots
            obj_to_slot_indices[src.name] = slots

        if source_slots:
            for i, slot in enumerate(config_obj.material_slots):
                mat = slot.material
                actual = mat_by_key.get((mat.as_pointer(), config_sig)) if mat else None
                index = mat_ptr_to_slot.get(actual.as_pointer()) if actual else None
                obj_to_slot_indices["source", i] = [] if index is None else [index]
        return merged, obj_to_slot_indices, temp_cloned_mats
    except Exception:
        for cp in temp_copies:
            if cp and cp.name in bpy.data.objects:
                md = cp.data
                bpy.data.objects.remove(cp, do_unlink=True)
                if md and md.users == 0:
                    bpy.data.meshes.remove(md)
        for cm in temp_cloned_mats:
            if cm and cm.users == 0:
                bpy.data.materials.remove(cm)
        raise
    finally:
        bpy.ops.object.select_all(action="DESELECT")
        for o in prev_selected:
            if o and o.name in bpy.data.objects and not o.hide_get() and not o.hide_viewport:
                o.select_set(True)
        if prev_active and prev_active.name in bpy.data.objects:
            context.view_layer.objects.active = prev_active


def find_armature_for_mesh(mesh_obj) -> Optional[bpy.types.Object]:
    if mesh_obj is None:
        return None
    if mesh_obj.parent and mesh_obj.parent.type == "ARMATURE":
        return mesh_obj.parent
    for mod in mesh_obj.modifiers:
        if mod.type == "ARMATURE" and mod.object and mod.object.type == "ARMATURE":
            return mod.object
    return None


def _slugify_ascii(text: str, fallback: str = "custom_mod") -> str:
    clean = re.sub(r"[^A-Za-z0-9_]+", "_", (text or "").strip()).strip("_").lower()
    if not clean or clean[0].isdigit():
        clean = (f"mod_{clean}" if clean else fallback)
    return clean[:48]


def _resolve_material_parent(mcfg) -> Tuple[str, str, bool]:
    """Return (parent_path, parent_class, is_inheriting_original_mi)."""
    ensure_core_importable()
    from core.game_profiles import SILVER_PALACE_MIT_PRESETS

    preset = getattr(mcfg, "mit_preset", "CUSTOM")
    orig_mi = (getattr(mcfg, "original_mi_path", "") or "").strip()
    if preset == "INHERIT_ORIG" and orig_mi.startswith("/Game/"):
        return orig_mi, "MaterialInstanceConstant", True
    if preset in SILVER_PALACE_MIT_PRESETS:
        pdef = SILVER_PALACE_MIT_PRESETS[preset]
        return pdef["parent_path"], pdef.get("parent_class", "MaterialInstanceConstant"), False
    pp = (getattr(mcfg, "parent_path", "") or "").strip()
    if not pp and orig_mi.startswith("/Game/"):
        return orig_mi, "MaterialInstanceConstant", True
    pcls = getattr(mcfg, "parent_class", "MaterialInstanceConstant") or "MaterialInstanceConstant"
    return pp, pcls, bool(orig_mi and pp == orig_mi)


def _get_effective_slot_cfg(mesh_obj, slot_idx: int):
    """Read Material.uems first; fall back to legacy obj.uems.materials[slot_idx] if unconfigured."""
    bl_mat = mesh_obj.material_slots[slot_idx].material if slot_idx < len(mesh_obj.material_slots) else None
    if bl_mat is not None and hasattr(bl_mat, "uems"):
        mc = bl_mat.uems
        if (
            mc.is_configured
            or mc.mode != "reuse_original"
            or mc.original_mi_path
            or len(mc.textures) > 0
            or len(mc.scalars) > 0
            or len(mc.vectors) > 0
        ):
            return mc, bl_mat
    if slot_idx < len(mesh_obj.uems.materials):
        return mesh_obj.uems.materials[slot_idx], bl_mat
    if bl_mat is not None and hasattr(bl_mat, "uems"):
        return bl_mat.uems, bl_mat
    return None, bl_mat


def _infer_expected_silverpalace_pabp(target_ue_path: str) -> str:
    """Return expected Silver Palace SP_PABP_* asset name for well-known character paths, or '' if unknown."""
    tl = (target_ue_path or "").lower()
    if "ashleyassistant" in tl:
        return "SP_PABP_AshleyAssistant_C"
    if "ashleynpc" in tl:
        return "SP_PABP_AshleyNPC"
    if "ashleyboss" in tl:
        return "SP_PABP_AshleyBoss"
    if "ashleyworld" in tl:
        return "SP_PABP_AshleyWorld_C"
    if "ashleydefault" in tl:
        return "SP_PABP_Ashley"
    if "munin" in tl:
        return "SP_PABP_Munin"
    return ""


def validate_mesh_for_ue(
    obj,
    extra_meshes: Optional[List[bpy.types.Object]] = None,
    context=None,
) -> Tuple[List[str], List[str]]:
    """Deep pre-export audit: skeleton names/scale/height, bone weights, UVs, outline vertex colors, materials, toggles & UE paths.

    Supports both a single mesh and a multi-mesh merged selection (obj=config_obj, extra_meshes=selected_meshes).
    """
    errors: List[str] = []
    warnings: List[str] = []

    if obj is None or obj.type != "MESH":
        return ["请先选中一个 Mesh 物体。"], warnings

    all_meshes = list(extra_meshes) if extra_meshes else [obj]
    if obj not in all_meshes:
        all_meshes.insert(0, obj)

    scene = context.scene if context is not None else bpy.context.scene
    scene_uems = getattr(scene, "uems", None)
    game_id = getattr(scene_uems, "game_id", "SilverPalace")

    cfg = obj.uems
    if not cfg.target_ue_path.startswith("/Game/"):
        errors.append(f"替换目标 UE 路径必须以 '/Game/' 开头: '{cfg.target_ue_path}'")
    for ex_raw in (cfg.extra_target_ue_paths or "").replace(";", ",").replace("\n", ",").split(","):
        ex = ex_raw.strip()
        if ex and not ex.startswith("/Game/"):
            errors.append(f"额外同步路径必须以 '/Game/' 开头: '{ex}'")
    if not cfg.skeleton_ue_path.startswith("/Game/"):
        if cfg.target_ue_path.startswith("/Game/"):
            warnings.append(f"原版骨架路径未填写，导出时将自动推导为 '{cfg.target_ue_path}_Skeleton'。")
        else:
            errors.append(f"原版骨架 UE 路径必须以 '/Game/' 开头: '{cfg.skeleton_ue_path}'")

    # 1. Material integrity checks (including catching empty reuse_original -> blank white mesh bug!)
    checked_mats = set()
    for m_obj in all_meshes:
        used_idx = {p.material_index for p in m_obj.data.polygons} if m_obj.data else set()
        if m_obj.data and len(m_obj.data.polygons) > 0 and len(m_obj.material_slots) == 0:
            errors.append(f"网格 '{m_obj.name}' 没有任何材质槽，进游戏会丢失材质！")
            continue
        for slot_idx in range(len(m_obj.material_slots)):
            if used_idx and slot_idx not in used_idx:
                continue
            mslot, bl_mat = _get_effective_slot_cfg(m_obj, slot_idx)
            if bl_mat is None and mslot is None:
                errors.append(f"网格 '{m_obj.name}' 材质槽 [{slot_idx}] 为空材质（但存在面使用该槽），请指定材质！")
                continue
            if mslot is None:
                continue
            if bl_mat is not None:
                if bl_mat.as_pointer() in checked_mats:
                    continue
                checked_mats.add(bl_mat.as_pointer())
            mname = bl_mat.name if bl_mat else getattr(mslot, "slot_name", f"Slot_{slot_idx}")
            if mslot.mode == "reuse_original":
                orig_mi = (getattr(mslot, "original_mi_path", "") or "").strip()
                if not orig_mi.startswith("/Game/"):
                    errors.append(
                        f"材质 '{mname}' 模式为「复用游戏原版」但未绑定原版 MI 路径！"
                        f"进游戏必白模/丢材质（请改为「新建继承材质」选模板，或点「从场景借材质 / 导入 MI JSON」）。"
                    )
            if mslot.mode == "override_instance" and game_id == "SilverPalace":
                errors.append(f"白银之城禁止覆盖游戏材质 [{slot_idx}] {mname}，请选择新建继承材质。")
            elif mslot.mode == "override_instance":
                warnings.append(f"材质槽 [{slot_idx}] '{mname}' 使用覆盖原版模式，推荐改用「新建继承材质」。")
            if mslot.mode in ("new_instance", "override_instance"):
                pp, _, _ = _resolve_material_parent(mslot)
                if not pp.startswith("/Game/"):
                    errors.append(f"材质槽 [{slot_idx}] '{mname}' 缺少有效的父材质 (请选择官方模板、从场景借材质或导入原版 MI JSON)。")
                for tp in mslot.textures:
                    if tp.source_file:
                        abs_fp = bpy.path.abspath(tp.source_file)
                        if not os.path.isfile(abs_fp) and getattr(tp, "source_image", None) is None:
                            errors.append(f"材质 '{mname}' 的贴图 '{tp.param_name}' 文件不存在: {abs_fp}")

    # 2. Skeleton, Scale, Rotation, Physical Height & Pose Checks
    arm = find_armature_for_mesh(obj)
    if arm is None:
        for m_obj in all_meshes:
            arm = find_armature_for_mesh(m_obj)
            if arm is not None:
                break
    actual_bones: set = set()
    if arm is None:
        errors.append(f"网格 '{obj.name}' 未绑定骨架 (缺少父级或 Armature 修改器)。")
    else:
        for m_obj in all_meshes:
            m_arm = find_armature_for_mesh(m_obj)
            if m_arm is None:
                warnings.append(f"网格 '{m_obj.name}' 未绑定骨架（合并时会自动挂到 '{arm.name}'，建议先点「一键体检修复」）。")
            elif m_arm != arm:
                warnings.append(f"多选网格 '{m_obj.name}' 绑定了不同骨架 '{m_arm.name}'（合并时将统一使用 '{arm.name}'）。")

        # Armature object scale / rotation check (prevents giant/deformed characters!)
        asx, asy, asz = arm.scale.x, arm.scale.y, arm.scale.z
        if max(abs(asx - 1.0), abs(asy - 1.0), abs(asz - 1.0)) > 1e-3:
            errors.append(
                f"骨架 '{arm.name}' 存在未应用缩放 ({asx:.3f}, {asy:.3f}, {asz:.3f})！"
                f"导出 UE 后人物可能缩放异常/变形，请点击「一键修复权重与变换」。"
            )
        arx, ary, arz = arm.rotation_euler.x, arm.rotation_euler.y, arm.rotation_euler.z
        if max(abs(arx), abs(ary), abs(arz)) > 1e-3:
            warnings.append(f"骨架 '{arm.name}' 存在未应用旋转 ({arx:.2f}, {ary:.2f}, {arz:.2f})，建议归零/应用变换。")

        # Pose mode residual check
        if arm.pose:
            posed_bones = []
            for pb in arm.pose.bones:
                if (
                    pb.location.length > 1e-3
                    or abs(pb.scale.x - 1.0) > 1e-3
                    or abs(pb.scale.y - 1.0) > 1e-3
                    or abs(pb.scale.z - 1.0) > 1e-3
                    or (pb.rotation_mode == "QUATERNION" and abs(pb.rotation_quaternion.angle) > 1e-3)
                    or (pb.rotation_mode != "QUATERNION" and max(abs(pb.rotation_euler.x), abs(pb.rotation_euler.y), abs(pb.rotation_euler.z)) > 1e-3)
                ):
                    posed_bones.append(pb.name)
            if posed_bones:
                warnings.append(
                    f"骨架 '{arm.name}' 在 Pose 模式下有 {len(posed_bones)} 根骨骼带残留变换 (示例: {posed_bones[:4]})，建议先重置姿势。"
                )

        # Physical skeleton height check (detects 100x cm/m unit mismatch!)
        if len(arm.data.bones) > 0:
            unit_scale = scene.unit_settings.scale_length if scene.unit_settings.system != "NONE" else 1.0
            zs = [b.head_local.z for b in arm.data.bones] + [b.tail_local.z for b in arm.data.bones]
            skel_h_m = (max(zs) - min(zs)) * float(unit_scale)
            if skel_h_m > 5.0:
                errors.append(
                    f"骨架 '{arm.name}' 物理高度异常偏大 (Z≈{skel_h_m:.1f}m，疑似厘米未转米 100x)！请先点「规范化当前所选模型」。"
                )
            elif skel_h_m < 0.15:
                errors.append(
                    f"骨架 '{arm.name}' 物理高度异常偏小 (Z≈{skel_h_m:.3f}m，疑似缩小了 100 倍)！请检查模型缩放单位。"
                )

        actual_bones = {b.name for b in arm.data.bones}
        try:
            ref_bones = json.loads(cfg.reference_bones_json or "[]")
        except Exception:
            ref_bones = []
        if ref_bones:
            ref_names = {b["Name"] for b in ref_bones if "Name" in b}
            missing = sorted(ref_names - actual_bones)
            extra = sorted(actual_bones - ref_names)
            if missing:
                warnings.append(f"缺少 {len(missing)} 根参考骨骼 (示例: {missing[:5]})。")
            if extra:
                warnings.append(f"包含 {len(extra)} 根额外自定义骨骼 (示例: {extra[:5]})。")
            root_ref = [b["Name"] for b in ref_bones if b.get("ParentIndex") == -1]
            for rname in root_ref:
                if rname not in actual_bones:
                    errors.append(f"缺少原版根骨骼 '{rname}'！")

    # 3. Per-mesh Transform, UV, Deep Weight (invalid groups / >8 bones / unweighted), and Outline Vertex Color Checks
    uv_counts = set()
    for m_obj in all_meshes:
        mesh_data = m_obj.data
        msx, msy, msz = m_obj.scale.x, m_obj.scale.y, m_obj.scale.z
        if max(abs(msx - 1.0), abs(msy - 1.0), abs(msz - 1.0)) > 1e-3:
            warnings.append(
                f"网格 '{m_obj.name}' 存在未应用缩放 ({msx:.3f}, {msy:.3f}, {msz:.3f})，建议应用缩放以防法线/物理偏移。"
            )
        uv_counts.add(len(mesh_data.uv_layers))
        if len(mesh_data.uv_layers) == 0:
            errors.append(f"网格 '{m_obj.name}' 没有任何 UV 通道。")

        # Deep weight audit
        if arm is not None and len(mesh_data.vertices) > 0:
            vg_valid = {vg.index: (vg.name in actual_bones) for vg in m_obj.vertex_groups}
            vg_names = {vg.index: vg.name for vg in m_obj.vertex_groups}
            unw = 0
            over8 = 0
            only_invalid_verts = 0
            invalid_group_names = set()
            for v in mesh_data.vertices:
                valid_cnt = 0
                invalid_cnt = 0
                for g in v.groups:
                    if g.weight > 1e-5:
                        if vg_valid.get(g.group, False):
                            valid_cnt += 1
                        else:
                            invalid_cnt += 1
                            gn = vg_names.get(g.group)
                            if gn:
                                invalid_group_names.add(gn)
                if valid_cnt == 0 and invalid_cnt == 0:
                    unw += 1
                elif valid_cnt == 0 and invalid_cnt > 0:
                    only_invalid_verts += 1
                if valid_cnt > 8:
                    over8 += 1

            if only_invalid_verts > 0:
                sample_bad = sorted(invalid_group_names)[:5]
                errors.append(
                    f"网格 '{m_obj.name}' 有 {only_invalid_verts} 个顶点仅绑定在骨架中不存在的顶点组 ({sample_bad})，"
                    f"进游戏必拉伸/T-Pose！请改名或点「一键修复权重与变换」。"
                )
            elif invalid_group_names:
                sample_bad = sorted(invalid_group_names)[:5]
                warnings.append(
                    f"网格 '{m_obj.name}' 包含 {len(invalid_group_names)} 个骨架外无效顶点组 ({sample_bad})，建议清理。"
                )
            if unw > 0:
                warnings.append(f"网格 '{m_obj.name}' 有 {unw} 个无骨骼权重顶点，导出后可能拉伸（可一键就近补权）。")
            if over8 > 0:
                warnings.append(f"网格 '{m_obj.name}' 有 {over8} 个顶点受超过 8 根骨骼影响（UE5 上限为 8，建议一键限 8 骨归一化）。")

        # Silver Palace outline vertex color audit (Alpha >= 0.98 OR pure white RGB)
        if cfg.preserve_vertex_colors and len(mesh_data.color_attributes) > 0:
            ca = mesh_data.color_attributes.get("VERTEXCOLOR") or mesh_data.color_attributes[0]
            if len(ca.data) > 0:
                step = max(1, len(ca.data) // 2000)
                sampled = list(range(0, len(ca.data), step))
                hi_a = sum(1 for i in sampled if ca.data[i].color[3] >= 0.98)
                pure_w = sum(
                    1
                    for i in sampled
                    if ca.data[i].color[0] >= 0.98 and ca.data[i].color[1] >= 0.98 and ca.data[i].color[2] >= 0.98
                )
                if sampled and (hi_a / len(sampled)) > 0.20:
                    warnings.append(f"网格 '{m_obj.name}' 存在大量描边顶点色 Alpha≈1.0(255) 的顶点，建议点「修复/传递描边顶点色」。")
                elif game_id == "SilverPalace" and sampled and (pure_w / len(sampled)) > 0.85:
                    warnings.append(f"网格 '{m_obj.name}' 顶点色 RGB 几乎为纯白，白银之城描边可能发白，建议从原版角色吸取描边色。")

    if len(uv_counts) > 1:
        warnings.append("多选网格的 UV 通道数不一致（例如缺少 EXTRAUV0），导出合并时将自动用 UV0 补齐次级 UV。")

    # 4. ToggleGroup missing-selection guard (prevents accidentally exporting half a character!)
    if scene_uems is not None and getattr(scene_uems, "include_toggles", True) and not getattr(scene_uems, "export_all_configured", False):
        sel_ptrs = {m.as_pointer() for m in all_meshes}
        missing_toggle_objs = []
        for g in scene_uems.toggle_groups:
            for mb in g.members:
                tobj = getattr(mb, "target_object", None)
                if tobj is None or tobj.type != "MESH" or tobj.name not in bpy.data.objects:
                    continue
                if tobj.as_pointer() in sel_ptrs:
                    continue
                t_arm = find_armature_for_mesh(tobj)
                if arm is None or t_arm is None or t_arm == arm:
                    missing_toggle_objs.append(f"{g.group_name}->{tobj.name}")
        if missing_toggle_objs:
            errors.append(
                f"切换组缺少网格，继续导出会丢失切换状态: {', '.join(missing_toggle_objs[:6])}。请全选角色部件或移除无关的切换组。"
            )

    # 5. Silver Palace PostProcessAnimBP cross-variant mismatch guard
    if game_id == "SilverPalace":
        exp_pabp = _infer_expected_silverpalace_pabp(cfg.target_ue_path)
        cur_pabp = (cfg.original_postprocess_bp or "").strip()
        if exp_pabp and cur_pabp:
            cur_base = cur_pabp.rsplit("/", 1)[-1].split(".", 1)[0]
            if cur_base.lower() != exp_pabp.lower():
                warnings.append(
                    f"目标网格对应原版物理蓝图应为 '{exp_pabp}'，当前填写为 '{cur_base}'，请核对防止无物理/T-Pose！"
                )

    if cfg.preserve_vertex_colors and all(len(m.data.color_attributes) == 0 for m in all_meshes):
        warnings.append("已开启保留顶点色，但所选网格均无顶点色属性。")

    return errors, warnings


def cleanup_weights_and_transforms(
    context,
    objs: List[bpy.types.Object],
    max_influences: int = 8,
    fix_unweighted: bool = True,
    reset_pose: bool = True,
) -> str:
    """One-click UE5 weight & transform cleanup:
      1. Reset Pose bone residual transforms (if any) and bake non-unit Armature scale.
      2. Ensure Armature parent & modifier binding; apply unapplied Mesh scale/rot (when no shape keys).
      3. Remove vertex groups not present in Armature bones.
      4. Fill 0-weight vertices from nearest weighted vertex via KDTree.
      5. Limit every vertex to top `max_influences` (8) bones and normalize weights to sum=1.0.
    """
    from mathutils import Matrix
    from mathutils.kdtree import KDTree

    mesh_objs = [o for o in objs if o is not None and o.type == "MESH" and o.data is not None]
    if not mesh_objs:
        return "请先选中至少一个 Mesh 物体。"

    arm = None
    for o in mesh_objs:
        arm = find_armature_for_mesh(o)
        if arm is not None:
            break
    if arm is None:
        return "所选网格未绑定任何骨架，无法清理骨骼权重。"

    prev_active = context.view_layer.objects.active
    prev_selected = list(context.selected_objects)
    if prev_active and hasattr(prev_active, "mode") and prev_active.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")

    stats = {"removed_vgs": 0, "filled_verts": 0, "limited_verts": 0, "normalized_verts": 0, "fixed_transforms": 0, "reset_pose_bones": 0}

    try:
        # 1. Reset Pose residual transforms if requested
        if reset_pose and arm.pose:
            for pb in arm.pose.bones:
                changed = False
                if pb.location.length > 1e-5:
                    pb.location = (0.0, 0.0, 0.0)
                    changed = True
                if pb.rotation_mode == "QUATERNION":
                    if abs(pb.rotation_quaternion.angle) > 1e-5:
                        pb.rotation_quaternion = (1.0, 0.0, 0.0, 0.0)
                        changed = True
                else:
                    if max(abs(pb.rotation_euler.x), abs(pb.rotation_euler.y), abs(pb.rotation_euler.z)) > 1e-5:
                        pb.rotation_euler = (0.0, 0.0, 0.0)
                        changed = True
                if max(abs(pb.scale.x - 1.0), abs(pb.scale.y - 1.0), abs(pb.scale.z - 1.0)) > 1e-5:
                    pb.scale = (1.0, 1.0, 1.0)
                    changed = True
                if changed:
                    stats["reset_pose_bones"] += 1

        # 2. Bake uniform non-unit Armature scale safely if needed
        asx, asy, asz = arm.scale.x, arm.scale.y, arm.scale.z
        if max(abs(asx - 1.0), abs(asy - 1.0), abs(asz - 1.0)) > 1e-3:
            if abs(asx - asy) < 1e-3 and abs(asx - asz) < 1e-3 and asx > 1e-5:
                _bake_armature_edit_bones_scale(context, arm, asx)
                for child in list(arm.children):
                    if child.type == "MESH" and child.data is not None:
                        _bake_mesh_and_shapekeys_scale(child.data, asx)
                        mpi = child.matrix_parent_inverse.copy()
                        mpi.translation = mpi.translation * asx
                        child.matrix_parent_inverse = mpi
                        child.location = child.location * asx
                arm.scale = (1.0, 1.0, 1.0)
                stats["fixed_transforms"] += 1

        valid_bones = {b.name for b in arm.data.bones}

        for m_obj in mesh_objs:
            md = m_obj.data

            # Ensure Armature modifier & parent binding
            if find_armature_for_mesh(m_obj) is None:
                m_obj.parent = arm
                m_obj.matrix_parent_inverse = arm.matrix_world.inverted()
            if not any(m.type == "ARMATURE" and m.object == arm for m in m_obj.modifiers):
                amod = m_obj.modifiers.new(name="Armature", type="ARMATURE")
                amod.object = arm

            # Apply unapplied mesh scale/rotation when safe (no shape keys)
            if not (md.shape_keys and len(md.shape_keys.key_blocks) > 1):
                if (
                    max(abs(m_obj.scale.x - 1.0), abs(m_obj.scale.y - 1.0), abs(m_obj.scale.z - 1.0)) > 1e-3
                    or max(abs(m_obj.rotation_euler.x), abs(m_obj.rotation_euler.y), abs(m_obj.rotation_euler.z)) > 1e-3
                ):
                    bpy.ops.object.select_all(action="DESELECT")
                    m_obj.select_set(True)
                    context.view_layer.objects.active = m_obj
                    bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)
                    stats["fixed_transforms"] += 1

            # Remove vertex groups not in valid_bones
            to_remove = [vg for vg in m_obj.vertex_groups if vg.name not in valid_bones]
            for vg in to_remove:
                m_obj.vertex_groups.remove(vg)
                stats["removed_vgs"] += 1

            # Limit to max_influences & normalize + collect unweighted vertices
            unweighted_indices: List[int] = []
            weighted_indices: List[int] = []
            vg_by_idx = {vg.index: vg for vg in m_obj.vertex_groups}

            for v in md.vertices:
                pairs = [(g.group, float(g.weight)) for g in v.groups if g.weight > 1e-5 and g.group in vg_by_idx]
                if not pairs:
                    unweighted_indices.append(v.index)
                    continue
                weighted_indices.append(v.index)
                needs_write = False
                if len(pairs) > max_influences:
                    pairs.sort(key=lambda kv: kv[1], reverse=True)
                    drop_groups = [gi for gi, _ in pairs[max_influences:]]
                    pairs = pairs[:max_influences]
                    for gi in drop_groups:
                        vg_by_idx[gi].remove([v.index])
                    stats["limited_verts"] += 1
                    needs_write = True
                total_w = sum(w for _, w in pairs)
                if total_w > 1e-6 and abs(total_w - 1.0) > 1e-3:
                    needs_write = True
                    stats["normalized_verts"] += 1
                if needs_write and total_w > 1e-6:
                    for gi, w in pairs:
                        vg_by_idx[gi].add([v.index], w / total_w, "REPLACE")

            # Fill 0-weight vertices from nearest weighted vertex (fast KDTree!)
            if fix_unweighted and unweighted_indices and weighted_indices:
                kd = KDTree(len(weighted_indices))
                for k_i, vi in enumerate(weighted_indices):
                    kd.insert(md.vertices[vi].co, vi)
                kd.balance()
                for uvi in unweighted_indices:
                    _, nearest_vi, _ = kd.find(md.vertices[uvi].co)
                    src_pairs = [
                        (g.group, float(g.weight))
                        for g in md.vertices[nearest_vi].groups
                        if g.weight > 1e-5 and g.group in vg_by_idx
                    ]
                    tot = sum(w for _, w in src_pairs)
                    if tot > 1e-6:
                        for gi, w in src_pairs:
                            vg_by_idx[gi].add([uvi], w / tot, "REPLACE")
                        stats["filled_verts"] += 1
    finally:
        bpy.ops.object.select_all(action="DESELECT")
        for o in prev_selected:
            if o and o.name in bpy.data.objects and not o.hide_get() and not o.hide_viewport:
                o.select_set(True)
        if prev_active and prev_active.name in bpy.data.objects:
            context.view_layer.objects.active = prev_active

    return (
        f"清理完成：移除 {stats['removed_vgs']} 无效组 / 限8骨 {stats['limited_verts']} 点 / "
        f"归一化 {stats['normalized_verts']} 点 / 补权 {stats['filled_verts']} 点 / "
        f"修复变换 {stats['fixed_transforms']} 处 / 重置姿势骨 {stats['reset_pose_bones']} 根。"
    )


def select_all_character_parts(context) -> str:
    """One-click select all visible mesh parts sharing the active character's Armature (and ToggleGroup members)."""
    act = getattr(context, "active_object", None)
    arm = None
    if act is not None:
        if act.type == "ARMATURE":
            arm = act
        elif act.type == "MESH":
            arm = find_armature_for_mesh(act)
    if arm is None:
        for o in context.selected_objects:
            if o.type == "ARMATURE":
                arm = o
                break
            if o.type == "MESH":
                arm = find_armature_for_mesh(o)
                if arm is not None:
                    break
    if arm is None:
        return "请先选中角色网格或其骨架。"

    if act and hasattr(act, "mode") and act.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")

    scene = context.scene
    part_meshes: List[bpy.types.Object] = []
    seen = set()
    for o in context.view_layer.objects:
        if o.type != "MESH" or o.hide_viewport or o.hide_get():
            continue
        if find_armature_for_mesh(o) == arm:
            part_meshes.append(o)
            seen.add(o.as_pointer())

    # Include explicitly assigned toggle targets hidden by preview (H).
    # Keep disabled, excluded, wrong-rig and unmanaged objects out of the selection.
    scene_uems = getattr(scene, "uems", None)
    if scene_uems is not None:
        for g in scene_uems.toggle_groups:
            for mb in g.members:
                tobj = getattr(mb, "target_object", None)
                if tobj and tobj.type == "MESH" and tobj.name in bpy.data.objects:
                    if tobj.as_pointer() in seen or tobj.hide_viewport or tobj.name not in context.view_layer.objects:
                        continue
                    t_arm = find_armature_for_mesh(tobj)
                    hidden = tobj.hide_get()
                    if hidden:
                        if not scene_uems.include_toggles or t_arm != arm or tobj.hide_select:
                            continue
                        tobj.hide_set(False)
                        if not tobj.visible_get():
                            tobj.hide_set(True)
                            continue
                    if t_arm is None or t_arm == arm:
                        part_meshes.append(tobj)
                        seen.add(tobj.as_pointer())

    if not part_meshes:
        return f"骨架 '{arm.name}' 下没有可见的 Mesh 部件。"

    bpy.ops.object.select_all(action="DESELECT")
    primary = None
    for o in part_meshes:
        o.select_set(True)
        if primary is None and getattr(o, "uems", None) and (o.uems.target_ue_path or "").startswith("/Game/"):
            primary = o
    context.view_layer.objects.active = primary or part_meshes[0]
    return f"已全选 '{arm.name}' 下 {len(part_meshes)} 个可见角色部件（主配置: {(primary or part_meshes[0]).name}）。"


def preview_final_export_slots(context) -> List[dict]:
    """Dry-run the exact export merge/compaction/reorder logic and return final UE slot breakdown without cooking."""
    scene_cfg = context.scene.uems
    primary_obj, merge_sources = resolve_export_selection(context)
    if primary_obj is None or not merge_sources:
        return []
    use_toggles = bool(getattr(scene_cfg, "include_toggles", True))
    ensure_core_importable(context.scene)
    from core.game_profiles import resolve_safe_ue_slot_name

    temp_merged = None
    temp_cloned: List[bpy.types.Material] = []
    try:
        temp_merged, obj_to_slots, temp_cloned = _build_temp_merged_export_mesh(
            context,
            primary_obj,
            merge_sources,
            include_toggles=use_toggles,
            toggle_groups=scene_cfg.toggle_groups,
        )
        vanilla_slots, orig_mi_to_slots = _collect_vanilla_slot_info(temp_merged, primary_obj)
        game_id = getattr(scene_cfg, "game_id", "SilverPalace")

        # Map slot_index -> list of controlling toggle group tags
        slot_toggles: Dict[int, List[str]] = {}
        if use_toggles:
            for g in scene_cfg.toggle_groups:
                sync_toggle_group_states_to_members(g)
                touched = set()
                for st in g.states:
                    for sf in st.slot_flags:
                        for si in resolve_flag_slot_indices(temp_merged, sf, obj_to_slot_indices=obj_to_slots):
                            touched.add(si)
                for si in sorted(touched):
                    slot_toggles.setdefault(si, []).append(f"{g.group_name}({g.hotkey})")

        face_counts: Dict[int, int] = {}
        for p in temp_merged.data.polygons:
            face_counts[p.material_index] = face_counts.get(p.material_index, 0) + 1

        rows = []
        for si in range(len(temp_merged.material_slots)):
            mslot, bl_mat = _get_effective_slot_cfg(temp_merged, si)
            fbx_name = bl_mat.name if bl_mat else f"Slot_{si}"
            raw_sn = (getattr(mslot, "slot_name", "") or "").strip() if mslot else ""
            raw_sn = raw_sn or fbx_name.split("__S", 1)[0].split(".", 1)[0]
            mode = getattr(mslot, "mode", "reuse_original") if mslot else "reuse_original"
            orig_mi = (getattr(mslot, "original_mi_path", "") or "").strip() if mslot else ""
            safe_sn, remapped = resolve_safe_ue_slot_name(
                raw_sn, vanilla_slots, orig_mi_path=orig_mi, orig_mi_to_slots=orig_mi_to_slots, game_id=game_id
            )
            if game_id == "SilverPalace" and si < len(vanilla_slots):
                safe_sn, remapped = vanilla_slots[si], raw_sn != vanilla_slots[si]
            parent_label = orig_mi.rsplit("/", 1)[-1] if orig_mi else "(未绑定!)"
            if mode != "reuse_original" and mslot is not None:
                pp, _, _ = _resolve_material_parent(mslot)
                parent_label = pp.rsplit("/", 1)[-1] if pp else "(缺父材质!)"
            rows.append(
                {
                    "slot_index": si,
                    "slot_name": safe_sn,
                    "remapped": remapped,
                    "fbx_material": fbx_name,
                    "mode": mode,
                    "parent": parent_label,
                    "faces": face_counts.get(si, 0),
                    "toggles": slot_toggles.get(si, []),
                    "is_vanilla_range": si < len(vanilla_slots),
                }
            )
        return rows
    finally:
        if temp_merged is not None and temp_merged.name in bpy.data.objects:
            md = temp_merged.data
            bpy.data.objects.remove(temp_merged, do_unlink=True)
            if md and md.users == 0:
                bpy.data.meshes.remove(md)
        for cm in temp_cloned:
            if cm and cm.users == 0:
                bpy.data.materials.remove(cm)


def _bake_armature_edit_bones_scale(context, arm_obj, factor: float) -> None:
    if abs(factor - 1.0) <= 1e-5:
        return
    context.view_layer.objects.active = arm_obj
    bpy.ops.object.mode_set(mode="EDIT")
    try:
        for eb in arm_obj.data.edit_bones:
            roll = eb.roll
            eb.head = eb.head * factor
            eb.tail = eb.tail * factor
            eb.roll = roll
    finally:
        bpy.ops.object.mode_set(mode="OBJECT")


def _bake_mesh_and_shapekeys_scale(mesh_data, factor: float) -> None:
    if abs(factor - 1.0) <= 1e-5:
        return
    from mathutils import Matrix

    mesh_data.transform(Matrix.Scale(factor, 4))
    if mesh_data.shape_keys:
        vcount = len(mesh_data.vertices)
        buf = [0.0] * (vcount * 3)
        for kb in mesh_data.shape_keys.key_blocks:
            if len(kb.data) == vcount:
                kb.data.foreach_get("co", buf)
                kb.data.foreach_set("co", [c * factor for c in buf])
    mesh_data.update()


def _scale_action_location_fcurves(action, factor: float) -> None:
    if abs(factor - 1.0) <= 1e-5 or action is None:
        return
    fcurves = []
    if hasattr(action, "fcurves") and action.fcurves is not None:
        fcurves.extend(action.fcurves)
    if hasattr(action, "layers"):
        for layer in action.layers:
            for strip in getattr(layer, "strips", []):
                for cb in getattr(strip, "channelbags", []):
                    fcurves.extend(getattr(cb, "fcurves", []))
    for fc in fcurves:
        if fc.data_path.endswith(".location") or fc.data_path == "location":
            for kp in fc.keyframe_points:
                kp.co.y *= factor
                kp.handle_left.y *= factor
                kp.handle_right.y *= factor


def export_ue_skeletal_fbx(context, mesh_obj, arm_obj, out_fbx_path: str, *, disposable_data=False) -> None:
    """Export SkeletalMesh FBX in native UE centimeters (UnitScaleFactor=1.0, root.Scale3D=(1,1,1))."""
    os.makedirs(os.path.dirname(os.path.abspath(out_fbx_path)), exist_ok=True)

    scene = context.scene
    prev_active = context.view_layer.objects.active
    prev_selected = [o for o in context.selected_objects]
    prev_mode = prev_active.mode if (prev_active and hasattr(prev_active, "mode")) else "OBJECT"
    orig_unit_system = scene.unit_settings.system
    orig_scale_length = scene.unit_settings.scale_length

    effective_scale_len = orig_scale_length if orig_unit_system != "NONE" else 1.0
    cm_factor = float(effective_scale_len) * 100.0

    if prev_active and prev_mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")

    existing_armature_obj = bpy.data.objects.get("Armature")
    stashed_arm_name = None
    tmp_arm = tmp_arm_data = tmp_mesh = tmp_mesh_data = None

    try:
        if existing_armature_obj is not None:
            stashed_arm_name = existing_armature_obj.name
            existing_armature_obj.name = "__uems_stashed_armature_tmp__"

        tmp_arm_data = arm_obj.data.copy()
        tmp_arm = arm_obj.copy()
        tmp_arm.data = tmp_arm_data
        tmp_arm.name = "Armature"
        tmp_arm.hide_viewport = False
        scene.collection.objects.link(tmp_arm)
        tmp_arm.hide_set(False)

        # Only the exporter's private merged data can be baked in place.
        tmp_mesh_data = mesh_obj.data if disposable_data and mesh_obj.data.users == 1 else mesh_obj.data.copy()
        tmp_mesh = mesh_obj.copy()
        tmp_mesh.data = tmp_mesh_data
        tmp_mesh.name = f"{mesh_obj.name}_UEExportTmp"
        tmp_mesh.hide_viewport = False
        scene.collection.objects.link(tmp_mesh)
        tmp_mesh.hide_set(False)

        for p in tmp_mesh_data.polygons:
            p.hide = False

        if tmp_mesh.parent == arm_obj:
            mpi = tmp_mesh.matrix_parent_inverse.copy()
            mpi.translation = mpi.translation * cm_factor
            tmp_mesh.parent = tmp_arm
            tmp_mesh.matrix_parent_inverse = mpi
        for mod in tmp_mesh.modifiers:
            if mod.type == "ARMATURE" and mod.object == arm_obj:
                mod.object = tmp_arm

        if abs(cm_factor - 1.0) > 1e-5:
            tmp_arm.location = tmp_arm.location * cm_factor
            tmp_mesh.location = tmp_mesh.location * cm_factor
            _bake_armature_edit_bones_scale(context, tmp_arm, cm_factor)
            _bake_mesh_and_shapekeys_scale(tmp_mesh_data, cm_factor)

        scene.unit_settings.system = "METRIC"
        scene.unit_settings.scale_length = 0.01

        bpy.ops.object.select_all(action="DESELECT")
        tmp_arm.select_set(True)
        tmp_mesh.select_set(True)
        context.view_layer.objects.active = tmp_arm

        has_morphs = bool(
            tmp_mesh_data.shape_keys
            and len(tmp_mesh_data.shape_keys.key_blocks) > 1
            and getattr(mesh_obj.uems, "import_morph_targets", True)
        )

        export_kwargs = dict(
            filepath=out_fbx_path,
            use_selection=True,
            object_types={"ARMATURE", "MESH"},
            use_mesh_modifiers=not has_morphs,
            mesh_smooth_type="FACE",
            add_leaf_bones=False,
            primary_bone_axis="Y",
            secondary_bone_axis="X",
            armature_nodetype="NULL",
            bake_anim=False,
            path_mode="AUTO",
            apply_unit_scale=True,
            apply_scale_options="FBX_SCALE_NONE",
            global_scale=1.0,
        )
        try:
            bpy.ops.export_scene.fbx(**export_kwargs, colors_type="LINEAR")
        except TypeError:
            bpy.ops.export_scene.fbx(**export_kwargs)
    finally:
        scene.unit_settings.system = orig_unit_system
        scene.unit_settings.scale_length = orig_scale_length
        if tmp_mesh is not None:
            bpy.data.objects.remove(tmp_mesh, do_unlink=True)
        if tmp_mesh_data is not None and tmp_mesh_data.users == 0:
            bpy.data.meshes.remove(tmp_mesh_data)
        if tmp_arm is not None:
            bpy.data.objects.remove(tmp_arm, do_unlink=True)
        if tmp_arm_data is not None and tmp_arm_data.users == 0:
            bpy.data.armatures.remove(tmp_arm_data)
        if existing_armature_obj is not None and stashed_arm_name is not None:
            existing_armature_obj.name = stashed_arm_name
        bpy.ops.object.select_all(action="DESELECT")
        for o in prev_selected:
            if o.name in bpy.data.objects and not o.hide_get() and not o.hide_viewport:
                o.select_set(True)
        if prev_active and prev_active.name in bpy.data.objects:
            context.view_layer.objects.active = prev_active


def export_ue_animation_fbx(context, arm_obj, action_name: str, out_fbx_path: str) -> None:
    action = bpy.data.actions.get(action_name)
    if action is None:
        raise ValueError(f"Blender Action '{action_name}' not found.")

    os.makedirs(os.path.dirname(os.path.abspath(out_fbx_path)), exist_ok=True)
    scene = context.scene
    prev_active = context.view_layer.objects.active
    prev_selected = [o for o in context.selected_objects]
    orig_unit_system = scene.unit_settings.system
    orig_scale_length = scene.unit_settings.scale_length
    effective_scale_len = orig_scale_length if orig_unit_system != "NONE" else 1.0
    cm_factor = float(effective_scale_len) * 100.0

    existing_armature_obj = bpy.data.objects.get("Armature")
    stashed_arm_name = None
    tmp_arm = tmp_arm_data = tmp_action = None

    try:
        if existing_armature_obj is not None:
            stashed_arm_name = existing_armature_obj.name
            existing_armature_obj.name = "__uems_stashed_armature_tmp__"

        tmp_arm_data = arm_obj.data.copy()
        tmp_arm = arm_obj.copy()
        tmp_arm.data = tmp_arm_data
        tmp_arm.name = "Armature"
        tmp_arm.hide_viewport = False
        scene.collection.objects.link(tmp_arm)
        tmp_arm.hide_set(False)

        tmp_action = action.copy()
        if abs(cm_factor - 1.0) > 1e-5:
            tmp_arm.location = tmp_arm.location * cm_factor
            _bake_armature_edit_bones_scale(context, tmp_arm, cm_factor)
            _scale_action_location_fcurves(tmp_action, cm_factor)

        if tmp_arm.animation_data is None:
            tmp_arm.animation_data_create()
        tmp_arm.animation_data.action = tmp_action

        scene.unit_settings.system = "METRIC"
        scene.unit_settings.scale_length = 0.01

        bpy.ops.object.select_all(action="DESELECT")
        tmp_arm.select_set(True)
        context.view_layer.objects.active = tmp_arm

        bpy.ops.export_scene.fbx(
            filepath=out_fbx_path,
            use_selection=True,
            object_types={"ARMATURE"},
            add_leaf_bones=False,
            primary_bone_axis="Y",
            secondary_bone_axis="X",
            bake_anim=True,
            bake_anim_use_all_actions=False,
            bake_anim_use_nla_strips=False,
            bake_anim_simplify_factor=0.0,
            apply_unit_scale=True,
            apply_scale_options="FBX_SCALE_NONE",
            global_scale=1.0,
        )
    finally:
        scene.unit_settings.system = orig_unit_system
        scene.unit_settings.scale_length = orig_scale_length
        if tmp_arm is not None:
            bpy.data.objects.remove(tmp_arm, do_unlink=True)
        if tmp_arm_data is not None and tmp_arm_data.users == 0:
            bpy.data.armatures.remove(tmp_arm_data)
        if tmp_action is not None and tmp_action.users == 0:
            bpy.data.actions.remove(tmp_action)
        if existing_armature_obj is not None and stashed_arm_name is not None:
            existing_armature_obj.name = stashed_arm_name
        bpy.ops.object.select_all(action="DESELECT")
        for o in prev_selected:
            if o.name in bpy.data.objects and not o.hide_get() and not o.hide_viewport:
                o.select_set(True)
        if prev_active and prev_active.name in bpy.data.objects:
            context.view_layer.objects.active = prev_active


def _resolve_texture_source_file(
    tp,
    export_work_dir: str,
    tex_tag: str,
    exported_packed_images: Optional[dict] = None,
) -> str:
    """Resolve user-selected PNG/TGA file or export packed Blender Image to lossless PNG (deduplicated)."""
    if tp.source_file:
        abs_fp = bpy.path.abspath(tp.source_file)
        if os.path.isfile(abs_fp):
            return abs_fp

    img = getattr(tp, "source_image", None)
    if img is not None:
        raw_fp = img.filepath_raw or img.filepath
        abs_fp = bpy.path.abspath(raw_fp) if raw_fp else ""
        if abs_fp and os.path.isfile(abs_fp) and not img.packed_file and not img.is_dirty:
            return abs_fp
        img_key = img.as_pointer()
        if exported_packed_images is not None and img_key in exported_packed_images:
            cached = exported_packed_images[img_key]
            if os.path.isfile(cached):
                return cached
        tex_dir = os.path.join(export_work_dir, "textures")
        os.makedirs(tex_dir, exist_ok=True)
        safe_img = re.sub(r"[^A-Za-z0-9_]+", "_", os.path.splitext(img.name)[0]).strip("_")
        file_stem = safe_img if (safe_img and not safe_img[0].isdigit()) else tex_tag
        out_png = os.path.join(tex_dir, f"{file_stem}.png")
        if exported_packed_images is not None and out_png in exported_packed_images.values():
            out_png = os.path.join(tex_dir, f"{tex_tag}.png")
        img_copy = img.copy()
        try:
            img_copy.filepath_raw = out_png
            img_copy.file_format = "PNG"
            img_copy.save()
            if os.path.isfile(out_png):
                if exported_packed_images is not None:
                    exported_packed_images[img_key] = out_png
                return out_png
        finally:
            if img_copy.users == 0:
                bpy.data.images.remove(img_copy)
    return ""


def _collect_vanilla_slot_info(mesh_obj, cfg_source) -> Tuple[List[str], Dict[str, List[str]]]:
    """Collect original game MaterialSlotNames & MI->slot map for Silver Palace whitelist preservation."""
    from core.fmodel_parser import parse_skeletal_mesh_json
    from core.game_profiles import is_silverpalace_vanilla_slot_name

    if mesh_obj.get("_uems_export_layout"):
        rows, _ = json.loads(mesh_obj["_uems_export_layout"])
        by_path = {}
        for sn, path in rows:
            by_path.setdefault(path, []).append(sn)
        return [sn for sn, _ in rows], by_path

    vanilla_slots: List[str] = []
    orig_mi_to_slots: Dict[str, List[str]] = {}
    seen = set()

    def _add(sn: str, mi_path: str = ""):
        sn = (sn or "").strip()
        if not sn:
            return
        if sn not in seen:
            vanilla_slots.append(sn)
            seen.add(sn)
        mp = (mi_path or "").strip()
        if mp:
            orig_mi_to_slots.setdefault(mp, []).append(sn)

    for src in (cfg_source, mesh_obj):
        if src is None or not hasattr(src, "uems"):
            continue
        raw_j = (getattr(src.uems, "fmodel_mesh_json", "") or "").strip()
        if raw_j:
            abs_j = bpy.path.abspath(raw_j)
            if os.path.isfile(abs_j):
                try:
                    pm = parse_skeletal_mesh_json(abs_j)
                    for ms in pm.material_slots:
                        if ms.slot_name:
                            _add(ms.slot_name, ms.material_path)
                except Exception:
                    pass

    for src in (cfg_source, mesh_obj):
        if src is None or src.type != "MESH":
            continue
        for idx in range(len(src.material_slots)):
            mslot, _ = _get_effective_slot_cfg(src, idx)
            if mslot is None:
                continue
            sn = (getattr(mslot, "slot_name", "") or "").strip()
            mp = (getattr(mslot, "original_mi_path", "") or "").strip()
            if sn and is_silverpalace_vanilla_slot_name(sn):
                _add(sn, mp)

    return vanilla_slots, orig_mi_to_slots


def _build_mesh_target(
    context,
    mesh_obj,
    export_work_dir: str,
    mod_id: str,
    part_idx: int,
    shared_tex_ue_paths: Optional[dict] = None,
    exported_packed_images: Optional[dict] = None,
    config_obj_override=None,
    skip_validate: bool = False,
):
    from core.fmodel_parser import infer_texture_import_settings
    from core.game_profiles import resolve_safe_ue_slot_name
    from core.manifest_schema import MaterialOverride, MeshTarget, TextureOverride

    cfg_source = config_obj_override or mesh_obj
    if not skip_validate:
        errors, _ = validate_mesh_for_ue(cfg_source, extra_meshes=[mesh_obj] if mesh_obj != cfg_source else None)
        if errors:
            raise ValueError(f"导出前校验未通过 ('{cfg_source.name}'):\n" + "\n".join(errors))

    arm_obj = find_armature_for_mesh(mesh_obj) or find_armature_for_mesh(cfg_source)
    assert arm_obj is not None

    paths = resolve_effective_paths(context)
    fmodel_content_dir = str(paths.get("fmodel_content_dir", ""))
    game_id = getattr(context.scene.uems, "game_id", "SilverPalace")
    vanilla_slots, orig_mi_to_slots = _collect_vanilla_slot_info(mesh_obj, cfg_source)

    source_slots, reserved = json.loads(mesh_obj.get("_uems_export_layout", "[[],[]]"))
    obj_cfg = cfg_source.uems
    safe_mesh = "".join(c if c.isalnum() or c == "_" else "_" for c in cfg_source.name) or f"part_{part_idx}"
    mesh_fbx = os.path.join(export_work_dir, f"{mod_id}_{safe_mesh}.fbx")
    export_ue_skeletal_fbx(context, mesh_obj, arm_obj, mesh_fbx,
                           disposable_data=bool(source_slots and config_obj_override and mesh_obj != cfg_source))

    mat_overrides: List[MaterialOverride] = []
    # Deduplicate identical local/packed textures across ALL material slots & meshes
    if shared_tex_ue_paths is None:
        shared_tex_ue_paths = {}
    if exported_packed_images is None:
        exported_packed_images = {}
    for slot_idx in range(len(mesh_obj.material_slots)):
        mslot, bl_mat = _get_effective_slot_cfg(mesh_obj, slot_idx)
        if mslot is None:
            continue

        fbx_mat_name = bl_mat.name if bl_mat is not None else ""
        raw_slot_name = (getattr(mslot, "slot_name", "") or "").strip() or (
            fbx_mat_name.split("__S", 1)[0].split(".", 1)[0] if fbx_mat_name else f"Slot_{slot_idx}"
        )
        mode = getattr(mslot, "mode", "reuse_original")
        orig_mi_path = (getattr(mslot, "original_mi_path", "") or "").strip()
        target_mi_path = (getattr(mslot, "target_mi_path", "") or "").strip()
        slot_name, remapped = resolve_safe_ue_slot_name(
            raw_slot_name,
            vanilla_slots,
            orig_mi_path=orig_mi_path,
            orig_mi_to_slots=orig_mi_to_slots,
            game_id=game_id,
        )
        if slot_idx < len(source_slots):
            slot_name = source_slots[slot_idx][0]
            remapped = slot_name != raw_slot_name
        if remapped:
            print(
                f"[UEModStudio] Auto-mapped slot[{slot_idx}] '{fbx_mat_name}' "
                f"slot_name '{raw_slot_name}' -> '{slot_name}' (whitelist-safe)"
            )

        if mode == "reuse_original":
            mat_overrides.append(
                MaterialOverride(
                    slot_index=slot_idx,
                    slot_name=slot_name,
                    mode="reuse_original",
                    original_mi_path=orig_mi_path,
                    fbx_material_name=fbx_mat_name,
                )
            )
            continue

        parent_path, parent_class, inherits_orig = _resolve_material_parent(mslot)

        tex_list: List[TextureOverride] = []
        for tp in mslot.textures:
            safe_tex_name = "".join(c if c.isalnum() or c == "_" else "_" for c in tp.param_name) or "Tex"
            tex_tag = f"T_{mod_id}_{part_idx}_{slot_idx}_{safe_tex_name}"
            src_abs = _resolve_texture_source_file(tp, export_work_dir, tex_tag, exported_packed_images)

            # When inheriting directly from original MI, untouched textures inherit natively from the game MI!
            if inherits_orig and not src_abs:
                continue
            if not src_abs and not tp.original_ue_path:
                continue

            if getattr(tp, "use_custom_settings", False):
                comp = tp.compression_settings
                srgb = bool(tp.srgb)
                lod_group = tp.lod_group or "TEXTUREGROUP_Character"
            else:
                comp, srgb, lod_group, _ = infer_texture_import_settings(
                    tp.param_name,
                    tp.original_ue_path,
                    fmodel_content_dir,
                    fallback_comp=tp.compression_settings,
                    fallback_srgb=bool(tp.srgb),
                    fallback_lod=tp.lod_group or "TEXTUREGROUP_Character",
                )

            if tp.target_ue_path:
                t_ue = tp.target_ue_path
            elif src_abs:
                dedup_key = (os.path.normcase(os.path.abspath(src_abs)), comp, srgb, lod_group)
                if dedup_key in shared_tex_ue_paths:
                    t_ue = shared_tex_ue_paths[dedup_key]
                else:
                    stem = re.sub(r"[^A-Za-z0-9_]+", "_", os.path.splitext(os.path.basename(src_abs))[0]).strip("_")
                    base_name = stem if stem and not stem[0].isdigit() else tex_tag
                    cand_ue = f"/Game/ModContent/{mod_id}/Textures/{base_name}"
                    if cand_ue in shared_tex_ue_paths.values():
                        cand_ue = f"/Game/ModContent/{mod_id}/Textures/{tex_tag}"
                    shared_tex_ue_paths[dedup_key] = cand_ue
                    t_ue = cand_ue
            else:
                t_ue = ""
            tex_list.append(
                TextureOverride(
                    param_name=tp.param_name,
                    source_file=src_abs,
                    target_ue_path=t_ue,
                    original_ue_path=tp.original_ue_path,
                    compression_settings=comp,
                    srgb=srgb,
                    lod_group=lod_group,
                )
            )

        scalars = {}
        for sp in mslot.scalars:
            if not inherits_orig or sp.modified or abs(float(sp.value) - float(sp.default_value)) > 1e-6:
                scalars[sp.name] = float(sp.value)

        vectors = {}
        for vp in mslot.vectors:
            if not inherits_orig or vp.modified:
                vectors[vp.name] = [float(vp.value[0]), float(vp.value[1]), float(vp.value[2]), float(vp.value[3])]

        switches = {sw.name: bool(sw.value) for sw in mslot.switches if sw.modified}

        mat_overrides.append(
            MaterialOverride(
                slot_index=slot_idx,
                slot_name=slot_name,
                mode=mode,
                original_mi_path=orig_mi_path,
                target_mi_path=target_mi_path,
                parent_path=parent_path,
                parent_class=parent_class,
                fbx_material_name=fbx_mat_name,
                scalars=scalars,
                vectors=vectors,
                switches=switches,
                textures=tex_list,
            )
        )

    try:
        ref_bones = json.loads(obj_cfg.reference_bones_json or "[]")
    except Exception:
        ref_bones = []

    extra_paths = [
        p.strip()
        for p in (obj_cfg.extra_target_ue_paths or "").replace(";", ",").replace("\n", ",").split(",")
        if p.strip()
    ]

    eff_skel_path = (obj_cfg.skeleton_ue_path or "").strip()
    if not eff_skel_path.startswith("/Game/") and (obj_cfg.target_ue_path or "").startswith("/Game/"):
        eff_skel_path = obj_cfg.target_ue_path.rstrip("/") + "_Skeleton"

    return (
        MeshTarget(
            fbx_file=mesh_fbx,
            target_ue_path=obj_cfg.target_ue_path,
            extra_target_ue_paths=extra_paths,
            skeleton_ue_path=eff_skel_path,
            reference_bones=ref_bones,
            physics_asset_ue_path=obj_cfg.physics_asset_ue_path,
            preserve_vertex_colors=obj_cfg.preserve_vertex_colors,
            import_morph_targets=obj_cfg.import_morph_targets,
            materials=mat_overrides,
            source_material_slots=source_slots,
            unused_source_slots=reserved,
        ),
        arm_obj,
    )


def export_manifest_and_assets(
    context,
    mesh_obj,
    export_work_dir: str,
    export_all_configured: Optional[bool] = None,
    include_toggles: Optional[bool] = None,
    selected_meshes_override: Optional[List[bpy.types.Object]] = None,
) -> str:
    """Export 1 or multiple selected SkeletalMeshes (auto-merged with compacted/reordered slots) + manifest.json."""
    ensure_core_importable(context.scene)
    from core.manifest_schema import (
        CustomAnimEntry,
        ModManifest,
        MorphSliderEntry,
        PhysicsBoneChain,
        PhysicsConfig,
        ToggleGroup,
        ToggleState,
    )

    scene_cfg = context.scene.uems
    use_batch = scene_cfg.export_all_configured if export_all_configured is None else bool(export_all_configured)
    use_toggles = getattr(scene_cfg, "include_toggles", True) if include_toggles is None else bool(include_toggles)

    target_objs: List[bpy.types.Object] = []
    merge_sources: List[bpy.types.Object] = []

    if use_batch:
        for o in context.scene.objects:
            if o.type == "MESH" and o.uems.is_configured and o.uems.target_ue_path.startswith("/Game/"):
                target_objs.append(o)
        if not target_objs:
            raise ValueError("场景中没有已配置目标 UE 路径的 Mesh 物体。")
        primary_obj = target_objs[0]
    else:
        if selected_meshes_override is not None:
            merge_sources = [o for o in selected_meshes_override if o is not None and o.type == "MESH"]
            primary_obj = next(
                (o for o in merge_sources if getattr(o, "uems", None) and (o.uems.target_ue_path or "").startswith("/Game/")),
                merge_sources[0] if merge_sources else mesh_obj,
            )
        else:
            primary_obj, merge_sources = resolve_export_selection(context, fallback_obj=mesh_obj)
        if primary_obj is None or not merge_sources:
            raise ValueError("请先选中一个或多个 Mesh 物体（至少一个需绑定目标 UE 路径）。")

    effective_mod_id = _slugify_ascii(
        scene_cfg.mod_id or scene_cfg.pak_name or primary_obj.name.split(".", 1)[0],
        fallback="custom_mod",
    )
    effective_pak_name = (
        re.sub(r'[<>:"/\\|?*]+', "_", (scene_cfg.pak_name or "").strip())
        or primary_obj.name.split(".", 1)[0]
        or effective_mod_id
    )

    os.makedirs(export_work_dir, exist_ok=True)

    mesh_targets = []
    primary_arm = None
    shared_tex_ue_paths: dict = {}
    exported_packed_images: dict = {}

    temp_merged_obj = None
    temp_cloned_mats: List[bpy.types.Material] = []
    obj_to_slot_indices: Optional[dict] = None
    toggle_resolve_obj = primary_obj

    try:
        if use_batch:
            for idx, m_obj in enumerate(target_objs):
                batch_obj, batch_mats = m_obj, []
                if scene_cfg.game_id == "SilverPalace":
                    batch_obj, mapping, batch_mats = _build_temp_merged_export_mesh(
                        context, m_obj, [m_obj], False, ())
                    if idx == 0:
                        temp_merged_obj, temp_cloned_mats = batch_obj, batch_mats
                        obj_to_slot_indices, toggle_resolve_obj = mapping, batch_obj
                try:
                    mt, arm_o = _build_mesh_target(
                        context, batch_obj, export_work_dir, effective_mod_id, idx,
                        shared_tex_ue_paths=shared_tex_ue_paths,
                        exported_packed_images=exported_packed_images,
                        config_obj_override=m_obj,
                    )
                finally:
                    if idx and batch_obj != m_obj:
                        md = batch_obj.data
                        bpy.data.objects.remove(batch_obj, do_unlink=True)
                        if not md.users:
                            bpy.data.meshes.remove(md)
                        for cm in batch_mats:
                            if not cm.users:
                                bpy.data.materials.remove(cm)
                mesh_targets.append(mt)
                if primary_arm is None:
                    primary_arm = arm_o
        else:
            errors, _ = validate_mesh_for_ue(primary_obj, extra_meshes=merge_sources, context=context)
            if errors:
                raise ValueError(f"导出前校验未通过 ('{primary_obj.name}'):\n" + "\n".join(errors))

            # Always run non-destructive merge + material slot compaction/reordering when 2+ meshes are selected
            # OR when any mesh has 0-face slots or mesh-object toggles!
            has_mesh_toggles = use_toggles and any(
                getattr(mb, "target_object", None) is not None
                for g in scene_cfg.toggle_groups
                for mb in g.members
            )
            need_temp_merge = scene_cfg.game_id == "SilverPalace" or len(merge_sources) > 1 or has_mesh_toggles
            if not need_temp_merge:
                # Also compact empty 0-face material slots cleanly on single-mesh export!
                used_slots = {p.material_index for p in primary_obj.data.polygons}
                if len(used_slots) < len(primary_obj.material_slots):
                    need_temp_merge = True

            if need_temp_merge:
                temp_merged_obj, obj_to_slot_indices, temp_cloned_mats = _build_temp_merged_export_mesh(
                    context,
                    primary_obj,
                    merge_sources,
                    include_toggles=use_toggles,
                    toggle_groups=scene_cfg.toggle_groups,
                )
                export_mesh_obj = temp_merged_obj
                toggle_resolve_obj = temp_merged_obj
            else:
                export_mesh_obj = primary_obj
                obj_to_slot_indices = {
                    primary_obj.as_pointer(): list(range(len(primary_obj.material_slots))),
                    primary_obj.name: list(range(len(primary_obj.material_slots))),
                }
                toggle_resolve_obj = primary_obj

            mt, arm_o = _build_mesh_target(
                context,
                export_mesh_obj,
                export_work_dir,
                effective_mod_id,
                0,
                shared_tex_ue_paths=shared_tex_ue_paths,
                exported_packed_images=exported_packed_images,
                config_obj_override=primary_obj,
                skip_validate=True,
            )
            mesh_targets.append(mt)
            primary_arm = arm_o

        obj_cfg = primary_obj.uems
        arm_obj = primary_arm
        assert arm_obj is not None

        # EFF-style Toggle Groups (emitted ONLY when include_toggles=True!)
        slot_idx_to_name = (
            {int(m.slot_index): str(m.slot_name) for m in mesh_targets[0].materials if getattr(m, "slot_name", "")}
            if mesh_targets
            else {}
        )
        toggle_groups: List[ToggleGroup] = []
        if use_toggles:
            for gi, g in enumerate(scene_cfg.toggle_groups):
                sync_toggle_group_states_to_members(g)
                states: List[ToggleState] = []
                group_has_any_resolved_slot = False
                for st in g.states:
                    show_slots: List[int] = []
                    hide_slots: List[int] = []
                    for sf in st.slot_flags:
                        indices = resolve_flag_slot_indices(
                            toggle_resolve_obj,
                            sf,
                            obj_to_slot_indices=obj_to_slot_indices,
                        )
                        if indices:
                            group_has_any_resolved_slot = True
                        for idx in indices:
                            if sf.visible:
                                if idx not in show_slots:
                                    show_slots.append(idx)
                            else:
                                if idx not in hide_slots:
                                    hide_slots.append(idx)
                    hide_slots = [x for x in hide_slots if x not in show_slots]
                    all_slot_names = [
                        str(m.slot_name)
                        for m in (mesh_targets[0].materials if mesh_targets else [])
                        if getattr(m, "slot_name", "")
                    ]
                    if all_slot_names and len(all_slot_names) == len(set(all_slot_names)):
                        show_slot_names = [slot_idx_to_name[i] for i in show_slots if i in slot_idx_to_name]
                        hide_slot_names = [slot_idx_to_name[i] for i in hide_slots if i in slot_idx_to_name]
                    else:
                        show_slot_names = []
                        hide_slot_names = []
                    mat_scalar_ov = {}
                    if st.mat_scalar_json.strip():
                        try:
                            mat_scalar_ov = json.loads(st.mat_scalar_json)
                        except Exception:
                            pass
                    states.append(
                        ToggleState(
                            name=st.name,
                            show_slots=show_slots,
                            hide_slots=hide_slots,
                            show_slot_names=show_slot_names,
                            hide_slot_names=hide_slot_names,
                            mat_scalar_overrides=mat_scalar_ov,
                        )
                    )
                if states and group_has_any_resolved_slot:
                    custom_icon_abs = ""
                    raw_ci = (getattr(g, "custom_icon_file", "") or "").strip()
                    if raw_ci:
                        cand_ci = bpy.path.abspath(raw_ci)
                        if os.path.isfile(cand_ci):
                            custom_icon_abs = cand_ci
                    custom_icon_ue = (
                        f"/Game/ModContent/{effective_mod_id}/Icons/IC_Custom_{_slugify_ascii(g.group_id or f'g{gi}')}"
                        if custom_icon_abs
                        else ""
                    )
                    toggle_groups.append(
                        ToggleGroup(
                            group_id=g.group_id or f"group_{gi}",
                            group_name=g.group_name or f"切换组_{gi + 1}",
                            icon_id=g.icon_id or "clothes",
                            ui_style=(getattr(g, "ui_style", "card") or "card"),
                            custom_icon_file=custom_icon_abs,
                            custom_icon_ue_path=custom_icon_ue,
                            hotkey=(g.hotkey or "None").strip() or "None",
                            modifier=g.modifier or "None",
                            default_state=max(0, min(int(g.default_state), len(states) - 1)),
                            states=states,
                        )
                    )

        # Morph Target Sliders (also skipped cleanly in pure NoToggle mode if user disables toggles? Keep if configured on mesh!)
        morph_sliders: List[MorphSliderEntry] = []
        if use_toggles:
            for ms in scene_cfg.morph_sliders:
                if not (ms.morph_name or "").strip():
                    continue
                morph_sliders.append(
                    MorphSliderEntry(
                        morph_name=ms.morph_name.strip(),
                        display_name=(ms.display_name or ms.morph_name).strip(),
                        icon_id=ms.icon_id or "morph",
                        min_value=float(ms.min_value),
                        max_value=float(ms.max_value),
                        default_value=float(ms.default_value),
                    )
                )

        # Physics Config
        phys_chains = [
            PhysicsBoneChain(
                chain_name=ch.chain_name,
                root_bone=ch.root_bone,
                damping=ch.damping,
                stiffness=ch.stiffness,
                radius=ch.radius,
                limit_angle=ch.limit_angle,
                gravity=[0.0, 0.0, ch.gravity_z],
            )
            for ch in scene_cfg.physics_chains
        ]
        phys_cfg = PhysicsConfig(
            mode=scene_cfg.physics_mode,
            original_postprocess_bp=obj_cfg.original_postprocess_bp,
            chains=phys_chains,
        )

        # Custom Animations
        anim_entries: List[CustomAnimEntry] = []
        if use_toggles:
            for a in scene_cfg.custom_anims:
                if not a.action_name:
                    continue
                anim_fbx = os.path.join(export_work_dir, f"anim_{a.anim_id}.fbx")
                export_ue_animation_fbx(context, arm_obj, a.action_name, anim_fbx)
                anim_entries.append(
                    CustomAnimEntry(
                        anim_id=a.anim_id,
                        display_name=a.display_name,
                        fbx_file=anim_fbx,
                        target_ue_path=f"/Game/ModHub/Anims/{effective_mod_id}/AS_{a.anim_id}",
                        replace_original_path=a.replace_original_path,
                        looping=a.looping,
                        play_rate=a.play_rate,
                        blend_in=a.blend_in,
                        blend_out=a.blend_out,
                        hotkey=(a.hotkey or "None").strip() or "None",
                        modifier=a.modifier or "None",
                        upper_body_only=a.upper_body_only,
                    )
                )

        eff_paths = resolve_effective_paths(context)
        baseline_snapshot = {
            "ue_version": str(eff_paths.get("ue_version", "") or ""),
            "meshes": [
                {
                    "target_ue_path": mt.target_ue_path,
                    "skeleton_ue_path": mt.skeleton_ue_path,
                    "slots": [
                        {
                            "slot_index": m.slot_index,
                            "slot_name": m.slot_name,
                            "mode": m.mode,
                            "original_mi_path": m.original_mi_path,
                            "parent_path": m.parent_path,
                        }
                        for m in mt.materials
                    ],
                }
                for mt in mesh_targets
            ],
        }

        manifest = ModManifest(
            game_id=scene_cfg.game_id,
            mod_id=effective_mod_id,
            display_name=scene_cfg.display_name or effective_pak_name,
            author=scene_cfg.author,
            bootstrap_mode=scene_cfg.bootstrap_mode,
            pak_name=effective_pak_name,
            patch_suffix=scene_cfg.patch_suffix,
            meshes=mesh_targets,
            toggle_groups=toggle_groups,
            morph_sliders=morph_sliders,
            physics=phys_cfg,
            custom_anims=anim_entries,
            baseline_snapshot=baseline_snapshot,
        )
        manifest_path = os.path.join(export_work_dir, "mod_manifest.json")
        if scene_cfg.game_id == "SilverPalace":
            from core.manifest_schema import validate_manifest
            errors, _ = validate_manifest(manifest, check_files_exist=False)
            if errors:
                raise ValueError("\n".join(errors))
        manifest.save(manifest_path)
        return manifest_path
    finally:
        if temp_merged_obj is not None and temp_merged_obj.name in bpy.data.objects:
            md = temp_merged_obj.data
            bpy.data.objects.remove(temp_merged_obj, do_unlink=True)
            if md and md.users == 0:
                bpy.data.meshes.remove(md)
        for cm in temp_cloned_mats:
            if cm and cm.users == 0:
                bpy.data.materials.remove(cm)


def run_headless_cook(context, manifest_path: str, export_modhub_base: bool = False) -> Tuple[bool, str]:
    paths = resolve_effective_paths(context)
    bundled_root = str(paths["bundled_root"])
    cook_script = os.path.join(bundled_root, "ue_pipeline", "cook_and_pack.py")
    if not os.path.isfile(cook_script):
        return False, f"内置打包脚本不存在: {cook_script}"

    ue_engine_dir = str(paths["ue_engine_dir"])
    if not ue_engine_dir or not paths["ue_valid"]:
        return (
            False,
            f"未检测到 UE {paths['ue_version']} 引擎目录，请点击右上角齿轮图标在插件首选项中设置 UE 路径。",
        )

    py_exe = get_embedded_python()
    cmd = [
        py_exe,
        cook_script,
        "--manifest",
        manifest_path,
        "--engine-dir",
        ue_engine_dir,
        "--project-dir",
        str(paths["ue_project_dir"]),
        "--output-dir",
        str(paths["output_dir"]),
    ]
    if export_modhub_base:
        cmd.append("--export-modhub-base")

    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    log = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
    if proc.returncode != 0:
        return False, f"打包失败 (rc={proc.returncode}):\n" + log[-1500:]
    return True, f"打包成功！输出目录: {paths['output_dir']}"


def transfer_outline_vertex_color(
    objs: List[bpy.types.Object],
    ref_obj: Optional[bpy.types.Object] = None,
    color_rgb: Tuple[float, float, float] = (0.5, 0.5, 0.5),
    target_alpha: float = 0.5,
    overwrite_rgb: bool = True,
) -> str:
    """Apply or transfer Silver Palace outline vertex color (RGB + Alpha) from a reference game mesh or custom RGBA."""
    rgb = list(color_rgb)
    alpha = float(target_alpha)
    src_note = f"自定义 RGB({rgb[0]:.2f},{rgb[1]:.2f},{rgb[2]:.2f}) A={alpha:.2f}"

    if ref_obj is not None and ref_obj.type == "MESH" and ref_obj.data and len(ref_obj.data.color_attributes) > 0:
        rca = ref_obj.data.color_attributes.get("VERTEXCOLOR") or ref_obj.data.color_attributes[0]
        if len(rca.data) > 0:
            step = max(1, len(rca.data) // 1024)
            samples = [rca.data[i].color for i in range(0, len(rca.data), step)]
            n = float(len(samples))
            rgb = [sum(c[ch] for c in samples) / n for ch in range(3)]
            avg_a = sum(c[3] for c in samples) / n
            alpha = 0.5 if avg_a >= 0.85 else avg_a
            src_note = f"吸取自 '{ref_obj.name}' RGB({rgb[0]:.2f},{rgb[1]:.2f},{rgb[2]:.2f}) A={alpha:.2f}"

    rgba = [float(rgb[0]), float(rgb[1]), float(rgb[2]), float(alpha)]
    updated_meshes = 0
    total_corners = 0
    for obj in objs:
        if obj is None or obj.type != "MESH" or obj.data is None or obj == ref_obj:
            continue
        md = obj.data
        ca = md.color_attributes.get("VERTEXCOLOR") or (md.color_attributes[0] if len(md.color_attributes) > 0 else None)
        if ca is None:
            ca = md.color_attributes.new(name="VERTEXCOLOR", type="BYTE_COLOR", domain="CORNER")
        n = len(ca.data)
        if n == 0:
            continue
        if overwrite_rgb:
            ca.data.foreach_set("color", rgba * n)
        else:
            buf = [0.0] * (n * 4)
            ca.data.foreach_get("color", buf)
            for i in range(3, n * 4, 4):
                buf[i] = alpha
            ca.data.foreach_set("color", buf)
        md.update()
        updated_meshes += 1
        total_corners += n
    if updated_meshes == 0:
        return "没有可更新描边顶点色的目标网格。"
    return f"已更新 {updated_meshes} 个网格描边顶点色（{total_corners} 顶点，{src_note}）。"


def fix_outline_vertex_colors(objs: List[bpy.types.Object], target_alpha: float = 0.5) -> str:
    """Clamp Silver Palace outline vertex-color alpha (A >= 0.85 -> target_alpha) while preserving RGB."""
    fixed_meshes = 0
    fixed_corners = 0
    for obj in objs:
        if obj is None or obj.type != "MESH" or obj.data is None:
            continue
        md = obj.data
        if len(md.color_attributes) == 0:
            ca = md.color_attributes.new(name="VERTEXCOLOR", type="BYTE_COLOR", domain="CORNER")
            n = len(ca.data)
            ca.data.foreach_set("color", [0.5, 0.5, 0.5, float(target_alpha)] * n)
            fixed_meshes += 1
            fixed_corners += n
            continue
        ca = md.color_attributes.get("VERTEXCOLOR") or md.color_attributes[0]
        n = len(ca.data)
        if n == 0:
            continue
        buf = [0.0] * (n * 4)
        ca.data.foreach_get("color", buf)
        changed = 0
        for i in range(3, n * 4, 4):
            if buf[i] >= 0.85:
                buf[i] = float(target_alpha)
                changed += 1
        if changed > 0:
            ca.data.foreach_set("color", buf)
            md.update()
            fixed_meshes += 1
            fixed_corners += changed
    if fixed_meshes == 0:
        return "所选网格描边顶点色均已正常（无 Alpha≥0.85 异常点）。"
    return f"已修复 {fixed_meshes} 个网格的描边顶点色（共 {fixed_corners} 顶点 Alpha -> {target_alpha:.2f}）。"


def post_cook_deploy_and_zip(
    context,
    manifest_path: str,
    exported_modhub: bool = False,
) -> List[str]:
    """Optional post-cook auto-deploy (.ucas before .utoc/.pak) and ZIP packaging."""
    notes: List[str] = []
    s = context.scene.uems
    paths = resolve_effective_paths(context)
    out_dir = str(paths["output_dir"])
    if not os.path.isfile(manifest_path) or not os.path.isdir(out_dir):
        return notes

    with open(manifest_path, "r", encoding="utf-8") as f:
        mf = json.load(f)
    mod_id = mf.get("mod_id") or "custom_mod"
    pak_name = mf.get("pak_name") or mod_id
    patch_suffix = mf.get("patch_suffix") or "9999_P"
    stem = f"{pak_name}_{patch_suffix}" if patch_suffix and not pak_name.endswith(patch_suffix) else pak_name
    trio = [os.path.join(out_dir, stem + ext) for ext in (".ucas", ".utoc", ".pak")]
    if not all(os.path.isfile(p) for p in trio):
        return notes

    # 1. Optional ZIP packaging
    if getattr(s, "export_as_zip", False):
        zp = os.path.join(out_dir, f"{pak_name}.zip")
        with zipfile.ZipFile(zp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for ext in (".pak", ".utoc", ".ucas"):
                fp = os.path.join(out_dir, stem + ext)
                zf.write(fp, arcname=stem + ext)
        notes.append(f"ZIP: {os.path.basename(zp)}")

    # 2. Optional safe auto-deploy to game ~mods (ALWAYS copy .ucas BEFORE .utoc/.pak!)
    if getattr(s, "auto_deploy_to_game", False):
        game_mods_dir = str(paths.get("game_mods_dir", "") or "")
        if not game_mods_dir:
            notes.append("未配置游戏 ~mods 目录（请在插件首选项设置）")
        elif os.path.normcase(os.path.abspath(game_mods_dir)) != os.path.normcase(os.path.abspath(out_dir)):
            dst_dir = os.path.join(game_mods_dir, mod_id)
            os.makedirs(dst_dir, exist_ok=True)
            locked = []
            for fp in trio:  # .ucas first, then .utoc, then .pak
                try:
                    shutil.copy2(fp, os.path.join(dst_dir, os.path.basename(fp)))
                except PermissionError:
                    locked.append(os.path.basename(fp))
                    break
            if locked:
                notes.append(f"游戏运行中文件被占用，请关闭游戏后重试部署 ({locked[0]})")
            else:
                notes.append(f"已安全部署到 ~mods\\{mod_id}")

            if exported_modhub and not locked:
                hub_dst = os.path.join(game_mods_dir, "modhub")
                os.makedirs(hub_dst, exist_ok=True)
                for ext in (".ucas", ".utoc", ".pak"):
                    src_h = os.path.join(out_dir, f"ModHub_Base_9990_P{ext}")
                    if os.path.isfile(src_h):
                        try:
                            shutil.copy2(src_h, os.path.join(hub_dst, os.path.basename(src_h)))
                        except PermissionError:
                            notes.append("ModHub 底座被占用跳过")
                            break

    try:
        arch_dir = archive_mod_sources(context, manifest_path)
        if arch_dir:
            notes.append(f"源档案已存档: _source_archives\\{os.path.basename(arch_dir)}")
    except Exception as exc:
        notes.append(f"源档案存档警告: {exc}")
    return notes


def _copy_to_archive_subdir(src_file: str, archive_dir: str, subdir: str, seen_src: dict) -> str:
    """Copy a local asset file into archive_dir/subdir without collisions; returns relative POSIX path."""
    if not src_file or not os.path.isfile(src_file):
        return ""
    norm = os.path.normcase(os.path.abspath(src_file))
    if norm in seen_src:
        return seen_src[norm]
    sub_abs = os.path.join(archive_dir, subdir)
    os.makedirs(sub_abs, exist_ok=True)
    base = os.path.basename(src_file)
    stem, ext = os.path.splitext(base)
    cand = os.path.join(sub_abs, base)
    idx = 1
    while os.path.exists(cand):
        cand = os.path.join(sub_abs, f"{stem}_{idx}{ext}")
        idx += 1
    shutil.copy2(src_file, cand)
    rel = f"{subdir}/{os.path.basename(cand)}"
    seen_src[norm] = rel
    return rel


def archive_mod_sources(context, manifest_path: str) -> str:
    """Persist portable mod source archive (manifest + FBX + textures + icons + baseline_snapshot.json)."""
    if not os.path.isfile(manifest_path):
        return ""
    ensure_core_importable(context.scene)
    from core.manifest_schema import ModManifest

    paths = resolve_effective_paths(context)
    out_dir = str(paths["output_dir"])
    manifest = ModManifest.load(manifest_path)
    archive_dir = os.path.join(out_dir, "_source_archives", manifest.mod_id or "custom_mod")
    os.makedirs(archive_dir, exist_ok=True)

    archived_dict = manifest.to_dict()
    base_dir = os.path.dirname(os.path.abspath(manifest_path))
    seen: dict = {}

    def _resolve_existing(p: str) -> str:
        if not p:
            return ""
        if os.path.isfile(p):
            return p
        rel_cand = os.path.join(base_dir, p)
        return rel_cand if os.path.isfile(rel_cand) else ""

    for mt in archived_dict.get("meshes", []) or []:
        fbx_src = _resolve_existing(mt.get("fbx_file", ""))
        if fbx_src:
            mt["fbx_file"] = _copy_to_archive_subdir(fbx_src, archive_dir, "meshes", seen)
        for mat in mt.get("materials", []) or []:
            for tex in mat.get("textures", []) or []:
                tsrc = _resolve_existing(tex.get("source_file", ""))
                if tsrc:
                    tex["source_file"] = _copy_to_archive_subdir(tsrc, archive_dir, "textures", seen)

    for grp in archived_dict.get("toggle_groups", []) or []:
        isrc = _resolve_existing(grp.get("custom_icon_file", ""))
        if isrc:
            grp["custom_icon_file"] = _copy_to_archive_subdir(isrc, archive_dir, "icons", seen)

    for ca in archived_dict.get("custom_anims", []) or []:
        asrc = _resolve_existing(ca.get("fbx_file", ""))
        if asrc:
            ca["fbx_file"] = _copy_to_archive_subdir(asrc, archive_dir, "anims", seen)

    archived_dict["source_archive_dir"] = "."
    with open(os.path.join(archive_dir, "mod_manifest.json"), "w", encoding="utf-8") as f:
        json.dump(archived_dict, f, indent=2, ensure_ascii=False)
    if archived_dict.get("baseline_snapshot"):
        with open(os.path.join(archive_dir, "baseline_snapshot.json"), "w", encoding="utf-8") as f:
            json.dump(archived_dict["baseline_snapshot"], f, indent=2, ensure_ascii=False)
    return archive_dir


def resolve_manifest_for_recook(manifest_path: str, work_dir: str) -> str:
    """Resolve relative paths inside an archived/exported mod_manifest.json into a ready-to-cook manifest."""
    abs_mf = os.path.abspath(manifest_path)
    base_dir = os.path.dirname(abs_mf)
    with open(abs_mf, "r", encoding="utf-8") as f:
        data = json.load(f)

    def _to_abs(p: str) -> str:
        if not p:
            return p
        if os.path.isabs(p) and os.path.exists(p):
            return p
        cand = os.path.normpath(os.path.join(base_dir, p))
        return cand if os.path.exists(cand) else p

    for mt in data.get("meshes", []) or []:
        mt["fbx_file"] = _to_abs(mt.get("fbx_file", ""))
        for mat in mt.get("materials", []) or []:
            for tex in mat.get("textures", []) or []:
                tex["source_file"] = _to_abs(tex.get("source_file", ""))
    for grp in data.get("toggle_groups", []) or []:
        grp["custom_icon_file"] = _to_abs(grp.get("custom_icon_file", ""))
    for ca in data.get("custom_anims", []) or []:
        ca["fbx_file"] = _to_abs(ca.get("fbx_file", ""))

    data["source_archive_dir"] = base_dir
    os.makedirs(work_dir, exist_ok=True)
    out_mf = os.path.join(work_dir, f"recook_{data.get('mod_id', 'mod')}_manifest.json")
    with open(out_mf, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    return out_mf
