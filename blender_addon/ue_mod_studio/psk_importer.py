"""
One-click FModel PSK/PSKX importer & UE5 normalization pipeline for Blender 4.2 / 5.x.

Features:
  1. Uses installed `io_scene_psk_psa` with UE5-safe settings (`vertex_color_space='LINEAR'`,
     custom normals, extra UVs, shape keys) OR falls back automatically to a zero-dependency
     built-in pure-Python PSK/PSKX reader (so recipients never need extra addons).
  2. Bakes UE centimeter scale cleanly into Blender meter space (`100 cm -> 1.0 m`) with
     `scale=(1,1,1)` applied on BOTH Armature & Mesh (preventing 100x giant exports & broken
     sculpt/edit brushes).
  3. Preserves exact UE Material Slot indices (even duplicate slot names like 9-slot modular meshes).
  4. Automatically discovers sibling FModel sidecar `MI_*.json` files and `.png` textures
     (`BaseMap`, `NormalMap` with DirectX G-flip, `MRA Map` -> Metallic/Roughness, Alpha Clip)
     so imported characters render properly in Blender viewport immediately.
  5. Auto-infers `/Game/...` UE target path, syncs sibling `SK_*.json` / `*_Skeleton.json` if
     present, and populates `obj.uems` metadata + `reference_bones_json`.
"""

from __future__ import annotations

import glob
import json
import os
import struct
from typing import Dict, List, Optional, Tuple

import bpy
from mathutils import Matrix, Quaternion, Vector

from .exporter import find_armature_for_mesh
from .fmodel_sync import (
    ensure_core_importable,
    populate_material_from_parsed_mi,
    sync_object_from_fmodel_json,
)
from .preferences import resolve_effective_paths


# ==================== Built-in Zero-Dependency PSK Reader ====================

