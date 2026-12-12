"""Définitions de cartographies (MapDef) et de leurs axes."""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field, asdict
from typing import Optional

import numpy as np

from .binfile import EcuBinary, dtype_size

# Catégories reconnues par le moteur de solutions
CATEGORIES = {
    "ignition": "Avance à l'allumage",
    "ignition_overrun": "Avance en décélération (overrun)",
    "injection": "Quantité injectée / durée d'injection",
    "driver_wish": "Volonté conducteur (pédale → couple/IQ)",
    "torque_limiter": "Limiteur de couple",
    "smoke_limiter": "Limiteur de fumée",
    "boost_target": "Consigne de pression turbo",
    "boost_limit": "Limite de pression turbo",
    "lambda_target": "Consigne lambda / richesse",
    "rev_limiter": "Limiteur de régime",
    "rev_limiter_soft": "Bande du limiteur progressif",
    "launch_limiter": "Limiteur de régime à l'arrêt (launch)",
    "flat_shift": "Flat shift (passage sans lever le pied)",
    "overrun_fuel_cut": "Coupure d'injection en décélération",
    "idle_target": "Consigne de ralenti",
    "speed_limiter": "Limiteur de vitesse (Vmax)",
    "rail_pressure": "Pression de rail",
    "throttle": "Papillon / charge",
    "vvt": "Calage distribution (VVT / VANOS)",
    "wastegate": "Rapport cyclique wastegate",
    "maf": "Débitmètre / linéarisation air",
    "map_sensor": "Capteur de pression (MAP)",
    "injector": "Caractéristique injecteurs",
    "knock": "Correction / seuil de cliquetis",
    "cold_start": "Enrichissement démarrage à froid",
    "temp_enrich": "Enrichissement en température",
    "gear_map": "Cartographie par rapport de boîte",
    "map_switch": "Sélecteur de cartographie (map switch)",
    "map_bank": "Banc de calibration alternatif (multimap)",
    "axis": "Axe / échelle",
    "unknown": "Non catégorisée",
}

# Catégories qu'une solution automatique ne doit jamais toucher directement.
STRUCTURAL = {"map_switch", "axis", "maf", "map_sensor", "injector"}

AXIS_KINDS = {
    "rpm": ("Régime", "tr/min"),
    "load": ("Charge", "%"),
    "pressure": ("Pression", "hPa"),
    "temperature": ("Température", "°C"),
    "pedal": ("Pédale", "%"),
    "speed": ("Vitesse", "km/h"),
    "iq": ("Quantité injectée", "mg/cp"),
    "gear": ("Rapport", ""),
    "index": ("Index", ""),
    "unknown": ("Axe", ""),
}


def plain(obj):
    """Convertit récursivement les types numpy en types Python (JSON)."""
    if isinstance(obj, dict):
        return {k: plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [plain(v) for v in obj]
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, np.floating):
        return float(obj)
    if isinstance(obj, np.ndarray):
        return obj.tolist()
    return obj


@dataclass
class Axis:
    address: Optional[int]          # None = axe virtuel (index 0..n-1)
    length: int
    dtype: str = "u16"
    endian: str = "le"
    factor: float = 1.0
    offset: float = 0.0
    kind: str = "unknown"
    unit: str = ""
    values: Optional[list[float]] = None  # valeurs pré-calculées pour les axes virtuels

    def raw(self, ecu: EcuBinary) -> np.ndarray:
        if self.address is None:
            return np.arange(self.length, dtype=float)
        return ecu.read_array(self.address, self.length, self.dtype, self.endian).astype(float)

    def physical(self, ecu: EcuBinary) -> np.ndarray:
        if self.address is None:
            if self.values is not None:
                return np.asarray(self.values, dtype=float)
            return np.arange(self.length, dtype=float)
        return self.raw(ecu) * self.factor + self.offset

    def to_dict(self) -> dict:
        return plain(asdict(self))

    @classmethod
    def from_dict(cls, d: dict) -> "Axis":
        return cls(**d)


