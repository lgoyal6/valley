"""Replay a real route-leak window from RIPE RIS MRT archives.

1. Read every announcement in the window (pybgpkit-parser, Rust MRT decoder).
2. Classify each hop with the CAIDA relationships of that month (Gao valley-free model):
   a route may go up (customer->provider) any number of times, cross at most one
   peer link, then only go down. A path that goes up or across again after
   going across or down has a valley; the AS at the bottom of the valley leaked it.
3. For every leaked route, ask today's ASPA set what the first network to
   receive the leak would conclude if it enforced draft-ietf-sidrops-aspa-verification.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from valley.aspa import USPAS, Direction, Outcome, compress, verify

UP, FLAT, DOWN, UNKNOWN = "up", "flat", "down", "?"


class Relations:
    """Hop classifier over one CAIDA snapshot."""

    def __init__(self, p2c: Iterable[tuple[int, int]], p2p: Iterable[tuple[int, int]]) -> None:
        self.up = set(p2c)  # (customer, provider)
        self.peer = {tuple(sorted(e)) for e in p2p}

    def hop(self, u: int, v: int) -> str:
        """Relationship of the export u -> v (u sends the route to v)."""
        if (u, v) in self.up:
            return UP
        if (v, u) in self.up:
            return DOWN
        if (min(u, v), max(u, v)) in self.peer:
            return FLAT
        return UNKNOWN


@dataclass(frozen=True, slots=True)
class Leak:
    leaker: int
    learned_from: int  # the AS the leaker learned the route from (provider or peer)
    leaked_to: int  # the AS the leaker sent it to (provider or peer)
    kind: str  # e.g. "provider->provider"


def find_leak(origin_first: list[int], rel: Relations) -> Leak | None:
    """First valley on the path, or None if the path is valley-free (unknown hops are skipped)."""
    descended = False
    for i in range(1, len(origin_first) - 1):
        before = rel.hop(origin_first[i - 1], origin_first[i])
        after = rel.hop(origin_first[i], origin_first[i + 1])
        if before in (FLAT, DOWN):
            descended = True
        if descended and before in (FLAT, DOWN) and after in (UP, FLAT):
            src = {DOWN: "provider", FLAT: "peer"}[before]
            dst = {UP: "provider", FLAT: "peer"}[after]
            return Leak(origin_first[i], origin_first[i - 1], origin_first[i + 1], f"{src}->{dst}")
    return None


@dataclass(slots=True)
class LeakedRoute:
    wire_path: tuple[int, ...]  # as seen by the collector's peer, neighbor first
    leak: Leak
    prefixes: set[str] = field(default_factory=set)
    collectors: set[str] = field(default_factory=set)
    first_ts: float = float("inf")


def iter_announcements(files: Iterable[Path]) -> Iterator[tuple[str, str, list[int], float]]:
    import pybgpkit_parser as bgp

    for f in sorted(files):
        collector = f.name.split(".")[0]
        for e in bgp.Parser(url=str(f)):
            if e.elem_type != "A" or not e.as_path or "{" in e.as_path:
                continue
            yield collector, e.prefix, [int(x) for x in e.as_path.split()], e.timestamp


def replay(files: Iterable[Path], rel: Relations) -> tuple[dict[tuple, LeakedRoute], int]:
    routes: dict[tuple, LeakedRoute] = {}
    n = 0
    for collector, prefix, wire, ts in iter_announcements(files):
        n += 1
        wire_c = tuple(compress(wire))
        lr = routes.get(wire_c)
        if lr is None:
            leak = find_leak(list(reversed(wire_c)), rel)
            if leak is None:
                routes[wire_c] = None  # type: ignore[assignment]  # memo: clean path
                continue
            lr = routes[wire_c] = LeakedRoute(wire_c, leak)
        elif lr is None:
            continue
        lr.prefixes.add(prefix)
        lr.collectors.add(collector)
        lr.first_ts = min(lr.first_ts, ts)
    return {k: v for k, v in routes.items() if v is not None}, n


def judge(route: LeakedRoute, uspas: USPAS, rel: Relations) -> tuple[Outcome, str, int]:
    """Verdict at the first receiver of the leak (leaked_to), on the path it received."""
    wire = list(route.wire_path)
    i = wire.index(route.leak.leaker)
    received = wire[i:]  # neighbor (the leaker) first, origin last
    receiver_rel = rel.hop(route.leak.leaker, route.leak.leaked_to)
    direction = Direction.DOWNSTREAM if receiver_rel == DOWN else Direction.UPSTREAM
    v = verify(uspas, received, direction)
    return v.outcome, v.reason, route.leak.leaked_to


def summarize(
    routes: dict[tuple, LeakedRoute],
    uspas: USPAS,
    rel: Relations,
    focus: int,
    true_providers: dict[int, set[int]],
) -> dict:
    """Outcomes for one leaker's routes, plus who could have caught the rest by publishing."""
    by_leaker: Counter[int] = Counter()
    for r in routes.values():
        by_leaker[r.leak.leaker] += len(r.prefixes)
    focus_routes = [r for r in routes.values() if r.leak.leaker == focus]
    outcomes: Counter[str] = Counter()
    prefixes_by_outcome: dict[str, set[str]] = defaultdict(set)
    flips: dict[int, set[str]] = defaultdict(set)  # publisher -> leaked prefixes it would stop
    examples = []
    for r in focus_routes:
        out, why, _ = judge(r, uspas, rel)
        outcomes[out.value] += 1
        prefixes_by_outcome[out.value] |= r.prefixes
        if out is not Outcome.INVALID:
            received = list(r.wire_path)[list(r.wire_path).index(focus) :]
            for asn in set(received):
                if asn in uspas:
                    continue
                trial = uspas.with_published({asn: true_providers.get(asn, set())})
                if judge(r, trial, rel)[0] is Outcome.INVALID:
                    flips[asn] |= r.prefixes
        if len(examples) < 12:
            examples.append(
                {
                    "path": list(r.wire_path),
                    "outcome": out.value,
                    "why": why,
                    "prefixes": len(r.prefixes),
                }
            )
    return {
        "leakers_top": by_leaker.most_common(15),
        "focus": focus,
        "focus_unique_paths": len(focus_routes),
        "focus_prefixes": len(set().union(*(r.prefixes for r in focus_routes)))
        if focus_routes
        else 0,
        "outcome_paths": dict(outcomes),
        "outcome_prefixes": {k: len(v) for k, v in prefixes_by_outcome.items()},
        "examples": examples,
        "would_stop_if_published": sorted(
            ((asn, len(p - prefixes_by_outcome["Invalid"])) for asn, p in flips.items()),
            key=lambda x: -x[1],
        )[:15],
    }


def dump(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, default=list))


def stopped_prefixes(routes: Iterable[dict], outcome_key: str = "outcome_today") -> set[str]:
    """A leaked prefix is stopped only if every leaked path that carried it is Invalid."""
    seen: set[str] = set()
    leaked_through: set[str] = set()
    for r in routes:
        seen.update(r["prefixes"])
        if r[outcome_key] != Outcome.INVALID.value:
            leaked_through.update(r["prefixes"])
    return seen - leaked_through
