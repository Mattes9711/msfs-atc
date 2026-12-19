"""Milestone 13 A, the descent in steps (the user, 2026-12-19: the next Center "gleich beim Check-in", and a step
halfway "auch im selben Center"): each Center clears down to the level the aircraft has at its border."""
from dataclasses import replace

from atc.airport.geo import distance_nm
from atc.airspace.centers import CenterSectors
from atc.controller.common import center_station
from atc.controller.suggest import suggestion
from atc.flightplan.track import track_ahead, track_to_go_nm
from tests.test_centers import CS, NORTH, SOUTH, box
from tests.test_descent import MUNICH, point
from tests.test_descent_constraints import low_star
from tests.test_enroute import SIMBRIEF, with_departure
from tests.test_ground_flow import confirmed

TWO = CenterSectors([box("North Radar", "T1", NORTH, 49.6, 55.0), box("South Radar", "T2", SOUTH, 47.5, 49.6)])
ONE = CenterSectors([box("North Radar", "T1", NORTH, 47.5, 55.0)])


def cruising(eddh, eddm, sectors, at="TIPAM", alt_ft=35000, star=None):
    """Level with North Radar at a point of the SimBrief route, the descent due."""
    s = with_departure(eddh, eddm, sectors=sectors)
    s.atc.procedures = star
    s.atc.phase, s.atc.pending, s.atc.call_next = "enroute", (), None
    w = point(at)
    s.atc.center = center_station(sectors.at(w.lat, w.lon, alt_ft))
    s.atc.cleared_level = f"FL{alt_ft // 100}"
    s.sim.update(lat=w.lat, lon=w.lon, alt_msl_ft=alt_ft, alt_agl_ft=alt_ft - 1500, ground_speed_kt=450,
                 on_ground=False, com1_khz=s.atc.center.freq.khz)
    return s


def move(s, at, alt_ft):
    w = point(at)
    s.sim.update(lat=w.lat, lon=w.lon, alt_msl_ft=alt_ft)
    return s.tick()


def test_the_way_ahead_is_the_one_the_track_miles_count():
    a = point("TIPAM")
    way = list(track_ahead(SIMBRIEF.waypoints, MUNICH, a.lat, a.lon))
    total = track_to_go_nm(SIMBRIEF.waypoints, MUNICH, a.lat, a.lon)
    assert total - 2 <= way[-1][0] <= total and distance_nm(*way[-1][1:], *MUNICH) <= 2.1
    assert all(abs(b[0] - c[0] - 2) < 1e-6 for c, b in zip(way, way[1:]))
    landu = point("LANDU")  # direct there: no point off the straight line
    direct = list(track_ahead(SIMBRIEF.waypoints, MUNICH, a.lat, a.lon, "LANDU"))
    assert min(distance_nm(lat, lon, landu.lat, landu.lon) for _, lat, lon in direct) <= 1.0
    assert direct[-1][0] <= way[-1][0]


def test_down_to_the_border_then_the_next_center_goes_on_at_the_check_in(eddh, eddm):
    s = cruising(eddh, eddm, TWO)
    [first] = s.tick()
    assert first.startswith(f"{CS}, when ready descend flight level ") and "expect ILS" in first
    step = s.atc.pending[0].value
    assert 200 <= step <= 310 and step % 10 == 0 and s.atc.descent_more
    assert confirmed(s.say(NORTH, f"when ready descend flight level {step}, Lufthansa 4AB"))
    out, i = [], 0
    for w in ("TIVDA", "EXUSI", "LULAR", "RDG", "GOMAX", "VESIX"):
        i += 1
        if point(w).lat < 49.6:
            out = move(s, w, step * 100 + 2600)
            break
    assert out and "contact South Radar" in out[0], out
    assert confirmed(s.say(NORTH, "contact South Radar 129.100, Lufthansa 4AB"))
    s.sim.update(com1_khz=SOUTH)
    s.atc.state = s.sim.read()
    assert suggestion(s.atc)["text"] == (f"South Radar, Lufthansa 4AB, passing flight level {step + 26}, descending "
                                         f"flight level {step}")
    [check_in] = s.say(SOUTH, f"South Radar, Lufthansa 4AB, passing flight level {step + 26}, descending flight level "
                              f"{step}")
    assert check_in.startswith(f"{CS}, South Radar, identified, descend flight level ")
    assert s.atc.pending[0].value < step


def test_a_long_descent_in_one_sector_has_a_step_halfway(eddh, eddm):
    s = cruising(eddh, eddm, ONE)
    assert s.tick()[0].startswith(f"{CS}, when ready descend flight level two two zero")  # FL350 to FL100: halfway
    assert confirmed(s.say(NORTH, "when ready descend flight level 220, Lufthansa 4AB"))
    assert move(s, "RDG", 26000) == []  # not close to it yet
    assert move(s, "RDG", 24400) == [f"{CS}, descend flight level one hundred"]
    assert confirmed(s.say(NORTH, "descend flight level 100, Lufthansa 4AB")) and not s.atc.descent_more
    assert move(s, "RDG", 12000) == []  # nothing after the last one


def test_a_short_descent_in_one_sector_at_once(eddh, eddm):
    s = cruising(eddh, eddm, ONE, at="EXUSI", alt_ft=24000)
    s.atc.plan = replace(s.atc.plan, cruise_ft=24000)
    assert "descend flight level one hundred" in s.tick()[0] and not s.atc.descent_more


def given_with_a_crossing_to_come(eddh, eddm):
    s = cruising(eddh, eddm, ONE, at="ABERU", star=low_star(10000))
    for _ in range(40):  # fly on along the route until the descent is due
        if calls := s.tick():
            break
        st = s.sim.read()
        _, lat, lon = next(track_ahead(SIMBRIEF.waypoints, MUNICH, st.lat, st.lon))
        s.sim.update(lat=lat, lon=lon)
    assert "flight level two two zero" in calls[0] and "cross Landu" not in calls[0]
    assert confirmed(s.say(NORTH, "when ready descend flight level 220, Lufthansa 4AB"))
    return s


def test_the_crossing_restriction_comes_with_the_step_that_meets_it(eddh, eddm):
    s = given_with_a_crossing_to_come(eddh, eddm)
    assert move(s, "TIVDA", 24000) == [f"{CS}, descend flight level one hundred, cross Landu at or below flight level "
                                       "one hundred"]


def test_too_high_for_the_crossing_before_its_step_center_warns(eddh, eddm):
    """The 12 E warning holds from the first step on: then Landu's level at once."""
    s = given_with_a_crossing_to_come(eddh, eddm)
    assert move(s, "EXUSI", 34000) == [f"{CS}, expedite descent, cross Landu at or below flight level one hundred"]
    assert s.atc.pending[0].value == 100 and not s.atc.descent_more
    assert confirmed(s.say(NORTH, "expediting descent flight level 100, Lufthansa 4AB"))
    assert move(s, "EXUSI", 24000) == []  # no step after it
