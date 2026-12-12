from pathlib import Path

from ecutech.core.binfile import EcuBinary
from ecutech.core.project import Project
from ecutech.core.synth import make_demo_bin
from ecutech.core import multimap
from ecutech.formats import xdf as xdf_fmt

XDF = """<?xml version="1.0"?>
<XDFFORMAT version="1.60"><XDFHEADER><deftitle>MS43 test</deftitle></XDFHEADER>
<XDFTABLE><title>Ignition Main</title>
<XDFAXIS id="x"><EMBEDDEDDATA mmedaddress="0x10004" mmedelementsizebits="16" mmedcolcount="16" mmedtypeflags="0x02"/><units>RPM</units></XDFAXIS>
<XDFAXIS id="y"><EMBEDDEDDATA mmedaddress="0x10024" mmedelementsizebits="16" mmedcolcount="12" mmedtypeflags="0x02"/><units>%</units></XDFAXIS>
<XDFAXIS id="z"><EMBEDDEDDATA mmedaddress="0x1003C" mmedelementsizebits="8" mmedrowcount="12" mmedcolcount="16" mmedtypeflags="0x00"/><units>deg</units><MATH equation="X*0.75"/></XDFAXIS>
</XDFTABLE>
<XDFCONSTANT><title>Rev limiter</title>
<EMBEDDEDDATA mmedaddress="0x12000" mmedelementsizebits="16" mmedtypeflags="0x02"/><MATH equation="X*0.25"/></XDFCONSTANT>
</XDFFORMAT>"""


def test_xdf_parse_addresses_and_conversion():
    pack = xdf_fmt.parse(XDF)
    assert xdf_fmt.map_count(pack) == 2
    ign = next(m for m in pack["maps"] if m["name"] == "Ignition Main")
    assert ign["address"] == 0x1003C
    assert ign["rows"] == 12 and ign["cols"] == 16
    assert ign["category"] == "ignition"
    assert abs(ign["factor"] - 0.75) < 1e-9


def test_xdf_parse_bytes_matches_text():
    a = xdf_fmt.parse(XDF)
    b = xdf_fmt.parse_bytes(XDF.encode("utf-8"))
    assert xdf_fmt.map_count(a) == xdf_fmt.map_count(b)


def test_xdf_base_override_shifts_addresses():
    pack = xdf_fmt.parse(XDF, base_override=0x8000)
    ign = next(m for m in pack["maps"] if m["name"] == "Ignition Main")
    assert ign["address"] == 0x8000 + 0x1003C


def test_xdf_applies_to_demo_bin():
    data, _ = make_demo_bin("petrol")
    p = Project(EcuBinary(data, "demo.bin"))
    pack = xdf_fmt.parse(XDF)
    p.apply_mappack(pack, relocate=False)
    assert any(m.name == "Ignition Main" for m in p.maps)


def test_ms43_preset_exists():
    assert "ms43" in multimap.PRESETS
    names = [v["name"] for v in multimap.PRESETS["ms43"]]
    assert len(names) == 3


def test_ms43_options_catalog_excludes_emissions():
    keys = {o["key"] for o in multimap.MS43_OPTIONS}
    assert "stage1" in keys and "hardcut" in keys
    # aucune option de suppression d'émissions
    forbidden = {"egr", "dpf", "fap", "cat", "o2", "scr", "adblue"}
    assert not (keys & forbidden)
    for o in multimap.MS43_OPTIONS:
        assert o["solution"] in __import__("ecutech.solutions", fromlist=["SOLUTIONS"]).SOLUTIONS


def test_ms43_variant_builder():
    v = multimap.ms43_variant("Piste", ["stage1", "hardcut", "bad_key"], max_mode=True)
    assert v["name"] == "Piste"
    assert len(v["steps"]) == 2
    assert all(s["params"].get("max_mode") for s in v["steps"])


def test_ms4x_signatures_detect():
    buf = bytearray(b"\x00" * (512 * 1024))
    buf[0x40:0x44] = b"MS43"
    info = EcuBinary(bytes(buf), "bmw.bin").identify()
    assert info.family == "MS43"
    assert info.manufacturer == "Siemens/Continental"

    buf2 = bytearray(b"\x00" * (512 * 1024))
    buf2[0x40:0x44] = b"MS42"
    assert EcuBinary(bytes(buf2), "bmw.bin").identify().family == "MS42"