def _import_psk_builtin(context, psk_path: str) -> Tuple[bpy.types.Object, Optional[bpy.types.Object]]:
    """Pure-Python PSK/PSKX fallback importer (LINEAR vertex colors, multi-UV, weights, morphs)."""
    with open(psk_path, "rb") as f:
        data = f.read()

    points: List[Tuple[float, float, float]] = []
    wedges: List[Tuple[int, float, float, int]] = []  # (point_idx, u, v, mat_idx)
    faces: List[Tuple[int, int, int, int]] = []       # (w0, w1, w2, mat_idx)
    mat_names: List[str] = []
    vtx_norms: List[Tuple[float, float, float]] = []
    weights_raw: List[Tuple[float, int, int]] = []    # (weight, point_idx, bone_idx)
    vtx_colors: List[Tuple[float, float, float, float]] = []
    extra_uvs: Dict[str, List[Tuple[float, float]]] = {}
    bones_raw: List[Tuple[str, int, Tuple[float, float, float, float], Tuple[float, float, float]]] = []
    morph_infos: List[Tuple[str, int]] = []
    morph_deltas: List[Tuple[Tuple[float, float, float], int]] = []

    pos = 0
    total = len(data)
    while pos + 32 <= total:
        cid_raw, type_flag, dsize, dcount = struct.unpack_from("<20siii", data, pos)
        cid = cid_raw.split(b"\x00", 1)[0].decode("ascii", errors="replace").strip()
        pos += 32
        payload_end = pos + dsize * dcount
        if payload_end > total:
            break

        if cid == "PNTS0000" and dsize == 12:
            points = list(struct.iter_unpack("<3f", data[pos:payload_end]))
        elif cid == "VTXW0000" and dsize == 16:
            # FModel / UE4+ uses uint32 point_idx when count > 65535 or always uint32 in 16-byte wedge
            for i in range(dcount):
                off = pos + i * 16
                p_idx, u, v, mat_idx = struct.unpack_from("<IffB", data, off)
                wedges.append((p_idx, u, v, mat_idx))
        elif cid == "VTXW3200" and dsize == 16:
            for i in range(dcount):
                off = pos + i * 16
                p_idx, u, v, mat_idx = struct.unpack_from("<IffB", data, off)
                wedges.append((p_idx, u, v, mat_idx))
        elif cid == "FACE0000" and dsize == 12:
            for i in range(dcount):
                w0, w1, w2, mat_idx = struct.unpack_from("<HHHB", data, pos + i * 12)
                faces.append((w0, w1, w2, mat_idx))
        elif cid == "FACE3200" and dsize == 18:
            for i in range(dcount):
                w0, w1, w2, mat_idx = struct.unpack_from("<IIIB", data, pos + i * 18)
                faces.append((w0, w1, w2, mat_idx))
        elif cid == "MATT0000" and dsize == 88:
            for i in range(dcount):
                off = pos + i * 88
                mname = data[off : off + 64].split(b"\x00", 1)[0].decode("utf-8", errors="replace").strip()
                mat_names.append(mname or f"Material_{i}")
        elif cid == "VTXNORMS" and dsize == 12:
            vtx_norms = list(struct.iter_unpack("<3f", data[pos:payload_end]))
        elif cid in ("RAWWEIGHTS", "RAWW0000") and dsize == 12:
            weights_raw = list(struct.iter_unpack("<fii", data[pos:payload_end]))
        elif cid == "VERTEXCOLOR" and dsize == 4:
            # Strictly LINEAR [0..1] RGBA (never apply sRGB gamma curve!)
            vtx_colors = [
                (r / 255.0, g / 255.0, b / 255.0, a / 255.0)
                for r, g, b, a in struct.iter_unpack("<4B", data[pos:payload_end])
            ]
        elif cid.startswith("EXTRAUVS") and dsize == 8:
            extra_uvs[cid] = list(struct.iter_unpack("<2f", data[pos:payload_end]))
        elif cid in ("REFSKELT", "REFSKEL2") and dsize == 120:
            for i in range(dcount):
                off = pos + i * 120
                bname = data[off : off + 64].split(b"\x00", 1)[0].decode("utf-8", errors="replace").strip()
                _, _, parent_idx = struct.unpack_from("<3i", data, off + 64)
                qx, qy, qz, qw, px, py, pz = struct.unpack_from("<7f", data, off + 76)
                bones_raw.append((bname or f"Bone_{i}", parent_idx, (qw, qx, qy, qz), (px, py, pz)))
        elif cid == "MRPHINFO" and dsize == 68:
            for i in range(dcount):
                off = pos + i * 68
                mname = data[off : off + 64].split(b"\x00", 1)[0].decode("utf-8", errors="replace").strip()
                vcnt = struct.unpack_from("<i", data, off + 64)[0]
                morph_infos.append((mname or f"Morph_{i}", vcnt))
        elif cid == "MRPHDATA" and dsize == 28:
            for i in range(dcount):
                dx, dy, dz, _, _, _, pidx = struct.unpack_from("<6fI", data, pos + i * 28)
                morph_deltas.append(((dx, dy, dz), pidx))

        pos = payload_end

    if not points or not faces:
        raise RuntimeError(f"PSK file contains no valid geometry: {psk_path}")

    asset_name = os.path.splitext(os.path.basename(psk_path))[0]

    # Build Armature matching io_scene_psk_psa bone math exactly
    arm_obj: Optional[bpy.types.Object] = None
    if bones_raw:
        arm_data = bpy.data.armatures.new(f"SKEL_{asset_name}")
        arm_obj = bpy.data.objects.new(f"SKEL_{asset_name}", arm_data)
        context.collection.objects.link(arm_obj)
        context.view_layer.objects.active = arm_obj
        bpy.ops.object.mode_set(mode="EDIT")

        world_rots: List[Matrix] = []
        world_mats: List[Matrix] = []
        local_rots: List[Quaternion] = []
        parent_indices: List[int] = []

        for idx, (bname, pidx, q_wxyz, loc_xyz) in enumerate(bones_raw):
            pidx_clean = max(0, pidx)
            parent_indices.append(pidx_clean)
            lq = Quaternion(q_wxyz)
            lt = Vector(loc_xyz)
            local_rots.append(lq)
            if idx == 0 and pidx_clean == 0:
                wrot = lq.to_matrix()
                wmat = Matrix.Translation(lt)
            else:
                pr = world_rots[pidx_clean]
                pm = world_mats[pidx_clean]
                wmat = pr.to_4x4()
                t = lt.copy()
                t.rotate(pr)
                wmat.translation = pm.translation + t
                wrot = lq.conjugated().to_matrix()
                wrot.rotate(pr)
            world_rots.append(wrot)
            world_mats.append(wmat)
            arm_data.edit_bones.new(bname)

        for idx, (bname, _, _, _) in enumerate(bones_raw):
            eb = arm_data.edit_bones[bname]
            lq = local_rots[idx].copy()
            if idx == 0 and parent_indices[idx] == 0:
                lq.conjugate()
            else:
                eb.parent = arm_data.edit_bones[parent_indices[idx]]
            eb.tail = Vector((0.0, 3.0, 0.0))
            eb_mat = lq.conjugated()
            eb_mat.rotate(world_mats[idx])
            eb_m4 = eb_mat.to_matrix().to_4x4()
            eb_m4.translation = world_mats[idx].translation
            eb.matrix = eb_m4

        bpy.ops.object.mode_set(mode="OBJECT")

    # Build Mesh
    mesh_data = bpy.data.meshes.new(asset_name)
    mesh_obj = bpy.data.objects.new(asset_name, mesh_data)
    context.collection.objects.link(mesh_obj)

    # Map face wedges to point indices (PSK winding is (w0, w2, w1) in Blender right-handed space)
    if wedges:
        tri_verts = [(wedges[w0][0], wedges[w2][0], wedges[w1][0]) for w0, w1, w2, _ in faces]
    else:
        tri_verts = [(w0, w2, w1) for w0, w1, w2, _ in faces]

    mesh_data.from_pydata(points, [], tri_verts)

    # Preserve exact material slot list (including duplicate material names!)
    for mname in mat_names:
        mat = bpy.data.materials.new(name=mname)
        mat.use_nodes = True
        mesh_data.materials.append(mat)
    for fi, (_, _, _, mat_idx) in enumerate(faces):
        if fi < len(mesh_data.polygons) and mat_idx < len(mesh_data.materials):
            mesh_data.polygons[fi].material_index = mat_idx

    # UV0
    if wedges:
        uv0 = mesh_data.uv_layers.new(name="UVMap")
        uv0_flat: List[float] = []
        for w0, w1, w2, _ in faces:
            for wi in (w0, w2, w1):
                _, u, v, _ = wedges[wi]
                uv0_flat.extend((u, 1.0 - v))
        if len(uv0_flat) == len(mesh_data.loops) * 2:
            uv0.data.foreach_set("uv", uv0_flat)

    # Extra UVs
    for ename, uvarr in sorted(extra_uvs.items()):
        uvl = mesh_data.uv_layers.new(name=ename)
        flat: List[float] = []
        for w0, w1, w2, _ in faces:
            for wi in (w0, w2, w1):
                if wi < len(uvarr):
                    u, v = uvarr[wi]
                    flat.extend((u, 1.0 - v))
                else:
                    flat.extend((0.0, 0.0))
        if len(flat) == len(mesh_data.loops) * 2:
            uvl.data.foreach_set("uv", flat)

    # Vertex Colors (LINEAR)
    if vtx_colors and wedges:
        ca = mesh_data.color_attributes.new(name="VERTEXCOLOR", type="FLOAT_COLOR", domain="CORNER")
        cflat: List[float] = []
        for w0, w1, w2, _ in faces:
            for wi in (w0, w2, w1):
                cflat.extend(vtx_colors[wi] if wi < len(vtx_colors) else (1.0, 1.0, 1.0, 1.0))
        if len(cflat) == len(mesh_data.loops) * 4:
            ca.data.foreach_set("color", cflat)

    # Custom Normals
    mesh_data.polygons.foreach_set("use_smooth", [True] * len(mesh_data.polygons))
    if vtx_norms and len(vtx_norms) == len(points):
        try:
            mesh_data.normals_split_custom_set_from_vertices(vtx_norms)
        except Exception:
            pass

    # Vertex Weights
    if bones_raw and weights_raw:
        vgroups = [mesh_obj.vertex_groups.new(name=bname) for bname, _, _, _ in bones_raw]
        for w, pidx, bidx in weights_raw:
            if 0 <= bidx < len(vgroups) and w > 0.0:
                vgroups[bidx].add([pidx], w, "ADD")

    # MorphTargets / Shape Keys
    if morph_infos and morph_deltas:
        mesh_obj.shape_key_add(name="Basis", from_mix=False)
        cursor = 0
        for mname, vcnt in morph_infos:
            sk = mesh_obj.shape_key_add(name=mname, from_mix=False)
            for d_xyz, pidx in morph_deltas[cursor : cursor + vcnt]:
                if 0 <= pidx < len(sk.data):
                    sk.data[pidx].co.x += d_xyz[0]
                    sk.data[pidx].co.y += d_xyz[1]
                    sk.data[pidx].co.z += d_xyz[2]
            cursor += vcnt

    mesh_data.update()

    if arm_obj is not None:
        mesh_obj.parent = arm_obj
        mod = mesh_obj.modifiers.new(name="Armature", type="ARMATURE")
        mod.object = arm_obj

    return mesh_obj, arm_obj


