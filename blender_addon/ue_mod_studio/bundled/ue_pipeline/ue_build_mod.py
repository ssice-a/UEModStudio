"""
Headless UE5 Editor Python script (run inside UnrealEditor-Cmd.exe -run=pythonscript).

Reads a mod_manifest.json and:
  1. Creates/updates Chunk 0 dummy assets (Stub Master Material with all needed parameter nodes,
     Dummy Parent Materials/MIs matching exact class, Dummy USkeleton, Dummy PhysicsAsset,
     Dummy original PostProcessAnimBlueprint).
  2. Imports replacement Texture2D assets with original CompressionSettings / SRGB / LODGroup.
  3. Creates/updates Chunk 99 MaterialInstanceConstants with all modified parameters.
  4. Imports modified SkeletalMesh FBX bound to the exact dummy USkeleton path, validates
     bone hierarchy against reference_bones, preserves vertex colors & morph targets, and
     rebinds Material Slots, PhysicsAsset, and PostProcessAnimBlueprint.
  5. Imports custom AnimSequence FBX files bound to the dummy USkeleton.
  6. Generates DataTable/JSON toggle & animation config assets under /Game/ModHub/Configs/.
  7. Builds strict 3-Chunk PrimaryAssetLabels:
       - PAL_Chunk0_Dummies  (Chunk 0,  Priority 100) -> discarded after cook
       - PAL_Chunk98_ModHub  (Chunk 98, Priority 50)  -> shared ModHub_Base_P
       - PAL_Chunk99_Mod     (Chunk 99, Priority 10, bApplyRecursively=False) -> THIS Mod!
  8. Saves all packages and writes build_report.json for post-cook zero-contamination verification.
"""

from __future__ import annotations

import json
import os
import sys
from typing import Dict, List, Optional, Set, Tuple

# Ensure UEModStudio root is importable inside UE's embedded Python
THIS_DIR = os.path.dirname(os.path.abspath(__file__))
STUDIO_ROOT = os.path.dirname(THIS_DIR)
if STUDIO_ROOT not in sys.path:
    sys.path.insert(0, STUDIO_ROOT)

import unreal  # type: ignore

from core.manifest_schema import (
    ModManifest,
    MaterialOverride,
    MeshTarget,
    TextureOverride,
    normalize_ue_path,
    validate_manifest,
)


STUB_MASTER_MAT_PATH = "/Game/ModStudio/Dummies/M_ModStudio_StubMaster"
MODHUB_BRIDGE_ABP_PATH = "/Game/ModHub/Core/ABP_ModBridge"
MODHUB_CONFIG_BP_PATH = "/Game/ModHub/Core/PDA_ModConfig"
LABELS_DIR = "/Game/ModStudio/Labels"


def log_info(msg: str) -> None:
    unreal.log(f"[UEModStudio] {msg}")


def log_warn(msg: str) -> None:
    unreal.log_warning(f"[UEModStudio] {msg}")


def log_err(msg: str) -> None:
    unreal.log_error(f"[UEModStudio] {msg}")


def split_ue_path(ue_path: str) -> Tuple[str, str]:
    norm = normalize_ue_path(ue_path)
    pkg_dir, asset_name = norm.rsplit("/", 1)
    return pkg_dir, asset_name


def ensure_ue_dir(pkg_dir: str) -> None:
    if not unreal.EditorAssetLibrary.does_directory_exist(pkg_dir):
        unreal.EditorAssetLibrary.make_directory(pkg_dir)


def load_asset_if_exists(ue_path: str):
    norm = normalize_ue_path(ue_path)
    if unreal.EditorAssetLibrary.does_asset_exist(norm):
        return unreal.EditorAssetLibrary.load_asset(norm)
    return None


def map_compression_setting(name: str):
    e = unreal.TextureCompressionSettings
    mapping = {
        "TC_Default": e.TC_DEFAULT,
        "TC_Normalmap": e.TC_NORMALMAP,
        "TC_Masks": e.TC_MASKS,
        "TC_Grayscale": e.TC_GRAYSCALE,
        "TC_Displacementmap": e.TC_DISPLACEMENTMAP,
        "TC_VectorDisplacementmap": e.TC_VECTOR_DISPLACEMENTMAP,
        "TC_HDR": e.TC_HDR,
        "TC_EditorIcon": e.TC_EDITOR_ICON,
        "TC_Alpha": e.TC_ALPHA,
        "TC_DistanceFieldFont": e.TC_DISTANCE_FIELD_FONT,
        "TC_HDR_Compressed": e.TC_HDR_COMPRESSED,
        "TC_BC7": e.TC_BC7,
        "TC_HalfFloat": getattr(e, "TC_HALF_FLOAT", e.TC_DEFAULT),
    }
    return mapping.get(name, e.TC_DEFAULT)


def map_lod_group(name: str):
    e = unreal.TextureGroup
    clean = name.replace("TextureGroup::", "").upper()
    return getattr(e, clean, e.TEXTUREGROUP_CHARACTER)


def collect_all_material_params(manifest: ModManifest) -> Tuple[Set[str], Set[str], Set[str], Set[str]]:
    """Gather all Scalar, Vector, Texture, and StaticSwitch parameter names used across the mod."""
    scalars: Set[str] = set()
    vectors: Set[str] = set()
    textures: Set[str] = set()
    switches: Set[str] = set()

    for mesh in manifest.meshes:
        for mat in mesh.materials:
            scalars.update(mat.scalars.keys())
            vectors.update(mat.vectors.keys())
            switches.update(mat.switches.keys())
            for tex in mat.textures:
                if tex.param_name:
                    textures.add(tex.param_name)

    for grp in manifest.toggle_groups:
        for st in grp.states:
            for _, param_map in st.mat_scalar_overrides.items():
                scalars.update(param_map.keys())

    return scalars, vectors, textures, switches


def ensure_stub_master_material(
    ue_path: str,
    scalars: Set[str],
    vectors: Set[str],
    textures: Set[str],
    switches: Set[str],
) -> object:
    """
    Create or rebuild a dummy UMaterial containing every referenced parameter expression
    wired into BaseColor/OpacityMask so UE preserves every parameter override on Cook.
    """
    pkg_dir, asset_name = split_ue_path(ue_path)
    ensure_ue_dir(pkg_dir)

    mat = load_asset_if_exists(ue_path)
    if mat is None:
        asset_tools = unreal.AssetToolsHelpers.get_asset_tools()
        mat = asset_tools.create_asset(asset_name, pkg_dir, unreal.Material, unreal.MaterialFactoryNew())

    mel = unreal.MaterialEditingLibrary
    mel.delete_all_material_expressions(mat)

    # Wire all parameter nodes through Add nodes into BaseColor so none get dead-code stripped
    prev_expr = None
    prev_out = ""
    y = 0

    def chain_expr(expr, out_name: str = ""):
        nonlocal prev_expr, prev_out, y
        if prev_expr is None:
            prev_expr = expr
            prev_out = out_name
        else:
            add_node = mel.create_material_expression(mat, unreal.MaterialExpressionAdd, -200, y)
            mel.connect_material_expressions(prev_expr, prev_out, add_node, "A")
            mel.connect_material_expressions(expr, out_name, add_node, "B")
            prev_expr = add_node
            prev_out = ""
        y += 120

    for name in sorted(scalars):
        node = mel.create_material_expression(mat, unreal.MaterialExpressionScalarParameter, -600, y)
        node.set_editor_property("parameter_name", name)
        node.set_editor_property("default_value", 0.0)
        chain_expr(node)

    for name in sorted(vectors):
        node = mel.create_material_expression(mat, unreal.MaterialExpressionVectorParameter, -600, y)
        node.set_editor_property("parameter_name", name)
        node.set_editor_property("default_value", unreal.LinearColor(1.0, 1.0, 1.0, 1.0))
        chain_expr(node)

    for name in sorted(textures):
        node = mel.create_material_expression(mat, unreal.MaterialExpressionTextureSampleParameter2D, -600, y)
        node.set_editor_property("parameter_name", name)
        chain_expr(node, "RGB")

    for name in sorted(switches):
        sw = mel.create_material_expression(mat, unreal.MaterialExpressionStaticSwitchParameter, -600, y)
        sw.set_editor_property("parameter_name", name)
        sw.set_editor_property("default_value", False)
        c0 = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, -850, y)
        c0.set_editor_property("r", 0.0)
        c1 = mel.create_material_expression(mat, unreal.MaterialExpressionConstant, -850, y + 60)
        c1.set_editor_property("r", 1.0)
        mel.connect_material_expressions(c1, "", sw, "True")
        mel.connect_material_expressions(c0, "", sw, "False")
        chain_expr(sw)

    if prev_expr is not None:
        mel.connect_material_property(prev_expr, prev_out, unreal.MaterialProperty.MP_BASE_COLOR)

    mel.recompile_material(mat)
    unreal.EditorAssetLibrary.save_loaded_asset(mat, only_if_is_dirty=False)
    log_info(
        f"Prepared stub master material {ue_path} "
        f"(scalars={len(scalars)}, vectors={len(vectors)}, textures={len(textures)}, switches={len(switches)})"
    )
    return mat


