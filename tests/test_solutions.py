import numpy as np
import pytest

from ecutech.core.binfile import EcuBinary
from ecutech.core.project import Project
from ecutech.core.synth import make_demo_bin
from ecutech.solutions import SOLUTIONS, Context, apply_result, run_operations


def project(fuel):
    p = Project(EcuBinary(make_demo_bin(fuel)[0]))
    p.scan()
    return p, Context(p.ecu, p.info, p.maps, p.fuel)


def get(ctx, cat):
    return next(m for m in ctx.maps if m.category == cat)


def test_stage1_petrol():
    p, ctx = project("petrol")
    trq = get(ctx, "torque_limiter").physical(p.ecu)
    boost = get(ctx, "boost_target").physical(p.ecu)
    res = SOLUTIONS["stage1"].run(ctx, {})
    assert {m.category for m in res.modifications} >= {"torque_limiter", "boost_target"}
    apply_result(ctx, res)
    trq2 = get(ctx, "torque_limiter").physical(p.ecu)
    boost2 = get(ctx, "boost_target").physical(p.ecu)
    assert np.allclose(trq2, trq * 1.2, atol=0.11)
    assert boost2.max() <= 2500 and np.all(boost2 >= boost)
    # Faible charge inchangée (modifications progressives)
    assert np.allclose(boost2[0], boost[0])


def test_stage2_diesel_increases_iq_and_respects_safety():
    p, ctx = project("diesel")
    dw = get(ctx, "driver_wish").physical(p.ecu)
    res = SOLUTIONS["stage2"].run(ctx, {"iq_pct": 40})
    apply_result(ctx, res)
    dw2 = get(ctx, "driver_wish").physical(p.ecu)
    assert dw2.max() > dw.max()
    assert np.all(dw2 <= dw * 1.5 + 0.02)
    assert {"smoke_limiter", "torque_limiter", "boost_target"} <= {m.category for m in res.modifications}


def test_pops_bangs_only_warm_and_in_window():
    p, ctx = project("petrol")
    ovr = get(ctx, "ignition_overrun")
    before = ovr.physical(p.ecu)
    fc = get(ctx, "overrun_fuel_cut").physical(p.ecu)
    res = SOLUTIONS["pops_bangs"].run(ctx, {"intensity": "moyen", "rpm_min": 2000, "rpm_max": 5000})
    apply_result(ctx, res)
    after = ovr.physical(p.ecu)
    rpm = ovr.x_values(p.ecu)
    inside = (rpm >= 2000) & (rpm <= 5000)
    assert np.all(after[:, inside] <= -12 + 0.76)
    assert np.allclose(after[:, ~inside], before[:, ~inside])
    fc2 = get(ctx, "overrun_fuel_cut").physical(p.ecu).ravel()
    assert fc2[0] == fc.ravel()[0]  # moteur froid inchangé
    assert fc2[-1] == 5000


def test_deep_idle_respects_minimum():
    p, ctx = project("petrol")
    res = SOLUTIONS["deep_idle"].run(ctx, {"drop_rpm": 300, "min_rpm": 700})
    apply_result(ctx, res)
    idle = get(ctx, "idle_target").physical(p.ecu).ravel()
    assert idle.min() >= 700 - 1


def test_hardcut_warns_without_launch_map_and_sets_rev_limit():
    p, ctx = project("petrol")
    res = SOLUTIONS["hardcut"].run(ctx, {"rev_limit": 7200})
    assert any("launch" in w.lower() for w in res.warnings)
    apply_result(ctx, res)
    assert get(ctx, "rev_limiter").physical(p.ecu).max() == 7200


def test_safety_caps_ignition():
    p, ctx = project("petrol")
    ign = get(ctx, "ignition")
    before = ign.physical(p.ecu)
    res = run_operations(ctx, [dict(map_id=ign.id, operation="add", value=20)])
    apply_result(ctx, res)
    assert np.all(ign.physical(p.ecu) <= before + 4.0 + 1e-6)
    assert res.warnings


def test_missing_maps_reported():
    p, ctx = project("petrol")
    ctx.maps = []
    res = SOLUTIONS["stage1"].run(ctx, {})
    assert not res.ok and res.warnings


@pytest.mark.parametrize("sid", list(SOLUTIONS))
def test_every_solution_runs(sid):
    for fuel in ("petrol", "diesel"):
        _, ctx = project(fuel)
        SOLUTIONS[sid].run(ctx, {})


def test_max_mode_pushes_further_than_road():
    p1, c1 = project("petrol")
    r_road = SOLUTIONS["stage2"].run(c1, {})
    p2, c2 = project("petrol")
    r_max = SOLUTIONS["stage2"].run(c2, {"max_mode": True})
    assert r_max.profile == "track" and r_max.params["torque_pct"] == 70
    apply_result(c1, r_road)
    apply_result(c2, r_max)
    assert get(c2, "boost_target").physical(p2.ecu).max() > get(c1, "boost_target").physical(p1.ecu).max()
    assert get(c2, "torque_limiter").physical(p2.ecu).max() > get(c1, "torque_limiter").physical(p1.ecu).max()


def test_track_profile_still_has_hard_limits():
    p, ctx = project("petrol")
    ign = get(ctx, "ignition")
    before = ign.physical(p.ecu)
    res = run_operations(ctx, [dict(map_id=ign.id, operation="add", value=30)], profile="track")
    apply_result(ctx, res)
    assert np.all(ign.physical(p.ecu) <= before + 8.0 + 1e-6)


def test_e85_and_rail():
    p, ctx = project("petrol")
    inj = get(ctx, "injection").physical(p.ecu)
    apply_result(ctx, SOLUTIONS["e85"].run(ctx, {}))
    assert np.allclose(get(ctx, "injection").physical(p.ecu), inj * 1.3, atol=0.011)
    p, ctx = project("diesel")
    rail = get(ctx, "rail_pressure").physical(p.ecu)
    apply_result(ctx, SOLUTIONS["rail"].run(ctx, {"pct": 10}))
    rail2 = get(ctx, "rail_pressure").physical(p.ecu)
    assert rail2.max() > rail.max() and np.allclose(rail2[0], rail[0])


def test_pedal_sport_keeps_full_load():
    p, ctx = project("diesel")
    dw = get(ctx, "driver_wish").physical(p.ecu)
    apply_result(ctx, SOLUTIONS["pedal_sport"].run(ctx, {"pct": 40}))
    dw2 = get(ctx, "driver_wish").physical(p.ecu)
    assert np.allclose(dw2[-1], dw[-1]) and dw2[5].sum() > dw[5].sum() and dw2.max() <= dw.max() + 0.01


def test_max_mode_every_solution():
    for sid, sol in SOLUTIONS.items():
        _, ctx = project("diesel" if sid == "rail" else "petrol")
        res = sol.run(ctx, {"max_mode": True})
        assert res.profile == "track"
