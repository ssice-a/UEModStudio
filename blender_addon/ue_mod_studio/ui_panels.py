"""Minimalist EFF-style Blender UI Panels & Operators for UE Mod Studio.

Layout philosophy:
  - 3D Viewport Sidebar (N -> UE Mod): ONLY 3 crisp panels (导入与导出, 按键切换组, 物理与动画[折叠]).
    Zero path clutter — UE/FModel/output directories are auto-detected in Addon Preferences.
  - Properties -> Material tab (UE Mod 材质): EFF-style per-material editor right on the active
    material slot (choose inherited original MI or official MIT_* template, pick PNG textures with
    automatic source compression/sRGB inheritance, override scalar/color parameters).
  - Properties -> Object tab (UE Mod 物体): Clean target UE mesh path, dual-variant pairing, and
    quick material slot overview.
  - Properties -> Data tab (UE Mod 形态键滑块): Shown only when the mesh has Shape Keys.
"""

from __future__ import annotations

import os
import subprocess
import bpy
import bpy.utils.previews
from bpy.props import (
    BoolProperty,
    CollectionProperty,
    EnumProperty,
    FloatProperty,
    FloatVectorProperty,
    IntProperty,
    StringProperty,
)
from bpy.types import Operator, OperatorFileListElement, Panel, UIList
from bpy_extras.io_utils import ImportHelper

from . import properties as uems_props
from .fmodel_sync import (
    add_member_material_to_group,
    add_member_object_to_group,
    add_new_mod_material_slot,
    add_selected_meshes_to_group,
    apply_toggle_state_preview,
    auto_pair_dual_target_path,
    capture_viewport_visibility_to_state,
    classify_ue_key_event,
    clone_inherit_scene_material,
    collapse_original_slots_to_placeholders,
    convert_all_slots_to_new_mi,
    ensure_core_importable,
    format_ue_hotkey,
    import_mi_json_to_material,
    list_scene_configured_game_materials,
    pick_next_default_hotkey,
    read_textures_from_shader_nodes,
    remove_member_from_group,
    reset_toggle_preview,
    separate_selected_faces_to_toggle_group,
    sync_object_from_fmodel_json,
    sync_toggle_group_states_to_members,
    sync_viewport_preview_for_material,
)
from .exporter import (
    cleanup_weights_and_transforms,
    export_manifest_and_assets,
    fix_outline_vertex_colors,
    post_cook_deploy_and_zip,
    preview_final_export_slots,
    resolve_export_selection,
    resolve_manifest_for_recook,
    run_headless_cook,
    select_all_character_parts,
    transfer_outline_vertex_color,
    validate_mesh_for_ue,
)
from .preferences import get_bundled_root, resolve_effective_paths
from .properties import MIT_PRESET_ITEMS, MOD_ICON_ITEMS, TOGGLE_UI_STYLE_ITEMS, UE_HOTKEY_ITEMS, UE_MODIFIER_ITEMS
from .psk_importer import import_and_normalize_psk, normalize_ue_skeletal_object


# ==================== Visual Icon Preview Collection (28 Minimalist Line-Art Icons) ====================

ICON_ID_TO_FILENAME = {
    "clothes": "IC_Mod_Clothes.png",
    "coat": "IC_Mod_Coat.png",
    "sleeves": "IC_Mod_Sleeves.png",
    "gloves": "IC_Mod_Gloves.png",
    "dress": "IC_Mod_Dress.png",
    "skirt": "IC_Mod_Skirt.png",
    "front_skirt": "IC_Mod_FrontSkirt.png",
    "coattail": "IC_Mod_CoatTail.png",
    "shorts": "IC_Mod_Shorts.png",
    "bra": "IC_Mod_Bra.png",
    "panties": "IC_Mod_Panties.png",
    "stockings": "IC_Mod_Stockings.png",
    "shoes": "IC_Mod_Shoes.png",
    "collar": "IC_Mod_Collar.png",
    "ribbon": "IC_Mod_Ribbon.png",
    "accessory": "IC_Mod_Accessory.png",
    "hat": "IC_Mod_Hat.png",
    "glasses": "IC_Mod_Glasses.png",
    "hair": "IC_Mod_Hair.png",
    "weapon": "IC_Mod_Weapon.png",
    "wings": "IC_Mod_Wings.png",
    "tail": "IC_Mod_Tail.png",
    "fx": "IC_Mod_FX.png",
    "chest": "IC_Mod_Chest.png",
    "body": "IC_Mod_Body.png",
    "vagina": "IC_Mod_Vagina.png",
    "anus": "IC_Mod_Anus.png",
    "morph": "IC_Mod_Morph.png",
}

_ICON_PREVIEWS = None


def _get_icon_previews():
    global _ICON_PREVIEWS
    if _ICON_PREVIEWS is not None:
        return _ICON_PREVIEWS
    pcoll = bpy.utils.previews.new()
    cand_dirs = [
        os.path.join(get_bundled_root(), "modhub_runtime", "icons"),
        os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "modhub_runtime", "icons"),
    ]
    icons_dir = next((d for d in cand_dirs if os.path.isdir(d)), "")
    if icons_dir:
        for key, fn in ICON_ID_TO_FILENAME.items():
            fp = os.path.join(icons_dir, fn)
            if os.path.isfile(fp):
                try:
                    pcoll.load(key, fp, "IMAGE")
                except Exception:
                    pass
    _ICON_PREVIEWS = pcoll
    return _ICON_PREVIEWS


def _get_preview_icon_id(icon_key: str) -> int:
    pcoll = _get_icon_previews()
    if icon_key in pcoll:
        return pcoll[icon_key].icon_id
    return 0


# ==================== UILists ====================

