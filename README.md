# UEModStudio

UE5 Mod 工作台套件，包含 **Blender 插件 (`ue_mod_studio`)**、**UE 编辑器 C++ 蓝图修补/检查模块 (`ModHubOptEditor`)** 以及 **UE 5.4 / 5.6 工程底座模板 (`SilverPalace` / `HT`)**，提供从 PSK 规范化导入、材质参数/贴图覆写、按键切换与 Morph 滑块配置到无头 `RunUAT` 3-Chunk IoStore 烹调打包的完整管线。

---

## 仓库结构

```text
UEModStudio/
├── blender_addon/
│   └── ue_mod_studio/                  # Blender 4.2+ / 5.x 插件本体 (v0.6.0)
│       ├── __init__.py
│       ├── blender_manifest.toml
│       ├── ui_panels.py                # 3D 视图侧边栏与属性面板 (材质 / 物体 / 形态键滑块)
│       ├── psk_importer.py             # PSK 导入与 UE5 Mod 骨架规范化
│       ├── fmodel_sync.py              # FModel 材质 JSON / MIT 模板同步与热键分类
│       ├── exporter.py                 # FBX + PNG + mod_manifest.json 导出与打包调度
│       ├── preferences.py              # 自动环境探测与插件首选项
│       ├── properties.py               # 场景 / 物体 / 材质属性定义
│       └── bundled/
│           ├── core/                   # env_detector, game_profiles, manifest_schema, fmodel_parser,
│           │                           # iostore_inspector, silverpalace_adapter (IoStore v7 适配)
│           ├── ue_pipeline/            # init_template_project.py, ue_build_mod.py, cook_and_pack.py
│           └── modhub_runtime/prebuilt/
│               ├── 5.4/                # 预编译 ModHub 纯蓝图运行时资产 (45 个 .uasset)
│               └── 5.6/                # 预编译 ModHub 纯蓝图运行时资产 (45 个 .uasset)
└── ue_editor/
    ├── ModHubOptEditor/                # UE C++ Editor Commandlet 工程 (ModHubFix / ModHubOpt)
    │   ├── ModHubOpt.uproject
    │   ├── Config/
    │   └── Source/
    │       ├── ModHubOptEditor.Target.cs
    │       └── ModHubOptEditor/
    └── templates/
        ├── SilverPalace/               # UE 5.4 无头烹调模板 (SilverPalace.uproject, Config, ModStudio)
        └── HT/                         # UE 5.6 无头烹调模板 (HT.uproject, Config, ModStudio)
```

---

## 核心特性

### 1. Blender 插件 (`blender_addon/ue_mod_studio`)
- **Blender 兼容性**：支持 Blender `4.2.0` 及以上版本（含 Blender `5.x`）。
- **材质与贴图覆写**：支持在材质槽直接加载 FModel 导出的 MI JSON 或选择模板，配置 PNG 贴图覆写（继承源贴图压缩设置 / sRGB）及标量、向量参数覆写。
- **ModHub 按键切换与形态键**：配置多分组开关状态（`S_ModToggleGroup` / `S_ModToggleState`）、Morph 滑块（`S_ModMorphSlider`）及动画条目（`S_ModAnimEntry`）。
- **全自动 UE5 无头烹调打包**：
  - 按 `game_profiles.py` 自动匹配目标游戏配置（内置 `SilverPalace` UE 5.4 与 `HT` UE 5.6）。
  - 通过 `ue_build_mod.py` 严格划分 3 个 Chunk：Chunk 0（`PAL_Chunk0_Dummies` 哑元依赖，烹调后剔除）、Chunk 98（`PAL_Chunk98_ModHub` 共享底座）、Chunk 99（`PAL_Chunk99_Mod` Mod 本体）。
  - 对 `SilverPalace` 自动调用 `silverpalace_adapter.py` 与 `iostore_inspector.py` 完成 IoStore 容器版本转换与污染校验。

### 2. UE 编辑器模块与模板 (`ue_editor/`)
- **`ModHubOptEditor`**：包含两个编辑器 Commandlet：
  - `ModHubFix`（`-run=ModHubFix -Mode=Inspect|InspectAll|Fix`）：程序化修补、检查并零报错编译验证 `WBP_ModHub` 与 `ABP_ModBridge`。
  - `ModHubOpt`（`-run=ModHubOpt`）：导出 `/Game/ModHub/Core` 蓝图图表结构用于比对分析。
- **`templates/SilverPalace` & `templates/HT`**：无头烹调模板基底（含 `M_ModStudio_StubMaster` 与 Chunk 0/98/99 `PrimaryAssetLabel`）。运行 `bundled/ue_pipeline/init_template_project.py` 时会自动将对应 UE 版本的 `bundled/modhub_runtime/prebuilt/{5.4,5.6}/*.uasset` 部署至模板工程的 `Content/ModHub/Core/`。

---

## 快速使用

### 安装 Blender 插件
1. 将仓库中的 `blender_addon/ue_mod_studio` 文件夹打包为 `.zip`，或直接复制/软链接到 Blender 的 `scripts/addons/` 目录。
2. 在 Blender `编辑 -> 偏好设置 -> 插件` 中启用 **UE Mod Studio**。
3. 本机已安装 Unreal Engine（5.4 / 5.6）及 FModel 时，插件会自动识别引擎路径与导出目录。

### 编译 / 运行 UE `ModHubOptEditor`（可选，仅修改 ModHub 源码时需要）
1. 将对应版本 `blender_addon/ue_mod_studio/bundled/modhub_runtime/prebuilt/<5.4|5.6>/*.uasset` 放入 `ue_editor/ModHubOptEditor/Content/ModHub/Core/`。
2. 使用对应版本的 `Build.bat` 编译 `ModHubOptEditor Win64 Development`，再通过 `UnrealEditor-Cmd.exe` 运行 `-run=ModHubFix -Mode=InspectAll` 或 `-Mode=Fix`。

---

## License

[MIT](LICENSE)
