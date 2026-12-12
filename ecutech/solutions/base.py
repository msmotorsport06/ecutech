"""Moteur de solutions : paramètres, zones, opérations, garde-fous.

Une solution produit un *plan* (liste de modifications calculées) sans
toucher au fichier ; le plan est ensuite validé par le moteur de sécurité
puis appliqué. Les mêmes opérations servent aux modifications manuelles et
aux plans proposés par l'IA.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any, Optional

import numpy as np

from ..core.binfile import EcuBinary, EcuInfo
from ..core.maps import MapDef, CATEGORIES


# --------------------------------------------------------------------- params
@dataclass
class Param:
    key: str
    label: str
    type: str = "float"         # float | int | bool | choice
    default: Any = 0
    min: Optional[float] = None
    max: Optional[float] = None
    unit: str = ""
    choices: Optional[list[str]] = None
    help: str = ""

    def coerce(self, v: Any) -> Any:
        if v is None:
            return self.default
        if self.type == "bool":
            return v if isinstance(v, bool) else str(v).lower() in ("1", "true", "yes", "oui", "on")
        if self.type == "choice":
            return v if v in (self.choices or []) else self.default
        v = float(v) if self.type == "float" else int(float(v))
        if self.min is not None:
            v = max(self.min, v)
        if self.max is not None:
            v = min(self.max, v)
        return v


# ------------------------------------------------------------------ résultats
@dataclass
class Modification:
    map_id: str
    map_name: str
    category: str
    description: str
    before: np.ndarray
    after: np.ndarray

    def stats(self) -> dict:
        d = self.after - self.before
        changed = int(np.count_nonzero(np.abs(d) > 1e-9))
        with np.errstate(divide="ignore", invalid="ignore"):
            rel = np.where(np.abs(self.before) > 1e-9, d / np.abs(self.before), 0)
        return dict(cells_changed=changed, cells=int(d.size),
                    delta_min=float(d.min()) if d.size else 0, delta_max=float(d.max()) if d.size else 0,
                    pct_max=float(rel.max() * 100) if d.size else 0)

    def to_dict(self, with_values: bool = False) -> dict:
        out = dict(map_id=self.map_id, map_name=self.map_name, category=self.category,
                   category_label=CATEGORIES.get(self.category, self.category),
                   description=self.description, **self.stats())
        if with_values:
            out["before"] = np.round(self.before, 4).tolist()
            out["after"] = np.round(self.after, 4).tolist()
        return out


@dataclass
class SolutionResult:
    solution_id: str
    modifications: list[Modification] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    params: dict = field(default_factory=dict)
    profile: str = "road"

    @property
    def ok(self) -> bool:
        return bool(self.modifications)

    def to_dict(self, with_values: bool = False) -> dict:
        return dict(solution_id=self.solution_id, ok=self.ok, params=self.params, profile=self.profile,
                    modifications=[m.to_dict(with_values) for m in self.modifications],
                    warnings=self.warnings, notes=self.notes)


# -------------------------------------------------------------------- contexte
@dataclass
class Context:
    ecu: EcuBinary
    info: EcuInfo
    maps: list[MapDef]
    fuel: str = "unknown"

    def by_category(self, *cats: str, min_conf: float = 0.0) -> list[MapDef]:
        return [m for m in self.maps if m.category in cats and m.confidence >= min_conf]


def axis_grid(m: MapDef, ecu: EcuBinary) -> dict[str, np.ndarray]:
    """Grilles (rows×cols) des valeurs physiques par nature d'axe."""
    grids: dict[str, np.ndarray] = {}
    if m.x_axis is not None:
        x = m.x_values(ecu)
        if len(x) == m.cols:
            grids[m.x_axis.kind] = np.broadcast_to(x[None, :], (m.rows, m.cols))
    if m.y_axis is not None:
        y = m.y_values(ecu)
        if len(y) == m.rows:
            grids.setdefault(m.y_axis.kind, np.broadcast_to(y[:, None], (m.rows, m.cols)))
    # Une courbe stockée en colonne (cols=1) avec axe X
    if m.x_axis is not None and m.cols == 1 and m.rows == m.x_axis.length:
        grids[m.x_axis.kind] = m.x_values(ecu)[:, None]
    return grids


