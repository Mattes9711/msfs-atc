"""In the air: handoffs, Departure and Center (levels, direct-to, sectors, the descent), Approach (vectors, the ILS,
the sequence and speed control). A part of Controller (atc/controller/controller.py), split off to keep the files
short; it uses the controller's state through self."""
import math

from atc.airport.geo import bearing_deg, distance_nm
from atc.controller import readback as rb
from atc.controller.give_way import traffic_name
from atc.controller import vectors, wake
from atc.sim.traffic import M_PER_NM, Traffic
from atc.controller.arrival import entry_fix, plan_arrival, spoken_arrival
from atc.controller.transition import path_legs, path_to_go_nm
from atc.flightplan.route import first_fix
from atc.flightplan.track import flying_to, track_ahead, track_to_go_nm
from atc.intent.schema import Intent
from atc.phraseology import spoken
from atc.sim.base import AircraftState
from atc.units import format_khz
from atc.controller.common import (APPROACH_SPEED_KT, CENTER_HANDOFF_FT, CENTER_HANDOFF_NM, CLOSE_PARALLEL_M,
                                   APPROACH_HANDOFF_NM, CLOSING_KT, DEPARTURE_CEILING_FL, DESCENT_CHECK_S, DESCENDING_FT,
                                   LEVEL_REACHED_FT, DESCENT_ALTITUDE_FT, DESCENT_CALL_S, DESCENT_FL, DESCENT_LEAD_NM,
                                   STEP_AHEAD_FT, STEP_BELOW_BORDER_FT, STEP_MIN_FT, STEP_SPLIT_FT,
                                   CROSSING_FL_FT,
                                   VECTOR_ALLOWANCE_NM,
                                   DESCENT_MARGIN_NM, DIRECT_MAX_NM, FINAL_CONE_DEG, FINAL_CONE_NM, FINAL_FIX_NM,
                                   FINAL_SPEED_KT, FOUR_MILES_KT, SPEED_LIMIT_FT, STAR_SPEED_KT, GAP_SHRINK_NM, INTERCEPT_ANGLE, JOIN_ACROSS_NM, JOIN_MAX_NM,
                                   JOIN_MIN_NM, MAX_FL,
                                   ON_COURSE_DEG, ON_FINAL_HEADING_DEG, PATTERN_AGL_FT, PATTERN_NM, SHORTCUTS,
                                   SHORTCUT_MIN_NM,
                                   SHORTCUT_SKIPS, CENTER_TURNS_FT,
                                   SPACING_SPEED_KT, SPEED_CONTROL_UNTIL_NM, VFR_SQUAWK, Response,
                                   Station, center_station)


