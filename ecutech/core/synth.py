"""Générateur de binaires ECU synthétiques (démo, tests, formation).

Produit un fichier réaliste : zones de « code » pseudo-aléatoire, zones vides,
chaînes d'identification, et cartographies au format Bosch (en-tête intégré),
plus une table sans en-tête avec axes séparés. Retourne aussi la vérité terrain
(adresses et catégories) pour valider la détection.
"""
from __future__ import annotations

import numpy as np

from .binfile import np_dtype


class _Writer:
    def __init__(self, size: int, seed: int, endian: str):
        self.rng = np.random.default_rng(seed)
        self.buf = bytearray(self.rng.integers(0, 256, size, dtype=np.uint8).tobytes())
        self.endian = endian
        self.truth: list[dict] = []

    def put(self, addr: int, values, dtype: str) -> int:
        dt = np_dtype(dtype, self.endian)
        raw = np.asarray(values)
        if dt.kind in "iu":
            info = np.iinfo(dt)
            raw = np.clip(np.rint(raw), info.min, info.max)
        b = raw.astype(dt).tobytes()
        self.buf[addr:addr + len(b)] = b
        return addr + len(b)

    def kf(self, addr, name, cat, x, y, z_phys, x_dt="u16", z_dt="u16", factor=1.0, offset=0.0):
        """Kennfeld Bosch : [nx][ny][X][Y][Z] — Z stocké ligne par ligne (ny lignes de nx)."""
        nx, ny = len(x), len(y)
        a = self.put(addr, [nx, ny], x_dt)
        xa = a
        a = self.put(a, x, x_dt)
        ya = a
        a = self.put(a, y, x_dt)
        za = a
        z_raw = (np.asarray(z_phys, dtype=float) - offset) / factor
        a = self.put(a, z_raw.ravel(), z_dt)
        self.truth.append(dict(name=name, category=cat, address=za, rows=ny, cols=nx,
                               dtype=z_dt, factor=factor, offset=offset, x_addr=xa, y_addr=ya))
        return a

    def kl(self, addr, name, cat, x, y_phys, x_dt="u16", z_dt="u16", factor=1.0, offset=0.0):
        """Kennlinie : [n][X][Y]."""
        n = len(x)
        a = self.put(addr, [n], x_dt)
        xa = a
        a = self.put(a, x, x_dt)
        za = a
        raw = (np.asarray(y_phys, dtype=float) - offset) / factor
        a = self.put(a, raw, z_dt)
        self.truth.append(dict(name=name, category=cat, address=za, rows=1, cols=n,
                               dtype=z_dt, factor=factor, offset=offset, x_addr=xa))
        return a


