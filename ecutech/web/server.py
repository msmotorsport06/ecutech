"""API HTTP + interface graphique (navigateur) d'ECUTech."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

import numpy as np
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .. import PRODUCT_NAME, __version__, licensing
from ..core import mappack as mp
from ..core.binfile import EcuBinary
from ..core.library import best_match, save_to_user_library
from ..core.maps import AXIS_KINDS, CATEGORIES, Axis, MapDef, plain
from ..core.project import Project
from ..core.synth import make_demo_bin
from ..core import multimap
from ..core import a2l_library
from .. import profiles
from ..formats import xdf as xdf_fmt
from ..formats import a2l as a2l_fmt
from ..solutions import REFUSED, SOLUTIONS, Context, SolutionResult, apply_result, run_operations
from ..solutions.base import TRACK_NOTICE

STATIC = Path(__file__).parent / "static"
PROJECT_DIR = Path.home() / ".ecutech" / "projects"

app = FastAPI(title=PRODUCT_NAME, version=__version__)
PROJECTS: dict[str, Project] = {}
PENDING: dict[str, SolutionResult] = {}   # dernier aperçu par projet
MULTIMAP: dict[str, "multimap.MultiMapResult"] = {}   # dernier multimap par projet


# ------------------------------------------------------------------ helpers
def need(feature: str) -> None:
    if not licensing.allowed(feature):
        raise HTTPException(403, f"Fonction « {feature} » non incluse dans votre licence.")


def proj(pid: str) -> Project:
    p = PROJECTS.get(pid)
    if p is None:
        f = PROJECT_DIR / f"{pid}.ecuproj"
        if f.exists():
            p = Project.load(f)
            PROJECTS[pid] = p
    if p is None:
        raise HTTPException(404, "Projet introuvable")
    return p


def autosave(p: Project) -> None:
    PROJECT_DIR.mkdir(parents=True, exist_ok=True)
    p.save(PROJECT_DIR / f"{p.id}.ecuproj")


def map_brief(m: MapDef) -> dict:
    return dict(id=m.id, name=m.name, category=m.category, category_label=CATEGORIES.get(m.category, m.category),
                address=m.address, address_hex=f"0x{m.address:06X}", rows=m.rows, cols=m.cols, dtype=m.dtype,
                endian=m.endian, factor=m.factor, offset=m.offset, unit=m.unit, confidence=m.confidence,
                source=m.source, dims=m.dims, notes=m.notes,
                x_kind=m.x_axis.kind if m.x_axis else None, y_kind=m.y_axis.kind if m.y_axis else None)


def project_state(p: Project) -> dict:
    return plain(dict(id=p.id, name=p.name, fuel=p.fuel, info=p.info.to_dict(), maps=[map_brief(m) for m in p.maps],
                      checksums=[c.to_dict() for c in p.checksums], modified_zones=len(p.diff()),
                      banks=[g.to_dict() for g in p.banks], multimap_capable=bool(p.multimap),
                      can_undo=bool(p.undo_stack), can_redo=bool(p.redo_stack), journal=p.journal[-50:],
                      profiles=profiles.suggestions_for(p)))


def ctx(p: Project) -> Context:
    return Context(p.ecu, p.info, p.maps, p.fuel)


# --------------------------------------------------------------------- meta
@app.get("/api/meta")
def meta():
    return dict(product=PRODUCT_NAME, version=__version__, categories=CATEGORIES,
                axis_kinds={k: v[0] for k, v in AXIS_KINDS.items()},
                solutions=[s.describe() for s in SOLUTIONS.values()],
                refused=REFUSED, track_notice=TRACK_NOTICE,
                multimap_presets={k: [v["name"] for v in preset]
                                  for k, preset in multimap.PRESETS.items()},
                ms43_options=multimap.MS43_OPTIONS,
                profiles=profiles.available(),
                license=licensing.status())


class LicenseIn(BaseModel):
    key: str


class ProfileIn(BaseModel):
    id: str
    firmware: Optional[str] = None


@app.post("/api/license")
def license_activate(body: LicenseIn):
    return licensing.activate(body.key)


# ----------------------------------------------------------------- projets
@app.get("/api/projects")
def list_projects():
    out = {pid: dict(id=pid, name=p.name) for pid, p in PROJECTS.items()}
    if PROJECT_DIR.exists():
        for f in sorted(PROJECT_DIR.glob("*.ecuproj"), key=lambda f: -f.stat().st_mtime)[:30]:
            out.setdefault(f.stem, dict(id=f.stem, name=f.stem))
    return list(out.values())


def _open(ecu: EcuBinary, deep: bool, thorough: bool = False) -> Project:
    p = Project(ecu)
    match = best_match(p.info)
    if match:
        p.apply_mappack(match[1])
        p.log("library", f"Profil bibliothèque : {match[0].name}")
    elif profiles.auto_apply(p):
        pass  # profil constructeur appliqué (adresses exactes, signature confirmée)
    elif a2l_library.auto_apply(p):
        pass  # A2L de la bibliothèque reconnu par EPK (adresses exactes)
    else:
        p.scan(deep=deep, thorough=thorough)
    PROJECTS[p.id] = p
    autosave(p)
    return p


@app.post("/api/projects")
async def upload(file: UploadFile = File(...), deep: bool = True, thorough: bool = False):
    need("scan")
    data = await file.read()
    if len(data) < 1024 or len(data) > 64 * 1024 * 1024:
        raise HTTPException(400, "Taille de fichier non supportée (1 Ko – 64 Mo)")
    return project_state(_open(EcuBinary(data, file.filename or "ecu.bin"), deep, thorough))


@app.post("/api/projects/demo")
def demo(fuel: str = "petrol"):
    data, _ = make_demo_bin("diesel" if fuel == "diesel" else "petrol")
    return project_state(_open(EcuBinary(data, f"demo_{fuel}.bin"), True))


@app.get("/api/projects/{pid}/profiles")
def list_profiles_ep(pid: str):
    p = proj(pid)
    return dict(suggestions=profiles.suggestions_for(p),
                firmwares={s["id"]: profiles.firmwares(s["id"]) for s in profiles.available()})


@app.post("/api/projects/{pid}/profile")
def apply_profile_ep(pid: str, body: ProfileIn):
    """Applique un profil constructeur embarqué (adresses vérifiées)."""
    need("scan")
    p = proj(pid)
    try:
        pack = profiles.load(body.id, ecu=profiles._EcuView(p), select=body.firmware)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"Profil inapplicable : {e}")
    p.apply_mappack(pack, relocate=False)
    p.log("profile", f"Profil « {body.id} » appliqué ({len(pack['maps'])} cartes).")
    autosave(p)
    return dict(applied=body.id, firmware=pack.get("_firmware"),
                imported=len(pack["maps"]), warnings=pack.get("_warnings", [])[:10],
                state=project_state(p))


@app.post("/api/projects/{pid}/xdf")
async def import_xdf(pid: str, file: UploadFile = File(...),
                     base_offset: Optional[str] = None):
    """Importe une définition TunerPro XDF : adresses de cartes exactes et
    vérifiées (ex. MS43 depuis la communauté). ECUTech n'invente aucune adresse."""
    need("scan")
    p = proj(pid)
    raw = await file.read()
    try:
        base = int(base_offset, 0) if base_offset else None
        pack = xdf_fmt.parse_bytes(raw, base_override=base)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"XDF illisible : {e}")
    n = xdf_fmt.map_count(pack)
    if not n:
        raise HTTPException(400, "Aucune cartographie exploitable dans ce XDF.")
    p.apply_mappack(pack, relocate=False)
    autosave(p)
    return dict(imported=n, warnings=pack.get("_warnings", []),
                name=pack.get("name", ""), state=project_state(p))


