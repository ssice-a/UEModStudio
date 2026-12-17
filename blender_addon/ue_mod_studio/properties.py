"""Blender PropertyGroups for UEModStudio (Material.uems, EFF-style Toggle Groups, Morphs, Physics, Anims)."""

from __future__ import annotations

import os
import bpy
from bpy.props import (
    BoolProperty,
    CollectionProperty,
    EnumProperty,
    FloatProperty,
    FloatVectorProperty,
    IntProperty,
    PointerProperty,
    StringProperty,
)
from bpy.types import PropertyGroup


UE_HOTKEY_ITEMS = [
    ("None", "无按键 (仅 UI 面板)", "不绑定快捷键，仅通过游戏内面板切换"),
    ("NumPadOne", "Num 1", ""),
    ("NumPadTwo", "Num 2", ""),
    ("NumPadThree", "Num 3", ""),
    ("NumPadFour", "Num 4", ""),
    ("NumPadFive", "Num 5", ""),
    ("NumPadSix", "Num 6", ""),
    ("NumPadSeven", "Num 7", ""),
    ("NumPadEight", "Num 8", ""),
    ("NumPadNine", "Num 9", ""),
    ("NumPadZero", "Num 0", ""),
    ("One", "1", ""),
    ("Two", "2", ""),
    ("Three", "3", ""),
    ("Four", "4", ""),
    ("Five", "5", ""),
    ("Six", "6", ""),
    ("Seven", "7", ""),
    ("Eight", "8", ""),
    ("Nine", "9", ""),
    ("Zero", "0", ""),
    ("F1", "F1", ""),
    ("F2", "F2", ""),
    ("F3", "F3", ""),
    ("F4", "F4", ""),
    ("F5", "F5", ""),
    ("F6", "F6", ""),
    ("F7", "F7", ""),
    ("F8", "F8", ""),
    ("F9", "F9", ""),
    ("F10", "F10", ""),
    ("F11", "F11", ""),
    ("F12", "F12", ""),
    ("LeftBracket", "[", ""),
    ("RightBracket", "]", ""),
    ("Semicolon", ";", ""),
    ("Comma", ",", ""),
    ("Period", ".", ""),
    ("Slash", "/", ""),
    ("Insert", "Insert", ""),
    ("Home", "Home", ""),
    ("PageUp", "PageUp", ""),
    ("PageDown", "PageDown", ""),
    ("ThumbMouseButton", "鼠标侧键 4", ""),
    ("ThumbMouseButton2", "鼠标侧键 5", ""),
]

UE_MODIFIER_ITEMS = [
    ("None", "无修饰键", "直接按单键触发"),
    ("Alt", "Alt", "按住 Alt + 快捷键"),
    ("Ctrl", "Ctrl", "按住 Ctrl + 快捷键"),
    ("Shift", "Shift", "按住 Shift + 快捷键"),
]

