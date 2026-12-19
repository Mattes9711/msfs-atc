"""Milestone 13 C: Tower names the exit on the roll-out, "vacate left via Bravo six" (the user, 2026-12-19: "bei ca.
80 kt", the readback "ja, aber ohne Mahnung"), the next one when it is missed, and "contact Ground" once clear."""
import pytest

from atc.airport.geo import destination_point
from atc.airport.taxi import TaxiGraph
from atc.controller.exits import RunwayExit, braking_m, next_exit, runway_exits
from atc.intent.parser import parse
from tests.test_air_flow import MUNICH_TOWER, cleared_for_takeoff
from tests.test_ground_flow import confirmed
from tests.test_taxi import RWY_09_27, airport, path

CS = "Lufthansa four Alfa Bravo"
TO_GROUND = f"{CS}, contact Munich Ground one two one decimal seven fife zero"


def names(field, end):
    return [(e.name, e.side) for e in runway_exits(TaxiGraph(field), field, field.runway_end(end))]


@pytest.fixture
def rolling(eddh, eddm):
    """Landed on EDDM 26L, cleared to land and read back."""
    s = cleared_for_takeoff(eddh, eddm)
    s.atc._set_pending(())
    s.atc.arrival_runway = "26L"
    s.sim.update(com1_khz=MUNICH_TOWER)
    s.atc._landing_clearance(s.atc.station("arrival_tower"))
    s.atc._set_pending(())
    s.down = lambda metres, kt, turn=0, now=None: down(s, eddm.runway_end("26L"), metres, kt, turn, now)
    return s


def down(s, end, metres, kt, turn=0, now=None):
    lat, lon = destination_point(end.lat, end.lon, end.heading_true, metres / 1852)
    s.sim.update(lat=lat, lon=lon, on_ground=True, alt_agl_ft=9.0, ground_speed_kt=kt,
                 heading_mag=(end.heading_true - s.atc.destination.mag_var + turn) % 360)
    return s.tick(now=now) if now is not None else s.tick()


def off_at(s, name):
    graph = s.atc._arrival_graph()
    way_off = next(e for e in s.atc._landing_exits(s.atc.destination.runway_end("26L")) if e.name == name)
    lat, lon = graph.latlon[way_off.hold]
    s.sim.update(lat=lat, lon=lon, ground_speed_kt=15)
    return s.tick()


def test_the_exits_of_munich_and_hamburg(eddh, eddm):
    assert names(eddm, "26L") == [("B14", "right"), ("B13", "right"), ("B11", "right"), ("B6", "right"),
                                  ("B4", "right"), ("B3", "right"), ("B2", "right")]  # B10 and B12 turn backwards
    assert ("B10", "left") in names(eddm, "08R") and ("B6", "left") not in names(eddm, "08R")
    assert "A6" not in [name for name, _ in names(eddh, "15")]  # through the strip of 05/23 (the emulator's find)
    assert ("D7", "left") in names(eddh, "23") and ("D7", "right") not in names(eddh, "05")


def test_an_exit_into_another_runway_is_none():
    from tests.test_taxi import runway
    field = airport([RWY_09_27, runway("18", 1000, 1200, "36", 1000, 100, 180)], [
        path((1000, 0), (1000, 90), "C", end="HSND"),  # straight into runway 36
        path((1500, 0), (1500, 90), "D", end="HSND"),
    ])
    assert names(field, "09") == [("D", "left")]


def test_the_first_exit_that_can_still_be_made():
    def way_off(name, m, angle=90.0):
        return RunwayExit(name, "left", m, angle, 0, (0,))
    a, b, c = way_off("A", 1000), way_off("B", 1500, 25), way_off("C", 2200)
    assert 500 < braking_m(80, 40) < 650 < braking_m(80, 15) < 750
    assert next_exit([a, b, c], 800, 80) is b  # A is too close
    assert next_exit([a, b, c], 900, 20) is a
    assert next_exit([a, b, c], 800, 80, lambda e: e is b) is c  # no runway to cross on the way to the stand
    assert next_exit([b, way_off("F", 2600)], 800, 80, lambda e: e.name == "B").name == "B"  # too long a roll for it
    assert next_exit([way_off("", 1500, 25), way_off("F", 2600)], 800, 80) is None  # the near one has no name


