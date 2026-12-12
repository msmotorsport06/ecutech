"""Classification heuristique des cartographies détectées.

Pour chaque carte on interprète les axes (régime, charge, température...)
en essayant les facteurs de conversion usuels des grandes familles d'ECU,
puis on teste des hypothèses de catégorie (allumage, turbo, limiteurs...)
sur les valeurs de la table et ses tendances.

Le résultat est une proposition : catégorie, nom, facteur/offset/unité, et
une confiance. Les profils ECU (mappacks de référence) et l'assistant IA
peuvent ensuite confirmer ou corriger.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import numpy as np

from .binfile import EcuBinary
from .maps import Axis, MapDef, CATEGORIES, AXIS_KINDS


@dataclass
class AxisGuess:
    kind: str
    factor: float
    offset: float
    unit: str
    score: float


# (kind, unit, [(factor, offset)], first_range, last_range)
AXIS_RULES = [
    ("rpm", "tr/min", [(1, 0), (0.25, 0), (0.5, 0), (40, 0), (50, 0), (32, 0), (10, 0), (0.125, 0)],
     (0, 1600), (2500, 9500)),
    ("temperature", "°C", [(0.1, -40), (0.75, -48), (1, -40), (1, -48), (0.1, -273.15), (1, -273), (1, 0)],
     (-45, 45), (40, 160)),
    ("load", "%", [(0.0234375, 0), (0.01, 0), (0.1, 0), (0.75, 0), (0.390625, 0), (1, 0)],
     (0, 80), (15, 400)),
    ("pedal", "%", [(0.01220703125, 0), (0.01, 0), (0.1, 0), (0.390625, 0), (1, 0)],
     (0, 10), (90, 100.5)),
    ("pressure", "hPa", [(1, 0), (0.1, 0), (10, 0), (0.0390625, 0)],
     (0, 1300), (1500, 4000)),
    ("iq", "mg/cp", [(0.01, 0), (0.1, 0), (1, 0)],
     (0, 10), (30, 120)),
    ("speed", "km/h", [(0.01, 0), (0.1, 0), (1, 0), (0.0078125, 0)],
     (0, 30), (120, 330)),
]


def guess_axis(raw: np.ndarray) -> list[AxisGuess]:
    out = []
    if raw is None or len(raw) < 2:
        return out
    for kind, unit, conv, (f0, f1), (l0, l1) in AXIS_RULES:
        best = None
        for factor, offset in conv:
            v = raw * factor + offset
            if f0 <= v[0] <= f1 and l0 <= v[-1] <= l1:
                # Préfère les facteurs donnant des pas « ronds »
                steps = np.diff(v)
                roundness = np.mean(np.isclose(steps % 50, 0) | np.isclose(steps % 50, 50)) if kind == "rpm" \
                    else np.mean(np.isclose(steps, np.round(steps), atol=0.05))
                score = 0.6 + 0.3 * roundness + (0.1 if factor == 1 and offset == 0 else 0)
                if best is None or score > best.score:
                    best = AxisGuess(kind, factor, offset, unit, score)
        if best:
            out.append(best)
    # Les régimes sont les plus discriminants ; la pédale prime sur la charge si max ≈ 100
    prio = {"rpm": 0.12, "temperature": 0.05, "pedal": 0.04, "pressure": 0.02}
    out.sort(key=lambda g: g.score + prio.get(g.kind, 0), reverse=True)
    return out


@dataclass
class Hypothesis:
    category: str
    name: str
    factor: float
    offset: float
    unit: str
    score: float
    reasons: list[str] = field(default_factory=list)


def _trend(z: np.ndarray, axis: int) -> float:
    """Tendance moyenne (-1..1) le long d'un axe : signe des différences."""
    if z.shape[axis] < 2:
        return 0.0
    d = np.diff(z, axis=axis)
    return float(np.mean(np.sign(d)))


def _in(v: np.ndarray, lo: float, hi: float, frac: float = 1.0) -> bool:
    return float(np.mean((v >= lo) & (v <= hi))) >= frac


