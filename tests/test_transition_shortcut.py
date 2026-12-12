"""Milestone 12 B: Approach shortens the transition by the energy, with a direct to a later fix of it.

The Munich-like procedures of the replay (made up around runway 26R like Munich's LANDU transition: LANDU, DM411,
DM422, the downwind's DM429, vectors from there). The user, 2026-12-12: "Direct + Base, sobald es passt"."""
from types import SimpleNamespace

from atc.airport.geo import bearing_deg, destination_point
from atc.controller import readback as rb
from atc.controller import vectors
from atc.controller.transition import path_legs, shortcut_fix, track_via_nm
from atc.intent.parser import parse
from atc.phraseology import spoken
from tests.test_replay_eddm import LANDU, Pilot, arriving_26r, assert_flown_well, procedures_26r

DIRECT_DM429 = "proceed direct Delta Mike four two niner"


def fly(eddh, eddm, alt_ft, back_nm=3.0, ahead=None):
    """Handed to Munich Approach back_nm before LANDU at alt_ft; ahead: an arrival ahead in the sequence."""
    p = procedures_26r(eddm)
    s, start = arriving_26r(eddh, eddm, p)
    if ahead:
        s.atc._ahead_in_sequence = lambda state: [ahead]
    start = destination_point(LANDU.lat, LANDU.lon, bearing_deg(LANDU.lat, LANDU.lon, *start), back_nm)
    fixes = [(leg.lat, leg.lon) for leg in p.approaches[0].transitions[0].legs[:4]]
    pilot = Pilot(s, eddm, start, fixes, alt_ft, course=(eddm.runway_end("26R").heading_true + 180) % 360)
    pilot.check_in(f"Munich Approach, Lufthansa 4AB, flight level {alt_ft // 100}")
    return pilot


def test_low_enough_the_direct_comes_with_the_first_call(eddh, eddm):
    pilot = fly(eddh, eddm, 10000)
    first = pilot.calls[0][0]
    assert f"cleared transition Landu, {DIRECT_DM429}, expect ILS" in first, first
    pilot.fly_until(lambda: pilot.approach_cleared)
    assert_flown_well(pilot, 5000)  # cleared at the FAF's altitude, below the glide path, established far out


def test_high_the_whole_way_round_then_the_direct_on_the_way(eddh, eddm):
    """At FL250 the way direct to DM429 is too short: first the transition, the direct once lower."""
    pilot = fly(eddh, eddm, 25000, back_nm=12)
    assert "direct" not in pilot.calls[0][0]
    pilot.fly_until(lambda: pilot.approach_cleared)
    directs = [(c, alt) for c, _, _, alt in pilot.calls if "proceed direct" in c]
    assert len(directs) == 1 and directs[0][1] < 25000, directs
    assert_flown_well(pilot, 5000)


def test_with_traffic_ahead_the_whole_transition(eddh, eddm):
    ahead = (18.0, SimpleNamespace(model="A320", title="", object_id=7, callsign="EWG12", airline="Eurowings"), "final")
    pilot = fly(eddh, eddm, 10000, ahead=ahead)
    pilot.fly_until(lambda: pilot.approach_cleared)
    assert not any("proceed direct" in c for c, *_ in pilot.calls)


def test_the_latest_fix_that_still_leaves_enough_miles(eddm):
    p = procedures_26r(eddm)
    from atc.controller.arrival import plan_arrival
    from tests.test_enroute import SIMBRIEF
    legs = path_legs(plan_arrival(eddm, "26R", SIMBRIEF, p))
    assert [leg.ident for leg in legs] == ["LANDU", "DM411", "DM422", "DM429"]
    end = eddm.runway_end("26R")
    base = vectors.base_along_nm(14)
    lat, lon = LANDU.lat, LANDU.lon
    heading = bearing_deg(lat, lon, legs[1].lat, legs[1].lon)
    need_at = {alt: vectors.energy_nm(alt - eddm.elevation_ft, 250) for alt in (10000, 30000)}
    assert shortcut_fix(legs, 1, lat, lon, heading, end, base, need_at[10000]) == 3
    assert shortcut_fix(legs, 1, lat, lon, heading, end, base, need_at[30000]) is None  # nothing is long enough
    # Not when it is not shorter: flying on to DM411 is the way already
    assert track_via_nm(legs, 3, lat, lon, end, base) < track_via_nm(legs, 1, lat, lon, end, base)
    # Never a turn back: from the downwind's other end DM429 lies behind
    dm422 = legs[2]
    back = bearing_deg(dm422.lat, dm422.lon, legs[3].lat, legs[3].lon) + 180
    assert shortcut_fix(legs, 3, dm422.lat, dm422.lon, back, end, base, 0) is None


def test_energy_and_speed():
    assert vectors.energy_nm(3000, 220) == 3 * 3 + vectors.ENERGY_MARGIN_NM
    assert vectors.energy_nm(8500, 250) == 8.5 * 3 + vectors.ENERGY_MARGIN_NM + 3  # 30 kt to lose: 3 nm more
    assert round(vectors.ias_kt(330, 16000)) == 250


def test_a_spelled_fix_is_said_and_heard_letter_by_letter():
    assert spoken.fix("DM429") == "Delta Mike four two niner" and spoken.fix("LANDU") == "Landu"
    assert rb.direct("DM429").phrase == DIRECT_DM429
    for text in ("direct DM429, Lufthansa 4AB", "direct delta mike four two niner, Lufthansa 4AB",
                 "direct D M 429, Lufthansa 4AB", "proceed direct DM 429 Lufthansa 4AB"):
        assert parse(text, "DLH4AB").items["direct"] == "DM429", text
    assert parse("direct to Lular, Lufthansa 4AB", "DLH4AB").items["direct"] == "LULAR"