def ramp(values: np.ndarray, lo: float, hi: float) -> np.ndarray:
    """Pondération progressive 0→1 entre lo et hi (transitions douces)."""
    if hi <= lo:
        return (values >= lo).astype(float)
    return np.clip((values - lo) / (hi - lo), 0.0, 1.0)


def weight(m: MapDef, ecu: EcuBinary, **ranges: tuple[float, float]) -> np.ndarray:
    """Poids 0..1 par cellule : produit des rampes pour chaque nature d'axe
    demandée (ex. rpm=(2000, 3000), load=(50, 80)). Les axes absents
    n'imposent pas de contrainte."""
    g = axis_grid(m, ecu)
    w = np.ones((m.rows, m.cols))
    for kind, (lo, hi) in ranges.items():
        kinds = [kind] if kind != "load" else ["load", "pedal", "iq", "pressure"]
        for k in kinds:
            if k in g:
                w = w * ramp(np.asarray(g[k], dtype=float), lo, hi)
                break
    return w


def zone_mask(m: MapDef, ecu: EcuBinary, **ranges: tuple[float, float]) -> np.ndarray:
    """Masque booléen : lo <= valeur <= hi pour chaque nature d'axe."""
    g = axis_grid(m, ecu)
    mask = np.ones((m.rows, m.cols), dtype=bool)
    for kind, (lo, hi) in ranges.items():
        kinds = [kind] if kind != "load" else ["load", "pedal", "iq", "pressure"]
        for k in kinds:
            if k in g:
                mask &= (g[k] >= lo) & (g[k] <= hi)
                break
    return mask


# ------------------------------------------------------------------ opérations
OPERATIONS = ("scale_pct", "add", "set", "clamp_max", "clamp_min")


def apply_op(values: np.ndarray, op: str, value: float, w: np.ndarray) -> np.ndarray:
    """Applique une opération pondérée (w=0 : inchangé, w=1 : effet complet)."""
    v = values.astype(float)
    if op == "scale_pct":
        target = v * (1 + value / 100.0)
    elif op == "add":
        target = v + value
    elif op == "set":
        target = np.full_like(v, value)
    elif op == "clamp_max":      # plafonne : min(v, value)
        target = np.minimum(v, value)
    elif op == "clamp_min":      # plancher : max(v, value)
        target = np.maximum(v, value)
    else:
        raise ValueError(f"Opération inconnue : {op}")
    return v + (target - v) * w


# --------------------------------------------------------------------- sécurité
# Limites absolues par catégorie (unités physiques de la carte) + delta max.
SAFETY = {
    "ignition": dict(max_delta=4.0, abs_max=55.0),
    "ignition_overrun": dict(abs_min=-30.0),
    "boost_target": dict(abs_max=3200.0, max_pct=45.0),
    "boost_limit": dict(abs_max=3400.0, max_pct=50.0),
    "lambda_target": dict(abs_min=0.75, abs_max=1.05),
    "rev_limiter": dict(abs_max=8800.0),
    "launch_limiter": dict(abs_min=2000.0, abs_max=7000.0),
    "torque_limiter": dict(max_pct=70.0),
    "driver_wish": dict(max_pct=50.0),
    "injection": dict(max_pct=45.0, abs_max=110.0),
    "smoke_limiter": dict(max_pct=50.0, abs_max=110.0),
    "rail_pressure": dict(max_pct=12.0, abs_max=2500.0),
    "idle_target": dict(abs_min=550.0, abs_max=1600.0),
    "overrun_fuel_cut": dict(abs_max=6500.0),
    "speed_limiter": dict(abs_max=330.0),
}

