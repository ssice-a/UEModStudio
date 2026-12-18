"""Portable game profile definitions for UEModStudio (zero hardcoded machine paths)."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field, asdict
from typing import Dict, List, Optional, Tuple

from .env_detector import (
    detect_fmodel_settings,
    detect_game_paks_output_dir,
    detect_ue_installations,
    resolve_fmodel_content_dir_for_game,
)


@dataclass
class GameProfile:
    game_id: str
    display_name: str
    ue_project_name: str
    ue_version: str
    ue_engine_dir: str = ""
    fmodel_export_dir: str = ""
    default_output_dir: str = ""
    default_patch_order_suffix: str = "9999_P"
    utoc_expected_version: int = 7
    require_iostore_trio: bool = True
    apply_silverpalace_ue55_backport_adapter: bool = False
    supports_kawaii_physics: bool = True
    supports_anim_dynamics: bool = True
    supports_linked_anim_graph: bool = True
    chunk_dummy: int = 0
    chunk_modhub_base: int = 98
    chunk_mod_content: int = 99
    protected_game_dirs: List[str] = field(default_factory=list)
    notes: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "GameProfile":
        valid = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**valid)


BUILTIN_PROFILES: Dict[str, GameProfile] = {
    "SilverPalace": GameProfile(
        game_id="SilverPalace",
        display_name="白银之城 (Silver Palace - UE 5.4)",
        ue_project_name="SilverPalace",
        ue_version="5.4",
        default_patch_order_suffix="9999_P",
        utoc_expected_version=7,
        require_iostore_trio=True,
        apply_silverpalace_ue55_backport_adapter=True,
        supports_kawaii_physics=True,
        supports_anim_dynamics=True,
        supports_linked_anim_graph=True,
        protected_game_dirs=[
            "Saved/Paks/BaseResource",
            "Saved/PersistentDownloadDir/Paks",
        ],
        notes=(
            "UE 5.4.1 (含 UE 5.5 核心反向移植：IoStore v7 RemovedOnDemandMetaData + SoftPackageReferences、"
            "USkeletalMesh 62字节 NaniteResources、/Script/CoreUObject.UserDefinedStruct)。"
            "打包时由内置 silverpalace_adapter 自动完成兼容转换，无需外部工具。"
            "切勿将 Mod 放入 BaseResource (MD5 校验) 或 PersistentDownloadDir (白名单过滤)。"
        ),
    ),
    "HT": GameProfile(
        game_id="HT",
        display_name="异环 (NTE / HT - UE 5.6)",
        ue_project_name="HT",
        ue_version="5.6",
        default_patch_order_suffix="P",
        utoc_expected_version=8,
        require_iostore_trio=True,
        supports_kawaii_physics=True,
        supports_anim_dynamics=True,
        supports_linked_anim_graph=True,
        protected_game_dirs=[],
        notes="UE 5.6.1 IoStore v8 (需配合 SigBypasser)。",
    ),
}

# Verified official Silver Palace Master Material Instance Templates (pakchunk0-Project-WindowsClient.utoc).
# Inheriting from these MIT_* templates with parameter-only overrides (no StaticSwitch overrides)
# keeps LoadedMaterialResources=[] so Shipping DX12 uses Silver Palace's real native shaders while
# completely decoupling Mod materials from game character MI overrides.
SILVER_PALACE_MIT_PRESETS: Dict[str, dict] = {
    "MIT_Skin": {
        "label": "皮肤 (MIT_Skin - NPR1)",
        "description": "白银之城角色皮肤标准母模板 (BaseMap / NormalMap / Skin Mask / Lighting Blend Mask)",
        "parent_path": "/Game/MasterMaterial/Shaders/MainMaterialInstance/Character/MIT_Skin",
        "parent_class": "MaterialInstanceConstant",
        "textures": [
            {"param_name": "BaseMap", "compression_settings": "TC_BC7", "srgb": True},
            {"param_name": "NormalMap", "compression_settings": "TC_Normalmap", "srgb": False},
            {"param_name": "Skin Mask", "compression_settings": "TC_Masks", "srgb": False},
            {"param_name": "Lighting Blend Mask", "compression_settings": "TC_Masks", "srgb": False},
            {"param_name": "Wet Mask", "compression_settings": "TC_Masks", "srgb": False},
        ],
        "scalars": {
            "Roughness": 0.75,
            "Specular": 0.2,
            "Shadow Specular Intensity": 0.5,
        },
    },
    "MIT_CharacterPBR": {
        "label": "服装 PBR 单面 (MIT_CharacterPBR)",
        "description": "白银之城角色标准单面服装/金属 PBR 母模板",
        "parent_path": "/Game/MasterMaterial/Shaders/MainMaterialInstance/Character/MIT_CharacterPBR",
        "parent_class": "MaterialInstanceConstant",
        "textures": [
            {"param_name": "BaseMap", "compression_settings": "TC_BC7", "srgb": True},
            {"param_name": "NormalMap", "compression_settings": "TC_Normalmap", "srgb": False},
            {"param_name": "MRA Map", "compression_settings": "TC_Masks", "srgb": False},
            {"param_name": "Lighting Blend Mask", "compression_settings": "TC_Masks", "srgb": False},
            {"param_name": "Wet Mask", "compression_settings": "TC_Masks", "srgb": False},
        ],
        "scalars": {
            "Roughness": 0.5,
            "Specular": 0.5,
        },
    },
    "MIT_CharacterPBR_TwoSide": {
        "label": "服装 PBR 双面 (MIT_CharacterPBR_TwoSide)",
        "description": "裙摆、披风、薄衣料等需要双面渲染的 PBR 母模板",
        "parent_path": "/Game/MasterMaterial/Shaders/MainMaterialInstance/Character/MIT_CharacterPBR_TwoSide",
        "parent_class": "MaterialInstanceConstant",
        "textures": [
            {"param_name": "BaseMap", "compression_settings": "TC_BC7", "srgb": True},
            {"param_name": "NormalMap", "compression_settings": "TC_Normalmap", "srgb": False},
            {"param_name": "MRA Map", "compression_settings": "TC_Masks", "srgb": False},
            {"param_name": "Lighting Blend Mask", "compression_settings": "TC_Masks", "srgb": False},
            {"param_name": "Wet Mask", "compression_settings": "TC_Masks", "srgb": False},
        ],
        "scalars": {
            "Roughness": 0.5,
            "Specular": 0.5,
        },
    },
    "MIT_CharacterPBR_ClearCoat": {
        "label": "清漆/漆皮 (MIT_CharacterPBR_ClearCoat)",
        "description": "高光漆皮、光泽饰品、金属清漆母模板",
        "parent_path": "/Game/MasterMaterial/Shaders/MainMaterialInstance/Character/MIT_CharacterPBR_ClearCoat",
        "parent_class": "MaterialInstanceConstant",
        "textures": [
            {"param_name": "BaseMap", "compression_settings": "TC_BC7", "srgb": True},
            {"param_name": "NormalMap", "compression_settings": "TC_Normalmap", "srgb": False},
            {"param_name": "MRA Map", "compression_settings": "TC_Masks", "srgb": False},
            {"param_name": "Lighting Blend Mask", "compression_settings": "TC_Masks", "srgb": False},
            {"param_name": "Wet Mask", "compression_settings": "TC_Masks", "srgb": False},
        ],
        "scalars": {
            "Roughness": 0.35,
            "Specular": 0.6,
        },
    },
    "MIT_CharacterPBR_Emissive": {
        "label": "自发光单面 (MIT_CharacterPBR_Emissive)",
        "description": "带自发光通道的单面服装/配饰母模板",
        "parent_path": "/Game/MasterMaterial/Shaders/MainMaterialInstance/Character/MIT_CharacterPBR_Emissive",
        "parent_class": "MaterialInstanceConstant",
        "textures": [
            {"param_name": "BaseMap", "compression_settings": "TC_BC7", "srgb": True},
            {"param_name": "NormalMap", "compression_settings": "TC_Normalmap", "srgb": False},
            {"param_name": "MRA Map", "compression_settings": "TC_Masks", "srgb": False},
            {"param_name": "Lighting Blend Mask", "compression_settings": "TC_Masks", "srgb": False},
        ],
        "scalars": {
            "Roughness": 0.5,
        },
    },
    "MIT_CharacterPBR_Emissive_Twoside": {
        "label": "自发光双面 (MIT_CharacterPBR_Emissive_Twoside)",
        "description": "带自发光通道的双面服装/配饰母模板",
        "parent_path": "/Game/MasterMaterial/Shaders/MainMaterialInstance/Character/MIT_CharacterPBR_Emissive_Twoside",
        "parent_class": "MaterialInstanceConstant",
        "textures": [
            {"param_name": "BaseMap", "compression_settings": "TC_BC7", "srgb": True},
            {"param_name": "NormalMap", "compression_settings": "TC_Normalmap", "srgb": False},
            {"param_name": "MRA Map", "compression_settings": "TC_Masks", "srgb": False},
            {"param_name": "Lighting Blend Mask", "compression_settings": "TC_Masks", "srgb": False},
        ],
        "scalars": {
            "Roughness": 0.5,
        },
    },
    "MIT_CharacterPBR_Translucent_OffOutline_TwoSide": {
        "label": "半透明薄纱双面无描边 (MIT_Translucent_TwoSide)",
        "description": "透明纱裙、蕾丝、玻璃装饰专用双面半透明无描边母模板",
        "parent_path": "/Game/MasterMaterial/Shaders/MainMaterialInstance/Character/MIT_CharacterPBR_Translucent_OffOutline_TwoSide",
        "parent_class": "MaterialInstanceConstant",
        "textures": [
            {"param_name": "BaseMap", "compression_settings": "TC_BC7", "srgb": True},
            {"param_name": "NormalMap", "compression_settings": "TC_Normalmap", "srgb": False},
            {"param_name": "MRA Map", "compression_settings": "TC_Masks", "srgb": False},
        ],
        "scalars": {
            "Roughness": 0.5,
        },
    },
    "MIT_Pantyhose": {
        "label": "丝袜专用 (MIT_Pantyhose)",
        "description": "白银之城角色丝袜/连裤袜专用母模板",
        "parent_path": "/Game/MasterMaterial/Shaders/MainMaterialInstance/Character/MIT_Pantyhose",
        "parent_class": "MaterialInstanceConstant",
        "textures": [
            {"param_name": "BaseMap", "compression_settings": "TC_BC7", "srgb": True},
            {"param_name": "NormalMap", "compression_settings": "TC_Normalmap", "srgb": False},
            {"param_name": "MRA Map", "compression_settings": "TC_Masks", "srgb": False},
        ],
        "scalars": {
            "Roughness": 0.6,
        },
    },
    "MIT_NewHair": {
        "label": "头发专用 (MIT_NewHair)",
        "description": "白银之城角色头发母模板",
        "parent_path": "/Game/MasterMaterial/Shaders/MainMaterialInstance/Character/MIT_NewHair",
        "parent_class": "MaterialInstanceConstant",
        "textures": [
            {"param_name": "BaseMap", "compression_settings": "TC_BC7", "srgb": True},
            {"param_name": "NormalMap", "compression_settings": "TC_Normalmap", "srgb": False},
            {"param_name": "MRA Map", "compression_settings": "TC_Masks", "srgb": False},
        ],
        "scalars": {},
    },
}


def infer_mit_preset_for_slot(slot_name: str, parent_path: str = "") -> str:
    """Infer the closest Silver Palace MIT_* preset key from parent path or slot name."""
    p = (parent_path or "").strip()
    if p:
        base = p.rsplit("/", 1)[-1].split(".", 1)[0]
        if base in SILVER_PALACE_MIT_PRESETS:
            return base
    low = (slot_name or "").lower()
    if "skin" in low or "body_skin" in low:
        return "MIT_Skin"
    if "hair" in low:
        return "MIT_NewHair"
    if any(k in low for k in ("hose", "stocking", "tights", "sock")):
        return "MIT_Pantyhose"
    if any(k in low for k in ("trans", "lace", "veil", "glass", "gauze")):
        return "MIT_CharacterPBR_Translucent_OffOutline_TwoSide"
    if any(k in low for k in ("skirt", "cloak", "cape", "dress", "ribbon", "sleeve")):
        return "MIT_CharacterPBR_TwoSide"
    return "MIT_CharacterPBR"


# Silver Palace SPCompData_PawnAvatar & PlotPartConfigDataAsset hide any MaterialSlotName
# outside the active state's PawnPartMaterialVisibilityGroupConfig whitelist.
_SP_VANILLA_SLOT_RE = re.compile(
    r"^(Body|Skin|Equip|Hair|Face|Hat|Socks|Cloth|Weapon|Sword|Eye|Lash|Pupil|Cornea|Iris|Accessories|Prop|Duct|Glass|Reactor)\d+_[A-Z]\d*(?:_NoTex)?$",
    re.IGNORECASE,
)

# Cross-hero always-visible slot priority verified across Munin, Hugin, Gratia, Prism, Ashley Default/World/NPC/Boss:
# Un-paired Skin01_A / Body01_A / Body01_B are visible in all states; on dual-state heroes (e.g. Munin with
# Skin01_A01/A02 & Body01_A01/A02 split between Normal/Fight), Body01_B01 / Body01_B02 / Body01_A02 stay visible.
_SP_ALWAYS_VISIBLE_SLOT_PRIORITY = (
    "Skin01_A",
    "Body01_A",
    "Body01_B",
    "Body01_B01",
    "Body01_B02",
    "Body01_A02",
    "Body01_A01",
)


def is_silverpalace_vanilla_slot_name(slot_name: str) -> bool:
    """Return True if slot_name matches Silver Palace's native SkeletalMesh MaterialSlotName convention."""
    return bool(_SP_VANILLA_SLOT_RE.match((slot_name or "").strip()))


