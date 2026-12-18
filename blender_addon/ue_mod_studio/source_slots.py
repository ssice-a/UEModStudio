"""Ordered native MI references for Silver Palace. Never derive a prefix from edited faces."""
import hashlib
import json
from pathlib import Path
import struct

import bpy


_KEY = "_uems_native_slots_v1"


def reference_path(target):
    name = hashlib.sha256(target.casefold().encode()).hexdigest() + ".json"
    return Path(bpy.utils.user_resource("CONFIG")) / "ue_mod_studio" / "source_slots" / name


def _valid(rows):
    return bool(rows) and all(
        len(row) == 2 and row[0] and not row[0].casefold().startswith("mi_")
        and row[1].startswith("/Game/")
        and not row[1].casefold().startswith("/game/modcontent/")
        for row in rows
    )


def _from_json(parsed, target):
    if (parsed.name.casefold() != target.rsplit("/", 1)[-1].casefold()
            or (parsed.package_path and parsed.package_path.casefold() != target.casefold())):
        raise ValueError("原版 SK JSON 与当前目标网格不匹配，请检查目标 UE 路径。")
    rows = [[s.slot_name, s.material_path] for s in parsed.material_slots]
    if not _valid(rows):
        raise ValueError("原版 SK JSON 缺少材质引用或包含 Mod 材质，请用未加载 Mod 的原版数据。")
    return rows


def remember_json(obj, parsed):
    target = obj.uems.target_ue_path.strip()
    rows = _from_json(parsed, target)
    obj[_KEY] = json.dumps([target, rows], ensure_ascii=False)


def psk_material_names(path):
    # Read just the MATT table, skipping geometry and animation chunks.
    with open(path, "rb") as f:
        while header := f.read(32):
            tag, _, size, count = struct.unpack("<20siii", header)
            if size < 0 or count < 0:
                return []
            if tag.rstrip(b"\0") == b"MATT0000":
                if size != 88 or count > 65535:
                    return []
                return [f.read(size)[:64].split(b"\0")[0].decode("utf8", "replace") for _ in range(count)]
            f.seek(size * count, 1)
    return []


def remember_psk(obj, path):
    names = psk_material_names(path)
    if not names or len(names) != len(obj.material_slots):
        return
    rows = []
    for name, slot in zip(names, obj.material_slots):
        if not slot.material:
            return
        cfg = slot.material.uems
        mi = cfg.original_mi_path.strip()
        if cfg.mode != "reuse_original" or name.casefold() != mi.rsplit("/", 1)[-1].casefold():
            return
        rows.append([cfg.slot_name.strip() or name, mi])
    if _valid(rows):
        obj[_KEY] = json.dumps([obj.uems.target_ue_path.strip(), rows], ensure_ascii=False)


def read_source_slots(obj):
    from core.fmodel_parser import parse_skeletal_mesh_json
    target = obj.uems.target_ue_path.strip()
    raw = obj.uems.fmodel_mesh_json.strip()
    if raw and Path(bpy.path.abspath(raw)).is_file():
        return _from_json(parse_skeletal_mesh_json(bpy.path.abspath(raw)), target)
    # Optional verified SK sidecar for older scenes. A PSK only carries MI names.
    path = reference_path(target)
    if path.is_file():
        return _from_json(parse_skeletal_mesh_json(str(path)), target)
    if obj.get(_KEY):
        key, rows = json.loads(obj[_KEY])
        if key.casefold() == target.casefold() and _valid(rows):
            return rows
    raise ValueError(f"无法确认 {target} 的原版材质槽顺序。请指定原版 SK JSON 或重新导入带 MI 的原始 PSK。")
