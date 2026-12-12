"""Assistant IA (Claude) : identification des cartographies et plans de
modification automatiques.

L'IA ne touche jamais directement au fichier : elle renvoie un JSON
structuré (catégories ou opérations) qui passe par le même moteur que les
solutions, avec les mêmes garde-fous de sécurité. Sans clé API, le logiciel
fonctionne entièrement avec la détection heuristique locale.

Authentification : variable ANTHROPIC_API_KEY (ou `ant auth login`).
"""
from __future__ import annotations

import json
import os
from typing import Optional

import numpy as np

from ..core.binfile import EcuBinary, EcuInfo
from ..core.maps import MapDef, CATEGORIES, AXIS_KINDS
from ..solutions.base import OPERATIONS, SAFETY, SAFETY_TRACK

MODEL = os.environ.get("ECUTECH_AI_MODEL", "claude-opus-5-5")

SYSTEM = """Tu es l'ingénieur calibration de ECUTech by MSMotorsport06, expert en reprogrammation
moteur (Bosch MED/MG1/EDC/MD1, Siemens/Continental SIMOS/SID/PCR, Delphi, Marelli, Denso).
Tu analyses des cartographies extraites d'un fichier ECU et tu réponds uniquement avec le JSON
demandé. Règles :
- Sois prudent : en cas de doute, garde la catégorie "unknown" et une confiance basse.
- Les modifications doivent être progressives, cohérentes entre cartes liées, et rester dans les
  limites de sécurité fournies.
- Ne propose jamais de désactiver un système antipollution (FAP/DPF, EGR, AdBlue/SCR, catalyseur,
  sondes lambda) : refuse en l'expliquant dans "warnings".
"""


class AIUnavailable(RuntimeError):
    pass


def _client():
    try:
        import anthropic
    except ImportError as e:  # pragma: no cover
        raise AIUnavailable("Le paquet 'anthropic' n'est pas installé (pip install anthropic).") from e
    try:
        return anthropic.Anthropic()
    except Exception as e:  # identifiants absents
        raise AIUnavailable("Aucun identifiant Claude : définissez ANTHROPIC_API_KEY "
                            "ou lancez `ant auth login`.") from e


def map_digest(ecu: EcuBinary, m: MapDef, max_cells: int = 64) -> dict:
    """Résumé compact d'une carte pour le modèle (axes, stats, aperçu)."""
    raw = m.raw(ecu)
    phys = m.physical(ecu)
    d = dict(id=m.id, address=f"0x{m.address:X}", shape=[m.rows, m.cols], dtype=m.dtype,
             current_guess=dict(category=m.category, factor=m.factor, offset=m.offset, unit=m.unit,
                                confidence=m.confidence),
             raw_min=float(raw.min()), raw_max=float(raw.max()))
    for key, ax in (("x_axis", m.x_axis), ("y_axis", m.y_axis)):
        if ax is not None:
            d[key] = dict(raw=ax.raw(ecu).astype(int).tolist(), kind_guess=ax.kind, factor=ax.factor,
                          offset=ax.offset)
    # Aperçu sous-échantillonné
    rs = np.linspace(0, m.rows - 1, min(m.rows, 8)).astype(int)
    cs = np.linspace(0, m.cols - 1, min(m.cols, max(1, max_cells // max(1, len(rs))))).astype(int)
    d["preview_phys"] = np.round(phys[np.ix_(rs, cs)], 3).tolist()
    d["preview_rows"], d["preview_cols"] = rs.tolist(), cs.tolist()
    return d


CLASSIFY_SCHEMA = {
    "type": "object",
    "properties": {
        "maps": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "category": {"type": "string", "enum": list(CATEGORIES)},
                    "name": {"type": "string"},
                    "factor": {"type": "number"},
                    "offset": {"type": "number"},
                    "unit": {"type": "string"},
                    "x_kind": {"type": "string", "enum": list(AXIS_KINDS)},
                    "y_kind": {"type": "string", "enum": list(AXIS_KINDS)},
                    "confidence": {"type": "number"},
                    "reason": {"type": "string"},
                },
                "required": ["id", "category", "name", "factor", "offset", "unit", "x_kind", "y_kind",
                             "confidence", "reason"],
                "additionalProperties": False,
            },
        },
        "ecu_notes": {"type": "string"},
    },
    "required": ["maps", "ecu_notes"],
    "additionalProperties": False,
}

PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "operations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "map_id": {"type": "string"},
                    "operation": {"type": "string", "enum": list(OPERATIONS)},
                    "value": {"type": "number"},
                    "rpm_min": {"type": "number"}, "rpm_max": {"type": "number"},
                    "load_min": {"type": "number"}, "load_max": {"type": "number"},
                    "temp_min": {"type": "number"}, "temp_max": {"type": "number"},
                    "reason": {"type": "string"},
                },
                "required": ["map_id", "operation", "value", "rpm_min", "rpm_max", "load_min", "load_max",
                             "temp_min", "temp_max", "reason"],
                "additionalProperties": False,
            },
        },
        "warnings": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["summary", "operations", "warnings"],
    "additionalProperties": False,
}