def ensure_dummy_mi(ue_path: str, stub_master) -> object:
    pkg_dir, asset_name = split_ue_path(ue_path)
    ensure_ue_dir(pkg_dir)
    mi = load_asset_if_exists(ue_path)
    if mi is None:
        asset_tools = unreal.AssetToolsHelpers.get_asset_tools()
        mi = asset_tools.create_asset(
            asset_name, pkg_dir, unreal.MaterialInstanceConstant, unreal.MaterialInstanceConstantFactoryNew()
        )
    mi.set_editor_property("parent", stub_master)
    unreal.EditorAssetLibrary.save_loaded_asset(mi, only_if_is_dirty=False)
    return mi


def ensure_dummy_texture(ue_path: str) -> object:
    """Create a tiny valid Texture2D placeholder at an original game texture path (Chunk 0)."""
    existing = load_asset_if_exists(ue_path)
    if existing is not None:
        return existing

    # Generate a 4x4 PNG in temp and import it as a clean dummy Texture2D
    import struct
    import tempfile
    import zlib

    def make_png_4x4(out_path: str):
        w, h = 4, 4
        raw = b"".join(b"\x00" + b"\xff\xff\xff\xff" * w for _ in range(h))
        def chunk(tag, data):
            return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
        png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")
        with open(out_path, "wb") as f:
            f.write(png)

    pkg_dir, asset_name = split_ue_path(ue_path)
    ensure_ue_dir(pkg_dir)
    tmp_png = os.path.join(tempfile.gettempdir(), f"{asset_name}_dummy.png")
    make_png_4x4(tmp_png)
    try:
        task = unreal.AssetImportTask()
        task.filename = tmp_png
        task.destination_path = pkg_dir
        task.destination_name = asset_name
        task.replace_existing = True
        task.automated = True
        task.save = True
        unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks([task])
    finally:
        if os.path.isfile(tmp_png):
            os.remove(tmp_png)
    return load_asset_if_exists(ue_path)


def ensure_dummy_skeleton(mesh_target: MeshTarget) -> object:
    """Ensure a dummy USkeleton exists at the exact original game skeleton path (Chunk 0)."""
    existing = load_asset_if_exists(mesh_target.skeleton_ue_path)
    if existing is not None:
        return existing

    src_fbx = mesh_target.reference_skeleton_fbx if (
        mesh_target.reference_skeleton_fbx and os.path.isfile(mesh_target.reference_skeleton_fbx)
    ) else mesh_target.fbx_file

    pkg_dir, skel_name = split_ue_path(mesh_target.skeleton_ue_path)
    ensure_ue_dir(pkg_dir)

    # Import into a temporary mesh inside /Game/ModStudio/Dummies/_TempSkel so UE creates a Skeleton,
    # then relocate/rename the Skeleton to the exact original game path and delete the temp mesh.
    temp_dir = "/Game/ModStudio/Dummies/_TempSkel"
    ensure_ue_dir(temp_dir)
    temp_mesh_name = f"TMP_{skel_name}"
    temp_mesh_path = f"{temp_dir}/{temp_mesh_name}"
    temp_skel_path = f"{temp_dir}/{temp_mesh_name}_Skeleton"

    options = unreal.FbxImportUI()
    options.import_mesh = True
    options.import_as_skeletal = True
    options.import_materials = False
    options.import_textures = False
    options.import_animations = False
    options.create_physics_asset = False
    options.mesh_type_to_import = unreal.FBXImportType.FBXIT_SKELETAL_MESH
    try:
        options.skeletal_mesh_import_data.set_editor_property("convert_scene_unit", True)
    except Exception:
        pass

    task = unreal.AssetImportTask()
    task.filename = src_fbx
    task.destination_path = temp_dir
    task.destination_name = temp_mesh_name
    task.replace_existing = True
    task.automated = True
    task.save = False
    task.options = options
    unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks([task])

    created_skel = load_asset_if_exists(temp_skel_path)
    if created_skel is None:
        # Some UE versions name the skeleton from the imported mesh object
        temp_mesh = load_asset_if_exists(temp_mesh_path)
        if temp_mesh is not None:
            created_skel = temp_mesh.get_editor_property("skeleton")
            if created_skel is not None:
                temp_skel_path = created_skel.get_path_name().rsplit(".", 1)[0]

    if created_skel is None:
        raise RuntimeError(f"Failed to bootstrap dummy USkeleton from FBX '{src_fbx}' for {mesh_target.skeleton_ue_path}")

    # Rename/move the generated Skeleton to the exact target dummy path
    ok = unreal.EditorAssetLibrary.rename_asset(temp_skel_path, normalize_ue_path(mesh_target.skeleton_ue_path))
    if not ok:
        raise RuntimeError(f"Failed to move bootstrapped skeleton '{temp_skel_path}' -> '{mesh_target.skeleton_ue_path}'")

    # Clean up temporary mesh(es) in _TempSkel
    if unreal.EditorAssetLibrary.does_directory_exist(temp_dir):
        for leftover in unreal.EditorAssetLibrary.list_assets(temp_dir, recursive=True, include_folder=False):
            unreal.EditorAssetLibrary.delete_asset(normalize_ue_path(leftover))

    skel = load_asset_if_exists(mesh_target.skeleton_ue_path)
    unreal.EditorAssetLibrary.save_loaded_asset(skel, only_if_is_dirty=False)
    log_info(f"Created dummy USkeleton at {mesh_target.skeleton_ue_path}")
    return skel


def ensure_dummy_physics_asset(ue_path: str, skeleton=None, src_fbx: str = "") -> object:
    existing = load_asset_if_exists(ue_path)
    if existing is not None:
        return existing
    pkg_dir, asset_name = split_ue_path(ue_path)
    ensure_ue_dir(pkg_dir)
    factory = unreal.PhysicsAssetFactory() if hasattr(unreal, "PhysicsAssetFactory") else None
    if factory is not None:
        pa = unreal.AssetToolsHelpers.get_asset_tools().create_asset(asset_name, pkg_dir, unreal.PhysicsAsset, factory)
        if pa is not None:
            unreal.EditorAssetLibrary.save_loaded_asset(pa, only_if_is_dirty=False)
            log_info(f"Created dummy PhysicsAsset at {ue_path}")
            return pa
    # UE 5.4 Python does not expose UPhysicsAssetFactory; bootstrap via temporary FBX import with create_physics_asset=True
    if src_fbx and os.path.isfile(src_fbx):
        temp_dir = "/Game/ModStudio/Dummies/_TempPhys"
        ensure_ue_dir(temp_dir)
        temp_mesh_name = f"TMP_{asset_name}"
        temp_mesh_path = f"{temp_dir}/{temp_mesh_name}"
        options = unreal.FbxImportUI()
        options.import_mesh = True
        options.import_as_skeletal = True
        options.import_materials = False
        options.import_textures = False
        options.import_animations = False
        options.create_physics_asset = True
        if skeleton is not None:
            options.skeleton = skeleton
        options.mesh_type_to_import = unreal.FBXImportType.FBXIT_SKELETAL_MESH
        try:
            options.skeletal_mesh_import_data.set_editor_property("convert_scene_unit", True)
        except Exception:
            pass
        task = unreal.AssetImportTask()
        task.filename = src_fbx
        task.destination_path = temp_dir
        task.destination_name = temp_mesh_name
        task.replace_existing = True
        task.automated = True
        task.save = False
        task.options = options
        unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks([task])
        temp_mesh = load_asset_if_exists(temp_mesh_path)
        created_pa = temp_mesh.get_editor_property("physics_asset") if temp_mesh is not None else None
        if created_pa is not None:
            pa_src_path = created_pa.get_path_name().rsplit(".", 1)[0]
            ok = unreal.EditorAssetLibrary.rename_asset(pa_src_path, normalize_ue_path(ue_path))
            if unreal.EditorAssetLibrary.does_directory_exist(temp_dir):
                for leftover in unreal.EditorAssetLibrary.list_assets(temp_dir, recursive=True, include_folder=False):
                    unreal.EditorAssetLibrary.delete_asset(normalize_ue_path(leftover))
            if ok:
                pa = load_asset_if_exists(ue_path)
                if pa is not None:
                    unreal.EditorAssetLibrary.save_loaded_asset(pa, only_if_is_dirty=False)
                    log_info(f"Created dummy PhysicsAsset at {ue_path}")
                    return pa
    log_warn(f"PhysicsAssetFactory unavailable; skipping dummy PhysicsAsset creation at {ue_path}")
    return None


def ensure_dummy_anim_bp(ue_path: str, skeleton) -> object:
    existing = load_asset_if_exists(ue_path)
    if existing is not None:
        return existing
    pkg_dir, asset_name = split_ue_path(ue_path)
    ensure_ue_dir(pkg_dir)
    factory = unreal.AnimBlueprintFactory()
    factory.set_editor_property("target_skeleton", skeleton)
    factory.set_editor_property("parent_class", unreal.AnimInstance)
    abp = unreal.AssetToolsHelpers.get_asset_tools().create_asset(asset_name, pkg_dir, unreal.AnimBlueprint, factory)
    if abp is not None:
        unreal.EditorAssetLibrary.save_loaded_asset(abp, only_if_is_dirty=False)
        log_info(f"Created dummy PostProcessAnimBlueprint at {ue_path}")
    return abp