class AirMixin:
    def _handoff(self, from_role: str, to_role: str, next_phase: str, state: AircraftState,
                 before: list[rb.Item] | None = None) -> list[Response]:
        return self._hand_over(self.station(from_role), self.station(to_role), next_phase, state,
                               missing=f"no {to_role.replace('_', ' ')} frequency in the airport data", before=before)

    def _hand_over(self, sender: Station | None, receiver: Station | None, next_phase: str, state: AircraftState,
                   missing: str = "", before: list[rb.Item] | None = None) -> list[Response]:
        """"contact Munich Tower …"; before: items said first and read back with it (the 160 knots to 4 nm)."""
        self.phase = next_phase
        if receiver is None:
            return [Response(missing, spoken=False)]
        if sender is not None and sender.key == receiver.key:
            # No Approach (EDDW, EDDN): the Tower vectored the aircraft itself and must not hand it to itself. The
            # emulator's flights waited for a check-in that never came and were sent around (2026-11-19).
            return self._final_call(sender, state, auto=True) if next_phase == "final" else []
        item = rb.contact(receiver.name, receiver.freq.khz)
        self.call_next = receiver
        if sender is None:
            return [Response(f"{item.phrase}", spoken=False)]
        items = [*(before or []), item]
        self._set_pending(items, sender.key, handoff_to=receiver.key)
        return self._transmit(sender, f"{self.cs}, " + rb.instruction_text(items), state)

    def _radar_contact(self, station: Station) -> list[Response]:
        """Departure: climb (with Center sectors only up to FL240: Center gives the cruise level). The SID is flown
        as published (the user, 2026-11-21: "exactly on the SID/STAR"; "direct AMLUH" at 800 ft cut the AMLU2G
        departure short); without a SID direct to the route's first waypoint."""
        self.phase = "climb"
        items = []
        if self.plan.cruise_ft and self.plan.cruise_ft > 5000:
            fl = self.plan.cruise_ft // 100
            items.append(rb.level(min(fl, DEPARTURE_CEILING_FL) if self.centers else fl))
        if not self._sid_flown() and (fix := first_fix(self.plan.route)):
            items.append(rb.direct(fix))
        self._set_pending(items, station.key)
        return [self._say(station, ", ".join([f"{self.cs}, {station.name}, radar contact", *(i.phrase for i in items)]))]

    def _sid_flown(self) -> bool:
        """The plan departs on a SID: its name in the plan, or SID points in its waypoints."""
        return bool(self.plan.sid) or any(w.leg == "sid" for w in self.plan.waypoints)

    def _cleared_ft(self) -> int | None:
        """The last level or altitude given, in feet."""
        level = self.cleared_level or ""
        if level.startswith("FL"):
            return int(level[2:]) * 100
        return int(level.split()[0]) if level else None

    def _route_ahead(self, state: AircraftState) -> list:
        """Plan waypoints (route and STAR) still ahead: closer to the destination than the aircraft."""
        if self.destination is None or not self.plan.waypoints:
            return []
        dest = self.destination
        to_go = distance_nm(state.lat, state.lon, dest.lat, dest.lon)
        return [w for w in self.plan.waypoints if w.leg != "sid"
                and distance_nm(w.lat, w.lon, dest.lat, dest.lon) < to_go - 1]

    def _en_route_ahead(self, state: AircraftState) -> list:
        """The route points ahead up to the arrival's entry fix (LANDU), not past it: what Center may send the
        aircraft direct to before the descent (Milestone 10 C)."""
        points = [w for w in self.plan.waypoints if w.leg != "sid"]
        entry = entry_fix(self.plan, self.procedures)
        last = next((i for i, w in enumerate(points) if w.ident == entry), None)
        en_route = {id(w) for w in (points if last is None else points[:last + 1]) if w.leg == "route"}
        return [w for w in self._route_ahead(state) if id(w) in en_route]

    def _next_route_points(self, state: AircraftState) -> list:
        """In the plan's order, the waypoint the aircraft flies to (the fix it was sent direct to) and the ones after
        it up to the arrival's entry fix: a direct-to the k-th of them leaves out k points (the user, 2026-11-21)."""
        dest = (self.destination.lat, self.destination.lon)
        points = list(self.plan.waypoints)
        idents = [w.ident for w in points]
        to = flying_to(self.plan.waypoints, dest, state.lat, state.lon)
        if self.direct_fix in idents[to:]:  # straight to it: the points before it are left out already
            to = idents.index(self.direct_fix, to)
        entry = entry_fix(self.plan, self.procedures)
        last = idents.index(entry) if entry in idents[to:] else len(points) - 1
        return [w for w in points[to:last + 1] if w.leg != "star"]

    def _arrival_ahead(self, state: AircraftState) -> set[str]:
        """The fixes ahead on the arrival cleared with the descent: the STAR and the transition to the approach
        from Little Navmap, else the plan's STAR points and its entry fix."""
        dest = self.destination
        to_go = distance_nm(state.lat, state.lon, dest.lat, dest.lon)
        if self.arrival and self.arrival.star:
            legs = self.arrival.star.legs + (self.arrival.transition.legs if self.arrival.transition else ())
            return {leg.ident for leg in legs if leg.ident and leg.lat is not None
                    and distance_nm(leg.lat, leg.lon, dest.lat, dest.lon) < to_go - 1}
        entry = entry_fix(self.plan, self.procedures)
        return {w.ident for w in self._route_ahead(state) if w.leg == "star" or w.ident == entry}

    def _center_check_in(self, station: Station, state: AircraftState) -> list[Response]:
        """First call to a Center: identified, the rest of the climb to the cruise level, and a direct-to: the
        farthest route point ahead within DIRECT_MAX_NM (a shortcut, as Center often gives). On the descent its next
        step (Milestone 13 A, the user: "gleich beim Check-in")."""
        if self.descent_more and (level_ft := self._lower_step_ft(state)) is not None:
            items, crossing, written = self._descend_to(level_ft, state)
            self._set_pending(items, station.key, tail=written)
            return [self._say(station, ", ".join([f"{self.cs}, {station.name}, identified", rb.instruction_text(items),
                                                  *([crossing] if crossing else [])]))]
        items = []
        cleared, cruise = self._cleared_ft(), self.plan.cruise_ft
        if cruise and (cleared is None or cleared < cruise) and not self.descent_given:
            items.append(rb.level(cruise // 100))
        if fix := self._shortcut(state):
            items.append(rb.direct(fix))
        self._set_pending(items, station.key)
        return [self._say(station, ", ".join([f"{self.cs}, {station.name}, identified", *(i.phrase for i in items)]))]

    def _shortcut(self, state: AircraftState) -> str | None:
        """A direct-to Center gives on the check-in, only as a real shortcut (Milestone 8, A2, the user: "1-2 real
        shortcuts a flight"; the test flight got one at every check-in, Zucka and Landu twice): of the next route
        points, leaving out at most SHORTCUT_SKIPS (the user, 2026-11-21), the one within DIRECT_MAX_NM that saves
        most against the way the aircraft flies now, at least SHORTCUT_MIN_NM; at most SHORTCUTS a flight, never
        the fix already given.
        Only en route (Milestone 10 C; the test flight got "direct Landu" at the Frankfurt check-in, which cut the
        top of descent away): never after the descent, never past the STAR's first fix, never to it above
        CENTER_TURNS_FT, and only when the track left after it still reaches to the top of descent."""
        if self.shortcuts >= SHORTCUTS or self.destination is None or self.descent_given:
            return None
        dest = (self.destination.lat, self.destination.lon)
        now, room = self._track_to_go_nm(state), self._top_of_descent_nm(state)
        ahead = self._next_route_points(state)
        entry = entry_fix(self.plan, self.procedures) if state.alt_msl_ft > CENTER_TURNS_FT else None
        left = {w.ident: track_to_go_nm(self.plan.waypoints, dest, state.lat, state.lon, w.ident)
                for w in ahead[:SHORTCUT_SKIPS + 1] if w.leg == "route" and w.ident not in (self.direct_fix, entry)
                and distance_nm(state.lat, state.lon, w.lat, w.lon) <= DIRECT_MAX_NM}
        saved = {fix: now - miles for fix, miles in left.items() if miles >= room}
        fix = max(saved, key=saved.get, default=None)
        if fix is None or saved[fix] < SHORTCUT_MIN_NM:
            return None
        self.shortcuts += 1
        return fix

    def _level_request(self, intent: Intent, station: Station, state: AircraftState) -> list[Response]:
        """"request higher" (to the cruise level) or "request flight level 370" (up or down)."""
        fl = intent.items.get("flight_level")
        cruise = self.plan.cruise_ft
        target = fl * 100 if fl else (cruise if cruise and (self._cleared_ft() or 0) < cruise else None)
        if target is None:
            return [self._say(station, f"{self.cs}, say requested level")]
        if target > MAX_FL * 100:
            return [self._say(station, f"{self.cs}, unable {spoken.flight_level(target)}, maximum "
                                       f"{spoken.flight_level(MAX_FL * 100)}")]
        item = rb.level(target // 100, "climb" if target > state.alt_msl_ft else "descend")
        self._set_pending([item], station.key)
        return [self._say(station, f"{self.cs}, {item.phrase}")]

    def _direct_request(self, intent: Intent, station: Station, state: AircraftState) -> list[Response]:
        """Direct to a waypoint of the plan that is still ahead: en route a route point up to the STAR's first fix,
        after the descent only a fix ahead on the arrival cleared (Milestone 10 C: not off the arrival route).
        Without waypoints (manual plan) any fix written in the route is accepted: there are no positions to check."""
        fix = intent.items["direct"]
        on_arrival = self.descent_given and self.destination is not None
        if not self.plan.waypoints:
            known = set(self.plan.route.upper().split())
        elif on_arrival:
            known = self._arrival_ahead(state)
        else:
            known = {w.ident for w in self._en_route_ahead(state)}
        if fix not in known:
            where = "arrival" if on_arrival and self.plan.waypoints else "route"
            return [self._say(station, f"{self.cs}, unable direct {fix.title()}, not ahead on your {where}")]
        item = rb.direct(fix)
        self._set_pending([item], station.key)
        return [self._say(station, f"{self.cs}, {item.phrase}")]

    def _center_progress(self, state: AircraftState) -> list[Response]:
        """Departure -> Center once out of the terminal area, then Center -> Center at each sector boundary.
        Meant to run every second (tick). A sector whose frequency is not known never gets the aircraft."""
        if self.call_next is not None or (self.pending and self.handoff_to):
            # Handed over, and the pilot hasn't checked in yet: no second handoff on top (found in the user's flight:
            # Approach → Bremen 125.100, and 12 s later Bremen 125.100 → 119.825 before the pilot was there)
            return []
        if self.phase == "climb":
            from_origin = distance_nm(state.lat, state.lon, self.airport.lat, self.airport.lon)
            if state.alt_msl_ft < CENTER_HANDOFF_FT and from_origin < CENTER_HANDOFF_NM:
                return []
            sender = self.station("departure")
        else:
            sender = self.center
        sector = self.centers.at(state.lat, state.lon, state.alt_msl_ft)
        if sector is None:
            if self.phase == "enroute" and sender is None:
                return []  # radar service already terminated
            return self._radar_service_terminated(sender, state)
        if sector.placeholder:
            return []  # nobody to hand over to: whoever has the aircraft keeps it
        station = center_station(sector)
        if self.phase == "enroute" and sender is None:
            self.center = station  # back inside a sector after radar service was terminated
            return [Response(f"now inside {sector.name} airspace ({sector.fir}): call {station.name} on "
                             f"{format_khz(station.freq.khz)} for radar service", spoken=False)]
        if sender is not None and station.key == sender.key:
            return []
        self.previous_center, self.center = self.center, station
        return self._hand_over(sender, station, "enroute", state)

    def _radar_service_terminated(self, sender: Station | None, state: AircraftState) -> list[Response]:
        """Outside every known sector: nobody to hand the aircraft to."""
        self.phase, self.center = "enroute", None
        item = rb.squawk(VFR_SQUAWK)
        text = f"radar service terminated, {item.phrase}, frequency change approved"
        if sender is None:
            return [Response(text, spoken=False)]
        self.squawk = VFR_SQUAWK
        self._set_pending([item], sender.key)
        return self._transmit(sender, f"{self.cs}, {text}", state)

    def _track_to_go_nm(self, state: AircraftState) -> float:
        """Along the planned route (SID, airways, STAR) to the destination; straight there without one."""
        return track_to_go_nm(self.plan.waypoints, (self.destination.lat, self.destination.lon),
                              state.lat, state.lon, self.direct_fix)

    def _path_to_go_nm(self, state: AircraftState) -> float:
        """The miles the aircraft will really fly to the field: the planned route, but at most VECTOR_ALLOWANCE_NM
        more than straight there, as Approach vectors off a long STAR (the user's flight to EDDH: NOLG3P loops about
        45 nm north-east and back; counted along it the descent came 48 nm from the field at FL320, Approach then
        vectored straight in and the aircraft was still at FL220 12 nm out). Compared with _top_of_descent_nm.
        Shorter still when the vectors to the landing runway are (atc/controller/vectors.py path_nm): the emulator's
        flight from the south to EDDH 05 was turned in at about straight + 7 nm and came 1560 ft high at 10 nm."""
        end = self.destination.runway_end(self.arrival_runway) if self.arrival_runway else None
        if (along := self._transition_to_go_nm(state, end)) is not None:
            return along
        straight = distance_nm(state.lat, state.lon, self.destination.lat, self.destination.lon)
        path = min(self._track_to_go_nm(state), straight + VECTOR_ALLOWANCE_NM)
        return min(path, vectors.path_nm(end, state.lat, state.lon, self._join_nm())) if end else path

    def _transition_to_go_nm(self, state: AircraftState, end) -> float | None:
        """Along the arrival's transition when one with positions leads to the landing runway and the aircraft is on
        its way along it (transition.path_to_go_nm); None when Approach vectors or there is none."""
        arrival = self.arrival or self._expected_arrival()
        if (end is None or arrival is None or arrival.transition is None or arrival.runway != self.arrival_runway
                or self.vectoring or (self.transition_flown and self.transition_legs is None)):
            return None
        legs = path_legs(arrival)
        if not legs:
            return None
        first = legs[0]
        dest = (self.destination.lat, self.destination.lon)
        on_route = any(w.ident == first.ident for w in self.plan.waypoints)
        to_first = (self._track_to_go_nm(state) - track_to_go_nm(self.plan.waypoints, dest, first.lat, first.lon)
                    if on_route else None)
        return path_to_go_nm(legs, end, state.lat, state.lon, to_first, self._join_nm())

    def top_of_descent_in_nm(self, state: AircraftState) -> float:
        """How far ahead the top of descent is (<= 0: there or past). For the airport the way left as Approach
        vectors it (_path_to_go_nm); for the STAR's constraints the planned track, as the fixes before them are
        flown."""
        return min(self._path_to_go_nm(state) - self._airport_descent_nm(state),
                   self._track_to_go_nm(state) - self._constraint_descent_nm(state))

    def descent_due_in_nm(self, state: AircraftState) -> float:
        """How far ahead Center gives the descent (<= 0: due now): DESCENT_CALL_S before the top of descent at the
        ground speed, at least DESCENT_LEAD_NM (Milestone 12 A)."""
        return self.top_of_descent_in_nm(state) - self._descent_call_nm(state)

    @staticmethod
    def _descent_call_nm(state: AircraftState) -> float:
        return max(DESCENT_LEAD_NM, state.ground_speed_kt * DESCENT_CALL_S / 3600)

    def _top_of_descent_nm(self, state: AircraftState) -> float:
        """Track miles to go at which the descent is given at the latest, for the airport or the STAR's constraints
        (what a direct-to must leave, _shortcut)."""
        return max(self._airport_descent_nm(state) + DESCENT_LEAD_NM, self._constraint_descent_nm(state))

    def _airport_descent_nm(self, state: AircraftState) -> float:
        """Miles to go at the top of descent for the airport. With SimBrief's TOD (what the FMC plans): its track
        miles to go, moved 3 nm earlier per 1000 ft the aircraft cruises above the level SimBrief plans there (after
        a step descent lower than the cruise level). Without it the 3-in-1 rule: 3 nm per 1000 ft to lose, plus a
        margin to be down before the approach."""
        if self.plan.tod is not None:
            planned = self.plan.tod_ft or self.plan.cruise_ft
            top = max(state.alt_msl_ft, planned or 0)  # already lower: the point must not move back
            tod = track_to_go_nm(self.plan.waypoints, (self.destination.lat, self.destination.lon), *self.plan.tod)
            above = (top - (planned or top)) / 1000 * 3
            return max(0.0, tod + above)
        top = max(state.alt_msl_ft, self.plan.cruise_ft or 0)
        return max(0.0, top - DESCENT_ALTITUDE_FT) / 1000 * 3 + DESCENT_MARGIN_NM

    def _join_fix(self):
        """The published approach's first fix (an IF with a position), where the vectors join the final; None
        without approach data."""
        if self.procedures is None or self.destination is None or not self.arrival_runway:
            return None
        arrival = self._expected_arrival()
        approach = (arrival.approach if arrival and arrival.runway == self.arrival_runway and arrival.approach
                    else self.procedures.approach(self.arrival_runway))
        first = approach.legs[0] if approach and approach.legs else None
        return first if first is not None and first.path == "IF" and first.lat is not None else None

    def _join_nm(self) -> float:
        """How far out the vectors bring the aircraft onto the final: the published approach's intermediate fix,
        where the approach begins as the FMS flies it (EDDM ILS 08R: DM441 16.9 nm, at or above 5000 ft; EDDH ILS
        23: HHW13 13 nm). Without approach data vectors.ESTABLISHED_BY_NM."""
        first = self._join_fix()
        if first is None:
            return vectors.ESTABLISHED_BY_NM
        along, across = vectors.frame(self.destination.runway_end(self.arrival_runway), first.lat, first.lon)
        return along if abs(across) <= JOIN_ACROSS_NM and JOIN_MIN_NM <= along <= JOIN_MAX_NM             else vectors.ESTABLISHED_BY_NM

    def _expected_arrival(self):
        """The arrival as it would be planned now for the landing runway (fixed with the descent, Milestone 10 B);
        None without Little Navmap's procedures. Kept until the runway or the procedures change."""
        if self.arrival is not None or self.procedures is None or self.destination is None:
            return self.arrival
        runway, procedures, arrival = self.arrival_preview or (None, None, None)
        if arrival is None or runway != self.arrival_runway or procedures is not self.procedures:
            arrival = plan_arrival(self.destination, self.arrival_runway, self.plan, self.procedures)
            self.arrival_preview = (self.arrival_runway, self.procedures, arrival)
        return arrival

    def _constraint_descent_nm(self, state: AircraftState) -> float:
        """Track miles to go at which the descent must come to meet the STAR's "at or below" constraints (Milestone
        10 D: LANDU at or below FL100), by the 3-in-1 rule from the level flown now, plus DESCENT_LEAD_NM for the
        turns cut short and the slowing down on the way (the emulator, 2026-12-12: from the exact point LANDU came
        1000 ft high)."""
        arrival = self._expected_arrival()
        if arrival is None or arrival.star is None:
            return 0.0
        dest, top = (self.destination.lat, self.destination.lon), max(state.alt_msl_ft, self.plan.cruise_ft or 0)
        need = [track_to_go_nm(self.plan.waypoints, dest, leg.lat, leg.lon) + (top - leg.ceiling_ft) / 1000 * 3
                for leg in arrival.star.legs if leg.ceiling_ft and leg.lat is not None and top > leg.ceiling_ft]
        return max(need) + DESCENT_LEAD_NM if need else 0.0

    def _descent_level_ft(self) -> int:
        """Center's descent: to FL100, lower when the STAR's first fix must be crossed lower (Milestone 10 D)."""
        arrival = self._expected_arrival()
        first = arrival.star.legs[0] if arrival and arrival.star and arrival.star.legs else None
        if first is None or not first.ceiling_ft:
            return DESCENT_FL * 100
        return min(DESCENT_FL * 100, first.ceiling_ft // 100 * 100)

    def _descent(self, station: Station | None, state: AircraftState) -> list[Response]:
        """Center's descent, unasked in time (Milestone 12 A) or when asked: the level, "when ready" while the top
        of descent is still ahead (the pilot starts at the FMC's point), the STAR's first fix as a crossing
        restriction when it limits the level, the STAR and the approach to expect."""
        if self.descent_given or self.destination is None or station is None:
            return [self._say(station, f"{self.cs}, roger")] if station else []
        self.descent_given = True
        self.descent_when_ready = False
        self.descent_from_ft = state.alt_msl_ft
        # The landing runway is fixed now, with the STAR and the approach that fit it (Milestone 10 B)
        self.arrival = plan_arrival(self.destination, self.arrival_runway, self.plan, self.procedures)
        star = spoken_arrival(self.arrival, self.plan)
        level_ft = self._descent_level_ft()
        crossing = written = None
        if state.alt_msl_ft > level_ft + 1000 and level_ft > DESCENT_ALTITUDE_FT:
            # In steps: Center to FL100 (and the arrival route), each down to its border (Milestone 13 A); Approach
            # gives the altitude and the QNH
            items, crossing, written = self._descend_to(self._descent_step_ft(state, level_ft), state)
        else:
            items = [rb.altitude(DESCENT_ALTITUDE_FT, self._verb(DESCENT_ALTITUDE_FT, state))]
            if self.destination_metar and self.destination_metar.qnh_hpa:
                items.append(rb.qnh(self.destination_metar.qnh_hpa))
        # The crossing and the STAR are said, but not readback items: whisper writes fix and procedure names too
        # differently to compare. The crossing is in the suggested readback, as a pilot reads it back
        self._set_pending(items, station.key, tail=written)
        text = ", ".join([rb.instruction_text(items), *([crossing] if crossing else []),
                          *([f"cleared {star}"] if star else []),
                          f"expect {self.arrival.approach_kind} approach runway {spoken.runway(self.arrival_runway)}"])
        return self._transmit(station, f"{self.cs}, {text}", state)

    def _descend_to(self, level_ft: int, state: AircraftState) -> tuple[list[rb.Item], str | None, str | None]:
        """Center's descent to a level: the item ("when ready" while the aircraft hasn't left its level and the top
        of descent is still ahead) and the crossing restriction this level meets, said and written. The restriction
        is watched from the first step on (_crossing_check), said with the one that reaches it."""
        last_ft = self._descent_level_ft()
        self.descent_more = level_ft > last_ft
        self.descent_when_ready = (state.alt_msl_ft > self.descent_from_ft - LEVEL_REACHED_FT
                                   and self.top_of_descent_in_nm(state) > DESCENT_LEAD_NM)
        items = [rb.level(level_ft // 100, "when ready descend" if self.descent_when_ready else "descend")]
        crossing, written = self._crossing_restriction(last_ft, state) or (None, None)
        if crossing:
            self.crossing_watch = (self.arrival.star.legs[0], last_ft, rb.level(last_ft // 100, "descend"), crossing,
                                   written)
        return (items, None, None) if self.descent_more else (items, crossing, written)

    def _descent_step_ft(self, state: AircraftState, last_ft: int) -> int:
        """How far down this Center clears the aircraft now (Milestone 13 A): to the level the 3:1 path has at its
        border, STEP_BELOW_BORDER_FT lower and in thousands; to last_ft when it keeps the aircraft until Approach.
        More than STEP_SPLIT_FT at once: halfway first. Departure without Centers: all at once, as before."""
        if self.phase != "enroute" or self.center is None or not self.centers:
            return last_ft
        target = last_ft
        if (border := self._border_level_ft(state)) is not None:
            target = min(border - STEP_BELOW_BORDER_FT, state.alt_msl_ft - STEP_MIN_FT) // 1000 * 1000
        if target < last_ft + STEP_MIN_FT:
            target = last_ft  # the next Center would have next to nothing left
        if state.alt_msl_ft - target > STEP_SPLIT_FT:
            target = round((state.alt_msl_ft + target) / 2000) * 1000
        return int(target)

    def _border_level_ft(self, state: AircraftState) -> float | None:
        """The level the aircraft has, descending 3:1 from its top of descent, where the next Center takes over on
        the way along the route; None when Approach is next or nobody is."""
        dest = (self.destination.lat, self.destination.lon)
        level_until = max(0.0, self.top_of_descent_in_nm(state))
        for nm, lat, lon in track_ahead(self.plan.waypoints, dest, state.lat, state.lon, self.direct_fix):
            if distance_nm(lat, lon, *dest) <= APPROACH_HANDOFF_NM:
                return None
            alt = state.alt_msl_ft - max(0.0, nm - level_until) / vectors.DESCENT_NM_PER_1000_FT * 1000
            sector = self.centers.at(lat, lon, max(alt, 0.0))
            if sector is None:
                return None  # radar service ends there: nobody to go on with the descent
            if not sector.placeholder and center_station(sector).key != self.center.key:
                return alt
        return None

    def _lower_step_ft(self, state: AircraftState) -> int | None:
        """Center's next level on the descent, when there is one worth saying."""
        last, cleared = self._descent_level_ft(), self._cleared_ft()
        step = self._descent_step_ft(state, last)
        if cleared is None or step >= cleared or (step != last and step > cleared - STEP_MIN_FT):
            return None
        return step

    def _next_step(self, station: Station | None, state: AircraftState) -> list[Response]:
        """The same Center's next step, before the aircraft reaches the last one (Milestone 13 A)."""
        cleared = self._cleared_ft()
        if not self.descent_more or station is None or self.phase != "enroute" or self.pending \
                or cleared is None or state.alt_msl_ft > cleared + STEP_AHEAD_FT:
            return []
        if (level_ft := self._lower_step_ft(state)) is None:
            return []
        items, crossing, written = self._descend_to(level_ft, state)
        self._set_pending(items, station.key, tail=written)
        text = ", ".join([rb.instruction_text(items), *([crossing] if crossing else [])])
        return self._transmit(station, f"{self.cs}, {text}", state)

    def _crossing_check(self, state: AircraftState) -> list[Response]:
        """The crossing restriction watched (Milestone 12 E, the user: "vorher warnen"): when the height above it
        needs more miles by the 3:1 rule than are left to the fix, once "expedite descent, cross Landu at or below
        flight level one hundred", read back like the descent. Not before the top of descent after "when ready";
        over once the fix is passed or the level reached."""
        if self.crossing_watch is None or self.call_next is not None:  # handed over, not called yet
            return []
        fix, level_ft, item, said, written = self.crossing_watch
        dist = self._track_to_fix_nm(fix, state)
        passed = distance_nm(state.lat, state.lon, fix.lat, fix.lon) <= 1.5 or \
            all(w.ident != fix.ident for w in self._route_ahead(state))
        if passed or state.alt_msl_ft <= level_ft + LEVEL_REACHED_FT or self.phase not in ("climb", "enroute", "arrival"):
            self.crossing_watch = None
            return []
        if self.descent_when_ready and self.top_of_descent_in_nm(state) > 0:
            return []
        if (state.alt_msl_ft - level_ft) / 1000 * vectors.DESCENT_NM_PER_1000_FT <= dist:
            return []
        station = self.expected_station()
        if station is None or self.pending:
            return []
        self.crossing_watch, self.descent_more = None, False  # the level of the restriction: the last one (13 A)
        expedite = rb.Item(item.key, item.value, "expedite descent " + item.phrase.split("descend ", 1)[1])
        self._set_pending([expedite], station.key, tail=written)
        return self._transmit(station, f"{self.cs}, expedite descent, {said}", state)

    def _track_to_fix_nm(self, fix, state: AircraftState) -> float:
        """The miles along the route to a fix of it (the STAR's first), not straight there: the descent is planned
        along the route (the emulator, 2026-12-12: straight to LANDU "expedite" came right at the top of descent)."""
        dest = (self.destination.lat, self.destination.lon)
        return self._track_to_go_nm(state) - track_to_go_nm(self.plan.waypoints, dest, fix.lat, fix.lon)

    def _crossing_restriction(self, level_ft: int, state: AircraftState) -> tuple[str, str] | None:
        """("cross LANDU at or below flight level one hundred", as the pilot writes it: "... flight level 100"): the
        STAR's first fix when its "at or below" is the level Center descends to, the fix is still ahead and far
        enough to make it by the 3:1 rule."""
        arrival = self.arrival
        first = arrival.star.legs[0] if arrival and arrival.star and arrival.star.legs else None
        if first is None or first.lat is None or not first.ceiling_ft or first.ceiling_ft // 100 * 100 != level_ft:
            return None
        if all(w.ident != first.ident for w in self._route_ahead(state)):
            return None
        if (state.alt_msl_ft - level_ft) / 1000 * vectors.DESCENT_NM_PER_1000_FT > self._track_to_fix_nm(first, state):
            return None  # given too late to be met (Milestone 12 E): not said, so not watched either
        if level_ft >= CROSSING_FL_FT:
            said, written = spoken.flight_level(level_ft), f"flight level {level_ft // 100:03d}"
        else:
            said, written = f"altitude {spoken.altitude(level_ft)}", f"{level_ft} feet"
        return f"cross {first.ident.title()} at or below {said}", f"cross {first.ident} at or below {written}"

    @staticmethod
    def _verb(feet: int, state: AircraftState) -> str:
        """"climb" to an altitude above the aircraft: a short flight (EDDM-EDDN at FL240) is still climbing when
        the descent comes, and an aircraft checks in low after a go-around (the emulator, 2026-11-19)."""
        return "climb" if state.alt_msl_ft < feet - 200 else "descend"

    def _watch_descent(self, item: rb.Item) -> None:
        """A level or altitude given: a descent is watched until the aircraft is there, a climb ends the watch."""
        feet = item.value * 100 if item.key == "flight_level" else item.value
        if item.phrase.removeprefix("when ready ").startswith("descend "):
            if self.descent_watch is None or self.descent_watch[0] != feet:
                self.descent_watch = (feet, item, None, False)
        elif item.phrase.startswith("climb "):
            self.descent_watch = None

    def _descent_check(self, state: AircraftState, now: float | None) -> list[Response]:
        """The aircraft doesn't leave its level after a descent (Milestone 10 D): "confirm descending altitude four
        thousand fife hundred feet", once per descent, read back like the descent. Only with the live clock."""
        if self.descent_watch is None or now is None or state.on_ground:
            return []
        feet, item, since, asked = self.descent_watch
        if state.alt_msl_ft <= feet + LEVEL_REACHED_FT:
            self.descent_watch = None
            return []
        if self.descent_when_ready and self.top_of_descent_in_nm(state) > 0:
            self.descent_watch = (feet, item, None, asked)  # "when ready": the time runs from the top of descent
            return []
        if since is None or since[1] - state.alt_msl_ft >= DESCENDING_FT:
            self.descent_watch = (feet, item, (now, state.alt_msl_ft), asked)
            return []
        station = self.expected_station()
        if asked or now - since[0] < DESCENT_CHECK_S or station is None:
            return []
        self.descent_watch = (feet, item, since, True)
        confirm = rb.Item(item.key, item.value,
                          "confirm descending " + item.phrase.removeprefix("when ready ").removeprefix("descend "))
        self._set_pending([confirm], station.key)
        return self._transmit(station, f"{self.cs}, {confirm.phrase}", state)

    def _final_geometry(self, state: AircraftState) -> tuple:
        """(runway end, final course true, distance to the threshold, side): side > 0 = left of the final course
        when facing the runway, so the intercept heading is the course + 30; side < 0 = the course - 30."""
        end = self.destination.runway_end(self.arrival_runway)
        outbound = (end.heading_true + 180) % 360
        offset = (bearing_deg(end.lat, end.lon, state.lat, state.lon) - outbound + 540) % 360 - 180
        return end, end.heading_true, distance_nm(end.lat, end.lon, state.lat, state.lon), offset

    def _on_final(self, state: AircraftState) -> bool:
        """In the cone in front of the runway and flying towards the final course, within ON_FINAL_HEADING_DEG of
        it: a downwind 4 nm beside the centreline is in the cone 15 nm out, flying away from the runway, and a base
        leg 14 nm out 3.7 nm beside it, flying across (emulator, 2026-11-21: cleared there, onto the localizer
        only 9.3 nm out); both are not on final."""
        _, course, dist, offset = self._final_geometry(state)
        heading_true = state.heading_mag + (self.destination.mag_var or 0)
        towards = abs((heading_true - course + 540) % 360 - 180) <= ON_FINAL_HEADING_DEG
        return dist <= FINAL_CONE_NM and abs(offset) <= FINAL_CONE_DEG and towards

    def _magnetic(self, true_heading: float) -> int:
        """True → magnetic, in the 5-degree steps ATC uses, 360 instead of 000."""
        return round((true_heading - self.destination.mag_var) / 5) * 5 % 360 or 360

    def _vectors(self, station: Station, state: AircraftState) -> list[Response]:
        """First call to Approach: altitude with the QNH, a speed and the first heading of the radar vectors
        (atc/controller/vectors.py), which _vector_progress then follows to the localizer. Already in the final cone
        (e.g. /final in practice mode): the approach clearance at once."""
        if self._on_final(state):
            return self._approach_clearance(station, state)
        if calls := self._start_transition(station, state):  # the transition flown, vectors at its end (Milestone 10 E)
            return calls
        self.phase, self.vectoring, self.vector_own, self.vectors_due = "approach", station, False, None
        end = self.destination.runway_end(self.arrival_runway)
        heading = self._first_vector(end, state)
        items = [rb.altitude(self._approach_altitude(), self._verb(self._approach_altitude(), state))]
        if self.destination_metar and self.destination_metar.qnh_hpa:
            items.append(rb.qnh(self.destination_metar.qnh_hpa))
        items += [*([rb.speed(APPROACH_SPEED_KT)] if self._speeds_given() and state.alt_msl_ft < SPEED_LIMIT_FT
                    else []), rb.heading(heading)]  # above FL100 no speed: 250 below it anyway (Milestone 12 D)
        self._set_pending(items, station.key)
        approach_type = "ILS" if end.ils else "RNAV"
        return [self._say(station, f"{self.cs}, {station.name}, " + rb.instruction_text(items) +
                          f", vectors {approach_type} approach runway {spoken.runway(end.name)}"
                          + self._miles_text(state, expect=True))]

    def _own_vectors(self, state: AircraftState) -> list[Response]:
        """The Tower that also works the approach, after a go-around: the vectors a check-in would have started,
        called by the controller (only heard on its frequency)."""
        station, self.vectors_due = self.vectors_due, None
        return [heard for r in self._vectors(station, state)
                for heard in (self._transmit(station, r.text, state) if r.spoken else [r])]

    def _first_vector(self, end, state: AircraftState) -> int:
        """The first leg: far out in front of the runway and near the final a 30-degree intercept heading, else to
        the base point (a downwind, or from far beside in front a long base; Milestone 10 F). Straight in only when
        its miles are enough for the height and speed (Milestone 12 B: on 2026-11-21 straight in from FL165, cleared
        14 nm out at 7700 ft, far above the glide path). Returns the magnetic heading and remembers the leg."""
        along, across = vectors.frame(end, state.lat, state.lon)
        self.vector_side, self.vector_at = vectors.side_of(across), None
        join = self._join_nm()
        base = self._base_along_nm(state)  # farther out while high: then out first, the base turn back (12 B)
        self.vector_inbound = along > base
        height = state.alt_msl_ft - self.destination.elevation_ft
        need = vectors.energy_nm(height, vectors.ias_kt(state.ground_speed_kt, state.alt_msl_ft))
        if vectors.straight_in(along, across, join) and vectors.path_nm(end, state.lat, state.lon, join) >= need:
            self.vector_leg = "base"
            true = (end.heading_true + INTERCEPT_ANGLE * self.vector_side) % 360
        else:
            self.vector_leg = "downwind"
            true = bearing_deg(state.lat, state.lon, *vectors.base_point(end, across, base))
        self.vector_heading = self._magnetic(true)
        return self.vector_heading

    def _vector_progress(self, state: AircraftState, now: float | None) -> list[Response]:
        """Every tick while vectored: the base turn at the base point, the intercept and the approach clearance
        near the centreline (or across it), and a corrected heading when the way to the base point drifts."""
        station = self.vectoring
        end = self.destination.runway_end(self.arrival_runway)
        along, across = vectors.frame(end, state.lat, state.lon)
        crossed = vectors.side_of(across) != self.vector_side and abs(across) > 0.2
        high = vectors.above_glide_path(state.alt_msl_ft - self.destination.elevation_ft, along)
        if (self._on_final(state) and not high) or (self.vector_leg == "base" and (
                abs(across) <= vectors.INTERCEPT_ACROSS_NM or crossed)):
            self.vectoring, self.vector_leg = None, None
            return self._approach_clearance(station, state, intercept=True)
        if self.vector_leg == "downwind" and self.vector_own:
            # The transition's downwind: only the base turn, later with traffic ahead (Milestone 10 E)
            if along >= self._base_along_nm(state) - vectors.BASE_TURN_LEAD_NM:
                return self._base_turn(station, state, end, across, now)
            if extended := self._downwind_extension(station, state, along):
                return extended
            if slower := self._profile_speed(state):
                self._set_pending([slower], station.key)
                return self._transmit(station, f"{self.cs}, {slower.phrase}", state)
            return self._energy_check(station, state) or self._miles_call(station, state)
        if self.vector_leg == "downwind":
            # Farther out while still high (Milestone 12 B: never cleared above the glide path) or behind traffic
            base_nm = self._base_along_nm(state)
            base = vectors.base_point(end, self.vector_side * vectors.DOWNWIND_NM, base_nm)
            # Going out on the downwind: the turn 1 nm before the base point's distance, the turn's radius takes the
            # aircraft there (Milestone 10 G: within 2 nm of the point it came at 10 nm and met the localizer 7.8 nm
            # out). Coming in from in front: at the base point, or abeam it.
            if self.vector_inbound:
                level = (along <= base_nm or
                         distance_nm(state.lat, state.lon, *base) <= vectors.BASE_WITHIN_NM)
            else:
                level = along >= base_nm - vectors.BASE_TURN_LEAD_NM
            if level:
                return self._base_turn(station, state, end, across, now)
            wanted = self._magnetic(bearing_deg(state.lat, state.lon, *base))
            off = abs((wanted - self.vector_heading + 540) % 360 - 180)
            waited = now is None or self.vector_at is None or now - self.vector_at >= vectors.CORRECT_EVERY_S
            near = distance_nm(state.lat, state.lon, *base) <= vectors.CORRECT_NEAR_NM
            if off >= vectors.CORRECT_DEG and waited and not near:
                return self._give_vector(station, state, bearing_deg(state.lat, state.lon, *base), now)
        if self.vector_leg == "downwind" and not self.vector_inbound and \
                (extended := self._downwind_extension(station, state, along)):
            return extended
        if slower := self._profile_speed(state):
            self._set_pending([slower], station.key)
            return self._transmit(station, f"{self.cs}, {slower.phrase}", state)
        return self._energy_check(station, state) or self._miles_call(station, state)

    def _base_turn(self, station: Station, state: AircraftState, end, across: float, now: float | None):
        """The base turn, or, from a downwind close beside the centreline, the intercept heading and the approach
        clearance at once: the turn towards the centreline, the way round the base leg would have gone."""
        if vectors.base_too_short(across):
            along, _ = vectors.frame(end, state.lat, state.lon)
            height = state.alt_msl_ft - self.destination.elevation_ft
            if vectors.above_glide_path(height, along - vectors.INTERCEPT_RUN_NM):
                return []  # it would join the final above the glide path: on until lower (Milestone 12 B)
            self.vectoring, self.vector_leg = None, None
            towards = "left" if vectors.side_of(across) > 0 else "right"
            return self._approach_clearance(station, state, intercept=True, turn=towards)
        self.vector_leg = "base"
        slower = self._reduce(FINAL_SPEED_KT)  # 180 on base (Milestone 12 D)
        return self._give_vector(station, state, vectors.base_heading_true(end, self.vector_side), now,
                                 [slower] if slower else [])

    def _give_vector(self, station: Station, state: AircraftState, true_heading: float, now: float | None,
                     extra: list[rb.Item] | None = None):
        """"turn left heading two six zero", read back like every heading; extra: a speed with it."""
        heading = self._magnetic(true_heading)
        if heading == self.vector_heading:
            return []
        items = [rb.heading(heading, vectors.turn_direction(state.heading_mag, heading)), *(extra or [])]
        self.vector_heading, self.vector_at = heading, now
        self._set_pending(items, station.key)
        return self._transmit(station, f"{self.cs}, " + rb.instruction_text(items), state)

    def _speed_now(self) -> int:
        """The speed the aircraft flies as ATC sees it: the last one given, else the 250 kt below FL100."""
        return self.assigned_speed or STAR_SPEED_KT

    def _reduce(self, kt: int) -> rb.Item | None:
        """"reduce speed one eight zero knots" when the aircraft flies faster and gets speeds at all."""
        if not self._speeds_given() or self._speed_now() <= kt:
            return None
        item = rb.speed(kt)
        return rb.Item(item.key, item.value, f"reduce {item.phrase}")

    def _profile_speed(self, state: AircraftState) -> rb.Item | None:
        """Below FL100 on the way to the final: "reduce speed two two zero knots" (Milestone 12 D, the user: "Unter
        FL100")."""
        return self._reduce(APPROACH_SPEED_KT) if state.alt_msl_ft < SPEED_LIMIT_FT else None

    def _four_miles_speed(self) -> list[rb.Item]:
        """With the handoff to Tower: "speed one six zero knots until four miles final" (Milestone 12 D, the user:
        "Immer"); not when the speed control behind traffic has already begun."""
        if not self._speeds_given() or self._speed_now() <= FOUR_MILES_KT or self.speed_step:
            return []
        item = rb.speed(FOUR_MILES_KT)
        return [rb.Item(item.key, item.value, f"{item.phrase} until four miles final")]

    def _speeds_given(self) -> bool:
        """Approach gives speeds (220 knots on the vectors, 180 on the intercept, the STAR's limits) only to aircraft
        that fly them: a light aircraft (wake category L: C172, PA28, DA40) flies 90 to 120 knots and is left at its
        own speed, as controllers do. An unknown type counts as an airliner."""
        return wake.category(self.plan.aircraft or "") != "L"

    def _approach_altitude(self) -> int:
        """The altitude for the vectors to the final: the approach's final approach fix altitude (EDDM ILS 26R:
        5000 ft, Milestone 10 D), else 3000 ft above the airport, rounded up to 100 ft."""
        elevation = int(self.destination.elevation_ft)
        arrival = self._expected_arrival()
        faf = arrival.approach.faf if arrival and arrival.approach else None
        faf_ft = (faf.floor_ft or faf.alt_ft) if faf else None
        if faf_ft and elevation + 1000 <= faf_ft <= elevation + 6000:
            return faf_ft
        return -(-(elevation + 3000) // 100) * 100

    def _approach_clearance(self, station: Station, state: AircraftState, intercept: bool = False,
                            turn: str | None = None) -> list[Response]:
        """Cleared for the approach: after vectors with a turn onto the localizer (30 degrees to the course, from the
        side the aircraft is on) and the final speed; straight in when already on final. `turn` fixes the direction
        of the turn (from the downwind more than 150 degrees, the short way round would turn away from the final)."""
        self.phase, self.approach_cleared = "approach", True
        end, course, _, offset = self._final_geometry(state)
        approach_type = "ILS" if end.ils else "RNAV"
        cleared = rb.Item("runway", end.name, f"cleared {approach_type} approach runway {spoken.runway(end.name)}")
        sequence = f"{seq}, " if (seq := self._sequence(state)) else ""  # "number two, traffic to follow …"
        speed = [rb.speed(FINAL_SPEED_KT)] if self._speeds_given() and self._speed_now() > FINAL_SPEED_KT else []
        if intercept and abs(offset) <= ON_COURSE_DEG:  # already on the localizer: no turn needed
            items = [cleared, *speed]
            self._set_pending(items, station.key)
            return self._transmit(station, f"{self.cs}, {sequence}" + rb.instruction_text(items), state)
        if intercept:
            target = self._magnetic(course + (INTERCEPT_ANGLE if offset > 0 else -INTERCEPT_ANGLE))
            if target == self.vector_heading and abs((target - state.heading_mag + 540) % 360 - 180) <= 10:
                # Already on the intercept heading (a straight-in): no turn, only the clearance (Milestone 10 F)
                items = [cleared, *speed]
                text = (f"{self.cs}, {sequence}maintain {spoken.altitude(self._approach_altitude())} until "
                        f"established, " + ", ".join(i.phrase for i in items))
                self._set_pending(items, station.key)
                return self._transmit(station, text, state)
            turn = turn or vectors.turn_direction(state.heading_mag, target)
            items = [rb.heading(target, turn), cleared, *speed]
            text = (f"{self.cs}, {sequence}{items[0].phrase}, maintain {spoken.altitude(self._approach_altitude())} "
                    f"until established, " + ", ".join(i.phrase for i in items[1:]))
            self._set_pending(items, station.key)
            return self._transmit(station, text, state)
        return self._direct_approach_clearance(station, state, sequence)

    def _ahead_on_final(self, state: AircraftState) -> list[tuple[float, Traffic]]:
        """(distance to the threshold, aircraft) on final for our landing runway end and closer to it than we are:
        the one just ahead of us first."""
        end = self.destination.runway_end(self.arrival_runway)
        ours = distance_nm(end.lat, end.lon, state.lat, state.lon)
        ahead = [(s.distance_nm, self.picture.aircraft[i]) for i, s in self.picture.states.items()
                 if s.kind == "final" and s.airport == self.destination.ident and s.runway == self.arrival_runway
                 and s.distance_nm < ours]
        return sorted(ahead, key=lambda a: -a[0])

    def _ahead_in_sequence(self, state: AircraftState) -> list[tuple[float, Traffic, str]]:
        """(track miles to the threshold, aircraft, "final" | "base" | "downwind") of the arrivals ahead of us, the
        one just ahead first (B6). On final: its distance. In the pattern (low and close, not a departure climbing
        out): the way to join the final where it is level with it, plus the final from there."""
        end = self.destination.runway_end(self.arrival_runway)
        ours = distance_nm(end.lat, end.lon, state.lat, state.lon)
        ahead = [(nm, t, "final") for nm, t in self._ahead_on_final(state)]
        outbound = (end.heading_true + 180) % 360
        for i, s in self.picture.states.items():
            t = self.picture.aircraft[i]
            if s.kind != "airborne" or s.airport != self.destination.ident or t.atc_id in self.picture.departed:
                continue
            dist = distance_nm(end.lat, end.lon, t.lat, t.lon)
            if dist > PATTERN_NM or t.alt_ft - self.destination.elevation_ft > PATTERN_AGL_FT:
                continue
            off = math.radians(bearing_deg(end.lat, end.lon, t.lat, t.lon) - outbound)
            along, across = max(3.0, dist * math.cos(off)), abs(dist * math.sin(off))
            if self._for_a_parallel(end, t, across):
                continue  # flying the pattern for the other runway (B2: EDDM 26R's arrivals made us "number six")
            track = math.hypot(along - dist * math.cos(off), across) + along
            if track < ours:
                turn = abs((t.heading_true - end.heading_true + 540) % 360 - 180)
                where = "final" if turn <= 45 else "downwind" if turn >= 135 else "base"
                ahead.append((track, t, where))
        return sorted(ahead, key=lambda a: -a[0])

    def _for_a_parallel(self, end, t: Traffic, across_nm: float) -> bool:
        """Nearer to the extended centreline of another runway end pointing the same way (an independent parallel,
        not a close one under CLOSE_PARALLEL_M) than to ours: it will land there."""
        for rwy in self.destination.runways:
            for other in rwy.ends:
                if other.name == end.name or abs((other.heading_true - end.heading_true + 540) % 360 - 180) > 30:
                    continue
                apart = _line_distance_nm(end, other.lat, other.lon) * M_PER_NM
                if apart < CLOSE_PARALLEL_M:
                    continue
                if _line_distance_nm(other, t.lat, t.lon) < across_nm:
                    return True
        return False

    def _sequence(self, state: AircraftState) -> str | None:
        """"number two, traffic to follow Lufthansa Airbus on four mile final" (L6), or None with nobody ahead.
        Remembers whom we follow, for speed control and the wake turbulence caution on landing."""
        ahead = self._ahead_in_sequence(state)
        if not ahead:
            return None
        nm, t, where = ahead[0]
        if self.following is None or self.following.object_id != t.object_id:
            self.following, self.speed_step = t, 0
        name = traffic_name(t.callsign, t.airline, t.model).removeprefix("the ")
        number = spoken.digits(len(ahead) + 1)
        position = f"{spoken.digits(max(1, round(nm)))} mile final" if where == "final" else where
        if name == "traffic":  # no airline or type known: not "traffic to follow traffic on downwind" (B3)
            return f"number {number}, traffic to follow on {position}"
        return f"number {number}, traffic to follow {name} on {position}"

    def _speed_control(self, state: AircraftState) -> list[Response]:
        """Catching up with the aircraft ahead on final, closer than the spacing (3 NM, more behind a heavier one):
        first "reduce speed one six zero knots", then "reduce to final approach speed". Not inside 4 NM."""
        end = self.destination.runway_end(self.arrival_runway)
        ours = distance_nm(end.lat, end.lon, state.lat, state.lon)
        ahead = self._ahead_on_final(state)
        if ours <= SPEED_CONTROL_UNTIL_NM or not ahead or state.on_ground:
            return []
        nm, t = ahead[0]
        if self.following is None or self.following.object_id != t.object_id:
            self.following, self.speed_step = t, 0
        need = wake.approach_spacing_nm(wake.category(t.model, t.title), wake.category(self.plan.aircraft or ""))
        if ours - nm >= need or state.ground_speed_kt <= t.ground_speed_kt + CLOSING_KT or self.speed_step >= 2:
            return []
        station = self.station("approach" if self.phase == "approach" else "arrival_tower")
        if station is None:
            return []
        if self.speed_step == 1 and ours - nm > self.speed_gap - GAP_SHRINK_NM:
            return []  # told to slow down: give it time, again only if the gap keeps shrinking
        self.speed_step += 1
        self.speed_gap = ours - nm
        if self.speed_step == 1 and state.ground_speed_kt > SPACING_SPEED_KT + CLOSING_KT:
            item = rb.speed(SPACING_SPEED_KT)
            self._set_pending([item], station.key)
            return self._transmit(station, f"{self.cs}, reduce {item.phrase}, traffic ahead", state)
        self.speed_step = 2
        return self._transmit(station, f"{self.cs}, reduce to final approach speed, traffic ahead", state)

    def _direct_approach_clearance(self, station: Station, state: AircraftState,
                                   sequence: str = "") -> list[Response]:
        self.phase, self.approach_cleared = "approach", True
        end = self.destination.runway_end(self.arrival_runway)
        approach_type = "ILS" if end.ils else "RNAV"
        # "climb" after a go-around without Approach: the Tower clears it again from below
        items = [rb.altitude(self._approach_altitude(), self._verb(self._approach_altitude(), state))]
        if self.destination_metar and self.destination_metar.qnh_hpa:
            items.append(rb.qnh(self.destination_metar.qnh_hpa))  # below the transition level: altitudes on QNH
        items.append(rb.Item("runway", end.name,
                             f"cleared {approach_type} approach runway {spoken.runway(end.name)}"))
        text = (f"{self.cs}, {station.name}, {sequence}proceed direct to {spoken.digits(FINAL_FIX_NM)} miles final "
                f"runway {spoken.runway(end.name)}, " + rb.instruction_text(items))
        self._set_pending(items, station.key)
        return [self._say(station, text)]


def _line_distance_nm(end, lat: float, lon: float) -> float:
    """How far (lat, lon) is beside the infinite centreline through a runway end, in nm."""
    dist = distance_nm(end.lat, end.lon, lat, lon)
    off = math.radians(bearing_deg(end.lat, end.lon, lat, lon) - end.heading_true)
    return abs(dist * math.sin(off))