MOD_ICON_ITEMS = [
    ("clothes", "衣服 / 上衣", "简约线条上衣图标"),
    ("coat", "外套 / 大衣", "简约线条外套大衣图标"),
    ("sleeves", "袖子 / 臂袖", "简约线条袖子图标"),
    ("gloves", "手套", "简约线条手套图标"),
    ("dress", "连衣裙", "简约线条连衣裙图标"),
    ("skirt", "裙子 / 内裙", "简约线条裙子图标"),
    ("front_skirt", "前裙 / 前摆", "简约线条前裙布图标"),
    ("coattail", "后摆 / 燕尾", "简约线条后摆拖尾图标"),
    ("shorts", "短裤 / 安全裤", "简约线条短裤图标"),
    ("bra", "内衣 / Bra", "简约线条内衣图标"),
    ("panties", "内裤", "简约线条内裤图标"),
    ("stockings", "丝袜 / 腿袜", "简约线条丝袜图标"),
    ("shoes", "鞋子 / 靴子", "简约线条鞋子图标"),
    ("collar", "领结 / 项圈", "简约线条领结项圈图标"),
    ("ribbon", "丝带 / 蝴蝶结", "简约线条蝴蝶结丝带图标"),
    ("accessory", "配饰 / 饰品", "简约线条饰品图标"),
    ("hat", "帽子 / 头饰", "简约线条帽子头饰图标"),
    ("glasses", "眼镜 / 面饰", "简约线条眼镜图标"),
    ("hair", "头发", "简约线条头发图标"),
    ("weapon", "武器 / 道具", "简约线条武器图标"),
    ("wings", "翅膀 / 背饰", "简约线条翅膀背饰图标"),
    ("tail", "尾巴 / 兽耳", "简约线条尾巴图标"),
    ("fx", "特效 / 发光", "简约线条星芒特效图标"),
    ("chest", "胸部", "简约线条胸部图标"),
    ("body", "素体 / 体型", "简约线条素体图标"),
    ("vagina", "部位 V", "简约线条部位 V 图标"),
    ("anus", "部位 A", "简约线条部位 A 图标"),
    ("morph", "形态键滑块", "简约线条通用滑块图标"),
]

TOGGLE_UI_STYLE_ITEMS = [
    ("card", "图标方卡 (点击循环)", "经典 176×200 磨砂玻璃大图标方卡，点击循环切换状态"),
    ("switch", "紧凑开关条 (横向)", "省空间的横向亚克力开关条，适合饰品/领结/武器等 2 态开关"),
    ("pills", "多状态直选组 (一键直达)", "横向多按钮直选栏（如 [完整][去内裙][全脱]），点目标态一步到位"),
]

TEXTURE_COMP_ITEMS = [
    ("TC_BC7", "TC_BC7 (高质量 RGBA)", ""),
    ("TC_Default", "TC_Default (DXT1/5)", ""),
    ("TC_Normalmap", "TC_Normalmap (BC5 法线)", ""),
    ("TC_Masks", "TC_Masks (线性遮罩)", ""),
    ("TC_Grayscale", "TC_Grayscale (灰度)", ""),
]

MIT_PRESET_ITEMS = [
    ("INHERIT_ORIG", "继承当前原版材质 (推荐 · 保留全部未改贴图/参数)", "直接以该槽位原版游戏 MI 为父材质，仅覆写你改动的贴图与参数"),
    ("MIT_Skin", "白银模板: 皮肤 (MIT_Skin)", "角色皮肤标准母模板 (BaseMap / NormalMap / Skin Mask / Wet Mask)"),
    ("MIT_CharacterPBR", "白银模板: 服装 PBR 单面 (MIT_CharacterPBR)", "标准服装/金属单面 PBR 母模板"),
    ("MIT_CharacterPBR_TwoSide", "白银模板: 服装 PBR 双面 (MIT_CharacterPBR_TwoSide)", "裙摆/披风/薄衣双面 PBR 母模板"),
    ("MIT_CharacterPBR_ClearCoat", "白银模板: 清漆/漆皮 (MIT_CharacterPBR_ClearCoat)", "高光漆皮/饰品清漆母模板"),
    ("MIT_CharacterPBR_Emissive", "白银模板: 自发光单面 (MIT_CharacterPBR_Emissive)", "带自发光单面 PBR 母模板"),
    ("MIT_CharacterPBR_Emissive_Twoside", "白银模板: 自发光双面 (MIT_CharacterPBR_Emissive_Twoside)", "带自发光双面 PBR 母模板"),
    ("MIT_CharacterPBR_Translucent_OffOutline_TwoSide", "白银模板: 半透明薄纱双面无描边", "纱裙/蕾丝半透明双面无描边母模板"),
    ("MIT_Pantyhose", "白银模板: 丝袜专用 (MIT_Pantyhose)", "丝袜/连裤袜专用母模板"),
    ("MIT_NewHair", "白银模板: 头发专用 (MIT_NewHair)", "头发专用母模板"),
    ("CUSTOM", "自定义父材质 UE 路径...", "手动指定任意 UE /Game/... 父材质路径"),
]

