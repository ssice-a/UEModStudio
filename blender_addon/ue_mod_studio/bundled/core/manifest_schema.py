"""mod_manifest.json schema, serialization, and strict validation."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional, Tuple


SCHEMA_VERSION = "1.0"

VALID_MODIFIERS = {"None", "Alt", "Ctrl", "Shift", "CtrlAlt", "CtrlShift", "AltShift"}
VALID_PHYSICS_MODES = {
    "linked_original",   # Linked Anim Graph passthrough to original PostProcessAnimBlueprint
    "anim_dynamics",     # Built-in UE AnimDynamics / SpringBone (zero plugin version risk)
    "kawaii_physics",    # KawaiiPhysics plugin nodes
    "hybrid",            # Linked original + custom physics on added/modified chains
    "none",              # Keep target mesh's original PostProcessAnimBlueprint untouched (Mode A / static mesh mod)
}
VALID_BOOTSTRAP_MODES = {
    "postprocess_bridge",  # Architecture B: ABP_ModBridge + shared WBP_ModHub (Pure Pak)
    "logic_mod_actor",     # Architecture A: External BP_ModHubActor via LogicMods/UE4SS
}


def normalize_ue_path(path: str) -> str:
    """Normalize a UE object/package path to clean '/Game/Dir/Asset' format."""
    if not path:
        return ""
    p = path.strip().replace("\\", "/")
    # Strip trailing '.0', '.149', or '.AssetName'
    if "." in p.split("/")[-1]:
        base = p.rsplit(".", 1)[0]
        p = base
    # Convert '../../../Project/Content/...' -> '/Game/...'
    m = re.search(r"/Content/(.+)$", p, re.IGNORECASE)
    if m:
        p = "/Game/" + m.group(1)
    if not p.startswith("/"):
        p = "/" + p
    return p


@dataclass
class TextureOverride:
    param_name: str
    source_file: str = ""                 # Local PNG/TGA/DDS path to import
    target_ue_path: str = ""              # e.g. /Game/ModContent/<mod_id>/Textures/T_New_D (or original path)
    original_ue_path: str = ""            # Original texture path (used if reusing original without import)
    compression_settings: str = "TC_BC7"  # TC_Default, TC_Normalmap, TC_Masks, TC_BC7, etc.
    srgb: bool = True
    lod_group: str = "TEXTUREGROUP_Character"


@dataclass
class MaterialOverride:
    slot_index: int
    slot_name: str
    mode: str = "reuse_original"          # "reuse_original" | "override_instance" | "new_instance"
    original_mi_path: str = ""            # e.g. /Game/.../MI_Char_Body
    target_mi_path: str = ""              # Where to cook MI (defaults to new path under /Game/ModContent/<mod_id>/)
    parent_path: str = ""                 # Parent Material or parent MaterialInstanceConstant path
    parent_class: str = "MaterialInstanceConstant"  # "Material" | "MaterialInstanceConstant"
    fbx_material_name: str = ""           # Exact Blender material name in FBX (prevents UE re-import slot shuffling!)
    scalars: Dict[str, float] = field(default_factory=dict)
    vectors: Dict[str, List[float]] = field(default_factory=dict)  # [R, G, B, A]
    switches: Dict[str, bool] = field(default_factory=dict)
    textures: List[TextureOverride] = field(default_factory=list)


@dataclass
class ToggleState:
    name: str
    show_slots: List[int] = field(default_factory=list)
    hide_slots: List[int] = field(default_factory=list)
    show_slot_names: List[str] = field(default_factory=list)
    hide_slot_names: List[str] = field(default_factory=list)
    # Map of slot_index (as str in JSON) -> {scalar_param_name: float_value}
    mat_scalar_overrides: Dict[str, Dict[str, float]] = field(default_factory=dict)


@dataclass
class ToggleGroup:
    group_id: str
    group_name: str
    icon_id: str = "clothes"              # Minimalist line-art icon key (chest, bra, panties, clothes, skirt, vagina, anus, accessory, etc.)
    ui_style: str = "card"                # Per-group in-game UI widget style: "card" | "switch" | "pills"
    custom_icon_file: str = ""            # Optional local PNG icon for this group (cooked into Chunk 99)
    custom_icon_ue_path: str = ""         # Optional cooked UE Texture2D path for this group's custom icon
    hotkey: str = "None"                  # UE FKey name, e.g. NumPadOne, One, F9, None
    modifier: str = "Alt"                 # None, Alt, Ctrl, Shift, ...
    default_state: int = 0
    states: List[ToggleState] = field(default_factory=list)


@dataclass
class MorphSliderEntry:
    morph_name: str                       # Exact SkeletalMesh MorphTarget / Blender Shape Key name
    display_name: str = ""                # Friendly UI label
    icon_id: str = "morph"                # Minimalist line-art icon key (chest, vagina, anus, body, morph, etc.)
    min_value: float = 0.0
    max_value: float = 1.0
    default_value: float = 0.0


@dataclass
class PhysicsCapsuleLimit:
    driving_bone: str
    radius: float = 5.0
    length: float = 12.0
    offset: List[float] = field(default_factory=lambda: [0.0, 0.0, 0.0])
    rotation: List[float] = field(default_factory=lambda: [0.0, 0.0, 0.0])


@dataclass
class PhysicsBoneChain:
    chain_name: str
    root_bone: str
    damping: float = 0.12
    world_damping_location: float = 0.8
    world_damping_rotation: float = 0.8
    stiffness: float = 0.05
    radius: float = 3.0
    limit_angle: float = 45.0
    gravity: List[float] = field(default_factory=lambda: [0.0, 0.0, -980.0])
    capsule_limits: List[PhysicsCapsuleLimit] = field(default_factory=list)


@dataclass
class PhysicsConfig:
    mode: str = "linked_original"
    original_postprocess_bp: str = ""     # Original game PostProcessAnimBlueprint path
    chains: List[PhysicsBoneChain] = field(default_factory=list)


@dataclass
class CustomAnimEntry:
    anim_id: str
    display_name: str
    fbx_file: str                         # Local exported animation FBX
    target_ue_path: str = ""              # e.g. /Game/ModContent/<mod_id>/Anims/AS_Custom_01
    replace_original_path: str = ""       # Optional: if replacing an existing game AnimSequence
    looping: bool = True
    play_rate: float = 1.0
    blend_in: float = 0.25
    blend_out: float = 0.25
    hotkey: str = "None"
    modifier: str = "Ctrl"
    upper_body_only: bool = False


@dataclass
class MeshTarget:
    fbx_file: str                         # Exported FBX from Blender
    target_ue_path: str                   # Exact game SkeletalMesh virtual path to override
    skeleton_ue_path: str                 # Exact game USkeleton virtual path (dummy in Chunk 0)
    extra_target_ue_paths: List[str] = field(default_factory=list)  # Additional SkeletalMesh paths sharing the same mesh & Mod MIs (e.g. Body01 + State01_Body01)
    reference_skeleton_fbx: str = ""      # Optional original FBX/PSK used to generate dummy Skeleton
    reference_bones: List[Dict[str, Any]] = field(default_factory=list)  # [{'Name':..., 'ParentIndex':...}]
    physics_asset_ue_path: str = ""       # Original PhysicsAsset path (dummy in Chunk 0)
    preserve_vertex_colors: bool = True
    import_morph_targets: bool = True
    materials: List[MaterialOverride] = field(default_factory=list)
    source_material_slots: List[List[str]] = field(default_factory=list)  # ordered [name, native MI] pairs
    unused_source_slots: List[int] = field(default_factory=list)  # FBX importer drops these


@dataclass
class ModManifest:
    schema_version: str = SCHEMA_VERSION
    game_id: str = "SilverPalace"
    mod_id: str = "my_custom_mod"
    shared_mod_id: str = ""               # Optional logical ModId for syncing identical outfits across separate paks (e.g. NPC + Assistant)
    shared_mesh_names: List[str] = field(default_factory=list)  # Optional extra SkeletalMesh names sharing this ModId state
    display_name: str = "Custom Mod"
    author: str = ""
    version: str = "1.0.0"
    bootstrap_mode: str = "postprocess_bridge"
    pak_name: str = ""                    # Final output pak base name without _P suffix
    patch_suffix: str = "9999_P"
    meshes: List[MeshTarget] = field(default_factory=list)
    toggle_groups: List[ToggleGroup] = field(default_factory=list)
    morph_sliders: List[MorphSliderEntry] = field(default_factory=list)
    physics: PhysicsConfig = field(default_factory=PhysicsConfig)
    custom_anims: List[CustomAnimEntry] = field(default_factory=list)
    fmodel_source_jsons: Dict[str, str] = field(default_factory=dict)  # Optional reference paths
    baseline_snapshot: Dict[str, Any] = field(default_factory=dict)
    source_archive_dir: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    def save(self, path: str) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f, indent=2, ensure_ascii=False)

    @classmethod
    def from_dict(cls, d: dict) -> "ModManifest":
        meshes = []
        for m in d.get("meshes", []):
            mats = []
            for mat in m.get("materials", []):
                texs = [TextureOverride(**t) for t in mat.get("textures", [])]
                mat_copy = dict(mat)
                mat_copy["textures"] = texs
                mats.append(MaterialOverride(**mat_copy))
            m_copy = dict(m)
            m_copy["materials"] = mats
            m_copy.setdefault("extra_target_ue_paths", [])
            meshes.append(MeshTarget(**m_copy))

        groups = []
        for g in d.get("toggle_groups", []):
            states = []
            for s in g.get("states", []):
                s_copy = dict(s)
                s_copy.setdefault("show_slot_names", [])
                s_copy.setdefault("hide_slot_names", [])
                states.append(ToggleState(**s_copy))
            g_copy = dict(g)
            g_copy["states"] = states
            g_copy.setdefault("icon_id", "clothes")
            g_copy.setdefault("ui_style", "card")
            g_copy.setdefault("custom_icon_file", "")
            g_copy.setdefault("custom_icon_ue_path", "")
            groups.append(ToggleGroup(**g_copy))

        morphs = []
        for ms in d.get("morph_sliders", []):
            ms_copy = dict(ms)
            ms_copy.setdefault("display_name", ms_copy.get("morph_name", ""))
            ms_copy.setdefault("icon_id", "morph")
            ms_copy.setdefault("min_value", 0.0)
            ms_copy.setdefault("max_value", 1.0)
            ms_copy.setdefault("default_value", 0.0)
            morphs.append(MorphSliderEntry(**ms_copy))

        phys_raw = d.get("physics", {}) or {}
        chains = []
        for ch in phys_raw.get("chains", []):
            caps = [PhysicsCapsuleLimit(**c) for c in ch.get("capsule_limits", [])]
            ch_copy = dict(ch)
            ch_copy["capsule_limits"] = caps
            chains.append(PhysicsBoneChain(**ch_copy))
        phys = PhysicsConfig(
            mode=phys_raw.get("mode", "linked_original"),
            original_postprocess_bp=phys_raw.get("original_postprocess_bp", ""),
            chains=chains,
        )

        anims = [CustomAnimEntry(**a) for a in d.get("custom_anims", [])]

        return cls(
            schema_version=d.get("schema_version", SCHEMA_VERSION),
            game_id=d.get("game_id", "SilverPalace"),
            mod_id=d.get("mod_id", "my_custom_mod"),
            shared_mod_id=d.get("shared_mod_id", ""),
            shared_mesh_names=list(d.get("shared_mesh_names", []) or []),
            display_name=d.get("display_name", "Custom Mod"),
            author=d.get("author", ""),
            version=d.get("version", "1.0.0"),
            bootstrap_mode=d.get("bootstrap_mode", "postprocess_bridge"),
            pak_name=d.get("pak_name", ""),
            patch_suffix=d.get("patch_suffix", "9999_P"),
            meshes=meshes,
            toggle_groups=groups,
            morph_sliders=morphs,
            physics=phys,
            custom_anims=anims,
            fmodel_source_jsons=d.get("fmodel_source_jsons", {}),
            baseline_snapshot=dict(d.get("baseline_snapshot", {}) or {}),
            source_archive_dir=str(d.get("source_archive_dir", "") or ""),
        )

    @classmethod
    def load(cls, path: str) -> "ModManifest":
        with open(path, "r", encoding="utf-8") as f:
            return cls.from_dict(json.load(f))


def validate_manifest(manifest: ModManifest, check_files_exist: bool = True) -> Tuple[List[str], List[str]]:
    """Validate a ModManifest. Returns (errors, warnings)."""
    errors: List[str] = []
    warnings: List[str] = []

    if not re.match(r"^[A-Za-z0-9_]+$", manifest.mod_id or ""):
        errors.append(f"mod_id '{manifest.mod_id}' must contain only ASCII letters, digits, and underscores.")
    if manifest.shared_mod_id and not re.match(r"^[A-Za-z0-9_]+$", manifest.shared_mod_id):
        errors.append(f"shared_mod_id '{manifest.shared_mod_id}' must contain only ASCII letters, digits, and underscores.")

    if manifest.bootstrap_mode not in VALID_BOOTSTRAP_MODES:
        errors.append(f"Invalid bootstrap_mode '{manifest.bootstrap_mode}'. Valid: {sorted(VALID_BOOTSTRAP_MODES)}")

    if manifest.physics.mode not in VALID_PHYSICS_MODES:
        errors.append(f"Invalid physics.mode '{manifest.physics.mode}'. Valid: {sorted(VALID_PHYSICS_MODES)}")

    if not manifest.meshes and not manifest.custom_anims:
        errors.append("Manifest must define at least one mesh or one custom animation.")

    for i, m in enumerate(manifest.meshes):
        prefix = f"meshes[{i}]"
        if not m.target_ue_path.startswith("/Game/"):
            errors.append(f"{prefix}.target_ue_path must start with '/Game/': got '{m.target_ue_path}'")
        for ex_idx, ex_p in enumerate(m.extra_target_ue_paths or []):
            if not ex_p.startswith("/Game/"):
                errors.append(f"{prefix}.extra_target_ue_paths[{ex_idx}] must start with '/Game/': got '{ex_p}'")
        if not m.skeleton_ue_path.startswith("/Game/"):
            errors.append(f"{prefix}.skeleton_ue_path must start with '/Game/': got '{m.skeleton_ue_path}'")
        if check_files_exist and m.fbx_file and not os.path.isfile(m.fbx_file):
            errors.append(f"{prefix}.fbx_file does not exist: '{m.fbx_file}'")
        if not m.fbx_file:
            errors.append(f"{prefix}.fbx_file is empty.")

        if manifest.game_id == "SilverPalace":
            native = m.source_material_slots
            by_index = {mat.slot_index: mat for mat in m.materials}
            if not native and any(mat.mode != "reuse_original" for mat in m.materials):
                errors.append(f"{prefix} 旧清单缺少原版槽表，请用新版插件从 Blender 重新导出。")
            if set(by_index) != set(range(len(m.materials))):
                errors.append(f"{prefix} 材质槽必须从 0 连续排列。")
            if not set(m.unused_source_slots).issubset(range(len(native))):
                errors.append(f"{prefix} 空槽只能来自原版槽表。")
            for i_native, pair in enumerate(native):
                mat = by_index.get(i_native)
                if (not mat or mat.mode != "reuse_original" or [mat.slot_name, mat.original_mi_path] != pair
                        or mat.original_mi_path.casefold().startswith("/game/modcontent/")):
                    errors.append(f"{prefix} 原版材质槽 [{i_native}] 的名称、位置和 MI 引用必须保持不变。")

            def mod_path(path):
                return (normalize_ue_path(path) == path and path.startswith("/Game/ModContent/") and "\\" not in path
                        and all(part and "." not in part and part == part.strip() for part in path[1:].split("/")))

            for mat in m.materials:
                if mat.mode not in {"reuse_original", "new_instance"}:
                    errors.append(f"{prefix} 禁止覆盖原版材质 [{mat.slot_index}]。")
                if mat.target_mi_path and not mod_path(mat.target_mi_path):
                    errors.append(f"{prefix} 新材质只能写入 /Game/ModContent/，请检查 {mat.target_mi_path}")
                for tex in mat.textures:
                    if tex.source_file and not mod_path(tex.target_ue_path):
                        errors.append(f"{prefix} 新贴图只能写入 /Game/ModContent/，请检查 {tex.param_name}")

        seen_slots = set()
        for mat in m.materials:
            if mat.slot_index in seen_slots:
                errors.append(f"{prefix}: duplicate material slot_index {mat.slot_index}")
            seen_slots.add(mat.slot_index)
            if mat.mode == "reuse_original":
                if not (mat.original_mi_path or "").startswith("/Game/"):
                    errors.append(
                        f"{prefix}.materials[{mat.slot_index}] ('{mat.slot_name}') is set to reuse_original "
                        f"but has no valid original_mi_path starting with '/Game/'."
                    )
            if mat.mode in ("override_instance", "new_instance"):
                if not mat.parent_path.startswith("/Game/"):
                    errors.append(
                        f"{prefix}.materials[{mat.slot_index}] ('{mat.slot_name}') needs a valid parent_path starting with '/Game/'."
                    )
                if mat.switches and mat.parent_class == "MaterialInstanceConstant":
                    warnings.append(
                        f"{prefix}.materials[{mat.slot_index}] ('{mat.slot_name}') has StaticSwitch overrides on external parent MI "
                        f"'{mat.parent_path}'; switches will be skipped during cook to preserve native DX12 shaders."
                    )
                for tex in mat.textures:
                    if tex.source_file and check_files_exist and not os.path.isfile(tex.source_file):
                        errors.append(f"{prefix} texture '{tex.param_name}' file not found: '{tex.source_file}'")

        if not m.reference_bones:
            warnings.append(f"{prefix}: reference_bones is empty; strict bone hierarchy validation will be skipped.")

    for gi, g in enumerate(manifest.toggle_groups):
        if g.modifier not in VALID_MODIFIERS:
            errors.append(f"toggle_groups[{gi}] invalid modifier '{g.modifier}'")
        if g.ui_style not in ("card", "switch", "pills"):
            warnings.append(f"toggle_groups[{gi}] unknown ui_style '{g.ui_style}'; falling back to 'card'.")
        if g.custom_icon_file and check_files_exist and not os.path.isfile(g.custom_icon_file):
            errors.append(f"toggle_groups[{gi}] custom_icon_file not found: '{g.custom_icon_file}'")
        if len(g.states) < 2:
            warnings.append(f"toggle_groups[{gi}] ('{g.group_name}') has fewer than 2 states.")
        if g.states and not (0 <= g.default_state < len(g.states)):
            errors.append(f"toggle_groups[{gi}] default_state {g.default_state} out of range [0, {len(g.states)-1}].")
        if manifest.meshes and manifest.meshes[0].materials:
            max_slot = max(m.slot_index for m in manifest.meshes[0].materials)
            for si, st in enumerate(g.states):
                oob = [idx for idx in (st.show_slots + st.hide_slots) if idx < 0 or idx > max_slot]
                if oob:
                    errors.append(
                        f"toggle_groups[{gi}] ('{g.group_id}') state[{si}] references out-of-range slot(s) {oob} (max={max_slot})."
                    )

    for ai, a in enumerate(manifest.custom_anims):
        if check_files_exist and (not a.fbx_file or not os.path.isfile(a.fbx_file)):
            errors.append(f"custom_anims[{ai}] ('{a.anim_id}') fbx_file not found: '{a.fbx_file}'")
        if a.modifier not in VALID_MODIFIERS:
            errors.append(f"custom_anims[{ai}] invalid modifier '{a.modifier}'")

    if manifest.physics.mode in ("linked_original", "hybrid") and not manifest.physics.original_postprocess_bp:
        warnings.append(
            "physics.mode is linked_original/hybrid but original_postprocess_bp is empty; "
            "ABP_ModBridge will fall back to no original physics passthrough."
        )

    return errors, warnings