class UEMS_UL_ToggleGroups(UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        row = layout.row(align=True)
        ico_val = _get_preview_icon_id(getattr(item, "icon_id", "clothes"))
        if ico_val:
            row.prop(item, "group_name", text="", emboss=False, icon_value=ico_val)
        else:
            row.prop(item, "group_name", text="", emboss=False, icon="OUTLINER_OB_GROUP_INSTANCE")
        sub = row.row(align=True)
        sub.alignment = "RIGHT"
        style_tag = {"card": "卡", "switch": "条", "pills": "组"}.get(getattr(item, "ui_style", "card"), "卡")
        sub.label(text=f"{format_ue_hotkey(item.modifier, item.hotkey)} · {len(item.states)}态[{style_tag}]")


class UEMS_UL_ToggleStates(UIList):
    """EFF-style compact state list: [Default Radio] [Editable Name] [Vis/Total] [Preview Eye]."""

    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        row = layout.row(align=True)
        is_def = (index == data.default_state)
        op_def = row.operator(
            "uems.toggle_state_action",
            text="",
            icon="RADIOBUT_ON" if is_def else "RADIOBUT_OFF",
            emboss=False,
        )
        op_def.action = "SET_DEFAULT"
        op_def.state_index = index

        row.prop(item, "name", text="", emboss=False)

        total = len(item.slot_flags)
        shown = sum(1 for sf in item.slot_flags if sf.visible)
        if total > 0:
            row.label(text=f"{shown}/{total}")
            op_prev = row.operator("uems.toggle_state_action", text="", icon="HIDE_OFF", emboss=False)
            op_prev.action = "PREVIEW"
            op_prev.state_index = index


class UEMS_UL_MorphSliders(UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        row = layout.row(align=True)
        row.label(text=f"{item.display_name or item.morph_name}", icon="SHAPEKEY_DATA")
        row.label(text=f"[{item.min_value:.2f}..{item.max_value:.2f}]")


class UEMS_UL_PhysicsChains(UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        layout.label(text=f"{item.chain_name} -> {item.root_bone}", icon="BONE_DATA")


class UEMS_UL_CustomAnims(UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        layout.label(text=f"{item.display_name} ({item.action_name or '未选Action'})", icon="ACTION")


# ==================== Import / Export / Project Operators ====================

class UEMS_OT_InitUEProject(Operator):
    bl_idname = "uems.init_ue_project"
    bl_label = "初始化 UE 模板工程"

    def execute(self, context):
        ensure_core_importable(context.scene)
        from core.game_profiles import load_profiles
        from ue_pipeline.init_template_project import init_ue_template_project

        s = context.scene.uems
        paths = resolve_effective_paths(context)
        profiles = load_profiles(auto_detect=False)
        uproject = init_ue_template_project(str(paths["ue_project_dir"]), profiles[s.game_id])
        s.last_status = f"UE 模板工程就绪: {uproject}"
        self.report({"INFO"}, s.last_status)
        return {"FINISHED"}


class UEMS_OT_OpenOutputDir(Operator):
    bl_idname = "uems.open_output_dir"
    bl_label = "打开输出目录"

    def execute(self, context):
        paths = resolve_effective_paths(context)
        out_dir = str(paths["output_dir"])
        os.makedirs(out_dir, exist_ok=True)
        try:
            os.startfile(out_dir)
        except Exception:
            subprocess.Popen(["explorer", out_dir])
        return {"FINISHED"}


class UEMS_OT_ImportNormalizePSK(Operator, ImportHelper):
    bl_idname = "uems.import_normalize_psk"
    bl_label = "导入 PSK 模型"
    bl_description = "导入 FModel .psk/.pskx：自动烘焙 cm->m 尺度、线性顶点色、保留全部材质槽，并自动绑定原版 MI 材质与贴图参数"

    filename_ext = ".psk"
    filter_glob: StringProperty(default="*.psk;*.pskx", options={"HIDDEN"})
    directory: StringProperty(subtype="DIR_PATH", options={"HIDDEN"})
    files: CollectionProperty(type=OperatorFileListElement, options={"HIDDEN", "SKIP_SAVE"})
    auto_bind_materials: BoolProperty(name="自动绑定原版材质与贴图", default=True)
    auto_sync_json: BoolProperty(name="自动同步同名 SK_*.json", default=True)

    def invoke(self, context, event):
        paths = resolve_effective_paths(context)
        fm_dir = str(paths.get("fmodel_content_dir", ""))
        if fm_dir and os.path.isdir(fm_dir) and not self.filepath:
            self.filepath = os.path.join(fm_dir, "")
        return super().invoke(context, event)

    def execute(self, context):
        target_files = []
        if self.files and self.directory:
            for fe in self.files:
                if fe.name:
                    target_files.append(os.path.join(self.directory, fe.name))
        if not target_files and self.filepath:
            target_files.append(bpy.path.abspath(self.filepath))
        if not target_files:
            self.report({"ERROR"}, "未选择任何 .psk/.pskx 文件。")
            return {"CANCELLED"}

        reports = []
        for fp in target_files:
            try:
                _, msg = import_and_normalize_psk(
                    context,
                    fp,
                    auto_bind_materials=self.auto_bind_materials,
                    auto_sync_json=self.auto_sync_json,
                )
                reports.append(msg)
            except Exception as exc:
                self.report({"ERROR"}, f"导入失败 ({os.path.basename(fp)}): {exc}")
                return {"CANCELLED"}

        summary = reports[-1] if len(reports) == 1 else f"已导入 {len(reports)} 个 PSK 部件"
        context.scene.uems.last_status = summary
        self.report({"INFO"}, summary)
        return {"FINISHED"}


class UEMS_OT_NormalizeSelectedMesh(Operator):
    bl_idname = "uems.normalize_selected_mesh"
    bl_label = "规范化当前所选模型"
    bl_description = "对已手动导入的 UE 模型执行规范化（cm->m、保留材质槽、绑定侧车 MI 与骨架）"

    def execute(self, context):
        obj = context.active_object
        if obj is None or obj.type != "MESH":
            self.report({"ERROR"}, "请先选中一个 Mesh 物体。")
            return {"CANCELLED"}
        try:
            msg = normalize_ue_skeletal_object(context, obj)
            context.scene.uems.last_status = msg
            self.report({"INFO"}, msg)
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        return {"FINISHED"}


class UEMS_OT_SyncFModelJsonFile(Operator, ImportHelper):
    bl_idname = "uems.sync_fmodel_json_file"
    bl_label = "从 FModel SK JSON 同步"
    bl_description = "选择 FModel 导出的 SK_*.json，自动同步目标 UE 路径、骨架参考与所有材质槽的原版 MI 与贴图参数"

    filename_ext = ".json"
    filter_glob: StringProperty(default="*.json", options={"HIDDEN"})

    def invoke(self, context, event):
        paths = resolve_effective_paths(context)
        fm_dir = str(paths.get("fmodel_content_dir", ""))
        if fm_dir and os.path.isdir(fm_dir) and not self.filepath:
            self.filepath = os.path.join(fm_dir, "")
        return super().invoke(context, event)

    def execute(self, context):
        obj = context.active_object
        if obj is None or obj.type != "MESH":
            self.report({"ERROR"}, "请先选中目标 Mesh 物体。")
            return {"CANCELLED"}
        try:
            msg = sync_object_from_fmodel_json(context, obj, self.filepath)
            context.scene.uems.last_status = msg
            self.report({"INFO"}, msg)
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        return {"FINISHED"}


class UEMS_OT_SyncFModelJson(Operator):
    bl_idname = "uems.sync_fmodel_json"
    bl_label = "同步 FModel JSON"

    def execute(self, context):
        obj = context.active_object
        if obj is None or obj.type != "MESH":
            self.report({"ERROR"}, "请先选中目标 Mesh 物体。")
            return {"CANCELLED"}
        if not obj.uems.fmodel_mesh_json:
            bpy.ops.uems.sync_fmodel_json_file("INVOKE_DEFAULT")
            return {"FINISHED"}
        try:
            msg = sync_object_from_fmodel_json(context, obj, obj.uems.fmodel_mesh_json, obj.uems.fmodel_skel_json)
            context.scene.uems.last_status = msg
            self.report({"INFO"}, msg)
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        return {"FINISHED"}


class UEMS_OT_SyncSlotsFromBlenderMesh(Operator):
    bl_idname = "uems.sync_slots_from_blender"
    bl_label = "同步当前网格材质槽"

    def execute(self, context):
        obj = context.active_object
        if obj is None or obj.type != "MESH":
            self.report({"ERROR"}, "请先选中一个 Mesh 物体。")
            return {"CANCELLED"}
        obj.uems.is_configured = True
        for idx, ms in enumerate(obj.material_slots):
            if ms.material is not None:
                mcfg = ms.material.uems
                mcfg.is_configured = True
                if not mcfg.slot_name:
                    mcfg.slot_name = ms.material.name.split("__S", 1)[0].split(".", 1)[0]
        context.scene.uems.last_status = f"已同步 {len(obj.material_slots)} 个材质槽。"
        return {"FINISHED"}


class UEMS_OT_AutoPairDualPath(Operator):
    bl_idname = "uems.auto_pair_dual_path"
    bl_label = "自动配对 Body01 ↔ State01"
    bl_description = "一键补全白银之城主角另一形态覆盖路径（同时覆盖大世界/UI 与 序章/剧情）"

    def execute(self, context):
        try:
            msg = auto_pair_dual_target_path(context.active_object)
            context.scene.uems.last_status = msg
            self.report({"INFO"}, msg)
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        return {"FINISHED"}


class UEMS_OT_SelectMaterialSlot(Operator):
    bl_idname = "uems.select_material_slot"
    bl_label = "选中该材质槽"
    slot_index: IntProperty(default=0)

    def execute(self, context):
        obj = context.active_object
        if obj and obj.type == "MESH" and 0 <= self.slot_index < len(obj.material_slots):
            obj.active_material_index = self.slot_index
        return {"FINISHED"}


# ==================== Material Properties (EFF-Style) Operators ====================

def _get_context_material(context, material_name: str = ""):
    if material_name:
        return bpy.data.materials.get(material_name)
    mat = getattr(context, "material", None)
    if mat is not None:
        return mat
    obj = getattr(context, "active_object", None)
    return getattr(obj, "active_material", None) if obj else None


class UEMS_OT_ImportMaterialJson(Operator, ImportHelper):
    bl_idname = "uems.import_material_json"
    bl_label = "导入原版 MI JSON"
    bl_description = "从 FModel 导出的 MI_*.json 导入此材质的父材质、贴图槽（自动继承源贴图参数）与标量/颜色参数，并自动刷新视口预览"

    filename_ext = ".json"
    filter_glob: StringProperty(default="*.json", options={"HIDDEN"})
    material_name: StringProperty(default="", options={"HIDDEN"})

    def invoke(self, context, event):
        paths = resolve_effective_paths(context)
        fm_dir = str(paths.get("fmodel_content_dir", ""))
        if fm_dir and os.path.isdir(fm_dir) and not self.filepath:
            self.filepath = os.path.join(fm_dir, "")
        return super().invoke(context, event)

    def execute(self, context):
        mat = _get_context_material(context, self.material_name)
        if mat is None:
            self.report({"ERROR"}, "当前材质槽没有材质，请先新建或选择一个材质。")
            return {"CANCELLED"}
        try:
            msg = import_mi_json_to_material(context, mat, self.filepath)
            self.report({"INFO"}, msg)
        except Exception as exc:
            self.report({"ERROR"}, f"导入 MI JSON 失败: {exc}")
            return {"CANCELLED"}
        return {"FINISHED"}


class UEMS_OT_PickMaterialTexture(Operator, ImportHelper):
    bl_idname = "uems.pick_material_texture"
    bl_label = "选择替换贴图 (PNG)"
    bl_description = "选择本地 PNG/TGA/DDS 贴图覆写此贴图槽；压缩格式与 sRGB 自动继承源贴图并在打包时由 UE 转换"

    filter_glob: StringProperty(default="*.png;*.tga;*.jpg;*.jpeg;*.bmp;*.dds;*.exr;*.tif;*.tiff", options={"HIDDEN"})
    material_name: StringProperty(default="", options={"HIDDEN"})
    tex_index: IntProperty(default=-1, options={"HIDDEN"})

    def execute(self, context):
        mat = _get_context_material(context, self.material_name)
        if mat is None or not (0 <= self.tex_index < len(mat.uems.textures)):
            self.report({"ERROR"}, "找不到目标贴图槽。")
            return {"CANCELLED"}
        tp = mat.uems.textures[self.tex_index]
        tp.source_file = self.filepath
        self.report({"INFO"}, f"已设置 {tp.param_name} -> {os.path.basename(self.filepath)}")
        return {"FINISHED"}


class UEMS_OT_ClearMaterialTexture(Operator):
    bl_idname = "uems.clear_material_texture"
    bl_label = "清除贴图覆写"
    bl_description = "清除替换贴图，恢复沿用原版/默认贴图"

    material_name: StringProperty(default="", options={"HIDDEN"})
    tex_index: IntProperty(default=-1, options={"HIDDEN"})

    def execute(self, context):
        mat = _get_context_material(context, self.material_name)
        if mat is None or not (0 <= self.tex_index < len(mat.uems.textures)):
            return {"CANCELLED"}
        tp = mat.uems.textures[self.tex_index]
        tp.source_image = None
        tp.source_file = ""
        return {"FINISHED"}


class UEMS_OT_AddMaterialTextureParam(Operator):
    bl_idname = "uems.add_material_texture_param"
    bl_label = "添加贴图参数"
    bl_description = "手动添加一个 UE 材质贴图参数槽（例如 EmissiveMap / DetailNormal）"

    param_name: StringProperty(name="UE 贴图参数名", default="BaseMap")
    material_name: StringProperty(default="", options={"HIDDEN"})

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, width=320)

    def execute(self, context):
        mat = _get_context_material(context, self.material_name)
        if mat is None:
            return {"CANCELLED"}
        pname = self.param_name.strip()
        if not pname:
            return {"CANCELLED"}
        ensure_core_importable()
        from core.fmodel_parser import infer_texture_import_settings

        mcfg = mat.uems
        if any(t.param_name == pname for t in mcfg.textures):
            self.report({"WARNING"}, f"贴图槽 '{pname}' 已存在。")
            return {"CANCELLED"}
        tp = mcfg.textures.add()
        tp.param_name = pname
        comp, srgb, lod, tag = infer_texture_import_settings(pname)
        tp.compression_settings = comp
        tp.srgb = srgb
        tp.lod_group = lod
        tp.inherited_source = tag
        mcfg.is_configured = True
        return {"FINISHED"}


class UEMS_OT_AddMaterialParam(Operator):
    bl_idname = "uems.add_material_param"
    bl_label = "添加覆写参数"
    bl_description = "添加一个 UE 标量或颜色向量覆写参数"

    param_kind: EnumProperty(
        name="类型",
        items=[("SCALAR", "标量 (Float)", ""), ("VECTOR", "颜色 / 向量 (RGBA)", "")],
        default="SCALAR",
    )
    param_name: StringProperty(name="UE 参数名", default="Roughness")
    scalar_val: FloatProperty(name="初始数值", default=0.5, precision=4)
    vector_val: FloatVectorProperty(name="初始颜色", subtype="COLOR", size=4, default=(1.0, 1.0, 1.0, 1.0))
    material_name: StringProperty(default="", options={"HIDDEN"})

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, width=340)

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "param_kind", expand=True)
        layout.prop(self, "param_name")
        if self.param_kind == "SCALAR":
            layout.prop(self, "scalar_val")
        else:
            layout.prop(self, "vector_val")

    def execute(self, context):
        mat = _get_context_material(context, self.material_name)
        if mat is None:
            return {"CANCELLED"}
        pname = self.param_name.strip()
        if not pname:
            return {"CANCELLED"}
        mcfg = mat.uems
        mcfg.is_configured = True
        if self.param_kind == "SCALAR":
            sp = next((x for x in mcfg.scalars if x.name == pname), None) or mcfg.scalars.add()
            sp.name = pname
            sp.value = self.scalar_val
            sp.modified = True
            mcfg.ui_show_scalars = True
        else:
            vp = next((x for x in mcfg.vectors if x.name == pname), None) or mcfg.vectors.add()
            vp.name = pname
            vp.value = self.vector_val
            vp.modified = True
            mcfg.ui_show_vectors = True
        return {"FINISHED"}


class UEMS_OT_ResetMaterialParam(Operator):
    bl_idname = "uems.reset_material_param"
    bl_label = "恢复原值"

    material_name: StringProperty(default="", options={"HIDDEN"})
    param_kind: StringProperty(default="SCALAR", options={"HIDDEN"})
    param_index: IntProperty(default=-1, options={"HIDDEN"})

    def execute(self, context):
        mat = _get_context_material(context, self.material_name)
        if mat is None:
            return {"CANCELLED"}
        uems_props._SUPPRESS_PARAM_CALLBACK = True
        try:
            if self.param_kind == "SCALAR" and 0 <= self.param_index < len(mat.uems.scalars):
                sp = mat.uems.scalars[self.param_index]
                sp.value = sp.default_value
                sp.modified = False
            elif self.param_kind == "VECTOR" and 0 <= self.param_index < len(mat.uems.vectors):
                vp = mat.uems.vectors[self.param_index]
                vp.value = vp.default_value
                vp.modified = False
        finally:
            uems_props._SUPPRESS_PARAM_CALLBACK = False
        return {"FINISHED"}


class UEMS_OT_ReadNodeTextures(Operator):
    bl_idname = "uems.read_material_node_textures"
    bl_label = "从节点树读贴图"
    bl_description = "自动读取当前材质 Shader 节点树中已连接的 BaseColor / Normal / MRA 图片到覆写列表"

    def execute(self, context):
        mat = _get_context_material(context)
        if mat is None:
            return {"CANCELLED"}
        self.report({"INFO"}, read_textures_from_shader_nodes(mat))
        return {"FINISHED"}


class UEMS_OT_PreviewActiveMaterial(Operator):
    bl_idname = "uems.preview_active_material"
    bl_label = "刷新视口预览"

    def execute(self, context):
        mat = _get_context_material(context)
        if mat is None:
            return {"CANCELLED"}
        self.report({"INFO"}, sync_viewport_preview_for_material(mat))
        return {"FINISHED"}


class UEMS_OT_PreviewMaterialSlot(Operator):
    """Backward-compatible operator alias."""
    bl_idname = "uems.preview_material_slot"
    bl_label = "刷新材质视口预览"

    def execute(self, context):
        obj = context.active_object
        if obj and obj.type == "MESH" and obj.active_material:
            self.report({"INFO"}, sync_viewport_preview_for_material(obj.active_material))
            return {"FINISHED"}
        return {"CANCELLED"}


class UEMS_OT_AddModMaterialSlot(Operator):
    bl_idname = "uems.add_mod_material_slot"
    bl_label = "新建独立 Mod 材质槽"

    slot_name: StringProperty(name="新材质名", default="Mod_Outfit")
    mit_preset: EnumProperty(name="继承官方母模板", items=MIT_PRESET_ITEMS, default="MIT_CharacterPBR_TwoSide")

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, width=360)

    def execute(self, context):
        try:
            msg = add_new_mod_material_slot(context, context.active_object, self.slot_name, self.mit_preset)
            context.scene.uems.last_status = msg
            self.report({"INFO"}, msg)
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        return {"FINISHED"}


class UEMS_OT_ConvertAllToNewMI(Operator):
    bl_idname = "uems.convert_all_to_new_mi"
    bl_label = "全部转为新建继承材质"
    only_non_placeholder: BoolProperty(default=False)

    def execute(self, context):
        try:
            msg = convert_all_slots_to_new_mi(context, context.active_object, only_non_placeholder=self.only_non_placeholder)
            context.scene.uems.last_status = msg
            self.report({"INFO"}, msg)
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        return {"FINISHED"}


class UEMS_OT_CollapseOriginalSlots(Operator):
    bl_idname = "uems.collapse_original_slots"
    bl_label = "原版槽缩为隐藏占位三角"

    def execute(self, context):
        try:
            msg = collapse_original_slots_to_placeholders(context, context.active_object)
            context.scene.uems.last_status = msg
            self.report({"INFO"}, msg)
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        return {"FINISHED"}


# ==================== EFF-Style Toggle Group & Key Recorder Operators ====================

