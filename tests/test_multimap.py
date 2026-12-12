import numpy as np
import pytest

from ecutech.core import banks, multimap
from ecutech.core.binfile import EcuBinary, np_dtype
from ecutech.core.project import Project
from ecutech.core.synth import make_demo_bin


def demo_project(fuel="petrol"):
    p = Project(EcuBinary(make_demo_bin(fuel)[0]))
    p.scan(thorough=True)
    return p


def test_all_maps_identified_or_characterized():
    for fuel in ("petrol", "diesel"):
        p = demo_project(fuel)
        for m in p.maps:
            assert not m.name.startswith("Map_"), f"carte anonyme : {m.summary()}"
            assert m.name  # un nom pour chaque carte


def test_no_false_banks_on_normal_file():
    for fuel in ("petrol", "diesel"):
        assert demo_project(fuel).banks == []


def test_duplicate_banks_detected():
    buf = bytearray(make_demo_bin("petrol")[0])

    def put(a, vals, dt):
        b = np.asarray(vals).astype(np_dtype(dt, "le")).tobytes()
        buf[a:a + len(b)] = b
        return a + len(b)

    nx, ny = 8, 6
    ax_x = np.arange(1000, 1000 + nx * 400, 400)[:nx]
    ax_y = np.arange(0, ny * 20, 20)[:ny]
    X, Y = np.meshgrid(ax_x, ax_y)
    z = 1000 + 0.3 * X + 1.0 * Y
    for k in range(3):
        a = put(0x30000 + k * 0x400, [nx, ny], "u16")
        a = put(a, ax_x, "u16")
        a = put(a, ax_y, "u16")
        put(a, z.ravel(), "u16")
    p = Project(EcuBinary(bytes(buf)))
    p.scan(thorough=True)
    assert any(len(g.map_ids) >= 3 for g in p.banks)


def test_selector_detected():
    buf = bytearray(make_demo_bin("petrol")[0])
    # petite table d'index 0..2 avec axe croissant devant
    ax = np.arange(100, 100 + 6 * 50, 50, dtype=np.uint16)[:6]
    sel = np.array([0, 1, 2, 2, 1, 0], dtype=np.uint16)
    a = 0x40000
    buf[a:a + 6] = np.array([6], dtype="<u2").tobytes() + b"\x00" * 4  # header-ish
    # place curve [n][axis][data]
    import struct
    buf[a:a + 2] = struct.pack("<H", 6)
    buf[a + 2:a + 2 + 12] = ax.astype("<u2").tobytes()
    buf[a + 14:a + 14 + 12] = sel.astype("<u2").tobytes()
    p = Project(EcuBinary(bytes(buf)))
    p.scan(thorough=True)
    assert any(m.category == "map_switch" for m in p.maps)


def test_multimap_separate_files():
    p = demo_project()
    res = multimap.build(p, multimap.PRESETS["road_track"])
    assert len(res.variants) == 3
    assert res.variants[0].changed_bytes == 0           # Origine
    assert res.variants[1].changed_bytes > 0            # Stage 1
    assert all(len(v.data) == 512 * 1024 for v in res.variants)
    assert not res.switched and res.warnings            # pas de profil → avertissement


def test_multimap_internal_switch_with_profile():
    p = demo_project()
    trq = next(m for m in p.maps if m.category == "torque_limiter")
    p.multimap = {"selector": {"address": 0x50000, "dtype": "u8", "default": 1},
                  "banks": [{"map": "torque_limiter", "addresses": [0x51000, 0x52000, 0x53000]}]}
    res = multimap.write_switched(p, multimap.PRESETS["road_track"])
    assert res.switched
    assert p.ecu.data[0x50000] == 1
    b0 = p.ecu.read_array(0x51000, trq.cols, trq.dtype)
    b1 = p.ecu.read_array(0x52000, trq.cols, trq.dtype)
    assert not np.array_equal(b0, b1)


def test_multimap_max_mode_pushes_further():
    p = demo_project()
    road = multimap.build(p, [{"name": "S2", "steps": [{"solution": "stage2", "params": {}}]}])
    trk = multimap.build(p, [{"name": "S2", "steps": [{"solution": "stage2", "params": {}}]}], max_mode=True)
    assert trk.variants[0].changed_bytes >= road.variants[0].changed_bytes
