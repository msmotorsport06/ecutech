"""Détection automatique de cartographies dans un binaire ECU.

Stratégies (de la plus fiable à la plus heuristique) :

1. **En-tête intégré** : [nx][ny][axe X][axe Y][données] (Kennfeld type Bosch),
   en 16 bits ou 8 bits, données 8/16 bits signées ou non, deux orientations.
2. **Courbes à en-tête** : [n][axe][données].
3. **Scan aveugle** (deep scan) : recherche de régions « lisses » dont la
   structure périodique révèle une table ; recherche ensuite des axes
   croissants situés juste avant.

Chaque candidat reçoit un score de confiance basé sur la régularité des
données (rugosité de 2e ordre) et la plausibilité des axes.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional

import numpy as np

from .binfile import EcuBinary, dtype_size
from .maps import Axis, MapDef

MIN_AXIS = 3
MAX_AXIS = 40


def roughness(z: np.ndarray) -> float:
    """Rugosité normalisée (0 = parfaitement lisse, ~1.7 = bruit aléatoire).

    Ratio moyenne |Δ²| / moyenne |Δ| dans chaque direction exploitable.
    Retourne inf pour une table constante."""
    z = np.asarray(z, dtype=float)
    rng = float(np.ptp(z)) if z.size else 0.0
    if rng == 0:
        return float("inf")
    vals = []
    for axis in (0, 1):
        if z.ndim < 2 and axis == 1:
            break
        if z.shape[axis] < 3:
            continue
        d1 = np.abs(np.diff(z, axis=axis)).mean()
        d2 = np.abs(np.diff(z, n=2, axis=axis)).mean()
        vals.append(d2 / (d1 + rng * 1e-3))
    if not vals:
        return float("inf")
    return float(np.mean(vals))


def jump_ratio(z: np.ndarray) -> float:
    """Plus grand saut entre cellules voisines rapporté à l'amplitude."""
    z = np.asarray(z, dtype=float)
    rng = float(np.ptp(z))
    if rng == 0:
        return 0.0
    m = 0.0
    for axis in range(z.ndim):
        if z.shape[axis] >= 2:
            m = max(m, float(np.abs(np.diff(z, axis=axis)).max()))
    return m / rng


def increasing_runs(w: np.ndarray) -> np.ndarray:
    """run[i] = nombre de pas strictement croissants consécutifs à partir de i."""
    n = len(w)
    if n == 0:
        return np.zeros(0, dtype=np.int64)
    inc = np.zeros(n, dtype=bool)
    inc[:-1] = w[1:].astype(np.int64) > w[:-1].astype(np.int64)
    false_pos = np.flatnonzero(~inc)
    idx = np.searchsorted(false_pos, np.arange(n))
    nxt = false_pos[np.minimum(idx, len(false_pos) - 1)]
    return (nxt - np.arange(n)).astype(np.int64)


def axis_plausible(vals: np.ndarray) -> float:
    """Score 0..1 de plausibilité d'un axe strictement croissant."""
    v = vals.astype(float)
    if len(v) < 2:
        return 0.0
    steps = np.diff(v)
    if np.any(steps <= 0):
        return 0.0
    # Les axes ont des pas « réguliers » (ratio max/min des pas limité)
    ratio = steps.max() / max(steps.min(), 1e-9)
    s = 1.0
    if ratio > 60:
        s -= 0.5
    elif ratio > 20:
        s -= 0.25
    # Pénalise les séquences +1 (compteurs / index / code)
    if np.all(steps == 1):
        s -= 0.45
    return max(0.0, s)


@dataclass
class _Candidate:
    mapdef: MapDef
    score: float