class UEMS_OT_RecordToggleHotkey(Operator):
    """EFF-style modal hotkey recorder: press any key or Alt/Ctrl/Shift + key to bind to UE ModHub."""

    bl_idname = "uems.record_toggle_hotkey"
    bl_label = "录制切换快捷键"
    bl_description = "点击后按下键盘按键（支持 Alt / Ctrl / Shift 组合键）；Backspace 清除为仅 UI；Esc 取消"

    def _status(self, context, text=None):
        ws = getattr(context, "workspace", None)
        if ws and hasattr(ws, "status_text_set"):
            ws.status_text_set(text=text)

    def invoke(self, context, event):
        s = context.scene.uems
        if not (0 <= s.active_toggle_group_index < len(s.toggle_groups)):
            return {"CANCELLED"}
        self._group_idx = s.active_toggle_group_index
        g = s.toggle_groups[self._group_idx]
        self._status(context, f"录制「{g.group_name}」快捷键：请按下任意键或组合键；Backspace 清除；Esc 取消")
        context.window_manager.modal_handler_add(self)
        self.report({"INFO"}, f"请按下「{g.group_name}」的游戏快捷键（Esc 取消，Backspace 清除）")
        return {"RUNNING_MODAL"}

    def modal(self, context, event):
        kind, payload = classify_ue_key_event(event)
        if kind == "WAIT":
            return {"RUNNING_MODAL"}
        if kind == "CANCEL":
            self._status(context)
            return {"CANCELLED"}
        s = context.scene.uems
        if not (0 <= self._group_idx < len(s.toggle_groups)):
            self._status(context)
            return {"CANCELLED"}
        g = s.toggle_groups[self._group_idx]
        if kind == "CLEAR":
            g.modifier = "None"
            g.hotkey = "None"
            self._status(context)
            self.report({"INFO"}, f"「{g.group_name}」已清除快捷键（仅 UI 面板切换）")
            if getattr(context, "area", None):
                context.area.tag_redraw()
            return {"FINISHED"}
        if kind == "KEY" and payload is not None:
            mod, ue_key = payload
            g.modifier = mod
            g.hotkey = ue_key
            self._status(context)
            self.report({"INFO"}, f"「{g.group_name}」快捷键已设为: {format_ue_hotkey(mod, ue_key)}")
            if getattr(context, "area", None):
                context.area.tag_redraw()
            return {"FINISHED"}
        self.report({"WARNING"}, "该按键暂不支持直接映射 UE 快捷键，请换一个键或点击铅笔手动选择")
        return {"RUNNING_MODAL"}

    def cancel(self, context):
        self._status(context)


class UEMS_OT_PickToggleHotkeyManual(Operator):
    bl_idname = "uems.pick_toggle_hotkey_manual"
    bl_label = "手动选择快捷键"
    bl_description = "从列表手动选择修饰键与 UE 按键"

    modifier: EnumProperty(name="修饰键", items=UE_MODIFIER_ITEMS, default="None")
    hotkey: EnumProperty(name="按键", items=UE_HOTKEY_ITEMS, default="NumPadOne")

    def invoke(self, context, event):
        s = context.scene.uems
        if not (0 <= s.active_toggle_group_index < len(s.toggle_groups)):
            return {"CANCELLED"}
        g = s.toggle_groups[s.active_toggle_group_index]
        self.modifier = g.modifier if g.modifier in {x[0] for x in UE_MODIFIER_ITEMS} else "None"
        valid_keys = {x[0] for x in UE_HOTKEY_ITEMS}
        self.hotkey = g.hotkey if g.hotkey in valid_keys else "None"
        return context.window_manager.invoke_props_dialog(self, width=300)

    def execute(self, context):
        s = context.scene.uems
        if not (0 <= s.active_toggle_group_index < len(s.toggle_groups)):
            return {"CANCELLED"}
        g = s.toggle_groups[s.active_toggle_group_index]
        g.modifier = self.modifier
        g.hotkey = self.hotkey
        return {"FINISHED"}


class UEMS_OT_ClearToggleHotkey(Operator):
    bl_idname = "uems.clear_toggle_hotkey"
    bl_label = "清除快捷键 (仅 UI)"

    def execute(self, context):
        s = context.scene.uems
        if 0 <= s.active_toggle_group_index < len(s.toggle_groups):
            g = s.toggle_groups[s.active_toggle_group_index]
            g.modifier = "None"
            g.hotkey = "None"
        return {"FINISHED"}


class UEMS_OT_AddToggleGroup(Operator):
    bl_idname = "uems.add_toggle_group"
    bl_label = "新建切换组"
    bl_description = "新建一个按键切换组（支持多选网格按显隐控制，或按材质槽控制）"

    def execute(self, context):
        s = context.scene.uems
        mod, key = pick_next_default_hotkey(context.scene)
        g = s.toggle_groups.add()
        idx = len(s.toggle_groups) - 1
        g.group_id = f"group_{idx}"
        g.group_name = f"切换组 {idx + 1}"
        g.modifier = mod
        g.hotkey = key
        g.default_state = 0
        s.active_toggle_group_index = idx

        st0 = g.states.add()
        st0.name = "显示"
        st1 = g.states.add()
        st1.name = "隐藏"
        g.active_state_index = 0

        # EFF-style: auto-seed with currently selected Mesh objects!
        added = add_selected_meshes_to_group(context, g)
        if added > 0:
            self.report({"INFO"}, f"已新建切换组「{g.group_name}」并加入 {added} 个所选网格")
        return {"FINISHED"}


class UEMS_OT_RemoveToggleGroup(Operator):
    bl_idname = "uems.remove_toggle_group"
    bl_label = "删除切换组"

    def execute(self, context):
        s = context.scene.uems
        idx = s.active_toggle_group_index
        if 0 <= idx < len(s.toggle_groups):
            s.toggle_groups.remove(idx)
            s.active_toggle_group_index = max(0, idx - 1)
        return {"FINISHED"}


class UEMS_OT_ToggleMemberAddSelectedMeshes(Operator):
    bl_idname = "uems.toggle_member_add_selected_meshes"
    bl_label = "加入所选网格"
    bl_description = "将当前 3D 视口中选中的全部网格物体加入本切换组（仿 EFF：隐藏网格即隐藏它对应的全部材质）"

    def execute(self, context):
        s = context.scene.uems
        if not (0 <= s.active_toggle_group_index < len(s.toggle_groups)):
            return {"CANCELLED"}
        g = s.toggle_groups[s.active_toggle_group_index]
        added = add_selected_meshes_to_group(context, g)
        if added > 0:
            self.report({"INFO"}, f"已加入 {added} 个所选网格到「{g.group_name}」")
        else:
            sel_meshes = [o for o in context.selected_objects if o.type == "MESH"]
            if not sel_meshes:
                self.report({"WARNING"}, "请先在视口或大纲中选中至少一个 Mesh 物体。")
                return {"CANCELLED"}
            self.report({"INFO"}, "所选网格均已在本切换组内。")
        return {"FINISHED"}


class UEMS_OT_ToggleStateCaptureViewport(Operator):
    bl_idname = "uems.toggle_state_capture_viewport"
    bl_label = "捕获视口显隐"
    bl_description = "读取本切换组内各网格当前的视口显隐状态并保存到当前切换状态（仿 EFF 工作流）"

    def execute(self, context):
        s = context.scene.uems
        if not (0 <= s.active_toggle_group_index < len(s.toggle_groups)):
            return {"CANCELLED"}
        g = s.toggle_groups[s.active_toggle_group_index]
        if not (0 <= g.active_state_index < len(g.states)):
            return {"CANCELLED"}
        msg = capture_viewport_visibility_to_state(context, g, g.states[g.active_state_index])
        self.report({"INFO"}, msg)
        return {"FINISHED"}


class UEMS_OT_ToggleMemberAddActive(Operator):
    bl_idname = "uems.toggle_member_add_active"
    bl_label = "加入当前材质"
    bl_description = "将当前物体选中的活动材质槽加入本切换组"

    def execute(self, context):
        s = context.scene.uems
        obj = context.active_object
        if obj is None or obj.type != "MESH" or obj.active_material is None:
            self.report({"ERROR"}, "请先选中一个 Mesh 物体并在材质槽中选择要加入的材质。")
            return {"CANCELLED"}
        if not (0 <= s.active_toggle_group_index < len(s.toggle_groups)):
            return {"CANCELLED"}
        g = s.toggle_groups[s.active_toggle_group_index]
        added = add_member_material_to_group(g, obj.active_material, slot_index=obj.active_material_index)
        if added:
            self.report({"INFO"}, f"已加入材质 '{obj.active_material.name}' 到「{g.group_name}」")
        else:
            self.report({"INFO"}, f"材质 '{obj.active_material.name}' 已在组内。")
        return {"FINISHED"}


class UEMS_OT_ToggleMemberPickItem(bpy.types.PropertyGroup):
    slot_index: IntProperty()
    mat_name: StringProperty()
    selected: BoolProperty(default=False)


class UEMS_OT_ToggleMemberSelectDialog(Operator):
    """EFF-style multi-select checklist to pick which material slots belong to the active toggle group."""

    bl_idname = "uems.toggle_member_select_dialog"
    bl_label = "勾选组内材质"
    bl_description = "勾选属于本切换组的材质槽（例如将「丝袜」和「光腿」加入同一组做互斥切换）"

    items: CollectionProperty(type=UEMS_OT_ToggleMemberPickItem)

    def invoke(self, context, event):
        s = context.scene.uems
        obj = context.active_object
        if obj is None or obj.type != "MESH" or len(obj.material_slots) == 0:
            self.report({"ERROR"}, "请先选中包含材质槽的 Mesh 物体。")
            return {"CANCELLED"}
        if not (0 <= s.active_toggle_group_index < len(s.toggle_groups)):
            return {"CANCELLED"}
        g = s.toggle_groups[s.active_toggle_group_index]
        existing_mats = {m.material for m in g.members if m.material is not None}

        self.items.clear()
        seen_mats = set()
        for idx, ms in enumerate(obj.material_slots):
            if ms.material is None or ms.material in seen_mats:
                continue
            seen_mats.add(ms.material)
            it = self.items.add()
            it.slot_index = idx
            it.mat_name = ms.material.name
            it.selected = ms.material in existing_mats
        return context.window_manager.invoke_props_dialog(self, width=360)

    def draw(self, context):
        layout = self.layout
        layout.label(text="勾选纳入当前切换组控制的材质:", icon="MATERIAL")
        col = layout.column(align=True)
        for it in self.items:
            col.prop(it, "selected", text=f"[{it.slot_index}] {it.mat_name}")

    def execute(self, context):
        s = context.scene.uems
        obj = context.active_object
        if obj is None or not (0 <= s.active_toggle_group_index < len(s.toggle_groups)):
            return {"CANCELLED"}
        g = s.toggle_groups[s.active_toggle_group_index]
        g.members.clear()
        for it in self.items:
            if it.selected:
                mat = bpy.data.materials.get(it.mat_name)
                if mat is not None:
                    mb = g.members.add()
                    mb.material = mat
                    mb.slot_index = it.slot_index
                    mb.slot_name = mat.name
        sync_toggle_group_states_to_members(g)
        self.report({"INFO"}, f"「{g.group_name}」已更新为 {len(g.members)} 个受控材质。")
        return {"FINISHED"}


class UEMS_OT_ToggleMemberRemove(Operator):
    bl_idname = "uems.toggle_member_remove"
    bl_label = "移出组内材质"
    member_index: IntProperty(default=-1, options={"HIDDEN"})

    def execute(self, context):
        s = context.scene.uems
        if 0 <= s.active_toggle_group_index < len(s.toggle_groups):
            remove_member_from_group(s.toggle_groups[s.active_toggle_group_index], self.member_index)
        return {"FINISHED"}


class UEMS_OT_ToggleStateAction(Operator):
    """Unified EFF-style state operator: ADD / REMOVE / MOVE_UP / MOVE_DOWN / SET_DEFAULT / PREVIEW."""

    bl_idname = "uems.toggle_state_action"
    bl_label = "编辑切换状态"
    action: StringProperty(default="ADD")
    state_index: IntProperty(default=-1)

    def execute(self, context):
        s = context.scene.uems
        if not (0 <= s.active_toggle_group_index < len(s.toggle_groups)):
            return {"CANCELLED"}
        g = s.toggle_groups[s.active_toggle_group_index]
        idx = self.state_index if self.state_index >= 0 else g.active_state_index

        if self.action == "ADD":
            st = g.states.add()
            st.name = f"状态 {len(g.states)}"
            sync_toggle_group_states_to_members(g)
            g.active_state_index = len(g.states) - 1
        elif self.action == "REMOVE":
            if len(g.states) <= 2:
                self.report({"WARNING"}, "切换组至少需要保留 2 个状态。")
                return {"CANCELLED"}
            if 0 <= idx < len(g.states):
                g.states.remove(idx)
                g.active_state_index = max(0, min(g.active_state_index, len(g.states) - 1))
                g.default_state = max(0, min(g.default_state, len(g.states) - 1))
        elif self.action == "MOVE_UP" and 0 < idx < len(g.states):
            g.states.move(idx, idx - 1)
            if g.default_state == idx:
                g.default_state = idx - 1
            elif g.default_state == idx - 1:
                g.default_state = idx
            g.active_state_index = idx - 1
        elif self.action == "MOVE_DOWN" and 0 <= idx < len(g.states) - 1:
            g.states.move(idx, idx + 1)
            if g.default_state == idx:
                g.default_state = idx + 1
            elif g.default_state == idx + 1:
                g.default_state = idx
            g.active_state_index = idx + 1
        elif self.action == "SET_DEFAULT" and 0 <= idx < len(g.states):
            g.default_state = idx
        elif self.action == "PREVIEW" and 0 <= idx < len(g.states):
            g.active_state_index = idx
            st = g.states[idx]
            has_mesh_flags = any(getattr(sf, "target_object", None) is not None for sf in st.slot_flags)
            obj = context.active_object
            if not has_mesh_flags and (obj is None or obj.type != "MESH"):
                self.report({"ERROR"}, "请先选中 Mesh 物体再预览材质槽切换。")
                return {"CANCELLED"}
            self.report({"INFO"}, apply_toggle_state_preview(obj, st))
        return {"FINISHED"}