def pick_always_visible_slot_name(vanilla_slots: List[str]) -> str:
    """Pick a vanilla MaterialSlotName that remains visible across World/Normal/Fight/Plot states."""
    ordered: List[str] = []
    seen = set()
    for s in vanilla_slots or ():
        sc = (s or "").strip()
        if sc and sc not in seen:
            ordered.append(sc)
            seen.add(sc)
    if not ordered:
        return ""

    lower_map = {s.lower(): s for s in ordered}
    for cand in _SP_ALWAYS_VISIBLE_SLOT_PRIORITY:
        hit = lower_map.get(cand.lower())
        if hit:
            return hit

    for s in ordered:
        sl = s.lower()
        if "notex" not in sl and not sl.startswith("equip"):
            return s
    return ordered[0]


def resolve_safe_ue_slot_name(
    raw_slot_name: str,
    vanilla_slots: List[str],
    orig_mi_path: str = "",
    orig_mi_to_slots: Optional[Dict[str, List[str]]] = None,
    game_id: str = "SilverPalace",
) -> Tuple[str, bool]:
    """Ensure a SkeletalMesh MaterialSlotName won't be hidden by Silver Palace's visibility whitelist.

    Returns (resolved_slot_name, was_remapped):
      1. Always strips accidental multi-mesh toggle clone suffixes (`__TG1`, etc.).
      2. If already in `vanilla_slots` or matches native Silver Palace slot naming, keeps it verbatim.
      3. Otherwise, when `vanilla_slots` is non-empty on SilverPalace:
         - If `orig_mi_path` maps uniquely to ONE vanilla slot (not a dual-state Normal/Fight pair
           like Munin's Skin01_A01 + Skin01_A02), maps to that exact vanilla slot.
         - Else maps to `pick_always_visible_slot_name(vanilla_slots)`.
      4. When `vanilla_slots` is empty (synthetic/non-SilverPalace meshes), leaves it unchanged.
    """
    raw_clean = (raw_slot_name or "").strip()
    cleaned = re.sub(r"__TG\d+$", "", raw_clean)
    if game_id != "SilverPalace":
        return cleaned, (cleaned != raw_clean)

    vanilla_list = [s.strip() for s in (vanilla_slots or ()) if s and s.strip()]
    vanilla_set = set(vanilla_list)
    if not vanilla_set:
        return cleaned, (cleaned != raw_clean)

    if cleaned in vanilla_set or is_silverpalace_vanilla_slot_name(cleaned):
        return cleaned, (cleaned != raw_clean)

    if orig_mi_path and orig_mi_to_slots:
        mapped = [s for s in orig_mi_to_slots.get(orig_mi_path.strip(), []) if s in vanilla_set]
        uniq = list(dict.fromkeys(mapped))
        if len(uniq) == 1:
            return uniq[0], True

    safe = pick_always_visible_slot_name(vanilla_list)
    if safe:
        return safe, True
    return cleaned, (cleaned != raw_clean)