# ==================== Primary Importer Dispatcher ====================

def import_psk_file_raw(context, psk_path: str) -> Tuple[bpy.types.Object, Optional[bpy.types.Object], str]:
    """Import a PSK/PSKX file via io_scene_psk_psa (preferred, LINEAR colors) or built-in fallback."""
    psk_abs = bpy.path.abspath(psk_path)
    if not os.path.isfile(psk_abs):
        raise FileNotFoundError(f"PSK file not found: {psk_abs}")

    if hasattr(bpy.ops, "psk") and hasattr(bpy.ops.psk, "import_file"):
        before = set(bpy.data.objects)
        res = bpy.ops.psk.import_file(
            filepath=psk_abs,
            scale=1.0,
            bone_length=3.0,
            vertex_color_space="LINEAR",
            should_import_vertex_colors=True,
            should_import_vertex_normals=True,
            should_import_extra_uvs=True,
            should_import_shape_keys=True,
            should_import_materials=True,
        )
        if "FINISHED" in res:
            added = [o for o in bpy.data.objects if o not in before]
            mesh_obj = next((o for o in added if o.type == "MESH"), None)
            arm_obj = next((o for o in added if o.type == "ARMATURE"), None)
            if mesh_obj is not None:
                return mesh_obj, arm_obj, "io_scene_psk_psa"

    mesh_obj, arm_obj = _import_psk_builtin(context, psk_abs)
    return mesh_obj, arm_obj, "builtin_psk"