@app.post("/api/projects/{pid}/a2l")
async def import_a2l(pid: str, file: UploadFile = File(...),
                     addr_offset: Optional[str] = None):
    """Importe une définition A2L (ASAP2) — format natif Bosch EDC/ME/MED/MG/MD.
    Adresses et conversions exactes du fichier fourni ; ECUTech n'invente rien."""
    need("scan")
    p = proj(pid)
    raw = await file.read()
    try:
        off = int(addr_offset, 0) if addr_offset else None
        pack = a2l_fmt.parse_bytes(raw, address_offset=off)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"A2L illisible : {e}")
    n = a2l_fmt.map_count(pack)
    if not n:
        raise HTTPException(400, "Aucune cartographie exploitable dans cet A2L.")
    warns = pack.get("_warnings", [])[:15] + a2l_fmt.validate_addresses(pack, len(p.ecu.data))
    p.apply_mappack(pack, relocate=False)
    autosave(p)
    return dict(imported=n, warnings=warns, name=pack.get("name", ""),
                address_offset=pack.get("_address_offset", 0), state=project_state(p))


@app.get("/api/a2l-library")
def a2l_library_list():
    return dict(entries=a2l_library.index())


@app.post("/api/a2l-library/import")
async def a2l_library_import(file: UploadFile = File(...)):
    """Ajoute un .a2l ou un .zip d'A2L à la bibliothèque personnelle."""
    need("scan")
    raw = await file.read()
    try:
        added = a2l_library.add_bytes(file.filename or "def.a2l", raw)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"Import impossible : {e}")
    return dict(added=added, total=len(a2l_library.index()))