def test_a_code_must_be_read_back_exactly():
    issued = [rb.direct("DM429")]
    assert rb.check_readback(issued, {"direct": "DM429"}).ok
    assert not rb.check_readback(issued, {"direct": "DM428"}).ok  # another fix, not a spelling
    assert rb.check_readback([rb.direct("AMLUH")], {"direct": "AMLOU"}).ok  # a name heard its own way still counts


def test_vectored_high_in_front_out_first_never_cleared_above_the_glide_path(eddh, eddm):
    """Without procedure data, on the final 22 nm out at 9500 ft (the glide path there about 8500): not cleared at
    once, nor turned in from a base too short to lose the height (the user's 2026-11-21 flight: straight in from
    FL165, cleared 14 nm out at 7700 ft); out first, the base turn back, cleared below the glide path."""
    end = eddm.runway_end("26R")
    s, _ = arriving_26r(eddh, eddm, None)
    pilot = Pilot(s, eddm, vectors.point(end, 32, 3), [vectors.point(end, 10, 0)], 14000)
    pilot.check_in("Munich Approach, Lufthansa 4AB, 14000 feet")
    pilot.fly_until(lambda: pilot.approach_cleared)
    [(cleared, along, _, alt)] = [c for c in pilot.calls if "cleared ILS approach" in c[0]]
    join = along - vectors.INTERCEPT_RUN_NM
    assert not vectors.above_glide_path(alt - eddm.elevation_ft, join), (cleared, along, alt)
    pilot.fly_until(lambda: pilot.on_localizer)
    assert pilot.where()[0] >= 10 and pilot.alt <= eddm.elevation_ft + pilot.where()[0] * vectors.GLIDE_FT_PER_NM


# --- Milestone 12 C: the track miles to touchdown (the user: "Erstanruf + Änderung", "expect direct" with vectors)

def miles(call):
    """The number in "…, fife two track miles to touchdown"."""
    words = call.split(", ")[-1].removesuffix(" track miles to touchdown").split()
    return int("".join(str(["zero", "one", "two", "tree", "four", "fife", "six", "seven", "eight", "niner"].index(w))
                       for w in words))


def test_the_first_call_says_the_track_miles_and_a_direct_says_them_again(eddh, eddm):
    pilot = fly(eddh, eddm, 25000, back_nm=20)
    first = pilot.calls[0][0]
    assert first.endswith(" track miles to touchdown") and miles(first) > 80  # the whole way round
    pilot.fly_until(lambda: pilot.approach_cleared)
    [direct] = [c for c, *_ in pilot.calls if "proceed direct" in c]
    assert direct.endswith(" track miles to touchdown") and miles(direct) < miles(first) - 10, direct
    # Nothing else: the miles said again only when Approach's plan changes them by 10 nm or more
    assert sum(c.endswith("track miles to touchdown") for c, *_ in pilot.calls) == 2


def test_a_smaller_change_is_not_told_and_not_told_later_either(eddh, eddm):
    pilot = fly(eddh, eddm, 25000, back_nm=8)
    pilot.fly_until(lambda: pilot.approach_cleared)
    [direct] = [c for c, *_ in pilot.calls if "proceed direct" in c]
    assert not direct.endswith(" track miles to touchdown")  # less than 10 nm shorter: not worth a word
    assert sum(c.endswith("track miles to touchdown") for c, *_ in pilot.calls) == 1  # only the first call


def test_with_vectors_expect_direct_to_the_approach_s_first_fix(eddh, eddm):
    end = eddm.runway_end("26R")
    p = procedures_26r(eddm)
    s, _ = arriving_26r(eddh, eddm, p)
    pilot = Pilot(s, eddm, vectors.point(end, -10, 12), [vectors.point(end, -25, 12)], 8000)  # west and north
    pilot.check_in("Munich Approach, Lufthansa 4AB, 8000 feet")
    first = pilot.calls[0][0]
    assert ", vectors ILS approach runway two six right, expect direct Delta Mike four tree eight, " in first, first
    assert 40 < miles(first) < 70  # round to the downwind east of the field, the base and the final


def test_a_longer_downwind_for_traffic_is_told(eddh, eddm):
    pilot = fly(eddh, eddm, 10000)
    s = pilot.s
    pilot.fly_until(lambda: s.atc.vector_leg == "downwind")
    ahead = SimpleNamespace(model="A320", title="", object_id=7, callsign="EWG12", airline="Eurowings")
    s.atc._ahead_in_sequence = lambda state: [(30.0, ahead, "final")]  # 30 track miles ahead: base 25 nm out
    pilot.fly(10)
    [extended] = [c for c, *_ in pilot.calls if "extended" in c]
    assert extended.startswith(f"{CS_SPOKEN}, downwind extended for traffic, ") and miles(extended) > 30


def test_request_track_miles(eddh, eddm):
    for text in ("Munich Approach, Lufthansa 4AB, request track miles", "how many track miles, Lufthansa 4AB",
                 "Lufthansa 4AB, say miles to touchdown"):
        assert parse(text, "DLH4AB").kind == "request_track_miles", text
    pilot = fly(eddh, eddm, 10000)
    [answer] = pilot.s.say(118830, "Munich Approach, Lufthansa 4AB, request track miles")[-1:]
    assert answer.startswith(f"{CS_SPOKEN}, ") and 40 < miles(answer) < 70, answer


CS_SPOKEN = "Lufthansa four Alfa Bravo"