class UEMS_OT_AddToggleState(Operator):
    """Backward-compatible alias."""
    bl_idname = "uems.add_toggle_state"
    bl_label = "新增状态"

    def execute(self, context):
        return bpy.ops.uems.toggle_state_action(action="ADD")


class UEMS_OT_RemoveToggleState(Operator):
    """Backward-compatible alias."""
    bl_idname = "uems.remove_toggle_state"
    bl_label = "删除状态"

    def execute(self, context):
        return bpy.ops.uems.toggle_state_action(action="REMOVE")


class UEMS_OT_PreviewToggleState(Operator):
    bl_idname = "uems.preview_toggle_state"
    bl_label = "预览当前状态"

    def execute(self, context):
        return bpy.ops.uems.toggle_state_action(action="PREVIEW")


class UEMS_OT_ResetTogglePreview(Operator):
    bl_idname = "uems.reset_toggle_preview"
    bl_label = "恢复全部显示"

    def execute(self, context):
        obj = context.active_object
        self.report({"INFO"}, reset_toggle_preview(obj if (obj and obj.type == "MESH") else None))
        return {"FINISHED"}


# ==================== Morph / Physics / Anim / Validation / Cook Operators ====================

def _infer_icon_for_name(name: str) -> str:
    low = (name or "").lower()
    if any(k in low for k in ("coat", "jacket", "cloak", "cape", "外套", "大衣", "披风")):
        return "coat"
    if any(k in low for k in ("coattail", "tail_coat", "后摆", "燕尾", "拖尾")):
        return "coattail"
    if any(k in low for k in ("front_skirt", "skirtfront", "前裙", "前摆")):
        return "front_skirt"
    if any(k in low for k in ("sleeve", "袖")):
        return "sleeves"
    if any(k in low for k in ("glove", "手套")):
        return "gloves"
    if any(k in low for k in ("collar", "choker", "项圈", "领结", "领")):
        return "collar"
    if any(k in low for k in ("ribbon", "bow", "蝴蝶结", "丝带")):
        return "ribbon"
    if any(k in low for k in ("dress", "连衣裙")):
        return "dress"
    if any(k in low for k in ("short", "短裤", "安全裤")):
        return "shorts"
    if any(k in low for k in ("weapon", "sword", "gun", "武器", "剑")):
        return "weapon"
    if any(k in low for k in ("wing", "翅膀")):
        return "wings"
    if any(k in low for k in ("tail", "尾巴")):
        return "tail"
    if any(k in low for k in ("glass", "眼镜")):
        return "glasses"
    if any(k in low for k in ("hat", "cap", "beret", "帽")):
        return "hat"
    if any(k in low for k in ("fx", "glow", "effect", "特效", "发光")):
        return "fx"
    if any(k in low for k in ("breast", "boob", "chest", "nip", "bust", "胸")):
        return "chest"
    if any(k in low for k in ("bra", "lingerie", "内衣")):
        return "bra"
    if any(k in low for k in ("panty", "panties", "brief", "underwear", "内裤")):
        return "panties"
    if any(k in low for k in ("skirt", "裙")):
        return "skirt"
    if any(k in low for k in ("vagina", "pussy", "vulva")):
        return "vagina"
    if any(k in low for k in ("anus", "anal")):
        return "anus"
    if any(k in low for k in ("stocking", "hose", "sock", "tights", "丝袜", "袜")):
        return "stockings"
    if any(k in low for k in ("shoe", "boot", "heel", "鞋", "靴")):
        return "shoes"
    if any(k in low for k in ("hair", "bang", "发")):
        return "hair"
    if any(k in low for k in ("acc", "ring", "neck", "饰", "配饰")):
        return "accessory"
    if any(k in low for k in ("butt", "hip", "thigh", "waist", "body", "素体", "身体")):
        return "body"
    if any(k in low for k in ("top", "shirt", "cloth", "上衣", "衣")):
        return "clothes"
    return "clothes"


# ==================== Full-Pipeline Productivity & UI Library Operators ====================

class UEMS_OT_CleanupWeightsTransforms(Operator):
    bl_idname = "uems.cleanup_weights_transforms"
    bl_label = "一键清理权重与变换"
    bl_description = "自动清理骨架外无效顶点组、限制单顶点≤8骨并归一化、KDTree就近补齐0权重顶点、重置残留Pose并应用安全缩放"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        _, sel_meshes = resolve_export_selection(context)
        if not sel_meshes:
            self.report({"ERROR"}, "请先选中一个或多个 Mesh 物体。")
            return {"CANCELLED"}
        msg = cleanup_weights_and_transforms(context, sel_meshes, max_influences=8, fix_unweighted=True, reset_pose=True)
        context.scene.uems.last_status = msg
        self.report({"INFO"}, msg)
        return {"FINISHED"}


class UEMS_OT_SelectAllCharacterParts(Operator):
    bl_idname = "uems.select_all_character_parts"
    bl_label = "全选角色全部部件"
    bl_description = "一键全选与当前角色共享同一骨架的所有可见 Mesh 部件（含切换组引用部件），防止漏选缺件"

    def execute(self, context):
        msg = select_all_character_parts(context)
        context.scene.uems.last_status = msg
        self.report({"INFO"}, msg)
        return {"FINISHED"}


def _scene_mesh_ref_items(self, context):
    items = [("__CUSTOM__", "手动指定 RGB + Alpha", "不使用参考模型，直接填描边颜色与 Alpha")]
    for o in bpy.data.objects:
        if o.type == "MESH" and o.data and len(o.data.color_attributes) > 0:
            items.append((o.name, f"吸取自: {o.name}", f"从 '{o.name}' 采样平均描边顶点色 RGB 与 Alpha"))
    return items


class UEMS_OT_TransferOutlineVertexColor(Operator):
    bl_idname = "uems.transfer_outline_vertex_color"
    bl_label = "描边顶点色吸取 / 修复"
    bl_description = "从原版角色模型吸取描边 RGB+Alpha 并写入当前所选网格，或手动设置描边颜色与线宽 Alpha"
    bl_options = {"REGISTER", "UNDO"}

    ref_mesh_name: EnumProperty(name="来源", items=_scene_mesh_ref_items)
    custom_rgb: FloatVectorProperty(
        name="描边颜色 (RGB)", subtype="COLOR", size=3, default=(0.5, 0.5, 0.5), min=0.0, max=1.0
    )
    target_alpha: FloatProperty(name="描边线宽 (Alpha)", default=0.5, min=0.0, max=1.0, precision=2)
    overwrite_rgb: BoolProperty(name="同时覆盖 RGB 颜色", default=True)

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, width=380)

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "ref_mesh_name")
        if self.ref_mesh_name == "__CUSTOM__":
            layout.prop(self, "custom_rgb")
            layout.prop(self, "target_alpha")
        layout.prop(self, "overwrite_rgb")

    def execute(self, context):
        _, sel_meshes = resolve_export_selection(context)
        if not sel_meshes:
            self.report({"ERROR"}, "请先选中目标 Mesh 物体。")
            return {"CANCELLED"}
        ref_obj = bpy.data.objects.get(self.ref_mesh_name) if self.ref_mesh_name != "__CUSTOM__" else None
        msg = transfer_outline_vertex_color(
            sel_meshes,
            ref_obj=ref_obj,
            color_rgb=tuple(self.custom_rgb),
            target_alpha=float(self.target_alpha),
            overwrite_rgb=bool(self.overwrite_rgb),
        )
        context.scene.uems.last_status = msg
        self.report({"INFO"}, msg)
        return {"FINISHED"}


def _scene_game_material_items(self, context):
    pairs = list_scene_configured_game_materials()
    if not pairs:
        return [("__NONE__", "场景中暂无已绑定 UE 路径的游戏材质", "请先导入 PSK 或 MI JSON")]
    items = []
    for m, owner in pairs:
        mi_short = (m.uems.original_mi_path or m.uems.parent_path or "").rsplit("/", 1)[-1]
        items.append((m.name, f"{m.name}  [{owner} -> {mi_short}]", f"继承 {m.uems.original_mi_path or m.uems.parent_path}"))
    return items


class UEMS_OT_CloneInheritSceneMaterial(Operator):
    bl_idname = "uems.clone_inherit_scene_material"
    bl_label = "从场景借用 / 继承材质"
    bl_description = "从本模型或场景中其他游戏角色模型克隆材质并自动继承其原版 MI（未改贴图与参数零拷贝沿用原版）"
    bl_options = {"REGISTER", "UNDO"}

    source_mat_name: EnumProperty(name="源游戏材质", items=_scene_game_material_items)
    new_mat_name: StringProperty(name="新材质名 (留空自动)", default="")
    replace_active_slot: BoolProperty(
        name="替换当前选中材质槽 (不勾选则新增槽)",
        default=True,
    )
    copy_overrides: BoolProperty(
        name="连同已覆写贴图/参数一起复制",
        description="默认关闭：只继承源材质的原版 MI 与槽位结构，贴图与参数从干净原版起步",
        default=False,
    )

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self, width=440)

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "source_mat_name")
        layout.prop(self, "new_mat_name")
        layout.prop(self, "replace_active_slot")
        layout.prop(self, "copy_overrides")

    def execute(self, context):
        obj = context.active_object
        if obj is None or obj.type != "MESH":
            self.report({"ERROR"}, "请先选中目标 Mesh 物体。")
            return {"CANCELLED"}
        if self.source_mat_name == "__NONE__":
            self.report({"ERROR"}, "场景中没有可借用的游戏材质，请先导入一个游戏 PSK 或 MI JSON。")
            return {"CANCELLED"}
        src_mat = bpy.data.materials.get(self.source_mat_name)
        slot_idx = obj.active_material_index if (self.replace_active_slot and len(obj.material_slots) > 0) else -1
        try:
            _, msg = clone_inherit_scene_material(
                context,
                obj,
                src_mat,
                slot_index=slot_idx,
                new_name=self.new_mat_name,
                copy_overrides=bool(self.copy_overrides),
            )
            context.scene.uems.last_status = msg
            self.report({"INFO"}, msg)
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


def _existing_toggle_group_items(self, context):
    items = [("-1", "+ 新建切换组", "为分离出的部件创建全新的切换组（默认含 显示/隐藏 两态）")]
    if context and context.scene and hasattr(context.scene, "uems"):
        for idx, g in enumerate(context.scene.uems.toggle_groups):
            items.append((str(idx), f"加入已有组: {g.group_name}", f"追加为 '{g.group_name}' 的受控部件"))
    return items


class UEMS_OT_SeparateFacesToToggleGroup(Operator):
    bl_idname = "uems.separate_faces_to_toggle_group"
    bl_label = "分离所选面并建切换组"
    bl_description = "编辑模式选好局部服装面后一键分离为独立部件（自动继承骨架），并直接新建或加入切换组"
    bl_options = {"REGISTER", "UNDO"}

    target_group: EnumProperty(name="目标切换组", items=_existing_toggle_group_items)
    group_name: StringProperty(name="新切换组名称", default="服装部件")
    part_name: StringProperty(name="分离物体名 (留空自动)", default="")
    ui_style: EnumProperty(name="面板 UI 样式", items=TOGGLE_UI_STYLE_ITEMS, default="card")

    def invoke(self, context, event):
        act = context.active_object
        if act is not None and act.type == "MESH":
            self.part_name = ""
        return context.window_manager.invoke_props_dialog(self, width=380)

    def draw(self, context):
        layout = self.layout
        act = context.active_object
        if act and act.mode == "EDIT":
            layout.label(text="将把当前编辑模式选中的面分离为独立部件", icon="EDITMODE_HLT")
            layout.prop(self, "part_name")
        else:
            layout.label(text="物体模式：将把当前所选网格直接加入切换组", icon="OBJECT_DATAMODE")
        layout.prop(self, "target_group")
        if self.target_group == "-1":
            layout.prop(self, "group_name")
            layout.prop(self, "ui_style")

    def execute(self, context):
        try:
            tgt_idx = int(self.target_group)
            icon_id = _infer_icon_for_name(self.group_name or self.part_name)
            msg = separate_selected_faces_to_toggle_group(
                context,
                group_name=self.group_name,
                part_name=self.part_name,
                target_group_index=tgt_idx,
                icon_id=icon_id,
                ui_style=self.ui_style,
            )
            context.scene.uems.last_status = msg
            self.report({"INFO"}, msg)
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


