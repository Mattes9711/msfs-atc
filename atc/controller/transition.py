"""The approach transition flown by the pilot, followed by Approach (Milestone 10 E).

Munich ILS 26R, transition LANDU: LANDU, DM411, DM422, DM429 (the downwind), then "FM": from DM429 on the downwind
course until Approach turns the aircraft base. Approach's first call clears the transition ("cleared transition
Landu, expect ILS approach runway two six right") instead of giving a heading; then it follows the aircraft from fix
to fix and gives the altitudes ("descend altitude five thousand feet") and speeds ("reduce speed two two zero
knots") in time for the fixes ahead. At the end of the transition the radar vectors take over: on the downwind the
base turn (later with traffic ahead, the "trombone"), then the intercept (atc/controller/air.py _vector_progress).
A transition flown to its end without vectors ends in the approach clearance.

An aircraft far off the transition (not flying it, or a runway change) gets the radar vectors as before.

Without a transition (no procedure data, or an approach without one) the STAR is followed the same way, from
Little Navmap's legs or the flight plan's STAR points: "descend altitude …, QNH …, expect vectors ILS approach
runway …", and the vectors come only after its last fix (Milestone 10 F).
A part of Controller (atc/controller/controller.py), split off to keep the files short; it uses the controller's
state through self.
"""
from atc.airport.geo import LocalProjection, bearing_deg, distance_nm, point_segment_distance
from atc.airport.procedures import Leg
from atc.controller import readback as rb
from atc.controller import vectors, wake
from atc.flightplan.model import FlightPlan
from atc.controller.arrival import Arrival, entry_fix
from atc.controller.common import STAR_SPEED_KT, Response, Station  # noqa: F401 (STAR_SPEED_KT used from here)
from atc.phraseology import spoken
from atc.sim.base import AircraftState
from atc.sim.traffic import M_PER_NM

OFF_PATH_NM = 6  # farther than this beside the transition: not flying it, radar vectors instead
PASSED_NM = 1.5  # this close to a fix: passed (the FMC turns before it)
SPEED_AHEAD_NM = 12  # a speed limit this close ahead: "reduce speed …" now
CLEARANCE_AHEAD_NM = 8  # a transition without vectors: the approach clearance this far before its end
TROMBONE_MAX_NM = 25  # the downwind is made longer for traffic ahead, up to this far out
EXTEND_MAX_NM = 35  # and for an aircraft still too high up to this far (Milestone 12 E)
LEVEL_LEFT_FT = 300  # this much above the altitude cleared to: still to descend
ON_THE_WAY_DEG = 45  # before the transition's first fix, heading within this of it: on the way to it
SHORTCUT_TURN_DEG = 120  # a direct to a later fix only within this of the heading: never sent back
SHORTCUT_SAVES_NM = 5  # and only when it saves at least this much
SHORTCUT_NEAR_NM = 3  # not to a fix this close: it is flown to in a moment anyway
MILES_CHANGE_NM = 10  # the track miles to touchdown said again when they change by this much (Milestone 12 C)
SHORTCUT_DECIDE_NM = 5  # a direct to a fix before the last only this close to the fix flown to: until then the
# aircraft comes lower, and the direct to the last fix may come instead (a direct the other way can't follow)


def path_legs(arrival: Arrival) -> list[Leg]:
    """The fixes Approach follows: the STAR's up to the transition's first fix, then the transition's up to the
    fix the vectors start at (included). Legs without a position are left out."""
    transition = arrival.transition
    star = list(arrival.star.legs) if arrival.star else []
    start = next((i for i, leg in enumerate(star) if leg.ident == transition.name), len(star))
    legs = star[:start] + list(transition.legs)
    end = next((i for i, leg in enumerate(legs) if leg.vectors and i >= start), len(legs) - 1)
    return [leg for leg in legs[:end + 1] if leg.lat is not None]


