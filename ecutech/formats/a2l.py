"""Importeur **A2L** (ASAM MCD-2 MC / ASAP2) — le format de calibration natif
Bosch/ETAS, livré avec la quasi-totalité des calculateurs **Bosch EDC/ME/MED/
MG/MD** (et beaucoup d'autres). Un A2L décrit chaque grandeur ajustable
(`CHARACTERISTIC`), son adresse mémoire, sa disposition (`RECORD_LAYOUT`), sa
conversion physique (`COMPU_METHOD`) et ses axes (`AXIS_PTS` / `AXIS_DESCR`).

On en déduit un mappack ECUTech avec **les adresses et conversions exactes du
fichier fourni** — ECUTech n'invente rien. Les adresses A2L sont des adresses
mémoire : `address_offset` (soustrait) permet de les ramener à la position dans
le `.bin` (ex. 0x80000000 pour un cœur TriCore). Un contrôle automatique avertit
quand une adresse tombe hors du fichier.

Sous-ensemble géré : CHARACTERISTIC VALUE/CURVE/MAP/VAL_BLK, AXIS_PTS,
RECORD_LAYOUT (FNC_VALUES / AXIS_PTS_X), COMPU_METHOD IDENTICAL/LINEAR/RAT_FUNC
(+ repli pour FORM/TAB), BYTE_ORDER. Suffisant pour les cartes de tuning.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

from ..core.maps import Axis, MapDef

_DATATYPE = {
    "UBYTE": ("u8", 1), "SBYTE": ("s8", 1),
    "UWORD": ("u16", 2), "SWORD": ("s16", 2),
    "ULONG": ("u32", 4), "SLONG": ("s32", 4),
    "A_UINT64": ("u32", 8), "FLOAT32_IEEE": ("f32", 4), "FLOAT64_IEEE": ("f32", 8),
}

# Lexique Bosch : noms de cartes célèbres → catégorie ECUTech.
BOSCH_LEXICON = [
    (("kfzw", "zwopt", "zw_", "zwgru", "zwout", "zünd", "ignition", "spark", "timing"), "ignition"),
    (("kfmirl", "kfmiop", "milsol", "mirl", "miop", "sollmoment", "torque", "moment"), "torque_limiter"),
    (("ldrxn", "kfldrl", "ldrpid", "ldtvm", "kfldimx", "lad", "boost", "ladedruck", "p_boost"), "boost_target"),
    (("kfldhbn", "wdkug", "wkldr", "wastegate", "tvldr", "ldtv"), "wastegate"),
    (("lamfa", "lambts", "lamkar", "kflf", "lambda", "afr", "fr_"), "lambda_target"),
    (("kfkhfm", "fkkvs", "mlhfm", "hfm", "lufmas", "luftmas", "maf", "airmass", "msdk"), "maf"),
    (("kfpdk", "dsk", "map_", "saugrohr", "pls", "manifold"), "map_sensor"),
    (("krkte", "te_", "kfmvnv", "kfmvhba", "einspritz", "inject", "ti_", "mvw", "vmax_mol"), "injection"),
    (("nmax", "n_max", "nmot_max", "drehzahlbegrenz", "rev", "cutoff", "nmaxk"), "rev_limiter"),
    (("vmax", "vmaxk", "v_max", "speed_lim", "geschwindigkeit"), "speed_limiter"),
    (("llerl", "nlls", "idle", "leerlauf", "n_ll"), "idle_target"),
    (("knock", "klopf", "kr_", "dkr"), "knock"),
    (("kfprg", "prail", "raildruck", "rail", "me_p"), "rail_pressure"),
    (("nws", "kfnw", "vanos", "vvt", "cam", "nockenwelle", "phase"), "vvt"),
]


def _strip_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    text = re.sub(r"//[^\n]*", " ", text)
    return text


_TOK = re.compile(r'"(?:[^"\\]|\\.)*"|/begin|/end|\S+')


def _tokenize(text: str) -> list[str]:
    out = []
    for m in _TOK.finditer(text):
        t = m.group(0)
        if t.startswith('"'):
            out.append(("STR", t[1:-1]))
        elif t == "/begin":
            out.append(("BEGIN", None))
        elif t == "/end":
            out.append(("END", None))
        else:
            out.append(("W", t))
    return out


class _Block:
    __slots__ = ("kw", "words", "children")

    def __init__(self, kw: str):
        self.kw = kw
        self.words: list[str] = []      # jetons positionnels (W/STR) avant les sous-blocs
        self.children: list["_Block"] = []

    def first(self, kw: str) -> Optional["_Block"]:
        for c in self.children:
            if c.kw == kw:
                return c
        return None

    def all(self, kw: str) -> list["_Block"]:
        return [c for c in self.children if c.kw == kw]

    def kw_args(self, keyword: str, n: int) -> Optional[list[str]]:
        """Arguments d'un mot-clé *en ligne* (non /begin), ex. COEFFS, FNC_VALUES,
        BYTE_ORDER. Retourne jusqu'à n jetons suivant la 1re occurrence."""
        try:
            i = self.words.index(keyword)
        except ValueError:
            return None
        return self.words[i + 1:i + 1 + n]


