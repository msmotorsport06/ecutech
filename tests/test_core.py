import binascii
import time

import numpy as np
import pytest

from ecutech.core import EcuBinary, MapFinder, MapClassifier
from ecutech.core import mappack as mp
from ecutech.core.checksum import ChecksumBlock, autodetect, correct_all
from ecutech.core.project import Project
from ecutech.core.synth import make_demo_bin


def scan(data):
    ecu = EcuBinary(data)
    info = ecu.identify()
    maps = MapFinder(ecu).find(deep=True)
    MapClassifier(ecu, info.fuel).classify_all(maps)
    return ecu, info, maps


@pytest.mark.parametrize("fuel", ["petrol", "diesel"])
@pytest.mark.parametrize("endian", ["le", "be"])
def test_detects_and_classifies_all_maps(fuel, endian):
    data, truth = make_demo_bin(fuel, endian=endian)
    ecu, info, maps = scan(data)
    assert info.fuel == fuel
    found = {m.address: m for m in maps}
    for t in truth:
        m = found.get(t["address"])
        assert m is not None, f"manquante : {t['name']}"
        assert (m.rows, m.cols) == (t["rows"], t["cols"]), t["name"]
        assert m.category == t["category"], f"{t['name']}: {m.category}"
        if t["category"] != "unknown":
            assert m.factor == pytest.approx(t["factor"]), t["name"]
    assert len(maps) == len(truth), "faux positifs"


def test_random_file_few_false_positives_and_fast():
    rng = np.random.default_rng(1)
    data = rng.integers(0, 256, 2 * 1024 * 1024, dtype=np.uint8).tobytes()
    t = time.time()
    _, _, maps = scan(data)
    assert time.time() - t < 20
    assert len(maps) <= 5


def test_physical_roundtrip():
    data, _ = make_demo_bin("petrol")
    ecu, _, maps = scan(data)
    ign = next(m for m in maps if m.category == "ignition")
    v = ign.physical(ecu)
    ign.write_physical(ecu, v + 0.75)
    assert np.allclose(ign.physical(ecu), np.minimum(v + 0.75, 255 * 0.75))


def test_mappack_roundtrip_and_relocation(tmp_path):
    data, _ = make_demo_bin("petrol")
    p = Project(EcuBinary(data, "a.bin"))
    p.scan()
    pack = p.export_mappack("test")
    mp.save(pack, tmp_path / "a.ecumap")
    pack2 = mp.load(tmp_path / "a.ecumap")
    assert len(mp.maps_from_pack(pack2)) == len(p.maps)
    # Fichier décalé de 0x100 octets (autre version logicielle)
    shifted = b"\x00" * 0x100 + data[:-0x100]
    maps, log = mp.relocate(pack2, EcuBinary(shifted))
    by_name = {m.name: m for m in maps}
    for m in p.maps:
        if m.end + 0x100 < len(data):
            assert by_name[m.name].address == m.address + 0x100


def test_checksum_autodetect_and_fix():
    data, _ = make_demo_bin("petrol")
    buf = bytearray(data)
    crc = binascii.crc32(bytes(buf[:-4]) + b"\x00" * 4) & 0xFFFFFFFF
    buf[-4:] = crc.to_bytes(4, "little")
    ecu = EcuBinary(bytes(buf))
    blocks = autodetect(ecu)
    assert any(b.algorithm == "crc32" and b.store_at == len(buf) - 4 for b in blocks)
    ecu.data[0x10040] ^= 0xFF
    blk = next(b for b in blocks if b.algorithm == "crc32")
    assert not blk.verify(ecu.data)
    rep = correct_all(ecu, [blk])
    assert rep.corrected == 1 and blk.verify(ecu.data)


def test_sum16_block():
    ecu = EcuBinary(bytes(range(256)) * 16)
    b = ChecksumBlock(0, 4096, 4094, "sum16_le", "le", False)
    b.correct(ecu)
    assert b.verify(ecu.data)


def test_project_save_load_undo(tmp_path):
    data, _ = make_demo_bin("diesel")
    p = Project(EcuBinary(data, "d.bin"))
    p.scan()
    p.checkpoint("x")
    p.ecu.data[100] ^= 0xFF
    assert p.diff()
    p.save(tmp_path / "d.ecuproj")
    q = Project.load(tmp_path / "d.ecuproj")
    assert len(q.maps) == len(p.maps) and bytes(q.ecu.data) == bytes(p.ecu.data)
    p.undo()
    assert not p.diff()


@pytest.mark.parametrize("fuel", ["petrol", "diesel"])
def test_thorough_keeps_all_and_no_regression(fuel):
    data, truth = make_demo_bin(fuel)
    ecu = EcuBinary(data)
    base = {m.address for m in MapFinder(ecu).find(deep=True)}
    full = {m.address for m in MapFinder(ecu).find(deep=True, thorough=True)}
    # exhaustif ne doit jamais perdre une carte trouvée en mode normal
    assert base <= full
    for t in truth:
        assert t["address"] in full


def test_thorough_no_false_positive_explosion_on_random():
    rng = np.random.default_rng(5)
    data = rng.integers(0, 256, 1024 * 1024, dtype=np.uint8).tobytes()
    maps = MapFinder(EcuBinary(data)).find(deep=True, thorough=True)
    assert len(maps) <= 12
