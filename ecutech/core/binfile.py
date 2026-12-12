"""Chargement d'un fichier ECU et identification du calculateur."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field, asdict
from pathlib import Path

import numpy as np

DTYPES = {
    "u8": (1, "u1"), "s8": (1, "i1"),
    "u16": (2, "u2"), "s16": (2, "i2"),
    "u32": (4, "u4"), "s32": (4, "i4"),
    "f32": (4, "f4"),
}


def np_dtype(dtype: str, endian: str) -> np.dtype:
    size, code = DTYPES[dtype]
    if size == 1:
        return np.dtype(code)
    return np.dtype(("<" if endian == "le" else ">") + code)


def dtype_size(dtype: str) -> int:
    return DTYPES[dtype][0]


# Signatures de familles ECU : (regex sur les chaînes ASCII, constructeur, famille, carburant)
ECU_SIGNATURES = [
    (rb"MEVD1[0-9][0-9.]*", "Bosch", "MEVD17", "petrol"),      # BMW N-series DI (+ spéc.)
    (rb"MEDC1[0-9][0-9.]*", "Bosch", "MEDC17", "diesel"),      # diesel TriCore
    (rb"MED1[0-9][0-9.]*", "Bosch", "MED17", "petrol"),        # VAG/MB TFSI/CGI DI
    (rb"ME17\.[0-9.]+", "Bosch", "ME17", "petrol"),
    (rb"MG1C[SPU][0-9]{3}", "Bosch", "MG1", "petrol"),         # gen. Bosch MG1 (essence)
    (rb"MD1C[SPU][0-9]{3}", "Bosch", "MD1", "diesel"),         # gen. Bosch MD1 (diesel)
    (rb"MDG1[A-Z0-9]*", "Bosch", "MDG1", "diesel"),
    (rb"EDC15[A-Z+]*[0-9]*", "Bosch", "EDC15", "diesel"),      # VAG/MB/BMW TDI/CDI (C167)
    (rb"EDC16[A-Z0-9+]*", "Bosch", "EDC16", "diesel"),
    (rb"EDC17[A-Z0-9+]*", "Bosch", "EDC17", "diesel"),         # TriCore diesel
    (rb"MED9\.[0-9.]+", "Bosch", "MED9", "petrol"),            # VAG FSI
    (rb"ME9\.[0-9.]+", "Bosch", "ME9", "petrol"),
    (rb"ME7\.[0-9.]+", "Bosch", "ME7", "petrol"),              # VAG/BMW/MB (C167)
    (rb"ME7", "Bosch", "ME7", "petrol"),
    (rb"MED7\.[0-9.]+", "Bosch", "MED7", "petrol"),
    (rb"MS ?43", "Siemens/Continental", "MS43", "petrol"),      # BMW M54 / M56
    (rb"MS ?42", "Siemens/Continental", "MS42", "petrol"),      # BMW M52TU
    (rb"MSS ?5[0-9]", "Siemens/Continental", "MSS5x", "petrol"),  # BMW S54 (M3/Z3M/Z4M)
    (rb"SIMOS ?1[0-9][0-9.]*", "Siemens/Continental", "SIMOS", "petrol"),
    (rb"SID ?[0-9]{3}", "Siemens/Continental", "SID", "diesel"),
    (rb"PCR2\.1", "Siemens/Continental", "PCR2.1", "diesel"),
    (rb"DCM[0-9]\.[0-9A-Z]+", "Delphi", "DCM", "diesel"),
    (rb"MJD ?[0-9]{1,2}[A-Z0-9]*", "Magneti Marelli", "MJD", "diesel"),
    (rb"IAW ?[0-9][A-Z0-9]+", "Magneti Marelli", "IAW", "petrol"),
    (rb"MT ?[0-9]{2}\.[0-9]", "Delphi", "MT", "petrol"),
    (rb"SH7[0-9]{3}", "Denso", "SH7xxx", "unknown"),
    (rb"TC1[0-9]{3}", "Infineon", "TriCore", "unknown"),
]


@dataclass
class EcuInfo:
    size: int
    md5: str
    sha1: str
    manufacturer: str = "Inconnu"
    family: str = "Inconnu"
    fuel: str = "unknown"  # petrol | diesel | unknown
    endian_guess: str = "le"
    software_ids: list[str] = field(default_factory=list)
    hardware_ids: list[str] = field(default_factory=list)
    strings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


class EcuBinary:
    """Fichier ECU en mémoire, modifiable, avec historique des écritures."""

    def __init__(self, data: bytes | bytearray, name: str = "ecu.bin"):
        self.original = bytes(data)
        self.data = bytearray(data)
        self.name = name

    @classmethod
    def load(cls, path: str | Path) -> "EcuBinary":
        p = Path(path)
        return cls(p.read_bytes(), p.name)

    def save(self, path: str | Path) -> None:
        Path(path).write_bytes(bytes(self.data))

    def __len__(self) -> int:
        return len(self.data)

    # ------------------------------------------------------------------ lecture
    def read_array(self, address: int, count: int, dtype: str, endian: str = "le") -> np.ndarray:
        dt = np_dtype(dtype, endian)
        end = address + count * dt.itemsize
        if address < 0 or end > len(self.data):
            raise ValueError(f"Lecture hors fichier: 0x{address:X} (+{count}x{dtype})")
        return np.frombuffer(bytes(self.data[address:end]), dtype=dt).copy()

    def write_array(self, address: int, values, dtype: str, endian: str = "le") -> None:
        dt = np_dtype(dtype, endian)
        arr = np.asarray(values)
        if dt.kind in "iu":
            info = np.iinfo(dt)
            arr = np.clip(np.rint(arr), info.min, info.max)
        raw = arr.astype(dt).tobytes()
        end = address + len(raw)
        if address < 0 or end > len(self.data):
            raise ValueError(f"Écriture hors fichier: 0x{address:X}")
        self.data[address:end] = raw

    def words(self, dtype: str = "u16", endian: str = "le", align: int = 0) -> np.ndarray:
        dt = np_dtype(dtype, endian)
        usable = (len(self.data) - align) // dt.itemsize * dt.itemsize
        return np.frombuffer(bytes(self.data[align:align + usable]), dtype=dt)

    # -------------------------------------------------------------- identification
    def ascii_strings(self, min_len: int = 6, limit: int = 4000) -> list[tuple[int, str]]:
        out = []
        for m in re.finditer(rb"[\x20-\x7E]{%d,}" % min_len, bytes(self.data)):
            out.append((m.start(), m.group().decode("ascii", "replace")))
            if len(out) >= limit:
                break
        return out

    def guess_endianness(self) -> str:
        """Estime l'endianness : les valeurs 16 bits de calibration sont en
        général petites ; on compare la proportion de mots < 0x1000."""
        w_le = self.words("u16", "le")
        w_be = self.words("u16", "be")
        mask = (w_le != 0) & (w_le != 0xFFFF)
        if mask.sum() == 0:
            return "le"
        le_small = np.count_nonzero((w_le[mask] < 0x1000))
        be_small = np.count_nonzero((w_be[mask] < 0x1000))
        return "le" if le_small >= be_small else "be"

    def identify(self) -> EcuInfo:
        raw = bytes(self.data)
        info = EcuInfo(
            size=len(raw),
            md5=hashlib.md5(raw).hexdigest(),
            sha1=hashlib.sha1(raw).hexdigest(),
        )
        for pattern, manu, family, fuel in ECU_SIGNATURES:
            m = re.search(pattern, raw)
            if m:
                info.manufacturer, info.family, info.fuel = manu, family, fuel
                info.strings.append(m.group().decode("ascii", "replace"))
                break
        # Numéros Bosch : 0261xxxxxx / 0281xxxxxx (HW) ; 1037xxxxxx (SW)
        for m in re.finditer(rb"(0[23]61[0-9]{6}|0281[0-9]{6})", raw):
            v = m.group().decode()
            if v not in info.hardware_ids:
                info.hardware_ids.append(v)
        for m in re.finditer(rb"(1037[0-9]{6})", raw):
            v = m.group().decode()
            if v not in info.software_ids:
                info.software_ids.append(v)
        # Références VAG (ex: 03L906018AB, 8V0907115B)
        for m in re.finditer(rb"[0-9][0-9A-Z]{2}9(?:06|07)[0-9]{3}[A-Z]{0,3}", raw):
            v = m.group().decode()
            if v not in info.software_ids and len(info.software_ids) < 20:
                info.software_ids.append(v)
        # BMW MS4x : famille probable sur un fichier de 512 Ko contenant des
        # numéros de boîtier DME BMW (7 chiffres, souvent "7 5xx xxx"), même sans
        # chaîne MS43/MS42 explicite. Identification à confirmer par import XDF/A2L.
        if info.family in ("Inconnu", "MS43", "MS42", "MSS5x"):
            dme = []
            for m in re.finditer(rb"(?<![0-9])(7[0-9]{6})(?![0-9])", raw):
                v = m.group().decode()
                if v not in dme:
                    dme.append(v)
            if dme:
                info.hardware_ids += [d for d in dme[:4] if d not in info.hardware_ids]
                if info.family == "Inconnu" and len(raw) in (512 * 1024, 256 * 1024) \
                        and (b"BMW" in raw or b"ROM" in raw or len(dme) >= 2):
                    info.manufacturer, info.family, info.fuel = \
                        "Siemens/Continental", "MS4x (BMW, à confirmer)", "petrol"
        if info.fuel == "unknown":
            low = raw.lower()
            if b"diesel" in low or b"edc" in low or b"tdi" in low or b"hdi" in low or b"dci" in low:
                info.fuel = "diesel"
            elif b"tfsi" in low or b"tsi" in low or b"petrol" in low or b"gasoline" in low:
                info.fuel = "petrol"
        info.endian_guess = self.guess_endianness()
        if info.family == "Inconnu":
            info.strings = [s for _, s in self.ascii_strings(min_len=8, limit=30)]
        return info

    # -------------------------------------------------------------------- diff
    def changed_ranges(self, other: bytes | None = None) -> list[tuple[int, int]]:
        ref = np.frombuffer(other if other is not None else self.original, dtype=np.uint8)
        cur = np.frombuffer(bytes(self.data), dtype=np.uint8)
        n = min(len(ref), len(cur))
        diff = np.flatnonzero(ref[:n] != cur[:n])
        if diff.size == 0:
            return []
        ranges = []
        start = prev = int(diff[0])
        for d in diff[1:]:
            d = int(d)
            if d > prev + 1:
                ranges.append((start, prev + 1))
                start = d
            prev = d
        ranges.append((start, prev + 1))
        return ranges
