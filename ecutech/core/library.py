"""Bibliothèque de mappacks / profils ECU.

Recherche dans ecutech/library/ (livrés avec le produit) et
~/.ecutech/library/ (mappacks de l'utilisateur). Quand un fichier chargé
correspond à un mappack connu (même logiciel), les définitions exactes sont
utilisées à la place de la détection heuristique.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from . import mappack
from .binfile import EcuInfo

DIRS = [Path(__file__).resolve().parent.parent / "library", Path.home() / ".ecutech" / "library"]


def iter_packs():
    for d in DIRS:
        if not d.is_dir():
            continue
        for p in sorted(d.glob("*.ecumap")):
            try:
                yield p, mappack.load(p)
            except (ValueError, OSError):
                continue


def best_match(info: EcuInfo, min_score: float = 0.8) -> Optional[tuple[Path, dict, float]]:
    best = None
    for p, pack in iter_packs():
        s = mappack.matches(pack, info)
        if s >= min_score and (best is None or s > best[2]):
            best = (p, pack, s)
    return best


def save_to_user_library(pack: dict, name: str) -> Path:
    d = DIRS[1]
    d.mkdir(parents=True, exist_ok=True)
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in name) or "mappack"
    p = d / f"{safe}.ecumap"
    mappack.save(pack, p)
    return p