class UEMS_OT_PreviewExportSlots(Operator):
    bl_idname = "uems.preview_export_slots"
    bl_label = "导出槽位预览"
    bl_description = "不执行 UE 烘焙，提前模拟多选合并、自动拆槽与原版 0..V-1 槽序重排结果"

    _rows: list = []

    def invoke(self, context, event):
        try:
            UEMS_OT_PreviewExportSlots._rows = preview_final_export_slots(context)
        except Exception as exc:
            self.report({"ERROR"}, f"槽位预演失败: {exc}")
            return {"CANCELLED"}
        if not UEMS_OT_PreviewExportSlots._rows:
            self.report({"WARNING"}, "请先选中一个或多个角色 Mesh 物体。")
            return {"CANCELLED"}
        return context.window_manager.invoke_popup(self, width=560)

    def draw(self, context):
        layout = self.layout
        rows = UEMS_OT_PreviewExportSlots._rows
        s = context.scene.uems
        mode_str = "按键切换版 (自动拆槽)" if s.include_toggles else "纯净无切换免费版"
        layout.label(text=f"最终导出 UE 材质槽位预览 · 共 {len(rows)} 槽 ({mode_str})", icon="MATERIAL")
        layout.separator()
        for r in rows:
            box = layout.box()
            top = box.row(align=True)
            tag = "原版区" if r["is_vanilla_range"] else "Mod区"
            mode_lbl = "复用原版" if r["mode"] == "reuse_original" else "新建继承"
            top.label(text=f"[{r['slot_index']}] {r['slot_name']} ({tag}) · {mode_lbl}", icon="CHECKMARK" if "(" not in r["parent"] else "ERROR")
            top.label(text=f"{r['faces']} 面")
            sub = box.row(align=True)
            sub.label(text=f"材质: {r['fbx_material']}  ->  父: {r['parent']}")
            if r["toggles"]:
                sub.label(text=f"切换: {', '.join(r['toggles'])}", icon="KEYINGSET")

    def execute(self, context):
        return {"FINISHED"}


class UEMS_OT_SetToggleGroupIcon(Operator):
    bl_idname = "uems.set_toggle_group_icon"
    bl_label = "应用图标"
    icon_key: StringProperty()

    def execute(self, context):
        s = context.scene.uems
        if 0 <= s.active_toggle_group_index < len(s.toggle_groups):
            g = s.toggle_groups[s.active_toggle_group_index]
            g.icon_id = self.icon_key
            g.custom_icon_file = ""
        return {"FINISHED"}


class UEMS_OT_PickToggleIconVisual(Operator):
    bl_idname = "uems.pick_toggle_icon_visual"
    bl_label = "可视化选择图标"
    bl_description = "打开 28 枚内置极简线稿图标缩略图库（带预览图），点击即可选用"

    def invoke(self, context, event):
        return context.window_manager.invoke_popup(self, width=480)

    def draw(self, context):
        layout = self.layout
        s = context.scene.uems
        cur_icon = ""
        if 0 <= s.active_toggle_group_index < len(s.toggle_groups):
            cur_icon = s.toggle_groups[s.active_toggle_group_index].icon_id
        layout.label(text="内置 ModHub UI 图标库（点击缩略图直接选用）", icon="IMAGE_DATA")
        grid = layout.grid_flow(row_major=True, columns=4, even_columns=True, even_rows=True, align=True)
        for key, label, _ in MOD_ICON_ITEMS:
            short_lbl = label.split("/", 1)[0].strip()
            ico_val = _get_preview_icon_id(key)
            op = grid.operator(
                "uems.set_toggle_group_icon",
                text=short_lbl,
                icon_value=ico_val if ico_val else 0,
                icon="NONE" if ico_val else "MATERIAL",
                depress=(key == cur_icon),
            )
            op.icon_key = key

    def execute(self, context):
        return {"FINISHED"}


class UEMS_OT_PickCustomToggleIcon(Operator, ImportHelper):
    bl_idname = "uems.pick_custom_toggle_icon"
    bl_label = "选本地 PNG 图标"
    bl_description = "为当前切换组指定一张自定义本地 PNG 图标，打包时自动编入 Chunk 99"
    filename_ext = ".png"
    filter_glob: StringProperty(default="*.png;*.tga;*.jpg;*.jpeg", options={"HIDDEN"})

    def execute(self, context):
        s = context.scene.uems
        if 0 <= s.active_toggle_group_index < len(s.toggle_groups):
            g = s.toggle_groups[s.active_toggle_group_index]
            g.custom_icon_file = bpy.path.abspath(self.filepath)
            self.report({"INFO"}, f"已绑定自定义图标: {os.path.basename(g.custom_icon_file)}")
            return {"FINISHED"}
        return {"CANCELLED"}


class UEMS_OT_ClearCustomToggleIcon(Operator):
    bl_idname = "uems.clear_custom_toggle_icon"
    bl_label = "清除自定义图标"

    def execute(self, context):
        s = context.scene.uems
        if 0 <= s.active_toggle_group_index < len(s.toggle_groups):
            s.toggle_groups[s.active_toggle_group_index].custom_icon_file = ""
        return {"FINISHED"}


class UEMS_OT_CapturePartIconThumbnail(Operator):
    bl_idname = "uems.capture_part_icon_thumbnail"
    bl_label = "视口截部件图标"
    bl_description = "从当前 3D 视口一键截取透明背景 128×128 缩略图，自动绑定为该切换组的自定义游戏内 UI 图标"

    def execute(self, context):
        s = context.scene.uems
        if not (0 <= s.active_toggle_group_index < len(s.toggle_groups)):
            self.report({"ERROR"}, "请先选中一个切换组。")
            return {"CANCELLED"}
        g = s.toggle_groups[s.active_toggle_group_index]
        paths = resolve_effective_paths(context)
        icons_dir = os.path.join(str(paths["work_dir"]), "custom_icons")
        os.makedirs(icons_dir, exist_ok=True)
        safe_gid = "".join(c if c.isalnum() or c == "_" else "_" for c in (g.group_id or "group")) or "group"
        out_png = os.path.join(icons_dir, f"ic_{safe_gid}.png")

        scene = context.scene
        rd = scene.render
        prev_res_x, prev_res_y, prev_pct = rd.resolution_x, rd.resolution_y, rd.resolution_percentage
        prev_trans = rd.film_transparent
        prev_fmt = rd.image_settings.file_format
        prev_cm = rd.image_settings.color_mode
        prev_fp = rd.filepath
        try:
            rd.resolution_x = 128
            rd.resolution_y = 128
            rd.resolution_percentage = 100
            rd.film_transparent = True
            rd.image_settings.file_format = "PNG"
            rd.image_settings.color_mode = "RGBA"
            rd.filepath = out_png
            bpy.ops.render.opengl(write_still=True)
            if not os.path.isfile(out_png):
                raise RuntimeError("OpenGL 视口截图未生成文件，请在 3D 视口内点击。")
            g.custom_icon_file = out_png
            self.report({"INFO"}, f"已截取自定义 UI 图标: {out_png}")
            return {"FINISHED"}
        except Exception as exc:
            self.report({"ERROR"}, f"截图失败: {exc}")
            return {"CANCELLED"}
        finally:
            rd.resolution_x, rd.resolution_y, rd.resolution_percentage = prev_res_x, prev_res_y, prev_pct
            rd.film_transparent = prev_trans
            rd.image_settings.file_format = prev_fmt
            rd.image_settings.color_mode = prev_cm
            rd.filepath = prev_fp


class UEMS_OT_SyncMorphSliders(Operator):
    bl_idname = "uems.sync_morph_sliders"
    bl_label = "从网格形态键同步"

    def execute(self, context):
        obj = context.active_object
        if obj is None or obj.type != "MESH":
            self.report({"ERROR"}, "请先选中包含形态键的 Mesh 物体。")
            return {"CANCELLED"}
        sk = obj.data.shape_keys
        if not sk or len(sk.key_blocks) <= 1:
            self.report({"WARNING"}, f"物体 '{obj.name}' 没有非 Basis 形态键。")
            return {"CANCELLED"}
        s = context.scene.uems
        existing = {m.morph_name: m for m in s.morph_sliders}
        added = 0
        for kb in sk.key_blocks[1:]:
            item = existing.get(kb.name)
            if item is None:
                item = s.morph_sliders.add()
                item.morph_name = kb.name
                item.display_name = kb.name
                item.icon_id = _infer_icon_for_name(kb.name)
                added += 1
            item.min_value = float(kb.slider_min)
            item.max_value = float(kb.slider_max)
            item.default_value = float(kb.value)
        obj.uems.import_morph_targets = True
        self.report({"INFO"}, f"已同步 {len(sk.key_blocks) - 1} 个形态键滑块 (新增 {added})。")
        return {"FINISHED"}


class UEMS_OT_AddMorphSlider(Operator):
    bl_idname = "uems.add_morph_slider"
    bl_label = "新增形态键滑块"

    def execute(self, context):
        s = context.scene.uems
        item = s.morph_sliders.add()
        item.morph_name = f"Morph_{len(s.morph_sliders)}"
        item.display_name = item.morph_name
        s.active_morph_slider_index = len(s.morph_sliders) - 1
        return {"FINISHED"}


class UEMS_OT_RemoveMorphSlider(Operator):
    bl_idname = "uems.remove_morph_slider"
    bl_label = "删除形态键滑块"

    def execute(self, context):
        s = context.scene.uems
        idx = s.active_morph_slider_index
        if 0 <= idx < len(s.morph_sliders):
            s.morph_sliders.remove(idx)
            s.active_morph_slider_index = max(0, idx - 1)
        return {"FINISHED"}


class UEMS_OT_AddPhysicsChain(Operator):
    bl_idname = "uems.add_physics_chain"
    bl_label = "添加物理骨链"

    def execute(self, context):
        s = context.scene.uems
        ch = s.physics_chains.add()
        bone_name = ""
        if context.active_pose_bone:
            bone_name = context.active_pose_bone.name
        elif context.active_bone:
            bone_name = context.active_bone.name
        ch.root_bone = bone_name
        ch.chain_name = bone_name or f"Chain_{len(s.physics_chains)}"
        s.active_physics_chain_index = len(s.physics_chains) - 1
        return {"FINISHED"}


class UEMS_OT_RemovePhysicsChain(Operator):
    bl_idname = "uems.remove_physics_chain"
    bl_label = "删除物理骨链"

    def execute(self, context):
        s = context.scene.uems
        idx = s.active_physics_chain_index
        if 0 <= idx < len(s.physics_chains):
            s.physics_chains.remove(idx)
            s.active_physics_chain_index = max(0, idx - 1)
        return {"FINISHED"}


class UEMS_OT_AddCustomAnim(Operator):
    bl_idname = "uems.add_custom_anim"
    bl_label = "添加自定义动画"

    def execute(self, context):
        s = context.scene.uems
        item = s.custom_anims.add()
        n = len(s.custom_anims)
        item.anim_id = f"custom_anim_{n:02d}"
        item.display_name = f"自定义动作 {n:02d}"
        if bpy.data.actions:
            item.action_name = bpy.data.actions[0].name
        s.active_custom_anim_index = n - 1
        return {"FINISHED"}


class UEMS_OT_RemoveCustomAnim(Operator):
    bl_idname = "uems.remove_custom_anim"
    bl_label = "删除动画"

    def execute(self, context):
        s = context.scene.uems
        idx = s.active_custom_anim_index
        if 0 <= idx < len(s.custom_anims):
            s.custom_anims.remove(idx)
            s.active_custom_anim_index = max(0, idx - 1)
        return {"FINISHED"}


class UEMS_OT_ValidateMesh(Operator):
    bl_idname = "uems.validate_mesh"
    bl_label = "深度体检"
    bl_description = "全面检查骨骼名/缩放/高度、无效顶点组、超8骨权重、描边顶点色、材质绑定、切换组漏选与 PABP 物理蓝图"

    _errs: list = []
    _warns: list = []

    def invoke(self, context, event):
        cfg_obj, sel_meshes = resolve_export_selection(context)
        errs, warns = validate_mesh_for_ue(cfg_obj, extra_meshes=sel_meshes, context=context)
        UEMS_OT_ValidateMesh._errs = errs
        UEMS_OT_ValidateMesh._warns = warns
        lines = [f"[ERR] {e}" for e in errs] + [f"[WARN] {w}" for w in warns]
        if not lines:
            lines = [f"[OK] 所选 {len(sel_meshes)} 个网格全链路体检 100% 通过！"]
        context.scene.uems.last_validation_report = "\n".join(lines)
        context.scene.uems.last_status = lines[0]
        if errs or warns:
            return context.window_manager.invoke_popup(self, width=560)
        self.report({"INFO"}, lines[0])
        return {"FINISHED"}

    def draw(self, context):
        layout = self.layout
        errs = UEMS_OT_ValidateMesh._errs
        warns = UEMS_OT_ValidateMesh._warns
        layout.label(text=f"全链路导出体检结果：{len(errs)} 错误 / {len(warns)} 警告", icon="ERROR" if errs else "INFO")
        if errs:
            ebox = layout.box()
            ebox.label(text="必须修复的错误 (阻断导出):", icon="CANCEL")
            for e in errs:
                ebox.label(text=f"• {e}")
        if warns:
            wbox = layout.box()
            wbox.label(text="建议关注的警告:", icon="ERROR")
            for w in warns:
                wbox.label(text=f"• {w}")
        act_row = layout.row(align=True)
        act_row.operator("uems.cleanup_weights_transforms", text="一键清理权重/变换", icon="MOD_ARMATURE")
        act_row.operator("uems.select_all_character_parts", text="全选角色部件", icon="RESTRICT_SELECT_OFF")
        act_row.operator("uems.transfer_outline_vertex_color", text="描边顶点色工具", icon="BRUSH_DATA")

    def execute(self, context):
        cfg_obj, sel_meshes = resolve_export_selection(context)
        errs, warns = validate_mesh_for_ue(cfg_obj, extra_meshes=sel_meshes, context=context)
        lines = [f"[ERR] {e}" for e in errs] + [f"[WARN] {w}" for w in warns]
        if not lines:
            lines = [f"[OK] 所选 {len(sel_meshes)} 个网格全链路体检 100% 通过！"]
        context.scene.uems.last_validation_report = "\n".join(lines)
        context.scene.uems.last_status = lines[0]
        self.report({"ERROR" if errs else "INFO"}, " | ".join(lines[:3]))
        return {"FINISHED"}