@app.delete("/api/a2l-library/{entry_id}")
def a2l_library_remove(entry_id: str):
    return dict(removed=a2l_library.remove(entry_id))


@app.get("/api/projects/{pid}/a2l-library")
def a2l_library_match(pid: str):
    return dict(matches=a2l_library.suggestions_for(proj(pid)))


@app.post("/api/projects/{pid}/a2l-library/{entry_id}")
def a2l_library_apply(pid: str, entry_id: str, addr_offset: Optional[str] = None):
    need("scan")
    p = proj(pid)
    try:
        off = int(addr_offset, 0) if addr_offset else None
        pack = a2l_library.load(entry_id, address_offset=off)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"A2L inapplicable : {e}")
    warns = pack.get("_warnings", [])[:15] + a2l_fmt.validate_addresses(pack, len(p.ecu.data))
    p.apply_mappack(pack, relocate=False)
    autosave(p)
    return dict(imported=len(pack["maps"]), warnings=warns,
                address_offset=pack.get("_address_offset", 0),
                name=pack.get("name", ""), state=project_state(p))


@app.get("/api/projects/{pid}")
def get_project(pid: str):
    return project_state(proj(pid))


class ProjectPatch(BaseModel):
    fuel: Optional[str] = None
    name: Optional[str] = None


@app.patch("/api/projects/{pid}")
def patch_project(pid: str, body: ProjectPatch):
    p = proj(pid)
    if body.fuel in ("petrol", "diesel", "unknown"):
        p.fuel = body.fuel
    if body.name:
        p.name = body.name
    autosave(p)
    return project_state(p)


@app.post("/api/projects/{pid}/scan")
def rescan(pid: str, deep: bool = True, min_confidence: float = 0.45, thorough: bool = False):
    need("scan")
    p = proj(pid)
    p.scan(deep=deep, min_confidence=min_confidence, thorough=thorough)
    autosave(p)
    return project_state(p)


