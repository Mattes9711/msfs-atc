"""The descent before a STAR that loops around the field (the user's flight to EDDH, 2026-11-18).

NOLG3P leads past Hamburg, about 30 nm north-east and back. SimBrief's top of descent, measured along it, came 48 nm
from the field in a straight line at FL320; Approach then vectored straight in and the aircraft was still at FL220
12 nm out. Now the descent is measured on the way Approach really leaves: at most VECTOR_ALLOWANCE_NM more than
straight to the field. Here the same in Munich: the route to LANDU, then a loop 45 nm north-east and back to MIQ,
with SimBrief's top of descent at LANDU (84 track miles out, 24 nm straight). Center calls by itself (Milestone 12
A): there is no "request descent" to offer.
"""
from dataclasses import replace

from atc.airport.geo import destination_point
from atc.controller.suggest import suggestion
from tests.test_descent import MUNICH, cruising, point
from tests.test_enroute import CS, SIMBRIEF

# At LULAR the top of descent on the shorter way is already behind: "descend" now, not "when ready"
DESCENT = f"{CS}, descend flight level one hundred, cleared Landu two Alfa arrival, expect ILS approach runway zero eight right"


def looping_plan():
    waypoints = list(SIMBRIEF.waypoints)
    i = next(i for i, w in enumerate(waypoints) if w.ident == "LANDU")
    lat, lon = destination_point(*MUNICH, 60, 45)  # 45 nm north-east of the field
    loop = replace(waypoints[i], ident="LOOPX", lat=lat, lon=lon)
    landu = point("LANDU")
    return replace(SIMBRIEF, waypoints=(*waypoints[:i + 1], loop, *waypoints[i + 1:]), tod=(landu.lat, landu.lon))


def looping(eddh, eddm, at):
    s = cruising(eddh, eddm, at)
    s.atc.plan = looping_plan()
    return s


def test_the_descent_comes_before_the_loop_not_on_it(eddh, eddm):
    """LULAR: 72 nm straight, 134 track miles. Counted along the loop the descent came only near LANDU, 24 nm from
    the field at FL300."""
    s = looping(eddh, eddm, "LULAR")
    assert s.atc._track_to_go_nm(s.sim.read()) > s.atc._top_of_descent_nm(s.sim.read()) + 40  # the old way: far off
    assert s.tick() == [DESCENT]


def test_but_not_far_too_early(eddh, eddm):
    s = looping(eddh, eddm, "ARMUT")  # 85 nm straight
    assert s.tick() == []


def test_without_a_loop_the_track_miles_still_count(eddh, eddm):
    """The plain LAND2A goes almost straight in: its track miles are less than straight + the allowance at ARMUT,
    so the descent still comes only shortly before SimBrief's top of descent (tests/test_descent.py)."""
    s = cruising(eddh, eddm, "ARMUT")
    state = s.sim.read()
    assert s.atc._path_to_go_nm(state) < s.atc._track_to_go_nm(state)
    assert s.tick() == []


def test_nothing_to_ask_center_calls_by_itself(eddh, eddm):
    """Before Milestone 12 A the co-pilot offered "request descent" 20 nm before the point; the user: the descent
    is ATC's to give, in time, unasked."""
    s = looping(eddh, eddm, "ABERU")
    s.atc.state = s.sim.read()
    assert suggestion(s.atc) is None and s.tick() == []
    s = looping(eddh, eddm, "LULAR")
    assert s.tick() == [DESCENT]
    s.atc.state = s.sim.read()
    assert suggestion(s.atc)["title"] == "Read back"


def test_vectored_in_from_in_front_the_descent_counts_the_shorter_way(eddh):
    """The emulator's flight from Munich to EDDH 05 (2026-11-19): 85 nm south of the field the descent came on
    straight + 15 nm, Approach turned it in after about straight + 7 and it was 1560 ft high at 10 nm. The vectors'
    own way, to the base point and in, is what the descent counts now."""
    from atc.airport.geo import distance_nm
    from atc.controller import vectors
    end = eddh.runway_end("05")
    lat, lon = destination_point(eddh.lat, eddh.lon, 190, 85)
    straight = distance_nm(lat, lon, eddh.lat, eddh.lon)
    assert straight + 3 < vectors.path_nm(end, lat, lon) < straight + 10