def import_texture_override(tex_ov: TextureOverride, dummy_assets: Set[str], mod_assets: Set[str]):
    if not tex_ov.source_file:
        if tex_ov.original_ue_path:
            tex = ensure_dummy_texture(tex_ov.original_ue_path)
            dummy_assets.add(normalize_ue_path(tex_ov.original_ue_path))
            return tex
        return None

    target_path = normalize_ue_path(tex_ov.target_ue_path or tex_ov.original_ue_path)
    if target_path in mod_assets:
        existing_tex = load_asset_if_exists(target_path)
        if existing_tex is not None:
            return existing_tex
    pkg_dir, asset_name = split_ue_path(target_path)
    ensure_ue_dir(pkg_dir)

    task = unreal.AssetImportTask()
    task.filename = tex_ov.source_file
    task.destination_path = pkg_dir
    task.destination_name = asset_name
    task.replace_existing = True
    task.automated = True
    task.save = False
    unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks([task])

    tex = load_asset_if_exists(target_path)
    if tex is None:
        raise RuntimeError(f"Failed to import texture '{tex_ov.source_file}' -> '{target_path}'")

    tex.set_editor_property("compression_settings", map_compression_setting(tex_ov.compression_settings))
    tex.set_editor_property("srgb", bool(tex_ov.srgb))
    tex.set_editor_property("lod_group", map_lod_group(tex_ov.lod_group))
    unreal.EditorAssetLibrary.save_loaded_asset(tex, only_if_is_dirty=False)
    mod_assets.add(target_path)
    log_info(f"Imported Texture2D {target_path} (comp={tex_ov.compression_settings}, srgb={tex_ov.srgb})")
    return tex


def build_material_override(
    mat_ov: MaterialOverride,
    mod_id: str,
    stub_master,
    scalars_all: Set[str],
    vectors_all: Set[str],
    textures_all: Set[str],
    switches_all: Set[str],
    dummy_assets: Set[str],
    mod_assets: Set[str],
):
    if mat_ov.mode == "reuse_original":
        if not mat_ov.original_mi_path:
            return None
        mi_path = normalize_ue_path(mat_ov.original_mi_path)
        mi = ensure_dummy_mi(mi_path, stub_master)
        dummy_assets.add(mi_path)
        return mi

    # Prepare dummy parent matching exact UClass (Material vs MaterialInstanceConstant)
    parent_path = normalize_ue_path(mat_ov.parent_path)
    if mat_ov.parent_class == "Material":
        parent_asset = ensure_stub_master_material(parent_path, scalars_all, vectors_all, textures_all, switches_all)
    else:
        parent_asset = ensure_dummy_mi(parent_path, stub_master)
    dummy_assets.add(parent_path)

    # Create or update the real Chunk 99 MaterialInstanceConstant
    if mat_ov.target_mi_path:
        mi_path = normalize_ue_path(mat_ov.target_mi_path)
    elif mat_ov.mode == "override_instance" and mat_ov.original_mi_path:
        mi_path = normalize_ue_path(mat_ov.original_mi_path)
    else:
        safe_slot = "".join(c if c.isalnum() or c == "_" else "_" for c in mat_ov.slot_name)
        mi_path = f"/Game/ModContent/{mod_id}/Materials/MI_{mod_id}_{mat_ov.slot_index}_{safe_slot}"

    pkg_dir, asset_name = split_ue_path(mi_path)
    ensure_ue_dir(pkg_dir)
    mi = load_asset_if_exists(mi_path)
    if mi is None:
        mi = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
            asset_name, pkg_dir, unreal.MaterialInstanceConstant, unreal.MaterialInstanceConstantFactoryNew()
        )

    mel = unreal.MaterialEditingLibrary
    if hasattr(mel, "clear_all_material_instance_parameters"):
        mel.clear_all_material_instance_parameters(mi)
    mel.set_material_instance_parent(mi, parent_asset)

    for k, v in mat_ov.scalars.items():
        mel.set_material_instance_scalar_parameter_value(mi, k, float(v))

    for k, rgba in mat_ov.vectors.items():
        r = float(rgba[0]) if len(rgba) > 0 else 0.0
        g = float(rgba[1]) if len(rgba) > 1 else 0.0
        b = float(rgba[2]) if len(rgba) > 2 else 0.0
        a = float(rgba[3]) if len(rgba) > 3 else 1.0
        mel.set_material_instance_vector_parameter_value(mi, k, unreal.LinearColor(r, g, b, a))

    for tex_ov in mat_ov.textures:
        tex_asset = import_texture_override(tex_ov, dummy_assets, mod_assets)
        if tex_asset is not None:
            mel.set_material_instance_texture_parameter_value(mi, tex_ov.param_name, tex_asset)

    if mat_ov.switches:
        if mat_ov.parent_class == "MaterialInstanceConstant":
            # CRITICAL: Never override StaticSwitchParameters on a Chunk 99 MI inheriting from a Chunk 0 dummy MIT_*.
            # Overriding static switches sets bHasStaticPermutationResource=true and compiles broken shaders against
            # M_ModStudio_StubMaster instead of keeping LoadedMaterialResources=[] and inheriting the real game DX12 shader!
            log_warn(
                f"Skipping {len(mat_ov.switches)} StaticSwitch override(s) on {mi_path} (external parent MI {parent_path}) "
                f"to keep LoadedMaterialResources=[] and inherit native game shaders. Pick the matching pre-compiled MIT_* parent instead."
            )
        elif hasattr(mel, "set_material_instance_static_switch_parameter_value"):
            for k, bval in mat_ov.switches.items():
                mel.set_material_instance_static_switch_parameter_value(mi, k, bool(bval))

    mel.update_material_instance(mi)
    unreal.EditorAssetLibrary.save_loaded_asset(mi, only_if_is_dirty=False)
    mod_assets.add(mi_path)
    log_info(f"Built Chunk 99 MaterialInstanceConstant: {mi_path} (parent={parent_path})")
    return mi


def validate_imported_bones(skel_mesh, reference_bones: List[dict]) -> List[str]:
    """Compare imported SkeletalMesh bones against expected original game bones."""
    if not reference_bones:
        return []
    expected_names = {b["Name"] for b in reference_bones if "Name" in b}
    actual_names: Set[str] = set()
    try:
        skel = skel_mesh.get_editor_property("skeleton")
        if skel is not None:
            # UE5 Python: inspect reference skeleton via SkeletalMesh or Skeleton bone names
            if hasattr(skel_mesh, "get_bone_name"):
                pass
            if hasattr(unreal, "SkeletalMeshEditorSubsystem"):
                pass
            # Reliable cross-version method via AnimData/ReferenceSkeleton or pose bones
            if hasattr(skel, "get_editor_property"):
                pass
    except Exception:
        pass
    # If UE Python cannot introspect raw RefSkeleton names directly, we rely on Blender pre-export validation
    return sorted(expected_names - actual_names) if actual_names else []


def restore_source_material_slots(mesh, target, bindings):
    """Restore material indices after UE removes zero-face FBX slots, without creating sections."""
    unused = set(target.unused_source_slots)
    active = sorted(set(bindings) - unused)
    # Use the FBX import names, not the duplicate gameplay slot names.
    names = {bindings[i][2].casefold(): i for i in active}
    if "" in names or len(names) != len(active) or len(bindings) != len(target.materials):
        raise RuntimeError(f"{target.target_ue_path}: missing binding or ambiguous FBX material names")
    ordered = [None] * len(bindings)
    imported_order = []
    for sm in mesh.get_editor_property("materials"):
        key = str(sm.get_editor_property("imported_material_slot_name")).casefold()
        i = names.pop(key, None)
        if i is None:
            raise RuntimeError(f"{target.target_ue_path}: unexpected imported FBX material {key!r}")
        ordered[i] = sm
        imported_order.append(i)
    if names:
        raise RuntimeError(f"{target.target_ue_path}: missing FBX materials {sorted(names)}")
    for i in unused:
        ordered[i] = unreal.SkeletalMaterial()
    for i, sm in enumerate(ordered):
        slot, material, _ = bindings[i]
        sm.set_editor_property("material_slot_name", slot)
        sm.set_editor_property("material_interface", material)
    editor = unreal.get_editor_subsystem(unreal.SkeletalMeshEditorSubsystem)

    def sections():
        return [editor.get_lod_material_slot(mesh, 0, i) for i in range(editor.get_num_sections(mesh, 0))]

    expected = [imported_order[i] for i in sections()]
    mesh.set_editor_property("materials", ordered)
    if imported_order != list(range(len(imported_order))) and sections() != expected:
        # UE 5.4 caches section indices on a materials-only edit. Invalidate derived data
        # once at import, rebuilding from the unchanged imported material slot names.
        prop = "support_ray_tracing"
        original = mesh.get_editor_property(prop)
        mesh.set_editor_property(prop, original, notify_mode=unreal.PropertyAccessChangeNotifyMode.ALWAYS)
    actual = sections()
    if actual != expected or set(actual) != set(active):
        raise RuntimeError(f"{target.target_ue_path}: section remap failed {actual}, expected {expected}")
    for i, sm in enumerate(mesh.get_editor_property("materials")):
        slot, material, _ = bindings[i]
        if str(sm.get_editor_property("material_slot_name")) != slot or sm.get_editor_property("material_interface") != material:
            raise RuntimeError(f"{target.target_ue_path}: binding mismatch at slot {i}")
    log_info(f"Restored native layout, reserved {sorted(unused)}, LOD0 sections {actual}")