# ------------------------------------------------------------------- cartes
@app.get("/api/projects/{pid}/maps/{mid}")
def get_map(pid: str, mid: str):
    p = proj(pid)
    m = p.get_map(mid)
    if m is None:
        raise HTTPException(404, "Carte introuvable")
    orig = EcuBinary(p.ecu.original)
    return plain(dict(map_brief(m), x=m.x_values(p.ecu).tolist(), y=m.y_values(p.ecu).tolist(),
                      values=np.round(m.physical(p.ecu), 4).tolist(),
                      original=np.round(m.physical(orig), 4).tolist(),
                      raw=m.raw(p.ecu).astype(int).tolist() if m.dtype != "f32" else None,
                      limits=list(m.physical_limits()),
                      x_axis=m.x_axis.to_dict() if m.x_axis else None,
                      y_axis=m.y_axis.to_dict() if m.y_axis else None))


@app.patch("/api/projects/{pid}/maps/{mid}")
def patch_map(pid: str, mid: str, body: dict[str, Any]):
    p = proj(pid)
    try:
        p.update_map(mid, body)
    except KeyError:
        raise HTTPException(404, "Carte introuvable")
    autosave(p)
    return get_map(pid, mid)


class NewMap(BaseModel):
    address: int
    rows: int
    cols: int
    dtype: str = "u16"
    endian: str = "le"
    factor: float = 1.0
    offset: float = 0.0
    name: str = "Nouvelle carte"
    category: str = "unknown"
    x_address: Optional[int] = None
    y_address: Optional[int] = None


@app.post("/api/projects/{pid}/maps")
def add_map(pid: str, body: NewMap):
    need("edit")
    p = proj(pid)
    m = MapDef(address=body.address, rows=body.rows, cols=body.cols, dtype=body.dtype, endian=body.endian,
               factor=body.factor, offset=body.offset, name=body.name, category=body.category)
    if body.x_address is not None:
        m.x_axis = Axis(body.x_address, body.cols, body.dtype if body.dtype in ("u16", "s16", "u8") else "u16",
                        body.endian)
    if body.y_address is not None:
        m.y_axis = Axis(body.y_address, body.rows, "u16", body.endian)
    try:
        m.raw(p.ecu)
    except ValueError as e:
        raise HTTPException(400, str(e))
    p.add_map(m)
    autosave(p)
    return project_state(p)


@app.delete("/api/projects/{pid}/maps/{mid}")
def delete_map(pid: str, mid: str):
    p = proj(pid)
    p.delete_map(mid)
    autosave(p)
    return project_state(p)


class CellEdit(BaseModel):
    values: Optional[list[list[float]]] = None      # remplace toute la table (physique)
    operation: Optional[str] = None                  # ou opération sur une sélection
    value: float = 0
    rows: Optional[list[int]] = None
    cols: Optional[list[int]] = None


@app.post("/api/projects/{pid}/maps/{mid}/edit")
def edit_map(pid: str, mid: str, body: CellEdit):
    need("edit")
    p = proj(pid)
    m = p.get_map(mid)
    if m is None:
        raise HTTPException(404, "Carte introuvable")
    p.checkpoint(f"Édition {m.name}")
    if body.values is not None:
        arr = np.asarray(body.values, dtype=float)
        if arr.shape != (m.rows, m.cols):
            raise HTTPException(400, "Dimensions incorrectes")
        lo, hi = m.physical_limits()
        m.write_physical(p.ecu, np.clip(arr, lo, hi))
    elif body.operation:
        res = run_operations(ctx(p), [dict(map_id=mid, operation=body.operation, value=body.value,
                                           rows=body.rows, cols=body.cols, reason="Édition manuelle")],
                             override_safety=True)
        apply_result(ctx(p), res)
    p.log("edit", f"Édition manuelle {m.name}")
    autosave(p)
    return get_map(pid, mid)


# ---------------------------------------------------------------- solutions
class SolutionIn(BaseModel):
    params: dict[str, Any] = {}


@app.post("/api/projects/{pid}/solutions/{sid}/preview")
def preview_solution(pid: str, sid: str, body: SolutionIn):
    need("solutions")
    if sid in REFUSED:
        raise HTTPException(400, f"{REFUSED[sid]} : non proposé (système antipollution).")
    sol = SOLUTIONS.get(sid)
    if sol is None:
        raise HTTPException(404, "Solution inconnue")
    p = proj(pid)
    res = sol.run(ctx(p), body.params)
    PENDING[pid] = res
    return plain(res.to_dict(with_values=True))