def _parse_blocks(tokens: list) -> _Block:
    """Construit l'arbre des /begin KW … /end KW."""
    root = _Block("ROOT")
    stack = [root]
    i, n = 0, len(tokens)
    while i < n:
        kind, val = tokens[i]
        if kind == "BEGIN":
            kw = tokens[i + 1][1]
            blk = _Block(kw)
            stack[-1].children.append(blk)
            stack.append(blk)
            i += 2
        elif kind == "END":
            if len(stack) > 1:
                stack.pop()
            i += 2  # saute le mot-clé après /end
        else:
            stack[-1].words.append(val if val is not None else "")
            i += 1
    return root


def _num(s: str, default: float = 0.0) -> float:
    try:
        return float(int(s, 16)) if s.lower().startswith("0x") else float(s)
    except (ValueError, TypeError):
        return default


def _addr(s: str) -> Optional[int]:
    try:
        return int(s, 16) if s.lower().startswith("0x") else int(s)
    except (ValueError, TypeError):
        return None


def _compu(cm: Optional[_Block]) -> tuple[float, float, str, Optional[str]]:
    """(facteur, offset, unité, avertissement) depuis un COMPU_METHOD."""
    if cm is None:
        return 1.0, 0.0, "", None
    w = cm.words  # name "longid" ConversionType "format" "unit" ...
    unit = ""
    conv = w[2] if len(w) > 2 else "IDENTICAL"
    # unité : A2L place "%format" puis "unit" juste après le type
    if len(w) >= 5:
        unit = w[4]
    if conv == "IDENTICAL":
        return 1.0, 0.0, unit, None
    if conv == "LINEAR":
        cl = cm.kw_args("COEFFS_LINEAR", 2)
        if cl and len(cl) >= 2:
            a, b = _num(cl[0]), _num(cl[1])
            return a, b, unit, None
        return 1.0, 0.0, unit, None
    if conv == "RAT_FUNC":
        co = cm.kw_args("COEFFS", 6)
        if co and len(co) >= 6:
            a, b, c, d, e, f = (_num(x) for x in co[:6])
            # A2L : INT = (a·P² + b·P + c) / (d·P² + e·P + f). Cas linéaire → inversion.
            if a == 0 and d == 0 and e == 0 and b != 0:
                return f / b, -c / b, unit, None
            return 1.0, 0.0, unit, f"COMPU_METHOD {w[0] if w else ''} non linéaire : échelle brute."
        return 1.0, 0.0, unit, None
    if conv == "FORM":
        return 1.0, 0.0, unit, f"COMPU_METHOD {w[0] if w else ''} de type FORM : échelle brute."
    # TAB_INTP / TAB_VERB : tables de conversion → non linéaire
    return 1.0, 0.0, unit, f"COMPU_METHOD {w[0] if w else ''} tabulé : échelle brute."


def _category(name: str, longid: str) -> str:
    s = f"{name} {longid}".lower()
    for keys, cat in BOSCH_LEXICON:
        if any(k in s for k in keys):
            return cat
    return "unknown"


def _layout_fnc_dtype(rl: Optional[_Block]) -> tuple[str, int]:
    if rl is not None:
        fv = rl.kw_args("FNC_VALUES", 2)
        if fv and len(fv) >= 2:
            return _DATATYPE.get(fv[1], ("u8", 1))
    return "u8", 1


def _layout_axis_dtype(rl: Optional[_Block]) -> tuple[str, int]:
    if rl is not None:
        for key in ("AXIS_PTS_X", "AXIS_PTS_Y"):
            ap = rl.kw_args(key, 2)
            if ap and len(ap) >= 2:
                return _DATATYPE.get(ap[1], ("u16", 2))
    return "u16", 2


