"""Per-machine AddonPreferences & portable path resolution (zero hardcoded paths)."""

from __future__ import annotations

import os
import re
import shutil
import sys
from typing import Dict, Optional

import bpy
from bpy.props import BoolProperty, StringProperty
from bpy.types import AddonPreferences, Operator


ADDON_PACKAGE = __package__ or "ue_mod_studio"


def get_bundled_root() -> str:
    """Return the root containing core/, ue_pipeline/, and modhub_runtime/."""
    addon_dir = os.path.dirname(os.path.abspath(__file__))
    bundled = os.path.join(addon_dir, "bundled")
    if os.path.isdir(os.path.join(bundled, "core")):
        return bundled
    # Development tree fallback (UEModStudio/blender_addon/ue_mod_studio -> UEModStudio)
    dev_root = os.path.dirname(os.path.dirname(addon_dir))
    if os.path.isdir(os.path.join(dev_root, "core")):
        return dev_root
    return addon_dir


def ensure_bundled_importable() -> str:
    root = get_bundled_root()
    if root and os.path.isdir(root) and root not in sys.path:
        sys.path.insert(0, root)
    return root


def get_embedded_python() -> str:
    """Return Blender's bundled Python executable so recipients never need system Python."""
    if (
        sys.executable
        and os.path.basename(sys.executable).lower().startswith("python")
        and os.path.isfile(sys.executable)
    ):
        return sys.executable
    cand = os.path.join(sys.prefix, "bin", "python.exe")
    if os.path.isfile(cand):
        return cand
    return shutil.which("python") or sys.executable


def get_addon_prefs(context=None) -> Optional["UEMS_AddonPreferences"]:
    ctx = context or bpy.context
    prefs = getattr(ctx, "preferences", None)
    if prefs is None:
        return None
    addon_entry = prefs.addons.get(ADDON_PACKAGE)
    if addon_entry is None and "." in ADDON_PACKAGE:
        addon_entry = prefs.addons.get(ADDON_PACKAGE.rsplit(".", 1)[-1])
    return addon_entry.preferences if addon_entry is not None else None


def _abs_clean(path_str: str) -> str:
    if not path_str:
        return ""
    try:
        p = bpy.path.abspath(path_str)
    except Exception:
        p = path_str
    return os.path.normpath(os.path.expandvars(os.path.expanduser(p)))


def _is_valid_ue_dir(engine_dir: str) -> bool:
    if not engine_dir:
        return False
    p = _abs_clean(engine_dir)
    return os.path.isfile(os.path.join(p, "Engine", "Binaries", "Win64", "UnrealEditor-Cmd.exe"))


def auto_populate_prefs(prefs: "UEMS_AddonPreferences", overwrite: bool = False) -> str:
    """Run portable environment auto-detection and populate AddonPreferences."""
    ensure_bundled_importable()
    from core.env_detector import detect_full_environment

    env = detect_full_environment()
    ue_map = env.get("ue_installations", {})
    fm = env.get("fmodel", {})
    sugg = env.get("suggested", {})

    sp_ue = (sugg.get("SilverPalace") or {}).get("ue_engine_dir", "")
    ht_ue = (sugg.get("HT") or {}).get("ue_engine_dir", "")
    fm_exp = str(fm.get("exports_dir", ""))
    sp_out = (sugg.get("SilverPalace") or {}).get("output_dir", "")
    ht_out = (sugg.get("HT") or {}).get("output_dir", "")
    user_ws = str(env.get("user_data_dir", ""))

    if (overwrite or not prefs.ue54_dir) and sp_ue:
        prefs.ue54_dir = sp_ue
    if (overwrite or not prefs.ue56_dir) and ht_ue:
        prefs.ue56_dir = ht_ue
    if (overwrite or not prefs.fmodel_exports_dir) and fm_exp:
        prefs.fmodel_exports_dir = fm_exp
    if (overwrite or not prefs.silverpalace_output_dir) and sp_out:
        prefs.silverpalace_output_dir = sp_out
    if (overwrite or not prefs.silverpalace_game_mods_dir):
        if sp_out and "~mods" in sp_out.lower():
            prefs.silverpalace_game_mods_dir = sp_out
        else:
            from core.env_detector import detect_game_paks_output_dir
            det_mods = detect_game_paks_output_dir("SilverPalace")
            if det_mods:
                prefs.silverpalace_game_mods_dir = det_mods
    if (overwrite or not prefs.nte_output_dir) and ht_out:
        prefs.nte_output_dir = ht_out
    if (overwrite or not prefs.workspace_dir) and user_ws:
        prefs.workspace_dir = user_ws

    prefs.auto_detected_once = True

    found_parts = []
    if "5.4" in ue_map:
        found_parts.append(f"UE {ue_map['5.4']['version']}")
    if "5.6" in ue_map:
        found_parts.append(f"UE {ue_map['5.6']['version']}")
    if fm_exp:
        found_parts.append("FModel")
    if not found_parts:
        return "未自动发现 UE 5.4/5.6 或 FModel，请在插件首选项手动选择目录。"
    return "自动检测完成: " + ", ".join(found_parts)