_SUPPRESS_MIT_PRESET_CALLBACK = False
_SUPPRESS_PARAM_CALLBACK = False
_SUPPRESS_TEX_CALLBACK = False


def _on_scalar_value_update(self, context):
    if _SUPPRESS_PARAM_CALLBACK:
        return
    self.modified = abs(float(self.value) - float(self.default_value)) > 1e-6


def _on_vector_value_update(self, context):
    if _SUPPRESS_PARAM_CALLBACK:
        return
    self.modified = any(
        abs(float(self.value[i]) - float(self.default_value[i])) > 1e-5 for i in range(4)
    )


def _on_texture_source_file_update(self, context):
    global _SUPPRESS_TEX_CALLBACK
    if _SUPPRESS_TEX_CALLBACK:
        return
    _SUPPRESS_TEX_CALLBACK = True
    try:
        fp = bpy.path.abspath(self.source_file) if self.source_file else ""
        if fp and os.path.isfile(fp):
            try:
                self.source_image = bpy.data.images.load(fp, check_existing=True)
            except Exception:
                pass
        elif not self.source_file:
            self.source_image = None
        mat = getattr(self, "id_data", None)
        if isinstance(mat, bpy.types.Material):
            from .fmodel_sync import sync_viewport_preview_for_material
            sync_viewport_preview_for_material(mat)
    except Exception:
        pass
    finally:
        _SUPPRESS_TEX_CALLBACK = False


def _on_texture_source_image_update(self, context):
    global _SUPPRESS_TEX_CALLBACK
    if _SUPPRESS_TEX_CALLBACK:
        return
    _SUPPRESS_TEX_CALLBACK = True
    try:
        img = self.source_image
        if img is not None:
            raw_fp = img.filepath_raw or img.filepath
            abs_fp = bpy.path.abspath(raw_fp) if raw_fp else ""
            if abs_fp and os.path.isfile(abs_fp):
                self.source_file = abs_fp
        else:
            self.source_file = ""
        mat = getattr(self, "id_data", None)
        if isinstance(mat, bpy.types.Material):
            from .fmodel_sync import sync_viewport_preview_for_material
            sync_viewport_preview_for_material(mat)
    except Exception:
        pass
    finally:
        _SUPPRESS_TEX_CALLBACK = False


def _on_mat_preset_update(self, context):
    if _SUPPRESS_MIT_PRESET_CALLBACK or self.mit_preset == "CUSTOM":
        return
    try:
        from .fmodel_sync import apply_mit_preset_to_material_cfg
        mod_id = context.scene.uems.mod_id if context and context.scene and hasattr(context.scene, "uems") else "my_custom_mod"
        mat_name = getattr(getattr(self, "id_data", None), "name", "")
        apply_mit_preset_to_material_cfg(self, self.mit_preset, mod_id=mod_id, mat_name=mat_name, reset_params=False)
    except Exception:
        pass


def _on_mat_mode_update(self, context):
    if _SUPPRESS_MIT_PRESET_CALLBACK:
        return
    if self.mode != "reuse_original":
        self.is_configured = True
        # If user switches a brand-new material (no original_mi_path) to new_instance,
        # automatically pick a sensible MIT preset so texture slots appear immediately!
        if self.mit_preset == "INHERIT_ORIG" and not (self.original_mi_path or "").startswith("/Game/"):
            try:
                from .fmodel_sync import ensure_core_importable
                ensure_core_importable()
                from core.game_profiles import infer_mit_preset_for_slot
                mat_name = getattr(getattr(self, "id_data", None), "name", "") or self.slot_name
                self.mit_preset = infer_mit_preset_for_slot(mat_name, self.parent_path)
            except Exception:
                self.mit_preset = "MIT_CharacterPBR"
        elif self.mit_preset != "CUSTOM":
            _on_mat_preset_update(self, context)


