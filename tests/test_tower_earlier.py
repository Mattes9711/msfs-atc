"""Milestone 13 B, the user, 2026-12-19: Ground hands over to Tower "ca. 45 s vorher" while the aircraft still rolls,
and Tower clears it for takeoff "im Rollen" when it reports ready."""
from dataclasses import replace

from atc.controller.suggest import suggestion
from atc.copilot import request_due
from tests.test_ground_flow import confirmed
from tests.test_taxi import ll
from tests.test_taxi_watch import CS, GROUND, at, cleared
from tests.test_traffic_picture import on_final, plane

TOWER = 118500
CONTACT = f"{CS}, contact Test Tower one one eight decimal fife"
TAKEOFF = f"{CS}, wind two seven zero degrees one zero knots, runway two seven, cleared for takeoff"


def traffic_at(x, y, gs=0.0, hdg=180.0, oid=7):
    return plane(*ll(x, y), gs=gs, hdg=hdg, oid=oid)


def with_tower(traffic=()):
    """On the last stretch, 315 m before the holding point, handed over and on Tower's frequency."""
    s = cleared()
    s.atc.update_traffic(list(traffic))
    assert at(s, 1500, 250) == []  # 570 m to go at 15 kt: more than 45 s
    assert at(s, 1750, 200)[-1] == CONTACT
    assert confirmed(s.say(GROUND, "contact Test Tower 118.5, Lufthansa 4AB"))
    s.sim.update(com1_khz=TOWER)
    s.tick()
    return s


def test_contact_tower_while_rolling_and_cleared_for_takeoff_before_the_holding_point():
    s = with_tower()
    assert suggestion(s.atc)["text"] == ("Test Tower, Lufthansa 4AB, approaching holding point runway 27, ready for "
                                         "departure")
    assert s.say(TOWER, suggestion(s.atc)["text"]) == [TAKEOFF]
    assert confirmed(s.say(TOWER, "runway 27, cleared for takeoff, Lufthansa 4AB"))
    assert at(s, 2000, 90) == [] and at(s, 2000, 40) == []  # past the hold line without a stop, no incursion


def test_slower_later_and_standing_in_a_queue_not_yet():
    s = cleared()
    assert at(s, 1750, 200, gs=5) == []  # 315 m at 5 kt take two minutes
    assert at(s, 1750, 200, gs=0) == []
    assert at(s, 2000, 130, gs=0) == [CONTACT]  # nearly there


def test_the_aircraft_ahead_at_the_holding_point_departs_first():
    waiting = traffic_at(2000, 95)
    s = with_tower([waiting])
    assert s.say(TOWER, "Test Tower, Lufthansa 4AB, ready for departure") == [
        f"{CS}, hold short runway two seven, number two, behind the Lufthansa Airbus, I will call you"]
    assert confirmed(s.say(TOWER, "holding short runway 27, Lufthansa 4AB"))
    s.atc.update_traffic([replace(waiting, lat=ll(1500, 0)[0], lon=ll(1500, 0)[1], ground_speed_kt=100,
                                  heading_true=270)])  # rolling on the runway now
    assert at(s, 1900, 170) == []
    s.atc.update_traffic([])
    assert at(s, 1900, 170) == [TAKEOFF]


def test_an_arrival_counts_from_farther_out_while_rolling():
    s = with_tower()
    arrival = on_final(s.atc.airport, "27", 5)
    s.atc.update_traffic([arrival])  # 5 nm out: at the holding point early enough, 40 s before it not
    assert s.say(TOWER, "Test Tower, Lufthansa 4AB, ready for departure") == [
        f"{CS}, hold short runway two seven, landing traffic, I will call you"]
    s = with_tower()
    at(s, 2000, 90, gs=0)
    s.atc.update_traffic([arrival])
    assert s.say(TOWER, "Test Tower, Lufthansa 4AB, ready for departure") == [TAKEOFF]


def test_ground_keeps_the_aircraft_while_it_gives_way():
    s = cleared()
    s.atc.update_traffic([traffic_at(1900, 250, gs=15, hdg=180)])  # crossing our way from the left
    assert at(s, 1750, 200) == [f"{CS}, give way to the Lufthansa Airbus crossing left to right"]
    assert at(s, 1760, 198) == []  # not to Tower yet
    s.atc.update_traffic([])
    assert at(s, 1800, 190) == [CONTACT]


def test_ground_keeps_the_aircraft_until_the_last_runway_is_crossed(eddh, eddm):
    from tests.test_ground_flow import Session
    s = Session(eddh, destination=eddm)
    s.atc.phase = "taxi"
    graph = s.atc.taxi
    start = graph.holding_points("23")[0]
    s.atc.runway = "15"
    route = s.atc.route_out = graph.route_to_runway(start, "15")
    crossing = next(i for i, e in enumerate(route.edges) if e.crosses)
    s.atc.to_holding_point_m = lambda state: 50.0  # as near as can be: only the crossing speaks against it
    before, after = graph.latlon[route.edges[crossing].a], graph.latlon[route.edges[-1].a]
    s.sim.update(lat=before[0], lon=before[1], ground_speed_kt=15)
    assert not s.atc._last_stretch(s.sim.read(), route)
    s.sim.update(lat=after[0], lon=after[1])
    assert s.atc._last_stretch(s.sim.read(), route)


def test_the_co_pilot_reports_ready_at_the_holding_point_not_in_the_queue():
    s = with_tower()
    at(s, 1750, 200, gs=0)
    assert request_due(s.atc, 60, True) is None
    at(s, 2000, 110, gs=0)
    assert request_due(s.atc, 60, True)["title"] == "Ready for departure"


def test_give_way_after_the_handoff_comes_from_tower():
    s = with_tower()
    s.atc.update_traffic([traffic_at(1900, 170, gs=10, hdg=110)])
    assert at(s, 1780, 194) == [f"{CS}, follow the Lufthansa Airbus"]
