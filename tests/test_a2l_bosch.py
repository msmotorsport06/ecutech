from ecutech.formats import a2l as A
from ecutech.core.binfile import EcuBinary

ME7 = """
ASAP2_VERSION 1 60
/begin PROJECT ME7_5 "Bosch ME7.5 demo"
  /begin MODULE DIM "demo"
    /begin MOD_COMMON "c" BYTE_ORDER MSB_LAST /end MOD_COMMON
    /begin COMPU_METHOD CM_DEG "deg" RAT_FUNC "%6.2" "degKW"
      COEFFS 0 1 0 0 0 1.333333 /end COMPU_METHOD
    /begin COMPU_METHOD CM_RPM "rpm" LINEAR "%6.0" "1/min"
      COEFFS_LINEAR 40 0 /end COMPU_METHOD
    /begin COMPU_METHOD CM_LOAD "load" RAT_FUNC "%6.2" "mg/stk"
      COEFFS 0 1 0 0 0 0.046875 /end COMPU_METHOD
    /begin RECORD_LAYOUT RL_BYTE FNC_VALUES 1 UBYTE COLUMN_DIR DIRECT /end RECORD_LAYOUT
    /begin RECORD_LAYOUT RL_WAX AXIS_PTS_X 1 UWORD INDEX_INCR DIRECT /end RECORD_LAYOUT
    /begin AXIS_PTS AP_RPM "rpm" 0x81000 nmot RL_WAX 0 CM_RPM 16 0 7000 /end AXIS_PTS
    /begin AXIS_PTS AP_LOAD "load" 0x81040 rl RL_WAX 0 CM_LOAD 12 0 200 /end AXIS_PTS
    /begin CHARACTERISTIC KFZW "ignition" MAP 0x82000 RL_BYTE 0 CM_DEG 0 72
      /begin AXIS_DESCR COM_AXIS nmot CM_RPM 16 0 7000 AXIS_PTS_REF AP_RPM /end AXIS_DESCR
      /begin AXIS_DESCR COM_AXIS rl CM_LOAD 12 0 200 AXIS_PTS_REF AP_LOAD /end AXIS_DESCR
    /end CHARACTERISTIC
    /begin CHARACTERISTIC NMAX "rev limiter" VALUE 0x83000 RL_WAX 0 CM_RPM 0 8000 /end CHARACTERISTIC
    /begin CHARACTERISTIC LDRXN "boost" CURVE 0x84000 RL_BYTE 0 CM_LOAD 0 300
      /begin AXIS_DESCR COM_AXIS nmot CM_RPM 16 0 7000 AXIS_PTS_REF AP_RPM /end AXIS_DESCR
    /end CHARACTERISTIC
  /end MODULE
/end PROJECT
"""

TRICORE = """
/begin PROJECT T "edc17"
 /begin MODULE M "m"
  /begin MOD_COMMON "c" BYTE_ORDER MSB_LAST /end MOD_COMMON
  /begin COMPU_METHOD ID "i" IDENTICAL "%6.0" "-" /end COMPU_METHOD
  /begin RECORD_LAYOUT RB FNC_VALUES 1 UWORD COLUMN_DIR DIRECT /end RECORD_LAYOUT
  /begin CHARACTERISTIC KFMIRL "torque" VALUE 0x80810000 RB 0 ID 0 1000 /end CHARACTERISTIC
 /end MODULE
/end PROJECT
"""


def test_a2l_map_dimensions_and_compu():
    p = A.parse(ME7)
    assert A.map_count(p) == 3
    kfzw = next(m for m in p["maps"] if m["name"] == "KFZW")
    assert kfzw["address"] == 0x82000
    assert kfzw["rows"] == 12 and kfzw["cols"] == 16
    assert kfzw["category"] == "ignition"
    assert abs(kfzw["factor"] - 1.333333) < 1e-4   # inversion RAT_FUNC
    assert kfzw["x_axis"]["length"] == 16 and abs(kfzw["x_axis"]["factor"] - 40) < 1e-6
    assert kfzw["y_axis"]["length"] == 12 and abs(kfzw["y_axis"]["factor"] - 0.046875) < 1e-9


def test_a2l_endian_and_scalar_and_curve():
    p = A.parse(ME7)
    assert p["ecu"]["endian_guess"] == "le"
    nmax = next(m for m in p["maps"] if m["name"] == "NMAX")
    assert nmax["rows"] == 1 and nmax["cols"] == 1 and nmax["category"] == "rev_limiter"
    ldr = next(m for m in p["maps"] if m["name"] == "LDRXN")
    assert ldr["rows"] == 1 and ldr["cols"] == 16 and ldr["category"] == "boost_target"


def test_a2l_tricore_address_offset_auto():
    p = A.parse(TRICORE)
    m = p["maps"][0]
    # 0x80810000 - 0x80000000 = 0x810000
    assert p["_address_offset"] == 0x80000000
    assert m["address"] == 0x810000
    assert m["category"] == "torque_limiter"


def test_a2l_address_offset_explicit_and_validation():
    p = A.parse(TRICORE, address_offset=0x80800000)
    m = p["maps"][0]
    assert m["address"] == 0x10000
    warns = A.validate_addresses(p, 0x200000)  # 2 MiB file → 0x10000 inside
    assert warns == []
    warns2 = A.validate_addresses(p, 0x8000)    # tiny file → out of range
    assert warns2 and "hors du fichier" in warns2[0]


def test_a2l_parse_bytes():
    p = A.parse_bytes(ME7.encode("utf-8"))
    assert A.map_count(p) == 3


def test_bosch_signatures():
    for sig, fam in [(b"EDC15P+", "EDC15"), (b"EDC16C35", "EDC16"), (b"EDC17CP44", "EDC17"),
                     (b"ME7.5", "ME7"), (b"MED9.1", "MED9"), (b"MED17.5.5", "MED17"),
                     (b"MEVD17.2.6", "MEVD17")]:
        buf = bytearray(b"\x00" * 4096); buf[0x100:0x100 + len(sig)] = sig
        info = EcuBinary(bytes(buf), "x.bin").identify()
        assert info.family == fam, f"{sig!r} -> {info.family} (attendu {fam})"
        assert info.manufacturer == "Bosch"