def resolve_effective_paths(context) -> Dict[str, object]:
    """
    Resolve effective paths for the active Scene by combining:
      1. Scene-level manual overrides (if non-empty)
      2. Per-machine AddonPreferences (auto-detected & editable by each user)
      3. Portable default workspace under %LOCALAPPDATA%\\UEModStudio
    """
    ensure_bundled_importable()
    from core.env_detector import get_default_user_data_dir, resolve_fmodel_content_dir_for_game

    s = context.scene.uems
    prefs = get_addon_prefs(context)
    if prefs is not None and not prefs.auto_detected_once:
        try:
            auto_populate_prefs(prefs, overwrite=False)
        except Exception:
            pass

    game_id = s.game_id
    ue_proj_name = "SilverPalace" if game_id == "SilverPalace" else "HT"
    ue_ver = "5.4" if game_id == "SilverPalace" else "5.6"

    ws_root = _abs_clean(prefs.workspace_dir) if (prefs and prefs.workspace_dir) else get_default_user_data_dir()

    # UE Engine Dir
    pref_ue = ""
    if prefs is not None:
        pref_ue = prefs.ue54_dir if game_id == "SilverPalace" else prefs.ue56_dir
    ue_engine_dir = _abs_clean(s.ue_engine_dir_override) if s.ue_engine_dir_override else _abs_clean(pref_ue)

    # FModel Content Dir
    if s.fmodel_content_dir_override:
        fmodel_content_dir = _abs_clean(s.fmodel_content_dir_override)
    elif prefs and prefs.fmodel_exports_dir:
        fmodel_content_dir = resolve_fmodel_content_dir_for_game(_abs_clean(prefs.fmodel_exports_dir), ue_proj_name)
    else:
        fmodel_content_dir = ""

    # Derive clean per-mod ASCII slug so empty mod_id never collides on 'default_mod'
    raw_slug_src = (s.mod_id or s.pak_name or "").strip()
    if not raw_slug_src:
        act = getattr(context, "active_object", None)
        if act is not None and getattr(act, "type", "") == "MESH":
            raw_slug_src = act.name.split(".", 1)[0]
    eff_slug = re.sub(r"[^A-Za-z0-9_]+", "_", raw_slug_src).strip("_").lower()
    if not eff_slug or eff_slug[0].isdigit():
        eff_slug = f"mod_{eff_slug}" if eff_slug else "default_mod"
    eff_slug = eff_slug[:48]

    # Output Dir
    if s.output_dir_override:
        output_dir = _abs_clean(s.output_dir_override)
    else:
        pref_out = ""
        if prefs is not None:
            pref_out = prefs.silverpalace_output_dir if game_id == "SilverPalace" else prefs.nte_output_dir
        output_dir = _abs_clean(pref_out) if pref_out else os.path.join(ws_root, "dist", game_id, eff_slug)

    # Game ~mods dir (optional auto-deploy target)
    game_mods_dir = ""
    if prefs is not None:
        if game_id == "SilverPalace":
            game_mods_dir = _abs_clean(prefs.silverpalace_game_mods_dir)
            if not game_mods_dir and prefs.silverpalace_output_dir and "~mods" in prefs.silverpalace_output_dir.lower():
                game_mods_dir = _abs_clean(prefs.silverpalace_output_dir)
        else:
            game_mods_dir = _abs_clean(prefs.nte_output_dir)

    # UE Template Project Dir & Export Work Dir
    ue_project_dir = (
        _abs_clean(s.ue_project_dir_override)
        if s.ue_project_dir_override
        else os.path.join(ws_root, "ue_projects", ue_proj_name)
    )
    work_dir = os.path.join(ws_root, "work", game_id, eff_slug)

    return {
        "bundled_root": get_bundled_root(),
        "workspace_dir": ws_root,
        "ue_version": ue_ver,
        "ue_project_name": ue_proj_name,
        "ue_engine_dir": ue_engine_dir,
        "ue_project_dir": ue_project_dir,
        "fmodel_content_dir": fmodel_content_dir,
        "output_dir": output_dir,
        "game_mods_dir": game_mods_dir,
        "work_dir": work_dir,
        "ue_valid": _is_valid_ue_dir(ue_engine_dir),
        "fmodel_valid": bool(fmodel_content_dir and os.path.isdir(fmodel_content_dir)),
    }


