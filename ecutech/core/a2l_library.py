"""Bibliothèque A2L : rend **tous les A2L de l'utilisateur** utilisables d'un
coup dans ECUTech, sans en embarquer aucun dans le produit (droits d'auteur +
volume). L'utilisateur dépose ses fichiers une fois ; ECUTech les **indexe** et
**associe automatiquement** le bon A2L au binaire ouvert grâce à l'EPK
(identifiant EPROM) présent dans le `.bin`.

Dossiers scannés :
* `ecutech/profiles/a2l/` — A2L éventuellement livrés (libres de droits only) ;
* `~/.ecutech/a2l/` — la bibliothèque personnelle de l'utilisateur.

L'index est mis en cache (chemin + taille + mtime) pour ne pas reparcourir de
gros fichiers à chaque appel.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import zipfile
from pathlib import Path
from typing import Optional

from ..formats import a2l as a2l_fmt

BUNDLED_DIR = Path(__file__).resolve().parent.parent / "profiles" / "a2l"
USER_DIR = Path.home() / ".ecutech" / "a2l"
INDEX_CACHE = USER_DIR / "index.json"


def dirs() -> list[Path]:
    return [BUNDLED_DIR, USER_DIR]


def _iter_files() -> list[Path]:
    out: list[Path] = []
    for d in dirs():
        if d.exists():
            out += sorted(p for p in d.rglob("*") if p.suffix.lower() == ".a2l")
    return out


def _entry_id(path: Path) -> str:
    return hashlib.sha1(str(path.resolve()).encode()).hexdigest()[:12]


def _load_cache() -> dict:
    try:
        return json.loads(INDEX_CACHE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _save_cache(cache: dict) -> None:
    try:
        USER_DIR.mkdir(parents=True, exist_ok=True)
        INDEX_CACHE.write_text(json.dumps(cache), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def index(refresh: bool = False) -> list[dict]:
    """Liste des A2L connus avec leurs métadonnées (nom, EPK, nb de cartes)."""
    cache = {} if refresh else _load_cache()
    out: list[dict] = []
    changed = False
    for path in _iter_files():
        st = path.stat()
        key = str(path.resolve())
        cached = cache.get(key)
        if cached and cached.get("size") == st.st_size and cached.get("mtime") == int(st.st_mtime):
            meta = cached["meta"]
        else:
            try:
                meta = a2l_fmt.metadata(str(path))
            except Exception as e:  # noqa: BLE001
                meta = {"name": path.stem, "epk": "", "addr_epk": None,
                        "characteristics": 0, "error": str(e)}
            cache[key] = {"size": st.st_size, "mtime": int(st.st_mtime), "meta": meta}
            changed = True
        out.append({
            "id": _entry_id(path), "path": str(path), "file": path.name,
            "source": "bundled" if BUNDLED_DIR in path.parents else "user",
            **meta, "size": st.st_size,
        })
    if changed:
        _save_cache(cache)
    return out


def _by_id(entry_id: str) -> Optional[dict]:
    for e in index():
        if e["id"] == entry_id:
            return e
    return None


def match(ecu) -> list[dict]:
    """A2L pertinents pour un binaire : ceux dont l'EPK est présent dans le `.bin`,
    puis les autres. `ecu` expose `.data` (bytes) et `.info.software_ids`."""
    data = bytes(getattr(ecu, "data", b""))
    sw = set(getattr(getattr(ecu, "info", None), "software_ids", []) or [])
    out = []
    for e in index():
        matched = False
        epk = e.get("epk") or ""
        if epk and epk.encode("latin-1", "replace") in data:
            matched = True
        elif sw and (set(e.get("software_ids", []) or []) & sw):
            matched = True
        out.append({**e, "matched": matched})
    out.sort(key=lambda e: (not e["matched"], e["name"].lower()))
    return out


def load(entry_id: str, address_offset: Optional[int] = None) -> dict:
    e = _by_id(entry_id)
    if e is None:
        raise KeyError(f"A2L inconnu dans la bibliothèque : {entry_id}")
    return a2l_fmt.parse(e["path"], address_offset=address_offset)


def add_path(src: str) -> list[dict]:
    """Ajoute un `.a2l`, un dossier d'`.a2l`, ou un `.zip` en contenant, à la
    bibliothèque personnelle. Retourne les entrées ajoutées."""
    USER_DIR.mkdir(parents=True, exist_ok=True)
    srcp = Path(src)
    added: list[Path] = []
    if srcp.suffix.lower() == ".zip":
        with zipfile.ZipFile(srcp) as z:
            for name in z.namelist():
                if name.lower().endswith(".a2l") and not name.endswith("/"):
                    dest = USER_DIR / Path(name).name
                    dest = _dedupe_name(dest)
                    with z.open(name) as f, open(dest, "wb") as out:
                        shutil.copyfileobj(f, out)
                    added.append(dest)
    elif srcp.is_dir():
        for p in sorted(srcp.rglob("*")):
            if p.suffix.lower() == ".a2l":
                dest = _dedupe_name(USER_DIR / p.name)
                shutil.copy2(p, dest)
                added.append(dest)
    elif srcp.suffix.lower() == ".a2l" and srcp.exists():
        dest = _dedupe_name(USER_DIR / srcp.name)
        shutil.copy2(srcp, dest)
        added.append(dest)
    else:
        raise ValueError("Fichier non pris en charge (attendu : .a2l, dossier, ou .zip).")
    index(refresh=True)
    ids = {_entry_id(p) for p in added}
    return [e for e in index() if e["id"] in ids]


def add_bytes(filename: str, raw: bytes) -> list[dict]:
    """Ajoute un fichier reçu en mémoire (upload web) : .a2l ou .zip."""
    USER_DIR.mkdir(parents=True, exist_ok=True)
    tmp = USER_DIR / ("_upload_" + Path(filename).name)
    tmp.write_bytes(raw)
    try:
        if tmp.suffix.lower() == ".zip":
            return add_path(str(tmp))
        # .a2l : déjà au bon endroit, on normalise juste le nom
        final = _dedupe_name(USER_DIR / Path(filename).name)
        tmp.rename(final)
        index(refresh=True)
        return [e for e in index() if e["id"] == _entry_id(final)]
    finally:
        if tmp.exists():
            tmp.unlink()


def remove(entry_id: str) -> bool:
    e = _by_id(entry_id)
    if e and e["source"] == "user":
        Path(e["path"]).unlink(missing_ok=True)
        index(refresh=True)
        return True
    return False


class _EcuView:
    def __init__(self, project):
        self.data = project.ecu.data
        self.info = project.info


def auto_apply(project) -> Optional[dict]:
    """Applique automatiquement l'A2L de la bibliothèque dont l'EPK est trouvé
    dans le binaire (identification fiable). Retourne l'entrée ou None."""
    for e in match(_EcuView(project)):
        if not e.get("matched"):
            break
        try:
            pack = a2l_fmt.parse(e["path"])
            warns = a2l_fmt.validate_addresses(pack, len(project.ecu.data))
            if warns:
                # EPK trouvé mais adresses hors fichier : offsets inconnus, on
                # n'applique pas automatiquement (risque). On signale seulement.
                project.log("a2l", f"A2L « {e['name']} » reconnu (EPK {e['epk']}) mais "
                                   f"offset d'adresse à confirmer — non appliqué d'office.")
                return None
            project.apply_mappack(pack, relocate=False)
            project.log("a2l", f"A2L « {e['name']} » appliqué depuis la bibliothèque "
                               f"(EPK {e['epk']}, {len(pack['maps'])} cartes).")
            return {**e, "maps": len(pack["maps"])}
        except Exception:  # noqa: BLE001
            return None
    return None


def suggestions_for(project) -> list[dict]:
    return match(_EcuView(project))


def _dedupe_name(dest: Path) -> Path:
    if not dest.exists():
        return dest
    stem, suf = dest.stem, dest.suffix
    i = 2
    while (dest.parent / f"{stem}_{i}{suf}").exists():
        i += 1
    return dest.parent / f"{stem}_{i}{suf}"