def load_profiles(config_path: Optional[str] = None, auto_detect: bool = True) -> Dict[str, GameProfile]:
    profiles = {k: GameProfile.from_dict(v.to_dict()) for k, v in BUILTIN_PROFILES.items()}
    if auto_detect:
        ue_map = detect_ue_installations()
        fm = detect_fmodel_settings()
        exports_dir = str(fm.get("exports_dir", ""))
        game_dirs = list(fm.get("game_dirs", []))
        for gid, prof in profiles.items():
            if not prof.ue_engine_dir and prof.ue_version in ue_map:
                prof.ue_engine_dir = ue_map[prof.ue_version][0]
            if not prof.fmodel_export_dir and exports_dir:
                prof.fmodel_export_dir = resolve_fmodel_content_dir_for_game(exports_dir, prof.ue_project_name)
            if not prof.default_output_dir and game_dirs:
                prof.default_output_dir = detect_game_paks_output_dir(gid, game_dirs)

    if config_path and os.path.isfile(config_path):
        with open(config_path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        for gid, gdata in raw.items():
            profiles[gid] = GameProfile.from_dict(gdata)
    return profiles


def save_profiles(profiles: Dict[str, GameProfile], config_path: str) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(config_path)), exist_ok=True)
    with open(config_path, "w", encoding="utf-8") as f:
        json.dump({k: v.to_dict() for k, v in profiles.items()}, f, indent=2, ensure_ascii=False)