@app.post("/api/projects/{pid}/apply")
def apply_pending(pid: str):
    need("solutions")
    p = proj(pid)
    res = PENDING.pop(pid, None)
    if res is None or not res.modifications:
        raise HTTPException(400, "Aucun aperçu à appliquer")
    label = SOLUTIONS[res.solution_id].name if res.solution_id in SOLUTIONS else res.solution_id
    p.checkpoint(label)
    n = apply_result(ctx(p), res)
    p.log("solution", f"{label} appliquée ({n} cartes)", params=res.params)
    autosave(p)
    return project_state(p)


# -------------------------------------------------------------------- IA
class AIPlanIn(BaseModel):
    goal: str
    request: str = ""
    max_mode: bool = False


@app.post("/api/projects/{pid}/ai/classify")
def ai_classify(pid: str):
    need("ai")
    from ..ai import AIUnavailable, classify
    p = proj(pid)
    try:
        r = classify(p.ecu, p.info, p.maps)
    except AIUnavailable as e:
        raise HTTPException(503, str(e))
    p.log("ai", f"IA : {r.get('applied', 0)} cartes identifiées")
    autosave(p)
    return dict(state=project_state(p), notes=r.get("ecu_notes", ""), applied=r.get("applied", 0))


@app.post("/api/projects/{pid}/ai/plan")
def ai_plan(pid: str, body: AIPlanIn):
    need("ai")
    from ..ai import AIUnavailable, plan
    p = proj(pid)
    try:
        r = plan(p.ecu, p.info, p.maps, body.goal, body.request, max_mode=body.max_mode)
    except AIUnavailable as e:
        raise HTTPException(503, str(e))
    res = run_operations(ctx(p), r["operations"], solution_id="ai",
                         profile="track" if body.max_mode else "road")
    res.warnings = r.get("warnings", []) + res.warnings
    res.notes.insert(0, r.get("summary", ""))
    PENDING[pid] = res
    return plain(res.to_dict(with_values=True))


# -------------------------------------------------------------------- multimap
@app.get("/api/projects/{pid}/banks")
def banks_endpoint(pid: str):
    p = proj(pid)
    p.detect_banks()
    return dict(banks=[g.to_dict() for g in p.banks],
                selectors=[map_brief(m) for m in p.maps if m.category == "map_switch"],
                multimap_capable=bool(p.multimap))


class MultiMapIn(BaseModel):
    preset: Optional[str] = None
    variants: Optional[list[dict]] = None     # [{name, steps:[{solution, params}]}]
    max_mode: bool = False
    switched: bool = False                    # écrire la commutation interne dans un seul fichier


@app.post("/api/projects/{pid}/multimap")
def build_multimap(pid: str, body: MultiMapIn):
    need("solutions")
    p = proj(pid)
    variants = body.variants or multimap.PRESETS.get(body.preset or "", [])
    if not variants:
        raise HTTPException(400, "Aucune variante fournie (preset inconnu ou liste vide).")
    if body.switched:
        if not p.multimap:
            raise HTTPException(400, "Commutation interne indisponible : ce calculateur n'a pas de profil "
                                     "multimap. Utilisez les fichiers séparés.")
        res = multimap.write_switched(p, variants, max_mode=body.max_mode)
        autosave(p)
    else:
        res = multimap.build(p, variants, max_mode=body.max_mode)
    MULTIMAP[pid] = res
    out = res.to_dict()
    out["state"] = project_state(p) if body.switched else None
    return out