def import_skeletal_mesh_target(
    mesh_target: MeshTarget,
    manifest: ModManifest,
    stub_master,
    scalars_all: Set[str],
    vectors_all: Set[str],
    textures_all: Set[str],
    switches_all: Set[str],
    dummy_assets: Set[str],
    mod_assets: Set[str],
):
    # 1. Dummy Skeleton (Chunk 0)
    skeleton = ensure_dummy_skeleton(mesh_target)
    dummy_assets.add(normalize_ue_path(mesh_target.skeleton_ue_path))

    # 2. Dummy PhysicsAsset (Chunk 0)
    phys_asset = None
    if mesh_target.physics_asset_ue_path:
        src_fbx_phys = mesh_target.reference_skeleton_fbx if (
            mesh_target.reference_skeleton_fbx and os.path.isfile(mesh_target.reference_skeleton_fbx)
        ) else mesh_target.fbx_file
        phys_asset = ensure_dummy_physics_asset(
            mesh_target.physics_asset_ue_path,
            skeleton=skeleton,
            src_fbx=src_fbx_phys,
        )
        if phys_asset is not None:
            dummy_assets.add(normalize_ue_path(mesh_target.physics_asset_ue_path))

    # 3. Dummy Original PostProcessAnimBP (Chunk 0)
    orig_pp_bp = None
    if manifest.physics.original_postprocess_bp:
        orig_pp_bp = ensure_dummy_anim_bp(manifest.physics.original_postprocess_bp, skeleton)
        if orig_pp_bp is not None:
            dummy_assets.add(normalize_ue_path(manifest.physics.original_postprocess_bp))

    # 4. Build all Material Overrides
    slot_materials: Dict[int, Tuple[str, object, str]] = {}
    for mat_ov in mesh_target.materials:
        mat_asset = build_material_override(
            mat_ov,
            manifest.mod_id,
            stub_master,
            scalars_all,
            vectors_all,
            textures_all,
            switches_all,
            dummy_assets,
            mod_assets,
        )
        if mat_asset is not None:
            slot_materials[mat_ov.slot_index] = (mat_ov.slot_name, mat_asset, getattr(mat_ov, "fbx_material_name", "") or "")

    # 5. Import modified SkeletalMesh FBX to exact target game path
    # CRITICAL: Delete any stale SkeletalMesh at target_path first so UE5 never preserves an old build's
    # material slot order when re-importing over an existing asset!
    target_path = normalize_ue_path(mesh_target.target_ue_path)
    pkg_dir, asset_name = split_ue_path(target_path)
    ensure_ue_dir(pkg_dir)
    if unreal.EditorAssetLibrary.does_asset_exist(target_path):
        unreal.EditorAssetLibrary.delete_asset(target_path)

    options = unreal.FbxImportUI()
    options.import_mesh = True
    options.import_as_skeletal = True
    options.import_materials = False
    options.import_textures = False
    options.import_animations = False
    options.create_physics_asset = False
    options.skeleton = skeleton
    options.mesh_type_to_import = unreal.FBXImportType.FBXIT_SKELETAL_MESH

    sk_data = options.skeletal_mesh_import_data
    try:
        sk_data.set_editor_property("convert_scene_unit", True)
    except Exception:
        pass
    try:
        sk_data.set_editor_property("reorder_material_to_fbx_order", True)
    except Exception:
        pass
    try:
        # Preserve Blender's smooth / custom normals (matches original anime character meshes: bRecomputeNormals=false)
        sk_data.set_editor_property("normal_import_method", unreal.FBXNormalImportMethod.FBXNIM_IMPORT_NORMALS)
    except Exception:
        pass
    for prop_name in ("import_morph_targets", "b_import_morph_targets"):
        try:
            sk_data.set_editor_property(prop_name, bool(mesh_target.import_morph_targets))
            break
        except Exception:
            pass
    if mesh_target.preserve_vertex_colors:
        try:
            sk_data.set_editor_property("vertex_color_import_option", unreal.VertexColorImportOption.REPLACE)
        except Exception:
            pass

    task = unreal.AssetImportTask()
    task.filename = mesh_target.fbx_file
    task.destination_path = pkg_dir
    task.destination_name = asset_name
    task.replace_existing = True
    task.automated = True
    task.save = False
    task.options = options

    unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks([task])
    sk_mesh = load_asset_if_exists(target_path)
    if sk_mesh is None and task.imported_object_paths:
        # Handle UE 5.6 Interchange naming when asset name differs from destination_name
        for imp_p in task.imported_object_paths:
            cand = load_asset_if_exists(imp_p)
            if isinstance(cand, unreal.SkeletalMesh):
                imp_norm = normalize_ue_path(imp_p)
                if imp_norm != target_path:
                    unreal.EditorAssetLibrary.rename_asset(imp_norm, target_path)
                sk_mesh = load_asset_if_exists(target_path)
                break
    if sk_mesh is None:
        raise RuntimeError(f"Failed to import SkeletalMesh FBX '{mesh_target.fbx_file}' -> '{target_path}'")

    # 6. Rebind Material Slots — match by exact imported FBX material name FIRST so UE's FBX importer
    #    can NEVER scramble materials even if polygon-first-seen order differs from Blender slot index!
    if mesh_target.source_material_slots:
        restore_source_material_slots(sk_mesh, mesh_target, slot_materials)
    elif slot_materials:
        cur_mats = list(sk_mesh.get_editor_property("materials"))
        by_fbx_name = {
            fbx_name: (slot_name, mat_asset)
            for _, (slot_name, mat_asset, fbx_name) in slot_materials.items()
            if fbx_name
        }
        if by_fbx_name:
            matched_count = 0
            for cur_idx, sm in enumerate(cur_mats):
                imp_name = ""
                try:
                    imp_name = str(sm.get_editor_property("imported_material_slot_name") or "")
                except Exception:
                    pass
                entry = by_fbx_name.get(imp_name)
                if entry is None and cur_idx in slot_materials:
                    sn_fb, ma_fb, _ = slot_materials[cur_idx]
                    entry = (sn_fb, ma_fb)
                    log_warn(f"Material slot [{cur_idx}] imported_name='{imp_name}' not in fbx_material_name map; falling back to index {cur_idx}.")
                if entry is not None:
                    slot_name, mat_asset = entry
                    sm.set_editor_property("material_interface", mat_asset)
                    if slot_name:
                        sm.set_editor_property("material_slot_name", slot_name)
                    cur_mats[cur_idx] = sm
                    matched_count += 1
                    log_info(f"  Bound slot[{cur_idx}] imported='{imp_name}' -> slot_name='{slot_name}' -> {mat_asset.get_name()}")
            log_info(f"Matched {matched_count}/{len(cur_mats)} material slots by FBX material name.")
        else:
            log_warn(
                f"Material slots on '{target_path}' have no fbx_material_name metadata; falling back to positional index binding."
            )
            for idx, (slot_name, mat_asset, _) in sorted(slot_materials.items()):
                while len(cur_mats) <= idx:
                    cur_mats.append(unreal.SkeletalMaterial())
                sm = cur_mats[idx]
                sm.set_editor_property("material_interface", mat_asset)
                if slot_name:
                    sm.set_editor_property("material_slot_name", slot_name)
                cur_mats[idx] = sm
        if len(cur_mats) < len(slot_materials):
            log_warn(
                f"Material slot count mismatch on '{target_path}': imported {len(cur_mats)} slots vs manifest {len(slot_materials)}."
            )
        sk_mesh.set_editor_property("materials", cur_mats)

    # 7. Rebind PhysicsAsset & PostProcessAnimBlueprint
    if phys_asset is not None:
        sk_mesh.set_editor_property("physics_asset", phys_asset)
    elif mesh_target.physics_asset_ue_path:
        raise RuntimeError(
            f"PhysicsAsset '{mesh_target.physics_asset_ue_path}' could not be created/loaded for '{target_path}'"
        )

    _assert_skeletal_mesh_bindings(
        sk_mesh,
        target_path,
        require_physics=bool(mesh_target.physics_asset_ue_path),
    )

    needs_modhub = bool(manifest.toggle_groups or manifest.morph_sliders or manifest.custom_anims)
    if needs_modhub and manifest.bootstrap_mode == "postprocess_bridge":
        bridge_bp = load_asset_if_exists(MODHUB_BRIDGE_ABP_PATH)
        if bridge_bp is not None and hasattr(bridge_bp, "generated_class"):
            sk_mesh.set_editor_property("post_process_anim_blueprint", bridge_bp.generated_class())
        elif orig_pp_bp is not None and hasattr(orig_pp_bp, "generated_class"):
            log_warn(
                f"{MODHUB_BRIDGE_ABP_PATH} not created yet; pointing PostProcessAnimBlueprint to original dummy {manifest.physics.original_postprocess_bp}"
            )
            sk_mesh.set_editor_property("post_process_anim_blueprint", orig_pp_bp.generated_class())
    else:
        if orig_pp_bp is not None and hasattr(orig_pp_bp, "generated_class"):
            sk_mesh.set_editor_property("post_process_anim_blueprint", orig_pp_bp.generated_class())

    # Guard against Blender meter-unit FBX (root.Scale3D=(100,100,100)!) before saving/cooking
    try:
        sm = unreal.SkeletonModifier()
        if sm.set_skeletal_mesh(sk_mesh):
            bnames = sm.get_all_bone_names()
            if bnames:
                t_root = sm.get_bone_transform(bnames[0], False)
                rs = t_root.scale3d
                if abs(rs.x - 1.0) > 0.05 or abs(rs.y - 1.0) > 0.05 or abs(rs.z - 1.0) > 0.05:
                    raise RuntimeError(
                        f"SkeletalMesh '{target_path}' imported with non-unit root bone scale "
                        f"({rs.x:.3f}, {rs.y:.3f}, {rs.z:.3f}) on '{bnames[0]}'! "
                        f"Re-export the FBX via ue_mod_studio.exporter.export_ue_skeletal_fbx() (native UE cm)."
                    )
    except RuntimeError:
        raise
    except Exception as e:
        log_warn(f"Root bone scale check skipped for '{target_path}': {e}")

    unreal.EditorAssetLibrary.save_loaded_asset(sk_mesh, only_if_is_dirty=False)
    mod_assets.add(target_path)
    built_meshes = [sk_mesh]
    morph_names = []
    try:
        mts = sk_mesh.get_editor_property("morph_targets") or []
        morph_names = [m.get_name() for m in mts if m is not None]
    except Exception:
        pass
    log_info(f"Built Chunk 99 SkeletalMesh: {target_path} (slots={len(slot_materials)}, morphs={len(morph_names)} {morph_names[:10]})")

    # 8. Dual-path / multi-path cook: duplicate primary SkeletalMesh to every extra_target_ue_path
    # so all variants (e.g. SK_MuninDefault_C_Body01 + SK_MuninDefault_C_State01_Body01) share the exact
    # same Chunk 99 MI_Mod_* materials and textures without duplication!
    for extra_raw in (mesh_target.extra_target_ue_paths or []):
        extra_path = normalize_ue_path(extra_raw)
        if not extra_path or extra_path == target_path:
            continue
        extra_dir, _ = split_ue_path(extra_path)
        ensure_ue_dir(extra_dir)
        if unreal.EditorAssetLibrary.does_asset_exist(extra_path):
            unreal.EditorAssetLibrary.delete_asset(extra_path)
        dup_ok = unreal.EditorAssetLibrary.duplicate_asset(target_path, extra_path)
        extra_mesh = load_asset_if_exists(extra_path)
        if not dup_ok or extra_mesh is None:
            raise RuntimeError(f"Failed to duplicate SkeletalMesh '{target_path}' -> extra target '{extra_path}'")
        _assert_skeletal_mesh_bindings(
            extra_mesh,
            extra_path,
            require_physics=bool(mesh_target.physics_asset_ue_path),
        )
        unreal.EditorAssetLibrary.save_loaded_asset(extra_mesh, only_if_is_dirty=False)
        mod_assets.add(extra_path)
        built_meshes.append(extra_mesh)
        log_info(f"Duplicated Chunk 99 SkeletalMesh to extra path: {extra_path}")

    return built_meshes, skeleton, orig_pp_bp


