from pathlib import Path

from ecutech.core.binfile import EcuBinary
from ecutech.core.project import Project
from ecutech import profiles as P
from ecutech.formats import romraider as R

DEF = Path(__file__).parent.parent / "ecutech" / "profiles" / "ms43" / "MS43_ECU_Definitions_11042023.xml"


def _ms43_bin(sig=b"430069", at=0x42):
    b = bytearray(b"\x00" * (512 * 1024))
    b[at:at + len(sig)] = sig
    return bytes(b)


def test_romraider_versions_present():
    vs = R.versions(str(DEF))
    ids = {v["idstring"] for v in vs}
    assert "430069" in ids and "430056" in ids
    # la meilleure définition de chaque version majeure est substantielle
    best = max(v["maps"] for v in vs if v["idstring"] == "430069")
    assert best > 100


def test_romraider_detect_by_signature():
    pack = R.parse(str(DEF), ecu_bytes=_ms43_bin())
    assert "430069" in pack["name"]
    assert R.map_count(pack) > 100


def test_romraider_scaling_and_axes():
    pack = R.parse(str(DEF), select="430069")
    ign = [m for m in pack["maps"] if m["category"] == "ignition" and m["rows"] > 1]
    assert ign, "au moins une carte d'allumage 2D"
    m = ign[0]
    assert m["x_axis"] and m["y_axis"]
    assert m["address"] > 0


def test_profiles_available():
    ids = {a["id"] for a in P.available()}
    assert {"ms43-stock", "ms43x"} <= ids


def test_profiles_suggest_and_autoapply():
    p = Project(EcuBinary(_ms43_bin(), "bmw_430069.bin"))
    sug = P.suggestions_for(p)
    stock = next(s for s in sug if s["id"] == "ms43-stock")
    assert stock["matched"] and stock["firmware"] == "430069"
    # auto_apply applique les adresses exactes
    applied = P.auto_apply(p)
    assert applied and applied["id"] == "ms43-stock"
    assert len(p.maps) > 100
    assert any(m.category == "ignition" for m in p.maps)


def test_profile_not_applied_on_wrong_family():
    # binaire sans signature MS43 → aucun profil appliqué automatiquement
    p = Project(EcuBinary(b"\x11" * (256 * 1024), "mystere.bin"))
    assert P.auto_apply(p) is None


def test_ms43x_xdf_loads():
    pack = P.load("ms43x")
    assert pack["name"] == "MS43X001"
    assert len(pack["maps"]) > 1000
