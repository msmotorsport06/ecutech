"""Importeur de définitions **RomRaider** (`.xml` au format `roms/rom/table`).

RomRaider est un format communautaire très répandu (BMW MS4x, Subaru, etc.).
Un fichier contient plusieurs `<rom>` :

* des **roms de base** (`BMWMS43BASE…`) qui décrivent la *structure* des tables
  (type, échelle, dimensions, axes) sans adresse ;
* des **roms concrets** (`base="…"`) qui, pour une version de firmware précise,
  fournissent les **adresses** (`storageaddress`) table par table, plus la
  signature binaire (`internalidstring` à `internalidaddress`) permettant de
  reconnaître automatiquement le firmware dans un `.bin`.

On fusionne base + enfant pour produire un mappack ECUTech par version de
firmware. **Aucune adresse n'est inventée** : elles proviennent intégralement
du fichier de définition fourni (ex. définitions MS43 du MS4X Wiki).
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Optional

from ..core.maps import Axis, MapDef
from .xdf import _title_to_category, _unit_to_kind, linear_from_equation

_STORAGE = {
    "uint8": "u8", "int8": "s8", "uint16": "u16", "int16": "s16",
    "uint32": "u32", "int32": "s32", "float": "f32",
}


def _prep(path_or_text: str) -> str:
    text = Path(path_or_text).read_text(encoding="utf-8", errors="replace") \
        if ("\n" not in str(path_or_text) and len(str(path_or_text)) < 4096
            and Path(path_or_text).exists()) else str(path_or_text)
    text = re.sub(r"(?is)<!DOCTYPE.*?\]>", "", text, count=1)
    # Entités HTML courantes des définitions RomRaider.
    for ent, ch in (("&deg;", "°"), ("&micro;", "µ"), ("&nbsp;", " ")):
        text = text.replace(ent, ch)
    return text


def _hexaddr(s: Optional[str]) -> Optional[int]:
    if not s:
        return None
    s = s.strip()
    try:
        return int(s, 16) if s.lower().startswith("0x") else int(s, 16)
    except ValueError:
        return None


def _scaling(elem: Optional[ET.Element]) -> tuple[float, float, str]:
    """(facteur, offset, unité) depuis le <scaling> direct d'une table/axe."""
    if elem is None:
        return 1.0, 0.0, ""
    sc = elem.find("scaling")
    if sc is None:
        return 1.0, 0.0, ""
    expr = sc.get("expression", "x")
    factor, offset = linear_from_equation(expr)
    return factor, offset, (sc.get("units") or "").strip()


def _storagetype(elem: ET.Element, default: str = "u8") -> str:
    return _STORAGE.get((elem.get("storagetype") or "").lower(), default)


def _endian(elem: ET.Element, default: str = "le") -> str:
    e = (elem.get("endian") or "").lower()
    return "be" if e.startswith("big") else ("le" if e.startswith("little") else default)


def _child_axis(base_axis: Optional[ET.Element], over_axis: Optional[ET.Element],
                length: int) -> Optional[Axis]:
    """Construit un axe à partir de la base (structure) et de l'enfant (adresse)."""
    if base_axis is None:
        return None
    # Axe statique : valeurs littérales dans la base.
    if "Static" in (base_axis.get("type") or ""):
        vals = [float(d.text) for d in base_axis.findall("data") if d.text and d.text.strip()]
        if vals:
            return Axis(address=0, length=len(vals), dtype="u16", endian="le",
                        factor=1.0, offset=0.0, kind="axis", unit="", values=vals)
        return None
    addr = _hexaddr(over_axis.get("storageaddress")) if over_axis is not None else None
    if addr is None:
        return None
    factor, offset, unit = _scaling(base_axis)
    src = over_axis if (over_axis is not None and over_axis.get("storagetype")) else base_axis
    return Axis(address=addr, length=length, dtype=_storagetype(src),
                endian=_endian(src), factor=factor, offset=offset,
                kind=_unit_to_kind(unit), unit=unit)


def _romid(rom: ET.Element) -> dict:
    rid = rom.find("romid")
    g = (lambda k: (rid.findtext(k) if rid is not None else None) or "")
    return dict(xmlid=g("xmlid"), version=g("version"), make=g("make"),
                model=g("model"), submodel=g("submodel"),
                idstring=g("internalidstring"), idaddress=g("internalidaddress"),
                filesize=g("filesize"))


def _bases(roms: list[ET.Element]) -> dict[str, dict[str, ET.Element]]:
    out: dict[str, dict[str, ET.Element]] = {}
    for rom in roms:
        if rom.get("base"):
            continue
        xmlid = _romid(rom)["xmlid"]
        typed = {tb.get("name"): tb for tb in rom.findall("table") if tb.get("type")}
        if typed:
            out[xmlid] = typed
    return out