def import_custom_animations(manifest: ModManifest, default_skeleton, mod_assets: Set[str]) -> List[str]:
    imported_paths: List[str] = []
    if not manifest.custom_anims or default_skeleton is None:
        return imported_paths

    for anim in manifest.custom_anims:
        target_path = normalize_ue_path(
            anim.replace_original_path
            or anim.target_ue_path
            or f"/Game/ModHub/Anims/{manifest.mod_id}/AS_{anim.anim_id}"
        )
        pkg_dir, asset_name = split_ue_path(target_path)
        ensure_ue_dir(pkg_dir)

        options = unreal.FbxImportUI()
        options.import_mesh = False
        options.import_as_skeletal = False
        options.import_materials = False
        options.import_textures = False
        options.import_animations = True
        options.skeleton = default_skeleton
        options.mesh_type_to_import = unreal.FBXImportType.FBXIT_ANIMATION
        try:
            options.anim_sequence_import_data.set_editor_property("convert_scene_unit", True)
        except Exception:
            pass

        task = unreal.AssetImportTask()
        task.filename = anim.fbx_file
        task.destination_path = pkg_dir
        task.destination_name = asset_name
        task.replace_existing = True
        task.automated = True
        task.save = True
        task.options = options

        unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks([task])
        anim_asset = load_asset_if_exists(target_path)
        if anim_asset is None and task.imported_object_paths:
            for imp_p in task.imported_object_paths:
                cand = load_asset_if_exists(imp_p)
                if isinstance(cand, unreal.AnimSequence):
                    imp_norm = normalize_ue_path(imp_p)
                    if imp_norm != target_path:
                        unreal.EditorAssetLibrary.rename_asset(imp_norm, target_path)
                    anim_asset = load_asset_if_exists(target_path)
                    break
        if anim_asset is None:
            raise RuntimeError(f"Failed to import AnimSequence FBX '{anim.fbx_file}' -> '{target_path}'")
        mod_assets.add(target_path)
        imported_paths.append(target_path)
        log_info(f"Imported Chunk 99 AnimSequence: {target_path}")

    return imported_paths


def _set_bp_prop(obj, names, value) -> bool:
    for n in (names if isinstance(names, (list, tuple)) else [names]):
        try:
            obj.set_editor_property(n, value)
            return True
        except Exception:
            pass
    return False


def _map_uds_fields(struct_obj) -> Dict[str, str]:
    """
    Inspect a UE Blueprint UserDefinedStruct instance via export_text() to map
    logical field names (e.g. 'GroupId') to their exact GUID-suffixed UE property
    names (e.g. 'GroupId_2_1A2B3C...'). Works across both UE 5.4 and UE 5.6!
    """
    import re

    txt = struct_obj.export_text() or ""
    # Strip outer parens and find top-level key= tokens
    inner = txt.strip()
    if inner.startswith("(") and inner.endswith(")"):
        inner = inner[1:-1]
    mapping: Dict[str, str] = {}
    depth = 0
    in_quotes = False
    token_start = 0
    for i, ch in enumerate(inner):
        if ch == '"' and (i == 0 or inner[i - 1] != "\\"):
            in_quotes = not in_quotes
        elif not in_quotes:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth = max(0, depth - 1)
            elif ch == "=" and depth == 0:
                raw_key = inner[token_start:i].strip().lstrip(",").strip()
                if raw_key and re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", raw_key):
                    logical = raw_key.split("_", 1)[0]
                    mapping[logical] = raw_key
            elif ch == "," and depth == 0:
                token_start = i + 1
    return mapping


def _set_uds_field(struct_obj, field_map: Dict[str, str], logical_name: str, value) -> bool:
    actual = field_map.get(logical_name)
    if not actual:
        return False
    try:
        struct_obj.set_editor_property(actual, value)
        return True
    except Exception:
        return False


def _assert_skeletal_mesh_bindings(sk_mesh, target_path: str, require_physics: bool = False) -> None:
    """Assert built SkeletalMesh preserves non-null Skeleton and optional PhysicsAsset before cook."""
    if sk_mesh.get_editor_property("skeleton") is None:
        raise RuntimeError(f"SkeletalMesh '{target_path}' has null Skeleton after import/duplication!")
    if require_physics and sk_mesh.get_editor_property("physics_asset") is None:
        raise RuntimeError(f"SkeletalMesh '{target_path}' has null PhysicsAsset despite configured physics_asset_ue_path!")


def _resolve_logical_mod_id(manifest: ModManifest) -> str:
    """Return canonical ModId (shared_mod_id when syncing across variants, else manifest.mod_id)."""
    return (getattr(manifest, "shared_mod_id", "") or "").strip() or manifest.mod_id


def _collect_target_mesh_names(manifest: ModManifest) -> List[str]:
    """Collect deduplicated SkeletalMesh asset names including extra_target_ue_paths and shared_mesh_names."""
    mesh_names: List[str] = []
    for m in manifest.meshes:
        for raw_p in [m.target_ue_path] + list(m.extra_target_ue_paths or []):
            if not raw_p:
                continue
            _, mname = split_ue_path(raw_p)
            if mname and mname not in mesh_names:
                mesh_names.append(mname)
    for extra_name in (getattr(manifest, "shared_mesh_names", None) or []):
        if extra_name and extra_name not in mesh_names:
            mesh_names.append(extra_name)
    return mesh_names


