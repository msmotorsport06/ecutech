"""Projet ECUTech : fichier + cartographies + historique (annuler) + journal.

Sauvegarde `.ecuproj` (zip) : original.bin, current.bin, project.json.
"""
from __future__ import annotations

import io
import json
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .binfile import EcuBinary, EcuInfo
from .checksum import ChecksumBlock, blocks_from_dicts, correct_all, autodetect
from .classifier import MapClassifier
from .finder import MapFinder
from .maps import MapDef
from . import mappack

MAX_UNDO = 40


@dataclass
class HistoryEntry:
    label: str
    snapshot: bytes
    at: float = field(default_factory=time.time)


class Project:
    def __init__(self, ecu: EcuBinary, name: str = ""):
        self.id = uuid.uuid4().hex[:12]
        self.ecu = ecu
        self.name = name or ecu.name
        self.info: EcuInfo = ecu.identify()
        self.fuel = self.info.fuel
        self.maps: list[MapDef] = []
        self.checksums: list[ChecksumBlock] = []
        self.undo_stack: list[HistoryEntry] = []
        self.redo_stack: list[HistoryEntry] = []
        self.journal: list[dict] = []
        self.multimap: Optional[dict] = None   # profil de commutation interne (via mappack)
        self.banks: list = []                  # groupes de bancs détectés (map switch)
        self.created = time.time()

    @classmethod
    def from_file(cls, path: str | Path) -> "Project":
        return cls(EcuBinary.load(path))

    # ------------------------------------------------------------- analyse
    def scan(self, deep: bool = True, min_confidence: float = 0.45, keep_user: bool = True,
             progress=None, thorough: bool = False) -> list[MapDef]:
        found = MapFinder(self.ecu, progress=progress).find(deep=deep, min_confidence=min_confidence,
                                                            thorough=thorough)
        MapClassifier(self.ecu, self.fuel).classify_all(found)
        if keep_user:
            kept = [m for m in self.maps if m.source in ("user", "mappack", "ai")]
            spans = [m.span() for m in kept]
            found = [m for m in found if not any(m.span()[0] < b and a < m.span()[1] for a, b in spans)]
            self.maps = sorted(kept + found, key=lambda m: m.address)
        else:
            self.maps = found
        if not self.checksums:
            self.checksums = autodetect(self.ecu)
        self.detect_banks()
        self.log("scan", f"{len(self.maps)} cartographies détectées, {len(self.banks)} groupe(s) de bancs")
        return self.maps

    def detect_banks(self) -> list:
        from .banks import find_alternate_banks
        self.banks = find_alternate_banks(self.maps, self.ecu)
        return self.banks

    def apply_mappack(self, pack: dict, relocate: bool = True) -> list[str]:
        if relocate:
            maps, log = mappack.relocate(pack, self.ecu)
        else:
            maps, log = mappack.maps_from_pack(pack), []
        self.maps = sorted(maps, key=lambda m: m.address)
        if pack.get("checksums"):
            self.checksums = blocks_from_dicts(pack["checksums"])
        if pack.get("multimap"):
            self.multimap = pack["multimap"]
        self.detect_banks()
        self.log("mappack", f"Mappack « {pack.get('name', '')} » appliqué ({len(maps)} cartes)")
        return log

    def export_mappack(self, name: str = "") -> dict:
        return mappack.build(self.ecu, self.info, self.maps, self.checksums, name, self.multimap)

    # ------------------------------------------------------------- cartes
    def get_map(self, map_id: str) -> Optional[MapDef]:
        return next((m for m in self.maps if m.id == map_id), None)

    def update_map(self, map_id: str, changes: dict) -> MapDef:
        m = self.get_map(map_id)
        if m is None:
            raise KeyError(map_id)
        allowed = {"name", "category", "unit", "factor", "offset", "dtype", "endian", "rows", "cols",
                   "address", "notes"}
        for k, v in changes.items():
            if k in allowed:
                setattr(m, k, type(getattr(m, k))(v) if getattr(m, k) is not None else v)
        for axis_key in ("x_axis", "y_axis"):
            if axis_key in changes and changes[axis_key] and getattr(m, axis_key):
                ax = getattr(m, axis_key)
                for k in ("kind", "unit", "factor", "offset"):
                    if k in changes[axis_key]:
                        setattr(ax, k, type(getattr(ax, k))(changes[axis_key][k]))
        m.source = "user"
        m.confidence = max(m.confidence, 0.99)
        return m

    def add_map(self, m: MapDef) -> MapDef:
        m.source = "user"
        self.maps.append(m)
        self.maps.sort(key=lambda x: x.address)
        return m

    def delete_map(self, map_id: str) -> None:
        self.maps = [m for m in self.maps if m.id != map_id]

    # ------------------------------------------------------- historique
    def checkpoint(self, label: str) -> None:
        self.undo_stack.append(HistoryEntry(label, bytes(self.ecu.data)))
        self.undo_stack = self.undo_stack[-MAX_UNDO:]
        self.redo_stack.clear()

    def undo(self) -> Optional[str]:
        if not self.undo_stack:
            return None
        e = self.undo_stack.pop()
        self.redo_stack.append(HistoryEntry(e.label, bytes(self.ecu.data)))
        self.ecu.data = bytearray(e.snapshot)
        self.log("undo", e.label)
        return e.label

    def redo(self) -> Optional[str]:
        if not self.redo_stack:
            return None
        e = self.redo_stack.pop()
        self.undo_stack.append(HistoryEntry(e.label, bytes(self.ecu.data)))
        self.ecu.data = bytearray(e.snapshot)
        self.log("redo", e.label)
        return e.label

    def reset(self) -> None:
        self.checkpoint("Avant retour à l'origine")
        self.ecu.data = bytearray(self.ecu.original)
        self.log("reset", "Retour au fichier d'origine")

    def log(self, kind: str, text: str, **extra) -> None:
        self.journal.append(dict(at=time.time(), kind=kind, text=text, **extra))

    # ------------------------------------------------------------ sortie
    def build_output(self, fix_checksums: bool = True) -> tuple[bytes, dict]:
        out = EcuBinary(bytes(self.ecu.data), self.ecu.name)
        out.original = self.ecu.original
        report = {"corrected": 0, "blocks": [], "warnings": []}
        if fix_checksums:
            rep = correct_all(out, self.checksums, self.info.family)
            report = dict(corrected=rep.corrected, blocks=rep.blocks, warnings=rep.warnings)
        return bytes(out.data), report

    def diff(self) -> list[dict]:
        out = []
        for a, b in self.ecu.changed_ranges():
            owners = [m.name for m in self.maps if m.address < b and a < m.end]
            out.append(dict(start=a, end=b, length=b - a, maps=owners))
        return out

    # --------------------------------------------------------- persistance
    def to_json(self) -> dict:
        return dict(id=self.id, name=self.name, fuel=self.fuel, info=self.info.to_dict(),
                    maps=[m.to_dict() for m in self.maps], checksums=[c.to_dict() for c in self.checksums],
                    multimap=self.multimap, journal=self.journal, created=self.created)

    def save(self, path: str | Path) -> None:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("original.bin", self.ecu.original)
            z.writestr("current.bin", bytes(self.ecu.data))
            z.writestr("project.json", json.dumps(self.to_json(), ensure_ascii=False, indent=1))
        Path(path).write_bytes(buf.getvalue())

    @classmethod
    def load(cls, path: str | Path) -> "Project":
        with zipfile.ZipFile(path) as z:
            original = z.read("original.bin")
            current = z.read("current.bin")
            meta = json.loads(z.read("project.json"))
        ecu = EcuBinary(original, meta.get("name", "ecu.bin"))
        ecu.data = bytearray(current)
        p = cls(ecu, meta.get("name", ""))
        p.id = meta.get("id", p.id)
        p.fuel = meta.get("fuel", p.fuel)
        p.maps = [MapDef.from_dict(d) for d in meta.get("maps", [])]
        p.checksums = blocks_from_dicts(meta.get("checksums"))
        p.multimap = meta.get("multimap")
        p.journal = meta.get("journal", [])
        p.detect_banks()
        return p
