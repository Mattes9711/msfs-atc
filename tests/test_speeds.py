"""Milestone 12 D: the speeds by the profile. The user, 2026-12-12: 220 knots "Unter FL100", 180 on base, "160 knots
until four miles final" "Immer" (with the handoff to Tower)."""
import dataclasses

from atc.controller import readback as rb
from atc.controller import vectors
from atc.controller.suggest import readback_part
from atc.intent.parser import parse
from tests.test_replay_eddm import Pilot, arriving_26r
from tests.test_transition_shortcut import fly


def speeds(pilot):
    return [(c.split("speed ")[1].split(" knots")[0], round(alt)) for c, _, _, alt in pilot.calls if "speed " in c]


def test_the_profile_on_the_transition(eddh, eddm):
    """At FL100: no speed in the first call; below it 220, 180 with the turn onto the final, 160 to 4 nm."""
    pilot = fly(eddh, eddm, 10000)
    assert "speed" not in pilot.calls[0][0]
    pilot.fly_until(lambda: pilot.handed_off)
    said = speeds(pilot)
    assert [s for s, _ in said] == ["two two zero", "one eight zero", "one six zero"], said
    assert said[0][1] < 10000
    [handoff] = [c for c, *_ in pilot.calls if "contact Munich Tower" in c]
    assert ", speed one six zero knots until four miles final, contact Munich Tower " in handoff, handoff
    assert pilot.target_kt == 160


def test_vectored_from_high_220_comes_below_fl100(eddh, eddm):
    end = eddm.runway_end("26R")
    s, _ = arriving_26r(eddh, eddm, None)
    pilot = Pilot(s, eddm, vectors.point(end, 0, 15), [vectors.point(end, 20, 15)], 14000)
    pilot.check_in("Munich Approach, Lufthansa 4AB, 14000 feet")
    assert "speed" not in pilot.calls[0][0]  # above FL100: none
    pilot.fly_until(lambda: pilot.approach_cleared)
    said = speeds(pilot)
    assert said[0][0] == "two two zero" and said[0][1] < 10000, said
    assert [s for s, _ in said].count("two two zero") == 1


def test_a_light_aircraft_gets_no_speeds(eddh, eddm):
    pilot = fly(eddh, eddm, 10000)
    pilot.s.atc.plan = dataclasses.replace(pilot.s.atc.plan, aircraft="C172")
    pilot.fly_until(lambda: pilot.handed_off)
    assert speeds(pilot) == []


def test_the_four_miles_speed_is_heard_and_suggested():
    assert parse("160 knots until 4 miles, Munich Tower 118.705, Lufthansa 4AB", "DLH4AB").items["speed_kt"] == 160
    item = rb.Item("speed_kt", 160, "speed one six zero knots until four miles final")
    assert readback_part(item) == "speed 160 knots until 4 miles"
    assert parse("wind 270 degrees 10 knots", "DLH4AB").items.get("speed_kt") is None