class MapClassifier:
    def __init__(self, ecu: EcuBinary, fuel: str = "unknown"):
        self.ecu = ecu
        self.fuel = fuel

    def classify_all(self, maps: list[MapDef], overwrite_user: bool = False) -> list[MapDef]:
        for m in maps:
            if m.source in ("user", "mappack") and not overwrite_user:
                continue
            self.classify(m)
        self._disambiguate(maps)
        for m in maps:
            if m.source in ("user", "mappack") and not overwrite_user:
                continue
            if m.category == "unknown":
                self._label_generic(m)
        return maps

    # ------------------------------------- nommage garanti des cartes restantes
    def _label_generic(self, m: MapDef) -> None:
        """Donne à toute carte non catégorisée une catégorie structurelle et un
        nom descriptif, pour qu'aucune carte ne reste anonyme."""
        raw = m.raw(self.ecu)
        flat = raw.ravel()
        xk = m.x_axis.kind if m.x_axis else "unknown"
        yk = m.y_axis.kind if m.y_axis else "unknown"
        # Sélecteur de cartographie : petite table d'entiers 0..7
        uniq = np.unique(flat)
        if (flat.min() >= 0 and flat.max() <= 7 and len(uniq) <= 8 and m.rows * m.cols <= 64
                and np.allclose(flat, np.round(flat))):
            m.category = "map_switch"
            m.name = m.name if not m.name.startswith("Map_") else "Sélecteur de cartographie"
            m.notes = (m.notes + " | " if m.notes else "") + "petits index 0..7 (candidat map switch)"
            m.confidence = max(m.confidence, 0.4)
            return
        # Axe pur (strictement croissant) mal rattaché
        if m.dims <= 1 and len(flat) >= 3 and np.all(np.diff(flat) > 0):
            m.category = "axis"
            m.name = m.name if not m.name.startswith("Map_") else "Axe / échelle"
            return
        # Nom descriptif à partir des natures d'axes
        if m.dims == 2 and (xk != "unknown" or yk != "unknown"):
            yl = AXIS_KINDS.get(yk, ("?",))[0]
            xl = AXIS_KINDS.get(xk, ("?",))[0]
            m.name = f"Table {yl}×{xl} (non catégorisée)"
        elif m.dims == 1 and xk != "unknown":
            m.name = f"Courbe selon {AXIS_KINDS.get(xk, ('?',))[0]} (non catégorisée)"
        else:
            m.name = f"Table {m.rows}×{m.cols} (non catégorisée)"
        m.notes = (m.notes + " | " if m.notes else "") + "caractérisée par ses axes, catégorie à confirmer"

    # ------------------------------------------------------------------ axes
    @staticmethod
    def _set_axis(ax: Optional[Axis], g: Optional[AxisGuess]) -> Optional[AxisGuess]:
        if ax is None:
            return None
        if g is None:
            ax.kind, ax.factor, ax.offset, ax.unit = "unknown", 1.0, 0.0, ""
        else:
            ax.kind, ax.factor, ax.offset, ax.unit = g.kind, g.factor, g.offset, g.unit
        return g

    def _guesses(self, ax: Optional[Axis]) -> list[AxisGuess]:
        if ax is None or ax.address is None:
            return []
        return guess_axis(ax.raw(self.ecu))

    def _assign_axes(self, m: MapDef) -> tuple[Optional[AxisGuess], Optional[AxisGuess]]:
        """Choisit l'interprétation des deux axes en imposant des natures
        différentes (une carte n'a pas deux axes « régime »)."""
        lx, ly = self._guesses(m.x_axis), self._guesses(m.y_axis)
        if not lx or not ly:
            return self._set_axis(m.x_axis, lx[0] if lx else None), \
                self._set_axis(m.y_axis, ly[0] if ly else None)
        prio = {"rpm": 0.12, "temperature": 0.05, "pedal": 0.04, "pressure": 0.02}
        if self.fuel == "diesel":
            prio["iq"] = 0.03  # en diesel, un axe 0..60 est plus souvent une quantité injectée
        best, best_s = (lx[0], ly[0]), -1.0
        for a in lx:
            for b in ly:
                if a.kind == b.kind:
                    continue
                sc = a.score + b.score + prio.get(a.kind, 0) + prio.get(b.kind, 0)
                if sc > best_s:
                    best, best_s = (a, b), sc
        return self._set_axis(m.x_axis, best[0]), self._set_axis(m.y_axis, best[1])

    # ------------------------------------------------------------- hypothèses
    def classify(self, m: MapDef) -> MapDef:
        gx, gy = self._assign_axes(m)
        raw = m.raw(self.ecu)
        kinds = {gx.kind if gx else "none", gy.kind if gy else "none"}
        # Pour les tests de tendance : z orienté [Y, X]
        hyps: list[Hypothesis] = []
        size8 = m.dtype in ("u8", "s8")

        def test(cat, name, convs, lo, hi, unit, base, extra=None, frac=0.97):
            for ci, (f, o) in enumerate(convs):
                v = raw * f + o
                if m.dims <= 1:
                    v = v.ravel()
                if _in(v, lo, hi, frac):
                    s = base - 0.1 * ci  # préfère les conversions usuelles
                    reasons = [f"valeurs {v.min():.4g}..{v.max():.4g} {unit} plausibles"]
                    if extra:
                        bonus, why = extra(v)
                        s += bonus
                        if why:
                            reasons.append(why)
                    hyps.append(Hypothesis(cat, name, f, o, unit, s, reasons))
                    return

        def load_axis_index():
            if gy and gy.kind in ("load", "pedal", "pressure", "iq"):
                return 0
            if gx and gx.kind in ("load", "pedal", "pressure", "iq"):
                return 1
            return None

        li = load_axis_index()
        has_rpm = "rpm" in kinds

        if m.dims == 2 and has_rpm and li is not None:
            load_kind = (gy if li == 0 else gx).kind
            load_ax = m.y_axis if li == 0 else m.x_axis
            load_phys = load_ax.physical(self.ecu) if load_ax else np.array([0])

            def ign_extra(v):
                t = _trend(v, li)
                return (0.25 if t < -0.2 else -0.2), f"tendance charge {t:+.2f}"
            ign_conv = [(0.75, 0), (0.375, 0), (0.1, 0), (0.0234375, 0), (0.75, -48)] if size8 or True else []
            if load_kind in ("load", "pressure"):
                if load_phys.max() <= 40:
                    test("ignition_overrun", "Allumage en décélération", ign_conv, -30, 30, "°V", 0.55,
                         lambda v: ((0.25 if v.min() < 0 else 0.0), "zone faible charge"))
                else:
                    test("ignition", "Avance à l'allumage", ign_conv, -15, 60, "°V", 0.5, ign_extra)

                def rising(v):
                    t = _trend(v, li)
                    return (0.2 if t > 0.2 else -0.3), f"croît avec la charge ({t:+.2f})"
                test("boost_target", "Consigne pression turbo", [(1, 0), (0.1, 0), (0.0390625 * 10, 0)],
                     800, 3600, "hPa", 0.45,
                     lambda v: ((0.3 if v.max() > 1300 and _trend(v, li) > 0 else -0.3), "pression > atmo"))
                test("lambda_target", "Consigne lambda", [(1 / 4096, 0), (1 / 32768, 0), (0.0078125, 0), (0.001, 0),
                                                         (1 / 1024, 0)], 0.6, 1.25, "λ", 0.55,
                     lambda v: ((0.25 if np.ptp(v) < 0.4 else -0.2), "plage de richesse"))
            if self.fuel != "diesel" and load_kind in ("load", "pressure") and load_phys.max() > 40:
                test("injection", "Quantité de carburant injectée", [(0.01, 0), (0.1, 0)], 0, 150, "mg/cp", 0.45,
                     lambda v: ((0.25 if _trend(v, li) > 0.3 else -0.3), "carburant croît avec la charge"))
            if load_kind == "pedal":
                test("driver_wish", "Volonté conducteur", [(0.01, 0), (0.1, 0), (1, 0)], 0, 120,
                     "mg/cp" if self.fuel == "diesel" else "Nm", 0.55,
                     lambda v: ((0.3 if _trend(v, li) > 0.3 else -0.3), "croît avec la pédale"))
            if load_kind == "pressure" and self.fuel != "petrol":
                test("smoke_limiter", "Limiteur de fumée", [(0.01, 0), (0.1, 0)], 0, 120, "mg/cp", 0.5,
                     lambda v: ((0.35 if _trend(v, li) > 0.3 else -0.3), "IQ croît avec l'air"))
            if load_kind == "iq":
                test("boost_target", "Consigne pression turbo", [(1, 0), (0.1, 0)], 800, 3600, "hPa", 0.55,
                     lambda v: ((0.3 if _trend(v, li) > 0.2 else -0.3), "pression croît avec IQ"))
                test("rail_pressure", "Consigne pression rail", [(0.1, 0), (1, 0)], 150, 2700, "bar", 0.45,
                     lambda v: ((0.2 if _trend(v, li) > 0.2 else -0.3), ""))
            if self.fuel == "diesel" and load_kind in ("load", "iq"):
                test("injection", "Quantité injectée", [(0.01, 0), (0.1, 0)], 0, 120, "mg/cp", 0.4,
                     lambda v: ((0.2 if _trend(v, li) > 0.3 else -0.3), ""))
            # VVT / calage distribution : angles -40..+70°, résolution fine
            test("vvt", "Calage distribution (VVT)", [(0.5, 0), (0.1, 0), (0.375, 0), (1, 0), (0.5, -30)],
                 -40, 70, "°vilebrequin", 0.35,
                 lambda v: (0.15 if np.ptp(v) > 3 else -0.3, "angles de calage"))
            # Wastegate : rapport cyclique 0..100 %
            test("wastegate", "Rapport cyclique wastegate", [(0.390625, 0), (0.01, 0), (0.1, 0), (1, 0)],
                 0, 100, "%", 0.3,
                 lambda v: (0.1 if v.max() > 20 else -0.3, "rapport cyclique"))
            # Seuil de cliquetis / correction (petites valeurs négatives possibles)
            test("knock", "Seuil / correction cliquetis", [(0.75, 0), (0.1, 0), (0.375, 0)],
                 -20, 15, "°", 0.25, lambda v: (0.1 if v.min() < 0 else -0.2, ""))

        elif m.dims == 1:
            ax = gx or gy
            ax_kind = ax.kind if ax else "none"
            rpm_convs = [(1, 0), (0.25, 0), (0.5, 0)] if not size8 else [(40, 0), (50, 0), (32, 0), (10, 0)]

            if ax_kind == "temperature":
                test("rev_limiter", "Limiteur de régime", rpm_convs, 3000, 9500, "tr/min", 0.6,
                     lambda v: ((0.2 if v.max() >= 4000 else -0.5)
                                - (0.15 if not size8 and not np.allclose(v, raw.ravel()) else 0), "régime élevé"))
                test("overrun_fuel_cut", "Seuil reprise injection (décél.)", rpm_convs, 900, 3000, "tr/min", 0.5,
                     lambda v: (0.15 if v[-1] >= 1000 and v[0] >= v[-1] else -0.4, "décroît avec T°, > ralenti"))
                test("idle_target", "Consigne de ralenti", rpm_convs, 500, 1600, "tr/min", 0.5,
                     lambda v: (0.3 if v[-1] < 1000 and v[0] >= v[-1] else -0.4, "décroît avec la température"))
            if ax_kind == "rpm":
                test("torque_limiter", "Limiteur de couple", [(0.1, 0), (1, 0), (0.5, 0)], 40, 1200, "Nm", 0.5,
                     lambda v: (0.15 if v.max() > 100 else -0.3, "couple plausible"))
                test("boost_limit", "Limite pression turbo", [(1, 0), (0.1, 0)], 1000, 3800, "hPa", 0.4,
                     lambda v: (0.1 if v.max() > 1500 else -0.3, ""))
            # Vmax : constante 150..330 km/h, axe quelconque
            test("speed_limiter", "Limiteur de vitesse", [(0.01, 0), (0.1, 0), (1, 0), (0.0078125, 0)],
                 150, 330, "km/h", 0.35,
                 lambda v: ((0.3 if np.ptp(v) < 5 else -0.3)
                            + (0.2 if np.allclose(v % 5, 0, atol=0.05) else 0), "valeur quasi constante"))

        if hyps:
            hyps.sort(key=lambda h: h.score, reverse=True)
            h = hyps[0]
            m.category, m.factor, m.offset, m.unit = h.category, h.factor, h.offset, h.unit
            m.name = h.name if not m.name or m.name.startswith("Map_") else m.name
            m.confidence = round(float(min(1.0, 0.5 * m.confidence + 0.5 * min(1.0, h.score))), 3)
            m.notes = (m.notes + " | " if m.notes else "") + "; ".join(h.reasons)
        else:
            m.category = "unknown"
        return m

    def _disambiguate(self, maps: list[MapDef]) -> None:
        """Garde-fous globaux : un seul limiteur de régime « principal »,
        renommage des doublons."""
        seen: dict[str, int] = {}
        for m in sorted(maps, key=lambda x: -x.confidence):
            if m.category == "unknown":
                continue
            seen[m.category] = seen.get(m.category, 0) + 1
            if seen[m.category] > 1 and not m.name.endswith(")"):
                m.name = f"{m.name} ({seen[m.category]})"


def category_label(cat: str) -> str:
    return CATEGORIES.get(cat, cat)
