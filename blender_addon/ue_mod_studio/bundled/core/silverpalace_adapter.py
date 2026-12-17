"""Pure-Python Silver Palace (UE 5.4.1 with UE 5.5 backports) IoStore/ZenPackage adapter.

Silver Palace's shipping engine reports `5.4.1-0+UE5` but backports three UE 5.5
binary changes that crash or break vanilla UE 5.4.4 cooked IoStore packages:

1. `USkeletalMesh` (`FSkeletalMeshRenderData::Serialize`):
   Unconditionally serializes an empty 62-byte UE 5.5 `Nanite::FResources` struct
   (`FStripDataFlags(0x05, 0x00)` + 60 zero bytes) immediately before
   `(NumInlinedLODs, NumNonOptionalLODs, DummyObjs)`. Without these 62 bytes,
   Silver Palace's `FAsyncLoadingThread` overreads past the end of the ZenPackage
   buffer inside `Nanite::FResources::Serialize` -> `memcpy` (`EXCEPTION_ACCESS_VIOLATION`).

2. `UUserDefinedStruct` ScriptImport relocation:
   Moved from `/Script/Engine.UserDefinedStruct` (UE 5.4) to
   `/Script/CoreUObject.UserDefinedStruct` (UE 5.5 / Silver Palace `global.utoc`):
     - `0x4882920A53C21DDE` -> `0x65936D65A6572C22` (UserDefinedStruct)
     - `0x64B5085B3344056D` -> `0x639AC85A9E02E80C` (Default__UserDefinedStruct)

3. IoStore container versioning:
   - `FIoStoreTocHeader.Version`: `6` (`OnDemandMetaData`) -> `7` (`RemovedOnDemandMetaData`)
   - `FIoContainerHeader.Version`: `3` (`NoExportInfo`) -> `4` (Silver Palace custom v4:
     appends 12 zero bytes after `PackageRedirects`: `ScopeChunkId (int32=0)`,
     `DeletedPackageIds (TArray count=0)`, and `SoftPackageReferences (count=0)`,
     yielding the exact 32-byte empty tail expected by Silver Palace's `ReadContainerHeader`).

This module patches any uncompressed UE 5.4 IoStore trio (`.utoc` + `.ucas`) in-place
with zero external binary dependencies and recomputes exact `BLAKE3-160` (`FIoChunkHash`)
chunk metadata so both Silver Palace and `retoc verify` validate 100% cleanly.
"""

from __future__ import annotations

import os
import struct
from dataclasses import dataclass, field
from typing import Dict, List, Tuple

UTOC_MAGIC = b"-==--==--==--==-"
CONTAINER_HEADER_SIG = 0x496F436E

TOC_VER_ON_DEMAND = 6
TOC_VER_REMOVED_ON_DEMAND = 7

CONT_HDR_VER_NO_EXPORT_INFO = 3
CONT_HDR_VER_SOFT_PACKAGE_REFS = 4

CHUNK_TYPE_EXPORT_BUNDLE = 1
CHUNK_TYPE_CONTAINER_HEADER = 6

# Vanilla UE 5.4 pakchunk99-Windows default FIoContainerId = CityHash64("pakchunk99-windows" UTF-16LE).
# Multiple mods cooked as pakchunk99 and renamed post-cook would ALL collide on this exact ContainerId
# (and its ContainerHeader FIoChunkId), causing UE5 FFilePackageStoreBackend to shadow all other mods'
# ContainerHeaders and corrupt their ImportedPackages tables (missing materials + NULL Skeleton -> T-pose!).
PAKCHUNK99_CONTAINER_ID = 0x72C9EAB8FA998FF5

# FPackageObjectIndex (Type=ScriptImport -> top 2 bits = 01 -> 0x4000000000000000)
USKELETALMESH_CLASS_ID = 0x42D93E6ACFCE1861

SCRIPT_IMPORT_REMAP_UE54_TO_SP: Dict[int, int] = {
    # /Script/Engine.UserDefinedStruct -> /Script/CoreUObject.UserDefinedStruct
    0x4882920A53C21DDE: 0x65936D65A6572C22,
    # /Script/Engine.Default__UserDefinedStruct -> /Script/CoreUObject.Default__UserDefinedStruct
    0x64B5085B3344056D: 0x639AC85A9E02E80C,
}

# Silver Palace's UE 5.4.1 fork bumps two FCustomVersion enums by +1 relative to vanilla UE 5.4.4:
#   - FRenderingObjectVersion (12F88B9F-8875-4AFC-A67C-D90C383ABD29): 48 -> 49
#   - FFortniteMainBranchObjectVersion (601D1886-AC64-4F84-AA16-D3DE0DEAC7D6): 134 -> 135
# CRITICAL: In Silver Palace Shipping, FFortniteMainBranchObjectVersion::SkeletalHalfEdgeData is 135
# (not 134). If a UE 5.4.4 cooked SkeletalMesh keeps 134, FSkeletalMeshLODRenderData skips the 2-byte
# HalfEdge FStripDataFlags (05 01), causing Nanite::FResources to misalign by 2 bytes, read 0x05 as
# ResourceFlags (triggering NANITE_RESOURCE_FLAG_STREAMING_DATA_IN_DDC = 0x04 -> skipping the 4-byte
# StreamablePages index), and crash at AsyncLoading2.cpp with an exact 6-byte Serial size mismatch!
GUID_RENDERING_OBJECT_VERSION = struct.pack("<4I", 0x12F88B9F, 0x88754AFC, 0xA67CD90C, 0x383ABD29)
GUID_FORTNITE_MAIN_BRANCH_VERSION = struct.pack("<4I", 0x601D1886, 0xAC644F84, 0xAA16D3DE, 0x0DEAC7D6)

CUSTOM_VERSION_UPGRADE_UE54_TO_SP: Dict[bytes, Tuple[int, int]] = {
    GUID_RENDERING_OBJECT_VERSION: (48, 49),
    GUID_FORTNITE_MAIN_BRANCH_VERSION: (134, 135),
}

# Exact 62-byte empty UE 5.5 Nanite::FResources (verified DELTA=0 against real Silver Palace SKs):
#   FStripDataFlags (0x05, 0x00) + ResourceFlags(4) + empty FByteBulkData(4) +
#   6 empty TArrays(24) + 5 ints/uints(20) + 2 uint16s(4) + NumClusters(4) = 62 bytes.
NANITE_EMPTY_RESOURCES_62 = b"\x05\x00" + (b"\x00" * 60)


# ---------------------------------------------------------------------------
# Pure-Python BLAKE3-160 (UE5 FIoHash = first 20 bytes of BLAKE3, padded to 32)
# ---------------------------------------------------------------------------
_B3_IV = (
    0x6A09E667,
    0xBB67AE85,
    0x3C6EF372,
    0xA54FF53A,
    0x510E527F,
    0x9B05688C,
    0x1F83D9AB,
    0x5BE0CD19,
)
_B3_MSG_PERM = (2, 6, 3, 10, 7, 0, 4, 13, 1, 11, 12, 5, 9, 14, 15, 8)
_M32 = 0xFFFFFFFF
_B3_CHUNK_START = 1
_B3_CHUNK_END = 2
_B3_PARENT = 4
_B3_ROOT = 8


def _b3_compress(cv: List[int], block: bytes, counter: int, block_len: int, flags: int) -> List[int]:
    if len(block) < 64:
        block = block + (b"\x00" * (64 - len(block)))
    m = list(struct.unpack("<16I", block))
    s = [
        cv[0], cv[1], cv[2], cv[3], cv[4], cv[5], cv[6], cv[7],
        _B3_IV[0], _B3_IV[1], _B3_IV[2], _B3_IV[3],
        counter & _M32, (counter >> 32) & _M32, block_len, flags,
    ]
    for r in range(7):
        # Column step
        for a, b, c, d, mx, my in (
            (0, 4, 8, 12, m[0], m[1]),
            (1, 5, 9, 13, m[2], m[3]),
            (2, 6, 10, 14, m[4], m[5]),
            (3, 7, 11, 15, m[6], m[7]),
            (0, 5, 10, 15, m[8], m[9]),
            (1, 6, 11, 12, m[10], m[11]),
            (2, 7, 8, 13, m[12], m[13]),
            (3, 4, 9, 14, m[14], m[15]),
        ):
            sa = (s[a] + s[b] + mx) & _M32
            sd = s[d] ^ sa
            sd = ((sd >> 16) | (sd << 16)) & _M32
            sc = (s[c] + sd) & _M32
            sb = s[b] ^ sc
            sb = ((sb >> 12) | (sb << 20)) & _M32
            sa = (sa + sb + my) & _M32
            sd ^= sa
            sd = ((sd >> 8) | (sd << 24)) & _M32
            sc = (sc + sd) & _M32
            sb ^= sc
            sb = ((sb >> 7) | (sb << 25)) & _M32
            s[a], s[b], s[c], s[d] = sa, sb, sc, sd
        if r < 6:
            m = [m[i] for i in _B3_MSG_PERM]
    for i in range(8):
        s[i] ^= s[i + 8]
        s[i + 8] ^= cv[i]
    return s