def _on_legacy_mit_preset_update(self, context):
    if _SUPPRESS_MIT_PRESET_CALLBACK or self.mit_preset == "CUSTOM":
        return
    try:
        from .fmodel_sync import apply_mit_preset_to_slot
        mod_id = context.scene.uems.mod_id if context and context.scene and hasattr(context.scene, "uems") else "my_custom_mod"
        apply_mit_preset_to_slot(self, self.mit_preset, mod_id=mod_id, reset_params=False)
    except Exception:
        pass


class UEMS_ScalarParam(PropertyGroup):
    name: StringProperty(name="参数名")
    value: FloatProperty(name="数值", default=0.0, precision=4, update=_on_scalar_value_update)
    default_value: FloatProperty(name="原值", default=0.0, precision=4)
    modified: BoolProperty(name="覆写", default=False)


class UEMS_VectorParam(PropertyGroup):
    name: StringProperty(name="参数名")
    value: FloatVectorProperty(
        name="颜色", subtype="COLOR", size=4, default=(1.0, 1.0, 1.0, 1.0), min=0.0, max=10.0,
        update=_on_vector_value_update,
    )
    default_value: FloatVectorProperty(
        name="原色", subtype="COLOR", size=4, default=(1.0, 1.0, 1.0, 1.0), min=0.0, max=10.0
    )
    modified: BoolProperty(name="覆写", default=False)


class UEMS_SwitchParam(PropertyGroup):
    name: StringProperty(name="开关名")
    value: BoolProperty(name="值", default=False)
    modified: BoolProperty(name="覆写", default=False)


class UEMS_TextureParam(PropertyGroup):
    param_name: StringProperty(name="贴图参数名")
    original_ue_path: StringProperty(name="原版 UE 贴图路径")
    source_file: StringProperty(
        name="替换贴图 (PNG/TGA/DDS)",
        description="留空则沿用原版/默认贴图；选择本地 PNG 后插件会在打包时自动按源贴图压缩与 sRGB 参数转入 UE",
        subtype="FILE_PATH",
        update=_on_texture_source_file_update,
    )
    source_image: PointerProperty(
        name="Blender 图像",
        type=bpy.types.Image,
        description="可直接选择 Blender 中已加载的图片（打包时自动导出 PNG 并按源贴图参数转入 UE）",
        update=_on_texture_source_image_update,
    )
    target_ue_path: StringProperty(name="目标 UE 贴图路径")
    compression_settings: EnumProperty(name="压缩格式", items=TEXTURE_COMP_ITEMS, default="TC_BC7")
    srgb: BoolProperty(name="sRGB", default=True)
    lod_group: StringProperty(name="LOD 分组", default="TEXTUREGROUP_Character")
    inherited_source: StringProperty(name="参数来源", default="")
    use_custom_settings: BoolProperty(
        name="手动覆写贴图参数",
        description="默认关闭：自动继承游戏源贴图的压缩格式、sRGB 与 LOD 分组",
        default=False,
    )


