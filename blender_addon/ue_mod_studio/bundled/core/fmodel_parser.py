"""Parser for FModel exported JSON metadata (both raw UE Properties list JSON and Material export dict JSON)."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .manifest_schema import normalize_ue_path


def infer_ue_path_from_export_file(file_path: str) -> str:
    """
    Infer a '/Game/...' UE package path from an FModel exported file path such as:
      'D:\\FModel\\Output\\Exports\\SilverPalace\\Content\\ArtRes\\...\\SK_Foo.psk'
    Returns '' if no 'Content' segment is present.
    """
    if not file_path:
        return ""
    norm = os.path.normpath(file_path)
    parts = norm.split(os.sep)
    # Use the LAST 'Content' directory segment to handle nested game folders cleanly
    content_idx = -1
    for i, part in enumerate(parts):
        if part.lower() == "content":
            content_idx = i
    if content_idx < 0 or content_idx + 1 >= len(parts):
        return ""
    rel_parts = parts[content_idx + 1 :]
    rel_parts[-1] = os.path.splitext(rel_parts[-1])[0]
    return normalize_ue_path("/Game/" + "/".join(rel_parts))


def infer_content_root_from_export_file(file_path: str) -> str:
    """Given '...\\<Game>\\Content\\ArtRes\\...', return '...\\<Game>\\Content'."""
    if not file_path:
        return ""
    norm = os.path.normpath(file_path)
    parts = norm.split(os.sep)
    content_idx = -1
    for i, part in enumerate(parts):
        if part.lower() == "content":
            content_idx = i
    if content_idx < 0:
        return ""
    # Reconstruct path preserving Windows drive root (e.g. 'F:')
    head = parts[: content_idx + 1]
    if head and head[0].endswith(":"):
        head[0] = head[0] + os.sep
    return os.path.normpath(os.path.join(*head))


def _extract_obj_ref(ref: Any) -> Tuple[str, str]:
    """Extract (object_class, normalized_ue_path) from an FModel ObjectName/ObjectPath dict."""
    if not isinstance(ref, dict):
        return "", ""
    obj_name = ref.get("ObjectName", "") or ""
    obj_path = ref.get("ObjectPath", "") or ""
    obj_class = ""
    if "'" in obj_name:
        obj_class = obj_name.split("'", 1)[0]
    return obj_class, normalize_ue_path(obj_path)


def _strip_enum_prefix(val: Optional[str], default: str) -> str:
    if not val or not isinstance(val, str):
        return default
    if "::" in val:
        return val.split("::", 1)[1]
    return val


@dataclass
class ParsedMaterialSlot:
    slot_index: int
    slot_name: str
    material_class: str
    material_path: str


@dataclass
class ParsedSkeletalMesh:
    name: str
    package_path: str
    skeleton_path: str = ""
    physics_asset_path: str = ""
    postprocess_bp_path: str = ""
    has_vertex_colors: bool = True
    lod_count: int = 1
    morph_targets: List[str] = field(default_factory=list)
    material_slots: List[ParsedMaterialSlot] = field(default_factory=list)


@dataclass
class ParsedSkeleton:
    name: str
    package_path: str
    bones: List[Dict[str, Any]] = field(default_factory=list)  # [{'Name': ..., 'ParentIndex': ...}]


@dataclass
class ParsedMaterialInstance:
    name: str
    package_path: str
    parent_class: str = "MaterialInstanceConstant"
    parent_path: str = ""
    blend_mode: str = ""
    shading_model: str = ""
    scalars: Dict[str, float] = field(default_factory=dict)
    vectors: Dict[str, List[float]] = field(default_factory=dict)
    switches: Dict[str, bool] = field(default_factory=dict)
    textures: Dict[str, str] = field(default_factory=dict)  # param_name -> normalized UE path
    outline_overlay_path: str = ""


@dataclass
class ParsedTexture:
    name: str
    package_path: str
    compression_settings: str = "TC_Default"
    lod_group: str = "TEXTUREGROUP_Character"
    srgb: bool = True
    pixel_format: str = ""
    size_x: int = 0
    size_y: int = 0


def parse_skeletal_mesh_json(json_path: str) -> ParsedSkeletalMesh:
    with open(json_path, "r", encoding="utf-8") as f:
        raw = json.load(f)

    if not isinstance(raw, list):
        raise ValueError(f"Expected FModel asset JSON list in {json_path}")

    morphs: List[str] = []
    mesh_obj: Optional[dict] = None
    for item in raw:
        if not isinstance(item, dict):
            continue
        t = item.get("Type")
        if t == "MorphTarget" and item.get("Name"):
            morphs.append(item["Name"])
        elif t == "SkeletalMesh":
            mesh_obj = item

    if mesh_obj is None:
        raise ValueError(f"No SkeletalMesh export found in {json_path}")

    props = mesh_obj.get("Properties", {}) or {}
    _, skel_path = _extract_obj_ref(props.get("Skeleton"))
    _, phys_path = _extract_obj_ref(props.get("PhysicsAsset"))
    _, pp_path = _extract_obj_ref(props.get("PostProcessAnimBlueprint"))

    # Materials can appear top-level as 'SkeletalMaterials' or inside Properties as 'Materials'
    raw_mats = mesh_obj.get("SkeletalMaterials") or props.get("Materials") or []
    slots: List[ParsedMaterialSlot] = []
    for idx, entry in enumerate(raw_mats):
        if not isinstance(entry, dict):
            continue
        slot_name = entry.get("MaterialSlotName") or entry.get("ImportedMaterialSlotName") or f"Slot_{idx}"
        mat_ref = entry.get("Material") or entry.get("MaterialInterface")
        m_cls, m_path = _extract_obj_ref(mat_ref)
        slots.append(
            ParsedMaterialSlot(
                slot_index=idx,
                slot_name=str(slot_name),
                material_class=m_cls or "MaterialInstanceConstant",
                material_path=m_path,
            )
        )

    # Also collect MorphTargets referenced in Properties if not listed as separate exports
    if not morphs and isinstance(props.get("MorphTargets"), list):
        for mt in props["MorphTargets"]:
            if isinstance(mt, dict) and mt.get("ObjectName"):
                oname = mt["ObjectName"]
                if "'" in oname:
                    oname = oname.split("'", 1)[1].rstrip("'")
                morphs.append(oname)

    lod_info = props.get("LODInfo") or mesh_obj.get("LODModels") or []
    pkg_path = normalize_ue_path(mesh_obj.get("Package") or "")

    return ParsedSkeletalMesh(
        name=mesh_obj.get("Name", os.path.splitext(os.path.basename(json_path))[0]),
        package_path=pkg_path,
        skeleton_path=skel_path,
        physics_asset_path=phys_path,
        postprocess_bp_path=pp_path,
        has_vertex_colors=bool(props.get("bHasVertexColors", True)),
        lod_count=max(1, len(lod_info)),
        morph_targets=morphs,
        material_slots=slots,
    )


def parse_skeleton_json(json_path: str) -> ParsedSkeleton:
    with open(json_path, "r", encoding="utf-8") as f:
        raw = json.load(f)

    if not isinstance(raw, list):
        raise ValueError(f"Expected FModel asset JSON list in {json_path}")

    skel_obj = next((x for x in raw if isinstance(x, dict) and x.get("Type") == "Skeleton"), None)
    if skel_obj is None:
        raise ValueError(f"No Skeleton export found in {json_path}")

    ref_skel = skel_obj.get("ReferenceSkeleton", {}) or {}
    bones = []
    for b in ref_skel.get("FinalRefBoneInfo", []) or []:
        if isinstance(b, dict) and "Name" in b:
            bones.append({"Name": str(b["Name"]), "ParentIndex": int(b.get("ParentIndex", -1))})

    return ParsedSkeleton(
        name=skel_obj.get("Name", os.path.splitext(os.path.basename(json_path))[0]),
        package_path=normalize_ue_path(skel_obj.get("Package") or ""),
        bones=bones,
    )


def parse_material_instance_json(json_path: str) -> ParsedMaterialInstance:
    """Parse BOTH raw UE MaterialInstanceConstant JSON (list) and FModel sidecar material JSON (dict)."""
    with open(json_path, "r", encoding="utf-8") as f:
        raw = json.load(f)

    fallback_name = os.path.splitext(os.path.basename(json_path))[0]

    # Case 1: FModel sidecar material dict JSON:
    #   - Legacy FModel: {"Textures": {"k": "/Game/..."}, "Parameters": {"Scalars": ..., "Colors": ..., "Switches": ..., "Properties": ...}}
    #   - FModel 4.4.4+: {"Textures": {"k": {"ObjectName": ..., "ObjectPath": ...}}, "Scalars": ..., "Colors": ..., "Switches": ..., "Properties": ...}
    if isinstance(raw, dict):
        params = raw.get("Parameters") if isinstance(raw.get("Parameters"), dict) else raw
        scalars: Dict[str, float] = {}
        for k, v in (params.get("Scalars") or raw.get("Scalars") or {}).items():
            try:
                scalars[str(k)] = float(v)
            except (TypeError, ValueError):
                pass

        vectors: Dict[str, List[float]] = {}
        for k, v in (params.get("Colors") or raw.get("Colors") or {}).items():
            if isinstance(v, dict):
                vectors[str(k)] = [
                    float(v.get("R", 0.0)),
                    float(v.get("G", 0.0)),
                    float(v.get("B", 0.0)),
                    float(v.get("A", 1.0)),
                ]

        switches: Dict[str, bool] = {}
        for k, v in (params.get("Switches") or raw.get("Switches") or {}).items():
            switches[str(k)] = bool(v)

        textures: Dict[str, str] = {}
        raw_tex = raw.get("Textures") or {}
        # Collect real shader param names first, skipping FModel preview aliases (PM_*) and raw asset-name echoes (T_*)
        asset_name_keys = set()
        for k, v in raw_tex.items():
            tpath = ""
            if isinstance(v, str):
                tpath = normalize_ue_path(v)
            elif isinstance(v, dict):
                _, tpath = _extract_obj_ref(v)
            if not tpath:
                continue
            asset_base = tpath.rsplit("/", 1)[-1]
            if k == asset_base:
                asset_name_keys.add(k)
        for k, v in raw_tex.items():
            if k.startswith("PM_") or k in asset_name_keys:
                continue
            tpath = ""
            if isinstance(v, str):
                tpath = normalize_ue_path(v)
            elif isinstance(v, dict):
                _, tpath = _extract_obj_ref(v)
            if tpath:
                textures[str(k)] = tpath
        # Fallback if all keys were raw asset names
        if not textures:
            for k, v in raw_tex.items():
                if k.startswith("PM_"):
                    continue
                tpath = normalize_ue_path(v) if isinstance(v, str) else _extract_obj_ref(v)[1]
                if tpath:
                    textures[str(k)] = tpath

        props = (params.get("Properties") if isinstance(params.get("Properties"), dict) else None) or (
            raw.get("Properties") if isinstance(raw.get("Properties"), dict) else {}
        )
        bpo = props.get("BasePropertyOverrides", {}) or {}
        _, outline_path = _extract_obj_ref(props.get("OutlineOverlayMaterial"))
        inferred_pkg = infer_ue_path_from_export_file(json_path)

        return ParsedMaterialInstance(
            name=fallback_name,
            package_path=inferred_pkg,
            parent_class="MaterialInstanceConstant",
            parent_path="",
            blend_mode=_strip_enum_prefix(bpo.get("BlendMode"), ""),
            shading_model=_strip_enum_prefix(bpo.get("ShadingModel"), ""),
            scalars=scalars,
            vectors=vectors,
            switches=switches,
            textures=textures,
            outline_overlay_path=outline_path,
        )

    # Case 2: Raw UE Properties JSON list
    if isinstance(raw, list):
        mi_obj = next(
            (x for x in raw if isinstance(x, dict) and x.get("Type") in ("MaterialInstanceConstant", "Material")),
            None,
        )
        if mi_obj is None:
            raise ValueError(f"No MaterialInstanceConstant export found in {json_path}")

        props = mi_obj.get("Properties", {}) or {}
        parent_cls, parent_path = _extract_obj_ref(props.get("Parent"))
        _, outline_path = _extract_obj_ref(props.get("OutlineOverlayMaterial"))
        bpo = props.get("BasePropertyOverrides", {}) or {}

        scalars = {}
        for entry in props.get("ScalarParameterValues") or []:
            pname = (entry.get("ParameterInfo") or {}).get("Name") or entry.get("ParameterName")
            if pname is not None and "ParameterValue" in entry:
                scalars[str(pname)] = float(entry["ParameterValue"])

        vectors = {}
        for entry in props.get("VectorParameterValues") or []:
            pname = (entry.get("ParameterInfo") or {}).get("Name") or entry.get("ParameterName")
            val = entry.get("ParameterValue")
            if pname is not None and isinstance(val, dict):
                vectors[str(pname)] = [
                    float(val.get("R", 0.0)),
                    float(val.get("G", 0.0)),
                    float(val.get("B", 0.0)),
                    float(val.get("A", 1.0)),
                ]

        textures = {}
        for entry in props.get("TextureParameterValues") or []:
            pname = (entry.get("ParameterInfo") or {}).get("Name") or entry.get("ParameterName")
            _, tpath = _extract_obj_ref(entry.get("ParameterValue"))
            if pname is not None and tpath:
                textures[str(pname)] = tpath

        switches = {}
        sp = props.get("StaticParametersRuntime") or props.get("StaticParameters") or {}
        for entry in sp.get("StaticSwitchParameters") or []:
            pname = (entry.get("ParameterInfo") or {}).get("Name") or entry.get("ParameterName")
            if pname is not None and "Value" in entry:
                switches[str(pname)] = bool(entry["Value"])

        return ParsedMaterialInstance(
            name=mi_obj.get("Name", fallback_name),
            package_path=normalize_ue_path(mi_obj.get("Package") or ""),
            parent_class=parent_cls or "MaterialInstanceConstant",
            parent_path=parent_path,
            blend_mode=_strip_enum_prefix(bpo.get("BlendMode"), ""),
            shading_model=_strip_enum_prefix(bpo.get("ShadingModel"), ""),
            scalars=scalars,
            vectors=vectors,
            switches=switches,
            textures=textures,
            outline_overlay_path=outline_path,
        )

    raise ValueError(f"Unsupported JSON root type in {json_path}")


def parse_texture_json(json_path: str) -> ParsedTexture:
    with open(json_path, "r", encoding="utf-8") as f:
        raw = json.load(f)

    if not isinstance(raw, list):
        raise ValueError(f"Expected FModel asset JSON list in {json_path}")

    tex_obj = next((x for x in raw if isinstance(x, dict) and x.get("Type") == "Texture2D"), None)
    if tex_obj is None:
        raise ValueError(f"No Texture2D export found in {json_path}")

    props = tex_obj.get("Properties", {}) or {}
    pixel_fmt = str(tex_obj.get("PixelFormat", ""))
    raw_comp = props.get("CompressionSettings")
    if raw_comp:
        comp = _strip_enum_prefix(raw_comp, "TC_Default")
    elif pixel_fmt == "PF_BC5":
        comp = "TC_Normalmap"
    elif pixel_fmt == "PF_BC7":
        comp = "TC_BC7"
    elif pixel_fmt in ("PF_G8", "PF_BC4"):
        comp = "TC_Grayscale"
    else:
        comp = "TC_Default"

    if "SRGB" in props:
        srgb = bool(props["SRGB"])
    else:
        # UE omits SRGB when equal to default True, except Normalmap/Masks/Grayscale are linear
        srgb = comp not in ("TC_Normalmap", "TC_Masks", "TC_Grayscale", "TC_HDR", "TC_Alpha")

    return ParsedTexture(
        name=tex_obj.get("Name", os.path.splitext(os.path.basename(json_path))[0]),
        package_path=normalize_ue_path(tex_obj.get("Package") or ""),
        compression_settings=comp,
        lod_group=_strip_enum_prefix(props.get("LODGroup"), "TEXTUREGROUP_Character"),
        srgb=srgb,
        pixel_format=pixel_fmt,
        size_x=int(tex_obj.get("SizeX", 0)),
        size_y=int(tex_obj.get("SizeY", 0)),
    )


def infer_texture_import_settings(
    param_name: str,
    original_ue_path: str = "",
    fmodel_content_root: str = "",
    fallback_comp: str = "",
    fallback_srgb: Optional[bool] = None,
    fallback_lod: str = "TEXTUREGROUP_Character",
) -> Tuple[str, bool, str, str]:
    """
    Resolve UE Texture2D import settings (compression_settings, srgb, lod_group, source_tag)
    by inheriting from FModel source T_*.json first, then smart shader parameter / suffix heuristics.
    """
    valid_comps = ("TC_BC7", "TC_Default", "TC_Normalmap", "TC_Masks", "TC_Grayscale")

    if original_ue_path and fmodel_content_root:
        tex_json = resolve_ue_path_to_fmodel_json(original_ue_path, fmodel_content_root)
        if tex_json:
            try:
                ptex = parse_texture_json(tex_json)
                comp = ptex.compression_settings if ptex.compression_settings in valid_comps else "TC_Default"
                return comp, bool(ptex.srgb), ptex.lod_group or fallback_lod, "source_json"
            except Exception:
                pass

    pl = (param_name or "").lower()
    stem = (original_ue_path or "").rsplit("/", 1)[-1].split(".", 1)[0].lower()

    if any(k in pl for k in ("normal", "bump")) or stem.endswith(("_n", "_nm", "_normal")):
        return "TC_Normalmap", False, "TEXTUREGROUP_CharacterNormalMap", "inferred"
    # Emissive textures (including Silver Palace's "Emissive Fire Mask" *_E) are color sRGB maps, NOT linear TC_Masks!
    if "emissive" in pl or stem.endswith("_e"):
        return "TC_Default", True, fallback_lod, "inferred"
    if any(k in pl for k in ("mra", "orm", "arm", "mask", "wet", "rough", "metal", "ao", "blend", "ramp", "ilm", "sdf")) or stem.endswith(
        ("_mra", "_orm", "_arm", "_mask", "_wetmasksp", "_lbmaskps", "_ilm", "_m", "_r")
    ):
        return "TC_Masks", False, fallback_lod, "inferred"
    if any(k in pl for k in ("alpha", "opacity", "gray", "height")) and "base" not in pl:
        return "TC_Grayscale", False, fallback_lod, "inferred"
    if any(k in pl for k in ("base", "diffuse", "albedo", "color")) or stem.endswith(("_d", "_c", "_bc")):
        return "TC_BC7", True, fallback_lod, "inferred"

    if fallback_comp in valid_comps and fallback_srgb is not None:
        return fallback_comp, bool(fallback_srgb), fallback_lod, "fallback"
    return "TC_BC7", True, fallback_lod, "default"


def resolve_ue_path_to_fmodel_json(ue_path: str, fmodel_content_root: str) -> Optional[str]:
    """Map '/Game/Dir/Asset' to '<fmodel_content_root>/Dir/Asset.json' if it exists."""
    norm = normalize_ue_path(ue_path)
    if not norm.startswith("/Game/"):
        return None
    rel = norm[len("/Game/"):].replace("/", os.sep)
    candidate = os.path.join(fmodel_content_root, rel + ".json")
    return candidate if os.path.isfile(candidate) else None


def resolve_ue_path_to_fmodel_texture_file(ue_path: str, fmodel_content_root: str) -> Optional[str]:
    """Find exported PNG/TGA/DDS texture next to FModel Content root."""
    norm = normalize_ue_path(ue_path)
    if not norm.startswith("/Game/"):
        return None
    rel = norm[len("/Game/"):].replace("/", os.sep)
    for ext in (".png", ".tga", ".dds", ".hdr"):
        candidate = os.path.join(fmodel_content_root, rel + ext)
        if os.path.isfile(candidate):
            return candidate
    return None