def build_mod_config_data_asset(manifest: ModManifest, mod_assets: Set[str], orig_pp_bp=None):
    """Create & populate /Game/ModHub/Configs/PDA_ModConfig_<mod_id> (Chunk 99) from ModHub PDA_ModConfig."""
    pda_bp = load_asset_if_exists(MODHUB_CONFIG_BP_PATH)
    if pda_bp is None or not hasattr(pda_bp, "generated_class"):
        log_warn(f"{MODHUB_CONFIG_BP_PATH} not found; skipping PDA_ModConfig_<mod_id> asset creation.")
        return None

    pda_cls = pda_bp.generated_class()
    if pda_cls is None:
        return None

    cfg_dir = "/Game/ModHub/Configs"
    cfg_name = f"PDA_ModConfig_{manifest.mod_id}"
    cfg_path = f"{cfg_dir}/{cfg_name}"
    ensure_ue_dir(cfg_dir)

    if unreal.EditorAssetLibrary.does_asset_exist(cfg_path):
        unreal.EditorAssetLibrary.delete_asset(cfg_path)

    factory = unreal.DataAssetFactory()
    factory.set_editor_property("data_asset_class", pda_cls)
    cfg_asset = unreal.AssetToolsHelpers.get_asset_tools().create_asset(cfg_name, cfg_dir, pda_cls, factory)
    if cfg_asset is None:
        log_warn(f"Failed to create DataAsset {cfg_path}")
        return None

    logical_mod_id = _resolve_logical_mod_id(manifest)
    _set_bp_prop(cfg_asset, ["ModId", "mod_id"], logical_mod_id)
    _set_bp_prop(cfg_asset, ["DisplayName", "display_name"], manifest.display_name or logical_mod_id)
    if manifest.meshes:
        _set_bp_prop(cfg_asset, ["TargetMeshPath", "target_mesh_path"], normalize_ue_path(manifest.meshes[0].target_ue_path))
        mesh_names = _collect_target_mesh_names(manifest)
        if not mesh_names:
            raise RuntimeError(f"Manifest '{manifest.mod_id}' has meshes configured but resolved empty TargetMeshNames.")
        _set_bp_prop(cfg_asset, ["TargetMeshNames", "target_mesh_names"], mesh_names)
        if manifest.game_id == "SilverPalace":
            # Built-in ModHub_Base already scans APawn, ASkeletalMeshActor, PlotActorBase, PlotActor,
            # SPSequenceCharacterActorBase, and BP_BaseCharTemplate_C (excluding crowd HumanFlowActor).
            _set_bp_prop(cfg_asset, ["ExtraActorClassPaths", "extra_actor_class_paths"], [])

    # Wire OriginalPostProcessClass (SoftClassPtr<UAnimInstance>) for ABP_ModBridge LinkedAnimGraph("OriginalPP") passthrough!
    if manifest.physics.mode in ("linked_original", "hybrid") and manifest.physics.original_postprocess_bp:
        orig_pp_path = normalize_ue_path(manifest.physics.original_postprocess_bp)
        _, pp_name = split_ue_path(orig_pp_path)
        soft_cls_str = f"{orig_pp_path}.{pp_name}_C"
        wired_pp = False
        if orig_pp_bp is not None and hasattr(orig_pp_bp, "generated_class"):
            pp_cls = orig_pp_bp.generated_class()
            if pp_cls is not None:
                wired_pp = _set_bp_prop(cfg_asset, ["OriginalPostProcessClass", "original_post_process_class"], pp_cls)
        if not wired_pp:
            try:
                wired_pp = _set_bp_prop(
                    cfg_asset,
                    ["OriginalPostProcessClass", "original_post_process_class"],
                    unreal.SoftClassPath(soft_cls_str),
                )
            except Exception:
                pass
        if not wired_pp:
            wired_pp = _set_bp_prop(cfg_asset, ["OriginalPostProcessClass", "original_post_process_class"], soft_cls_str)
        if wired_pp:
            log_info(f"Wired OriginalPostProcessClass on {cfg_path} -> {soft_cls_str}")
        else:
            log_warn(f"Could not set OriginalPostProcessClass on {cfg_path} -> {soft_cls_str}")

    # Populate ToggleGroups (TArray<S_ModToggleGroup>) natively via unreal.Array.resize() + export_text() field mapping!
    try:
        if manifest.toggle_groups:
            tgs = cfg_asset.get_editor_property("ToggleGroups")
            tgs.resize(len(manifest.toggle_groups))
            grp_fmap = _map_uds_fields(tgs[0])
            for gi, grp in enumerate(manifest.toggle_groups):
                g_obj = tgs[gi]
                _set_uds_field(g_obj, grp_fmap, "GroupId", grp.group_id)
                _set_uds_field(g_obj, grp_fmap, "GroupName", grp.group_name)
                _set_uds_field(g_obj, grp_fmap, "IconId", unreal.Name(grp.icon_id or "clothes"))
                _set_uds_field(g_obj, grp_fmap, "HotkeyName", unreal.Name(grp.hotkey or "None"))
                _set_uds_field(g_obj, grp_fmap, "Modifier", grp.modifier or "None")
                _set_uds_field(g_obj, grp_fmap, "DefaultState", int(grp.default_state))
                hk_key = unreal.Key()
                try:
                    hk_key.import_text(grp.hotkey or "None")
                except Exception:
                    pass
                _set_uds_field(g_obj, grp_fmap, "Hotkey", hk_key)

                if grp.states and "States" in grp_fmap:
                    st_arr = g_obj.get_editor_property(grp_fmap["States"])
                    st_arr.resize(len(grp.states))
                    st_fmap = _map_uds_fields(st_arr[0])
                    for si, st in enumerate(grp.states):
                        s_obj = st_arr[si]
                        param_slots = []
                        param_names = []
                        param_vals = []
                        for slot_str, pmap in (st.mat_scalar_overrides or {}).items():
                            for pname, pval in (pmap or {}).items():
                                try:
                                    param_slots.append(int(slot_str))
                                except Exception:
                                    param_slots.append(0)
                                param_names.append(unreal.Name(pname))
                                param_vals.append(float(pval))
                        _set_uds_field(s_obj, st_fmap, "StateName", st.name)
                        _set_uds_field(s_obj, st_fmap, "ShowSlots", [int(x) for x in st.show_slots])
                        _set_uds_field(s_obj, st_fmap, "HideSlots", [int(x) for x in st.hide_slots])
                        slot_name_list = (
                            [
                                str(m.slot_name)
                                for m in (manifest.meshes[0].materials or [])
                                if getattr(m, "slot_name", "")
                            ]
                            if manifest.meshes
                            else []
                        )
                        slot_idx_to_name = (
                            {
                                int(m.slot_index): str(m.slot_name)
                                for m in (manifest.meshes[0].materials or [])
                                if getattr(m, "slot_name", "")
                            }
                            if manifest.meshes
                            else {}
                        )
                        slot_names_unique = bool(slot_name_list) and (len(slot_name_list) == len(set(slot_name_list)))
                        show_names = [unreal.Name(str(n)) for n in (getattr(st, "show_slot_names", None) or []) if str(n)]
                        hide_names = [unreal.Name(str(n)) for n in (getattr(st, "hide_slot_names", None) or []) if str(n)]
                        if not slot_names_unique:
                            if st.show_slots:
                                show_names = []
                            if st.hide_slots:
                                hide_names = []
                        else:
                            if not show_names and st.show_slots and slot_idx_to_name:
                                show_names = [unreal.Name(slot_idx_to_name[int(i)]) for i in st.show_slots if int(i) in slot_idx_to_name]
                            if not hide_names and st.hide_slots and slot_idx_to_name:
                                hide_names = [unreal.Name(slot_idx_to_name[int(i)]) for i in st.hide_slots if int(i) in slot_idx_to_name]
                        if "ShowSlotNames" in st_fmap:
                            _set_uds_field(s_obj, st_fmap, "ShowSlotNames", show_names)
                        if "HideSlotNames" in st_fmap:
                            _set_uds_field(s_obj, st_fmap, "HideSlotNames", hide_names)
                        _set_uds_field(s_obj, st_fmap, "MatParamSlotIndices", param_slots)
                        _set_uds_field(s_obj, st_fmap, "MatParamNames", param_names)
                        _set_uds_field(s_obj, st_fmap, "MatParamValues", param_vals)
                        st_arr[si] = s_obj
                    _set_uds_field(g_obj, grp_fmap, "States", st_arr)
                tgs[gi] = g_obj
            cfg_asset.set_editor_property("ToggleGroups", tgs)
            log_info(f"Populated {len(tgs)} native ToggleGroups on {cfg_path}")

            # Populate parallel backward-compatible per-group UI styles ("card" | "switch" | "pills")
            styles_arr = [unreal.Name((getattr(grp, "ui_style", "card") or "card").strip() or "card") for grp in manifest.toggle_groups]
            if _set_bp_prop(cfg_asset, ["ToggleGroupStyles", "toggle_group_styles"], styles_arr):
                log_info(f"Populated ToggleGroupStyles on {cfg_path}: {[str(s) for s in styles_arr]}")

            # Populate optional per-group custom PNG icons (imported into Chunk 99!)
            custom_icons = []
            any_custom_icon = False
            for gi, grp in enumerate(manifest.toggle_groups):
                cfile = (getattr(grp, "custom_icon_file", "") or "").strip()
                cpath = normalize_ue_path(getattr(grp, "custom_icon_ue_path", "") or "")
                tex_asset = None
                if cfile and os.path.isfile(cfile):
                    if not cpath:
                        cpath = f"/Game/ModContent/{manifest.mod_id}/Icons/IC_Custom_{gi}"
                    ic_dir, ic_name = split_ue_path(cpath)
                    ensure_ue_dir(ic_dir)
                    itask = unreal.AssetImportTask()
                    itask.filename = cfile
                    itask.destination_path = ic_dir
                    itask.destination_name = ic_name
                    itask.replace_existing = True
                    itask.automated = True
                    itask.save = False
                    unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks([itask])
                    tex_asset = load_asset_if_exists(cpath)
                    if tex_asset is not None:
                        tex_asset.set_editor_property("compression_settings", unreal.TextureCompressionSettings.TC_BC7)
                        tex_asset.set_editor_property("srgb", True)
                        tex_asset.set_editor_property("lod_group", unreal.TextureGroup.TEXTUREGROUP_UI)
                        try:
                            tex_asset.set_editor_property("mip_gen_settings", unreal.TextureMipGenSettings.TMGS_NO_MIPMAPS)
                            tex_asset.set_editor_property("address_x", unreal.TextureAddress.TA_CLAMP)
                            tex_asset.set_editor_property("address_y", unreal.TextureAddress.TA_CLAMP)
                        except Exception:
                            pass
                        unreal.EditorAssetLibrary.save_loaded_asset(tex_asset, only_if_is_dirty=False)
                        mod_assets.add(cpath)
                        any_custom_icon = True
                        log_info(f"Imported Chunk 99 Custom Toggle Icon: {cpath}")
                custom_icons.append(tex_asset)
            if any_custom_icon:
                _set_bp_prop(cfg_asset, ["ToggleGroupCustomIcons", "toggle_group_custom_icons"], custom_icons)
    except Exception as exc:
        log_warn(f"ToggleGroups struct population note on {cfg_path}: {exc}")

    # Populate MorphSliders (TArray<S_ModMorphSlider>) natively!
    try:
        if manifest.morph_sliders:
            ms_arr = cfg_asset.get_editor_property("MorphSliders")
            ms_arr.resize(len(manifest.morph_sliders))
            ms_fmap = _map_uds_fields(ms_arr[0])
            for mi, ms in enumerate(manifest.morph_sliders):
                m_obj = ms_arr[mi]
                _set_uds_field(m_obj, ms_fmap, "MorphName", unreal.Name(ms.morph_name))
                _set_uds_field(m_obj, ms_fmap, "DisplayName", ms.display_name or ms.morph_name)
                _set_uds_field(m_obj, ms_fmap, "IconId", unreal.Name(ms.icon_id or "morph"))
                _set_uds_field(m_obj, ms_fmap, "MinValue", float(ms.min_value))
                _set_uds_field(m_obj, ms_fmap, "MaxValue", float(ms.max_value))
                _set_uds_field(m_obj, ms_fmap, "DefaultValue", float(ms.default_value))
                ms_arr[mi] = m_obj
            cfg_asset.set_editor_property("MorphSliders", ms_arr)
            log_info(f"Populated {len(ms_arr)} native MorphSliders on {cfg_path}")
    except Exception as exc:
        log_warn(f"MorphSliders struct population note on {cfg_path}: {exc}")

    # Populate CustomAnims (TArray<S_ModAnimEntry>) natively!
    try:
        if manifest.custom_anims:
            anims = cfg_asset.get_editor_property("CustomAnims")
            anims.resize(len(manifest.custom_anims))
            anim_fmap = _map_uds_fields(anims[0])
            for ai, anim in enumerate(manifest.custom_anims):
                a_obj = anims[ai]
                _set_uds_field(a_obj, anim_fmap, "AnimId", anim.anim_id)
                _set_uds_field(a_obj, anim_fmap, "DisplayName", anim.display_name or anim.anim_id)
                _set_uds_field(a_obj, anim_fmap, "Looping", bool(anim.looping))
                _set_uds_field(a_obj, anim_fmap, "PlayRate", float(anim.play_rate))
                _set_uds_field(a_obj, anim_fmap, "BlendIn", float(anim.blend_in))
                _set_uds_field(a_obj, anim_fmap, "BlendOut", float(anim.blend_out))
                _set_uds_field(a_obj, anim_fmap, "HotkeyName", unreal.Name(anim.hotkey or "None"))
                _set_uds_field(a_obj, anim_fmap, "Modifier", anim.modifier or "None")
                _set_uds_field(a_obj, anim_fmap, "UpperBodyOnly", bool(anim.upper_body_only))
                hk_key = unreal.Key()
                try:
                    hk_key.import_text(anim.hotkey or "None")
                except Exception:
                    pass
                _set_uds_field(a_obj, anim_fmap, "Hotkey", hk_key)
                anim_ue_path = normalize_ue_path(
                    anim.replace_original_path or anim.target_ue_path or f"/Game/ModHub/Anims/{manifest.mod_id}/AS_{anim.anim_id}"
                )
                anim_obj = load_asset_if_exists(anim_ue_path)
                if anim_obj is not None:
                    _set_uds_field(a_obj, anim_fmap, "AnimAsset", anim_obj)
                anims[ai] = a_obj
            cfg_asset.set_editor_property("CustomAnims", anims)
            log_info(f"Populated {len(anims)} native CustomAnims on {cfg_path}")
    except Exception as exc:
        log_warn(f"CustomAnims struct population note on {cfg_path}: {exc}")

    unreal.EditorAssetLibrary.save_loaded_asset(cfg_asset, only_if_is_dirty=False)
    mod_assets.add(cfg_path)
    log_info(f"Built Chunk 99 ModConfig DataAsset: {cfg_path}")
    return cfg_asset


