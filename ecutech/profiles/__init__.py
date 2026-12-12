"""Profils constructeur embarqués : définitions de cartes **vérifiées** pour des
calculateurs connus, livrées avec ECUTech.

Les adresses proviennent de fichiers de définition communautaires (ex. MS4X Wiki
pour les BMW Siemens MS43) et ne sont **jamais inventées**. Chaque profil sait,
le cas échéant, reconnaître le firmware exact dans le `.bin` par sa signature,
afin de n'appliquer que des adresses sûres.

Formats pris en charge : TunerPro **XDF** et **RomRaider** (`roms/rom/table`).
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from . import ms43 as _ms43_pkg  # noqa: F401 (package marker)
from ..formats import romraider, xdf

HERE = Path(__file__).parent


@dataclass
class ProfileSource:
    id: str
    title: str
    family: str          # famille ECU (doit correspondre à l'identification)
    fmt: str             # "xdf" | "romraider"
    path: Path
    marker: Optional[bytes] = None   # repère brut cherché dans le .bin (XDF)
    note: str = ""


SOURCES: list[ProfileSource] = [
    ProfileSource(
        id="ms43-stock",
        title="BMW Siemens MS43 — définitions d'origine (toutes versions)",
        family="MS43", fmt="romraider",
        path=HERE / "ms43" / "MS43_ECU_Definitions_11042023.xml",
        note="Firmwares d'usine 430037…430069. Détection auto par signature.",
    ),
    ProfileSource(
        id="ms43x",
        title="BMW Siemens MS43 — firmware custom MS43X001 (piste)",
        family="MS43", fmt="xdf",
        path=HERE / "ms43" / "Siemens_MS43_MS43X001_512K.xdf",
        marker=b"MS43X",
        note="Firmware communautaire piste (boost CL, flex fuel, launch, NLS, anti-lag).",
    ),
]

_BY_ID = {s.id: s for s in SOURCES}


def _parse(src: ProfileSource, ecu_bytes: Optional[bytes] = None,
           select: Optional[str] = None) -> dict:
    if src.fmt == "xdf":
        return xdf.parse(str(src.path))
    return romraider.parse(str(src.path), select=select, ecu_bytes=ecu_bytes)


def for_family(family: str) -> list[ProfileSource]:
    return [s for s in SOURCES if s.family == family]


def firmwares(source_id: str) -> list[dict]:
    """Versions de firmware disponibles dans un profil (RomRaider multi-versions)."""
    src = _BY_ID[source_id]
    if src.fmt == "romraider":
        return romraider.versions(str(src.path))
    pack = xdf.parse(str(src.path))
    return [{"name": pack["name"], "idstring": None, "maps": xdf.map_count(pack)}]


def suggest(ecu) -> list[dict]:
    """Profils pertinents pour un binaire chargé, signature détectée si possible.

    `ecu` expose `.data` (bytes) et `.info.family`. Retourne une liste triée :
    les correspondances à signature confirmée d'abord.
    """
    data = bytes(ecu.data)
    family = getattr(getattr(ecu, "info", None), "family", "") or ""
    out: list[dict] = []
    for src in SOURCES:
        entry = {"id": src.id, "title": src.title, "family": src.family,
                 "fmt": src.fmt, "note": src.note, "matched": False,
                 "firmware": None, "same_family": src.family == family}
        try:
            if src.fmt == "romraider":
                hit = romraider.detect(data, str(src.path))
                if hit:
                    fw = hit.get("_firmware") or {}
                    entry["matched"] = True
                    entry["firmware"] = fw.get("idstring") or hit["name"]
            elif src.marker and src.marker in data:
                entry["matched"] = True
                entry["firmware"] = src.marker.decode("latin-1", "replace")
        except Exception:  # noqa: BLE001 — une définition illisible ne bloque pas
            pass
        # On ne propose que les profils de la bonne famille, ou ceux à signature trouvée.
        if entry["same_family"] or entry["matched"]:
            out.append(entry)
    out.sort(key=lambda e: (not e["matched"], not e["same_family"]))
    return out


def load(source_id: str, ecu=None, select: Optional[str] = None) -> dict:
    """Charge le mappack d'un profil. Si `ecu` est fourni, tente la détection de
    firmware par signature (RomRaider) pour choisir les bonnes adresses."""
    src = _BY_ID[source_id]
    data = bytes(ecu.data) if ecu is not None else None
    return _parse(src, ecu_bytes=data, select=select)


def get(source_id: str) -> ProfileSource:
    return _BY_ID[source_id]


def available() -> list[dict]:
    return [{"id": s.id, "title": s.title, "family": s.family,
             "fmt": s.fmt, "note": s.note} for s in SOURCES]


class _EcuView:
    """Adaptateur minimal pour suggest() depuis un Project."""
    def __init__(self, project):
        self.data = project.ecu.data
        self.info = project.info


def auto_apply(project) -> Optional[dict]:
    """Applique automatiquement un profil dont la signature firmware est trouvée
    dans le binaire (adresses exactes). Retourne l'entrée appliquée ou None.

    N'applique QUE sur signature confirmée — jamais par simple famille, pour ne
    pas écrire de mauvaises adresses sur un firmware différent."""
    for entry in suggest(_EcuView(project)):
        if not entry["matched"]:
            continue
        pack = load(entry["id"], ecu=_EcuView(project))
        project.apply_mappack(pack, relocate=False)
        project.log("profile", f"Profil « {entry['title']} » appliqué "
                               f"(firmware {entry['firmware']}, {len(pack['maps'])} cartes).")
        entry = dict(entry); entry["maps"] = len(pack["maps"])
        return entry
    return None


def suggestions_for(project) -> list[dict]:
    """Profils pertinents (pour l'UI), sans rien appliquer."""
    return suggest(_EcuView(project))
