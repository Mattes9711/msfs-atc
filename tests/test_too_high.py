"""Milestone 12 E: too high. The user, 2026-12-12: the crossing restriction watched, "vorher warnen"; on the
approach "Erst expedite, dann Strecke": "expedite descent", then a longer downwind with the new track miles."""
from atc.controller import readback as rb
from atc.controller import vectors
from atc.controller.suggest import readback_part
from tests.test_air_flow import HAMBURG_APPROACH
from tests.test_descent import cruising, point
from tests.test_descent_constraints import low_star
from tests.test_enroute import CS
from tests.test_ground_flow import confirmed
from tests.test_transition_shortcut import fly, miles

EXPEDITE_LANDU = f"{CS}, expedite descent, cross Landu at or below flight level one hundred"


def given_with_crossing(eddh, eddm):
    s = cruising(eddh, eddm, "TIPAM")
    s.atc.procedures = low_star(10000)
    aberu, tipam = point("ABERU"), point("TIPAM")
    s.sim.update(lat=(aberu.lat + tipam.lat) / 2, lon=(aberu.lon + tipam.lon) / 2)
    [descent] = s.tick()
    assert "when ready descend flight level one hundred, cross Landu" in descent
    assert confirmed(s.say(HAMBURG_APPROACH, "when ready descend flight level 100, Lufthansa 4AB"))
    return s


def test_still_high_past_the_top_of_descent_center_warns_once(eddh, eddm):
    s = given_with_crossing(eddh, eddm)
    s.sim.update(**dict(zip(("lat", "lon"), (point("TIPAM").lat, point("TIPAM").lon))))
    assert s.tick() == []  # the top of descent still ahead: "when ready"
    s.sim.update(lat=point("TIVDA").lat, lon=point("TIVDA").lon)  # past it, still at FL300
    assert s.tick() == [EXPEDITE_LANDU]
    assert readback_part(s.atc.pending[0]) == "expediting descent flight level 100"
    assert confirmed(s.say(HAMBURG_APPROACH, "expediting descent flight level 100, Lufthansa 4AB"))
    assert s.tick() == []  # once


def test_descending_in_time_no_warning(eddh, eddm):
    s = given_with_crossing(eddh, eddm)
    s.sim.update(lat=point("TIVDA").lat, lon=point("TIVDA").lon, alt_msl_ft=14000)
    assert s.tick() == []


def test_a_slow_descent_on_the_approach_expedite_first_then_a_longer_downwind(eddh, eddm):
    pilot = fly(eddh, eddm, 16000)
    pilot.rate_fpm = pilot.expedite_fpm = 600  # far too slow for the direct to DM429, also when told to expedite
    pilot.fly_until(lambda: pilot.approach_cleared)
    texts = [c for c, *_ in pilot.calls]
    expedite = [i for i, c in enumerate(texts) if "expedite descent altitude fife thousand feet" in c]
    extended = [i for i, c in enumerate(texts) if "extending downwind for descent" in c]
    assert len(expedite) == 1 and len(extended) == 1 and expedite[0] < extended[0], texts
    assert texts[extended[0]].endswith(" track miles to touchdown")
    [(cleared, along, _, alt)] = [c for c in pilot.calls if "cleared ILS approach" in c[0]]
    assert not vectors.above_glide_path(alt - eddm.elevation_ft, along - vectors.INTERCEPT_RUN_NM), (cleared, alt)


def test_descending_well_nothing_said(eddh, eddm):
    pilot = fly(eddh, eddm, 10000)
    pilot.fly_until(lambda: pilot.approach_cleared)
    assert not any("expedite" in c or "extending" in c for c, *_ in pilot.calls)


def test_the_readback_of_expedite():
    item = rb.Item("altitude_ft", 5000, "expedite descent altitude fife thousand feet")
    assert readback_part(item) == "expediting descent 5000 feet"