@app.get("/api/projects/{pid}/multimap/{index}/download")
def download_variant(pid: str, index: int):
    need("export")
    res = MULTIMAP.get(pid)
    if res is None or index >= len(res.variants) or res.variants[index].data is None:
        raise HTTPException(404, "Variante indisponible (régénérez le multimap).")
    v = res.variants[index]
    p = proj(pid)
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in v.name)
    name = f"{Path(p.ecu.name).stem}_{safe}.bin"
    return Response(v.data, media_type="application/octet-stream",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


# --------------------------------------------------------------- historique
@app.post("/api/projects/{pid}/undo")
def undo(pid: str):
    p = proj(pid)
    p.undo()
    autosave(p)
    return project_state(p)


@app.post("/api/projects/{pid}/redo")
def redo(pid: str):
    p = proj(pid)
    p.redo()
    autosave(p)
    return project_state(p)


@app.post("/api/projects/{pid}/reset")
def reset(pid: str):
    p = proj(pid)
    p.reset()
    autosave(p)
    return project_state(p)


@app.get("/api/projects/{pid}/diff")
def diff(pid: str):
    return proj(pid).diff()


# ----------------------------------------------------------------- exports
@app.get("/api/projects/{pid}/download")
def download(pid: str, checksum: bool = True):
    need("export")
    p = proj(pid)
    data, rep = p.build_output(fix_checksums=checksum)
    name = Path(p.ecu.name).stem + "_ecutech.bin"
    headers = {"Content-Disposition": f'attachment; filename="{name}"',
               "X-Checksum-Report": str(rep["corrected"]),
               "X-Checksum-Warnings": str(len(rep["warnings"]))}
    return Response(data, media_type="application/octet-stream", headers=headers)


@app.get("/api/projects/{pid}/checksum")
def checksum_report(pid: str):
    _, rep = proj(pid).build_output(True)
    return rep


@app.get("/api/projects/{pid}/mappack")
def export_mappack(pid: str, fmt: str = "ecumap"):
    need("mappack")
    p = proj(pid)
    stem = Path(p.ecu.name).stem
    if fmt == "csv":
        return Response(mp.export_csv(p.maps), media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="{stem}_maps.csv"'})
    import json
    body = json.dumps(p.export_mappack(), ensure_ascii=False, indent=1)
    return Response(body, media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="{stem}.ecumap"'})


@app.post("/api/projects/{pid}/mappack/library")
def mappack_to_library(pid: str):
    need("mappack")
    p = proj(pid)
    path = save_to_user_library(p.export_mappack(), Path(p.ecu.name).stem)
    return dict(saved=str(path))


@app.post("/api/projects/{pid}/mappack")
async def import_mappack(pid: str, file: UploadFile = File(...), relocate: bool = True):
    need("mappack")
    import json
    p = proj(pid)
    try:
        pack = json.loads(await file.read())
        if pack.get("format") != mp.FORMAT:
            raise ValueError
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(400, "Mappack invalide")
    log = p.apply_mappack(pack, relocate=relocate)
    autosave(p)
    return dict(state=project_state(p), log=log)


@app.get("/api/projects/{pid}/maps/{mid}/csv")
def map_csv(pid: str, mid: str):
    p = proj(pid)
    m = p.get_map(mid)
    if m is None:
        raise HTTPException(404, "Carte introuvable")
    return Response(mp.export_values_csv(p.ecu, m), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{m.name}.csv"'})


@app.get("/api/projects/{pid}/hex")
def hexview(pid: str, offset: int = 0, length: int = 512):
    p = proj(pid)
    length = max(16, min(length, 4096))
    offset = max(0, min(offset, len(p.ecu) - 1))
    cur = bytes(p.ecu.data[offset:offset + length])
    orig = p.ecu.original[offset:offset + length]
    return dict(offset=offset, data=cur.hex(), changed=[i for i in range(len(cur)) if cur[i] != orig[i]],
                size=len(p.ecu))


# ------------------------------------------------------------------- erreurs
@app.exception_handler(ValueError)
async def value_error(_, exc: ValueError):
    return JSONResponse(status_code=400, content={"detail": str(exc)})


# ------------------------------------------------------------------- statique
@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