class UEMS_MaterialConfig(PropertyGroup):
    """Attached directly to bpy.types.Material.uems (configured inside Properties -> Material tab)."""

    is_configured: BoolProperty(name="已配置", default=False)
    slot_name: StringProperty(name="UE 材质槽名", default="")
    mode: EnumProperty(
        name="材质模式",
        items=[
            ("reuse_original", "复用游戏原版", "沿用游戏原本材质实例，不生成新材质资产"),
            ("new_instance", "新建继承材质 (推荐)", "生成独立 Mod 材质实例并继承游戏母材质，仅覆写修改的贴图与参数"),
            ("override_instance", "覆盖原版路径", "直接覆写游戏原版材质实例路径（可能被游戏状态特效影响）"),
        ],
        default="reuse_original",
        update=_on_mat_mode_update,
    )
    mit_preset: EnumProperty(
        name="继承母材质",
        description="选择要继承的游戏原版材质或官方 MIT_* 母模板（完整保留原生 DX12 Shader）",
        items=MIT_PRESET_ITEMS,
        default="INHERIT_ORIG",
        update=_on_mat_preset_update,
    )
    original_mi_path: StringProperty(name="原版 MI 路径", default="")
    target_mi_path: StringProperty(name="输出 MI 路径 (留空自动)", default="")
    parent_path: StringProperty(name="父材质 UE 路径", default="")
    parent_class: EnumProperty(
        name="父材质类型",
        items=[
            ("MaterialInstanceConstant", "MaterialInstanceConstant", ""),
            ("Material", "Material", ""),
        ],
        default="MaterialInstanceConstant",
    )
    scalars: CollectionProperty(type=UEMS_ScalarParam)
    vectors: CollectionProperty(type=UEMS_VectorParam)
    switches: CollectionProperty(type=UEMS_SwitchParam)
    textures: CollectionProperty(type=UEMS_TextureParam)

    # Compact UI foldout & search state (EFF-style)
    ui_search: StringProperty(name="搜索", default="", options={"SKIP_SAVE"})
    ui_show_textures: BoolProperty(name="贴图覆写", default=True)
    ui_show_advanced_tex: BoolProperty(name="贴图导入参数 (默认继承源贴图)", default=False)
    ui_show_vectors: BoolProperty(name="颜色参数", default=False)
    ui_show_scalars: BoolProperty(name="标量参数", default=False)
    ui_show_info: BoolProperty(name="资源路径信息", default=False)


class UEMS_MaterialSlotConfig(PropertyGroup):
    """Legacy per-object material slot fallback (kept for backward compatibility with older .blend files)."""

    slot_index: IntProperty(name="Slot Index", default=0)
    slot_name: StringProperty(name="Slot Name", default="")
    is_mod_owned: BoolProperty(name="Mod 独立槽", default=False)
    mode: EnumProperty(
        name="Mode",
        items=[
            ("reuse_original", "复用原版 MI", ""),
            ("new_instance", "新建继承 MI", ""),
            ("override_instance", "覆盖原版 MI", ""),
        ],
        default="new_instance",
    )
    mit_preset: EnumProperty(
        name="官方母材质模板",
        items=MIT_PRESET_ITEMS,
        default="CUSTOM",
        update=_on_legacy_mit_preset_update,
    )
    original_mi_path: StringProperty(name="Original MI Path")
    target_mi_path: StringProperty(name="Target MI Path")
    parent_path: StringProperty(name="Parent Material Path")
    parent_class: EnumProperty(
        name="Parent Class",
        items=[
            ("MaterialInstanceConstant", "MaterialInstanceConstant", ""),
            ("Material", "Material", ""),
        ],
        default="MaterialInstanceConstant",
    )
    scalars: CollectionProperty(type=UEMS_ScalarParam)
    vectors: CollectionProperty(type=UEMS_VectorParam)
    switches: CollectionProperty(type=UEMS_SwitchParam)
    textures: CollectionProperty(type=UEMS_TextureParam)


def _poll_mesh_object(self, obj):
    return obj is not None and obj.type == "MESH"


class UEMS_ToggleMember(PropertyGroup):
    """One controlled mesh object (EFF-style) or material slot inside a Toggle Group."""

    target_object: PointerProperty(
        name="网格部件",
        type=bpy.types.Object,
        poll=_poll_mesh_object,
        description="按网格控制显隐：隐藏该网格即隐藏它对应的全部材质槽，显示即全部显示",
    )
    material: PointerProperty(name="材质", type=bpy.types.Material)
    slot_index: IntProperty(name="Slot Index", default=-1)
    slot_name: StringProperty(name="Slot Name", default="")


