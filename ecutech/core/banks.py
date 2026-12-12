"""Détection des « map switch » : bancs de calibration alternatifs.

Beaucoup d'ECU stockent plusieurs versions d'une même cartographie (modes de
conduite, éco/sport, antivol/valet, map1/map2…), sélectionnées par une entrée
(commodo régulateur, interrupteur, séquence d'embrayage). On repère ces bancs
par leur structure commune :

- même forme (lignes × colonnes) et même type de données,
- **axes partagés** (mêmes adresses d'axe X/Y) — signature classique d'un jeu
  de bancs commutables : plusieurs tables de données pointant vers un seul axe,
- ou tables de forme identique dont les valeurs sont très corrélées
  (duplication quasi exacte d'une calibration).

Ces groupes sont des *candidats* : la commutation réelle dépend du logiciel de
l'ECU (voir `multimap`). On repère aussi les petites tables d'index (sélecteurs).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import numpy as np

from .binfile import EcuBinary
from .maps import MapDef


@dataclass
class BankGroup:
    key: str
    kind: str                       # "shared_axis" | "duplicate"
    map_ids: list[str] = field(default_factory=list)
    rows: int = 0
    cols: int = 0
    category: str = "unknown"
    x_axis: Optional[int] = None
    y_axis: Optional[int] = None
    similarity: float = 0.0

    def to_dict(self) -> dict:
        from .maps import plain
        return plain(dict(key=self.key, kind=self.kind, map_ids=self.map_ids, rows=self.rows,
                          cols=self.cols, category=self.category, x_axis=self.x_axis, y_axis=self.y_axis,
                          similarity=round(self.similarity, 3), count=len(self.map_ids)))


def _axis_addr(m: MapDef, which: str) -> Optional[int]:
    ax = m.x_axis if which == "x" else m.y_axis
    return ax.address if ax and ax.address is not None else None


def _near_identical(va: np.ndarray, vb: np.ndarray, tol: float = 0.03) -> tuple[bool, float]:
    """Deux tables sont des bancs dupliqués si elles sont quasi identiques :
    écart quadratique moyen faible rapporté à l'amplitude (pas une simple
    corrélation — deux courbes croissantes distinctes corrèlent sans être des
    copies). Retourne (duplicata, similarité 0..1)."""
    rng = max(np.ptp(va), np.ptp(vb))
    if rng == 0:
        same = np.array_equal(va, vb)
        return same, 1.0 if same else 0.0
    rms = float(np.sqrt(np.mean((va - vb) ** 2))) / rng
    return rms <= tol, max(0.0, 1.0 - rms)


def find_alternate_banks(maps: list[MapDef], ecu: EcuBinary,
                         min_similarity: float = 0.97) -> list[BankGroup]:
    """Retourne les groupes de cartes commutables (≥ 2 membres)."""
    groups: list[BankGroup] = []
    usable = [m for m in maps if m.rows * m.cols >= 6 and m.category not in ("axis", "map_switch")]

    # 1) Bancs à axes partagés : même forme + mêmes adresses d'axes
    by_shared: dict[tuple, list[MapDef]] = {}
    for m in usable:
        xa, ya = _axis_addr(m, "x"), _axis_addr(m, "y")
        if xa is None and ya is None:
            continue
        by_shared.setdefault((m.rows, m.cols, m.dtype, xa, ya), []).append(m)
    claimed: set[str] = set()
    for (rows, cols, _dt, xa, ya), group in by_shared.items():
        if len({m.address for m in group}) < 2:
            continue
        g = BankGroup(key=f"axes@{xa}/{ya}", kind="shared_axis", rows=rows, cols=cols,
                      category=max((m.category for m in group), key=lambda c: c != "unknown"),
                      x_axis=xa, y_axis=ya, map_ids=[m.id for m in group], similarity=1.0)
        groups.append(g)
        claimed.update(g.map_ids)

    # 2) Tables dupliquées (valeurs très corrélées), hors groupes déjà trouvés
    by_shape: dict[tuple, list[MapDef]] = {}
    for m in usable:
        if m.id in claimed:
            continue
        by_shape.setdefault((m.rows, m.cols, m.dtype), []).append(m)
    for shape, group in by_shape.items():
        if len(group) < 2:
            continue
        vals = {m.id: m.raw(ecu).astype(float).ravel() for m in group}
        used: set[str] = set()
        for i, a in enumerate(group):
            if a.id in used:
                continue
            cluster = [a]
            va = vals[a.id]
            for b in group[i + 1:]:
                if b.id in used:
                    continue
                vb = vals[b.id]
                dup, sim = _near_identical(va, vb, tol=1.0 - min_similarity)
                if dup:
                    cluster.append(b)
                    used.add(b.id)
            if len(cluster) >= 2:
                used.add(a.id)
                groups.append(BankGroup(
                    key=f"dup@0x{a.address:X}", kind="duplicate", rows=shape[0], cols=shape[1],
                    category=max((m.category for m in cluster), key=lambda c: c != "unknown"),
                    map_ids=[m.id for m in cluster], similarity=min_similarity))
    groups.sort(key=lambda g: -len(g.map_ids))
    return groups


def find_selectors(maps: list[MapDef]) -> list[MapDef]:
    """Cartes déjà marquées comme sélecteurs de cartographie."""
    return [m for m in maps if m.category == "map_switch"]