class UEMS_OT_ExportManifestOnly(Operator):
    bl_idname = "uems.export_manifest_only"
    bl_label = "仅导出 FBX"

    def execute(self, context):
        cfg_obj, _ = resolve_export_selection(context)
        s = context.scene.uems
        paths = resolve_effective_paths(context)
        try:
            mpath = export_manifest_and_assets(context, cfg_obj, str(paths["work_dir"]))
            s.last_status = f"已导出 FBX & Manifest: {os.path.dirname(mpath)}"
            self.report({"INFO"}, s.last_status)
        except Exception as exc:
            s.last_status = f"导出失败: {exc}"
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        return {"FINISHED"}


class UEMS_OT_FixOutlineVertexColor(Operator):
    bl_idname = "uems.fix_outline_vertex_color"
    bl_label = "修复描边顶点色"
    bl_description = "将白银之城角色网格中异常的描边顶点色 Alpha≥0.85(255) 一键修正为 0.50，保留原 RGB 颜色"

    def execute(self, context):
        _, sel_meshes = resolve_export_selection(context)
        if not sel_meshes:
            self.report({"ERROR"}, "请先选中一个或多个 Mesh 物体。")
            return {"CANCELLED"}
        msg = fix_outline_vertex_colors(sel_meshes, target_alpha=0.5)
        context.scene.uems.last_status = msg
        self.report({"INFO"}, msg)
        return {"FINISHED"}


class UEMS_OT_CookAndPackMod(Operator):
    bl_idname = "uems.cook_and_pack_mod"
    bl_label = "导出模型并自动打包"
    bl_description = "一键校验、自动合并所选网格并按原版槽序重排、导出 FBX 与 PNG 贴图，并静默调用 UE Cook 打包（支持双版本）"

    def execute(self, context):
        cfg_obj, _ = resolve_export_selection(context)
        s = context.scene.uems
        paths = resolve_effective_paths(context)
        orig_pak_name = s.pak_name
        orig_mod_id = s.mod_id
        try:
            if getattr(s, "export_both_editions", False) and len(s.toggle_groups) > 0:
                base_pak = (orig_pak_name or (cfg_obj.name.split(".", 1)[0] if cfg_obj else "CustomMod")).strip()
                base_id = (orig_mod_id or base_pak).strip()
                all_notes = []
                for edition_tag, use_toggles in (("Toggle", True), ("NoToggle", False)):
                    s.pak_name = f"{base_pak}_{edition_tag}"
                    s.mod_id = f"{base_id}_{edition_tag.lower()}"
                    sub_work = os.path.join(str(paths["work_dir"]), edition_tag.lower())
                    mpath = export_manifest_and_assets(context, cfg_obj, sub_work, include_toggles=use_toggles)
                    do_hub = bool(s.export_modhub_base and use_toggles)
                    ok, msg = run_headless_cook(context, mpath, export_modhub_base=do_hub)
                    if not ok:
                        s.last_status = f"{edition_tag} 打包失败"
                        self.report({"ERROR"}, f"[{edition_tag}] {msg}")
                        return {"CANCELLED"}
                    notes = post_cook_deploy_and_zip(context, mpath, exported_modhub=do_hub)
                    all_notes.append(f"{edition_tag} OK" + (f" ({', '.join(notes)})" if notes else ""))
                final_msg = "双版本打包全部成功: " + " | ".join(all_notes)
                s.last_status = final_msg
                self.report({"INFO"}, final_msg)
                return {"FINISHED"}

            mpath = export_manifest_and_assets(context, cfg_obj, str(paths["work_dir"]))
            do_hub = bool(s.export_modhub_base and s.include_toggles)
            ok, msg = run_headless_cook(context, mpath, export_modhub_base=do_hub)
            if ok:
                extra_notes = post_cook_deploy_and_zip(context, mpath, exported_modhub=do_hub)
                if extra_notes:
                    msg = msg + " | " + " · ".join(extra_notes)
            s.last_status = msg.splitlines()[0]
            self.report({"INFO" if ok else "ERROR"}, msg)
            return {"FINISHED"} if ok else {"CANCELLED"}
        except Exception as exc:
            s.last_status = f"打包失败: {exc}"
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        finally:
            s.pak_name = orig_pak_name
            s.mod_id = orig_mod_id


class UEMS_OT_RecookFromManifest(Operator, ImportHelper):
    bl_idname = "uems.recook_from_manifest"
    bl_label = "从 Manifest 重打包"
    bl_description = "从存档或导出的 mod_manifest.json 免重调材质直接无头 UE 重打包（5A 版本迁移快速重编）"
    filename_ext = ".json"
    filter_glob: StringProperty(default="*.json", options={"HIDDEN"})

    def invoke(self, context, event):
        paths = resolve_effective_paths(context)
        arch_dir = os.path.join(str(paths["output_dir"]), "_source_archives")
        if os.path.isdir(arch_dir):
            self.filepath = arch_dir + os.sep
        return super().invoke(context, event)

    def execute(self, context):
        s = context.scene.uems
        if not self.filepath or not os.path.isfile(self.filepath):
            self.report({"ERROR"}, "请选择有效的 mod_manifest.json 文件")
            return {"CANCELLED"}
        try:
            paths = resolve_effective_paths(context)
            resolved_mf = resolve_manifest_for_recook(self.filepath, str(paths["work_dir"]))
            do_hub = bool(s.export_modhub_base)
            ok, msg = run_headless_cook(context, resolved_mf, export_modhub_base=do_hub)
            if ok:
                notes = post_cook_deploy_and_zip(context, resolved_mf, exported_modhub=do_hub)
                if notes:
                    msg = msg + " | " + " · ".join(notes)
            s.last_status = msg.splitlines()[0]
            self.report({"INFO" if ok else "ERROR"}, msg)
            return {"FINISHED"} if ok else {"CANCELLED"}
        except Exception as exc:
            s.last_status = f"重打包失败: {exc}"
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}


# ==================== 3D Viewport Sidebar Panels (Minimalist — ONLY 3 Panels!) ====================

class UEMS_PT_Main(Panel):
    bl_label = "导入与打包"
    bl_idname = "UEMS_PT_main"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "UE Mod Studio"
    bl_order = 0

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = False
        layout.use_property_decorate = False
        s = context.scene.uems
        paths = resolve_effective_paths(context)

        # Row 1: Game selector + Preferences gear (zero path textboxes!)
        top = layout.row(align=True)
        top.prop(s, "game_id", text="")
        top.operator(
            "uems.open_preferences",
            text="",
            icon="PREFERENCES" if paths["ue_valid"] else "ERROR",
        )
        if not paths["ue_valid"]:
            warn = layout.row(align=True)
            warn.alert = True
            warn.operator("uems.auto_detect_env", text=f"未检测到 UE {paths['ue_version']} · 点此自动检测", icon="VIEWZOOM")

        # Section 1: Import
        imp_row = layout.row(align=True)
        imp_row.scale_y = 1.25
        imp_row.operator("uems.import_normalize_psk", text="导入 PSK 模型", icon="IMPORT")

        obj = context.active_object
        if obj is not None and obj.type == "MESH" and not obj.uems.is_configured:
            layout.operator("uems.normalize_selected_mesh", text="规范化当前所选模型", icon="MODIFIER_ON")

        layout.separator()

        # Section 2: Export & Auto-Pack (ultra-minimal!)
        col = layout.column(align=True)
        col.prop(s, "display_name", text="Mod 名称")
        col.prop(s, "pak_name", text="输出包名", placeholder="留空自动按模型命名")

        cfg_obj, sel_meshes = resolve_export_selection(context)
        if cfg_obj is not None:
            tgt_name = (cfg_obj.uems.target_ue_path.rsplit("/", 1)[-1] if cfg_obj.uems.target_ue_path else "未绑定 UE 路径")
            trow = layout.row(align=True)
            if len(sel_meshes) > 1:
                trow.label(
                    text=f"合并 {len(sel_meshes)} 个网格 -> {tgt_name}",
                    icon="CHECKMARK" if cfg_obj.uems.target_ue_path.startswith("/Game/") else "INFO",
                )
            else:
                trow.label(
                    text=f"目标: {tgt_name} ({len(cfg_obj.material_slots)} 槽)",
                    icon="CHECKMARK" if cfg_obj.uems.target_ue_path.startswith("/Game/") else "INFO",
                )
            trow.operator("uems.sync_fmodel_json_file", text="", icon="FILE_REFRESH")
        else:
            layout.label(text="请选中一个或多个角色 Mesh（支持多选自动合并）", icon="INFO")

        # One-click Toggle vs Standalone NoToggle / Dual-edition export switches!
        layout.prop(
            s,
            "include_toggles",
            text="导出按键切换" if s.include_toggles else "导出按键切换 (已关 · 纯净无切换版)",
            icon="KEYINGSET" if s.include_toggles else "MESH_DATA",
        )
        if s.toggle_groups:
            layout.prop(s, "export_both_editions", icon="DUPLICATE")

        if (s.include_toggles or s.export_both_editions) and (s.toggle_groups or s.morph_sliders or s.custom_anims):
            layout.prop(s, "export_modhub_base")

        post_row = layout.row(align=True)
        post_row.prop(s, "auto_deploy_to_game", text="自动部署 ~mods", toggle=True, icon="IMPORT")
        post_row.prop(s, "export_as_zip", text="打包 ZIP", toggle=True, icon="PACKAGE")

        # Quick full-pipeline helpers (select all parts / weight & transform cleanup / outline color / slot preview)
        prep = layout.row(align=True)
        prep.operator("uems.select_all_character_parts", text="全选部件", icon="RESTRICT_SELECT_OFF")
        prep.operator("uems.cleanup_weights_transforms", text="清理权重/变换", icon="MOD_ARMATURE")
        prep2 = layout.row(align=True)
        prep2.operator("uems.transfer_outline_vertex_color", text="描边顶点色", icon="BRUSH_DATA")
        prep2.operator("uems.preview_export_slots", text="槽位预览", icon="MATERIAL")

        cta = layout.row()
        cta.scale_y = 1.5
        if s.export_both_editions and s.toggle_groups:
            cta_text = "一键打包双版本 (按键版 + 免费版)"
        elif s.include_toggles:
            cta_text = "导出模型并自动打包"
        else:
            cta_text = "导出无切换版并自动打包"
        cta.operator("uems.cook_and_pack_mod", text=cta_text, icon="PLAY")

        util = layout.row(align=True)
        util.operator("uems.export_manifest_only", text="仅导出 FBX", icon="EXPORT")
        util.operator("uems.recook_from_manifest", text="Manifest 重编", icon="FILE_REFRESH")
        util.operator("uems.validate_mesh", text="深度体检", icon="CHECKMARK")
        util.operator("uems.open_output_dir", text="输出目录", icon="FILE_FOLDER")

        if s.last_status:
            box = layout.box()
            box.label(text=s.last_status[:68], icon="INFO")