class UEMS_ToggleStateSlotFlag(PropertyGroup):
    target_object: PointerProperty(
        name="网格部件",
        type=bpy.types.Object,
        poll=_poll_mesh_object,
    )
    material: PointerProperty(name="材质", type=bpy.types.Material)
    slot_index: IntProperty(name="Slot Index", default=-1)
    slot_name: StringProperty(name="Slot Name", default="")
    visible: BoolProperty(name="显示", default=True)


class UEMS_ToggleState(PropertyGroup):
    name: StringProperty(name="状态名称", default="状态 1")
    slot_flags: CollectionProperty(type=UEMS_ToggleStateSlotFlag)
    mat_scalar_json: StringProperty(
        name="联动标量覆写 (JSON)",
        description='可选 JSON，例如 {"0": {"CoatAO": 0.0}}',
        default="",
    )


class UEMS_ToggleGroup(PropertyGroup):
    group_id: StringProperty(name="Group ID", default="group_0")
    group_name: StringProperty(name="组名", default="切换组")
    icon_id: EnumProperty(name="面板图标", items=MOD_ICON_ITEMS, default="clothes")
    ui_style: EnumProperty(
        name="UI 控件样式",
        description="选择该切换组在游戏内 ModHub 面板中渲染的 UI 控件形态",
        items=TOGGLE_UI_STYLE_ITEMS,
        default="card",
    )
    custom_icon_file: StringProperty(
        name="自定义图标 (PNG)",
        description="可选：指定本地 PNG 图标（或点右侧相机截取当前部件缩略图），随 Mod 打包进 Chunk 99",
        subtype="FILE_PATH",
        default="",
    )
    hotkey: StringProperty(
        name="快捷键 (UE Key)",
        description="UE 键名，例如 NumPadOne / F5 / K；设为 None 则仅在游戏内面板切换",
        default="NumPadOne",
    )
    modifier: EnumProperty(name="修饰键", items=UE_MODIFIER_ITEMS, default="None")
    default_state: IntProperty(name="默认状态", default=0, min=0)
    active_state_index: IntProperty(name="当前编辑状态", default=0)
    members: CollectionProperty(type=UEMS_ToggleMember)
    states: CollectionProperty(type=UEMS_ToggleState)
    ui_show_members: BoolProperty(name="组内材质", default=True)


class UEMS_MorphSliderItem(PropertyGroup):
    morph_name: StringProperty(name="形态键名", default="")
    display_name: StringProperty(name="显示名称", default="")
    icon_id: EnumProperty(name="图标", items=MOD_ICON_ITEMS, default="morph")
    min_value: FloatProperty(name="最小值", default=0.0, soft_min=-2.0, soft_max=2.0, precision=3)
    max_value: FloatProperty(name="最大值", default=1.0, soft_min=-2.0, soft_max=2.0, precision=3)
    default_value: FloatProperty(name="默认值", default=0.0, soft_min=-2.0, soft_max=2.0, precision=3)


class UEMS_PhysicsChain(PropertyGroup):
    chain_name: StringProperty(name="骨链名", default="Skirt_Front")
    root_bone: StringProperty(name="根骨骼", default="")
    damping: FloatProperty(name="阻尼", default=0.12, min=0.0, max=1.0)
    stiffness: FloatProperty(name="刚度", default=0.05, min=0.0, max=1.0)
    radius: FloatProperty(name="半径", default=3.0, min=0.0, max=50.0)
    limit_angle: FloatProperty(name="限位角", default=45.0, min=0.0, max=180.0)
    gravity_z: FloatProperty(name="重力 Z", default=-980.0, min=-5000.0, max=5000.0)


class UEMS_CustomAnimItem(PropertyGroup):
    anim_id: StringProperty(name="动画 ID", default="dance_01")
    display_name: StringProperty(name="显示名称", default="自定义动作 01")
    action_name: StringProperty(name="Blender Action", default="")
    replace_original_path: StringProperty(name="替换原动画路径 (可选)", default="")
    looping: BoolProperty(name="循环", default=True)
    play_rate: FloatProperty(name="倍速", default=1.0, min=0.01, max=5.0)
    blend_in: FloatProperty(name="淡入 (s)", default=0.25, min=0.0, max=2.0)
    blend_out: FloatProperty(name="淡出 (s)", default=0.25, min=0.0, max=2.0)
    hotkey: StringProperty(name="快捷键", default="None")
    modifier: EnumProperty(name="修饰键", items=UE_MODIFIER_ITEMS, default="Ctrl")
    upper_body_only: BoolProperty(name="仅上半身", default=False)