@dataclass
class MapDef:
    address: int
    rows: int                 # nombre de lignes (axe Y)
    cols: int                 # nombre de colonnes (axe X)
    dtype: str = "u16"
    endian: str = "le"
    factor: float = 1.0
    offset: float = 0.0
    name: str = ""
    category: str = "unknown"
    unit: str = ""
    x_axis: Optional[Axis] = None
    y_axis: Optional[Axis] = None
    confidence: float = 0.0
    source: str = "scan"      # scan | mappack | user | ai
    notes: str = ""
    layout: str = ""
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])

    # ------------------------------------------------------------------ taille
    @property
    def size_bytes(self) -> int:
        return self.rows * self.cols * dtype_size(self.dtype)

    @property
    def end(self) -> int:
        return self.address + self.size_bytes

    @property
    def dims(self) -> int:
        if self.rows == 1 and self.cols == 1:
            return 0
        return 1 if self.rows == 1 or self.cols == 1 else 2

    def span(self) -> tuple[int, int]:
        """Plage d'octets couverte par la carte et ses axes."""
        lo, hi = self.address, self.end
        for ax in (self.x_axis, self.y_axis):
            if ax is not None and ax.address is not None:
                lo = min(lo, ax.address)
                hi = max(hi, ax.address + ax.length * dtype_size(ax.dtype))
        return lo, hi

    # ---------------------------------------------------------------- valeurs
    def raw(self, ecu: EcuBinary) -> np.ndarray:
        return ecu.read_array(self.address, self.rows * self.cols, self.dtype, self.endian) \
            .astype(float).reshape(self.rows, self.cols)

    def physical(self, ecu: EcuBinary) -> np.ndarray:
        return self.raw(ecu) * self.factor + self.offset

    def write_physical(self, ecu: EcuBinary, values) -> None:
        arr = np.asarray(values, dtype=float).reshape(self.rows, self.cols)
        if self.factor == 0:
            raise ValueError("Facteur nul")
        raw = (arr - self.offset) / self.factor
        ecu.write_array(self.address, raw.ravel(), self.dtype, self.endian)

    def x_values(self, ecu: EcuBinary) -> np.ndarray:
        return self.x_axis.physical(ecu) if self.x_axis else np.arange(self.cols, dtype=float)

    def y_values(self, ecu: EcuBinary) -> np.ndarray:
        return self.y_axis.physical(ecu) if self.y_axis else np.arange(self.rows, dtype=float)

    def physical_limits(self) -> tuple[float, float]:
        """Min/max physiques représentables par le type de données."""
        from .binfile import np_dtype
        dt = np_dtype(self.dtype, self.endian)
        if dt.kind == "f":
            return -1e30, 1e30
        info = np.iinfo(dt)
        a = info.min * self.factor + self.offset
        b = info.max * self.factor + self.offset
        return (min(a, b), max(a, b))

    # ------------------------------------------------------------ sérialisation
    def to_dict(self) -> dict:
        d = asdict(self)
        d["x_axis"] = self.x_axis.to_dict() if self.x_axis else None
        d["y_axis"] = self.y_axis.to_dict() if self.y_axis else None
        return plain(d)

    @classmethod
    def from_dict(cls, d: dict) -> "MapDef":
        d = dict(d)
        x = d.pop("x_axis", None)
        y = d.pop("y_axis", None)
        m = cls(**d)
        m.x_axis = Axis.from_dict(x) if x else None
        m.y_axis = Axis.from_dict(y) if y else None
        return m

    def summary(self) -> str:
        cat = CATEGORIES.get(self.category, self.category)
        return (f"0x{self.address:06X} {self.rows}x{self.cols} {self.dtype}/{self.endian} "
                f"{self.name or '?'} [{cat}] conf={self.confidence:.2f}")
