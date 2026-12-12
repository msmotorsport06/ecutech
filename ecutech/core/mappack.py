"""Mappacks : export / import / relocalisation sur un autre fichier.

Format natif `.ecumap` (JSON) :
{
  "format": "ecutech-mappack", "version": 1,
  "ecu": {...EcuInfo...},
  "maps": [...MapDef...],
  "checksums": [...ChecksumBlock...],
  "signatures": {map_id: {"before": hex, "after": hex}}  # pour relocaliser
}

Exports annexes : CSV (une ligne par carte) et CSV de valeurs (tables).
"""
from __future__ import annotations

import csv
import io
import json
from pathlib import Path
from typing import Optional


from .binfile import EcuBinary, EcuInfo
from .maps import MapDef, CATEGORIES, plain
from .checksum import ChecksumBlock

FORMAT = "ecutech-mappack"
SIG_LEN = 16


def _signature(ecu: EcuBinary, m: MapDef) -> dict:
    """Octets entourant la carte (hors données, qui peuvent être modifiées)."""
    lo, hi = m.span()
    data = ecu.original
    before = data[max(0, lo - SIG_LEN):lo]
    after = data[hi:hi + SIG_LEN]
    head = data[lo:m.address]  # en-tête + axes (stables entre versions de calibration proches)
    return {"before": before.hex(), "after": after.hex(), "head": head.hex(), "span": [lo, hi]}


def build(ecu: EcuBinary, info: EcuInfo, maps: list[MapDef],
          checksums: Optional[list[ChecksumBlock]] = None, name: str = "",
          multimap: Optional[dict] = None) -> dict:
    return plain({
        "format": FORMAT,
        "version": 1,
        "name": name or f"{info.family} {', '.join(info.software_ids[:2])}".strip(),
        "ecu": info.to_dict(),
        "maps": [m.to_dict() for m in maps],
        "checksums": [c.to_dict() for c in (checksums or [])],
        "signatures": {m.id: _signature(ecu, m) for m in maps},
        "multimap": multimap,
    })


def save(pack: dict, path: str | Path) -> None:
    Path(path).write_text(json.dumps(pack, indent=1, ensure_ascii=False), encoding="utf-8")


def load(path: str | Path) -> dict:
    pack = json.loads(Path(path).read_text(encoding="utf-8"))
    if pack.get("format") != FORMAT:
        raise ValueError("Fichier mappack non reconnu")
    return pack


def maps_from_pack(pack: dict) -> list[MapDef]:
    out = []
    for d in pack["maps"]:
        m = MapDef.from_dict(d)
        m.source = "mappack"
        out.append(m)
    return out


def matches(pack: dict, info: EcuInfo) -> float:
    """Score 0..1 de correspondance mappack ↔ fichier."""
    e = pack.get("ecu", {})
    if e.get("md5") == info.md5:
        return 1.0
    score = 0.0
    sw = set(e.get("software_ids", [])) & set(info.software_ids)
    if sw:
        score += 0.6
    if e.get("family") == info.family and info.family != "Inconnu":
        score += 0.2
    if e.get("size") == info.size:
        score += 0.2
    return score


def relocate(pack: dict, ecu: EcuBinary) -> tuple[list[MapDef], list[str]]:
    """Applique un mappack sur un autre fichier (autre version de logiciel) en
    retrouvant chaque carte par ses octets d'en-tête/axes puis son contexte."""
    data = bytes(ecu.data)
    out: list[MapDef] = []
    log: list[str] = []
    for d in pack["maps"]:
        m = MapDef.from_dict(d)
        m.source = "mappack"
        sig = pack.get("signatures", {}).get(m.id)
        if not sig:
            out.append(m)
            continue
        lo, hi = sig["span"]
        head = bytes.fromhex(sig["head"])
        before = bytes.fromhex(sig["before"])
        new_lo = None
        # 1) même adresse + même en-tête
        if data[lo:lo + len(head)] == head and len(head) >= 4:
            new_lo = lo
        # 2) recherche de l'en-tête (axes) unique
        if new_lo is None and len(head) >= 8:
            pos = data.find(head)
            if pos >= 0 and data.find(head, pos + 1) < 0:
                new_lo = pos
        # 3) recherche du contexte précédent
        if new_lo is None and len(before) == SIG_LEN:
            pos = data.find(before)
            if pos >= 0 and data.find(before, pos + 1) < 0:
                new_lo = pos + SIG_LEN
        if new_lo is None:
            log.append(f"Introuvable : {m.name}")
            continue
        delta = new_lo - lo
        m.address += delta
        for ax in (m.x_axis, m.y_axis):
            if ax is not None and ax.address is not None:
                ax.address += delta
        if delta:
            log.append(f"{m.name} déplacée de {delta:+#x}")
        out.append(m)
    return out, log


def export_csv(maps: list[MapDef]) -> str:
    buf = io.StringIO()
    wr = csv.writer(buf, delimiter=";")
    wr.writerow(["nom", "categorie", "adresse", "lignes", "colonnes", "type", "endian", "facteur",
                 "offset", "unite", "axe_x_adresse", "axe_x_nature", "axe_y_adresse", "axe_y_nature",
                 "confiance"])
    for m in maps:
        wr.writerow([m.name, CATEGORIES.get(m.category, m.category), f"0x{m.address:X}", m.rows, m.cols,
                     m.dtype, m.endian, m.factor, m.offset, m.unit,
                     f"0x{m.x_axis.address:X}" if m.x_axis and m.x_axis.address is not None else "",
                     m.x_axis.kind if m.x_axis else "",
                     f"0x{m.y_axis.address:X}" if m.y_axis and m.y_axis.address is not None else "",
                     m.y_axis.kind if m.y_axis else "", m.confidence])
    return buf.getvalue()


def export_values_csv(ecu: EcuBinary, m: MapDef) -> str:
    buf = io.StringIO()
    wr = csv.writer(buf, delimiter=";")
    x = m.x_values(ecu)
    y = m.y_values(ecu)
    z = m.physical(ecu)
    wr.writerow([m.name] + [f"{v:g}" for v in x])
    for i in range(m.rows):
        wr.writerow([f"{y[i]:g}" if i < len(y) else i] + [f"{v:.4g}" for v in z[i]])
    return buf.getvalue()