class UEMS_ObjectConfig(PropertyGroup):
    """Attached to each SkeletalMesh object in Blender (shown cleanly in Properties -> Object tab)."""

    is_configured: BoolProperty(name="已配置", default=False)
    fmodel_mesh_json: StringProperty(name="FModel SK JSON", subtype="FILE_PATH")
    fmodel_skel_json: StringProperty(name="FModel Skeleton JSON", subtype="FILE_PATH")
    target_ue_path: StringProperty(name="替换目标网格路径", default="")
    extra_target_ue_paths: StringProperty(
        name="额外同步覆盖路径",
        description="逗号分隔的额外 SkeletalMesh 覆盖路径（如同时覆盖 Body01 与 State01_Body01）",
        default="",
    )
    skeleton_ue_path: StringProperty(name="原版骨架路径", default="")
    physics_asset_ue_path: StringProperty(name="物理资产路径", default="")
    original_postprocess_bp: StringProperty(name="原版后处理物理蓝图", default="")
    preserve_vertex_colors: BoolProperty(name="保留线性顶点色", default=True)
    import_morph_targets: BoolProperty(name="导出形态键", default=True)
    reference_bones_json: StringProperty(name="Reference Bones JSON", default="[]")
    ui_show_ue_paths: BoolProperty(name="骨架与高阶 UE 路径", default=False)
    ui_show_active_mat: BoolProperty(name="当前选中材质快捷配置", default=True)

    # Legacy per-object materials collection (kept for backward compatibility only)
    materials: CollectionProperty(type=UEMS_MaterialSlotConfig)
    active_material_index: IntProperty(name="Active Material Slot", default=0)


def _on_game_id_update(self, context):
    if self.game_id == "SilverPalace":
        self.patch_suffix = "9999_P"
    elif self.game_id == "HT":
        self.patch_suffix = "P"


