import zipfile
from pathlib import Path

import pytest

from ecutech.core import a2l_library as LIB
from ecutech.core.binfile import EcuBinary
from ecutech.core.project import Project

A2L_TMPL = """
/begin PROJECT {name} "demo"
 /begin MODULE M "m"
  /begin MOD_PAR "p" EPK "{epk}" ADDR_EPK 0x80000000 /end MOD_PAR
  /begin MOD_COMMON "c" BYTE_ORDER MSB_LAST /end MOD_COMMON
  /begin COMPU_METHOD ID "i" IDENTICAL "%6.0" "-" /end COMPU_METHOD
  /begin RECORD_LAYOUT RB FNC_VALUES 1 UWORD COLUMN_DIR DIRECT /end RECORD_LAYOUT
  /begin CHARACTERISTIC KFMIRL "torque" VALUE 0x10000 RB 0 ID 0 1000 /end CHARACTERISTIC
 /end MODULE
/end PROJECT
"""


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    user = tmp_path / "a2l"
    monkeypatch.setattr(LIB, "USER_DIR", user)
    monkeypatch.setattr(LIB, "INDEX_CACHE", user / "index.json")
    # vider le dossier bundled pour un test déterministe
    monkeypatch.setattr(LIB, "BUNDLED_DIR", tmp_path / "bundled_empty")
    yield


def _write(tmp, name, epk):
    p = tmp / f"{name}.a2l"
    p.write_text(A2L_TMPL.format(name=name, epk=epk), encoding="utf-8")
    return p


def test_add_and_index(tmp_path):
    _src = _write(tmp_path, "edc17cp", "EDC17CP44_1037500000")
    LIB.add_path(str(_src))
    idx = LIB.index()
    assert len(idx) == 1
    assert idx[0]["epk"] == "EDC17CP44_1037500000"
    assert idx[0]["characteristics"] == 1


def test_add_zip(tmp_path):
    a = _write(tmp_path, "me7", "ME75_VAG_0001")
    b = _write(tmp_path, "med9", "MED91_VAG_0002")
    z = tmp_path / "pack.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.write(a, a.name); zf.write(b, b.name)
    added = LIB.add_path(str(z))
    assert len(added) == 2
    assert {e["epk"] for e in LIB.index()} == {"ME75_VAG_0001", "MED91_VAG_0002"}


def test_match_by_epk_in_bin(tmp_path):
    _write_src = _write(tmp_path, "edc17", "EDC17_UNIQUE_EPK_123")
    LIB.add_path(str(_write_src))
    buf = bytearray(b"\x00" * (2 * 1024 * 1024))
    buf[0x2000:0x2000 + 20] = b"EDC17_UNIQUE_EPK_123"
    p = Project(EcuBinary(bytes(buf), "ecu.bin"))
    matches = LIB.match(LIB._EcuView(p))
    assert matches[0]["matched"] is True
    assert matches[0]["epk"] == "EDC17_UNIQUE_EPK_123"


def test_auto_apply_applies_maps(tmp_path):
    LIB.add_path(str(_write(tmp_path, "edc", "EPK_AUTO_APPLY_9")))
    buf = bytearray(b"\x00" * (2 * 1024 * 1024))
    buf[0x100:0x100 + 15] = b"EPK_AUTO_APPLY_9"[:15]
    buf[0x100:0x100 + len(b"EPK_AUTO_APPLY_9")] = b"EPK_AUTO_APPLY_9"
    p = Project(EcuBinary(bytes(buf), "ecu.bin"))
    applied = LIB.auto_apply(p)
    assert applied and applied["epk"] == "EPK_AUTO_APPLY_9"
    assert any(m.name == "KFMIRL" for m in p.maps)


def test_remove_user_entry(tmp_path):
    LIB.add_path(str(_write(tmp_path, "x", "EPK_X")))
    eid = LIB.index()[0]["id"]
    assert LIB.remove(eid) is True
    assert LIB.index() == []