class MapFinder:
    def __init__(self, ecu: EcuBinary, endian: Optional[str] = None,
                 progress: Optional[Callable[[str, float], None]] = None):
        self.ecu = ecu
        self.endian = endian or ecu.guess_endianness()
        self.progress = progress or (lambda msg, pct: None)
        self.thorough = False
        self.max_axis = MAX_AXIS

    # ------------------------------------------------------------------ public
    def find(self, deep: bool = True, min_confidence: float = 0.45,
             thorough: bool = False) -> list[MapDef]:
        """Détecte les cartographies.

        thorough=True : mode exhaustif — plages d'axes élargies, scan aveugle
        8 et 16 bits, segments plus courts et seuil de confiance abaissé, pour
        remonter un maximum de tables (y compris non identifiées). Plus lent et
        avec davantage de candidats incertains ; à filtrer ensuite par la
        confiance ou l'assistant IA.
        """
        self.thorough = thorough
        self.max_axis = 96 if thorough else MAX_AXIS
        if thorough and min_confidence >= 0.45:
            min_confidence = 0.3
        cands: list[_Candidate] = []
        self.progress("Recherche des cartographies à en-tête 16 bits", 0.05)
        for align in (0, 1):
            cands += self._scan_headers(word=2, align=align)
        self.progress("Recherche des cartographies à en-tête 8 bits", 0.35)
        cands += self._scan_headers(word=1, align=0)
        if deep or thorough:
            self.progress("Scan profond des tables sans en-tête", 0.55)
            cands += self._scan_blind(word=2)
            if thorough:
                self.progress("Scan profond des tables 8 bits", 0.72)
                cands += self._scan_blind(word=1)
        self.progress("Fusion et dédoublonnage", 0.9)
        maps = self._select(cands, min_confidence)
        maps.sort(key=lambda m: m.address)
        for i, m in enumerate(maps):
            if not m.name:
                m.name = f"Map_{i + 1:03d}_0x{m.address:06X}"
        self.progress("Terminé", 1.0)
        return maps

    # ------------------------------------------------------------ en-têtes
    def _scan_headers(self, word: int, align: int) -> list[_Candidate]:
        dtype = "u16" if word == 2 else "u8"
        if word == 1 and align:
            return []
        w = self.ecu.words(dtype, self.endian, align=align).astype(np.int64)
        n = len(w)
        if n < 16:
            return []
        run = increasing_runs(w)
        out: list[_Candidate] = []
        is_dim = (w >= MIN_AXIS) & (w <= self.max_axis)

        # --- Cartes 3D : [nx][ny][X][Y][Z]
        idx = np.flatnonzero(is_dim[:-1] & is_dim[1:])
        for i in idx:
            nx, ny = int(w[i]), int(w[i + 1])
            xs = i + 2
            ys = xs + nx
            ds = ys + ny
            if ds + 1 >= n:
                continue
            if run[xs] < nx - 1 or run[ys] < ny - 1:
                continue
            xv, yv = w[xs:xs + nx], w[ys:ys + ny]
            ax_score = min(axis_plausible(xv), axis_plausible(yv))
            if ax_score <= 0.2:
                continue
            data_byte = align + ds * word
            best = self._best_table(data_byte, ny, nx, allow_8bit=(word == 2))
            if best is None:
                continue
            md, rough = best
            x_axis = Axis(address=align + xs * word, length=nx, dtype=dtype, endian=self.endian)
            y_axis = Axis(address=align + ys * word, length=ny, dtype=dtype, endian=self.endian)
            if md.layout.endswith("T"):
                # Données stockées colonne par colonne : on décrit la table telle
                # qu'elle est en mémoire (rows=nx, cols=ny) et on échange les axes.
                md.rows, md.cols = nx, ny
                md.x_axis, md.y_axis = y_axis, x_axis
            else:
                md.x_axis, md.y_axis = x_axis, y_axis
            md.layout = f"header{word * 8}:" + md.layout
            md.notes = f"En-tête nx={nx} ny={ny} à 0x{align + i * word:X}"
            score = self._confidence(rough, ax_score, md, header=True)
            out.append(_Candidate(md, score))

        # --- Courbes 2D : [n][X][Y]
        idx = np.flatnonzero(is_dim)
        for i in idx:
            nx = int(w[i])
            xs = i + 1
            ds = xs + nx
            if ds + nx >= n or run[xs] < nx - 1:
                continue
            xv = w[xs:xs + nx]
            ax_score = axis_plausible(xv)
            min_len = 6 if word == 1 else 4
            if ax_score <= 0.3 or nx < min_len:
                continue
            data_byte = align + ds * word
            best = self._best_table(data_byte, 1, nx, allow_8bit=(word == 2), curve=True)
            if best is None:
                continue
            md, rough = best
            md.x_axis = Axis(address=align + xs * word, length=nx, dtype=dtype, endian=self.endian)
            md.layout = f"curve{word * 8}:" + md.layout
            md.notes = f"Courbe n={nx} à 0x{align + i * word:X}"
            score = self._confidence(rough, ax_score, md, header=True) - 0.1 - (0.1 if nx < 6 else 0)
            out.append(_Candidate(md, score))
        return out

    def _best_table(self, byte_addr: int, rows: int, cols: int, allow_8bit: bool = True,
                    curve: bool = False) -> Optional[tuple[MapDef, float]]:
        best: Optional[tuple[MapDef, float]] = None
        types = ["u16", "s16"] + (["u8", "s8"] if allow_8bit else [])
        if not allow_8bit:  # en-tête 8 bits : données 8 bits (ou 16 bits)
            types = ["u8", "s8", "u16", "s16"]
        count = rows * cols
        for dt in types:
            size = dtype_size(dt)
            if byte_addr + count * size > len(self.ecu):
                continue
            try:
                raw = self.ecu.read_array(byte_addr, count, dt, self.endian).astype(float)
            except ValueError:
                continue
            if self._is_filler(raw):
                continue
            layouts = [("rowmajor", raw.reshape(rows, cols))]
            if not curve and rows > 1:
                layouts.append(("colmajorT", raw.reshape(cols, rows).T))
            for name, z in layouts:
                if curve:
                    r = roughness(z.ravel())
                    if r == float("inf"):
                        # Courbe constante non nulle : plausible (limiteur)
                        v = z.ravel()[0]
                        if v == 0 or (dt.startswith("u") and v >= (255 if size == 1 else 65535)):
                            continue
                        r = 0.35
                else:
                    r = roughness(z)
                if r == float("inf") or r > 0.9:
                    continue
                if not curve and jump_ratio(z) > 0.75:
                    continue
                # Préférence au non signé et au 16 bits à rugosité égale
                penalty = (0.02 if dt.startswith("s") else 0) + (0.01 if size == 1 else 0)
                rr = r + penalty
                if best is None or rr < best[1]:
                    md = MapDef(address=byte_addr, rows=rows, cols=cols, dtype=dt, endian=self.endian,
                                layout=name)
                    best = (md, rr)
        return best

    @staticmethod
    def _is_filler(raw: np.ndarray) -> bool:
        u = np.unique(raw)
        return len(u) <= 1 and (u.size == 0 or u[0] in (0, 255, 65535, -1))

    @staticmethod
    def _confidence(rough: float, ax_score: float, md: MapDef, header: bool) -> float:
        smooth = max(0.0, 1.0 - rough / 0.9)
        size_bonus = min(0.15, (md.rows * md.cols) / 400)
        base = 0.35 if header else 0.2
        return float(min(1.0, base + 0.35 * smooth + 0.25 * ax_score + size_bonus))

    # ------------------------------------------------------------ scan aveugle
    def _scan_blind(self, word: int = 2) -> list[_Candidate]:
        dtype = "u16" if word == 2 else "u8"
        full = 0xFFFF if word == 2 else 0xFF
        min_len = 16 if self.thorough else 24
        out: list[_Candidate] = []
        aligns = (0, 1) if word == 2 else (0,)
        for align in aligns:
            w = self.ecu.words(dtype, self.endian, align=align).astype(np.int64)
            if len(w) < 32:
                continue
            d = np.abs(np.diff(w))
            mag = np.maximum(np.abs(w[:-1]), np.abs(w[1:]))
            tol_frac = 0.26 if self.thorough else 0.18
            floor = 4 if word == 1 else 8
            smooth = (d <= np.maximum(floor, mag * tol_frac)) & (mag > 0) & (mag < full)
            # Tolère des ruptures isolées (changement de ligne)
            tol = smooth.copy()
            tol[1:-1] |= smooth[:-2] & smooth[2:]
            # Segments
            edges = np.diff(np.concatenate(([0], tol.astype(np.int8), [0])))
            starts = np.flatnonzero(edges == 1)
            ends = np.flatnonzero(edges == -1)
            for s, e in zip(starts, ends):
                L = e - s + 1
                if L < min_len or L > 4096:
                    continue
                seg = w[s:s + L].astype(float)
                if np.ptp(seg) == 0:
                    continue
                cand = self._fit_table(seg)
                if cand is None:
                    continue
                off, cols, rows, r = cand
                byte_addr = align + (s + off) * word
                md = MapDef(address=byte_addr, rows=rows, cols=cols, dtype=dtype, endian=self.endian,
                            layout=f"blind{word * 8}")
                self._attach_axes(md, w, s + off, align, word)
                ax_score = 0.0
                if md.x_axis and md.x_axis.address is not None:
                    ax_score += 0.5
                if md.y_axis and md.y_axis.address is not None:
                    ax_score += 0.5
                score = self._confidence(r, ax_score, md, header=False)
                if word == 1:
                    score -= 0.05
                md.notes = "Table détectée par scan profond"
                out.append(_Candidate(md, score))
        return out

    def _fit_table(self, seg: np.ndarray) -> Optional[tuple[int, int, int, float]]:
        """Retourne (décalage, colonnes, lignes, rugosité) du meilleur découpage."""
        best = None
        L = len(seg)
        max_off = min(48, L - 9)
        for off in range(0, max(0, max_off) + 1):
            rest = L - off
            for cols in range(3, min(self.max_axis, rest // 3) + 1):
                rows = rest // cols
                if rows < 3 or rows > self.max_axis:
                    continue
                z = seg[off:off + rows * cols].reshape(rows, cols)
                r = roughness(z)
                if r == float("inf"):
                    continue
                # Pénalise les découpages qui laissent beaucoup de reste
                r_adj = r + 0.3 * (L - rows * cols) / L
                if best is None or r_adj < best[3]:
                    best = (off, cols, rows, r_adj)
        if best is None or best[3] > 0.55:
            return None
        return best

    def _attach_axes(self, md: MapDef, w: np.ndarray, start_word: int, align: int, word: int = 2) -> None:
        """Cherche juste avant la table deux séquences croissantes de longueur
        cols et rows (ordre X puis Y, ou Y puis X)."""
        dtype = "u16" if word == 2 else "u8"
        lo = max(0, start_word - (md.cols + md.rows + 4))
        window = w[lo:start_word]
        if len(window) < md.cols:
            return
        run = increasing_runs(window)
        def found(length: int, end_at: int) -> Optional[int]:
            p = end_at - length
            if p >= 0 and run[p] >= length - 1 and axis_plausible(window[p:p + length]) > 0.3:
                return p
            return None
        n = len(window)
        # Ordre X, Y
        py = found(md.rows, n)
        px = found(md.cols, py) if py is not None else None
        if px is not None and py is not None:
            md.x_axis = Axis(address=align + (lo + px) * word, length=md.cols, dtype=dtype, endian=self.endian)
            md.y_axis = Axis(address=align + (lo + py) * word, length=md.rows, dtype=dtype, endian=self.endian)
            return
        px = found(md.cols, n)
        if px is not None:
            md.x_axis = Axis(address=align + (lo + px) * word, length=md.cols, dtype=dtype, endian=self.endian)

    # ------------------------------------------------------------- sélection
    @staticmethod
    def _select(cands: list[_Candidate], min_conf: float) -> list[MapDef]:
        cands = [c for c in cands if c.score >= min_conf]
        # Les tables 2D/3D larges d'abord, puis par score
        cands.sort(key=lambda c: (c.score + 0.02 * min(c.mapdef.rows, 8)), reverse=True)
        taken: list[tuple[int, int]] = []
        result = []
        for c in cands:
            lo, hi = c.mapdef.span()
            if any(lo < b and a < hi for a, b in taken):
                continue
            c.mapdef.confidence = round(c.score, 3)
            taken.append((lo, hi))
            result.append(c.mapdef)
        return result