# ==================== Sidecar Material & Texture Binder ====================

def _find_sidecar_mi_jsons(psk_path: str, content_root: str) -> Dict[str, str]:
    """Build a map of material_stem (lowercase) -> MI_*.json path from sibling Materials/ folders."""
    index: Dict[str, str] = {}
    search_dirs: List[str] = []

    if psk_path and os.path.isfile(psk_path):
        d0 = os.path.dirname(os.path.abspath(psk_path))
        search_dirs.append(d0)
        # Walk up up to 3 folders (e.g. Combat -> Meshes -> Role) and look for Materials/
        cur = d0
        for _ in range(3):
            parent = os.path.dirname(cur)
            if not parent or parent == cur:
                break
            mat_dir = os.path.join(parent, "Materials")
            if os.path.isdir(mat_dir) and mat_dir not in search_dirs:
                search_dirs.append(mat_dir)
            cur = parent

    for sdir in search_dirs:
        for jf in glob.glob(os.path.join(sdir, "**", "*.json"), recursive=True):
            stem = os.path.splitext(os.path.basename(jf))[0].lower()
            if stem not in index:
                index[stem] = jf
    return index


def _setup_blender_material_nodes(mat: bpy.types.Material, pmi, content_root: str) -> int:
    """Wire BaseMap, NormalMap (UE DirectX G-flip), MRA Map, and Alpha Clip onto Principled BSDF."""
    from core.fmodel_parser import resolve_ue_path_to_fmodel_texture_file

    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()

    out = nt.nodes.new("ShaderNodeOutputMaterial")
    out.location = (420, 0)
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (100, 0)
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    # Classify textures by UE shader param name / filename suffix
    base_tex = ""
    normal_tex = ""
    mra_tex = ""
    for pname, ue_tpath in pmi.textures.items():
        fp = resolve_ue_path_to_fmodel_texture_file(ue_tpath, content_root) if content_root else None
        if not fp:
            continue
        pl = pname.lower()
        bl = os.path.basename(fp).lower()
        if not base_tex and (any(k in pl for k in ("basemap", "basecolor", "diffuse", "albedo")) or bl.endswith("_d.png")):
            base_tex = fp
        elif not normal_tex and (any(k in pl for k in ("normal",)) or bl.endswith("_n.png")):
            normal_tex = fp
        elif not mra_tex and (any(k in pl for k in ("mra", "orm", "arm", "mask")) or bl.endswith("_mra.png")):
            mra_tex = fp

    bound = 0
    if base_tex:
        tex_d = nt.nodes.new("ShaderNodeTexImage")
        tex_d.name = "UEMS_BaseMap"
        tex_d.location = (-360, 260)
        tex_d.image = bpy.data.images.load(base_tex, check_existing=True)
        try:
            tex_d.image.colorspace_settings.name = "sRGB"
        except Exception:
            pass
        nt.links.new(tex_d.outputs["Color"], bsdf.inputs["Base Color"])
        if pmi.blend_mode in ("BLEND_Masked", "BLEND_Translucent"):
            if "Alpha" in bsdf.inputs:
                nt.links.new(tex_d.outputs["Alpha"], bsdf.inputs["Alpha"])
            if hasattr(mat, "blend_method"):
                try:
                    mat.blend_method = "CLIP" if pmi.blend_mode == "BLEND_Masked" else "BLEND"
                except Exception:
                    pass
        bound += 1

    if mra_tex:
        tex_m = nt.nodes.new("ShaderNodeTexImage")
        tex_m.name = "UEMS_MRA"
        tex_m.location = (-560, -20)
        tex_m.image = bpy.data.images.load(mra_tex, check_existing=True)
        try:
            tex_m.image.colorspace_settings.name = "Non-Color"
        except Exception:
            pass
        sep = nt.nodes.new("ShaderNodeSeparateColor")
        sep.location = (-220, -20)
        nt.links.new(tex_m.outputs["Color"], sep.inputs["Color"])
        if "Metallic" in bsdf.inputs:
            nt.links.new(sep.outputs["Red"], bsdf.inputs["Metallic"])
        if "Roughness" in bsdf.inputs:
            nt.links.new(sep.outputs["Green"], bsdf.inputs["Roughness"])
        bound += 1

    if normal_tex:
        tex_n = nt.nodes.new("ShaderNodeTexImage")
        tex_n.name = "UEMS_NormalMap"
        tex_n.location = (-740, -340)
        tex_n.image = bpy.data.images.load(normal_tex, check_existing=True)
        try:
            tex_n.image.colorspace_settings.name = "Non-Color"
        except Exception:
            pass
        # UE DirectX normal map -> Blender OpenGL normal map (invert Green channel)
        sep_n = nt.nodes.new("ShaderNodeSeparateColor")
        sep_n.location = (-460, -340)
        inv_g = nt.nodes.new("ShaderNodeMath")
        inv_g.operation = "SUBTRACT"
        inv_g.inputs[0].default_value = 1.0
        inv_g.location = (-300, -360)
        cmb_n = nt.nodes.new("ShaderNodeCombineColor")
        cmb_n.location = (-140, -340)
        nmap = nt.nodes.new("ShaderNodeNormalMap")
        nmap.location = (-10, -340)

        nt.links.new(tex_n.outputs["Color"], sep_n.inputs["Color"])
        nt.links.new(sep_n.outputs["Red"], cmb_n.inputs["Red"])
        nt.links.new(sep_n.outputs["Green"], inv_g.inputs[1])
        nt.links.new(inv_g.outputs["Value"], cmb_n.inputs["Green"])
        nt.links.new(sep_n.outputs["Blue"], cmb_n.inputs["Blue"])
        nt.links.new(cmb_n.outputs["Color"], nmap.inputs["Color"])
        if "Normal" in bsdf.inputs:
            nt.links.new(nmap.outputs["Normal"], bsdf.inputs["Normal"])
        bound += 1

    return bound


