"""
Portable, zero-hardcoded-path environment auto-detector for Windows.

Discovers on ANY user's machine:
  - Installed Unreal Engine versions (5.4, 5.5, 5.6, etc.) via:
      1. Epic Games LauncherInstalled.dat
      2. Windows Registry (HKLM / HKCU)
      3. Common drive-root & Epic Games directory scan across all mounted drives
  - FModel Output / Exports directory via %APPDATA%\\FModel\\AppSettings.json
  - Target game directories (Silver Palace, Neverness To Everness / HT) via FModel settings & common paths
  - Default portable user workspace under %LOCALAPPDATA%\\UEModStudio
"""

from __future__ import annotations

import json
import os
import re
import shutil
import string
from typing import Dict, List, Optional, Tuple


def get_default_user_data_dir() -> str:
    """
    Return a clean per-user writable workspace directory on any Windows PC.
    Avoids bloating the C: system drive:
      1. Prefers D:\\UEModStudio if D:\\ exists, is writable, and has >= 10 GB free.
      2. Otherwise picks the non-system drive (D..Z) with the most free space (<Drive>:\\UEModStudio).
      3. Falls back to %LOCALAPPDATA%\\UEModStudio only on C:-only machines.
    """
    sys_drive = (os.environ.get("SystemDrive") or "C:").rstrip("\\/").upper()
    non_sys_drives: List[Tuple[int, str]] = []
    for ch in string.ascii_uppercase[2:]:
        drv = f"{ch}:"
        if drv == sys_drive:
            continue
        root = f"{drv}\\"
        if os.path.exists(root):
            try:
                free_bytes = shutil.disk_usage(root).free
                non_sys_drives.append((free_bytes, root))
            except Exception:
                continue

    # 1. Prefer D:\UEModStudio directly if D:\ has >= 10 GB free
    for free_bytes, root in non_sys_drives:
        if root.upper().startswith("D:") and free_bytes >= 10 * (1024 ** 3):
            return os.path.join(root, "UEModStudio")

    # 2. Otherwise pick the largest free non-system drive (>= 10 GB)
    non_sys_drives.sort(reverse=True)
    if non_sys_drives and non_sys_drives[0][0] >= 10 * (1024 ** 3):
        return os.path.join(non_sys_drives[0][1], "UEModStudio")

    # 3. Single-drive fallback
    local_app = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(local_app, "UEModStudio")


def read_ue_build_version(engine_dir: str) -> Optional[str]:
    """Verify an Unreal Engine root folder and return 'Major.Minor.Patch' (e.g. '5.4.4')."""
    if not engine_dir or not os.path.isdir(engine_dir):
        return None
    editor_cmd = os.path.join(engine_dir, "Engine", "Binaries", "Win64", "UnrealEditor-Cmd.exe")
    if not os.path.isfile(editor_cmd):
        return None
    ver_file = os.path.join(engine_dir, "Engine", "Build", "Build.version")
    if os.path.isfile(ver_file):
        try:
            with open(ver_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            maj = data.get("MajorVersion")
            mn = data.get("MinorVersion")
            pat = data.get("PatchVersion", 0)
            if maj is not None and mn is not None:
                return f"{maj}.{mn}.{pat}"
        except Exception:
            pass
    # Fallback: parse directory name like UE_5.4
    m = re.search(r"5\.(\d+)", os.path.basename(engine_dir))
    if m:
        return f"5.{m.group(1)}.0"
    return "5.0.0"


def _scan_registry_ue() -> List[str]:
    found: List[str] = []
    try:
        import winreg  # Windows stdlib
    except ImportError:
        return found

    # HKLM\SOFTWARE\EpicGames\Unreal Engine\<ver>\InstalledDirectory
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\EpicGames\Unreal Engine") as root:
            idx = 0
            while True:
                try:
                    sub_name = winreg.EnumKey(root, idx)
                    idx += 1
                    with winreg.OpenKey(root, sub_name) as sub:
                        val, _ = winreg.QueryValueEx(sub, "InstalledDirectory")
                        if isinstance(val, str) and os.path.isdir(val):
                            found.append(os.path.normpath(val))
                except OSError:
                    break
    except OSError:
        pass

    # HKCU\SOFTWARE\Epic Games\Unreal Engine\Builds (source/custom builds)
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"SOFTWARE\Epic Games\Unreal Engine\Builds") as root:
            idx = 0
            while True:
                try:
                    _, val, _ = winreg.EnumValue(root, idx)
                    idx += 1
                    if isinstance(val, str) and os.path.isdir(val):
                        found.append(os.path.normpath(val))
                except OSError:
                    break
    except OSError:
        pass

    return found


