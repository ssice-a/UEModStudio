"""
End-to-end headless UE5 Mod builder & IoStore packer orchestrator.

Steps:
  1. Load & validate mod_manifest.json + target GameProfile.
  2. Auto-initialize UE template project if not present yet.
  3. Launch UnrealEditor-Cmd.exe (headless) with ue_build_mod.py to import assets & build 3-Chunk labels.
  4. Launch RunUAT.bat BuildCookRun (headless, pure Blueprint -skipbuild, IoStore + Chunks).
  5. Locate pakchunk99 (.pak/.utoc/.ucas) and run strict zero-contamination verification.
  6. Export final renamed <pak_name>_<patch_suffix>.{pak,utoc,ucas} (+ optional ModHub_Base_P from Chunk 98).
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import shutil
import subprocess
import sys
from typing import List, Optional

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from core.env_detector import get_default_user_data_dir
from core.game_profiles import load_profiles, GameProfile
from core.iostore_inspector import verify_mod_iostore_trio
from core.manifest_schema import ModManifest, validate_manifest
from core.silverpalace_adapter import adapt_iostore_for_silverpalace
from ue_pipeline.init_template_project import init_ue_template_project


def _run_subprocess(cmd: List[str], env: Optional[dict] = None, label: str = "cmd") -> int:
    print(f"\n[UEModStudio] >>> Running {label}:")
    print("  " + " ".join(f'"{c}"' if " " in c else c for c in cmd))
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        env=env,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert proc.stdout is not None
    for line in proc.stdout:
        s = line.rstrip()
        # Stream important lines cleanly
        if any(
            k in s
            for k in (
                "[UEModStudio]",
                "Error:",
                "Warning:",
                "Display: ",
                "Cooked",
                "BUILD SUCCESSFUL",
                "AutomationTool exiting",
                "Failed",
                "Traceback",
            )
        ):
            print("  " + s)
    return proc.wait()


def _find_chunk_base(paks_dir: str, chunk_id: int) -> Optional[str]:
    pattern = os.path.join(paks_dir, f"pakchunk{chunk_id}-*.utoc")
    matches = sorted(glob.glob(pattern))
    if not matches:
        return None
    return os.path.splitext(matches[0])[0]


def build_and_pack_mod(
    manifest_path: str,
    engine_dir: Optional[str] = None,
    project_dir: Optional[str] = None,
    output_dir: Optional[str] = None,
    export_modhub_base: bool = False,
    skip_cook: bool = False,
    profiles_config: Optional[str] = None,
) -> dict:
    manifest_path = os.path.abspath(manifest_path)
    manifest = ModManifest.load(manifest_path)
    errors, warnings = validate_manifest(manifest, check_files_exist=True)
    for w in warnings:
        print(f"[WARN] {w}")
    if errors:
        raise ValueError("Manifest validation failed:\n  - " + "\n  - ".join(errors))

    profiles = load_profiles(profiles_config)
    if manifest.game_id not in profiles:
        raise ValueError(f"Unknown game_id '{manifest.game_id}'. Available: {list(profiles.keys())}")
    profile: GameProfile = profiles[manifest.game_id]

    ue_dir_raw = engine_dir or profile.ue_engine_dir
    if not ue_dir_raw:
        raise FileNotFoundError(
            f"No Unreal Engine {profile.ue_version} installation configured or auto-detected for '{manifest.game_id}'. "
            f"Pass --engine-dir or set it in Blender Addon Preferences."
        )
    ue_dir = os.path.abspath(ue_dir_raw)
    editor_cmd = os.path.join(ue_dir, "Engine", "Binaries", "Win64", "UnrealEditor-Cmd.exe")
    run_uat = os.path.join(ue_dir, "Engine", "Build", "BatchFiles", "RunUAT.bat")
    if not os.path.isfile(editor_cmd):
        raise FileNotFoundError(f"UnrealEditor-Cmd.exe not found at: {editor_cmd}")
    if not skip_cook and not os.path.isfile(run_uat):
        raise FileNotFoundError(f"RunUAT.bat not found at: {run_uat}")

    default_ws = get_default_user_data_dir()
    proj_dir = os.path.abspath(
        project_dir or os.path.join(default_ws, "ue_projects", profile.ue_project_name)
    )
    uproject = init_ue_template_project(proj_dir, profile, overwrite_config=False)

    out_dir = os.path.abspath(output_dir or os.path.join(default_ws, "dist", manifest.game_id, manifest.mod_id))
    os.makedirs(out_dir, exist_ok=True)
    report_path = os.path.join(proj_dir, "Saved", "ModStudio", f"build_report_{manifest.mod_id}.json")

    # Step 1: Headless UE Python import & 3-Chunk label setup
    # Write a tiny launcher inside Saved/ModStudio using forward slashes so UE's
    # -ExecutePythonScript= parser NEVER chokes on spaces ('Blender Foundation')
    # or Windows backslash escapes ('\bundled\ue_pipeline\ue_build_mod.py' -> \b, \u)!
    build_script = os.path.join(ROOT_DIR, "ue_pipeline", "ue_build_mod.py")
    launcher_dir = os.path.join(proj_dir, "Saved", "ModStudio")
    os.makedirs(launcher_dir, exist_ok=True)
    launcher_script = os.path.join(launcher_dir, "uems_ue_launcher.py")
    with open(launcher_script, "w", encoding="utf-8") as lf:
        lf.write(
            "import os, runpy, sys\n"
            "root = os.environ['UEMODSTUDIO_BUNDLED_ROOT']\n"
            "if root not in sys.path:\n"
            "    sys.path.insert(0, root)\n"
            "runpy.run_path(os.environ['UEMODSTUDIO_BUILD_SCRIPT'], run_name='__main__')\n"
        )

    env = os.environ.copy()
    env["UEMODSTUDIO_MANIFEST"] = manifest_path
    env["UEMODSTUDIO_REPORT"] = report_path
    env["UEMODSTUDIO_BUNDLED_ROOT"] = ROOT_DIR
    env["UEMODSTUDIO_BUILD_SCRIPT"] = build_script

    # Remove any stale report BEFORE running UnrealEditor-Cmd.exe:
    # UE5 often exits with rc=0 even when -ExecutePythonScript raises an exception!
    if os.path.isfile(report_path):
        os.remove(report_path)

    rc = _run_subprocess(
        [
            editor_cmd,
            uproject,
            f"-ExecutePythonScript={launcher_script.replace(os.sep, '/')}",
            "-unattended",
            "-nop4",
            "-nosplash",
            "-NullRHI",
            "-stdout",
            "-FullStdOutLogOutput",
        ],
        env=env,
        label="UE Headless Import & Chunk Labeling",
    )
    if rc != 0:
        raise RuntimeError(f"UnrealEditor-Cmd.exe failed with exit code {rc}")
    if not os.path.isfile(report_path):
        raise RuntimeError(
            f"Build report missing after UE script execution (UE Python script likely raised an error; "
            f"check the UE stdout above): {report_path}"
        )

    with open(report_path, "r", encoding="utf-8") as f:
        build_report = json.load(f)
    if build_report.get("status") != "ok" or build_report.get("mod_id") != manifest.mod_id:
        raise RuntimeError(
            f"Build report validation failed (expected mod_id='{manifest.mod_id}', status='ok'; "
            f"got mod_id='{build_report.get('mod_id')}', status='{build_report.get('status')}')."
        )

    result = {
        "build_report": build_report,
        "uproject": uproject,
        "output_files": [],
        "verified": False,
    }
    if skip_cook:
        print("[UEModStudio] --skip-cook set; stopping after UE import step.")
        return result

    # Step 2: Headless Cook + IoStore Stage & Pak (pure Blueprint, -skipbuild)
    staging_dir = os.path.join(proj_dir, "Saved", "StagedBuilds")
    rc = _run_subprocess(
        [
            run_uat,
            "BuildCookRun",
            f"-project={uproject}",
            "-noP4",
            "-platform=Win64",
            "-clientconfig=Shipping",
            "-cook",
            "-stage",
            "-pak",
            "-iostore",
            "-VersionCookedContent",
            "-skipbuild",
            "-nodebuginfo",
            "-unattended",
            "-utf8output",
            f"-stagingdirectory={staging_dir}",
        ],
        env=env,
        label="RunUAT BuildCookRun (IoStore + Chunks)",
    )
    if rc != 0:
        raise RuntimeError(f"RunUAT BuildCookRun failed with exit code {rc}")

    # Step 3: Locate staged Paks directory (UE5 uses Windows/ or WindowsNoEditor/)
    paks_candidates = [
        os.path.join(staging_dir, "Windows", profile.ue_project_name, "Content", "Paks"),
        os.path.join(staging_dir, "WindowsNoEditor", profile.ue_project_name, "Content", "Paks"),
    ]
    paks_dir = next((d for d in paks_candidates if os.path.isdir(d)), None)
    if not paks_dir:
        raise FileNotFoundError(f"Could not find staged Paks directory under {staging_dir}")

    # Step 4: Verify & export Chunk 99 (this Mod)
    c99_base = _find_chunk_base(paks_dir, profile.chunk_mod_content)
    if not c99_base:
        raise FileNotFoundError(
            f"pakchunk{profile.chunk_mod_content}-*.utoc not found in {paks_dir}! "
            f"Found files: {os.listdir(paks_dir)}"
        )

    forbidden = list(build_report.get("chunk0_dummies", [])) + list(build_report.get("chunk98_base", []))
    ok, issues, utoc_info = verify_mod_iostore_trio(
        c99_base,
        forbidden_asset_names=forbidden,
        expected_utoc_version=profile.utoc_expected_version,
    )
    print(
        f"[UEModStudio] Chunk {profile.chunk_mod_content} IoStore audit: "
        f"ver={utoc_info.version}, entries={utoc_info.entry_count}, flags={utoc_info.flag_names}"
    )
    if not ok:
        raise RuntimeError("POST-COOK ZERO-CONTAMINATION AUDIT FAILED:\n  - " + "\n  - ".join(issues))

    pak_stem = manifest.pak_name or f"{manifest.mod_id}"
    suffix = manifest.patch_suffix or profile.default_patch_order_suffix
    final_base = os.path.join(out_dir, f"{pak_stem}_{suffix}")

    for ext in (".pak", ".utoc", ".ucas"):
        src = c99_base + ext
        dst = final_base + ext
        shutil.copy2(src, dst)
        result["output_files"].append(dst)

    if profile.apply_silverpalace_ue55_backport_adapter:
        rep99 = adapt_iostore_for_silverpalace(final_base)
        print(
            f"[UEModStudio] SilverPalace UE5.5-backport adapter (Chunk {profile.chunk_mod_content}): "
            f"TocVer {rep99.toc_version_before}->{rep99.toc_version_after}, "
            f"ContHdrUpgraded={rep99.container_header_upgraded}, "
            f"SkeletalMeshesPatched={rep99.skeletal_meshes_patched}, "
            f"MaterialsPatched={rep99.materials_patched}, "
            f"ScriptImportsRemapped={rep99.script_imports_remapped}, "
            f"CustomVersionsUpgraded={rep99.custom_versions_upgraded}"
        )
        ok_post, issues_post, _ = verify_mod_iostore_trio(
            final_base,
            forbidden_asset_names=forbidden,
            expected_utoc_version=profile.utoc_expected_version,
        )
        if not ok_post:
            raise RuntimeError("POST-ADAPT AUDIT FAILED:\n  - " + "\n  - ".join(issues_post))

    # Optional: Export Chunk 98 (Shared ModHub_Base_P)
    if export_modhub_base:
        c98_base = _find_chunk_base(paks_dir, profile.chunk_modhub_base)
        if c98_base:
            ok98, issues98, _ = verify_mod_iostore_trio(
                c98_base,
                forbidden_asset_names=list(build_report.get("chunk0_dummies", [])),
                expected_utoc_version=profile.utoc_expected_version,
            )
            if not ok98:
                raise RuntimeError("ModHub Base Chunk 98 audit failed:\n  - " + "\n  - ".join(issues98))
            hub_base = os.path.join(out_dir, f"ModHub_Base_9990_P")
            for ext in (".pak", ".utoc", ".ucas"):
                shutil.copy2(c98_base + ext, hub_base + ext)
                result["output_files"].append(hub_base + ext)
            if profile.apply_silverpalace_ue55_backport_adapter:
                rep98 = adapt_iostore_for_silverpalace(hub_base)
                print(
                    f"[UEModStudio] SilverPalace UE5.5-backport adapter (ModHub Base): "
                    f"TocVer {rep98.toc_version_before}->{rep98.toc_version_after}, "
                    f"ContHdrUpgraded={rep98.container_header_upgraded}, "
                    f"SkeletalMeshesPatched={rep98.skeletal_meshes_patched}, "
                    f"MaterialsPatched={rep98.materials_patched}, "
                    f"ScriptImportsRemapped={rep98.script_imports_remapped}, "
                    f"CustomVersionsUpgraded={rep98.custom_versions_upgraded}"
                )

    result["verified"] = True
    print("[UEModStudio] SUCCESS! Clean IoStore trio exported:")
    for fp in result["output_files"]:
        print(f"  -> {fp} ({os.path.getsize(fp):,} bytes)")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="UEModStudio headless UE import, Cook, verify & IoStore packer.")
    parser.add_argument("--manifest", required=True, help="Path to mod_manifest.json")
    parser.add_argument("--engine-dir", default=None, help="Override Unreal Engine installation directory")
    parser.add_argument("--project-dir", default=None, help="Override UE template project directory")
    parser.add_argument("--output-dir", default=None, help="Output directory for final _P.{pak,utoc,ucas}")
    parser.add_argument("--export-modhub-base", action="store_true", help="Also export Chunk 98 ModHub_Base_P")
    parser.add_argument("--skip-cook", action="store_true", help="Only run UE Python import + Chunk labeling")
    args = parser.parse_args()

    try:
        build_and_pack_mod(
            manifest_path=args.manifest,
            engine_dir=args.engine_dir,
            project_dir=args.project_dir,
            output_dir=args.output_dir,
            export_modhub_base=args.export_modhub_base,
            skip_cook=args.skip_cook,
        )
        return 0
    except Exception as exc:
        print(f"[UEModStudio ERROR] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
