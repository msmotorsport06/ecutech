"""Mode multimap : plusieurs calibrations dans un même projet.

Deux cas :

1. **Fichiers séparés (toujours possible)** : on génère une variante par
   niveau (ex. Origine / Stage 1 / Stage 2 / Anti-lag), chacune étant un `.bin`
   complet, prêt à flasher. Le pilote choisit en reflashant, ou via un boîtier
   de commutation externe.

2. **Commutation interne (ECU compatible)** : si le profil de l'ECU (mappack)
   déclare un bloc `multimap` — adresse du sélecteur et adresses des bancs —
   on écrit chaque variante dans son banc et on règle le sélecteur par défaut,
   produisant **un seul fichier** avec plusieurs cartographies commutables.
   Sans ce profil, la commutation interne dépend du logiciel de l'ECU et n'est
   pas appliquée (fichiers séparés fournis à la place).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from .binfile import EcuBinary
from .maps import plain
from .project import Project
from ..solutions import SOLUTIONS, Context, apply_result, run_operations
from ..solutions.catalog import SOLUTIONS as _CAT  # noqa: F401 (assure le chargement)


@dataclass
class Variant:
    name: str
    steps: list[dict] = field(default_factory=list)   # [{"solution": id, "params": {...}}]
    data: Optional[bytes] = None
    summary: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    changed_bytes: int = 0

    def to_dict(self) -> dict:
        return plain(dict(name=self.name, steps=self.steps, summary=self.summary,
                          warnings=self.warnings, changed_bytes=self.changed_bytes,
                          has_data=self.data is not None))


@dataclass
class MultiMapResult:
    variants: list[Variant] = field(default_factory=list)
    switched: bool = False
    warnings: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return plain(dict(variants=[v.to_dict() for v in self.variants], switched=self.switched,
                          warnings=self.warnings, notes=self.notes))


def _build_variant(base: Project, var: dict, max_mode: bool) -> Variant:
    """Applique les étapes d'une variante sur une copie du fichier de base."""
    ecu = EcuBinary(bytes(base.ecu.original), base.ecu.name)
    # On réimporte les définitions de cartes du projet de base (mêmes adresses)
    maps = [type(m).from_dict(m.to_dict()) for m in base.maps]
    ctx = Context(ecu, base.info, maps, base.fuel)
    v = Variant(name=var.get("name", "Variante"), steps=var.get("steps", []))
    for step in var.get("steps", []):
        sid = step.get("solution")
        params = dict(step.get("params", {}))
        if max_mode:
            params.setdefault("max_mode", True)
        sol = SOLUTIONS.get(sid)
        if sol is None:
            v.warnings.append(f"Solution inconnue ignorée : {sid}")
            continue
        res = sol.run(ctx, params)
        apply_result(ctx, res)
        v.summary.append(f"{sol.name} : {len(res.modifications)} carte(s)")
        v.warnings += res.warnings
    v.data = bytes(ecu.data)
    v.changed_bytes = sum(b - a for a, b in ecu.changed_ranges())
    return v


def build(base: Project, variants: list[dict], max_mode: bool = False,
          fix_checksums: bool = True) -> MultiMapResult:
    """Construit toutes les variantes (fichiers séparés)."""
    res = MultiMapResult()
    for var in variants:
        v = _build_variant(base, var, max_mode)
        if fix_checksums and base.checksums:
            out = EcuBinary(v.data)
            out.original = base.ecu.original
            from .checksum import correct_all
            correct_all(out, base.checksums, base.info.family)
            v.data = bytes(out.data)
        res.variants.append(v)
    res.notes.append(f"{len(res.variants)} variantes générées (fichiers séparés).")
    prof = multimap_profile(base)
    if prof:
        res.notes.append("Profil multimap présent : commutation interne possible via write_switched().")
    else:
        res.warnings.append("Commutation interne non disponible : ce calculateur n'a pas de profil "
                            "multimap (sélecteur + bancs). Chaque variante est fournie en fichier séparé.")
    return res


def multimap_profile(base: Project) -> Optional[dict]:
    """Bloc multimap éventuellement fourni par le mappack/profil de l'ECU.

    Format attendu :
    {"selector": {"address": int, "dtype": "u8", "default": 0},
     "banks": [{"map": "<catégorie ou id>", "addresses": [a0, a1, ...]}]}
    """
    return getattr(base, "multimap", None)


def write_switched(base: Project, variants: list[dict], max_mode: bool = False) -> MultiMapResult:
    """Écrit les variantes dans les bancs déclarés par le profil et règle le
    sélecteur. Produit un seul fichier (base.ecu modifié)."""
    res = MultiMapResult()
    prof = multimap_profile(base)
    if not prof:
        res.warnings.append("Aucun profil multimap pour ce calculateur : commutation interne impossible.")
        return build(base, variants, max_mode)
    built = [_build_variant(base, v, max_mode) for v in variants]
    res.variants = built
    base.checkpoint("Multimap (commutation interne)")
    banks = prof.get("banks", [])
    for bank in banks:
        target = bank.get("map")
        addrs = bank.get("addresses", [])
        src_map = base.get_map(target) or next((m for m in base.maps if m.category == target), None)
        if src_map is None:
            res.warnings.append(f"Banc {target} : carte introuvable.")
            continue
        for idx, addr in enumerate(addrs):
            if idx >= len(built):
                break
            # Copie des données de la variante idx pour cette carte vers le banc
            var_ecu = EcuBinary(built[idx].data)
            raw = src_map.raw(var_ecu)
            dest = type(src_map).from_dict(src_map.to_dict())
            dest.address = addr
            try:
                dest.write_physical(base.ecu, raw * src_map.factor + src_map.offset)
            except ValueError as e:
                res.warnings.append(f"Banc 0x{addr:X} : {e}")
    sel = prof.get("selector")
    if sel:
        default = sel.get("default", 0)
        base.ecu.write_array(sel["address"], [default], sel.get("dtype", "u8"),
                             sel.get("endian", base.info.endian_guess))
        res.notes.append(f"Sélecteur réglé sur la variante {default}.")
    res.switched = True
    base.log("multimap", f"Commutation interne : {len(built)} variantes dans {len(banks)} banc(s)")
    return res