def make_demo_bin(fuel: str = "petrol", size: int = 512 * 1024, seed: int = 7,
                  endian: str = "le") -> tuple[bytes, list[dict]]:
    w = _Writer(size, seed, endian)
    # Zones vides
    w.buf[0x70000:0x7FFFF] = b"\xFF" * (0x7FFFF - 0x70000)
    ident = (b"MED17.5.2 P_1234 1037512345 0261S06123 03L906018AB ECUTECH-DEMO"
             if fuel == "petrol" else
             b"EDC17C46 P_1270 1037541234 0281018365 03L906018JL TDI ECUTECH-DEMO")
    w.buf[0x200:0x200 + len(ident)] = ident

    rpm16 = np.array([800, 1200, 1600, 2000, 2400, 2800, 3200, 3600, 4000, 4500, 5000, 5500, 6000, 6500, 7000, 7500])
    temp_raw = (np.array([-30, -10, 0, 20, 40, 60, 80, 100]) + 40) * 10   # factor 0.1 offset -40
    temps = temp_raw * 0.1 - 40

    if fuel == "petrol":
        load_pct = np.array([10, 20, 30, 40, 50, 60, 80, 100, 120, 140, 160, 180])
        load_raw = np.rint(load_pct / 0.0234375)
        R, L = np.meshgrid(rpm16, load_pct)
        ign = np.clip(42 - 0.17 * L + 0.0012 * R, -5, 45)
        w.kf(0x10000, "Allumage optimal", "ignition", rpm16, load_raw, ign, z_dt="u8", factor=0.75)

        boost_load = load_raw[:10]
        R2, L2 = np.meshgrid(rpm16[:12], load_pct[:10])
        boost = 1000 + np.clip((L2 - 40) * 9, 0, 1300) * np.clip(R2 / 3000, 0.3, 1.0)
        w.kf(0x12000, "Consigne pression suralimentation", "boost_target", rpm16[:12], boost_load, boost)

        lam_x = rpm16[::2]
        lam_y = load_raw[4:]
        R3, L3 = np.meshgrid(lam_x, load_pct[4:])
        lam = np.clip(1.0 - np.maximum(0, L3 - 90) * 0.0018 - np.maximum(0, R3 - 4500) * 0.00002, 0.78, 1.0)
        w.kf(0x14000, "Consigne lambda pleine charge", "lambda_target", lam_x, lam_y, lam, factor=1 / 4096)

        trq = np.clip(250 + rpm16 * 0.06, 0, 380)
        trq[-4:] = [370, 350, 330, 300]
        w.kl(0x16000, "Limiteur de couple max", "torque_limiter", rpm16, trq, factor=0.1)

        w.kl(0x16800, "Limiteur de régime", "rev_limiter", temp_raw, [5000, 5500, 6000, 6500, 6800, 6800, 6800, 6800])
        w.kl(0x17000, "Consigne régime ralenti", "idle_target", temp_raw, [1400, 1250, 1150, 1000, 900, 820, 760, 740])
        w.kl(0x17800, "Seuil reprise injection décélération", "overrun_fuel_cut", temp_raw,
             [2200, 2000, 1900, 1700, 1500, 1350, 1250, 1200])

        ovr_load = np.rint(np.array([0, 5, 10, 15, 20, 25]) / 0.0234375)
        R4, L4 = np.meshgrid(rpm16[2:12], np.array([0, 5, 10, 15, 20, 25]))
        ovr = np.clip(-4 + 0.6 * L4 + 0.001 * R4, -10, 20)
        w.kf(0x18000, "Allumage en décélération", "ignition_overrun", rpm16[2:12], ovr_load, ovr,
             z_dt="s8", factor=0.75)
        w.kl(0x18800, "Limiteur vitesse véhicule", "speed_limiter", np.array([600, 700, 800, 900, 1013, 1100]),
             [250] * 6, factor=0.01)
    else:
        pedal = np.array([0, 5, 10, 20, 30, 40, 50, 60, 70, 80, 90, 100])
        pedal_raw = np.rint(pedal / 0.01220703125)
        R, P = np.meshgrid(rpm16[:14], pedal)
        dw = np.clip(P * 0.55 * np.clip(1.25 - R / 9000, 0.6, 1.2), 0, 60)
        w.kf(0x10000, "Volonté conducteur", "driver_wish", rpm16[:14], pedal_raw, dw, factor=0.01)

        boost_p = np.array([1000, 1200, 1400, 1600, 1800, 2000, 2200, 2400, 2600])
        R2, B2 = np.meshgrid(rpm16[:14], boost_p)
        smoke = np.clip(10 + (B2 - 1000) * 0.03, 0, 60) * np.clip(1.1 - R2 / 12000, 0.6, 1)
        w.kf(0x12000, "Limiteur de fumée", "smoke_limiter", rpm16[:14], boost_p, smoke, factor=0.01)

        iq = np.array([0, 5, 10, 20, 30, 40, 50, 60])
        iq_raw = np.rint(iq / 0.01)
        R3, Q3 = np.meshgrid(rpm16[:12], iq)
        bt = 1000 + np.clip(Q3 * 25, 0, 1450) * np.clip(R3 / 2500, 0.4, 1)
        w.kf(0x14000, "Consigne pression suralimentation", "boost_target", rpm16[:12], iq_raw, bt)

        trq = np.clip(200 + rpm16 * 0.12, 0, 420)
        trq[-6:] = [400, 360, 320, 280, 240, 200]
        w.kl(0x16000, "Limiteur de couple max", "torque_limiter", rpm16, trq, factor=0.1)
        w.kl(0x16800, "Limiteur de régime", "rev_limiter", temp_raw, [3800, 4200, 4500, 4800, 5000, 5000, 5000, 5000])
        w.kl(0x17000, "Consigne régime ralenti", "idle_target", temp_raw, [1100, 1000, 950, 900, 850, 820, 800, 800])
        w.kl(0x18800, "Limiteur vitesse véhicule", "speed_limiter", np.array([600, 700, 800, 900, 1013, 1100]),
             [220] * 6, factor=0.01)

    if fuel == "petrol":
        inj_load = np.array([10, 20, 30, 40, 50, 60, 80, 100, 120, 140])
        R5, L5 = np.meshgrid(rpm16[:12], inj_load)
        inj = np.clip(L5 * 0.55 + R5 * 0.0006, 3, 120)
        w.kf(0x1C000, "Quantité de carburant injectée", "injection", rpm16[:12],
             np.rint(inj_load / 0.0234375), inj, factor=0.01)
    else:
        iq_ax = np.array([0, 5, 10, 20, 30, 40, 50, 60])
        R5, Q5 = np.meshgrid(rpm16[:12], iq_ax)
        rail = np.clip(300 + Q5 * 18 + R5 * 0.12, 300, 1800)
        w.kf(0x1C000, "Consigne pression rail", "rail_pressure", rpm16[:12], np.rint(iq_ax / 0.01), rail,
             factor=0.1)

    # Table sans en-tête, axes séparés juste avant (layout « D »)
    ax_x = np.array([1000, 1500, 2000, 2500, 3000, 3500, 4000, 4500, 5000, 5500])
    ax_y = np.array([100, 200, 300, 400, 500, 600, 700, 800])
    a = w.put(0x1A000, ax_x, "u16")
    a = w.put(a, ax_y, "u16")
    X, Y = np.meshgrid(ax_x, ax_y)
    z = 2000 + 0.3 * X + 1.2 * Y
    w.put(a, z.ravel(), "u16")
    w.truth.append(dict(name="Table sans en-tête", category="unknown", address=a, rows=8, cols=10,
                        dtype="u16", factor=1.0, offset=0.0, x_addr=0x1A000))
    _ = temps
    return bytes(w.buf), w.truth