def star_legs(arrival: Arrival, plan: FlightPlan) -> list[Leg]:
    """Without a transition: the STAR's fixes up to a vectors leg (Little Navmap), else the flight plan's STAR
    points from its entry fix (SimBrief: LANDU, MIQ). Legs without a position are left out."""
    if arrival.star:
        legs = list(arrival.star.legs)
        end = next((i for i, leg in enumerate(legs) if leg.vectors), len(legs) - 1)
        legs = legs[:end + 1]
    else:
        entry = entry_fix(plan, None)
        legs = [Leg(w.ident, w.lat, w.lon, "TF") for w in plan.waypoints if w.leg == "star" or w.ident == entry]
    return [leg for leg in legs if leg.lat is not None]


def later_legs(arrival: Arrival) -> list[Leg]:
    """After the path, down to the final approach fix: the transition's legs after the vectors and the approach's
    up to the FAF. Their lowest altitudes still count for the altitude Approach gives."""
    legs = list(arrival.transition.legs) if arrival.transition else []
    start = next((i + 1 for i, leg in enumerate(legs) if leg.vectors), len(legs))
    approach = list(arrival.approach.legs) if arrival.approach else []
    faf = arrival.approach.faf if arrival.approach else None
    upto = approach.index(faf) + 1 if faf in approach else 0
    return legs[start:] + approach[:upto]


def nearest(points: list[tuple[float, float]], lat: float, lon: float) -> tuple[int, float]:
    """(the index of the fix the aircraft flies to, how far beside the path it is in nm): the end of the leg it is
    nearest to; before the first leg the first fix."""
    proj = LocalProjection(lat, lon)
    here, xy = proj.xy(lat, lon), [proj.xy(*p) for p in points]
    best = (0, distance_nm(lat, lon, *points[0]))
    for i in range(1, len(points)):
        off = point_segment_distance(here, xy[i - 1], xy[i]) / M_PER_NM
        if off < best[1]:
            best = (i, off)
    return best


def passed(before: tuple[float, float], fix: tuple[float, float], lat: float, lon: float) -> bool:
    """Close to the fix, or beyond it seen from the point before it."""
    if distance_nm(lat, lon, *fix) <= PASSED_NM:
        return True
    proj = LocalProjection(*fix)
    (ax, ay), (bx, by) = proj.xy(*before), proj.xy(lat, lon)
    return ax * bx + ay * by < 0  # the fix lies between them


def off_path_nm(before: tuple[float, float], fix: tuple[float, float], lat: float, lon: float) -> float:
    proj = LocalProjection(lat, lon)
    return point_segment_distance(proj.xy(lat, lon), proj.xy(*before), proj.xy(*fix)) / M_PER_NM


def path_to_go_nm(legs: list[Leg], end, lat: float, lon: float, to_first_nm: float | None = None,
                  join_nm: float = vectors.ESTABLISHED_BY_NM) -> float | None:
    """The miles still to fly along the transition to the threshold (the user, 2026-11-21: the descent was planned
    on a straight-in while Munich's LANDU transition to 08 is 75 nm and to 26 97 nm): to the fix flown to, along
    the legs, then from the vectors fix as Approach vectors (vectors.path_nm), else straight to the threshold.
    to_first_nm: the miles to the first fix while it is still ahead (along the route). None when the aircraft is
    beside the transition, not on its way along it."""
    if len(legs) < 2:
        return None
    points = [(leg.lat, leg.lon) for leg in legs]
    target, off = nearest(points, lat, lon)
    if to_first_nm is not None and to_first_nm > PASSED_NM:  # still ahead on the route, even when beside a leg
        target, off = 0, distance_nm(lat, lon, *points[0])
    if target == 0:
        lead = off if to_first_nm is None else max(off, to_first_nm)
    elif off > OFF_PATH_NM:
        return None
    else:
        lead = distance_nm(lat, lon, *points[target])
    along = sum(distance_nm(*points[i], *points[i + 1]) for i in range(target, len(points) - 1))
    last = legs[-1]
    tail = (vectors.path_nm(end, last.lat, last.lon, join_nm) if last.vectors
            else distance_nm(last.lat, last.lon, end.lat, end.lon))
    return lead + along + tail