# Préréglages de variantes prêts à l'emploi
PRESETS = {
    "road_track": [
        {"name": "Origine", "steps": []},
        {"name": "Stage 1", "steps": [{"solution": "stage1", "params": {}}]},
        {"name": "Stage 2 piste", "steps": [{"solution": "stage2", "params": {"max_mode": True}}]},
    ],
    "eco_sport_track": [
        {"name": "Éco", "steps": [{"solution": "eco", "params": {}}]},
        {"name": "Sport", "steps": [{"solution": "stage1", "params": {}},
                                     {"solution": "pedal_sport", "params": {}}]},
        {"name": "Piste", "steps": [{"solution": "stage2", "params": {"max_mode": True}},
                                     {"solution": "pops_bangs", "params": {}}]},
    ],
    # BMW M54/M56 Siemens MS43 — atmosphérique, 3 bancs de calibration.
    # Les options sont appliquées sur les cartes réellement identifiées
    # (idéalement importées depuis un XDF MS43 vérifié).
    "ms43": [
        {"name": "Map 1 — Origine", "steps": []},
        {"name": "Map 2 — Sport",
         "steps": [{"solution": "stage1", "params": {}},
                   {"solution": "pedal_sport", "params": {}},
                   {"solution": "vmax_off", "params": {}}]},
        {"name": "Map 3 — Piste",
         "steps": [{"solution": "stage1", "params": {"max_mode": True}},
                   {"solution": "pedal_sport", "params": {}},
                   {"solution": "vmax_off", "params": {}},
                   {"solution": "rev_limit", "params": {}},
                   {"solution": "hardcut", "params": {}},
                   {"solution": "pops_bangs", "params": {}}]},
    ],
}

# Options de commutation connues des firmwares custom MS43 (M54/M56).
# Chaque option est appliquée via une solution ECUTech sur les cartes
# identifiées. Les adresses exactes proviennent d'un XDF MS43 vérifié
# (importé par l'utilisateur) — ECUTech n'invente aucune adresse.
# Les fonctions de suppression d'émissions (SAP/cata/sondes) ne sont PAS
# fournies, y compris pour la piste.
MS43_OPTIONS = [
    {"key": "stage1", "label": "Optimisation charge/allumage (Stage 1)",
     "solution": "stage1", "needs": ["ignition", "load", "lambda"]},
    {"key": "pedal_sport", "label": "Pédale d'accélérateur sport",
     "solution": "pedal_sport", "needs": ["pedal"]},
    {"key": "vmax_off", "label": "Suppression du limiteur de vitesse",
     "solution": "vmax_off", "needs": ["vmax"]},
    {"key": "rev_limit", "label": "Rupteur relevé",
     "solution": "rev_limit", "needs": ["rev_limit"]},
    {"key": "hardcut", "label": "Launch control / flat-shift (hardcut)",
     "solution": "hardcut", "needs": ["rev_limit"]},
    {"key": "pops_bangs", "label": "Pops & bangs / décharge (piste)",
     "solution": "pops_bangs", "needs": ["ignition", "injection"]},
    {"key": "idle_up", "label": "Ralenti relevé",
     "solution": "idle_up", "needs": ["idle"]},
    {"key": "deep_idle", "label": "Ralenti bas (deep idle)",
     "solution": "deep_idle", "needs": ["idle"]},
    {"key": "vanos", "label": "Calage VANOS retouché",
     "solution": "stage1", "needs": ["vvt"]},
]


def ms43_variant(name: str, option_keys: list[str], max_mode: bool = False) -> dict:
    """Construit une variante MS43 à partir d'une liste de clés d'options."""
    by_key = {o["key"]: o for o in MS43_OPTIONS}
    steps = []
    for k in option_keys:
        o = by_key.get(k)
        if not o:
            continue
        steps.append({"solution": o["solution"],
                      "params": {"max_mode": True} if max_mode else {}})
    return {"name": name, "steps": steps}


def run_custom(base: Project, operations_by_variant: dict[str, list[dict]],
               max_mode: bool = False) -> MultiMapResult:
    """Variantes définies par des opérations libres (UI / IA)."""
    variants = []
    for name, ops in operations_by_variant.items():
        ecu = EcuBinary(bytes(base.ecu.original), base.ecu.name)
        maps = [type(m).from_dict(m.to_dict()) for m in base.maps]
        ctx = Context(ecu, base.info, maps, base.fuel)
        r = run_operations(ctx, ops, solution_id="multimap",
                           profile="track" if max_mode else "road")
        apply_result(ctx, r)
        v = Variant(name=name, data=bytes(ecu.data),
                    summary=[f"{len(r.modifications)} carte(s)"], warnings=r.warnings,
                    changed_bytes=sum(b - a for a, b in ecu.changed_ranges()))
        variants.append(v)
    return MultiMapResult(variants=variants, notes=["Variantes personnalisées générées."])