def parse(path_or_text: str, address_offset: Optional[int] = None) -> dict:
    text = Path(path_or_text).read_text(encoding="utf-8", errors="replace") \
        if ("\n" not in str(path_or_text) and len(str(path_or_text)) < 4096
            and Path(path_or_text).exists()) else str(path_or_text)
    root = _parse_blocks(_tokenize(_strip_comments(text)))

    project = root.first("PROJECT")
    module = project.first("MODULE") if project else root.first("MODULE")
    if module is None:
        raise ValueError("A2L sans MODULE exploitable.")

    proj_name = (project.words[0] if project and project.words else "A2L")

    # Index.
    compus = {b.words[0]: b for b in module.all("COMPU_METHOD") if b.words}
    layouts = {b.words[0]: b for b in module.all("RECORD_LAYOUT") if b.words}
    axis_pts = {b.words[0]: b for b in module.all("AXIS_PTS") if b.words}
    mod_common = module.first("MOD_COMMON")
    endian = "le"
    if mod_common:
        bo = mod_common.kw_args("BYTE_ORDER", 1)
        tok = (bo[0] if bo else "")
        if "MSB_FIRST" in tok or "BIG" in tok:
            endian = "be"

    warnings: list[str] = []

    def build_axis_from_axispts(ap_name: str, offset: int) -> Optional[Axis]:
        ap = axis_pts.get(ap_name)
        if ap is None or len(ap.words) < 8:
            return None
        # AXIS_PTS Name "Long" Address InputQty RecordLayout MaxDiff CompuMethod MaxPoints Lower Upper
        addr = _addr(ap.words[2])
        rl = layouts.get(ap.words[4])
        maxpts = int(_num(ap.words[7], 0)) or 0
        factor, off, unit, warn = _compu(compus.get(ap.words[6]))
        if warn:
            warnings.append(warn)
        dtype, _ = _layout_axis_dtype(rl)
        if addr is None or maxpts <= 0:
            return None
        return Axis(address=addr - offset, length=maxpts, dtype=dtype, endian=endian,
                    factor=factor, offset=off, kind="axis", unit=unit)

    # Détermination de l'offset d'adresse (auto si non fourni).
    chars = [b for b in module.all("CHARACTERISTIC") if len(b.words) >= 4]
    addrs = [a for a in (_addr(b.words[3]) for b in chars) if a is not None]
    offset = address_offset if address_offset is not None else 0
    if address_offset is None and addrs and min(addrs) >= 0x80000000:
        offset = 0x80000000  # cœur TriCore : flash mappée à 0x8000_0000

    maps: list[MapDef] = []
    for ch in chars:
        w = ch.words
        name, longid, ctype = w[0], (w[1] if len(w) > 1 else ""), (w[2] if len(w) > 2 else "VALUE")
        addr = _addr(w[3])
        if addr is None:
            continue
        rl = layouts.get(w[4]) if len(w) > 4 else None
        cm = compus.get(w[6]) if len(w) > 6 else None
        factor, off, unit, warn = _compu(cm)
        if warn:
            warnings.append(warn)
        dtype, _ = _layout_fnc_dtype(rl)

        descrs = ch.all("AXIS_DESCR")

        def axis_len_and_obj(ad: _Block):
            aw = ad.words  # AxisType InputQty CompuMethod MaxPoints Lower Upper
            atype = aw[0] if aw else "STD_AXIS"
            maxpts = int(_num(aw[3], 0)) if len(aw) > 3 else 0
            ax = None
            ref = ad.kw_args("AXIS_PTS_REF", 1)
            if ref:
                ax = build_axis_from_axispts(ref[0], offset)
                if ax:
                    maxpts = ax.length
            elif atype == "FIX_AXIS":
                fp = ad.kw_args("FIX_AXIS_PAR_DIST", 3) or ad.kw_args("FIX_AXIS_PAR", 3)
                if fp and len(fp) >= 3:
                    o, d, cnt = _num(fp[0]), _num(fp[1]), int(_num(fp[2]))
                    ax = Axis(address=0, length=cnt, dtype="u16", endian=endian,
                              factor=1.0, offset=0.0, kind="axis", unit="",
                              values=[o + d * i for i in range(cnt)])
                    maxpts = cnt
            return maxpts, ax

        if ctype == "MAP" and len(descrs) >= 2:
            cols, xax = axis_len_and_obj(descrs[0])
            rows, yax = axis_len_and_obj(descrs[1])
            rows, cols = rows or 1, cols or 1
        elif ctype in ("CURVE",) and len(descrs) >= 1:
            cols, xax = axis_len_and_obj(descrs[0])
            rows, yax = 1, (None)
            cols = cols or 1
            xax, yax = xax, None
        elif ctype == "VAL_BLK":
            # bloc de valeurs : dimensions via MATRIX_DIM si présent
            md = ch.kw_args("MATRIX_DIM", 3)
            if md:
                dims = [int(_num(x, 1)) for x in md[:2] if _num(x, 0) > 0]
                cols = dims[0] if dims else 1
                rows = dims[1] if len(dims) > 1 else 1
            else:
                rows, cols = 1, 1
            xax = yax = None
        else:  # VALUE scalaire
            rows, cols, xax, yax = 1, 1, None, None

        m = MapDef(address=addr - offset, rows=rows, cols=cols, dtype=dtype,
                   endian=endian, factor=factor, offset=off, name=name, unit=unit,
                   category=_category(name, longid), source="mappack",
                   confidence=0.97, notes=(longid or "Importé A2L")[:120])
        if ctype == "MAP":
            m.x_axis, m.y_axis = xax, yax
        elif ctype == "CURVE":
            m.x_axis = xax
        maps.append(m)

    from ..core import mappack
    pack = {
        "format": mappack.FORMAT, "version": 1, "name": proj_name,
        "ecu": {"family": "A2L", "size": 0, "md5": "", "sha1": "", "software_ids": [],
                "hardware_ids": [], "manufacturer": "Bosch", "fuel": "unknown",
                "endian_guess": endian, "strings": []},
        "maps": [m.to_dict() for m in maps],
        "checksums": [], "signatures": {}, "multimap": None,
        "_warnings": _dedupe(warnings),
        "_address_offset": offset,
    }
    return pack