def blake3_160(data: bytes) -> bytes:
    """Compute UE5 FIoHash (first 20 bytes of BLAKE3)."""
    mv = memoryview(data)
    n = len(mv)
    n_chunks = max(1, (n + 1023) // 1024)
    cv_stack: List[List[int]] = []

    def _chunk_output(chunk_mv: memoryview, idx: int) -> Tuple[List[int], bytes, int, int, int]:
        cv = list(_B3_IV)
        clen = len(chunk_mv)
        if clen == 0:
            return cv, b"", idx, 0, _B3_CHUNK_START | _B3_CHUNK_END
        pos = 0
        while pos + 64 < clen:
            fl = _B3_CHUNK_START if pos == 0 else 0
            cv = _b3_compress(cv, bytes(chunk_mv[pos : pos + 64]), idx, 64, fl)[:8]
            pos += 64
        fl = (_B3_CHUNK_START if pos == 0 else 0) | _B3_CHUNK_END
        return cv, bytes(chunk_mv[pos:]), idx, clen - pos, fl

    def _parent_out(lcv: List[int], rcv: List[int]) -> Tuple[List[int], bytes, int, int, int]:
        return list(_B3_IV), struct.pack("<8I8I", *lcv, *rcv), 0, 64, _B3_PARENT

    for ci in range(n_chunks):
        chunk_mv = mv[ci * 1024 : (ci + 1) * 1024]
        out = _chunk_output(chunk_mv, ci)
        if ci == n_chunks - 1:
            while cv_stack:
                cur_cv = _b3_compress(*out)[:8]
                out = _parent_out(cv_stack.pop(), cur_cv)
            cv, blk, ctr, blen, fl = out
            words = _b3_compress(cv, blk, ctr, blen, fl | _B3_ROOT)
            return struct.pack("<8I", *words[:8])[:20]

        cv = _b3_compress(*out)[:8]
        total = ci + 1
        while (total & 1) == 0:
            cv = _b3_compress(*_parent_out(cv_stack.pop(), cv))[:8]
            total >>= 1
        cv_stack.append(cv)

    raise AssertionError("Unreachable")


def io_chunk_hash_32(data: bytes) -> bytes:
    """Return 32-byte FIoChunkHash (20-byte BLAKE3-160 + 12 zero bytes)."""
    return blake3_160(data) + (b"\x00" * 12)


# ---------------------------------------------------------------------------
# ZenPackage Binary Patchers
# ---------------------------------------------------------------------------
@dataclass
class AdapterReport:
    utoc_path: str
    toc_version_before: int = 0
    toc_version_after: int = 0
    container_header_upgraded: bool = False
    container_id_before: int = 0
    container_id_after: int = 0
    skeletal_meshes_patched: int = 0
    skeletal_meshes_already_patched: int = 0
    materials_patched: int = 0
    script_imports_remapped: int = 0
    custom_versions_upgraded: int = 0
    total_chunks: int = 0
    notes: List[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Minimal pure-Python CityHash64 (UE5 FNameBatch hash version 0x00000000C1640000)
# ---------------------------------------------------------------------------
_M64 = 0xFFFFFFFFFFFFFFFF
_CH_K0 = 0xC3A5C85C97CB3127
_CH_K1 = 0xB492B66FBE98F273
_CH_K2 = 0x9AE16A3B2F90404F


def _ch_rotr64(v: int, s: int) -> int:
    return ((v >> s) | ((v << (64 - s)) & _M64)) & _M64


def _ch_shift_mix(v: int) -> int:
    return (v ^ (v >> 47)) & _M64


def _ch_bswap64(v: int) -> int:
    return struct.unpack("<Q", struct.pack(">Q", v & _M64))[0]


def _ch_hash_len_16(u: int, v: int, mul: int) -> int:
    a = ((u ^ v) * mul) & _M64
    a ^= a >> 47
    b = ((v ^ a) * mul) & _M64
    b ^= b >> 47
    return (b * mul) & _M64


def _ch_weak32(w: int, x: int, y: int, z: int, a: int, b: int) -> Tuple[int, int]:
    a = (a + w) & _M64
    b = _ch_rotr64((b + a + z) & _M64, 21)
    c = a
    a = (a + x + y) & _M64
    b = (b + _ch_rotr64(a, 44)) & _M64
    return (a + z) & _M64, (b + c) & _M64


def cityhash64(data: bytes) -> int:
    """Standard 64-bit CityHash matching UE5 FName::Serialize FNameBatch hashes."""
    n = len(data)
    if n <= 16:
        if n >= 8:
            mul = (_CH_K2 + n * 2) & _M64
            a = (struct.unpack_from("<Q", data, 0)[0] + _CH_K2) & _M64
            b = struct.unpack_from("<Q", data, n - 8)[0]
            c = (_ch_rotr64(b, 37) * mul + a) & _M64
            d = ((_ch_rotr64(a, 25) + b) * mul) & _M64
            return _ch_hash_len_16(c, d, mul)
        if n >= 4:
            mul = (_CH_K2 + n * 2) & _M64
            a = struct.unpack_from("<I", data, 0)[0]
            b = struct.unpack_from("<I", data, n - 4)[0]
            return _ch_hash_len_16((n + (a << 3)) & _M64, b, mul)
        if n > 0:
            a, b, c = data[0], data[n >> 1], data[n - 1]
            y = (a + (b << 8)) & 0xFFFFFFFF
            z = (n + (c << 2)) & 0xFFFFFFFF
            return (_ch_shift_mix(((y * _CH_K2) ^ (z * _CH_K0)) & _M64) * _CH_K2) & _M64
        return _CH_K2
    if n <= 32:
        mul = (_CH_K2 + n * 2) & _M64
        a = (struct.unpack_from("<Q", data, 0)[0] * _CH_K1) & _M64
        b = struct.unpack_from("<Q", data, 8)[0]
        c = (struct.unpack_from("<Q", data, n - 8)[0] * mul) & _M64
        d = (struct.unpack_from("<Q", data, n - 16)[0] * _CH_K2) & _M64
        return _ch_hash_len_16(
            (_ch_rotr64((a + b) & _M64, 43) + _ch_rotr64(c, 30) + d) & _M64,
            (a + _ch_rotr64((b + _CH_K2) & _M64, 18) + c) & _M64,
            mul,
        )
    if n <= 64:
        mul = (_CH_K2 + n * 2) & _M64
        a = (struct.unpack_from("<Q", data, 0)[0] * _CH_K2) & _M64
        b = struct.unpack_from("<Q", data, 8)[0]
        c = struct.unpack_from("<Q", data, n - 24)[0]
        d = struct.unpack_from("<Q", data, n - 32)[0]
        e = (struct.unpack_from("<Q", data, 16)[0] * _CH_K2) & _M64
        f = (struct.unpack_from("<Q", data, 24)[0] * 9) & _M64
        g = struct.unpack_from("<Q", data, n - 8)[0]
        h = (struct.unpack_from("<Q", data, n - 16)[0] * mul) & _M64
        u = (_ch_rotr64((a + g) & _M64, 43) + ((_ch_rotr64(b, 30) + c) * 9)) & _M64
        v = ((((a + g) & _M64) ^ d) + f + 1) & _M64
        w = (_ch_bswap64((u + v) * mul) + h) & _M64
        x = (_ch_rotr64((e + f) & _M64, 42) + c) & _M64
        y = ((_ch_bswap64((v + w) * mul) + g) * mul) & _M64
        z = (e + f + c) & _M64
        a = (_ch_bswap64((x + z) * mul + y) + b) & _M64
        b = (_ch_shift_mix(((z + a) * mul + d + h) & _M64) * mul) & _M64
        return (b + x) & _M64

    def _hl16(u: int, v: int) -> int:
        return _ch_hash_len_16(u, v, 0x9DDFEA08EB382D69)

    f64 = lambda o: struct.unpack_from("<Q", data, o)[0]
    x = f64(n - 40)
    y = (f64(n - 16) + f64(n - 56)) & _M64
    z = _hl16((f64(n - 48) + n) & _M64, f64(n - 24))
    v = _ch_weak32(f64(n - 64), f64(n - 56), f64(n - 48), f64(n - 40), n, z)
    w = _ch_weak32(f64(n - 32), f64(n - 24), f64(n - 16), f64(n - 8), (y + _CH_K1) & _M64, x)
    x = (x * _CH_K1 + f64(0)) & _M64
    rem = (n - 1) & ~63
    off = 0
    while True:
        x = (_ch_rotr64((x + y + v[0] + f64(off + 8)) & _M64, 37) * _CH_K1) & _M64
        y = (_ch_rotr64((y + v[1] + f64(off + 48)) & _M64, 42) * _CH_K1) & _M64
        x ^= w[1]
        y = (y + v[0] + f64(off + 40)) & _M64
        z = (_ch_rotr64((z + w[0]) & _M64, 33) * _CH_K1) & _M64
        v = _ch_weak32(f64(off), f64(off + 8), f64(off + 16), f64(off + 24), (v[1] * _CH_K1) & _M64, (x + w[0]) & _M64)
        w = _ch_weak32(f64(off + 32), f64(off + 40), f64(off + 48), f64(off + 56), (z + w[1]) & _M64, (y + f64(off + 16)) & _M64)
        z, x = x, z
        off += 64
        rem -= 64
        if rem == 0:
            break
    return _hl16((_hl16(v[0], w[0]) + _ch_shift_mix(y) * _CH_K1 + z) & _M64, (_hl16(v[1], w[1]) + x) & _M64)


NAME_HASH_VER_CITY64 = 0x00000000C1640000


def patch_mi_base_property_overrides(data: bytes) -> Tuple[bytes, bool]:
    """Inject Silver Palace custom FMaterialInstanceBasePropertyOverrides flags into cooked Character MIs.

    Vanilla UE 5.4 cooks MaterialInstanceConstants inheriting from a Chunk 0 dummy MIT_* with only
    `OpacityMaskClipValue`, leaving Silver Palace's custom renderer fields at 0/False (`bCastOutline=False`,
    `bCastSolidShadow=False`, `BlendMode=BLEND_Opaque`, `ShadingModel=MSM_DefaultLit`, `LocalLightToonType=0`,
    `UsageFlags=0`), which strips anime outlines, breaks NPR lighting/shadows, and degrades edge AA.

    This appends the required FName entries (preserving all existing NameMap indices 0..N-1) and writes
    the exact Silver Palace tagged FPropertyTag fields matching native MIT_Skin / MIT_CharacterPBR MIs.
    """
    if len(data) < 52:
        return data, False

    (
        has_ver,
        hdr_sz,
        _name_map,
        _pkg_flags,
        cooked_hdr_sz,
        imp_pub_off,
        imp_map_off,
        exp_map_off,
        exp_bnd_off,
        dep_hdr_off,
        dep_ent_off,
        imp_pkg_off,
    ) = struct.unpack_from("<IIQIIIIIIIII", data, 0)

    if not has_ver or not (0 < imp_pub_off <= imp_map_off <= exp_map_off <= exp_bnd_off <= hdr_sz <= len(data)):
        return data, False
    if (exp_bnd_off - exp_map_off) % 72 != 0:
        return data, False

    # Locate NameMap right after FZenPackageVersioningInfo
    if 52 + 20 > imp_pub_off:
        return data, False
    _zv, _ue4v, _ue5v, _licv, ncv = struct.unpack_from("<IiiiI", data, 52)
    nm_pos = 52 + 20 + ncv * 20
    if nm_pos + 16 > imp_pub_off:
        return data, False

    num_names = struct.unpack_from("<I", data, nm_pos)[0]
    if num_names == 0:
        return data, False
    num_str_bytes = struct.unpack_from("<I", data, nm_pos + 4)[0]
    hash_ver = struct.unpack_from("<Q", data, nm_pos + 8)[0]
    if hash_ver != NAME_HASH_VER_CITY64:
        return data, False

    hashes_pos = nm_pos + 16
    hdrs_pos = hashes_pos + num_names * 8
    strs_pos = hdrs_pos + num_names * 2
    nm_end = strs_pos + num_str_bytes
    if nm_end > imp_pub_off:
        return data, False

    names: List[str] = []
    name_to_idx: Dict[str, int] = {}
    cur = strs_pos
    for ni in range(num_names):
        b0 = data[hdrs_pos + ni * 2]
        b1 = data[hdrs_pos + ni * 2 + 1]
        is_utf16 = (b0 & 0x80) != 0
        slen = ((b0 & 0x7F) << 8) | b1
        if is_utf16:
            s_text = data[cur : cur + slen * 2].decode("utf-16le", errors="replace")
            cur += slen * 2
        else:
            s_text = data[cur : cur + slen].decode("latin1")
            cur += slen
        names.append(s_text)
        name_to_idx[s_text] = ni

    # Identify Silver Palace Character MaterialInstanceConstant referencing an MIT_* master instance
    # (Parent package paths live in ImportedPackageNames at data[imp_pkg_off:hdr_sz] as well as NameMap!)
    required_existing = ("BasePropertyOverrides", "MaterialInstanceBasePropertyOverrides", "StructProperty", "None", "/Script/Engine")
    if not all(k in name_to_idx for k in required_existing):
        return data, False
    imp_pkg_blob = data[imp_pkg_off:hdr_sz].decode("latin1", errors="ignore") if imp_pkg_off < hdr_sz else ""
    mit_names = [s for s in names if s.startswith("MIT_") or "/MainMaterialInstance/Character/" in s or "/CharRes/" in s]
    if "MIT_" in imp_pkg_blob or "/MainMaterialInstance/Character/" in imp_pkg_blob or "/CharRes/" in imp_pkg_blob:
        mit_names.append(imp_pkg_blob)
    if not mit_names:
        return data, False
    # Idempotency: skip if Silver Palace outline & usage flags are already present
    if "bCastOutline" in name_to_idx and "UsageFlags" in name_to_idx:
        return data, False

    bpo_prefix = struct.pack(
        "<QQIQIQI",
        name_to_idx["BasePropertyOverrides"],
        name_to_idx["StructProperty"],
        1,
        name_to_idx["MaterialInstanceBasePropertyOverrides"],
        1,
        name_to_idx["/Script/Engine"],
        0,
    )
    none_bytes = struct.pack("<Q", name_to_idx["None"])

    # Locate the export containing BasePropertyOverrides
    n_exp = (exp_bnd_off - exp_map_off) // 72
    found_exp = None
    for ei in range(n_exp):
        eoff = exp_map_off + ei * 72
        cooked_off, cooked_sz = struct.unpack_from("<QQ", data, eoff)
        exp_start = hdr_sz + cooked_off
        exp_end = exp_start + cooked_sz
        if exp_end > len(data):
            continue
        hit = data.find(bpo_prefix, exp_start, exp_end)
        if hit >= 0 and hit + len(bpo_prefix) + 5 <= exp_end:
            old_bpo_sz, bpo_flags = struct.unpack_from("<IB", data, hit + len(bpo_prefix))
            payload_start = hit + len(bpo_prefix) + 5
            payload_end = payload_start + old_bpo_sz
            if bpo_flags == 0 and payload_end <= exp_end and data[payload_end - 8 : payload_end] == none_bytes:
                found_exp = (ei, cooked_off, cooked_sz, hit - hdr_sz, old_bpo_sz)
                break
    if found_exp is None:
        return data, False

    target_ei, target_cooked_off, target_cooked_sz, rel_bpo_off, old_bpo_sz = found_exp
    old_payload = data[hdr_sz + rel_bpo_off + len(bpo_prefix) + 5 : hdr_sz + rel_bpo_off + len(bpo_prefix) + 5 + old_bpo_sz]

    # Preserve existing OpacityMaskClipValue float if present
    clip_val_bytes = struct.pack("<f", 0.3333)
    if "OpacityMaskClipValue" in name_to_idx and "FloatProperty" in name_to_idx:
        clip_tag = struct.pack("<QQIIB", name_to_idx["OpacityMaskClipValue"], name_to_idx["FloatProperty"], 0, 4, 0)
        cpos = old_payload.find(clip_tag)
        if cpos >= 0 and cpos + len(clip_tag) + 4 <= len(old_payload):
            clip_val_bytes = old_payload[cpos + len(clip_tag) : cpos + len(clip_tag) + 4]

    mit_joined = " ".join(mit_names)
    is_pbr_morph = ("MIT_CharacterPBR_Morph" in mit_joined) or ("MIT_BossPBR_Morph" in mit_joined) or ("_PBR_Morph" in mit_joined)
    is_face = (("MIT_Face" in mit_joined) or ("_Face" in mit_joined)) and not is_pbr_morph
    is_skin = (("MIT_Skin" in mit_joined) or ("_Skin" in mit_joined)) and not is_face and not is_pbr_morph
    cast_outline = "OffOutline" not in mit_joined
    blend_mode_val = "BLEND_Translucent" if "Translucent" in mit_joined else "BLEND_Masked"
    is_two_sided = "TwoSide" in mit_joined
    toon_type_val = "SP_ToonType_NPR2" if is_face else ("SP_ToonType_NPR1" if is_skin else "")
    # MIT_CharacterPBR_Morph uses UsageFlags=0x01400021 (20971553), MIT_Face uses 0x01000021 (16777249), MIT_Skin uses 0x01000001 (16777217)
    usage_flags_val = 0x01400021 if is_pbr_morph else (0x01000021 if is_face else 0x01000001)

    needed_names = [
        "BoolProperty",
        "ByteProperty",
        "FloatProperty",
        "UInt32Property",
        "bOverride_UsageFlags" if is_pbr_morph else "bOverride_ConditionalMask",
        "bCastOutline",
        "bCastSolidShadow",
        "bConditionalMask",
        "BlendMode",
        "EBlendMode",
        blend_mode_val,
        "ShadingModel",
        "EMaterialShadingModel",
        "MSM_LimitedLit",
        "OpacityMaskClipValue",
        "UsageFlags",
    ]
    if toon_type_val:
        needed_names.extend(["LocalLightToonType", "ESPLocalLightToonType", toon_type_val])
    if is_two_sided:
        needed_names.extend(["bOverride_TwoSided", "TwoSided"])

    added_names: List[str] = []
    for s in needed_names:
        if s not in name_to_idx:
            name_to_idx[s] = num_names + len(added_names)
            added_names.append(s)

    # Rebuild NameMap section cleanly with appended ASCII entries
    new_hashes = bytearray(data[hashes_pos:hdrs_pos])
    new_hdrs = bytearray(data[hdrs_pos:strs_pos])
    new_strs = bytearray(data[strs_pos:nm_end])
    for s in added_names:
        raw_s = s.encode("latin1")
        new_hashes.extend(struct.pack("<Q", cityhash64(s.lower().encode("latin1"))))
        new_hdrs.extend(struct.pack(">H", len(raw_s)))
        new_strs.extend(raw_s)

    new_num_names = num_names + len(added_names)
    new_nm_bytes = struct.pack("<IIQ", new_num_names, len(new_strs), NAME_HASH_VER_CITY64) + bytes(new_hashes) + bytes(new_hdrs) + bytes(new_strs)
    delta_hdr = len(new_nm_bytes) - (nm_end - nm_pos)

    buf = bytearray(data)
    if delta_hdr != 0:
        buf[nm_pos:nm_end] = new_nm_bytes
        hdr_sz += delta_hdr
        cooked_hdr_sz += delta_hdr
        imp_pub_off += delta_hdr
        imp_map_off += delta_hdr
        exp_map_off += delta_hdr
        exp_bnd_off += delta_hdr
        dep_hdr_off += delta_hdr
        dep_ent_off += delta_hdr
        imp_pkg_off += delta_hdr
        struct.pack_into("<I", buf, 4, hdr_sz)
        struct.pack_into("<I", buf, 20, cooked_hdr_sz)
        struct.pack_into("<IIIIIII", buf, 24, imp_pub_off, imp_map_off, exp_map_off, exp_bnd_off, dep_hdr_off, dep_ent_off, imp_pkg_off)

    # Build exact UE 5.4 / Silver Palace FPropertyTag payload for BasePropertyOverrides
    idx_bool = name_to_idx["BoolProperty"]
    idx_byte = name_to_idx["ByteProperty"]
    idx_float = name_to_idx["FloatProperty"]
    idx_u32 = name_to_idx["UInt32Property"]
    idx_engine = name_to_idx["/Script/Engine"]

    def _tag_bool(prop_name: str, val: bool) -> bytes:
        return struct.pack("<QQIIB", name_to_idx[prop_name], idx_bool, 0, 0, 0x10 if val else 0x00)

    def _tag_enum_byte(prop_name: str, enum_name: str, enum_val: str) -> bytes:
        return struct.pack(
            "<QQIQIQIIBQ",
            name_to_idx[prop_name],
            idx_byte,
            1,
            name_to_idx[enum_name],
            1,
            idx_engine,
            0,
            8,
            0,
            name_to_idx[enum_val],
        )

    new_inner = bytearray()
    if is_two_sided:
        new_inner.extend(_tag_bool("bOverride_TwoSided", True))
    if is_pbr_morph:
        # Exact match to native MIT_CharacterPBR_Morph: bOverride_UsageFlags = 32 (UInt32Property), no bOverride_ConditionalMask
        new_inner.extend(struct.pack("<QQIIBI", name_to_idx["bOverride_UsageFlags"], idx_u32, 0, 4, 0, 32))
    else:
        new_inner.extend(_tag_bool("bOverride_ConditionalMask", True))
    if is_two_sided:
        new_inner.extend(_tag_bool("TwoSided", True))
    if cast_outline:
        new_inner.extend(_tag_bool("bCastOutline", True))
    new_inner.extend(_tag_bool("bCastSolidShadow", True))
    new_inner.extend(_tag_bool("bConditionalMask", True))
    if toon_type_val:
        new_inner.extend(_tag_enum_byte("LocalLightToonType", "ESPLocalLightToonType", toon_type_val))
    new_inner.extend(_tag_enum_byte("BlendMode", "EBlendMode", blend_mode_val))
    new_inner.extend(_tag_enum_byte("ShadingModel", "EMaterialShadingModel", "MSM_LimitedLit"))
    new_inner.extend(struct.pack("<QQIIB", name_to_idx["OpacityMaskClipValue"], idx_float, 0, 4, 0) + clip_val_bytes)
    new_inner.extend(struct.pack("<QQIIBI", name_to_idx["UsageFlags"], idx_u32, 0, 4, 0, usage_flags_val))
    new_inner.extend(none_bytes)

    # Splice updated BasePropertyOverrides payload into export data
    bpo_size_pos = hdr_sz + rel_bpo_off + len(bpo_prefix)
    payload_start = bpo_size_pos + 5
    payload_end = payload_start + old_bpo_sz
    delta_body = len(new_inner) - old_bpo_sz
    struct.pack_into("<I", buf, bpo_size_pos, len(new_inner))
    buf[payload_start:payload_end] = new_inner

    # Update ExportMap[target_ei].CookedSerialSize and shift any subsequent exports
    for j in range(n_exp):
        joff = exp_map_off + j * 72
        j_cooked_off, j_cooked_sz = struct.unpack_from("<QQ", buf, joff)
        if j == target_ei:
            struct.pack_into("<Q", buf, joff + 8, j_cooked_sz + delta_body)
        elif j_cooked_off >= target_cooked_off + target_cooked_sz:
            struct.pack_into("<Q", buf, joff, j_cooked_off + delta_body)

    return bytes(buf), True


def hash_chunk_id_with_seed(seed: int, chunk_id_12: bytes) -> int:
    """Exact UE5 FIoStoreTocResource::HashChunkIdWithSeed (FNV-1a over 12-byte FIoChunkId)."""
    h = (seed & _M64) if seed else 0xCBF29CE484222325
    for b in chunk_id_12:
        h = ((h * 0x00000100000001B3) & _M64) ^ b
    return h


def _first_n_primes(n: int = 1000) -> Tuple[int, ...]:
    """Return the first `n` prime numbers (matches UE5 IoStore.cpp GeneratePerfectHashes Primes[1000])."""
    primes: List[int] = []
    cand = 2
    while len(primes) < n:
        is_p = True
        d = 2
        while d * d <= cand:
            if cand % d == 0:
                is_p = False
                break
            d += 1
        if is_p:
            primes.append(cand)
        cand += 1
    return tuple(primes)


_UE5_PRIMES = _first_n_primes(1000)


def _remap_directory_index_userdata(dir_index_raw: bytes, old_to_new: List[int]) -> bytes:
    """Update FIoFileIndexEntry.UserData (chunk index) inside a serialized FIoDirectoryIndexResource."""
    if not dir_index_raw:
        return dir_index_raw
    buf = bytearray(dir_index_raw)
    pos = 0
    # 1. FString MountPoint
    mp_len = struct.unpack_from("<i", buf, pos)[0]
    pos += 4
    if mp_len < 0:
        pos += (-mp_len) * 2
    else:
        pos += mp_len
    # 2. TArray<FIoDirectoryIndexEntry> (16 bytes each)
    n_dirs = struct.unpack_from("<I", buf, pos)[0]
    pos += 4 + n_dirs * 16
    # 3. TArray<FIoFileIndexEntry> (12 bytes each: Name, NextFileEntry, UserData)
    n_files = struct.unpack_from("<I", buf, pos)[0]
    pos += 4
    for fi in range(n_files):
        ud_off = pos + fi * 12 + 8
        old_ci = struct.unpack_from("<I", buf, ud_off)[0]
        if old_ci >= len(old_to_new):
            raise ValueError(f"DirectoryIndex file[{fi}] UserData={old_ci} out of range ({len(old_to_new)})")
        struct.pack_into("<I", buf, ud_off, old_to_new[old_ci])
    return bytes(buf)


def rebuild_perfect_hash_zero_overflow(
    chunk_ids: List[bytes],
    offset_lengths: List[bytes],
    chunk_metas: List[bytes],
    dir_index_raw: bytes,
) -> Tuple[bytes, bytes, bytes, bytes, bytes, bytes, int]:
    """Rebuild UE5 FIoStoreTocResource PerfectHashSeeds with ZERO overflow chunks (ov_cnt == 0).

    Uses UE5's exact `GeneratePerfectHashes` algorithm (IoStore.cpp:974-1206), trying increasing
    `SeedCount` values until every single chunk (including ContainerHeader) resolves directly via
    `TocChunkPerfectHashSeeds` with `TocChunksWithoutPerfectHashCount == 0`.
    Remaps `DirectoryIndex` file `UserData` indices to match the new chunk permutation and
    self-verifies every chunk via `_verify_perfect_hash_lookup`.
    """
    n = len(chunk_ids)
    if n == 0:
        return b"", b"", b"", b"", b"", dir_index_raw, 0

    # Try UE5 default round(n/2) first, then every seed_cnt up to n (matching real game utoc ratios <= 1.0),
    # and only step above n if strictly needed for adversarial hashes.
    base_seeds = max(1, (n + 1) // 2)
    cand_seed_counts: List[int] = [base_seeds]
    for sc in range(base_seeds + 1, n + 1):
        if sc not in cand_seed_counts:
            cand_seed_counts.append(sc)
    for sc in (max(1, n // 2), n + 1, n * 2, n * 4):
        if sc >= 1 and sc not in cand_seed_counts:
            cand_seed_counts.append(sc)

    for seed_cnt in cand_seed_counts:
        buckets: List[List[int]] = [[] for _ in range(seed_cnt)]
        for ci in range(n):
            bkt = hash_chunk_id_with_seed(0, chunk_ids[ci]) % seed_cnt
            buckets[bkt].append(ci)

        # Sort buckets descending by size (exact UE5 Algo::Sort)
        sorted_buckets = sorted(buckets, key=len, reverse=True)
        free_slots = [True] * n
        out_cids: List[bytes] = [b""] * n
        out_ols: List[bytes] = [b""] * n
        out_metas: List[bytes] = [b""] * n
        old_to_new = [-1] * n
        out_seeds = [0] * seed_cnt
        failed = False

        # Multi-item buckets first
        for bucket in sorted_buckets:
            if len(bucket) <= 1:
                break
            bkt_idx = hash_chunk_id_with_seed(0, chunk_ids[bucket[0]]) % seed_cnt
            found_seed = 0
            found_slots: List[int] = []
            for prime in _UE5_PRIMES:
                used = set()
                slots: List[int] = []
                ok = True
                for ci in bucket:
                    sl = hash_chunk_id_with_seed(prime, chunk_ids[ci]) % n
                    if not free_slots[sl] or sl in used:
                        ok = False
                        break
                    used.add(sl)
                    slots.append(sl)
                if ok:
                    found_seed = prime
                    found_slots = slots
                    break
            if found_seed == 0:
                failed = True
                break
            out_seeds[bkt_idx] = found_seed
            for ci, sl in zip(bucket, found_slots):
                free_slots[sl] = False
                out_cids[sl] = chunk_ids[ci]
                out_ols[sl] = offset_lengths[ci]
                out_metas[sl] = chunk_metas[ci]
                old_to_new[ci] = sl

        if failed:
            continue

        # Single-item buckets get remaining free slots with negative seed (-slot - 1)
        free_iter = (sl for sl in range(n) if free_slots[sl])
        for bucket in sorted_buckets:
            if len(bucket) == 1:
                ci = bucket[0]
                sl = next(free_iter)
                free_slots[sl] = False
                bkt_idx = hash_chunk_id_with_seed(0, chunk_ids[ci]) % seed_cnt
                out_seeds[bkt_idx] = -sl - 1
                out_cids[sl] = chunk_ids[ci]
                out_ols[sl] = offset_lengths[ci]
                out_metas[sl] = chunk_metas[ci]
                old_to_new[ci] = sl

        assert all(x >= 0 for x in old_to_new), "Unassigned chunk during PerfectHash rebuild"
        cids_bytes = b"".join(out_cids)
        ols_bytes = b"".join(out_ols)
        metas_bytes = b"".join(out_metas)
        seeds_bytes = struct.pack(f"<{seed_cnt}i", *out_seeds)
        new_dir_index = _remap_directory_index_userdata(dir_index_raw, old_to_new)

        # Self-verify every single chunk with exact UE5 FindChunkInternal logic (ov = ())!
        _verify_perfect_hash_lookup(cids_bytes, n, tuple(out_seeds), ())
        return cids_bytes, ols_bytes, metas_bytes, seeds_bytes, b"", new_dir_index, seed_cnt

    raise RuntimeError(f"Failed to build zero-overflow PerfectHash for {n} chunks")


def _derive_unique_container_id(
    mod_stem: str,
    old_cid: int,
    cont_hdr_idx: int,
    old_cid_12: bytes,
    ent_cnt: int,
    seeds: Tuple[int, ...],
) -> int:
    """Derive a deterministic unique FIoContainerId for `mod_stem`."""
    stem_l = mod_stem.lower()
    for salt in range(100000):
        key = stem_l if salt == 0 else f"{stem_l}#{salt}"
        cand = cityhash64(key.encode("utf-16-le"))
        if cand in (0, old_cid, PAKCHUNK99_CONTAINER_ID):
            continue
        return cand
    raise RuntimeError(f"Failed to derive unique ContainerId for '{mod_stem}'")


def _verify_perfect_hash_lookup(
    chunk_ids_raw: bytes,
    ent_cnt: int,
    seeds: Tuple[int, ...],
    ovs: Tuple[int, ...],
) -> None:
    """Verify every chunk resolves to its exact slot under UE5 FFileIoStoreReader::FindChunkInternal."""
    ph_cnt = len(seeds)
    if ph_cnt == 0:
        return
    ov_map = {chunk_ids_raw[idx * 12 : (idx + 1) * 12]: idx for idx in ovs}
    for ci in range(ent_cnt):
        cid_12 = chunk_ids_raw[ci * 12 : (ci + 1) * 12]
        seed_idx = hash_chunk_id_with_seed(0, cid_12) % ph_cnt
        seed = seeds[seed_idx]
        if seed == 0:
            raise RuntimeError(f"PerfectHash verification failed: chunk[{ci}] hit seed=0")
        if seed < 0:
            seed_as_idx = -seed - 1
            if seed_as_idx < ent_cnt:
                slot = seed_as_idx
            else:
                slot = ov_map.get(cid_12, -1)
        else:
            slot = hash_chunk_id_with_seed(seed, cid_12) % ent_cnt
        if slot != ci:
            raise RuntimeError(f"PerfectHash verification failed: chunk[{ci}] resolved to slot={slot}")


def _container_header_v3_end_offset(data: bytes) -> int:
    """Return byte offset immediately after the standard UE 5.4 v3 `PackageRedirects` field,
    or -1 if `data` cannot be parsed cleanly as a standard FIoContainerHeader."""
    if len(data) < 24:
        return -1
    pos = 16
    pcnt = struct.unpack_from("<I", data, pos)[0]
    pos += 4 + pcnt * 8
    if pos + 4 > len(data):
        return -1
    se_len = struct.unpack_from("<I", data, pos)[0]
    pos += 4 + se_len
    if pos + 20 > len(data):
        return -1
    # OptionalSegmentPackageIds (TArray<FPackageId>)
    opt_p = struct.unpack_from("<I", data, pos)[0]
    pos += 4 + opt_p * 8
    if pos + 4 > len(data):
        return -1
    # OptionalSegmentStoreEntries (TArray<uint8>)
    opt_se = struct.unpack_from("<I", data, pos)[0]
    pos += 4 + opt_se
    if pos + 4 > len(data):
        return -1
    # RedirectsNameMap (LoadNameBatch): count == 0 is 4 bytes; skip non-empty conservatively
    rnm_cnt = struct.unpack_from("<I", data, pos)[0]
    if rnm_cnt != 0:
        return -1
    pos += 4
    if pos + 4 > len(data):
        return -1
    # LocalizedPackages (TArray<FIoContainerHeaderLocalizedPackage>, 16 B each)
    loc_cnt = struct.unpack_from("<I", data, pos)[0]
    pos += 4 + loc_cnt * 16
    if pos + 4 > len(data):
        return -1
    # PackageRedirects (TArray<FIoContainerHeaderPackageRedirect>, 24 B each)
    red_cnt = struct.unpack_from("<I", data, pos)[0]
    pos += 4 + red_cnt * 24
    if pos > len(data):
        return -1
    return pos


def patch_container_header_chunk(data: bytes, new_container_id: int = 0) -> Tuple[bytes, bool, bool]:
    """Upgrade FIoContainerHeader v3 (NoExportInfo) -> Silver Palace v4 (12-byte tail:
    ScopeChunkId + DeletedPackageIds + SoftPackageReferences) and optionally rewrite
    FIoContainerHeader.ContainerId (offset 8).

    Also self-heals legacy v4 chunks that only appended 4 zero bytes (24-byte total tail)
    by extending them to the full 12-byte Silver Palace v4 suffix (32-byte total tail),
    eliminating the 16-byte IoBuffer alignment lottery where 0-mod-16 headers triggered
    `Ar.IsError()` in `FFileIoStoreReader::ReadContainerHeader()`.
    """
    if len(data) < 16:
        return data, False, False
    sig, ver, cur_cid = struct.unpack_from("<IIQ", data, 0)
    if sig != CONTAINER_HEADER_SIG:
        return data, False, False
    buf = bytearray(data)
    upgraded = False
    cid_changed = False
    if ver == CONT_HDR_VER_NO_EXPORT_INFO:
        struct.pack_into("<I", buf, 4, CONT_HDR_VER_SOFT_PACKAGE_REFS)
        # Silver Palace v4 suffix (12 zero bytes):
        #   int32 ScopeChunkId = 0
        #   TArray<FPackageId> DeletedPackageIds (count = 0)
        #   TArray<...> SoftPackageReferences (count = 0)
        buf.extend(b"\x00" * 12)
        upgraded = True
    elif ver == CONT_HDR_VER_SOFT_PACKAGE_REFS:
        v3_end = _container_header_v3_end_offset(data)
        if v3_end >= 0:
            extra_len = len(data) - v3_end
            if extra_len < 12 and data[v3_end:] == (b"\x00" * extra_len):
                buf.extend(b"\x00" * (12 - extra_len))
                upgraded = True
    if new_container_id and cur_cid != new_container_id:
        struct.pack_into("<Q", buf, 8, new_container_id)
        cid_changed = True
    if not upgraded and not cid_changed:
        return data, False, False
    return bytes(buf), upgraded, cid_changed


def _locate_bulk_data_map(buf: bytearray, has_ver: int, imp_pub_off: int) -> Tuple[int, int]:
    """Walk FZenPackageHeader to locate (bulk_size_pos, bulk_size_bytes) immediately before imp_pub_off.

    Returns (-1, 0) if the header does not match standard UE 5.4 ZenPackage layout.
    """
    pos = 52
    if has_ver:
        if pos + 20 > imp_pub_off:
            return -1, 0
        _zv, _ue4v, _ue5v, _licv, ncv = struct.unpack_from("<IiiiI", buf, pos)
        pos += 20 + ncv * 20
    if pos + 4 > imp_pub_off:
        return -1, 0
    num_names = struct.unpack_from("<I", buf, pos)[0]
    pos += 4
    if num_names > 0:
        if pos + 12 > imp_pub_off:
            return -1, 0
        num_str_bytes = struct.unpack_from("<I", buf, pos)[0]
        pos += 4 + 8 + num_names * 8 + num_names * 2 + num_str_bytes
    if pos + 8 > imp_pub_off:
        return -1, 0
    pad_len = struct.unpack_from("<Q", buf, pos)[0]
    pos += 8 + pad_len
    if pos + 8 > imp_pub_off:
        return -1, 0
    bulk_sz = struct.unpack_from("<q", buf, pos)[0]
    if bulk_sz < 0 or bulk_sz % 32 != 0 or pos + 8 + bulk_sz != imp_pub_off:
        return -1, 0
    return pos, bulk_sz


def patch_zen_package_chunk(
    data: bytes,
    remap_script_imports: Dict[int, int] = SCRIPT_IMPORT_REMAP_UE54_TO_SP,
    inject_skeletal_nanite: bool = True,
    upgrade_custom_versions: Dict[bytes, Tuple[int, int]] = CUSTOM_VERSION_UPGRADE_UE54_TO_SP,
) -> Tuple[bytes, int, int, int, int]:
    """Patch a single ZenPackage (.uasset ExportBundleData chunk) for Silver Palace.

    Returns:
        (patched_bytes, skel_patched_count, skel_already_count, script_remaps_count, custom_ver_upgrades_count)
    """
    if len(data) < 52:
        return data, 0, 0, 0, 0

    (
        has_ver,
        hdr_sz,
        _name_map,
        _pkg_flags,
        cooked_hdr_sz,
        imp_pub_off,
        imp_map_off,
        exp_map_off,
        exp_bnd_off,
        dep_hdr_off,
        dep_ent_off,
        imp_pkg_off,
    ) = struct.unpack_from("<IIQIIIIIIIII", data, 0)

    # Sanity-check ZenPackage header offsets
    if not (0 < imp_pub_off <= imp_map_off <= exp_map_off <= exp_bnd_off <= hdr_sz <= len(data)):
        return data, 0, 0, 0, 0
    if (exp_map_off - imp_map_off) % 8 != 0 or (exp_bnd_off - exp_map_off) % 72 != 0:
        return data, 0, 0, 0, 0

    buf = bytearray(data)
    script_remaps = 0
    skel_patched = 0
    skel_already = 0
    cv_upgrades = 0

    # 0. Upgrade FZenPackageVersioningInfo CustomVersions (e.g. Rendering 48->49, FortniteMain 134->135)
    if has_ver and upgrade_custom_versions and 52 + 20 <= imp_pub_off:
        _zv, _ue4v, _ue5v, _licv, ncv = struct.unpack_from("<IiiiI", buf, 52)
        if 72 + ncv * 20 <= imp_pub_off:
            for ci in range(ncv):
                off = 72 + ci * 20
                guid_bytes = bytes(buf[off : off + 16])
                pair = upgrade_custom_versions.get(guid_bytes)
                if pair is not None:
                    old_v, new_v = pair
                    cur_v = struct.unpack_from("<i", buf, off + 16)[0]
                    if cur_v == old_v:
                        struct.pack_into("<i", buf, off + 16, new_v)
                        cv_upgrades += 1

    # 1. Remap ScriptImport FPackageObjectIndex entries in ImportMap
    if remap_script_imports:
        n_imp = (exp_map_off - imp_map_off) // 8
        for i in range(n_imp):
            off = imp_map_off + i * 8
            val = struct.unpack_from("<Q", buf, off)[0]
            new_val = remap_script_imports.get(val)
            if new_val is not None:
                struct.pack_into("<Q", buf, off, new_val)
                script_remaps += 1

    # 2. Scan ExportMap (remap ScriptImports + locate USkeletalMesh exports)
    n_exp = (exp_bnd_off - exp_map_off) // 72
    skel_exports: List[Tuple[int, int, int]] = []  # (exp_idx, cooked_off, cooked_sz)

    for i in range(n_exp):
        eoff = exp_map_off + i * 72
        cooked_off, cooked_sz, _obj_name, outer_idx, cls_idx, super_idx, tmpl_idx = struct.unpack_from(
            "<QQQQQQQ", buf, eoff
        )
        if remap_script_imports:
            for field_rel, val in ((24, outer_idx), (32, cls_idx), (40, super_idx), (48, tmpl_idx)):
                new_val = remap_script_imports.get(val)
                if new_val is not None:
                    struct.pack_into("<Q", buf, eoff + field_rel, new_val)
                    script_remaps += 1
                    if field_rel == 32:
                        cls_idx = new_val

        if inject_skeletal_nanite and cls_idx == USKELETALMESH_CLASS_ID:
            skel_exports.append((i, cooked_off, cooked_sz))

    # 3. Inject 62-byte empty FNaniteResources + 32-byte empty BulkDataMap entry into USkeletalMesh exports.
    # Process in descending cooked_off order so earlier insertions never shift later offsets.
    skel_exports.sort(key=lambda t: t[1], reverse=True)
    for exp_idx, cooked_off, cooked_sz in skel_exports:
        exp_start = hdr_sz + cooked_off
        exp_end = exp_start + cooked_sz
        if cooked_sz < 16 or exp_end > len(buf):
            continue

        bulk_sz_pos, bulk_sz = _locate_bulk_data_map(buf, has_ver, imp_pub_off)
        if bulk_sz_pos < 0:
            raise ValueError(
                f"Cannot locate BulkDataMap in ZenPackage header (has_ver={has_ver}, imp_pub_off={imp_pub_off})"
            )

        # Idempotency check: already has 62-byte FNaniteResources AND non-empty BulkDataMap?
        if (
            cooked_sz >= 68
            and buf[exp_end - 68 : exp_end - 62] == b"\x05\x00\x00\x00\x00\x00"
            and buf[exp_end - 58 : exp_end - 6] == (b"\x00" * 52)
            and bulk_sz > 0
        ):
            skel_already += 1
            continue

        # Verify expected UE 5.4 USkeletalMesh tail:
        #   [numInlinedLODs (1..16)] [numNonOptionalLODs (0..numInlined)] [dummyObjs.Num() == 0 (4 bytes)]
        dummy_cnt = struct.unpack_from("<I", buf, exp_end - 4)[0]
        num_inlined = buf[exp_end - 6]
        num_non_opt = buf[exp_end - 5]
        if dummy_cnt != 0 or not (1 <= num_inlined <= 16) or not (0 <= num_non_opt <= num_inlined):
            raise ValueError(
                f"Unexpected USkeletalMesh export tail (exp[{exp_idx}], sz={cooked_sz}): "
                f"last16={bytes(buf[exp_end - 16 : exp_end]).hex()}"
            )

        # 3a. Append one 32-byte empty FBulkDataMapEntry right before ImportedPublicExportHashesOffset
        #     so Nanite::FResources::StreamablePages resolves as a 4-byte DataResourceIndex!
        #     In real Silver Palace SKs & working mods, SerialOffset = new_cooked_sz - 58
        #     (exact position immediately after StreamablePages inside the export).
        bulk_entry_idx = bulk_sz // 32
        streamable_cooked_off = (cooked_sz + 62) - 58
        empty_bulk_entry = struct.pack("<QQQII", streamable_cooked_off, 0xFFFFFFFFFFFFFFFF, 0, 0, 0)
        struct.pack_into("<q", buf, bulk_sz_pos, bulk_sz + 32)
        buf[imp_pub_off:imp_pub_off] = empty_bulk_entry

        # Shift all post-BulkDataMap offsets in FZenPackageSummary by +32
        hdr_sz += 32
        cooked_hdr_sz += 32
        imp_pub_off += 32
        imp_map_off += 32
        exp_map_off += 32
        exp_bnd_off += 32
        dep_hdr_off += 32
        dep_ent_off += 32
        imp_pkg_off += 32
        struct.pack_into("<I", buf, 4, hdr_sz)
        struct.pack_into("<I", buf, 20, cooked_hdr_sz)
        struct.pack_into("<IIIIIII", buf, 24, imp_pub_off, imp_map_off, exp_map_off, exp_bnd_off, dep_hdr_off, dep_ent_off, imp_pkg_off)

        # 3b. Insert 62-byte empty FNaniteResources referencing bulk_entry_idx at exp_end - 6
        exp_start = hdr_sz + cooked_off
        exp_end = exp_start + cooked_sz
        insert_pos = exp_end - 6
        nanite_bytes = (
            b"\x05\x00"  # FStripDataFlags (Global=5, Class=0)
            + b"\x00\x00\x00\x00"  # ResourceFlags = 0
            + struct.pack("<i", bulk_entry_idx)  # StreamablePages BulkDataMap index
            + (b"\x00" * 52)  # 6 empty TArrays(24) + 5 ints(20) + 2 uint16s(4) + NumClusters(4)
        )
        assert len(nanite_bytes) == 62
        buf[insert_pos:insert_pos] = nanite_bytes
        delta = len(nanite_bytes)

        # Update ExportMap[exp_idx].CookedSerialSize += 62 and shift any subsequent exports' offsets
        for j in range(n_exp):
            joff = exp_map_off + j * 72
            j_cooked_off, j_cooked_sz = struct.unpack_from("<QQ", buf, joff)
            if j == exp_idx:
                struct.pack_into("<Q", buf, joff + 8, j_cooked_sz + delta)
            elif j_cooked_off >= cooked_off + cooked_sz:
                struct.pack_into("<Q", buf, joff, j_cooked_off + delta)

        skel_patched += 1

    if skel_patched == 0 and script_remaps == 0 and cv_upgrades == 0:
        return data, skel_patched, skel_already, script_remaps, cv_upgrades
    return bytes(buf), skel_patched, skel_already, script_remaps, cv_upgrades


# ---------------------------------------------------------------------------
# IoStore (.utoc + .ucas) Full Reader / Patcher / Writer
# ---------------------------------------------------------------------------
def adapt_iostore_for_silverpalace(
    base_path_no_ext: str,
    target_toc_version: int = TOC_VER_REMOVED_ON_DEMAND,
    upgrade_container_header: bool = True,
    inject_skeletal_nanite: bool = True,
    remap_user_defined_struct: bool = True,
    assign_unique_container_id: bool = True,
) -> AdapterReport:
    """Patch a UE 5.4 cooked IoStore container pair (.utoc + .ucas) for Silver Palace in-place.

    Preserves exact ChunkIds order, PerfectHashSeeds, ChunksWithoutPerfectHash, and
    DirectoryIndex while repacking modified chunks into clean uncompressed blocks and
    recomputing exact BLAKE3-160 ChunkMetas.
    """
    utoc_path = base_path_no_ext + ".utoc"
    ucas_path = base_path_no_ext + ".ucas"

    with open(utoc_path, "rb") as f:
        utoc = f.read()
    with open(ucas_path, "rb") as f:
        ucas = f.read()

    if len(utoc) < 144 or utoc[:16] != UTOC_MAGIC:
        raise ValueError(f"Invalid .utoc magic or truncated file: {utoc_path}")

    toc_ver = utoc[16]
    (
        hdr_sz,
        ent_cnt,
        comp_blk_cnt,
        comp_blk_sz,
        cm_cnt,
        cm_len,
        blk_sz,
        dir_idx_sz,
        part_cnt,
    ) = struct.unpack_from("<9I", utoc, 20)
    container_id = struct.unpack_from("<Q", utoc, 56)[0]
    enc_guid = utoc[64:80]
    cont_flags = struct.unpack_from("<I", utoc, 80)[0]
    ph_cnt, part_sz, ov_cnt = struct.unpack_from("<IQI", utoc, 84)

    if hdr_sz != 144 or comp_blk_sz != 12 or part_cnt != 1:
        raise ValueError(
            f"Unsupported .utoc geometry (hdr={hdr_sz}, cbSz={comp_blk_sz}, parts={part_cnt}): {utoc_path}"
        )
    if cont_flags & 2:
        raise ValueError(f"Encrypted .utoc is not supported by adapter: {utoc_path}")
    if cont_flags & 4:
        raise ValueError(f"Signed .utoc is not supported by adapter: {utoc_path}")
    if cont_flags & 16:
        raise ValueError(f"OnDemand .utoc is not supported by adapter: {utoc_path}")

    # Slice exact .utoc sections
    pos = 144
    chunk_ids_raw = utoc[pos : pos + ent_cnt * 12]
    pos += ent_cnt * 12
    offset_lengths_raw = utoc[pos : pos + ent_cnt * 10]
    pos += ent_cnt * 10
    ph_seeds_raw = utoc[pos : pos + ph_cnt * 4]
    pos += ph_cnt * 4
    ov_indices_raw = utoc[pos : pos + ov_cnt * 4]
    pos += ov_cnt * 4
    comp_blocks_raw = utoc[pos : pos + comp_blk_cnt * 12]
    pos += comp_blk_cnt * 12
    comp_methods_raw = utoc[pos : pos + cm_cnt * cm_len]
    pos += cm_cnt * cm_len
    dir_index_raw = utoc[pos : pos + dir_idx_sz]
    pos += dir_idx_sz
    chunk_metas_raw = utoc[pos : pos + ent_cnt * 33]
    pos += ent_cnt * 33
    if pos != len(utoc):
        raise ValueError(f"Unexpected trailing bytes in .utoc ({len(utoc) - pos} B): {utoc_path}")

    # Parse compression blocks table
    blocks: List[Tuple[int, int, int, int]] = []
    for bi in range(comp_blk_cnt):
        boff = bi * 12
        phys_off = int.from_bytes(comp_blocks_raw[boff : boff + 5], "little")
        csz = int.from_bytes(comp_blocks_raw[boff + 5 : boff + 8], "little")
        usz = int.from_bytes(comp_blocks_raw[boff + 8 : boff + 11], "little")
        method = comp_blocks_raw[boff + 11]
        if method != 0:
            raise ValueError(
                f"Compressed block #{bi} (method={method}) in {utoc_path}; "
                "UEModStudio cooks uncompressed mod containers."
            )
        blocks.append((phys_off, csz, usz, method))

    report = AdapterReport(
        utoc_path=utoc_path,
        toc_version_before=toc_ver,
        toc_version_after=target_toc_version,
        container_id_before=container_id,
        container_id_after=container_id,
        total_chunks=ent_cnt,
    )

    # Deduplicate shared pakchunk99-Windows ContainerId so multiple UEModStudio mods can be
    # mounted simultaneously without FFilePackageStoreBackend shadowing each other's ContainerHeader!
    new_chunk_ids = bytearray(chunk_ids_raw)
    new_container_id = container_id
    seeds_tuple = struct.unpack_from(f"<{ph_cnt}i", ph_seeds_raw, 0) if ph_cnt > 0 else ()
    if assign_unique_container_id and container_id == PAKCHUNK99_CONTAINER_ID:
        cont_hdr_indices = [
            ci for ci in range(ent_cnt) if chunk_ids_raw[ci * 12 + 11] == CHUNK_TYPE_CONTAINER_HEADER
        ]
        if len(cont_hdr_indices) == 1:
            ch_ci = cont_hdr_indices[0]
            old_ch_12 = chunk_ids_raw[ch_ci * 12 : (ch_ci + 1) * 12]
            mod_stem = os.path.basename(base_path_no_ext)
            new_container_id = _derive_unique_container_id(
                mod_stem=mod_stem,
                old_cid=container_id,
                cont_hdr_idx=ch_ci,
                old_cid_12=old_ch_12,
                ent_cnt=ent_cnt,
                seeds=seeds_tuple,
            )
            struct.pack_into("<Q", new_chunk_ids, ch_ci * 12, new_container_id)
            report.container_id_after = new_container_id

    remap_map = SCRIPT_IMPORT_REMAP_UE54_TO_SP if remap_user_defined_struct else {}

    # Read, patch, and repack every chunk in original order
    new_ucas = bytearray()
    new_offset_lengths = bytearray()
    new_comp_blocks = bytearray()
    new_chunk_metas = bytearray()
    virtual_cursor = 0

    for ci in range(ent_cnt):
        cid_bytes = chunk_ids_raw[ci * 12 : (ci + 1) * 12]
        chunk_type = cid_bytes[11]
        ol_bytes = offset_lengths_raw[ci * 10 : (ci + 1) * 10]
        old_voff = int.from_bytes(ol_bytes[0:5], "big")
        old_len = int.from_bytes(ol_bytes[5:10], "big")
        old_meta_flags = chunk_metas_raw[ci * 33 + 32]

        # Extract raw chunk bytes from uncompressed blocks
        if old_len == 0:
            raw_chunk = b""
        else:
            first_blk = old_voff // blk_sz
            off_in_first = old_voff % blk_sz
            need = off_in_first + old_len
            pieces: List[bytes] = []
            got = 0
            bi = first_blk
            while got < need:
                phys_off, csz, usz, _m = blocks[bi]
                pieces.append(ucas[phys_off : phys_off + csz])
                got += usz
                bi += 1
            joined = b"".join(pieces)
            raw_chunk = joined[off_in_first : off_in_first + old_len]

        # Apply Silver Palace patches by chunk type
        patched_chunk = raw_chunk
        if chunk_type == CHUNK_TYPE_CONTAINER_HEADER and (upgrade_container_header or new_container_id != container_id):
            patched_chunk, upgraded, _cid_changed = patch_container_header_chunk(
                raw_chunk,
                new_container_id=new_container_id if new_container_id != container_id else 0,
            )
            if upgraded:
                report.container_header_upgraded = True
        elif chunk_type == CHUNK_TYPE_EXPORT_BUNDLE:
            patched_chunk, sk_p, sk_a, sc_r, cv_u = patch_zen_package_chunk(
                raw_chunk,
                remap_script_imports=remap_map,
                inject_skeletal_nanite=inject_skeletal_nanite,
            )
            patched_chunk, mi_p = patch_mi_base_property_overrides(patched_chunk)
            report.skeletal_meshes_patched += sk_p
            report.skeletal_meshes_already_patched += sk_a
            report.materials_patched += 1 if mi_p else 0
            report.script_imports_remapped += sc_r
            report.custom_versions_upgraded += cv_u

        # Align chunk start in virtual space (block boundary) and physical .ucas (2048 B)
        if virtual_cursor % blk_sz != 0:
            virtual_cursor = ((virtual_cursor + blk_sz - 1) // blk_sz) * blk_sz
        if len(new_ucas) % 2048 != 0:
            new_ucas.extend(b"\x00" * (2048 - (len(new_ucas) % 2048)))

        chunk_voff = virtual_cursor
        chunk_len = len(patched_chunk)

        if chunk_len == 0:
            # Reserve 1 zero-length block to keep virtual offset mapping unambiguous
            phys_off = len(new_ucas)
            new_comp_blocks.extend(phys_off.to_bytes(5, "little"))
            new_comp_blocks.extend((0).to_bytes(3, "little"))
            new_comp_blocks.extend((0).to_bytes(3, "little"))
            new_comp_blocks.append(0)
            virtual_cursor += blk_sz
        else:
            pos_c = 0
            while pos_c < chunk_len:
                sl = patched_chunk[pos_c : pos_c + blk_sz]
                sl_len = len(sl)
                phys_off = len(new_ucas)
                new_ucas.extend(sl)
                # CRITICAL: UE5 FIoDispatcherFileBackend ALWAYS reads Align(CompressedSize, FAES::AESBlockSize=16)
                # even for unencrypted containers (IoStore.cpp:2789 / IoChunkEncoding.cpp:142).
                # Without 16-byte padding after every block (especially the final ContainerHeader block at EOF!),
                # Windows ReadFile returns a short read and Silver Palace silently refuses to mount the container!
                pad16 = (-sl_len) & 15
                if pad16:
                    new_ucas.extend(b"\x00" * pad16)
                new_comp_blocks.extend(phys_off.to_bytes(5, "little"))
                new_comp_blocks.extend(sl_len.to_bytes(3, "little"))
                new_comp_blocks.extend(sl_len.to_bytes(3, "little"))
                new_comp_blocks.append(0)  # CompressionMethod::None
                pos_c += sl_len
                virtual_cursor += blk_sz

        # Record updated OffsetAndLength (big-endian 5+5)
        new_offset_lengths.extend(chunk_voff.to_bytes(5, "big"))
        new_offset_lengths.extend(chunk_len.to_bytes(5, "big"))

        # Record updated FIoStoreTocEntryMeta (32-byte BLAKE3-160 hash + 1-byte flags)
        new_meta_flags = old_meta_flags & ~1  # Clear Compressed flag bit
        if patched_chunk is raw_chunk and chunk_type != CHUNK_TYPE_CONTAINER_HEADER:
            new_chunk_metas.extend(chunk_metas_raw[ci * 33 : ci * 33 + 32])
        else:
            new_chunk_metas.extend(io_chunk_hash_32(patched_chunk))
        new_chunk_metas.append(new_meta_flags)

    # Ensure final .ucas size is 16-byte AES-block aligned
    eof_pad = (-len(new_ucas)) & 15
    if eof_pad:
        new_ucas.extend(b"\x00" * eof_pad)

    # Rebuild PerfectHashSeeds whenever ContainerId changed OR any overflow chunks exist (ov_cnt > 0),
    # guaranteeing ZERO overflow chunks (ov_cnt == 0) so ContainerHeader and every asset resolve
    # directly via TocChunkPerfectHashSeeds without TocImperfectHashMapFallback!
    final_chunk_ids = bytes(new_chunk_ids)
    final_offset_lengths = bytes(new_offset_lengths)
    final_chunk_metas = bytes(new_chunk_metas)
    final_ph_seeds = ph_seeds_raw
    final_ov_indices = ov_indices_raw
    final_dir_index = dir_index_raw
    final_ph_cnt = ph_cnt
    final_ov_cnt = ov_cnt

    if ent_cnt > 0 and (new_container_id != container_id or ov_cnt > 0 or ph_cnt == 0):
        cid_list = [final_chunk_ids[i * 12 : (i + 1) * 12] for i in range(ent_cnt)]
        ol_list = [final_offset_lengths[i * 10 : (i + 1) * 10] for i in range(ent_cnt)]
        meta_list = [final_chunk_metas[i * 33 : (i + 1) * 33] for i in range(ent_cnt)]
        (
            final_chunk_ids,
            final_offset_lengths,
            final_chunk_metas,
            final_ph_seeds,
            final_ov_indices,
            final_dir_index,
            final_ph_cnt,
        ) = rebuild_perfect_hash_zero_overflow(cid_list, ol_list, meta_list, dir_index_raw)
        final_ov_cnt = 0

    # Assemble updated 144-byte FIoStoreTocHeader
    new_comp_blk_cnt = len(new_comp_blocks) // 12
    new_cont_flags = cont_flags & ~1  # Uncompressed
    new_hdr = bytearray(utoc[:144])
    new_hdr[16] = target_toc_version
    struct.pack_into("<I", new_hdr, 28, new_comp_blk_cnt)
    struct.pack_into("<Q", new_hdr, 56, new_container_id)
    struct.pack_into("<I", new_hdr, 80, new_cont_flags)
    struct.pack_into("<IQI", new_hdr, 84, final_ph_cnt, part_sz, final_ov_cnt)
    assert struct.unpack_from("<Q", new_hdr, 56)[0] == new_container_id
    assert new_hdr[64:80] == enc_guid
    assert struct.unpack_from("<Q", new_hdr, 88)[0] == part_sz

    new_utoc = (
        bytes(new_hdr)
        + final_chunk_ids
        + final_offset_lengths
        + final_ph_seeds
        + final_ov_indices
        + bytes(new_comp_blocks)
        + comp_methods_raw
        + final_dir_index
        + final_chunk_metas
    )

    # Atomic write via temp files; if another tool (e.g. FModel) holds a FileShare.ReadWrite
    # handle without FileShare.Delete, fall back cleanly to in-place overwrite + truncate.
    import time
    tmp_ucas = ucas_path + ".tmp"
    tmp_utoc = utoc_path + ".tmp"
    with open(tmp_ucas, "wb") as f:
        f.write(new_ucas)
    with open(tmp_utoc, "wb") as f:
        f.write(new_utoc)
    for src_tmp, dst_final, payload in ((tmp_ucas, ucas_path, new_ucas), (tmp_utoc, utoc_path, new_utoc)):
        replaced = False
        for attempt in range(4):
            try:
                os.replace(src_tmp, dst_final)
                replaced = True
                break
            except PermissionError:
                time.sleep(0.15)
        if not replaced:
            with open(dst_final, "r+b") as f:
                f.seek(0)
                f.write(payload)
                f.truncate()
            try:
                os.remove(src_tmp)
            except OSError:
                pass

    verify_silverpalace_container(base_path_no_ext, expected_toc_version=target_toc_version)
    return report


def verify_silverpalace_container(
    base_path_no_ext: str,
    expected_toc_version: int = TOC_VER_REMOVED_ON_DEMAND,
) -> None:
    """Strict post-adapt self-verification guard preventing silent runtime failures in Silver Palace:
      1. FIoStoreTocHeader v7, zero overflow chunks (ov == 0), 100% PerfectHash resolution.
      2. Unique ContainerId (never PAKCHUNK99_CONTAINER_ID), matching header + ChunkId + ContainerHeader.
      3. FIoContainerHeader v4 exact 12-byte Silver Palace suffix (32-byte empty tail) & 16B-aligned EOF read bounds.
      4. Every StoreEntry.ImportedPackages matches its ZenPackage .uasset ImportedPackageNames.
      5. Every USkeletalMesh export carries the 62B empty FNaniteResources + non-empty BulkDataMap.
    """
    utoc_path = base_path_no_ext + ".utoc"
    ucas_path = base_path_no_ext + ".ucas"
    with open(utoc_path, "rb") as f:
        utoc = f.read()
    with open(ucas_path, "rb") as f:
        ucas = f.read()

    if len(utoc) < 144 or utoc[:16] != UTOC_MAGIC:
        raise RuntimeError(f"Verify failed: invalid .utoc header in {utoc_path}")
    toc_ver = utoc[16]
    if toc_ver != expected_toc_version:
        raise RuntimeError(f"Verify failed: TocVer={toc_ver} != {expected_toc_version} in {utoc_path}")
    hdr_sz, ent_cnt, comp_cnt, comp_sz, cm_cnt, cm_len, blk_sz, dir_sz, part_cnt = struct.unpack_from("<9I", utoc, 20)
    hdr_cid = struct.unpack_from("<Q", utoc, 56)[0]
    cont_flags = struct.unpack_from("<I", utoc, 80)[0]
    ph_cnt, _part_sz, ov_cnt = struct.unpack_from("<IQI", utoc, 84)
    if hdr_cid == PAKCHUNK99_CONTAINER_ID:
        raise RuntimeError(f"Verify failed: ContainerId collided with default pakchunk99 ({hex(hdr_cid)}) in {utoc_path}")
    if ov_cnt != 0:
        raise RuntimeError(f"Verify failed: ov_cnt={ov_cnt} != 0 (overflow chunks forbidden) in {utoc_path}")
    if cont_flags & 7:
        raise RuntimeError(f"Verify failed: unexpected container flags {hex(cont_flags)} in {utoc_path}")

    pos = hdr_sz
    cids_raw = utoc[pos : pos + ent_cnt * 12]; pos += ent_cnt * 12
    ols_raw = utoc[pos : pos + ent_cnt * 10]; pos += ent_cnt * 10
    seeds = struct.unpack_from(f"<{ph_cnt}i", utoc, pos) if ph_cnt > 0 else (); pos += ph_cnt * 4 + ov_cnt * 4
    _verify_perfect_hash_lookup(cids_raw, ent_cnt, seeds, ())
    cblks = []
    for bi in range(comp_cnt):
        b = utoc[pos + bi * 12 : pos + (bi + 1) * 12]
        cblks.append((int.from_bytes(b[:5], "little"), int.from_bytes(b[5:8], "little"), int.from_bytes(b[8:11], "little"), b[11]))

    def _read_chunk(ci: int) -> bytes:
        ol = ols_raw[ci * 10 : (ci + 1) * 10]
        voff = int.from_bytes(ol[:5], "big")
        vlen = int.from_bytes(ol[5:10], "big")
        if vlen == 0:
            return b""
        b0 = voff // blk_sz
        b1 = (voff + vlen - 1) // blk_sz
        out = bytearray()
        for bi in range(b0, b1 + 1):
            poff, bcsz, _busz, bcm = cblks[bi]
            if bcm != 0:
                raise RuntimeError(f"Verify failed: compressed block {bi} in {utoc_path}")
            out.extend(ucas[poff : poff + bcsz])
        in_off = voff - b0 * blk_sz
        return bytes(out[in_off : in_off + vlen])

    # Verify ContainerHeader v4 & ReadContainerHeader 16-byte aligned EOF bounds
    ch_indices = [i for i in range(ent_cnt) if cids_raw[i * 12 + 11] == CHUNK_TYPE_CONTAINER_HEADER]
    if len(ch_indices) != 1:
        raise RuntimeError(f"Verify failed: expected 1 ContainerHeader chunk, got {len(ch_indices)} in {utoc_path}")
    ch_i = ch_indices[0]
    ch_cid_q = struct.unpack_from("<Q", cids_raw, ch_i * 12)[0]
    ch_ol = ols_raw[ch_i * 10 : (ch_i + 1) * 10]
    ch_voff = int.from_bytes(ch_ol[:5], "big")
    ch_vlen = int.from_bytes(ch_ol[5:10], "big")
    ch_poff = cblks[ch_voff // blk_sz][0]
    if ch_poff + ((ch_vlen + 15) & ~15) > len(ucas):
        raise RuntimeError(f"Verify failed: ContainerHeader 16B-aligned read exceeds .ucas EOF in {utoc_path}")
    ch = _read_chunk(ch_i)
    sig, cver, inner_cid, pcnt = struct.unpack_from("<IIQI", ch, 0)
    if sig != CONTAINER_HEADER_SIG or cver != CONT_HDR_VER_SOFT_PACKAGE_REFS:
        raise RuntimeError(f"Verify failed: ContainerHeader sig/ver invalid ({hex(sig)}/v{cver}) in {utoc_path}")
    if ch_cid_q != hdr_cid or inner_cid != hdr_cid:
        raise RuntimeError(f"Verify failed: ContainerId mismatch across toc/chunk/header in {utoc_path}")
    v3_end = _container_header_v3_end_offset(ch)
    if v3_end >= 0 and (len(ch) - v3_end) < 12:
        raise RuntimeError(
            f"Verify failed: ContainerHeader v4 suffix truncated ({len(ch) - v3_end}B < 12B) in {utoc_path}!"
        )

    # Verify StoreEntries & USkeletalMesh NaniteResources
    pids = list(struct.unpack_from(f"<{pcnt}Q", ch, 20))
    se_start = 20 + pcnt * 8 + 4
    pid_to_ci = {
        struct.unpack_from("<Q", cids_raw, i * 12)[0]: i
        for i in range(ent_cnt)
        if cids_raw[i * 12 + 11] == CHUNK_TYPE_EXPORT_BUNDLE
    }
    for k, pid in enumerate(pids):
        eoff = se_start + k * 16
        icnt, irel = struct.unpack_from("<ii", ch, eoff)
        imps = list(struct.unpack_from(f"<{icnt}Q", ch, eoff + irel)) if icnt > 0 else []
        ui = pid_to_ci.get(pid)
        if ui is None:
            raise RuntimeError(f"Verify failed: StoreEntry pid {hex(pid)} missing ExportBundle chunk in {utoc_path}")
        ub = _read_chunk(ui)
        has_ver, hdr_u, _, _, _, imp_pub_off, imp_map_off, exp_map_off, exp_bnd_off, _, _, imp_pkg_off = struct.unpack_from("<IIQIIIIIIIII", ub, 0)
        # Decode ImportedPackageNames
        num_ip = struct.unpack_from("<I", ub, imp_pkg_off)[0]
        ip_pids = []
        if num_ip > 0:
            p = imp_pkg_off + 16 + num_ip * 8
            hdrs = [struct.unpack_from(">H", ub, p + j * 2)[0] for j in range(num_ip)]
            p += num_ip * 2
            for h in hdrs:
                u16 = (h >> 15) & 1
                ln = h & 0x7FFF
                s = ub[p : p + ln * 2].decode("utf-16-le") if u16 else ub[p : p + ln].decode("latin1")
                p += ln * (2 if u16 else 1)
                ip_pids.append(cityhash64(s.lower().encode("utf-16-le")))
        if imps != ip_pids:
            raise RuntimeError(f"Verify failed: StoreEntry ImportedPackages mismatch on pid {hex(pid)} in {utoc_path}")
        # Verify USkeletalMesh exports carry 62B NaniteResources + BulkDataMap
        n_exp = (exp_bnd_off - exp_map_off) // 72
        for ei in range(n_exp):
            eo = exp_map_off + ei * 72
            cso, css, _, _, cls_idx = struct.unpack_from("<QQQQQ", ub, eo)
            if cls_idx == USKELETALMESH_CLASS_ID:
                _, bsz = _locate_bulk_data_map(bytearray(ub), has_ver, imp_pub_off)
                exp_end = hdr_u + cso + css
                if bsz <= 0 or ub[exp_end - 68 : exp_end - 62] != b"\x05\x00\x00\x00\x00\x00":
                    raise RuntimeError(f"Verify failed: USkeletalMesh pid {hex(pid)} missing 62B NaniteResources/BulkDataMap in {utoc_path}")


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="Adapt UE 5.4 IoStore trio (.utoc/.ucas) for Silver Palace.")
    ap.add_argument("bases", nargs="+", help="Base path(s) without extension (or path to .utoc)")
    args = ap.parse_args()
    for raw in args.bases:
        base = raw[:-5] if raw.lower().endswith(".utoc") else raw
        rep = adapt_iostore_for_silverpalace(base)
        print(
            f"[SilverPalaceAdapter] {os.path.basename(rep.utoc_path)}: "
            f"TocVer {rep.toc_version_before}->{rep.toc_version_after}, "
            f"ContHdrUpgraded={rep.container_header_upgraded}, "
            f"SkeletalMeshesPatched={rep.skeletal_meshes_patched} (already={rep.skeletal_meshes_already_patched}), "
            f"MaterialsPatched={rep.materials_patched}, "
            f"ScriptImportsRemapped={rep.script_imports_remapped}, "
            f"CustomVersionsUpgraded={rep.custom_versions_upgraded}, "
            f"Chunks={rep.total_chunks}"
        )