class UEMS_SceneSettings(PropertyGroup):
    game_id: EnumProperty(
        name="目标游戏",
        items=[
            ("SilverPalace", "白银之城 (UE 5.4)", "UE 5.4.1 IoStore v7"),
            ("HT", "异环 / NTE (UE 5.6)", "UE 5.6.1 IoStore v8"),
        ],
        default="SilverPalace",
        update=_on_game_id_update,
    )
    # Hidden/scriptable per-scene overrides (normally empty -> inherits auto-detected AddonPreferences!)
    show_path_overrides: BoolProperty(name="路径覆盖", default=False, options={"HIDDEN"})
    ue_engine_dir_override: StringProperty(name="UE 引擎目录覆盖", subtype="DIR_PATH", default="")
    ue_project_dir_override: StringProperty(name="UE 模板工程覆盖", subtype="DIR_PATH", default="")
    fmodel_content_dir_override: StringProperty(name="FModel Content 目录覆盖", subtype="DIR_PATH", default="")
    output_dir_override: StringProperty(name="输出目录覆盖", subtype="DIR_PATH", default="")

    mod_id: StringProperty(
        name="Mod ID",
        description="留空将根据目标模型名自动生成纯 ASCII ID",
        default="",
    )
    display_name: StringProperty(name="Mod 名称", default="自定义服装 Mod")
    author: StringProperty(name="作者", default="")
    pak_name: StringProperty(
        name="输出包名",
        description="留空将自动使用目标网格或 Mod 名称",
        default="",
    )
    patch_suffix: StringProperty(name="补丁后缀", default="9999_P")
    include_toggles: BoolProperty(
        name="导出按键切换",
        description="开启后导出按键切换组（多选网格共享材质会自动拆槽）；关闭则导出纯净无切换独立版（零 ModHub 底座依赖）",
        default=True,
    )
    export_both_editions: BoolProperty(
        name="同时导出双版本 (按键版 + 免费版)",
        description="一次点击依次烘焙按键切换版与纯净无切换免费版，并分别产出独立包/ZIP",
        default=False,
    )
    export_modhub_base: BoolProperty(
        name="同时输出 ModHub 底座",
        description="首次分发给玩家时勾选，额外产出 ModHub_Base_9990_P",
        default=False,
    )
    auto_deploy_to_game: BoolProperty(
        name="自动部署到游戏 ~mods",
        description="打包完成后按安全顺序 (.ucas 优先) 自动复制到游戏 Paks\\~mods 目录",
        default=False,
    )
    export_as_zip: BoolProperty(
        name="打包为 ZIP",
        description="在输出目录自动生成可直接分发的 .zip 压缩包",
        default=False,
    )
    export_all_configured: BoolProperty(
        name="批量打包场景内全部已配置网格",
        description="勾选后导出场景里所有已绑定 UE 路径的网格；不勾选则导出当前选中网格",
        default=False,
    )
    bootstrap_mode: EnumProperty(
        name="启动模式",
        items=[
            ("postprocess_bridge", "PostProcess 桥接 (纯 Pak)", ""),
            ("logic_mod_actor", "LogicMod Actor", ""),
        ],
        default="postprocess_bridge",
    )
    physics_mode: EnumProperty(
        name="物理模式",
        items=[
            ("linked_original", "透传原版物理 (推荐)", "保留游戏原本物理动骨"),
            ("anim_dynamics", "UE 原生 AnimDynamics", "零插件版本差异风险"),
            ("kawaii_physics", "KawaiiPhysics 物理", "需对齐游戏内置版本"),
            ("hybrid", "混合模式 (原版 + 自定义骨链)", "官方物理 + 新衣物理并存"),
            ("none", "不覆写物理", "完全不碰 PostProcessAnimBP"),
        ],
        default="linked_original",
    )

    toggle_groups: CollectionProperty(type=UEMS_ToggleGroup)
    active_toggle_group_index: IntProperty(name="当前切换组", default=0)

    morph_sliders: CollectionProperty(type=UEMS_MorphSliderItem)
    active_morph_slider_index: IntProperty(name="当前形态键", default=0)

    physics_chains: CollectionProperty(type=UEMS_PhysicsChain)
    active_physics_chain_index: IntProperty(name="当前物理骨链", default=0)

    custom_anims: CollectionProperty(type=UEMS_CustomAnimItem)
    active_custom_anim_index: IntProperty(name="当前动画", default=0)

    last_status: StringProperty(name="状态", default="")
    last_validation_report: StringProperty(name="校验结果", default="")


CLASSES = (
    UEMS_ScalarParam,
    UEMS_VectorParam,
    UEMS_SwitchParam,
    UEMS_TextureParam,
    UEMS_MaterialConfig,
    UEMS_MaterialSlotConfig,
    UEMS_ToggleMember,
    UEMS_ToggleStateSlotFlag,
    UEMS_ToggleState,
    UEMS_ToggleGroup,
    UEMS_MorphSliderItem,
    UEMS_PhysicsChain,
    UEMS_CustomAnimItem,
    UEMS_ObjectConfig,
    UEMS_SceneSettings,
)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Material.uems = PointerProperty(type=UEMS_MaterialConfig)
    bpy.types.Object.uems = PointerProperty(type=UEMS_ObjectConfig)
    bpy.types.Scene.uems = PointerProperty(type=UEMS_SceneSettings)


def unregister():
    del bpy.types.Scene.uems
    del bpy.types.Object.uems
    del bpy.types.Material.uems
    for cls in reversed(CLASSES):
        bpy.utils.unregister_class(cls)