def track_via_nm(legs: list[Leg], k: int, lat: float, lon: float, end, base_nm: float,
                 vectors_after: bool = False) -> float:
    """The track miles to the threshold flying direct to legs[k], along the legs after it, and from the last one
    (a downwind flown on until the base turn base_nm out) round the base and the final; a last fix without vectors
    straight to the threshold, after a STAR's (vectors_after) the radar vectors' way (vectors.path_nm)."""
    points = [(leg.lat, leg.lon) for leg in legs]
    along = sum(distance_nm(*points[i], *points[i + 1]) for i in range(k, len(points) - 1))
    last = legs[-1]
    if last.vectors:
        _, across = vectors.frame(end, last.lat, last.lon)
        tail = distance_nm(last.lat, last.lon, *vectors.point(end, base_nm, across)) + abs(across) + base_nm
    elif vectors_after:
        _, across = vectors.frame(end, last.lat, last.lon)
        tail = distance_nm(last.lat, last.lon, *vectors.base_point(end, across, base_nm)) + vectors.DOWNWIND_NM + \
            base_nm
    else:
        tail = distance_nm(last.lat, last.lon, end.lat, end.lon)
    return distance_nm(lat, lon, *points[k]) + along + tail


def shortcut_fix(legs: list[Leg], at: int, lat: float, lon: float, heading_true: float, end, base_nm: float,
                 need_nm: float, last_only: bool = False) -> int | None:
    """The latest fix after legs[at] to send the aircraft direct to (Milestone 12 B): the track miles that way,
    with the base turn base_nm out at the most, still enough for the height and speed (need_nm), within
    SHORTCUT_TURN_DEG of the heading, and SHORTCUT_SAVES_NM shorter than flying on. last_only: only the last fix
    (the same fix twice at the end, TF and FM, counts as one). None when there is none."""
    now = track_via_nm(legs, at, lat, lon, end, base_nm)
    for k in range(len(legs) - 1, at, -1):
        fix = legs[k]
        if last_only and fix.ident != legs[-1].ident:
            break
        if distance_nm(lat, lon, fix.lat, fix.lon) <= SHORTCUT_NEAR_NM:
            continue
        turn = abs((bearing_deg(lat, lon, fix.lat, fix.lon) - heading_true + 540) % 360 - 180)
        track = track_via_nm(legs, k, lat, lon, end, base_nm)
        if turn <= SHORTCUT_TURN_DEG and track >= need_nm and now - track >= SHORTCUT_SAVES_NM:
            return k
    return None