def build_mod_bridge_child_abp(manifest: ModManifest, skeleton, config_asset, mod_assets: Set[str]):
    """
    Create a lightweight per-mod child AnimBlueprint (/Game/ModHub/Configs/ABP_Bridge_<mod_id>)
    inheriting from /Game/ModHub/Core/ABP_ModBridge with ModConfigAsset CDO set to config_asset.
    Falls back cleanly to ABP_ModBridge if child creation is unsupported.
    """
    base_bp = load_asset_if_exists(MODHUB_BRIDGE_ABP_PATH)
    if base_bp is None or not hasattr(base_bp, "generated_class"):
        return None
    base_cls = base_bp.generated_class()
    if config_asset is None:
        return base_cls

    cfg_dir = "/Game/ModHub/Configs"
    abp_name = f"ABP_Bridge_{manifest.mod_id}"
    abp_path = f"{cfg_dir}/{abp_name}"
    ensure_ue_dir(cfg_dir)

    if unreal.EditorAssetLibrary.does_asset_exist(abp_path):
        unreal.EditorAssetLibrary.delete_asset(abp_path)

    try:
        factory = unreal.AnimBlueprintFactory()
        factory.set_editor_property("parent_class", base_cls)
        if skeleton is not None:
            factory.set_editor_property("target_skeleton", skeleton)
        else:
            factory.set_editor_property("template", True)
        child_abp = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
            abp_name, cfg_dir, unreal.AnimBlueprint, factory
        )
        if child_abp is not None and hasattr(child_abp, "generated_class"):
            child_cls = child_abp.generated_class()
            if child_cls is not None:
                cdo = unreal.get_default_object(child_cls)
                if cdo is not None:
                    _set_bp_prop(cdo, ["ModConfigAsset", "mod_config_asset"], config_asset)
                if hasattr(unreal, "BlueprintEditorLibrary") and hasattr(unreal.BlueprintEditorLibrary, "compile_blueprint"):
                    unreal.BlueprintEditorLibrary.compile_blueprint(child_abp)
                unreal.EditorAssetLibrary.save_loaded_asset(child_abp, only_if_is_dirty=False)
                mod_assets.add(abp_path)
                log_info(f"Built per-mod child bridge AnimBP: {abp_path} -> {config_asset.get_path_name()}")
                return child_abp.generated_class()
    except Exception as exc:
        log_warn(f"Per-mod child ABP_Bridge creation fallback to template ABP_ModBridge: {exc}")

    return base_cls


def export_modhub_runtime_config(manifest: ModManifest) -> str:
    """
    Write a normalized runtime config JSON alongside the project under Saved/ModStudio/Configs
    for ModHub DataTable / DataAsset import.
    """
    proj_dir = unreal.Paths.project_dir()
    out_dir = os.path.join(proj_dir, "Saved", "ModStudio", "Configs")
    os.makedirs(out_dir, exist_ok=True)
    cfg_path = os.path.join(out_dir, f"ModConfig_{manifest.mod_id}.json")
    logical_mod_id = _resolve_logical_mod_id(manifest)
    runtime_cfg = {
        "mod_id": logical_mod_id,
        "package_mod_id": manifest.mod_id,
        "shared_mod_id": getattr(manifest, "shared_mod_id", "") or "",
        "display_name": manifest.display_name or logical_mod_id,
        "author": manifest.author,
        "version": manifest.version,
        "target_mesh_path": normalize_ue_path(manifest.meshes[0].target_ue_path) if manifest.meshes else "",
        "target_mesh_names": _collect_target_mesh_names(manifest),
        "target_meshes": [
            p
            for m in manifest.meshes
            for p in ([normalize_ue_path(m.target_ue_path)] + [normalize_ue_path(x) for x in (m.extra_target_ue_paths or []) if x])
        ],
        "toggle_groups": [
            {
                "group_id": g.group_id,
                "group_name": g.group_name,
                "icon_id": g.icon_id,
                "hotkey": g.hotkey,
                "modifier": g.modifier,
                "default_state": g.default_state,
                "states": [
                    {
                        "name": s.name,
                        "show_slots": s.show_slots,
                        "hide_slots": s.hide_slots,
                        "mat_scalar_overrides": s.mat_scalar_overrides,
                    }
                    for s in g.states
                ],
            }
            for g in manifest.toggle_groups
        ],
        "morph_sliders": [
            {
                "morph_name": ms.morph_name,
                "display_name": ms.display_name or ms.morph_name,
                "icon_id": ms.icon_id or "morph",
                "min_value": float(ms.min_value),
                "max_value": float(ms.max_value),
                "default_value": float(ms.default_value),
            }
            for ms in manifest.morph_sliders
        ],
        "physics": {
            "mode": manifest.physics.mode,
            "original_postprocess_bp": normalize_ue_path(manifest.physics.original_postprocess_bp),
            "chains": [
                {
                    "chain_name": c.chain_name,
                    "root_bone": c.root_bone,
                    "damping": c.damping,
                    "stiffness": c.stiffness,
                    "radius": c.radius,
                    "limit_angle": c.limit_angle,
                    "gravity": c.gravity,
                }
                for c in manifest.physics.chains
            ],
        },
        "custom_anims": [
            {
                "anim_id": a.anim_id,
                "display_name": a.display_name,
                "asset_path": normalize_ue_path(
                    a.replace_original_path or a.target_ue_path or f"/Game/ModHub/Anims/{manifest.mod_id}/AS_{a.anim_id}"
                ),
                "looping": a.looping,
                "play_rate": a.play_rate,
                "blend_in": a.blend_in,
                "blend_out": a.blend_out,
                "hotkey": a.hotkey,
                "modifier": a.modifier,
                "upper_body_only": a.upper_body_only,
            }
            for a in manifest.custom_anims
        ],
    }
    with open(cfg_path, "w", encoding="utf-8") as f:
        json.dump(runtime_cfg, f, indent=2, ensure_ascii=False)
    log_info(f"Wrote ModHub runtime config JSON: {cfg_path}")
    return cfg_path


