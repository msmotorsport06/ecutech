"""Import de définitions TunerPro XDF (.xdf).

Le format XDF (TunerPro) est le standard d'échange de définitions de
cartographies dans la communauté (y compris les définitions MS42 / MS43
publiées par la communauté ms4x). Importer un XDF vérifié donne les adresses
et conversions **exactes** d'un calculateur — bien plus fiable que la détection
heuristique, et sans risque d'adresses inventées.

On gère le sous-ensemble courant : XDFTABLE (axes X/Y/Z), EMBEDDEDDATA
(adresse, taille en bits, lignes/colonnes, drapeaux signé/endianness),
équations linéaires MATH, axes à étiquettes, BASEOFFSET d'en-tête, et
XDFCONSTANT (valeurs simples → cartes 1×1).

Référence du format : documentation TunerPro. Le résultat est un mappack
ECUTech (`core.mappack`), applicable à n'importe quel fichier du même ECU.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Optional

from ..core.maps import Axis, MapDef

# Drapeaux mmedtypeflags TunerPro
FLAG_SIGNED = 0x01
FLAG_LSB_FIRST = 0x02   # little-endian ; absent = MSB first (big-endian, défaut TunerPro)

BITS_TO_DTYPE = {8: "8", 16: "16", 32: "32"}


def _int(s: Optional[str], default: int = 0) -> int:
    if s is None:
        return default
    s = s.strip()
    try:
        return int(s, 16) if s.lower().startswith("0x") else int(s)
    except ValueError:
        return default


def _dtype(bits: int, flags: int) -> str:
    base = BITS_TO_DTYPE.get(bits, "16")
    return ("s" if flags & FLAG_SIGNED else "u") + base


def _endian(flags: int) -> str:
    return "le" if flags & FLAG_LSB_FIRST else "be"


# ----------------------------------------------------------------- équations
def linear_from_equation(eq: str) -> tuple[float, float]:
    """Déduit (facteur, offset) d'une équation MATH linéaire en X.

    Évalue l'expression pour X=0 (→ offset) et X=1 (→ facteur+offset) avec un
    évaluateur arithmétique restreint (+ - * / parenthèses). Les équations non
    linéaires sont approchées linéairement."""
    f0 = _safe_eval(eq, 0.0)
    f1 = _safe_eval(eq, 1.0)
    if f0 is None or f1 is None:
        return 1.0, 0.0
    return (f1 - f0), f0


_TOKEN = re.compile(r"\s*(?:(?P<num>\d+\.?\d*(?:[eE][-+]?\d+)?)|(?P<x>[Xx])|(?P<op>[()+\-*/]))")


def _safe_eval(expr: str, x: float) -> Optional[float]:
    """Évaluateur récursif descendant : nombres, X, + - * /, parenthèses."""
    tokens = []
    pos = 0
    while pos < len(expr):
        m = _TOKEN.match(expr, pos)
        if not m or m.end() == pos:
            if expr[pos].isspace():
                pos += 1
                continue
            return None
        pos = m.end()
        if m.group("num"):
            tokens.append(("num", float(m.group("num"))))
        elif m.group("x"):
            tokens.append(("num", x))
        else:
            tokens.append(("op", m.group("op")))
    if not tokens:
        return None
    try:
        val, i = _parse_expr(tokens, 0)
        return val if i == len(tokens) else None
    except (ValueError, IndexError, ZeroDivisionError):
        return None


def _parse_expr(t, i):
    val, i = _parse_term(t, i)
    while i < len(t) and t[i] == ("op", "+") or (i < len(t) and t[i] == ("op", "-")):
        op = t[i][1]
        rhs, i = _parse_term(t, i + 1)
        val = val + rhs if op == "+" else val - rhs
    return val, i


def _parse_term(t, i):
    val, i = _parse_factor(t, i)
    while i < len(t) and (t[i] == ("op", "*") or t[i] == ("op", "/")):
        op = t[i][1]
        rhs, i = _parse_factor(t, i + 1)
        val = val * rhs if op == "*" else val / rhs
    return val, i


def _parse_factor(t, i):
    if t[i] == ("op", "("):
        val, i = _parse_expr(t, i + 1)
        if t[i] != ("op", ")"):
            raise ValueError("parenthèse")
        return val, i + 1
    if t[i] == ("op", "-"):
        val, i = _parse_factor(t, i + 1)
        return -val, i
    if t[i] == ("op", "+"):
        return _parse_factor(t, i + 1)
    if t[i][0] == "num":
        return t[i][1], i + 1
    raise ValueError("inattendu")


# --------------------------------------------------------------- heuristiques
UNIT_KIND = [
    (("rpm", "tr/min", "u/min", "1/min"), "rpm"),
    (("°c", "deg c", "celsius", "temp"), "temperature"),
    (("kpa", "hpa", "mbar", "bar", "psi", "pressure", "ladedruck"), "pressure"),
    (("%", "percent", "pedal", "tps", "throttle"), "pedal"),
    (("km/h", "mph", "speed", "vitesse"), "speed"),
    (("mg", "mg/", "load", "last", "charge", "airmass", "ms"), "load"),
    (("gear", "gang", "rapport"), "gear"),
]
TITLE_CATEGORY = [
    (("ignition", "spark", "zünd", "allumage", "timing adv"), "ignition"),
    (("overrun", "schub", "decel"), "ignition_overrun"),
    (("vanos", "vvt", "cam", "nockenwelle"), "vvt"),
    (("wastegate", "wgdc", "boost duty"), "wastegate"),
    (("boost", "ladedruck", "turbo target"), "boost_target"),
    (("lambda", "afr", "fuel ratio", "gemisch"), "lambda_target"),
    (("maf", "airflow", "luftmasse", "air mass", "hfm"), "maf"),
    (("map ", "manifold pressure", "saugrohr"), "map_sensor"),
    (("inject", "einspritz", "ti ", "fuel map"), "injection"),
    (("idle", "leerlauf", "ralenti"), "idle_target"),
    (("rev lim", "drehzahlbegrenz", "rpm limit", "cutoff", "limiter"), "rev_limiter"),
    (("torque", "drehmoment", "couple"), "torque_limiter"),
    (("speed lim", "vmax", "geschwindigkeitsbegrenz"), "speed_limiter"),
    (("knock", "klopf", "cliquetis"), "knock"),
    (("switch", "umschalt", "selector", "map select"), "map_switch"),
    (("rail", "raildruck"), "rail_pressure"),
]


def _unit_to_kind(units: str) -> str:
    u = (units or "").lower()
    for keys, kind in UNIT_KIND:
        if any(k in u for k in keys):
            return kind
    return "unknown"


def _title_to_category(title: str) -> str:
    t = (title or "").lower()
    for keys, cat in TITLE_CATEGORY:
        if any(k in t for k in keys):
            return cat
    return "unknown"


# ------------------------------------------------------------------ parsing
def _embedded(axis: ET.Element) -> Optional[dict]:
    e = axis.find("EMBEDDEDDATA")
    if e is None:
        return None
    a = e.attrib
    return dict(address=_int(a.get("mmedaddress"), -1),
                bits=_int(a.get("mmedelementsizebits"), 16),
                rows=_int(a.get("mmedrowcount"), 0),
                cols=_int(a.get("mmedcolcount"), 0),
                flags=_int(a.get("mmedtypeflags"), 0),
                stride=_int(a.get("mmedmajorstridebits"), 0))


def _axis_math(axis: ET.Element) -> tuple[float, float]:
    math = axis.find("MATH")
    if math is not None and math.get("equation"):
        return linear_from_equation(math.get("equation"))
    return 1.0, 0.0


def _axis_labels(axis: ET.Element) -> Optional[list[float]]:
    labels = axis.findall("LABEL")
    if not labels:
        return None
    out = []
    for lb in labels:
        try:
            out.append(float(lb.get("value", "nan")))
        except ValueError:
            return None
    return out or None


def _build_axis(axis_el: Optional[ET.Element], length: int, base: int) -> Optional[Axis]:
    if axis_el is None or length <= 1:
        return None
    emb = _embedded(axis_el)
    factor, offset = _axis_math(axis_el)
    units = (axis_el.findtext("units") or "").strip()
    kind = _unit_to_kind(units)
    if emb and emb["address"] >= 0 and emb["bits"] in (8, 16, 32):
        return Axis(address=base + emb["address"], length=length,
                    dtype=_dtype(emb["bits"], emb["flags"]), endian=_endian(emb["flags"]),
                    factor=factor, offset=offset, kind=kind, unit=units)
    labels = _axis_labels(axis_el)
    if labels and len(labels) == length:
        return Axis(address=None, length=length, kind=kind, unit=units, values=labels)
    return None


def parse(path_or_text: str, base_override: Optional[int] = None) -> dict:
    """Parse un XDF et retourne un mappack ECUTech (dict)."""
    text = Path(path_or_text).read_text(encoding="utf-8", errors="replace") \
        if ("\n" not in str(path_or_text) and Path(path_or_text).exists()) else str(path_or_text)
    root = ET.fromstring(text)
    header = root.find("XDFHEADER")
    base = 0
    if header is not None:
        bo = header.find("BASEOFFSET")
        if bo is not None:
            off = _int(bo.get("offset"), 0)
            base = -off if bo.get("subtract", "0") in ("1", "0x1") else off
    if base_override is not None:
        base = base_override

    title = (header.findtext("deftitle") if header is not None else None) or "Définition XDF"
    maps: list[MapDef] = []
    warnings: list[str] = []

    for tbl in root.findall("XDFTABLE"):
        name = (tbl.findtext("title") or "Table").strip()
        axes = {ax.get("id"): ax for ax in tbl.findall("XDFAXIS")}
        z = axes.get("z")
        if z is None:
            continue
        emb = _embedded(z)
        if not emb or emb["address"] < 0 or emb["bits"] not in (8, 16, 32):
            warnings.append(f"« {name} » : données Z illisibles, ignorée.")
            continue
        rows = emb["rows"] or 1
        cols = emb["cols"] or 1
        # TunerPro : une table 1D a souvent rows=1 et l'axe utile en X
        if rows > 1 and cols <= 1:
            rows, cols = 1, rows
        factor, offset = _axis_math(z)
        units = (z.findtext("units") or "").strip()
        md = MapDef(address=base + emb["address"], rows=rows, cols=cols,
                    dtype=_dtype(emb["bits"], emb["flags"]), endian=_endian(emb["flags"]),
                    factor=factor, offset=offset, name=name, unit=units,
                    category=_title_to_category(name), source="mappack", confidence=0.99)
        md.x_axis = _build_axis(axes.get("x"), cols, base)
        md.y_axis = _build_axis(axes.get("y"), rows, base)
        md.notes = "Importé depuis XDF"
        maps.append(md)

    for const in root.findall("XDFCONSTANT"):
        name = (const.findtext("title") or "Constante").strip()
        emb = _embedded(const)
        if not emb or emb["address"] < 0:
            continue
        factor, offset = _axis_math(const)
        maps.append(MapDef(address=base + emb["address"], rows=1, cols=1,
                           dtype=_dtype(emb["bits"] or 16, emb["flags"]), endian=_endian(emb["flags"]),
                           factor=factor, offset=offset, name=name,
                           category=_title_to_category(name), source="mappack", confidence=0.99,
                           notes="Constante XDF"))

    from ..core import mappack
    pack = {
        "format": mappack.FORMAT, "version": 1, "name": title,
        "ecu": {"family": "XDF", "size": 0, "md5": "", "sha1": "", "software_ids": [], "hardware_ids": [],
                "manufacturer": "", "fuel": "unknown", "endian_guess": maps[0].endian if maps else "be",
                "strings": []},
        "maps": [m.to_dict() for m in maps],
        "checksums": [],
        "signatures": {},
        "multimap": None,
        "_warnings": warnings,
    }
    return pack


def parse_bytes(raw: bytes, base_override: Optional[int] = None) -> dict:
    """Parse un XDF fourni sous forme d'octets (upload web)."""
    text = raw.decode("utf-8", errors="replace")
    if "\n" not in text:          # garantit le traitement « texte » de parse()
        text += "\n"
    return parse(text, base_override=base_override)


def map_count(pack: dict) -> int:
    return len(pack.get("maps", []))