class UEMS_PT_ToggleGroups(Panel):
    bl_label = "按键切换组"
    bl_idname = "UEMS_PT_toggle_groups"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "UE Mod Studio"
    bl_order = 10

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = False
        layout.use_property_decorate = False
        s = context.scene.uems

        if not s.include_toggles:
            warn = layout.box()
            warn.label(text="当前已关闭「导出按键切换」，打包将忽略切换组", icon="INFO")

        # One-click Split Selected Faces (Edit Mode) / Selected Meshes -> Toggle Group!
        act_obj = context.active_object
        split_row = layout.row(align=True)
        split_row.scale_y = 1.15
        split_lbl = "分离所选面并建切换组" if (act_obj and act_obj.mode == "EDIT") else "从所选网格快速建切换组"
        split_row.operator("uems.separate_faces_to_toggle_group", text=split_lbl, icon="MOD_EXPLODE")

        # Group list + Add/Remove
        row = layout.row()
        row.template_list("UEMS_UL_ToggleGroups", "", s, "toggle_groups", s, "active_toggle_group_index", rows=max(4, min(6, len(s.toggle_groups))))
        col = row.column(align=True)
        col.operator("uems.add_toggle_group", text="", icon="ADD")
        col.operator("uems.remove_toggle_group", text="", icon="REMOVE")

        if not (0 <= s.active_toggle_group_index < len(s.toggle_groups)):
            layout.label(text="选中部件网格（或编辑模式选面）点上方按钮即可建切换组", icon="INFO")
            return

        g = s.toggle_groups[s.active_toggle_group_index]
        box = layout.box()

        # Name + Visual Icon Picker (28 thumbnail icons!) + Custom PNG / Viewport Capture
        r_name = box.row(align=True)
        r_name.prop(g, "group_name", text="")
        ico_val = _get_preview_icon_id(g.icon_id)
        r_name.operator(
            "uems.pick_toggle_icon_visual",
            text="选图标",
            icon_value=ico_val if ico_val else 0,
            icon="NONE" if ico_val else "IMAGE_DATA",
        )

        # Per-group in-game UI widget style selector (Card / Compact Switch / Multi-State Pill Bar!)
        r_ui = box.row(align=True)
        r_ui.prop(g, "ui_style", text="UI样式")

        # Optional custom PNG icon or 1-click viewport capture
        r_ci = box.row(align=True)
        if g.custom_icon_file:
            r_ci.label(text=f"自定图: {os.path.basename(g.custom_icon_file)}", icon="FILE_IMAGE")
            r_ci.operator("uems.clear_custom_toggle_icon", text="", icon="X")
        else:
            r_ci.operator("uems.pick_custom_toggle_icon", text="自定PNG图标", icon="FILE_FOLDER")
            r_ci.operator("uems.capture_part_icon_thumbnail", text="视口截图标", icon="CAMERA_DATA")

        # EFF-style Modal Hotkey Recorder row!
        hk_row = box.row(align=True)
        hk_row.operator_context = "INVOKE_DEFAULT"
        hk_row.operator(
            "uems.record_toggle_hotkey",
            text=f"游戏按键 · {format_ue_hotkey(g.modifier, g.hotkey)}",
            icon="EVENT_K",
        )
        hk_row.operator("uems.pick_toggle_hotkey_manual", text="", icon="GREASEPENCIL")
        if g.hotkey and g.hotkey != "None":
            hk_row.operator("uems.clear_toggle_hotkey", text="", icon="X")

        # Group Members (EFF-style Mesh Objects + optional Material Slots!)
        mbox = box.box()
        mhdr = mbox.row(align=True)
        mhdr.prop(
            g,
            "ui_show_members",
            text=f"组内受控对象 ({len(g.members)})",
            icon="TRIA_DOWN" if g.ui_show_members else "TRIA_RIGHT",
            emboss=False,
        )
        mhdr.operator("uems.toggle_member_add_selected_meshes", text="+所选网格", icon="OBJECT_DATA")
        mhdr.operator("uems.toggle_member_select_dialog", text="+材质", icon="MATERIAL")
        if g.ui_show_members:
            if not g.members:
                mbox.label(text="在视口选中网格点「+所选网格」，或点「+材质」", icon="INFO")
            else:
                for mi, mb in enumerate(g.members):
                    mrow = mbox.row(align=True)
                    tobj = getattr(mb, "target_object", None)
                    if tobj is not None:
                        mrow.label(text=tobj.name, icon="MESH_DATA")
                    else:
                        label = mb.material.name if mb.material else (mb.slot_name or f"Slot_{mb.slot_index}")
                        mrow.label(text=label, icon="MATERIAL")
                    mrow.operator("uems.toggle_member_remove", text="", icon="X", emboss=False).member_index = mi

        # EFF-style States list: [Default Radio] [Editable Name] [Vis/Total] [Preview Eye] + Up/Down
        srow = box.row()
        srow.template_list(
            "UEMS_UL_ToggleStates",
            "",
            g,
            "states",
            g,
            "active_state_index",
            rows=max(2, min(5, len(g.states))),
        )
        scol = srow.column(align=True)
        scol.operator("uems.toggle_state_action", text="", icon="ADD").action = "ADD"
        scol.operator("uems.toggle_state_action", text="", icon="REMOVE").action = "REMOVE"
        if len(g.states) > 1:
            scol.separator()
            up_c = scol.column(align=True)
            up_c.enabled = g.active_state_index > 0
            up_c.operator("uems.toggle_state_action", text="", icon="TRIA_UP").action = "MOVE_UP"
            dn_c = scol.column(align=True)
            dn_c.enabled = g.active_state_index < len(g.states) - 1
            dn_c.operator("uems.toggle_state_action", text="", icon="TRIA_DOWN").action = "MOVE_DOWN"

        # Active state's per-member visibility switches + EFF viewport capture & preview!
        if 0 <= g.active_state_index < len(g.states):
            st = g.states[g.active_state_index]
            vbox = box.box()
            vhdr = vbox.row(align=True)
            vhdr.label(text=f"「{st.name}」显隐:", icon="HIDE_OFF")
            vhdr.operator("uems.toggle_state_capture_viewport", text="捕获视口", icon="RESTRICT_VIEW_OFF")
            vhdr.operator("uems.reset_toggle_preview", text="恢复", icon="LOOP_BACK")

            if not st.slot_flags:
                vbox.label(text="请先在上方添加受控网格或材质", icon="INFO")
            else:
                for sf in st.slot_flags:
                    vrow = vbox.row(align=True)
                    tobj = getattr(sf, "target_object", None)
                    if tobj is not None:
                        label = tobj.name
                        kind_icon = "MESH_DATA"
                    else:
                        label = sf.material.name if sf.material else (sf.slot_name or f"Slot_{sf.slot_index}")
                        kind_icon = "MATERIAL"
                    vrow.prop(
                        sf,
                        "visible",
                        text="显示" if sf.visible else "隐藏",
                        icon="HIDE_OFF" if sf.visible else "HIDE_ON",
                        toggle=True,
                    )
                    vrow.label(text=label, icon=kind_icon)


class UEMS_PT_Advanced(Panel):
    bl_label = "物理与动画 (可选)"
    bl_idname = "UEMS_PT_advanced"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "UE Mod Studio"
    bl_order = 20
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        layout = self.layout
        s = context.scene.uems
        layout.prop(s, "export_all_configured")
        layout.prop(s, "physics_mode")
        if s.physics_mode in ("anim_dynamics", "kawaii_physics", "hybrid"):
            row = layout.row()
            row.template_list("UEMS_UL_PhysicsChains", "", s, "physics_chains", s, "active_physics_chain_index", rows=2)
            col = row.column(align=True)
            col.operator("uems.add_physics_chain", text="", icon="ADD")
            col.operator("uems.remove_physics_chain", text="", icon="REMOVE")
            if 0 <= s.active_physics_chain_index < len(s.physics_chains):
                ch = s.physics_chains[s.active_physics_chain_index]
                b = layout.box()
                b.prop(ch, "chain_name")
                b.prop(ch, "root_bone")
                r = b.row(align=True)
                r.prop(ch, "damping")
                r.prop(ch, "stiffness")
                r2 = b.row(align=True)
                r2.prop(ch, "radius")
                r2.prop(ch, "limit_angle")
                b.prop(ch, "gravity_z")

        abox = layout.box()
        abox.label(text="自定义动画 (Action)", icon="ACTION")
        row = abox.row()
        row.template_list("UEMS_UL_CustomAnims", "", s, "custom_anims", s, "active_custom_anim_index", rows=2)
        col = row.column(align=True)
        col.operator("uems.add_custom_anim", text="", icon="ADD")
        col.operator("uems.remove_custom_anim", text="", icon="REMOVE")
        if 0 <= s.active_custom_anim_index < len(s.custom_anims):
            a = s.custom_anims[s.active_custom_anim_index]
            abox.prop(a, "display_name")
            abox.prop_search(a, "action_name", bpy.data, "actions")
            r = abox.row(align=True)
            r.prop(a, "looping")
            r.prop(a, "upper_body_only")


# ==================== Properties Editor Panels (EFF-Style!) ====================

def _draw_material_config(layout, mat: bpy.types.Material):
    """Shared EFF-style material override editor (used in Material Properties and optionally Object Properties)."""
    layout.use_property_split = False
    layout.use_property_decorate = False
    mcfg = mat.uems

    # Quick toolbar (EFF-style + cross-model scene material borrow!)
    trow = layout.row(align=True)
    trow.operator("uems.clone_inherit_scene_material", text="从场景借材质", icon="DUPLICATE")
    trow.operator("uems.import_material_json", text="导入 MI JSON", icon="IMPORT").material_name = mat.name
    trow.operator("uems.read_material_node_textures", text="", icon="NODE_MATERIAL")
    trow.operator("uems.preview_active_material", text="", icon="SHADING_RENDERED")

    # Mode selector
    layout.prop(mcfg, "mode", expand=True)

    if mcfg.mode == "reuse_original":
        orig_name = mcfg.original_mi_path.rsplit("/", 1)[-1] if mcfg.original_mi_path else ""
        if orig_name:
            layout.label(text=f"沿用游戏原版: {orig_name}", icon="CHECKMARK")
        else:
            layout.label(text="未绑定原版 MI：切换为「新建继承」即可选母模板并覆写 PNG 贴图", icon="INFO")
        return

    # Parent template selector (clean! hides /Game/... path unless CUSTOM!)
    layout.prop(mcfg, "mit_preset", text="继承母材质")
    if mcfg.mit_preset == "CUSTOM":
        pbox = layout.box()
        pbox.prop(mcfg, "parent_class", text="类型")
        pbox.prop(mcfg, "parent_path", text="父材质路径")
    elif mcfg.mit_preset == "INHERIT_ORIG" and not mcfg.original_mi_path:
        layout.label(text="尚未绑定原版 MI，请点击「导入原版 MI JSON」或选择官方模板", icon="ERROR")

    # Search + Add param bar
    srow = layout.row(align=True)
    srow.prop(mcfg, "ui_search", text="", icon="VIEWZOOM", placeholder="搜索贴图或参数...")
    srow.operator("uems.add_material_texture_param", text="+贴图", icon="TEXTURE").material_name = mat.name
    srow.operator("uems.add_material_param", text="+参数", icon="ADD").material_name = mat.name

    query = mcfg.ui_search.strip().lower()

    # 1. Textures box (EFF-style: pick PNG / Blender Image, ZERO ugly compression dropdown clutter!)
    tbox = layout.box()
    thdr = tbox.row(align=True)
    ov_tex_cnt = sum(1 for tp in mcfg.textures if tp.source_file or tp.source_image)
    tex_title = f"贴图覆写 ({ov_tex_cnt}/{len(mcfg.textures)}) · PNG 自动转 UE"
    thdr.prop(
        mcfg,
        "ui_show_textures",
        text=tex_title,
        icon="TRIA_DOWN" if mcfg.ui_show_textures else "TRIA_RIGHT",
        emboss=False,
    )
    if mcfg.ui_show_textures or query:
        if not mcfg.textures:
            tbox.label(text="点击「+贴图」添加贴图槽，或选择官方母模板", icon="INFO")
        for idx, tp in enumerate(mcfg.textures):
            if query and query not in tp.param_name.lower():
                continue
            has_ov = bool(tp.source_file or tp.source_image)
            split = tbox.split(factor=0.38, align=True)
            lbl = split.row(align=True)
            lbl.label(text=tp.param_name, icon="RADIOBUT_ON" if has_ov else "RADIOBUT_OFF")
            val = split.row(align=True)
            if tp.source_file and tp.source_image is None:
                val.label(text=os.path.basename(tp.source_file), icon="FILE_IMAGE")
            elif has_ov:
                val.prop(tp, "source_image", text="")
            else:
                orig_short = tp.original_ue_path.rsplit("/", 1)[-1] if tp.original_ue_path else "继承父材质"
                val.label(text=f"[原版] {orig_short[:18]}", icon="LINKED")
            pick = val.operator("uems.pick_material_texture", text="", icon="FILE_FOLDER")
            pick.material_name = mat.name
            pick.tex_index = idx
            if has_ov:
                clr = val.operator("uems.clear_material_texture", text="", icon="X")
                clr.material_name = mat.name
                clr.tex_index = idx

        if mcfg.textures:
            tbox.prop(
                mcfg,
                "ui_show_advanced_tex",
                text="贴图压缩/sRGB (默认自动继承源贴图)",
                icon="TRIA_DOWN" if mcfg.ui_show_advanced_tex else "TRIA_RIGHT",
                emboss=False,
            )
            if mcfg.ui_show_advanced_tex:
                for tp in mcfg.textures:
                    if query and query not in tp.param_name.lower():
                        continue
                    arow = tbox.row(align=True)
                    arow.prop(tp, "use_custom_settings", text=tp.param_name)
                    sub = arow.row(align=True)
                    sub.enabled = tp.use_custom_settings
                    sub.prop(tp, "compression_settings", text="")
                    sub.prop(tp, "srgb", text="sRGB", toggle=True)

    # 2. Vector / Color overrides
    matching_vecs = [(i, vp) for i, vp in enumerate(mcfg.vectors) if not query or query in vp.name.lower()]
    if matching_vecs:
        mod_v = sum(1 for _, vp in matching_vecs if vp.modified)
        vbox = layout.box()
        vbox.prop(
            mcfg,
            "ui_show_vectors",
            text=f"颜色参数 ({mod_v} 覆写 / 共 {len(matching_vecs)})",
            icon="TRIA_DOWN" if (mcfg.ui_show_vectors or query) else "TRIA_RIGHT",
            emboss=False,
        )
        if mcfg.ui_show_vectors or query:
            for i, vp in matching_vecs:
                row = vbox.row(align=True)
                row.prop(vp, "modified", text="", icon="CHECKBOX_HLT" if vp.modified else "CHECKBOX_DEHLT", emboss=False)
                row.prop(vp, "value", text=vp.name)
                if vp.modified:
                    rst = row.operator("uems.reset_material_param", text="", icon="LOOP_BACK", emboss=False)
                    rst.material_name = mat.name
                    rst.param_kind = "VECTOR"
                    rst.param_index = i

    # 3. Scalar overrides
    matching_scs = [(i, sp) for i, sp in enumerate(mcfg.scalars) if not query or query in sp.name.lower()]
    if matching_scs:
        mod_s = sum(1 for _, sp in matching_scs if sp.modified)
        sbox = layout.box()
        sbox.prop(
            mcfg,
            "ui_show_scalars",
            text=f"标量参数 ({mod_s} 覆写 / 共 {len(matching_scs)})",
            icon="TRIA_DOWN" if (mcfg.ui_show_scalars or query) else "TRIA_RIGHT",
            emboss=False,
        )
        if mcfg.ui_show_scalars or query:
            for i, sp in matching_scs:
                row = sbox.row(align=True)
                row.prop(sp, "modified", text="", icon="CHECKBOX_HLT" if sp.modified else "CHECKBOX_DEHLT", emboss=False)
                row.prop(sp, "value", text=sp.name)
                if sp.modified:
                    rst = row.operator("uems.reset_material_param", text="", icon="LOOP_BACK", emboss=False)
                    rst.material_name = mat.name
                    rst.param_kind = "SCALAR"
                    rst.param_index = i

    # 3b. Read-only notice for StaticSwitches (cannot override across external game parent MI)
    if len(mcfg.switches) > 0:
        swbox = layout.box()
        swbox.label(text=f"静态开关 ({len(mcfg.switches)}项)：自动继承父材质，跨包不可覆写", icon="LOCKED")

    # 4. Folded Asset Path Info (EFF-style _draw_info — hidden by default!)
    ibox = layout.box()
    ibox.prop(
        mcfg,
        "ui_show_info",
        text="UE 材质路径信息 (可选)",
        icon="TRIA_DOWN" if mcfg.ui_show_info else "TRIA_RIGHT",
        emboss=False,
    )
    if mcfg.ui_show_info:
        ibox.prop(mcfg, "slot_name", text="UE 槽位名")
        ibox.prop(mcfg, "original_mi_path", text="原版 MI")
        ibox.prop(mcfg, "target_mi_path", text="输出 MI")