def _call(prompt: str, schema: dict, effort: str = "medium") -> dict:
    import anthropic
    client = _client()
    try:
        response = client.beta.messages.create(
            model=MODEL,
            max_tokens=16000,
            system=SYSTEM,
            thinking={"type": "adaptive"},
            output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            messages=[{"role": "user", "content": prompt}],
        )
    except anthropic.AuthenticationError as e:
        raise AIUnavailable("Identifiants Claude invalides.") from e
    except anthropic.RateLimitError as e:
        raise AIUnavailable("Limite de débit de l'API atteinte, réessayez plus tard.") from e
    except anthropic.APIStatusError as e:
        raise AIUnavailable(f"Erreur API Claude ({e.status_code}).") from e
    except anthropic.APIConnectionError as e:
        raise AIUnavailable("Connexion à l'API Claude impossible.") from e
    if response.stop_reason == "refusal":
        raise AIUnavailable("Requête refusée par le modèle.")
    text = "".join(b.text for b in response.content if b.type == "text")
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        raise AIUnavailable("Réponse IA illisible.") from e


def classify(ecu: EcuBinary, info: EcuInfo, maps: list[MapDef], limit: int = 60) -> dict:
    """Demande à l'IA d'identifier/corriger les cartes ; applique les résultats
    confiants (> 0.6) et retourne la réponse brute."""
    sel = sorted(maps, key=lambda m: -m.rows * m.cols)[:limit]
    payload = dict(ecu=dict(manufacturer=info.manufacturer, family=info.family, fuel=info.fuel,
                            software_ids=info.software_ids[:5], size=info.size),
                   categories=CATEGORIES, axis_kinds=list(AXIS_KINDS),
                   maps=[map_digest(ecu, m) for m in sel])
    prompt = ("Identifie chaque cartographie (catégorie, nom en français, facteur/offset physiques, "
              "nature des axes). Données :\n" + json.dumps(payload, ensure_ascii=False))
    result = _call(prompt, CLASSIFY_SCHEMA)
    by_id = {m.id: m for m in maps}
    applied = 0
    for item in result.get("maps", []):
        m = by_id.get(item.get("id"))
        if m is None or m.source == "user" or float(item.get("confidence", 0)) < 0.6:
            continue
        m.category = item["category"]
        m.name = item["name"]
        if item.get("factor"):
            m.factor = float(item["factor"])
        m.offset = float(item.get("offset", 0))
        m.unit = item.get("unit", m.unit)
        if m.x_axis and item.get("x_kind"):
            m.x_axis.kind = item["x_kind"]
        if m.y_axis and item.get("y_kind"):
            m.y_axis.kind = item["y_kind"]
        m.confidence = round(float(item["confidence"]), 3)
        m.source = "ai"
        m.notes = (m.notes + " | IA : " if m.notes else "IA : ") + item.get("reason", "")
        applied += 1
    result["applied"] = applied
    return result


def plan(ecu: EcuBinary, info: EcuInfo, maps: list[MapDef], goal: str,
         extra: Optional[str] = None, max_mode: bool = False) -> dict:
    """Plan de modification automatique pour un objectif (stage 1, pops...).

    Retourne {"summary", "operations": [...], "warnings"} où les opérations
    sont converties au format de `run_operations`."""
    useful = [m for m in maps if m.category != "unknown"]
    payload = dict(ecu=dict(family=info.family, fuel=info.fuel, manufacturer=info.manufacturer),
                   goal=goal, user_request=extra or "",
                   context="Véhicule de compétition, usage piste uniquement.",
                   mode=("maximum : exploite les limites du profil piste" if max_mode
                         else "standard : marges confortables"),
                   safety_limits=SAFETY_TRACK if max_mode else SAFETY,
                   operations_help={
                       "scale_pct": "multiplie par (1+value/100)", "add": "ajoute value (unité physique)",
                       "set": "fixe à value", "clamp_max": "plafonne à value", "clamp_min": "plancher à value"},
                   zone_help="Bornes de zone en unités physiques ; mets -1e9/1e9 pour 'pas de borne'.",
                   maps=[map_digest(ecu, m) for m in useful])
    prompt = ("Construis le plan de modifications pour l'objectif demandé, uniquement sur les cartes "
              "fournies (map_id). Données :\n" + json.dumps(payload, ensure_ascii=False))
    result = _call(prompt, PLAN_SCHEMA, effort="high")
    ops = []
    for o in result.get("operations", []):
        zone = {}
        for key, lo, hi in (("rpm", "rpm_min", "rpm_max"), ("load", "load_min", "load_max"),
                            ("temperature", "temp_min", "temp_max")):
            a, b = float(o.get(lo, -1e9)), float(o.get(hi, 1e9))
            if a > -1e8 or b < 1e8:
                zone[key] = [a, b]
        ops.append(dict(map_id=o["map_id"], operation=o["operation"], value=o["value"], zone=zone,
                        reason="IA : " + o.get("reason", "")))
    result["operations"] = ops
    return result