# Profil « piste » (case « Pousser au maximum ») : limites élargies, mais on garde des
# bornes physiques au-delà desquelles un moteur casse à coup sûr.
SAFETY_TRACK = {
    "ignition": dict(max_delta=8.0, abs_max=60.0),
    "ignition_overrun": dict(abs_min=-40.0),
    "boost_target": dict(abs_max=4000.0, max_pct=90.0),
    "boost_limit": dict(abs_max=4200.0, max_pct=100.0),
    "lambda_target": dict(abs_min=0.70, abs_max=1.10),
    "rev_limiter": dict(abs_max=9500.0),
    "launch_limiter": dict(abs_min=1500.0, abs_max=8000.0),
    "torque_limiter": dict(max_pct=150.0),
    "driver_wish": dict(max_pct=100.0),
    "injection": dict(max_pct=80.0, abs_max=150.0),
    "smoke_limiter": dict(max_pct=100.0, abs_max=150.0),
    "rail_pressure": dict(max_pct=25.0, abs_max=2700.0),
    "idle_target": dict(abs_min=500.0, abs_max=2000.0),
    "overrun_fuel_cut": dict(abs_max=9000.0),
    "speed_limiter": dict(abs_max=400.0),
}
PROFILES = {"road": SAFETY, "track": SAFETY_TRACK, "none": {}}

TRACK_NOTICE = ("Usage exclusivement sur piste / circuit fermé, véhicule de compétition. "
                "Non homologué pour la circulation sur route ouverte.")


def enforce_safety(m: MapDef, before: np.ndarray, after: np.ndarray,
                   warnings: list[str], override: bool = False, profile: str = "road") -> np.ndarray:
    lim = PROFILES.get(profile, SAFETY).get(m.category, {})
    lo, hi = m.physical_limits()
    upper = np.full(before.shape, hi, dtype=float)
    lower = np.full(before.shape, lo, dtype=float)
    if not override:
        if "max_delta" in lim:
            upper = np.minimum(upper, before + lim["max_delta"])
        if "max_pct" in lim:
            upper = np.minimum(upper, np.maximum(before + np.abs(before) * lim["max_pct"] / 100.0, before))
        if "abs_max" in lim:
            upper = np.minimum(upper, np.maximum(lim["abs_max"], before))
        if "abs_min" in lim:
            lower = np.maximum(lower, np.minimum(lim["abs_min"], before))
    upper = np.maximum(upper, np.minimum(before, hi))
    out = np.clip(after, lower, upper)
    # Quantification à la résolution de la carte, sans jamais franchir les limites
    if m.factor:
        step = abs(m.factor)
        q = np.rint((out - m.offset) / m.factor) * m.factor + m.offset
        q = np.where(q > upper + 1e-9, q - step, q)
        q = np.where(q < lower - 1e-9, q + step, q)
        out = q
    if not np.allclose(out, after, atol=abs(m.factor) * 0.51 + 1e-9):
        warnings.append(f"{m.name} : valeurs limitées par les garde-fous ({m.category}).")
    return out


# -------------------------------------------------------------------- solution
class Solution:
    id = "base"
    name = "Solution"
    description = ""
    fuel = "any"  # any | petrol | diesel
    params: list[Param] = []
    requires: list[str] = []   # catégories nécessaires (au moins une)
    max_preset: dict = {}      # valeurs utilisées quand « Pousser au maximum » est coché
    track_only = True

    MAX_PARAM = Param("max_mode", "Pousser au maximum (piste)", "bool", False,
                      help="Valeurs maximales + garde-fous élargis du profil piste.")

    def all_params(self) -> list[Param]:
        return list(self.params) + [self.MAX_PARAM]

    def resolve_params(self, values: Optional[dict]) -> dict:
        values = values or {}
        out = {p.key: p.coerce(values.get(p.key)) for p in self.all_params()}
        if out["max_mode"]:
            for p in self.params:
                if p.key in self.max_preset:
                    out[p.key] = p.coerce(self.max_preset[p.key])
        return out

    def describe(self) -> dict:
        return dict(id=self.id, name=self.name, description=self.description, fuel=self.fuel,
                    requires=self.requires, track_only=self.track_only, max_preset=self.max_preset,
                    params=[asdict(p) for p in self.all_params()])

    def plan(self, ctx: Context, p: dict, res: SolutionResult) -> None:
        raise NotImplementedError

    # Utilitaire : modification d'une carte par fonction
    def modify(self, ctx: Context, res: SolutionResult, m: MapDef, desc: str, fn) -> None:
        before = m.physical(ctx.ecu)
        after = fn(before.copy())
        after = enforce_safety(m, before, after, res.warnings, profile=res.profile)
        if np.allclose(after, before):
            res.notes.append(f"{m.name} : aucun changement nécessaire.")
            return
        res.modifications.append(Modification(m.id, m.name, m.category, desc, before, after))

    def run(self, ctx: Context, values: Optional[dict] = None) -> SolutionResult:
        p = self.resolve_params(values)
        res = SolutionResult(self.id, params=p, profile="track" if p["max_mode"] else "road")
        if p["max_mode"]:
            res.warnings.append("Mode maximum : garde-fous élargis (profil piste). Contrôle obligatoire "
                                "sur banc avec logs (cliquetis, AFR, EGT, pression turbo).")
        if self.fuel != "any" and ctx.fuel not in ("unknown", self.fuel):
            res.warnings.append(f"Solution prévue pour moteur {self.fuel}, fichier détecté {ctx.fuel}.")
        if self.requires and not ctx.by_category(*self.requires):
            res.warnings.append(
                "Cartographies nécessaires non trouvées : "
                + ", ".join(CATEGORIES.get(c, c) for c in self.requires)
                + ". Assignez-les manuellement, importez un profil/mappack ou utilisez l'assistant IA.")
            return res
        self.plan(ctx, p, res)
        return res


