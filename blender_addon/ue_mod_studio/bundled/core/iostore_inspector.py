"""IoStore (.utoc/.ucas) & .pak post-cook inspector and zero-contamination verifier."""

from __future__ import annotations

import os
import re
import struct
from dataclasses import dataclass, field
from typing import List, Optional, Tuple


UTOC_MAGIC = b"-==--==--==--==-"
PAK_MAGIC = b"\xE1\x12\x6F\x5A"


@dataclass
class UtocInfo:
    path: str
    version: int
    header_size: int
    entry_count: int
    directory_index_size: int
    container_flags: int
    flag_names: List[str]
    is_encrypted: bool
    is_signed: bool
    is_zero_guid: bool
    extracted_paths: List[str] = field(default_factory=list)


@dataclass
class PakInfo:
    path: str
    size: int
    version: int
    encrypted_index: bool
    is_zero_guid: bool


def parse_utoc_info(utoc_path: str) -> UtocInfo:
    with open(utoc_path, "rb") as f:
        data = f.read()

    if len(data) < 96 or data[:16] != UTOC_MAGIC:
        raise ValueError(f"Invalid .utoc file (bad magic or truncated): {utoc_path}")

    version = data[16]
    hdr_size, entry_cnt = struct.unpack_from("<II", data, 20)
    dir_idx_sz = struct.unpack_from("<I", data, 48)[0]
    guid = data[64:80]
    flags = data[80]

    flag_names = []
    if flags & 1:
        flag_names.append("Compressed")
    if flags & 2:
        flag_names.append("Encrypted")
    if flags & 4:
        flag_names.append("Signed")
    if flags & 8:
        flag_names.append("Indexed")
    if flags & 16:
        flag_names.append("OnDemand")
    if not flag_names:
        flag_names.append("None")

    is_encrypted = bool(flags & 2)
    is_signed = bool(flags & 4)
    is_zero_guid = all(b == 0 for b in guid)

    # Extract readable UE asset/path tokens from unencrypted DirectoryIndex region
    extracted: List[str] = []
    if not is_encrypted and dir_idx_sz > 0:
        # Directory index sits near the tail of the unencrypted utoc (before chunk metas)
        # Scan UTF-8 / ASCII UE filename strings (.uasset/.ubulk/.uptnl/.uexp/mount point)
        for m in re.finditer(rb"[\x20-\x7e]{4,}", data[hdr_size:]):
            s = m.group(0).decode("ascii", errors="ignore")
            if (
                s.endswith((".uasset", ".uexp", ".ubulk", ".uptnl", ".umap"))
                or s.startswith(("../../../", "/Game/", "Content/"))
            ):
                extracted.append(s)

    return UtocInfo(
        path=utoc_path,
        version=version,
        header_size=hdr_size,
        entry_count=entry_cnt,
        directory_index_size=dir_idx_sz,
        container_flags=flags,
        flag_names=flag_names,
        is_encrypted=is_encrypted,
        is_signed=is_signed,
        is_zero_guid=is_zero_guid,
        extracted_paths=extracted,
    )


def parse_pak_info(pak_path: str) -> PakInfo:
    sz = os.path.getsize(pak_path)
    with open(pak_path, "rb") as f:
        tail_sz = min(sz, 512)
        f.seek(sz - tail_sz)
        tail = f.read(tail_sz)

    idx = tail.rfind(PAK_MAGIC)
    if idx == -1:
        raise ValueError(f"Invalid .pak file (magic 0x5A6F12E1 not found): {pak_path}")

    ver = struct.unpack_from("<I", tail, idx + 4)[0]
    enc_idx = bool(tail[idx - 1]) if idx >= 1 else False
    guid = tail[idx - 17 : idx - 1] if idx >= 17 else b""
    return PakInfo(
        path=pak_path,
        size=sz,
        version=ver,
        encrypted_index=enc_idx,
        is_zero_guid=all(b == 0 for b in guid),
    )


def verify_mod_iostore_trio(
    base_path_no_ext: str,
    forbidden_asset_names: List[str],
    expected_utoc_version: Optional[int] = None,
) -> Tuple[bool, List[str], UtocInfo]:
    """
    Verify a cooked mod IoStore trio (.pak/.utoc/.ucas):
    1. All 3 files exist and are non-empty.
    2. Unencrypted and unsigned.
    3. Zero forbidden dummy/base assets leaked into the mod chunk!
    """
    issues: List[str] = []
    pak_p = base_path_no_ext + ".pak"
    utoc_p = base_path_no_ext + ".utoc"
    ucas_p = base_path_no_ext + ".ucas"

    for p in (pak_p, utoc_p, ucas_p):
        if not os.path.isfile(p) or os.path.getsize(p) == 0:
            issues.append(f"Missing or empty IoStore file: {p}")

    if issues:
        raise FileNotFoundError("; ".join(issues))

    pak_info = parse_pak_info(pak_p)
    utoc_info = parse_utoc_info(utoc_p)

    if pak_info.encrypted_index:
        issues.append("Mod .pak index is encrypted! Mod paks must be unencrypted.")
    if utoc_info.is_encrypted:
        issues.append("Mod .utoc is encrypted! Mod IoStore containers must be unencrypted.")
    if utoc_info.is_signed:
        issues.append("Mod .utoc has Signed flag set! Mod containers must be unsigned.")
    if expected_utoc_version is not None and utoc_info.version > expected_utoc_version:
        issues.append(
            f"UTOC version too new for target game: got v{utoc_info.version}, game max supported is v{expected_utoc_version}!"
        )

    # Zero-contamination check against forbidden dummy assets (Skeleton, Master Material, PhysicsAsset, ModHub Base)
    lower_entries = [e.lower() for e in utoc_info.extracted_paths]
    for forb in forbidden_asset_names:
        if not forb:
            continue
        asset_stem = forb.strip("/").split("/")[-1].lower()
        target_uasset = asset_stem + ".uasset"
        for entry in lower_entries:
            if entry == target_uasset or entry.endswith("/" + target_uasset):
                issues.append(
                    f"CONTAMINATION DETECTED: forbidden dummy/base asset '{forb}' leaked into mod chunk ({entry})!"
                )

    return len(issues) == 0, issues, utoc_info
