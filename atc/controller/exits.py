"""The exits of a landing runway (Milestone 13 C): where each one leaves the centreline, to which side, how sharp the
turn is and what it is called; and which one Tower names, "vacate left via Bravo six".

The scenery has no segments along the runway: an exit is a hold-short point whose taxiway leads inside the hold lines
to the centreline. Distances are in metres from the landing threshold, down the runway."""
from __future__ import annotations

import heapq
import math
from dataclasses import dataclass
from typing import Callable, Sequence

from atc.airport.geo import distance
from atc.airport.model import Airport, RunwayEnd
from atc.airport.taxi import HOLD_SHORT_MAX_FROM_CENTERLINE_M, TaxiGraph

ON_CENTRELINE_M = 8  # an exit's taxiway ends this close to the centreline, or crosses it
WAY_MAX_M = 700  # the longest way from the centreline to the hold line (a rapid exit: about 350 m)
BACKWARDS_DEG = 120  # a sharper turn is an exit for the other landing direction
RAPID_DEG = 50  # up to this angle a rapid exit, taken at 40 kt (the user, 2026-11-21: off 26L at 38 kt)
EXIT_KT = ((RAPID_DEG, 40), (75, 25), (BACKWARDS_DEG, 15))  # (angle up to, speed into the turn)
BRAKING_M_S2, REACTION_S = 1.5, 4  # normal braking, and the time to hear the exit first
LONGER_ROLL_M = 1000  # roll at most this much farther for an exit from which the way to the stand crosses less
KT_TO_M_S = 0.5144


@dataclass(frozen=True)
class RunwayExit:
    name: str  # "" when the scenery has none
    side: str  # "left" or "right", as seen while landing
    turnoff_m: float  # where it leaves the centreline
    angle: float  # the turn, in degrees
    hold: int  # its hold-short node
    way: tuple[int, ...]  # the nodes from the centreline to the hold line, that one included

    @property
    def speed_kt(self) -> int:
        return next(kt for limit, kt in EXIT_KT if self.angle <= limit)


def frame(graph: TaxiGraph, airport: Airport, end: RunwayEnd, xy: tuple[float, float]) -> tuple[float, float]:
    """(metres down the runway from the landing threshold, metres left of the centreline)."""
    rwy = next(r for r in airport.runways if end.name in (r.ends[0].name, r.ends[1].name))
    other = rwy.ends[1] if rwy.ends[0].name == end.name else rwy.ends[0]
    a, b = graph.proj.xy(end.lat, end.lon), graph.proj.xy(other.lat, other.lon)
    length = distance(a, b)
    ux, uy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
    dx, dy = xy[0] - a[0], xy[1] - a[1]
    return dx * ux + dy * uy, ux * dy - uy * dx


def runway_exits(graph: TaxiGraph, airport: Airport, end: RunwayEnd) -> list[RunwayExit]:
    """The exits for landing on that end, the first one first; none that turns backwards, crosses another runway or
    leads into another runway's strip."""
    rwy = next(r for r in airport.runways if end.name in (r.ends[0].name, r.ends[1].name))
    own = rwy.ends[0].name
    others = [r.ends[0].name for r in airport.runways if r.ends[0].name != own]
    exits = []
    for hold in graph.hold_short:
        if graph.strip_distance(own, hold) > HOLD_SHORT_MAX_FROM_CENTERLINE_M:
            continue
        if any(graph.strip_distance(o, hold) < graph.strip_limit(o, hold) for o in others):
            continue
        along, across = frame(graph, airport, end, graph.nodes[hold])
        best = None
        for turnoff, way, crosses in _ways_in(graph, airport, end, own, hold):
            angle = math.degrees(math.atan2(abs(across), along - turnoff))
            if angle <= BACKWARDS_DEG and not any(o in crosses for o in others) and (
                    best is None or angle < best.angle) and not _through_another(graph, own, others, way):
                best = RunwayExit(_name(graph, hold, way), "left" if across > 0 else "right", turnoff, angle, hold,
                                  tuple(reversed(way)))
        if best is not None:
            exits.append(best)
    return sorted(exits, key=lambda e: e.turnoff_m)


def _through_another(graph: TaxiGraph, own: str, others: list[str], way: Sequence[int]) -> bool:
    """The way off comes closer to another runway than to its own, inside the other's hold lines: EDDH, the emulator,
    2026-12-19: landed on 15, A6 beside the crossing with 05/23 led over that runway's strip: stop immediately."""
    for a, b in zip(way, way[1:]):
        (x1, y1), (x2, y2) = graph.nodes[a], graph.nodes[b]
        steps = max(1, int(distance((x1, y1), (x2, y2)) // 10))
        for k in range(steps + 1):
            at = (x1 + (x2 - x1) * k / steps, y1 + (y2 - y1) * k / steps)
            mine = graph.strip_distance(own, at)
            if any(graph.strip_distance(o, at) < min(mine, graph.strip_limit(o, at)) for o in others):
                return True
    return False


def _ways_in(graph: TaxiGraph, airport: Airport, end: RunwayEnd, own: str, hold: int):
    """Every way from a hold line inside the strip to the centreline: (where it meets it, its nodes from the hold
    line on, the runways it crosses)."""
    queue, done = [(0.0, hold, (hold,), frozenset())], set()
    while queue:
        length, n, way, crosses = heapq.heappop(queue)
        if n in done:
            continue
        done.add(n)
        along, across = frame(graph, airport, end, graph.nodes[n])
        if abs(across) <= ON_CENTRELINE_M:
            yield along, way, crosses
            continue
        for e in graph.adjacent[n]:
            if e.b in done or length + e.length_m > WAY_MAX_M:
                continue
            next_along, next_across = frame(graph, airport, end, graph.nodes[e.b])
            over = crosses | set(e.crosses)
            if own in e.crosses and across * next_across < 0 and abs(next_across) > ON_CENTRELINE_M:
                share = across / (across - next_across)
                yield along + (next_along - along) * share, way, over  # a taxiway straight across the runway
            elif e.b in graph.in_strip[own]:
                heapq.heappush(queue, (length + e.length_m, e.b, way + (e.b,), over))


def _name(graph: TaxiGraph, hold: int, way: Sequence[int]) -> str:
    """The one name on the way off the runway, else the one at its hold line; "" when there is none or several."""
    inside = [e.name for a, b in zip(way, way[1:]) for e in graph.adjacent[a] if e.b == b and e.name]
    if inside:
        return inside[0]
    names = {e.name for e in graph.adjacent[hold] if e.name}
    return names.pop() if len(names) == 1 else ""


def braking_m(gs_kt: float, to_kt: float) -> float:
    """How far an aircraft rolls until it is down to that speed, braking normally after it has heard the exit."""
    v, w = gs_kt * KT_TO_M_S, to_kt * KT_TO_M_S
    return v * REACTION_S + max(0.0, v * v - w * w) / (2 * BRAKING_M_S2)


def next_exit(exits: Sequence[RunwayExit], along_m: float, gs_kt: float,
              crossings: Callable[[RunwayExit], int] = lambda e: 0) -> RunwayExit | None:
    """The first exit that can still be made; a later one (up to LONGER_ROLL_M) only when the way to the stand then
    crosses fewer runways. None when the ones within reach have no name."""
    ahead = [e for e in exits if e.turnoff_m - along_m >= braking_m(gs_kt, e.speed_kt)]
    near = [e for e in ahead if e.name and e.turnoff_m <= ahead[0].turnoff_m + LONGER_ROLL_M]
    return min(near, key=lambda e: (crossings(e), e.turnoff_m), default=None)