def apply_result(ctx: Context, res: SolutionResult) -> int:
    by_id = {m.id: m for m in ctx.maps}
    n = 0
    for mod in res.modifications:
        m = by_id.get(mod.map_id)
        if m is None:
            continue
        m.write_physical(ctx.ecu, mod.after)
        n += 1
    return n


# ---------------------------------------------------------- opérations libres
def run_operations(ctx: Context, ops: list[dict], solution_id: str = "custom",
                   override_safety: bool = False, profile: str = "road") -> SolutionResult:
    """Exécute une liste d'opérations décrites en JSON (UI manuelle ou IA) :
    {"map_id", "operation", "value", "zone": {"rpm": [a,b], "load": [a,b], ...},
     "rows": [r0,r1], "cols": [c0,c1], "reason"}"""
    res = SolutionResult(solution_id, profile=profile)
    by_id = {m.id: m for m in ctx.maps}
    pending: dict[str, np.ndarray] = {}
    descs: dict[str, list[str]] = {}
    for op in ops:
        m = by_id.get(op.get("map_id", ""))
        if m is None:
            res.warnings.append(f"Carte inconnue : {op.get('map_id')}")
            continue
        if op.get("operation") not in OPERATIONS:
            res.warnings.append(f"Opération refusée : {op.get('operation')}")
            continue
        cur = pending.get(m.id)
        if cur is None:
            cur = m.physical(ctx.ecu)
        mask = np.ones((m.rows, m.cols), dtype=float)
        zone = op.get("zone") or {}
        if zone:
            mask = zone_mask(m, ctx.ecu, **{k: tuple(v) for k, v in zone.items() if v and len(v) == 2}) \
                .astype(float)
        if op.get("rows"):
            r0, r1 = op["rows"]
            rm = np.zeros_like(mask)
            rm[max(0, r0):min(m.rows, r1 + 1), :] = 1
            mask *= rm
        if op.get("cols"):
            c0, c1 = op["cols"]
            cm = np.zeros_like(mask)
            cm[:, max(0, c0):min(m.cols, c1 + 1)] = 1
            mask *= cm
        cur = apply_op(cur, op["operation"], float(op.get("value", 0)), mask)
        pending[m.id] = cur
        descs.setdefault(m.id, []).append(op.get("reason") or f"{op['operation']} {op.get('value')}")
    for mid, after in pending.items():
        m = by_id[mid]
        before = m.physical(ctx.ecu)
        after = enforce_safety(m, before, after, res.warnings, override=override_safety, profile=profile)
        if not np.allclose(after, before):
            res.modifications.append(Modification(m.id, m.name, m.category, " ; ".join(descs[mid]),
                                                  before, after))
    return res