class UEMS_OT_AutoDetectEnv(Operator):
    bl_idname = "uems.auto_detect_env"
    bl_label = "自动检测本机 UE / FModel 目录"
    bl_description = "自动扫描 Epic Launcher、注册表、磁盘目录与 FModel 配置文件，填充本机路径"

    def execute(self, context):
        prefs = get_addon_prefs(context)
        if prefs is None:
            self.report({"ERROR"}, "无法获取插件首选项 (AddonPreferences)")
            return {"CANCELLED"}
        msg = auto_populate_prefs(prefs, overwrite=True)
        if hasattr(context.scene, "uems"):
            context.scene.uems.last_status = msg
        self.report({"INFO"}, msg)
        return {"FINISHED"}


class UEMS_OT_OpenPreferences(Operator):
    bl_idname = "uems.open_preferences"
    bl_label = "打开本机路径设置"
    bl_description = "打开插件全局首选项，配置当前电脑的 UE 与 FModel 目录"

    def execute(self, context):
        bpy.ops.preferences.addon_show(module=ADDON_PACKAGE)
        return {"FINISHED"}


class UEMS_AddonPreferences(AddonPreferences):
    bl_idname = ADDON_PACKAGE

    ue54_dir: StringProperty(
        name="UE 5.4 引擎目录 (白银之城)",
        description="包含 Engine\\Binaries\\Win64\\UnrealEditor-Cmd.exe 的 UE 5.4 根目录",
        subtype="DIR_PATH",
        default="",
    )
    ue56_dir: StringProperty(
        name="UE 5.6 引擎目录 (异环 / NTE)",
        description="包含 Engine\\Binaries\\Win64\\UnrealEditor-Cmd.exe 的 UE 5.6 根目录",
        subtype="DIR_PATH",
        default="",
    )
    fmodel_exports_dir: StringProperty(
        name="FModel Exports 根目录",
        description="例如 ...\\FModel\\Output\\Exports (自动读取 %APPDATA%\\FModel\\AppSettings.json)",
        subtype="DIR_PATH",
        default="",
    )
    silverpalace_output_dir: StringProperty(
        name="白银之城默认输出目录",
        description="可选：留空则输出到工作区 dist 目录，或指向游戏 Paks\\~mods",
        subtype="DIR_PATH",
        default="",
    )
    silverpalace_game_mods_dir: StringProperty(
        name="白银之城游戏 ~mods 目录",
        description="勾选「自动部署到游戏 ~mods」时的目标 Paks\\~mods 目录",
        subtype="DIR_PATH",
        default="",
    )
    nte_output_dir: StringProperty(
        name="异环 (HT) 默认输出目录",
        description="可选：留空则输出到工作区 dist 目录，或指向游戏 Paks\\Mods",
        subtype="DIR_PATH",
        default="",
    )
    workspace_dir: StringProperty(
        name="临时工程与缓存目录",
        description="存放自动生成的 UE 模板工程与导出缓存；留空自动选择空间充足的磁盘目录（避免占满 C 盘）",
        subtype="DIR_PATH",
        default="",
    )
    auto_detected_once: BoolProperty(default=False, options={"HIDDEN"})

    def draw(self, context):
        layout = self.layout

        top = layout.row(align=True)
        top.scale_y = 1.3
        top.operator("uems.auto_detect_env", icon="VIEWZOOM")

        box = layout.box()
        box.label(text="本机引擎与解包目录 (仅保存于本机 Blender，不写入 .blend 文件)", icon="PREFERENCES")

        r54 = box.row(align=True)
        r54.prop(self, "ue54_dir")
        r54.label(text="", icon="CHECKMARK" if _is_valid_ue_dir(self.ue54_dir) else "ERROR")

        r56 = box.row(align=True)
        r56.prop(self, "ue56_dir")
        r56.label(text="", icon="CHECKMARK" if _is_valid_ue_dir(self.ue56_dir) else "ERROR")

        rfm = box.row(align=True)
        rfm.prop(self, "fmodel_exports_dir")
        fm_ok = bool(self.fmodel_exports_dir and os.path.isdir(_abs_clean(self.fmodel_exports_dir)))
        rfm.label(text="", icon="CHECKMARK" if fm_ok else "QUESTION")

        box2 = layout.box()
        box2.label(text="输出与缓存目录 (可选)", icon="FILE_FOLDER")
        box2.prop(self, "silverpalace_output_dir")
        box2.prop(self, "silverpalace_game_mods_dir")
        box2.prop(self, "nte_output_dir")
        box2.prop(self, "workspace_dir")


CLASSES = (
    UEMS_OT_AutoDetectEnv,
    UEMS_OT_OpenPreferences,
    UEMS_AddonPreferences,
)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    # Run initial non-destructive auto-detection if preferences are still empty
    try:
        prefs = get_addon_prefs()
        if prefs is not None and not prefs.auto_detected_once:
            auto_populate_prefs(prefs, overwrite=False)
    except Exception:
        pass


def unregister():
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