# ==================== UE5 Normalization Pipeline ====================

def _apply_clean_meter_scale(context, mesh_obj: bpy.types.Object, arm_obj: Optional[bpy.types.Object]) -> bool:
    """
    Ensure character is in clean Blender meter scale (~1.6m) with scale=(1,1,1) baked into
    BOTH Armature and Mesh (plus ShapeKeys), instead of leaving unapplied 0.01 object scale.
    Returns True if rescaling/baking was performed.
    """
    mesh = mesh_obj.data
    if not mesh or len(mesh.vertices) == 0:
        return False

    zs = [v.co.z for v in mesh.vertices]
    local_height = max(zs) - min(zs)
    arm_has_cm_scale = arm_obj is not None and any(abs(s - 0.01) < 0.002 for s in arm_obj.scale)
    needs_bake = (local_height > 10.0) or arm_has_cm_scale
    if not needs_bake:
        return False

    prev_active = context.view_layer.objects.active
    prev_selected = list(context.selected_objects)

    if context.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")

    try:
        bpy.ops.object.select_all(action="DESELECT")
        if arm_obj is not None:
            # Normalize Armature to exact 0.01 if still 1.0, then apply scale to BOTH Armature & child Mesh
            if abs(arm_obj.scale[0] - 1.0) < 0.01 and local_height > 10.0:
                arm_obj.scale = (0.01, 0.01, 0.01)
            arm_obj.select_set(True)
            mesh_obj.select_set(True)
            context.view_layer.objects.active = arm_obj
            bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
            # Clean bone display for dense UE5 anime skeletons (200-400 bones)
            arm_obj.data.display_type = "STICK"
            arm_obj.show_in_front = True
        else:
            if abs(mesh_obj.scale[0] - 1.0) < 0.01 and local_height > 10.0:
                mesh_obj.scale = (0.01, 0.01, 0.01)
            mesh_obj.select_set(True)
            context.view_layer.objects.active = mesh_obj
            bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    finally:
        bpy.ops.object.select_all(action="DESELECT")
        for o in prev_selected:
            if o.name in bpy.data.objects:
                o.select_set(True)
        if prev_active and prev_active.name in bpy.data.objects:
            context.view_layer.objects.active = prev_active

    return True


