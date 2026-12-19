"""Center's speeds for the spacing on the descent (Milestone 13 D): catching up with an arrival ahead, closer than 10
miles, "reduce speed two eight zero knots, traffic ahead", once more to 250 when the gap keeps shrinking, and "resume
normal speed" when it is clear. A part of Controller (atc/controller/controller.py); it uses its state through self.

The simulator lists the aircraft within 40 nm, not where they fly to nor how fast they descend. So only one counts that
has come down, is on our route ahead, flies along it, and has about the height of an arrival there. In doubt nothing
is said."""
from atc.airport.geo import bearing_deg, distance_nm
from atc.controller import readback as rb
from atc.controller import vectors
from atc.controller.common import APPROACH_HANDOFF_NM, SPEED_LIMIT_FT, Response, Station
from atc.flightplan.track import track_ahead
from atc.sim.base import AircraftState
from atc.sim.traffic import Traffic

CENTER_GAP_NM = 10  # the user, 2026-12-19: "unter 10 Meilen"
CENTER_CLEAR_NM = 13  # clear again: more than this, so the two calls don't alternate
CENTER_CLOSING_KT = 15  # faster over the ground than the one ahead by more than this: catching up
CENTER_SHRINK_NM = 1  # after the first call: the gap shrank this much more, then the second
CENTER_SPEEDS = (280, 250)
FASTER_KT = 10  # a speed is only given to an aircraft that flies this much faster
GONE_TICKS = 20  # the one ahead not seen for this long (ADS-B drops out): clear
QUIET_NM = 15  # this close to the handoff to Approach nothing more: Approach gives its own speeds (12 D)
BESIDE_NM, ALONG_DEG = 4, 40  # on our route, and flying along it
LOOK_NM = 25
ABOVE_US_FT = 1000  # higher than us by more than this it is no arrival just ahead
TOO_LOW_FT = 8000  # this far below the 3:1 path straight to our destination it lands somewhere before. Not along the
# route: a STAR is longer than that, and its first fix often low (LANDU: FL100, 57 miles out along it, 40 straight)
CROSSING_SPARE_NM = 3  # with fewer miles to spare to the crossing restriction, the descent comes before the spacing
# (the descent is planned with 4 to 5 to spare: with 5 here nothing was ever said towards LANDU, the emulator)


class SpacingMixin:
    def _center_speed(self, station: Station | None, state: AircraftState) -> list[Response]:
        """One call at most per tick, only from Center, on the descent and above FL100."""
        to_airport = distance_nm(state.lat, state.lon, self.destination.lat, self.destination.lon)
        if (station is None or self.phase != "enroute" or self.pending or not self._speeds_given()
                or not self.descent_given or state.alt_msl_ft > self.descent_from_ft - 1000
                or state.alt_msl_ft < SPEED_LIMIT_FT or to_airport <= APPROACH_HANDOFF_NM + QUIET_NM):
            return []
        ahead = self._arrival_to_follow(state)
        if self.center_speeds_given and (ahead is None or ahead[0] > CENTER_CLEAR_NM):
            self.center_clear_ticks += 1
            if ahead is None and self.center_clear_ticks < GONE_TICKS:
                return []
            self.center_speeds_given, self.center_clear_ticks = 0, 0
            self.assigned_speed = None
            return self._transmit(station, f"{self.cs}, resume normal speed", state)
        self.center_clear_ticks = 0
        if ahead is None or self._crossing_is_tight(state):
            return []
        gap, t = ahead
        if gap >= CENTER_GAP_NM or state.ground_speed_kt <= t.ground_speed_kt + CENTER_CLOSING_KT:
            return []
        if self.center_speeds_given:
            if self.center_speeds_given >= len(CENTER_SPEEDS) or gap > self.center_gap_nm - CENTER_SHRINK_NM:
                return []  # told to slow down: give it time
        flown = vectors.ias_kt(state.ground_speed_kt, state.alt_msl_ft)
        slower = [(n, kt) for n, kt in enumerate(CENTER_SPEEDS, 1)
                  if n > self.center_speeds_given and flown > kt + FASTER_KT]
        if not slower:
            return []  # slow already
        self.center_speeds_given, kt = slower[0]
        self.center_gap_nm = gap
        item = rb.speed(kt)
        item = rb.Item(item.key, item.value, f"reduce {item.phrase}")
        self._set_pending([item], station.key)
        return self._transmit(station, f"{self.cs}, {item.phrase}, traffic ahead", state)

    def _arrival_to_follow(self, state: AircraftState) -> tuple[float, Traffic] | None:
        """(miles along our route, aircraft) of the next arrival ahead of us; see the limits at the top."""
        candidates = [t for t in self.picture.aircraft.values()
                      if not t.on_ground and t.alt_ft <= state.alt_msl_ft + ABOVE_US_FT and self.picture.came_down(t)
                      and distance_nm(state.lat, state.lon, t.lat, t.lon) <= LOOK_NM]
        if not candidates:
            return None
        way = [(0.0, state.lat, state.lon)]
        for nm, lat, lon in track_ahead(self.plan.waypoints, (self.destination.lat, self.destination.lon), state.lat,
                                        state.lon, self.direct_fix, every_nm=1.0):
            if nm > LOOK_NM:
                break
            way.append((nm, lat, lon))
        found = []
        for t in candidates:
            off, i = min((distance_nm(lat, lon, t.lat, t.lon), i) for i, (_, lat, lon) in enumerate(way))
            if off > BESIDE_NM or i == 0 or i == len(way) - 1:
                continue
            course = bearing_deg(*way[i][1:], *way[i + 1][1:])
            along_it = abs((t.heading_true - course + 540) % 360 - 180) <= ALONG_DEG
            straight = distance_nm(t.lat, t.lon, self.destination.lat, self.destination.lon)
            path_ft = self.destination.elevation_ft + straight / vectors.DESCENT_NM_PER_1000_FT * 1000
            if along_it and t.alt_ft >= path_ft - TOO_LOW_FT:
                found.append((way[i][0], t))
        return min(found, key=lambda f: f[0], default=None)

    def _crossing_is_tight(self, state: AircraftState) -> bool:
        """Slower means a longer descent: not when the crossing restriction is hardly met as it is."""
        if self.crossing_watch is None:
            return False
        fix, level_ft = self.crossing_watch[:2]
        need = (state.alt_msl_ft - level_ft) / 1000 * vectors.DESCENT_NM_PER_1000_FT
        return self._track_to_fix_nm(fix, state) - need < CROSSING_SPARE_NM
