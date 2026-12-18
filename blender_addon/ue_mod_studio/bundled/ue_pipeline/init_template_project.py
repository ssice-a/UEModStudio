"""Initialize a clean, pure-Blueprint UE 5.4 / UE 5.6 template project for headless IoStore Mod cooking."""

from __future__ import annotations

import argparse
import glob
import json
import os
import shutil
import sys

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from core.game_profiles import load_profiles, GameProfile


def deploy_prebuilt_modhub(project_dir: str, ue_version: str, overwrite: bool = False) -> int:
    """Copy pre-compiled pure-Blueprint ModHub_Base .uasset files into Content/ModHub/Core/."""
    import hashlib

    # Match exact minor version (e.g. '5.4' or '5.6')
    parts = (ue_version or "").split(".")
    ver_key = f"{parts[0]}.{parts[1]}" if len(parts) >= 2 else ue_version
    src_dir = os.path.join(ROOT_DIR, "modhub_runtime", "prebuilt", ver_key)
    if not os.path.isdir(src_dir):
        return 0

    def _sha(p: str) -> str:
        with open(p, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()

    dst_dir = os.path.join(project_dir, "Content", "ModHub", "Core")
    os.makedirs(dst_dir, exist_ok=True)
    src_files = sorted(glob.glob(os.path.join(src_dir, "*.uasset")))
    expected_names = {os.path.basename(p) for p in src_files}
    for existing in glob.glob(os.path.join(dst_dir, "*.uasset")):
        if os.path.basename(existing) not in expected_names:
            try:
                os.remove(existing)
            except OSError:
                pass
    copied = 0
    for src in src_files:
        dst = os.path.join(dst_dir, os.path.basename(src))
        if (
            overwrite
            or not os.path.isfile(dst)
            or os.path.getsize(src) != os.path.getsize(dst)
            or _sha(src) != _sha(dst)
        ):
            shutil.copy2(src, dst)
            copied += 1
    return copied


DEFAULT_ENGINE_INI = """[/Script/EngineSettings.GameMapsSettings]
EditorStartupMap=/Engine/Maps/Templates/Template_Default
GameDefaultMap=/Engine/Maps/Templates/Template_Default

[/Script/Engine.RendererSettings]
r.MobileHDR=False

[/Script/PythonScriptPlugin.PythonScriptPluginSettings]
bDeveloperMode=True
bEnableContentBrowserIntegration=True
"""

DEFAULT_GAME_INI = """[/Script/UnrealEd.ProjectPackagingSettings]
BuildConfiguration=PPBC_Shipping
UsePakFile=True
bUseIoStore=True
bGenerateChunks=True
bGenerateNoChunks=False
bChunkHardReferencesOnly=False
bForceOneChunkPerFile=False
bShareMaterialShaderCode=False
bSharedMaterialNativeLibraries=False
bCookAll=False
bCookMapsOnly=False
bCompressed=False
bEncryptPakIniFiles=False
bEncryptPakIndex=False
bEncryptUAssetFiles=False
bEncryptAllAssetFiles=False
bEnablePakSigning=False
IncludePrerequisites=False
IncludeAppLocalPrerequisites=False
bIncludeCrashReporter=False
InternationalizationPreset=English
+CulturesToStage=en

[/Script/Engine.AssetManagerSettings]
!PrimaryAssetTypesToScan=ClearArray
+PrimaryAssetTypesToScan=(PrimaryAssetType="PrimaryAssetLabel",AssetBaseClass=/Script/Engine.PrimaryAssetLabel,bHasBlueprintClasses=False,bIsEditorOnly=False,Directories=((Path="/Game/ModStudio/Labels")),SpecificAssets=,Rules=(Priority=-1,ChunkId=-1,bApplyRecursively=True,CookRule=AlwaysCook))
"""

DEFAULT_EDITOR_INI = """[/Script/UnrealEd.UnrealEdEngine]
bSmoothFrameRate=False
"""


def init_ue_template_project(
    project_dir: str,
    profile: GameProfile,
    overwrite_config: bool = False,
) -> str:
    """Create a UE template project matching the target game's project name & UE version."""
    os.makedirs(project_dir, exist_ok=True)
    for sub in (
        "Config",
        "Content/ModStudio/Labels",
        "Content/ModStudio/Dummies",
        "Content/ModHub/Core",
        "Content/ModHub/Configs",
        "Content/ModHub/Anims",
        "Content/ModContent",
        "Plugins",
    ):
        os.makedirs(os.path.join(project_dir, sub.replace("/", os.sep)), exist_ok=True)

    uproject_path = os.path.join(project_dir, f"{profile.ue_project_name}.uproject")
    uproject_data = {
        "FileVersion": 3,
        "EngineAssociation": profile.ue_version,
        "Category": "",
        "Description": f"UEModStudio headless Cook template for {profile.display_name}",
        "Plugins": [
            {"Name": "PythonScriptPlugin", "Enabled": True},
            {"Name": "EditorScriptingUtilities", "Enabled": True},
        ],
    }

    if not os.path.isfile(uproject_path) or overwrite_config:
        with open(uproject_path, "w", encoding="utf-8") as f:
            json.dump(uproject_data, f, indent=2)

    configs = {
        "DefaultEngine.ini": DEFAULT_ENGINE_INI,
        "DefaultGame.ini": DEFAULT_GAME_INI,
        "DefaultEditor.ini": DEFAULT_EDITOR_INI,
    }
    for fname, content in configs.items():
        cpath = os.path.join(project_dir, "Config", fname)
        if not os.path.isfile(cpath) or overwrite_config:
            with open(cpath, "w", encoding="utf-8", newline="\r\n") as f:
                f.write(content)
        elif fname == "DefaultEngine.ini":
            # Clean up any legacy CanUseUnversionedPropertySerialization=False that causes Editor assertion
            with open(cpath, "r", encoding="utf-8", errors="replace") as f:
                existing_ini = f.read()
            if "CanUseUnversionedPropertySerialization=False" in existing_ini:
                cleaned = "\r\n".join(
                    ln for ln in existing_ini.splitlines() if "CanUseUnversionedPropertySerialization" not in ln
                )
                with open(cpath, "w", encoding="utf-8", newline="\r\n") as f:
                    f.write(cleaned.rstrip() + "\r\n")

    # Deploy bundled pre-compiled pure-Blueprint ModHub_Base assets (zero C++ / VS required!)
    deploy_prebuilt_modhub(project_dir, profile.ue_version, overwrite=overwrite_config)

    return uproject_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Initialize UEModStudio UE template project.")
    parser.add_argument("--game", default="SilverPalace", help="Game profile ID (SilverPalace, HT, etc.)")
    parser.add_argument("--project-dir", required=True, help="Target directory for the UE template project")
    parser.add_argument("--overwrite-config", action="store_true", help="Overwrite existing .uproject and INI files")
    args = parser.parse_args()

    profiles = load_profiles()
    if args.game not in profiles:
        print(f"[ERROR] Unknown game profile '{args.game}'. Available: {list(profiles.keys())}", file=sys.stderr)
        return 1

    uproject = init_ue_template_project(args.project_dir, profiles[args.game], overwrite_config=args.overwrite_config)
    print(f"[OK] Initialized UE template project: {uproject}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