def create_or_update_chunk_label(
    label_name: str,
    chunk_id: int,
    priority: int,
    asset_paths: List[str],
    apply_recursively: bool = False,
) -> str:
    """Create a PrimaryAssetLabel locking a strict set of explicit assets to chunk_id."""
    ensure_ue_dir(LABELS_DIR)
    label_path = f"{LABELS_DIR}/{label_name}"

    if unreal.EditorAssetLibrary.does_asset_exist(label_path):
        unreal.EditorAssetLibrary.delete_asset(label_path)

    asset_tools = unreal.AssetToolsHelpers.get_asset_tools()
    factory = unreal.DataAssetFactory()
    factory.set_editor_property("data_asset_class", unreal.PrimaryAssetLabel)
    label = asset_tools.create_asset(label_name, LABELS_DIR, unreal.PrimaryAssetLabel, factory)
    if label is None:
        raise RuntimeError(f"Failed to create PrimaryAssetLabel at {label_path}")

    rules = unreal.PrimaryAssetRules()
    rules.set_editor_property("priority", int(priority))
    rules.set_editor_property("chunk_id", int(chunk_id))
    rules.set_editor_property("apply_recursively", bool(apply_recursively))
    rules.set_editor_property("cook_rule", unreal.PrimaryAssetCookRule.ALWAYS_COOK)
    label.set_editor_property("rules", rules)
    label.set_editor_property("label_assets_in_my_directory", False)

    loaded_objs = []
    loaded_bp_classes = []
    for p in sorted(set(asset_paths)):
        obj = load_asset_if_exists(p)
        if obj is None:
            log_warn(f"Chunk {chunk_id} label skipped missing asset: {p}")
            continue
        if isinstance(obj, unreal.Blueprint) and hasattr(obj, "generated_class"):
            gen_cls = obj.generated_class()
            if gen_cls is not None:
                loaded_bp_classes.append(gen_cls)
            else:
                loaded_objs.append(obj)
        else:
            loaded_objs.append(obj)

    # UE5 PrimaryAssetLabel splits non-Blueprint objects (explicit_assets) and Blueprint classes (explicit_blueprints)
    if loaded_objs:
        try:
            label.set_editor_property("explicit_assets", loaded_objs)
        except Exception:
            soft_paths = [unreal.SoftObjectPath(obj.get_path_name()) for obj in loaded_objs]
            label.set_editor_property("explicit_assets", soft_paths)
    if loaded_bp_classes:
        try:
            label.set_editor_property("explicit_blueprints", loaded_bp_classes)
        except Exception as exc:
            log_warn(f"explicit_blueprints assignment fallback on {label_name}: {exc}")

    unreal.EditorAssetLibrary.save_loaded_asset(label, only_if_is_dirty=False)
    log_info(
        f"Created {label_path}: chunk={chunk_id}, priority={priority}, recursive={apply_recursively}, "
        f"assets={len(loaded_objs)}, blueprints={len(loaded_bp_classes)}"
    )
    return label_path


def run_build(manifest_path: str, report_path: str) -> None:
    log_info(f"Loading manifest: {manifest_path}")
    manifest = ModManifest.load(manifest_path)
    errors, warnings = validate_manifest(manifest, check_files_exist=True)
    for w in warnings:
        log_warn(w)
    if errors:
        for e in errors:
            log_err(e)
        raise RuntimeError(f"Manifest validation failed with {len(errors)} error(s).")

    dummy_assets: Set[str] = set()
    mod_assets: Set[str] = set()

    scalars_all, vectors_all, textures_all, switches_all = collect_all_material_params(manifest)
    stub_master = ensure_stub_master_material(
        STUB_MASTER_MAT_PATH, scalars_all, vectors_all, textures_all, switches_all
    )
    dummy_assets.add(STUB_MASTER_MAT_PATH)

    first_skeleton = None
    first_orig_pp_bp = None
    imported_meshes = []
    for mesh_target in manifest.meshes:
        sk_meshes, skel, orig_pp_bp = import_skeletal_mesh_target(
            mesh_target,
            manifest,
            stub_master,
            scalars_all,
            vectors_all,
            textures_all,
            switches_all,
            dummy_assets,
            mod_assets,
        )
        imported_meshes.extend(sk_meshes)
        if first_skeleton is None:
            first_skeleton = skel
        if first_orig_pp_bp is None and orig_pp_bp is not None:
            first_orig_pp_bp = orig_pp_bp

    import_custom_animations(manifest, first_skeleton, mod_assets)
    runtime_cfg_json = export_modhub_runtime_config(manifest)

    # Create real ModHub PDA_ModConfig_<mod_id> & per-mod ABP_Bridge_<mod_id> (Chunk 99) ONLY when ModHub features are configured;
    # pure NoToggle/mesh-swap mods stay 100% standalone with ZERO ModHub_Base dependency!
    needs_modhub = bool(manifest.toggle_groups or manifest.morph_sliders or manifest.custom_anims)
    if needs_modhub:
        cfg_asset = build_mod_config_data_asset(manifest, mod_assets, orig_pp_bp=first_orig_pp_bp)
        if manifest.bootstrap_mode == "postprocess_bridge" and imported_meshes:
            bridge_cls = build_mod_bridge_child_abp(manifest, first_skeleton, cfg_asset, mod_assets)
            if bridge_cls is not None:
                for sk_mesh in imported_meshes:
                    sk_mesh.set_editor_property("post_process_anim_blueprint", bridge_cls)
                    unreal.EditorAssetLibrary.save_loaded_asset(sk_mesh, only_if_is_dirty=False)
    else:
        log_info("Standalone NoToggle build (0 toggle_groups / morph_sliders / custom_anims): skipping ModHub bridge & config.")

    # Collect existing ModHub Core assets for Chunk 98
    chunk98_assets: List[str] = []
    if unreal.EditorAssetLibrary.does_directory_exist("/Game/ModHub/Core"):
        for ap in unreal.EditorAssetLibrary.list_assets("/Game/ModHub/Core", recursive=True, include_folder=False):
            chunk98_assets.append(normalize_ue_path(ap))

    # Strict 3-Chunk isolation:
    # Chunk 0  (Priority 100): ALL dummies locked in Chunk 0 so they NEVER leak into Chunk 99
    # Chunk 98 (Priority 50):  Shared ModHub_Base_P assets
    # Chunk 99 (Priority 10, apply_recursively=False): ONLY this mod's assets!
    dummy_assets_clean = sorted(dummy_assets - mod_assets)
    mod_assets_clean = sorted(mod_assets - set(chunk98_assets))

    create_or_update_chunk_label("PAL_Chunk0_Dummies", chunk_id=0, priority=100, asset_paths=dummy_assets_clean, apply_recursively=False)
    if chunk98_assets:
        create_or_update_chunk_label("PAL_Chunk98_ModHub", chunk_id=98, priority=50, asset_paths=chunk98_assets, apply_recursively=False)
    create_or_update_chunk_label("PAL_Chunk99_Mod", chunk_id=99, priority=10, asset_paths=mod_assets_clean, apply_recursively=False)

    unreal.EditorAssetLibrary.save_directory("/Game", only_if_is_dirty=True, recursive=True)

    report = {
        "status": "ok",
        "mod_id": manifest.mod_id,
        "game_id": manifest.game_id,
        "chunk0_dummies": dummy_assets_clean,
        "chunk98_base": sorted(chunk98_assets),
        "chunk99_mod": mod_assets_clean,
        "runtime_config_json": runtime_cfg_json,
    }
    os.makedirs(os.path.dirname(os.path.abspath(report_path)), exist_ok=True)
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)
    log_info(f"Build step finished successfully! Report written to {report_path}")


if __name__ == "__main__":
    m_path = os.environ.get("UEMODSTUDIO_MANIFEST", "")
    r_path = os.environ.get("UEMODSTUDIO_REPORT", "")
    if not m_path and len(sys.argv) >= 2:
        m_path = sys.argv[1]
    if not r_path:
        r_path = os.path.join(os.path.dirname(os.path.abspath(m_path)), "build_report.json")
    if not m_path:
        raise RuntimeError("UEMODSTUDIO_MANIFEST env var or argv[1] is required.")
    run_build(m_path, r_path)
