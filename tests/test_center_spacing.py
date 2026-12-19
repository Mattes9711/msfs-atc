"""Milestone 13 D, Center's speeds on the descent behind an arrival ahead (the user, 2026-12-19: "unter 10 Meilen",
then "noch einmal auf 250")."""
from dataclasses import replace

import pytest

from atc.airport.geo import bearing_deg
from atc.controller.controller import Controller
from atc.flightplan.track import track_ahead
from atc.intent.parser import parse
from tests.test_centers import CS, NORTH
from tests.test_descent import MUNICH
from tests.test_descent_steps import ONE, cruising
from tests.test_enroute import SIMBRIEF
from tests.test_ground_flow import confirmed
from tests.test_traffic_picture import plane

REDUCE_280 = f"{CS}, reduce speed two eight zero knots, traffic ahead"
REDUCE_250 = f"{CS}, reduce speed two fife zero knots, traffic ahead"
RESUME = f"{CS}, resume normal speed"


def arrival(s, gap_nm, alt_ft=21000, gs=360, turn=0, oid=7):
    """An aircraft gap_nm ahead of us along the route."""
    me = s.sim.read()
    way = [(lat, lon) for _, lat, lon in track_ahead(SIMBRIEF.waypoints, MUNICH, me.lat, me.lon, every_nm=1.0)]
    i = round(gap_nm) - 1
    course = bearing_deg(*way[i], *way[i + 1])
    return plane(*way[i], alt=alt_ft, gs=gs, hdg=(course + turn) % 360, ground=False, oid=oid)


def follow(s, gap_nm, **kw):
    """The same aircraft seen twice: 2000 ft higher before, so it has come down."""
    t = arrival(s, gap_nm, **kw)
    s.atc.update_traffic([replace(t, alt_ft=t.alt_ft + 2000)])
    s.atc.update_traffic([t])
    return s.tick()


@pytest.fixture
def descending(eddh, eddm):
    """At FL250 on the way down to FL220, about 300 knots indicated."""
    s = cruising(eddh, eddm, ONE)
    s.tick()
    assert confirmed(s.say(NORTH, "when ready descend flight level 220, Lufthansa 4AB"))
    me = s.sim.read()
    lat, lon = next((lat, lon) for nm, lat, lon in track_ahead(SIMBRIEF.waypoints, MUNICH, me.lat, me.lon)
                    if nm >= 36)  # 90 miles to go
    s.sim.update(lat=lat, lon=lon, alt_msl_ft=25000, ground_speed_kt=450)
    assert s.tick() == []
    return s


def test_catching_up_280_then_250_then_normal_speed(descending):
    s = descending
    assert follow(s, 12) == []  # far enough
    assert follow(s, 9) == [REDUCE_280]
    assert confirmed(s.say(NORTH, "reduce speed 280 knots, Lufthansa 4AB"))
    s.sim.update(ground_speed_kt=420)
    assert s.tick() == [] and follow(s, 9) == []  # given time
    assert follow(s, 8) == [REDUCE_250]
    assert confirmed(s.say(NORTH, "speed 250 knots, Lufthansa 4AB"))
    assert follow(s, 6) == []  # twice at most
    assert follow(s, 12) == []  # not clear yet
    assert follow(s, 14) == [RESUME]
    assert s.atc.assigned_speed is None and s.tick() == []
    assert s.say(NORTH, "resuming normal speed, Lufthansa 4AB") == []


def test_the_one_ahead_gone_is_clear_after_a_while(descending):
    s = descending
    assert follow(s, 8) == [REDUCE_280]
    s.say(NORTH, "reduce speed 280 knots, Lufthansa 4AB")
    s.atc.update_traffic([])  # LiveTraffic drops out
    assert all(s.tick() == [] for _ in range(19))
    assert s.tick() == [RESUME]


@pytest.mark.parametrize("doubt", [
    dict(turn=90), dict(turn=180),  # not flying our way
    dict(alt_ft=29000),  # above us
    dict(alt_ft=9000),  # so low here it lands somewhere before
    dict(gs=445),  # as fast as we are
])
def test_in_doubt_nothing_is_said(descending, doubt):
    assert follow(descending, 8, **doubt) == []


def test_an_aircraft_that_has_not_come_down_is_no_arrival(descending):
    s = descending
    s.atc.update_traffic([arrival(s, 8)])
    assert s.tick() == []  # level or climbing, or just seen
    s.atc.update_traffic([arrival(s, 8, alt_ft=20500)])
    s.atc.update_traffic([arrival(s, 8, alt_ft=21500)])
    assert s.tick() == []


def test_beside_the_route_is_not_ahead(descending):
    s = descending
    t = arrival(s, 8)
    for alt in (23000, 21000):
        s.atc.update_traffic([replace(t, lon=t.lon + 0.2, alt_ft=alt)])  # about 8 nm
    assert s.tick() == []


def test_slow_already_gets_250_or_nothing(descending):
    s = descending
    s.sim.update(ground_speed_kt=410)  # 273 knots indicated: 280 would mean faster
    assert follow(s, 8) == [REDUCE_250]
    s.atc._set_pending(())
    s.atc.center_speeds_given = 0
    s.sim.update(ground_speed_kt=385)
    assert follow(s, 7) == []


def test_not_in_cruise_not_for_a_light_aircraft_not_below_fl100(descending):
    s = descending
    s.sim.update(alt_msl_ft=34800)
    assert follow(s, 8, alt_ft=30000) == []
    s.sim.update(alt_msl_ft=9500)
    s.atc.descent_more = False
    assert follow(s, 8, alt_ft=8000, gs=250) == []
    s.sim.update(alt_msl_ft=25000)
    s.atc.plan = replace(s.atc.plan, aircraft="C172")
    assert follow(s, 8) == []


def test_with_a_crossing_restriction_only_with_miles_to_spare(descending):
    s = descending
    fix = next(w for w in SIMBRIEF.waypoints if w.ident == "LANDU")
    st = s.sim.read()
    to_fix = s.atc._track_to_fix_nm(fix, st)
    for spare, expected in ((2, []), (4, [REDUCE_280])):  # the descent is planned with 4 to 5
        s.atc.crossing_watch = (fix, 25000 - (to_fix - spare) / 3 * 1000, None, "", None)
        assert follow(s, 8) == expected


def test_resuming_is_an_acknowledgement():
    assert parse("resume normal speed, Lufthansa 4AB", "DLH4AB").kind == "acknowledge"


def test_no_two_parts_of_the_controller_share_a_method_name():
    """The parts (mixins) are one object: a second method of the same name silently replaces the first (13 B and D)."""
    seen = {}
    for part in Controller.__mro__[:-1]:
        for name, value in vars(part).items():
            if callable(value) and not name.startswith("__"):
                assert name not in seen, f"{name} in {part.__name__} and {seen[name]}"
                seen[name] = part.__name__