def normalize_ue_skeletal_object(
    context,
    mesh_obj: bpy.types.Object,
    arm_obj: Optional[bpy.types.Object] = None,
    psk_path: str = "",
    auto_bind_materials: bool = True,
    auto_sync_json: bool = True,
) -> str:
    """
    Normalize a PSK-imported SkeletalMesh + Armature for UE5 Mod production:
      - Bake cm->m scale cleanly (scale=(1,1,1), height ~1.6m)
      - Tidy object names (strip .001) & Armature stick display
      - Preserve ALL material slot indices (including duplicates!)
      - Auto-bind sidecar MI_*.json parameters & viewport PBR textures
      - Auto-infer /Game/... target path, sync sibling SK_*.json if found, or extract ref bones
    """
    ensure_core_importable(context.scene)
    from core.fmodel_parser import (
        infer_content_root_from_export_file,
        infer_ue_path_from_export_file,
        parse_material_instance_json,
    )

    if mesh_obj is None or mesh_obj.type != "MESH":
        raise ValueError("Target object must be a Mesh.")

    if arm_obj is None:
        arm_obj = find_armature_for_mesh(mesh_obj)

    psk_abs = bpy.path.abspath(psk_path) if psk_path else ""
    clean_name = (
        os.path.splitext(os.path.basename(psk_abs))[0]
        if psk_abs
        else mesh_obj.name.split(".", 1)[0]
    )

    # 1. Bake clean meter scale (100cm -> 1.0m, scale=(1,1,1))
    rescaled = _apply_clean_meter_scale(context, mesh_obj, arm_obj)

    # 2. Clean naming (avoid ugly Mesh.001)
    if arm_obj is not None:
        arm_obj.name = f"SKEL_{clean_name}"
        if arm_obj.data:
            arm_obj.data.name = f"SKEL_{clean_name}"
        mesh_obj.parent = arm_obj
        has_arm_mod = any(m.type == "ARMATURE" and m.object == arm_obj for m in mesh_obj.modifiers)
        if not has_arm_mod:
            mod = mesh_obj.modifiers.new(name="Armature", type="ARMATURE")
            mod.object = arm_obj
    mesh_obj.name = clean_name
    if mesh_obj.data:
        mesh_obj.data.name = clean_name

    # 3. Resolve FModel Content Root & auto-infer UE paths
    paths = resolve_effective_paths(context)
    content_root = infer_content_root_from_export_file(psk_abs) or str(paths.get("fmodel_content_dir", ""))

    cfg = mesh_obj.uems
    cfg.is_configured = True
    cfg.preserve_vertex_colors = len(mesh_obj.data.color_attributes) > 0
    cfg.import_morph_targets = bool(mesh_obj.data.shape_keys and len(mesh_obj.data.shape_keys.key_blocks) > 1)

    inferred_ue = infer_ue_path_from_export_file(psk_abs)
    if inferred_ue:
        cfg.target_ue_path = inferred_ue

    # 4. If sibling SK_*.json (full UE Properties JSON) exists next to PSK or under FModel Content Root, sync it!
    synced_full_json = False
    if auto_sync_json and psk_abs:
        cand_jsons = [os.path.splitext(psk_abs)[0] + ".json"]
        if content_root and inferred_ue and inferred_ue.startswith("/Game/"):
            cand_jsons.append(os.path.join(content_root, *inferred_ue[6:].split("/")) + ".json")
        if inferred_ue:
            from .source_slots import reference_path
            cand_jsons.append(str(reference_path(inferred_ue)))
        for cand_j in cand_jsons:
            if cand_j and os.path.isfile(cand_j):
                try:
                    sync_object_from_fmodel_json(context, mesh_obj, cand_j)
                    synced_full_json = True
                    break
                except Exception:
                    synced_full_json = False

    # 5. Populate reference bones from Armature if not already loaded from Skeleton JSON
    bone_count = 0
    if arm_obj is not None and arm_obj.data:
        bone_count = len(arm_obj.data.bones)
        if not synced_full_json or not cfg.reference_bones_json or cfg.reference_bones_json == "[]":
            name_to_idx = {b.name: idx for idx, b in enumerate(arm_obj.data.bones)}
            ref_bones = [
                {
                    "Name": b.name,
                    "ParentIndex": name_to_idx[b.parent.name] if b.parent else -1,
                }
                for b in arm_obj.data.bones
            ]
            cfg.reference_bones_json = json.dumps(ref_bones, ensure_ascii=False)

        # Auto-infer skeleton UE path if a sibling *_Skeleton.json exists in same folder
        if not cfg.skeleton_ue_path and psk_abs:
            mesh_dir = os.path.dirname(psk_abs)
            skel_jsons = sorted(glob.glob(os.path.join(mesh_dir, "*_Skeleton.json")))
            if skel_jsons:
                cfg.skeleton_ue_path = infer_ue_path_from_export_file(skel_jsons[0])
                cfg.fmodel_skel_json = skel_jsons[0]

    # 6. Guarantee unique per-slot Blender material datablocks (prevents UE FBX importer
    #    from silently merging duplicate-named UE material slots like 9 slots -> 6 slots!),
    #    then auto-bind sibling sidecar MI_*.json params & viewport textures!
    seen_mat_names: Dict[str, int] = {}
    for idx, mslot in enumerate(mesh_obj.material_slots):
        if mslot.material is None:
            m = bpy.data.materials.new(name=f"Slot_{idx}")
            m.use_nodes = True
            mslot.material = m
        base_nm = mslot.material.name.split("__S", 1)[0].split(".", 1)[0]
        if base_nm in seen_mat_names:
            # Clone datablock with unique __S<idx> suffix so FBX & UE preserve exact slot index!
            dup_mat = mslot.material.copy()
            dup_mat.name = f"{base_nm}__S{idx:02d}"
            dup_mat["_uems_auto_wired"] = False
            mslot.material = dup_mat
        else:
            seen_mat_names[base_nm] = idx

    mi_bound_count = 0
    tex_bound_total = 0
    if auto_bind_materials:
        mi_index = _find_sidecar_mi_jsons(psk_abs, content_root)
        parsed_cache: Dict[str, object] = {}

        for idx, mslot in enumerate(mesh_obj.material_slots):
            mat = mslot.material
            if mat is None:
                continue
            raw_mat_name = mat.name or mslot.name or f"Slot_{idx}"
            base_mat_name = raw_mat_name.split("__S", 1)[0].split(".", 1)[0]

            mcfg = mat.uems
            if not mcfg.slot_name:
                mcfg.slot_name = base_mat_name

            mi_json_path = mi_index.get(base_mat_name.lower())
            if mi_json_path:
                pmi = parsed_cache.get(mi_json_path)
                if pmi is None:
                    try:
                        pmi = parse_material_instance_json(mi_json_path)
                        parsed_cache[mi_json_path] = pmi
                    except Exception:
                        pmi = None

                if pmi is not None:
                    mi_bound_count += 1
                    if not synced_full_json or not mcfg.is_configured:
                        populate_material_from_parsed_mi(
                            mat,
                            pmi,
                            content_root=content_root,
                            slot_name=mcfg.slot_name or base_mat_name,
                            original_mi_path=mcfg.original_mi_path or pmi.package_path,
                            preserve_existing_overrides=True,
                        )
                    # Wire real viewport textures on the Blender material (only once per material datablock)
                    if not mat.get("_uems_auto_wired"):
                        tex_bound_total += _setup_blender_material_nodes(mat, pmi, content_root)
                        mat["_uems_auto_wired"] = True

    if context.scene.uems.game_id == "SilverPalace":
        if not synced_full_json and inferred_ue and os.path.isfile(psk_abs):
            from .source_slots import remember_psk
            remember_psk(mesh_obj, psk_abs)
        # A similarly named State mesh is not proof of a matching slot layout.
        # Leave extra targets to explicit author configuration.
    elif cfg.target_ue_path and not cfg.extra_target_ue_paths:
        if "_C_State01_Body01" in cfg.target_ue_path:
            cfg.extra_target_ue_paths = cfg.target_ue_path.replace("_C_State01_Body01", "_C_Body01")
        elif "_C_Body01" in cfg.target_ue_path:
            cfg.extra_target_ue_paths = cfg.target_ue_path.replace("_C_Body01", "_C_State01_Body01")

    zs_after = [v.co.z for v in mesh_obj.data.vertices]
    h_after = (max(zs_after) - min(zs_after)) if zs_after else 0.0
    uv_cnt = len(mesh_obj.data.uv_layers)
    vc_cnt = len(mesh_obj.data.color_attributes)

    # Set active object to Mesh for immediate editing/sync
    context.view_layer.objects.active = mesh_obj
    return (
        f"规范化完成 '{clean_name}': 高 {h_after:.2f}m ({'已烘焙cm->m' if rescaled else '尺寸已合规'}), "
        f"{bone_count} 骨, {len(mesh_obj.material_slots)} 材质槽 (绑定 {mi_bound_count} 个MI / {tex_bound_total} 张贴图), "
        f"{uv_cnt} UV, {vc_cnt} 线性顶点色"
        + (" [已自动同步 SK JSON]" if synced_full_json else "")
    )


def import_and_normalize_psk(
    context,
    psk_path: str,
    auto_bind_materials: bool = True,
    auto_sync_json: bool = True,
) -> Tuple[bpy.types.Object, str]:
    mesh_obj, arm_obj, backend = import_psk_file_raw(context, psk_path)
    summary = normalize_ue_skeletal_object(
        context,
        mesh_obj,
        arm_obj=arm_obj,
        psk_path=psk_path,
        auto_bind_materials=auto_bind_materials,
        auto_sync_json=auto_sync_json,
    )
    return mesh_obj, f"[{backend}] {summary}"