def _scan_epic_launcher_dat() -> List[str]:
    found: List[str] = []
    prog_data = os.environ.get("PROGRAMDATA", r"C:\ProgramData")
    dat_path = os.path.join(prog_data, "Epic", "UnrealEngineLauncher", "LauncherInstalled.dat")
    if not os.path.isfile(dat_path):
        return found
    try:
        with open(dat_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        for item in data.get("InstallationList", []) or []:
            loc = item.get("InstallLocation", "")
            if isinstance(loc, str) and os.path.isdir(loc):
                found.append(os.path.normpath(loc))
    except Exception:
        pass
    return found


def _scan_common_drive_ue_dirs() -> List[str]:
    found: List[str] = []
    # Check existing drives C..Z
    drives = [f"{ch}:\\" for ch in string.ascii_uppercase[2:] if os.path.exists(f"{ch}:\\")]
    rel_patterns = [
        "Program Files\\Epic Games",
        "Epic Games",
        "UnrealEngine",
        "UE",
        "",
    ]
    for drv in drives:
        for rel in rel_patterns:
            base = os.path.join(drv, rel) if rel else drv
            if not os.path.isdir(base):
                continue
            try:
                for entry in os.listdir(base):
                    low = entry.lower()
                    if low.startswith(("ue_5.", "ue5.", "unrealengine")):
                        cand = os.path.join(base, entry)
                        if os.path.isdir(cand):
                            if os.path.isfile(os.path.join(cand, "Engine", "Binaries", "Win64", "UnrealEditor-Cmd.exe")):
                                found.append(os.path.normpath(cand))
                            else:
                                # Check one level nested (e.g. D:\Unreal\UE_5.6)
                                try:
                                    for sub in os.listdir(cand):
                                        sub_p = os.path.join(cand, sub)
                                        if os.path.isfile(os.path.join(sub_p, "Engine", "Binaries", "Win64", "UnrealEditor-Cmd.exe")):
                                            found.append(os.path.normpath(sub_p))
                                except OSError:
                                    pass
            except OSError:
                continue
    return found


def detect_ue_installations() -> Dict[str, Tuple[str, str]]:
    """
    Detect installed UE5 engines on the local machine.
    Returns dict: major_minor (e.g. '5.4', '5.6') -> (engine_dir, full_version_str).
    """
    candidates: List[str] = []
    candidates.extend(_scan_epic_launcher_dat())
    candidates.extend(_scan_registry_ue())
    candidates.extend(_scan_common_drive_ue_dirs())

    seen = set()
    by_minor: Dict[str, Tuple[str, str]] = {}
    for c in candidates:
        norm = os.path.normcase(os.path.normpath(c))
        if norm in seen:
            continue
        seen.add(norm)
        full_ver = read_ue_build_version(c)
        if not full_ver:
            continue
        parts = full_ver.split(".")
        minor_key = f"{parts[0]}.{parts[1]}" if len(parts) >= 2 else full_ver
        if minor_key not in by_minor:
            by_minor[minor_key] = (os.path.normpath(c), full_ver)

    return by_minor


def detect_fmodel_settings() -> Dict[str, object]:
    """
    Read %APPDATA%\\FModel\\AppSettings.json on the current user's PC.
    Returns dict with keys: output_dir, exports_dir, game_dirs (list of detected game roots).
    """
    result: Dict[str, object] = {
        "found": False,
        "output_dir": "",
        "exports_dir": "",
        "game_dirs": [],
    }
    appdata = os.environ.get("APPDATA", "")
    settings_path = os.path.join(appdata, "FModel", "AppSettings.json")
    if not os.path.isfile(settings_path):
        return result

    try:
        with open(settings_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        out_dir = data.get("OutputDirectory", "") or ""
        if out_dir:
            out_dir = os.path.normpath(out_dir)
            result["found"] = True
            result["output_dir"] = out_dir
            exp = os.path.join(out_dir, "Exports")
            result["exports_dir"] = exp if os.path.isdir(exp) else out_dir

        game_dirs: List[str] = []
        top_gd = data.get("GameDirectory", "")
        if isinstance(top_gd, str) and os.path.isdir(top_gd):
            game_dirs.append(os.path.normpath(top_gd))
        for _, entry in (data.get("PerDirectory") or {}).items():
            if isinstance(entry, dict):
                gd = entry.get("GameDirectory", "")
                if isinstance(gd, str) and os.path.isdir(gd):
                    norm_gd = os.path.normpath(gd)
                    if norm_gd not in game_dirs:
                        game_dirs.append(norm_gd)
        result["game_dirs"] = game_dirs
    except Exception:
        pass
    return result


def resolve_fmodel_content_dir_for_game(exports_dir: str, ue_project_name: str) -> str:
    """Given FModel Exports root, resolve '<exports_dir>/<ProjectName>/Content' if present."""
    if not exports_dir:
        return ""
    cand = os.path.join(exports_dir, ue_project_name, "Content")
    if os.path.isdir(cand):
        return os.path.normpath(cand)
    return os.path.normpath(exports_dir)


def detect_game_paks_output_dir(game_id: str, fmodel_game_dirs: List[str]) -> str:
    """Best-effort detection of a game's Paks/Mods folder from FModel's known game directories."""
    for gd in fmodel_game_dirs:
        low = gd.lower()
        if game_id == "SilverPalace" and ("silver palace" in low or "silverpalace" in low):
            for rel in (
                os.path.join("SilverPalace", "Content", "Paks", "~mods"),
                os.path.join("Content", "Paks", "~mods"),
            ):
                base_paks = os.path.dirname(os.path.join(gd, rel))
                if os.path.isdir(base_paks):
                    return os.path.normpath(os.path.join(gd, rel))
        elif game_id == "HT" and ("neverness" in low or "\\ht" in low or low.endswith("ht")):
            for rel in (
                os.path.join("Client", "WindowsNoEditor", "HT", "Content", "Paks", "Mods"),
                os.path.join("HT", "Content", "Paks", "Mods"),
                os.path.join("Mods"),
            ):
                cand = os.path.join(gd, rel)
                if os.path.isdir(os.path.dirname(cand)):
                    return os.path.normpath(cand)
    return ""


def detect_full_environment() -> dict:
    """One-shot portable environment discovery for Preferences & CLI."""
    ue_map = detect_ue_installations()
    fm = detect_fmodel_settings()
    exports_dir = str(fm.get("exports_dir", ""))
    game_dirs = list(fm.get("game_dirs", []))
    return {
        "ue_installations": {k: {"dir": v[0], "version": v[1]} for k, v in ue_map.items()},
        "fmodel": fm,
        "user_data_dir": get_default_user_data_dir(),
        "suggested": {
            "SilverPalace": {
                "ue_engine_dir": ue_map["5.4"][0] if "5.4" in ue_map else "",
                "fmodel_content_dir": resolve_fmodel_content_dir_for_game(exports_dir, "SilverPalace"),
                "output_dir": detect_game_paks_output_dir("SilverPalace", game_dirs),
            },
            "HT": {
                "ue_engine_dir": ue_map["5.6"][0] if "5.6" in ue_map else "",
                "fmodel_content_dir": resolve_fmodel_content_dir_for_game(exports_dir, "HT"),
                "output_dir": detect_game_paks_output_dir("HT", game_dirs),
            },
        },
    }


if __name__ == "__main__":
    print(json.dumps(detect_full_environment(), indent=2, ensure_ascii=False))