def _dedupe(items: list[str]) -> list[str]:
    seen, out = set(), []
    for it in items:
        if it not in seen:
            seen.add(it); out.append(it)
    return out[:50]


def validate_addresses(pack: dict, size: int) -> list[str]:
    """Avertissements si des cartes tombent hors du binaire chargé."""
    bad = [m["name"] for m in pack["maps"]
           if m["address"] < 0 or m["address"] >= size]
    if bad:
        return [f"{len(bad)} carte(s) hors du fichier ({size} o) — vérifiez "
                f"l'offset d'adresse (ex. 0x{pack.get('_address_offset', 0):X}). "
                f"Premières : {', '.join(bad[:5])}"]
    return []


def parse_bytes(raw: bytes, address_offset: Optional[int] = None) -> dict:
    text = raw.decode("utf-8", errors="replace")
    if "\n" not in text:
        text += "\n"
    return parse(text, address_offset=address_offset)


def map_count(pack: dict) -> int:
    return len(pack.get("maps", []))


_META_EPK = re.compile(r'\bEPK\s+"([^"]*)"')
_META_ADDR_EPK = re.compile(r"\bADDR_EPK\s+(0x[0-9A-Fa-f]+|\d+)")
_META_PROJECT = re.compile(r"/begin\s+PROJECT\s+(\S+)")
_META_MODULE = re.compile(r"/begin\s+MODULE\s+(\S+)")
_META_CHAR = re.compile(r"/begin\s+CHARACTERISTIC\b")


def metadata(path_or_text: str, *, head_bytes: int = 600_000) -> dict:
    """Métadonnées légères d'un A2L sans construire toutes les cartes : nom de
    projet/module, EPK (identifiant EPROM → signature de reconnaissance),
    adresse EPK, nombre approximatif de CHARACTERISTIC. Lit seulement le début
    du fichier pour l'EPK/projet (rapide, même sur de gros A2L)."""
    is_path = ("\n" not in str(path_or_text) and len(str(path_or_text)) < 4096
               and Path(path_or_text).exists())
    if is_path:
        raw = Path(path_or_text).read_bytes()
        head = raw[:head_bytes].decode("utf-8", errors="replace")
        full = raw.decode("utf-8", errors="replace")
    else:
        full = str(path_or_text)
        head = full[:head_bytes]
    head = _strip_comments(head)
    epk = _META_EPK.search(head)
    addr = _META_ADDR_EPK.search(head)
    proj = _META_PROJECT.search(head)
    mod = _META_MODULE.search(head)
    return {
        "name": (proj.group(1) if proj else (mod.group(1) if mod else "A2L")),
        "module": mod.group(1) if mod else "",
        "epk": epk.group(1) if epk else "",
        "addr_epk": _addr(addr.group(1)) if addr else None,
        "characteristics": len(_META_CHAR.findall(full)),
    }