class MATERIAL_PT_uems_material(Panel):
    """EFF-style Material configuration right inside Properties -> Material tab!"""

    bl_label = "UE Mod 材质"
    bl_idname = "MATERIAL_PT_uems_material"
    bl_space_type = "PROPERTIES"
    bl_region_type = "WINDOW"
    bl_context = "material"

    @classmethod
    def poll(cls, context):
        obj = getattr(context, "object", None)
        return obj is not None and obj.type == "MESH"

    def draw(self, context):
        layout = self.layout
        mat = _get_context_material(context)
        if mat is None:
            layout.label(text="请先在上方材质槽新建或选择一个材质", icon="INFO")
            return
        _draw_material_config(layout, mat)


class OBJECT_PT_uems_object(Panel):
    """Clean per-object UE target & quick material slot editor inside Properties -> Object tab."""

    bl_label = "UE Mod 物体与材质"
    bl_idname = "OBJECT_PT_uems_object"
    bl_space_type = "PROPERTIES"
    bl_region_type = "WINDOW"
    bl_context = "object"

    @classmethod
    def poll(cls, context):
        obj = getattr(context, "object", None)
        return obj is not None and obj.type == "MESH"

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = False
        layout.use_property_decorate = False
        obj = context.object
        cfg = obj.uems

        row = layout.row(align=True)
        row.prop(cfg, "target_ue_path", text="目标网格")
        row.operator("uems.auto_pair_dual_path", text="", icon="LINKED")
        row.operator("uems.sync_fmodel_json_file", text="", icon="FILE_REFRESH")

        opt = layout.row(align=True)
        opt.prop(cfg, "preserve_vertex_colors")
        opt.prop(cfg, "import_morph_targets")
        if getattr(context.scene.uems, "game_id", "SilverPalace") == "SilverPalace":
            orow = layout.row(align=True)
            orow.operator("uems.fix_outline_vertex_color", text="压描边Alpha", icon="BRUSH_DATA")
            orow.operator("uems.transfer_outline_vertex_color", text="吸取/传递描边色", icon="EYEDROPPER")

        # Quick Material Slot Overview (click any row to switch active material & edit right below or in Material tab!)
        if len(obj.material_slots) > 0:
            mbox = layout.box()
            mhdr = mbox.row(align=True)
            mhdr.label(text=f"材质槽 ({len(obj.material_slots)} 槽)", icon="MATERIAL")
            mhdr.operator("uems.clone_inherit_scene_material", text="借材质", icon="DUPLICATE")
            mhdr.operator("uems.add_mod_material_slot", text="", icon="ADD")
            for idx, ms in enumerate(obj.material_slots):
                mat = ms.material
                r = mbox.row(align=True)
                is_act = (idx == obj.active_material_index)
                op = r.operator(
                    "uems.select_material_slot",
                    text=f"[{idx}] {mat.name if mat else '空槽'}",
                    icon="RADIOBUT_ON" if is_act else "MATERIAL",
                    depress=is_act,
                )
                op.slot_index = idx
                if mat is not None:
                    mc = mat.uems
                    if mc.mode == "reuse_original":
                        tag = "原版"
                    else:
                        ov_t = sum(1 for t in mc.textures if t.source_file or t.source_image)
                        tag = f"新建·{ov_t}图" if ov_t else "新建继承"
                    r.label(text=tag)

            if obj.active_material is not None:
                abox = layout.box()
                abox.prop(
                    cfg,
                    "ui_show_active_mat",
                    text=f"当前材质配置: {obj.active_material.name}",
                    icon="TRIA_DOWN" if cfg.ui_show_active_mat else "TRIA_RIGHT",
                    emboss=False,
                )
                if cfg.ui_show_active_mat:
                    _draw_material_config(abox, obj.active_material)

        # Collapsed advanced UE paths (skeleton / physics / extra dual paths)
        pbox = layout.box()
        pbox.prop(
            cfg,
            "ui_show_ue_paths",
            text="骨架与高阶 UE 路径 (导入 PSK 已自动填充)",
            icon="TRIA_DOWN" if cfg.ui_show_ue_paths else "TRIA_RIGHT",
            emboss=False,
        )
        if cfg.ui_show_ue_paths:
            col = pbox.column(align=True)
            col.prop(cfg, "extra_target_ue_paths", text="双形态路径")
            col.prop(cfg, "skeleton_ue_path", text="骨架路径")
            col.prop(cfg, "physics_asset_ue_path", text="物理资产")
            col.prop(cfg, "original_postprocess_bp", text="后处理蓝图")


class DATA_PT_uems_morphs(Panel):
    """EFF-style Morph Target Slider controls inside Properties -> Mesh Data tab (only shown when Shape Keys exist)."""

    bl_label = "UE Mod 形态键滑块"
    bl_idname = "DATA_PT_uems_morphs"
    bl_space_type = "PROPERTIES"
    bl_region_type = "WINDOW"
    bl_context = "data"

    @classmethod
    def poll(cls, context):
        obj = getattr(context, "object", None)
        if obj is None or obj.type != "MESH" or obj.data is None:
            return False
        has_sk = bool(obj.data.shape_keys and len(obj.data.shape_keys.key_blocks) > 1)
        has_sliders = bool(context.scene and hasattr(context.scene, "uems") and len(context.scene.uems.morph_sliders) > 0)
        return has_sk or has_sliders

    def draw(self, context):
        layout = self.layout
        s = context.scene.uems
        layout.operator("uems.sync_morph_sliders", icon="SHAPEKEY_DATA")
        row = layout.row()
        row.template_list("UEMS_UL_MorphSliders", "", s, "morph_sliders", s, "active_morph_slider_index", rows=3)
        col = row.column(align=True)
        col.operator("uems.add_morph_slider", text="", icon="ADD")
        col.operator("uems.remove_morph_slider", text="", icon="REMOVE")
        if 0 <= s.active_morph_slider_index < len(s.morph_sliders):
            ms = s.morph_sliders[s.active_morph_slider_index]
            box = layout.box()
            box.prop(ms, "morph_name")
            box.prop(ms, "display_name")
            box.prop(ms, "icon_id")
            r = box.row(align=True)
            r.prop(ms, "min_value")
            r.prop(ms, "max_value")
            box.prop(ms, "default_value")


CLASSES = (
    UEMS_OT_ToggleMemberPickItem,
    UEMS_UL_ToggleGroups,
    UEMS_UL_ToggleStates,
    UEMS_UL_MorphSliders,
    UEMS_UL_PhysicsChains,
    UEMS_UL_CustomAnims,
    UEMS_OT_InitUEProject,
    UEMS_OT_OpenOutputDir,
    UEMS_OT_ImportNormalizePSK,
    UEMS_OT_NormalizeSelectedMesh,
    UEMS_OT_SyncFModelJsonFile,
    UEMS_OT_SyncFModelJson,
    UEMS_OT_SyncSlotsFromBlenderMesh,
    UEMS_OT_AutoPairDualPath,
    UEMS_OT_SelectMaterialSlot,
    UEMS_OT_ImportMaterialJson,
    UEMS_OT_PickMaterialTexture,
    UEMS_OT_ClearMaterialTexture,
    UEMS_OT_AddMaterialTextureParam,
    UEMS_OT_AddMaterialParam,
    UEMS_OT_ResetMaterialParam,
    UEMS_OT_ReadNodeTextures,
    UEMS_OT_PreviewActiveMaterial,
    UEMS_OT_PreviewMaterialSlot,
    UEMS_OT_AddModMaterialSlot,
    UEMS_OT_ConvertAllToNewMI,
    UEMS_OT_CollapseOriginalSlots,
    UEMS_OT_RecordToggleHotkey,
    UEMS_OT_PickToggleHotkeyManual,
    UEMS_OT_ClearToggleHotkey,
    UEMS_OT_AddToggleGroup,
    UEMS_OT_RemoveToggleGroup,
    UEMS_OT_ToggleMemberAddSelectedMeshes,
    UEMS_OT_ToggleStateCaptureViewport,
    UEMS_OT_ToggleMemberAddActive,
    UEMS_OT_ToggleMemberSelectDialog,
    UEMS_OT_ToggleMemberRemove,
    UEMS_OT_ToggleStateAction,
    UEMS_OT_AddToggleState,
    UEMS_OT_RemoveToggleState,
    UEMS_OT_PreviewToggleState,
    UEMS_OT_ResetTogglePreview,
    UEMS_OT_SyncMorphSliders,
    UEMS_OT_AddMorphSlider,
    UEMS_OT_RemoveMorphSlider,
    UEMS_OT_AddPhysicsChain,
    UEMS_OT_RemovePhysicsChain,
    UEMS_OT_AddCustomAnim,
    UEMS_OT_RemoveCustomAnim,
    UEMS_OT_CleanupWeightsTransforms,
    UEMS_OT_SelectAllCharacterParts,
    UEMS_OT_TransferOutlineVertexColor,
    UEMS_OT_CloneInheritSceneMaterial,
    UEMS_OT_SeparateFacesToToggleGroup,
    UEMS_OT_PreviewExportSlots,
    UEMS_OT_SetToggleGroupIcon,
    UEMS_OT_PickToggleIconVisual,
    UEMS_OT_PickCustomToggleIcon,
    UEMS_OT_ClearCustomToggleIcon,
    UEMS_OT_CapturePartIconThumbnail,
    UEMS_OT_ValidateMesh,
    UEMS_OT_FixOutlineVertexColor,
    UEMS_OT_ExportManifestOnly,
    UEMS_OT_CookAndPackMod,
    UEMS_OT_RecookFromManifest,
    UEMS_PT_Main,
    UEMS_PT_ToggleGroups,
    UEMS_PT_Advanced,
    MATERIAL_PT_uems_material,
    OBJECT_PT_uems_object,
    DATA_PT_uems_morphs,
)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    _get_icon_previews()


def unregister():
    global _ICON_PREVIEWS
    if _ICON_PREVIEWS is not None:
        try:
            bpy.utils.previews.remove(_ICON_PREVIEWS)
        except Exception:
            pass
        _ICON_PREVIEWS = None
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