def _build_map(name: str, base_def: ET.Element, over: ET.Element,
               warnings: list[str]) -> Optional[MapDef]:
    addr = _hexaddr(over.get("storageaddress"))
    if addr is None:
        return None
    ttype = (base_def.get("type") or "").strip()
    src = over if over.get("storagetype") else base_def
    sizex = int(over.get("sizex") or base_def.get("sizex") or 1)
    sizey = int(over.get("sizey") or base_def.get("sizey") or 1)
    factor, offset, unit = _scaling(base_def)

    if ttype == "3D":
        rows, cols = sizey, sizex
    elif ttype == "2D":
        rows, cols = 1, sizex
    else:  # 1D / Switch → scalaire
        rows, cols = 1, 1

    md = MapDef(address=addr, rows=rows, cols=cols,
                dtype=_storagetype(src), endian=_endian(src),
                factor=factor, offset=offset, name=name, unit=unit,
                category=_title_to_category(name) or "unknown",
                source="mappack", confidence=0.99, notes="Importé RomRaider")

    def axis_pair(axis_type: str, length: int):
        bax = next((c for c in base_def.findall("table")
                    if (c.get("type") or "").endswith(axis_type)), None)
        oax = next((c for c in over.findall("table")
                    if (c.get("type") or "").endswith(axis_type)), None)
        return _child_axis(bax, oax, length)

    if ttype == "3D":
        md.x_axis = axis_pair("X Axis", cols)
        md.y_axis = axis_pair("Y Axis", rows)
    elif ttype == "2D":
        md.x_axis = axis_pair("X Axis", cols)
    return md


def parse_all(path_or_text: str) -> list[dict]:
    """Retourne un mappack ECUTech (dict) par version de firmware du fichier."""
    root = ET.fromstring(_prep(path_or_text))
    roms = root.findall("rom")
    bases = _bases(roms)
    from ..core import mappack

    packs: list[dict] = []
    for rom in roms:
        base_id = rom.get("base")
        if not base_id or base_id not in bases:
            continue
        rid = _romid(rom)
        base_defs = bases[base_id]
        maps: list[MapDef] = []
        warnings: list[str] = []
        for over in rom.findall("table"):
            name = over.get("name")
            if not name or not over.get("storageaddress"):
                continue
            base_def = base_defs.get(name)
            if base_def is None:
                warnings.append(f"« {name} » absente de la base {base_id}, ignorée.")
                continue
            try:
                md = _build_map(name, base_def, over, warnings)
            except Exception as e:  # noqa: BLE001 — une table défectueuse ne casse pas tout
                warnings.append(f"« {name} » : {e}")
                md = None
            if md is not None:
                maps.append(md)
        if not maps:
            continue
        idaddr = _hexaddr(rid["idaddress"])
        sig = {}
        if rid["idstring"] and idaddr is not None:
            sig = {"software_id": {"address": idaddr,
                                   "bytes": rid["idstring"].encode("latin-1", "replace").hex()}}
        title = (rid["version"] or rid["xmlid"] or "RomRaider").strip()
        packs.append({
            "format": mappack.FORMAT, "version": 1,
            "name": f"MS43 {title}",
            "ecu": {"family": rid["submodel"] or "MS43", "size": 0, "md5": "", "sha1": "",
                    "software_ids": [rid["idstring"]] if rid["idstring"] else [],
                    "hardware_ids": [], "manufacturer": rid["make"] or "BMW",
                    "fuel": "petrol", "endian_guess": "le", "strings": []},
            "maps": [m.to_dict() for m in maps],
            "checksums": [], "signatures": sig, "multimap": None,
            "_warnings": warnings,
            "_firmware": {"xmlid": rid["xmlid"], "idstring": rid["idstring"],
                          "idaddress": idaddr, "filesize": rid["filesize"]},
        })
    return packs


def detect(ecu_bytes: bytes, path_or_text: str) -> Optional[dict]:
    """Retourne le mappack dont la signature firmware est présente dans le .bin."""
    for pack in parse_all(path_or_text):
        fw = pack.get("_firmware") or {}
        sig, addr = fw.get("idstring"), fw.get("idaddress")
        if not sig or addr is None:
            continue
        want = sig.encode("latin-1", "replace")
        if ecu_bytes[addr:addr + len(want)] == want:
            return pack
    return None


def parse(path_or_text: str, select: Optional[str] = None,
          ecu_bytes: Optional[bytes] = None) -> dict:
    """Un seul mappack : par signature (ecu_bytes), par nom (select), ou le 1er."""
    packs = parse_all(path_or_text)
    if not packs:
        raise ValueError("Aucune version de firmware exploitable dans ce fichier RomRaider.")
    if ecu_bytes is not None:
        hit = detect(ecu_bytes, path_or_text)
        if hit:
            return hit
    if select:
        for p in packs:
            fw = p.get("_firmware") or {}
            if select in (p["name"], fw.get("xmlid"), fw.get("idstring")):
                return p
    return packs[0]


def map_count(pack: dict) -> int:
    return len(pack.get("maps", []))


def versions(path_or_text: str) -> list[dict]:
    """Liste des firmwares disponibles (pour l'UI / CLI)."""
    return [{"name": p["name"], **(p.get("_firmware") or {}),
             "maps": map_count(p)} for p in parse_all(path_or_text)]