def test_the_exit_at_80_knots_and_ground_once_clear(rolling):
    s = rolling
    assert s.down(900, 110) == []
    assert s.down(1300, 78) == [f"{CS}, vacate right via Bravo six"]
    assert confirmed(s.say(MUNICH_TOWER, "vacate right via Bravo 6, Lufthansa 4AB"))
    assert s.down(2200, 40) == [] and s.down(2300, 38, turn=12) == []  # turning off, not missed
    assert s.atc.phase == "landing"
    assert off_at(s, "B6") == [TO_GROUND]
    assert s.atc.phase == "vacating"


def test_missed_gets_the_next_one_without_a_word_about_it(rolling):
    s = rolling
    s.down(1300, 78)
    assert s.down(2270, 60) == []
    assert s.down(2330, 60) == [f"{CS}, vacate right via Bravo four"]
    assert s.down(3010, 60) == [f"{CS}, vacate right via Bravo tree"]
    assert off_at(s, "B2") == [TO_GROUND]  # another one than named: fine


def test_the_last_one_missed(rolling):
    s = rolling
    assert s.down(3700, 30) == [f"{CS}, vacate right via Bravo tree"]
    assert s.down(3905, 30) == [f"{CS}, vacate runway"]
    assert s.down(3950, 20) == []


def test_no_readback_is_not_asked_for_and_holds_nothing_up(rolling):
    s = rolling
    s.atc.strict_readback = True
    s.down(1300, 78, now=100.0)
    assert s.down(1800, 60, now=130.0) == []  # no "read back" after 20 s
    assert off_at(s, "B6") == [TO_GROUND]


def test_a_wrong_exit_read_back_is_corrected(rolling):
    s = rolling
    s.down(1300, 78)
    assert s.say(MUNICH_TOWER, "vacate right via Bravo 4, Lufthansa 4AB") == [
        f"{CS}, negative, I say again, vacate right via Bravo six"]
    assert s.say(MUNICH_TOWER, "vacating, Lufthansa 4AB") == []  # an acknowledgement is enough


def test_stopped_just_before_the_hold_line_still_gets_ground(rolling):
    s = rolling
    s.down(1300, 78)
    graph = s.atc._arrival_graph()
    lat, lon = graph.latlon[s.atc.landing_exit.way[-2]]  # 69 m from the centreline, inside the hold lines
    s.sim.update(lat=lat, lon=lon, ground_speed_kt=10)
    assert s.tick() == []
    s.sim.update(ground_speed_kt=0)
    assert s.tick() == [TO_GROUND]


def test_without_a_named_exit_as_before(rolling):
    s = rolling
    s.atc._exits_of = ("26L", [])
    assert s.down(1300, 78) == []
    assert s.down(1700, 39) == [f"{CS}, vacate runway, {TO_GROUND.removeprefix(CS + ', ')}"]


@pytest.mark.parametrize("text", ["vacate left via Bravo 6, Lufthansa 4AB", "vacating left via B6, Lufthansa 4AB",
                                  "Vacate left Bravo six, Lufthansa 4AB", "vacated left via Bravo 6, Lufthansa 4AB"])
def test_the_readback_as_whisper_hears_it(text):
    intent = parse(text, "DLH4AB")
    assert intent.kind == "readback" and intent.items["taxiways"] == ["B6"]


def test_runway_vacated_stays_a_report():
    assert parse("Runway vacated via B6, Lufthansa 4AB", "DLH4AB").kind == "vacated"