class TransitionMixin:
    def _start_transition(self, station: Station, state: AircraftState) -> list[Response]:
        """Approach's first call when the aircraft is on its way along the transition: altitude, QNH, a speed when
        one is due, "cleared transition …". Without a transition along the STAR: "expect vectors …". [] when
        neither can be flown (then vectors at once)."""
        arrival = self.arrival
        if arrival is None or self.transition_flown or arrival.runway != self.arrival_runway:
            return []
        star = arrival.transition is None
        legs = star_legs(arrival, self.plan) if star else path_legs(arrival)
        if len(legs) < 2:
            return []
        target, off = nearest([(leg.lat, leg.lon) for leg in legs], state.lat, state.lon)
        if off > OFF_PATH_NM:
            if not self._on_the_way_to(legs[0], state):
                return []
            target = 0
        self.phase, self.transition_flown, self.transition_station = "approach", True, station
        self.transition_legs, self.transition_at = legs, target
        self.transition_from = (state.lat, state.lon) if target == 0 else (legs[target - 1].lat, legs[target - 1].lon)
        self.transition_alt, self.transition_star = None, star
        direct = self._shortcut_item(state)
        items = self._transition_items(state)
        if self.destination_metar and self.destination_metar.qnh_hpa:
            at = 1 if items and items[0].key == "altitude_ft" else 0
            items.insert(at, rb.qnh(self.destination_metar.qnh_hpa))
        self._set_pending(items + ([direct] if direct else []), station.key)
        approach = f"{arrival.approach_kind} approach runway {spoken.runway(arrival.runway)}"
        said = [f"expect vectors {approach}"] if star else \
            [f"cleared transition {arrival.transition.name.title()}", *([direct.phrase] if direct else []),
             f"expect {approach}"]
        text = ", ".join([*(i.phrase for i in items), *said]) + self._miles_text(state, expect=star)
        return [self._say(station, f"{self.cs}, {station.name}, {text}")]

    def _on_the_way_to(self, fix: Leg, state: AircraftState) -> bool:
        """Still before the transition's first fix and flying to it: sent direct to it, or heading within
        ON_THE_WAY_DEG of it (the emulator's flight 2026-11-21: handed over 16 nm before LANDU, flying to it, and
        Approach gave heading 220 instead of the transition)."""
        if self.direct_fix == fix.ident:
            return True
        heading_true = (state.heading_mag + (self.destination.mag_var or 0)) % 360
        off = abs((bearing_deg(state.lat, state.lon, fix.lat, fix.lon) - heading_true + 180) % 360 - 180)
        return off <= ON_THE_WAY_DEG

    def _transition_items(self, state: AircraftState) -> list[rb.Item]:
        """What is due now: a lower altitude when the fixes ahead allow one, a speed limit coming close, below
        FL100 220 knots (Milestone 12 D)."""
        legs = self.transition_legs[self.transition_at:] + later_legs(self.arrival)
        floor = max([leg.floor_ft for leg in legs if leg.floor_ft] + [self._approach_altitude()])
        floor = -(-floor // 100) * 100
        items = []
        current = self.transition_alt or self._cleared_ft() or state.alt_msl_ft
        if floor < current and floor < state.alt_msl_ft:
            self.transition_alt = floor
            items.append(rb.altitude(floor, "descend"))
        ahead = [leg for leg in self.transition_legs[self.transition_at:] if leg.speed_kt]
        limit = ahead[0] if ahead else None
        wanted = [limit.speed_kt] if limit and distance_nm(state.lat, state.lon, limit.lat, limit.lon) <= SPEED_AHEAD_NM \
            else []
        if (profile := self._profile_speed(state)) is not None:
            wanted.append(profile.value)
        if wanted and (slower := self._reduce(min(wanted))):
            items.append(slower)
        return items

    def _transition_progress(self, state: AircraftState, now: float | None) -> list[Response]:
        """Every tick on the transition: the fixes passed, the altitude and speed due, the vectors or the approach
        clearance at its end; radar vectors when the aircraft has left it."""
        station, legs = self.transition_station, self.transition_legs
        while self.transition_at < len(legs):
            fix = (legs[self.transition_at].lat, legs[self.transition_at].lon)
            if not passed(self.transition_from, fix, state.lat, state.lon):
                break
            self.transition_from, self.transition_at = fix, self.transition_at + 1
        if self.transition_at == len(legs):
            self.transition_legs = None
            return self._transition_end(station, state, legs[-1], now)
        fix = legs[self.transition_at]
        if (self.arrival.runway != self.arrival_runway
                or off_path_nm(self.transition_from, (fix.lat, fix.lon), state.lat, state.lon) > OFF_PATH_NM):
            self.transition_legs = None
            return self._vectors_instead(station, state)
        if (not legs[-1].vectors and not self.transition_star and self.transition_at == len(legs) - 1
                and distance_nm(state.lat, state.lon, fix.lat, fix.lon) <= CLEARANCE_AHEAD_NM):
            self.transition_legs = None
            return self._transition_clearance(station, state)
        direct = self._shortcut_item(state)
        if items := [*([direct] if direct else []), *self._transition_items(state)]:
            self._set_pending(items, station.key)
            text = rb.instruction_text(items) + (", " + changed if (changed := self._miles_changed(state)) else "")
            return self._transmit(station, f"{self.cs}, {text}", state)
        return self._energy_check(station, state) or self._miles_call(station, state)

    def _energy_check(self, station: Station, state: AircraftState) -> list[Response]:
        """Too high for the track miles left (Milestone 12 E, the user: "Erst expedite, dann Strecke"): once per
        approach "expedite descent altitude fife thousand feet", read back like the descent. The longer downwind
        follows when that is not enough (_downwind_extension)."""
        cleared = self._cleared_ft()
        if self.expedited or self.approach_cleared or cleared is None or \
                state.alt_msl_ft <= cleared + LEVEL_LEFT_FT:
            return []
        track = self._track_miles(state)
        need = vectors.energy_nm(state.alt_msl_ft - self.destination.elevation_ft,
                                 vectors.ias_kt(state.ground_speed_kt, state.alt_msl_ft))
        if track is None or need <= track:
            return []
        self.expedited = True
        item = rb.level(cleared // 100, "descend") if (self.cleared_level or "").startswith("FL") \
            else rb.altitude(cleared, "descend")
        expedite = rb.Item(item.key, item.value, "expedite descent " + item.phrase.removeprefix("descend "))
        self._set_pending([expedite], station.key)
        return self._transmit(station, f"{self.cs}, {expedite.phrase}", state)

    def _downwind_extension(self, station: Station, state: AircraftState, along: float) -> list[Response]:
        """Where the base turn was planned but the aircraft is still too high for it: the downwind made longer
        (up to EXTEND_MAX_NM), said once with the track miles that way: "extending downwind for descent, six two
        track miles to touchdown" (Milestone 12 E)."""
        planned = self._planned_base_nm(state)
        if self.downwind_extended or along < planned - vectors.BASE_TURN_LEAD_NM or \
                self._base_along_nm(state) - vectors.BASE_TURN_LEAD_NM <= along:
            return []
        self.downwind_extended = True
        expected = self.miles_said - self.miles_flown if self.miles_said is not None else None
        miles = self._track_miles(state)
        if expected is not None and miles is not None and miles - expected < MILES_CHANGE_NM:
            self._miles_phrase(state)  # not worth a word: the new count from now on
            return []
        phrase = self._miles_phrase(state)
        return self._transmit(station, f"{self.cs}, extending downwind for descent" +
                              (f", {phrase}" if phrase else ""), state)

    def _shortcut_item(self, state: AircraftState) -> rb.Item | None:
        """"proceed direct Delta Mike four two niner" to a later fix of the transition when the track miles that way
        are still enough for the height and speed with the base turn where it normally comes (Milestone 12 B, the
        user: "Direct + Base, sobald es passt"): the downwind made longer up to TROMBONE_MAX_NM stays in hand for
        traffic and a slow descent, the FMC does not know it. The transition then goes on from that fix. Not along a STAR,
        nor with an arrival ahead in the sequence: then the whole transition. A fix before the last only
        SHORTCUT_DECIDE_NM before the fix flown to."""
        if self.transition_star or self._ahead_in_sequence(state):
            return None
        legs, at = self.transition_legs, self.transition_at
        end = self.destination.runway_end(self.arrival_runway)
        base = vectors.base_along_nm(self._join_nm())
        need = vectors.energy_nm(state.alt_msl_ft - self.destination.elevation_ft,
                                 vectors.ias_kt(state.ground_speed_kt, state.alt_msl_ft))
        heading_true = (state.heading_mag + (self.destination.mag_var or 0)) % 360
        decide = distance_nm(state.lat, state.lon, legs[at].lat, legs[at].lon) <= SHORTCUT_DECIDE_NM
        k = shortcut_fix(legs, at, state.lat, state.lon, heading_true, end, base, need, last_only=not decide)
        if k is None:
            return None
        self.transition_at, self.transition_from = k, (state.lat, state.lon)
        return rb.direct(legs[k].ident)

    def _transition_end(self, station: Station, state: AircraftState, last: Leg, now: float | None):
        """The vectors fix passed: Approach vectors from here, the downwind flown on the procedure's course until the
        base turn. A transition without vectors: the approach clearance. The STAR's last fix: the vectors."""
        if self.transition_star:
            return self._vectors_instead(station, state, said=True)
        if not last.vectors:
            return self._transition_clearance(station, state)
        end = self.destination.runway_end(self.arrival_runway)
        along, across = vectors.frame(end, state.lat, state.lon)
        self.vectoring = station
        if vectors.straight_in(along, across, self._join_nm()):
            return self._vectors_instead(station, state)  # already far out in front: turned in at once
        self.vector_leg, self.vector_side, self.vector_at = "downwind", vectors.side_of(across), now
        course = last.course if last.course is not None else state.heading_mag
        self.vector_heading, self.vector_own = round(course / 5) * 5 % 360 or 360, True
        return []

    def _vectors_instead(self, station: Station, state: AircraftState, said: bool = False) -> list[Response]:
        """Off the transition: radar vectors, the first heading as a turn. After the STAR (said: "expect vectors"
        was in the first call) the heading and the approach speed, without the vectors repeated."""
        self.vectoring, self.vector_own = station, False
        end = self.destination.runway_end(self.arrival_runway)
        heading = self._first_vector(end, state)
        items = [rb.heading(heading, vectors.turn_direction(state.heading_mag, heading))]
        if said:  # "expect vectors" was said, not yet the miles of the vectors
            self.miles_said = None
            if slower := self._profile_speed(state):
                items.append(slower)
            self._set_pending(items, station.key)
            return self._transmit(station, f"{self.cs}, " + rb.instruction_text(items)
                                  + self._miles_text(state, expect=True), state)
        self._set_pending(items, station.key)
        kind = "ILS" if end.ils else "RNAV"
        return self._transmit(station, f"{self.cs}, {items[0].phrase}, vectors {kind} approach runway "
                                       f"{spoken.runway(end.name)}" + self._miles_text(state, expect=True), state)

    def _transition_clearance(self, station: Station, state: AircraftState) -> list[Response]:
        """At the end of a transition flown without vectors (it ends on the final): "cleared ILS approach …"."""
        self.phase, self.approach_cleared = "approach", True
        end = self.destination.runway_end(self.arrival_runway)
        cleared = rb.Item("runway", end.name,
                          f"cleared {self.arrival.approach_kind} approach runway {spoken.runway(end.name)}")
        sequence = f"{seq}, " if (seq := self._sequence(state)) else ""
        self._set_pending([cleared], station.key)
        return self._transmit(station, f"{self.cs}, {sequence}{cleared.phrase}", state)

    # --- the track miles to touchdown (Milestone 12 C, the user: "Erstanruf + Änderung", "expect direct" with the
    # vectors) ------------------------------------------------------------------------------------------------

    def _track_miles(self, state: AircraftState) -> float | None:
        """The miles still to fly to the threshold as Approach plans them: along the transition and round the
        pattern with the base turn where it is planned (behind traffic farther out, not the extra miles for an
        aircraft still high), on the vectors from where the aircraft is, cleared along the final; before Approach
        along the route (as for the descent)."""
        if self.destination is None or not self.arrival_runway:
            return None
        end = self.destination.runway_end(self.arrival_runway)
        if end is None:
            return None
        along, across = vectors.frame(end, state.lat, state.lon)
        if self.approach_cleared or self.phase in ("final", "landing"):
            return max(0.0, along)
        if self.transition_legs and self.transition_at < len(self.transition_legs):
            return track_via_nm(self.transition_legs, self.transition_at, state.lat, state.lon, end,
                                self._planned_base_nm(state), vectors_after=self.transition_star)
        if self.vectoring and self.vector_leg == "downwind":
            base = self._base_along_nm(state) if self.downwind_extended else self._planned_base_nm(state)
            beside = across if self.vector_own else self.vector_side * vectors.DOWNWIND_NM
            return distance_nm(state.lat, state.lon, *vectors.point(end, base, beside)) + abs(beside) + base
        if self.vectoring:
            return abs(across) + max(0.0, along)
        return self._path_to_go_nm(state)

    def _miles_phrase(self, state: AircraftState) -> str | None:
        """"fife two track miles to touchdown", remembered as said."""
        miles = self._track_miles(state)
        if miles is None:
            return None
        self.miles_said, self.miles_flown, self.miles_at = round(miles), 0.0, (state.lat, state.lon)
        self.miles_plan = self._miles_plan(state)
        return f"{spoken.digits(self.miles_said)} track miles to touchdown"

    def _miles_text(self, state: AircraftState, expect: bool = False) -> str:
        """The end of Approach's first call: ", 52 track miles to touchdown"; with vectors (expect) first "expect
        direct Delta Mike four three eight", the approach's first fix, for the FMC: a hint, not read back."""
        phrase = self._miles_phrase(state)
        if phrase is None:
            return ""
        fix = self._join_fix() if expect else None
        return f", expect direct {spoken.fix(fix.ident)}, {phrase}" if fix else f", {phrase}"

    def _count_miles(self, state: AircraftState) -> None:
        """Every tick: the miles flown since the track miles were said."""
        if self.miles_said is None or self.miles_at is None:
            return
        self.miles_flown += distance_nm(*self.miles_at, state.lat, state.lon)
        self.miles_at = (state.lat, state.lon)

    def _miles_plan(self, state: AircraftState) -> tuple:
        """What Approach plans: the runway, the transition's fix flown to, the vectors, the base turn's distance."""
        return (self.arrival_runway, self.transition_at if self.transition_legs else None, bool(self.vectoring),
                round(self._planned_base_nm(state)) if self.destination and self.arrival_runway else None)

    def _miles_changed(self, state: AircraftState) -> str | None:
        """The track miles said again when Approach's plan changed (a direct, a longer downwind for traffic, other
        vectors) and they differ by MILES_CHANGE_NM from what was said less the miles flown since; not for a drift
        off the way. None once cleared for the approach."""
        if self.miles_said is None or self.approach_cleared or self._miles_plan(state) == self.miles_plan:
            return None
        miles = self._track_miles(state)
        if miles is None:
            return None
        expected = self.miles_said - self.miles_flown
        phrase = self._miles_phrase(state)  # the new plan's miles count from now on, also when not worth telling
        return phrase if abs(miles - expected) >= MILES_CHANGE_NM else None

    def _miles_call(self, station: Station, state: AircraftState) -> list[Response]:
        """A call of its own when the track miles changed: "downwind extended for traffic, six four track miles
        to touchdown". No readback."""
        before = self.miles_said - self.miles_flown if self.miles_said is not None else None
        if not (phrase := self._miles_changed(state)):
            return []
        longer = before is not None and self.miles_said > before
        reason = "downwind extended for traffic, " if longer and self._ahead_in_sequence(state) else ""
        return self._transmit(station, f"{self.cs}, {reason}{phrase}", state)

    def _track_miles_answer(self, station: Station, state: AircraftState) -> list[Response]:
        """"request track miles": the miles to touchdown, from Approach and also from Center."""
        phrase = self._miles_phrase(state) if self.phase in ("climb", "enroute", "arrival", "approach", "final",
                                                            "landing") else None
        return [self._say(station, f"{self.cs}, {phrase}" if phrase else f"{self.cs}, track miles not available")]

    def _planned_base_nm(self, state: AircraftState) -> float:
        """Where the base turn is planned: so the intercept joins the final at the approach's first fix, farther
        out behind an arrival ahead (the "trombone"); TROMBONE_MAX_NM at the most."""
        _, across = vectors.frame(self.destination.runway_end(self.arrival_runway), state.lat, state.lon)
        base = vectors.base_along_nm(self._join_nm())
        along = base
        if ahead := self._ahead_in_sequence(state):
            nm, t, _ = ahead[0]
            need = wake.approach_spacing_nm(wake.category(t.model, t.title), wake.category(self.plan.aircraft or ""))
            along = max(along, nm + need + 1 - abs(across))
        return min(max(TROMBONE_MAX_NM, base), along)

    def _base_along_nm(self, state: AircraftState) -> float:
        """How far out the base turn comes on the procedure's downwind: so the intercept joins the final at the
        approach's first fix (vectors.base_along_nm); farther when the aircraft is still high (vectors.energy_along_nm),
        or with an arrival ahead so it is the spacing ahead after the turn (the "trombone"); TROMBONE_MAX_NM at the
        most."""
        _, across = vectors.frame(self.destination.runway_end(self.arrival_runway), state.lat, state.lon)
        base = vectors.base_along_nm(self._join_nm())
        energy = vectors.energy_along_nm(state.alt_msl_ft - self.destination.elevation_ft, across)
        return max(self._planned_base_nm(state), min(max(EXTEND_MAX_NM, base), energy))
