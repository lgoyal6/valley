"""ASPA-based AS_PATH verification, implemented from draft-ietf-sidrops-aspa-verification-33.

Section references below point at that draft. This module is pure: no I/O, no graph.
It takes a provider-authorization table (the U-SPAS of every customer AS that
published an ASPA) and an AS_PATH, and returns Valid, Invalid or Unknown.

Path convention: callers pass the AS_PATH exactly as it appears on the wire,
most recently added AS first (the neighbor), origin last. The draft numbers the
compressed path the other way round, AS(1) = origin ... AS(N) = neighbor, so the
functions below reverse once and then follow the draft's indices literally.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum

AS0 = 0


class Auth(Enum):
    """Outcome of the provider authorization function, section 5.3, figure 2."""

    PROVIDER_PLUS = "Provider+"
    NOT_PROVIDER_PLUS = "Not Provider+"
    NO_ATTESTATION = "No Attestation"


class Outcome(Enum):
    VALID = "Valid"
    INVALID = "Invalid"
    UNKNOWN = "Unknown"


class Direction(Enum):
    """Which procedure applies, chosen by the relationship to the sending neighbor."""

    UPSTREAM = "upstream"  # route received from a customer or a lateral peer (5.5)
    DOWNSTREAM = "downstream"  # route received from a provider (5.6)


ASSet = frozenset[int]
PathElement = int | ASSet


class USPAS:
    """Union SPAS table: customer AS -> set of attested provider ASes (5.3).

    AS0 is removed from a set that also holds real providers (aspa-profile 5.2),
    so an AS0-only ASPA becomes an empty provider set: every hop out of that AS
    is "Not Provider+", which is exactly what "I have no providers" must mean.
    """

    __slots__ = ("_table",)

    def __init__(self, table: Mapping[int, Iterable[int]] | None = None) -> None:
        self._table: dict[int, frozenset[int]] = {}
        for cas, providers in (table or {}).items():
            self.add(cas, providers)

    def add(self, cas: int, providers: Iterable[int]) -> None:
        merged = set(self._table.get(cas, frozenset())) | set(providers)
        merged.discard(AS0)  # with others: profile 5.2; alone: "no providers" = empty set
        self._table[cas] = frozenset(merged)

    def with_published(self, extra: Mapping[int, Iterable[int]]) -> USPAS:
        """A copy where the given ASes have also published ASPAs (what-if analysis)."""
        out = USPAS()
        out._table = dict(self._table)
        for cas, providers in extra.items():
            out.add(cas, providers)
        return out

    def __contains__(self, cas: object) -> bool:
        return cas in self._table

    def __len__(self) -> int:
        return len(self._table)

    def providers(self, cas: int) -> frozenset[int] | None:
        return self._table.get(cas)

    def authorized(self, x: int, y: int) -> Auth:
        """authorized(AS x, AS y): is y an attested provider of x? (5.3, figure 2)"""
        spas = self._table.get(x)
        if spas is None:
            return Auth.NO_ATTESTATION
        return Auth.PROVIDER_PLUS if y in spas else Auth.NOT_PROVIDER_PLUS


def compress(path: Sequence[PathElement]) -> list[PathElement]:
    """COMPRESSED_AS_PATH: collapse consecutive duplicates (prepending), section 5.1."""
    out: list[PathElement] = []
    for asn in path:
        if not out or out[-1] != asn:
            out.append(asn)
    return out


@dataclass(frozen=True, slots=True)
class Ramps:
    n: int
    max_up: int
    min_up: int
    max_down: int
    min_down: int


@dataclass(frozen=True, slots=True)
class Verdict:
    outcome: Outcome
    reason: str
    ramps: Ramps | None
    hops: tuple[tuple[int, int, Auth], ...]  # (AS(i), AS(i+1), authorized) origin-first

    @property
    def accepted(self) -> bool:
        """Mitigation policy 5.7: only Invalid is ineligible for route selection."""
        return self.outcome is not Outcome.INVALID


def ramps(uspas: USPAS, origin_first: Sequence[int]) -> Ramps:
    """Bounds on up-ramp and down-ramp lengths, section 5.4, with the draft's 1-based indices."""
    a = origin_first
    n = len(a)

    def auth(i: int, j: int) -> Auth:  # authorized(AS(i), AS(j)), 1-based
        return uspas.authorized(a[i - 1], a[j - 1])

    max_up = next((i for i in range(1, n) if auth(i, i + 1) is Auth.NOT_PROVIDER_PLUS), n)
    min_up = next((i for i in range(1, n) if auth(i, i + 1) is not Auth.PROVIDER_PLUS), n)
    j_not = next((j for j in range(n, 1, -1) if auth(j, j - 1) is Auth.NOT_PROVIDER_PLUS), None)
    j_any = next((j for j in range(n, 1, -1) if auth(j, j - 1) is not Auth.PROVIDER_PLUS), None)
    max_down = n if j_not is None else n - j_not + 1
    min_down = n if j_any is None else n - j_any + 1
    return Ramps(n, max_up, min_up, max_down, min_down)


def verify(
    uspas: USPAS,
    as_path: Sequence[PathElement],
    direction: Direction,
    neighbor: int | None = None,
) -> Verdict:
    """Run the upstream (5.5) or downstream (5.6) procedure on a wire-order AS_PATH."""
    if not as_path:
        return Verdict(Outcome.INVALID, "empty AS_PATH", None, ())
    if neighbor is not None and as_path[0] != neighbor:
        return Verdict(Outcome.INVALID, "neighbor AS is not the most recently added AS", None, ())
    if any(isinstance(x, frozenset) for x in as_path):
        return Verdict(Outcome.INVALID, "AS_PATH contains an AS_SET", None, ())

    origin_first: list[int] = [int(x) for x in reversed(compress(as_path))]  # type: ignore[arg-type]
    r = ramps(uspas, origin_first)
    hops = tuple(
        (
            origin_first[i],
            origin_first[i + 1],
            uspas.authorized(origin_first[i], origin_first[i + 1]),
        )
        for i in range(len(origin_first) - 1)
    )
    if direction is Direction.UPSTREAM:
        if r.max_up < r.n:
            why = (
                f"up-ramp breaks at hop {r.max_up}: {_hop(origin_first, r.max_up)} is not attested"
            )
            return Verdict(Outcome.INVALID, why, r, hops)
        if r.min_up < r.n:
            why = f"hop {r.min_up} ({_hop(origin_first, r.min_up)}) has no ASPA to check against"
            return Verdict(Outcome.UNKNOWN, why, r, hops)
        return Verdict(Outcome.VALID, "every hop is an attested customer-to-provider hop", r, hops)

    if r.max_up + r.max_down < r.n:
        why = f"up-ramp ({r.max_up}) and down-ramp ({r.max_down}) cannot meet across N={r.n}"
        return Verdict(Outcome.INVALID, why, r, hops)
    if r.min_up + r.min_down < r.n:
        return Verdict(Outcome.UNKNOWN, "missing ASPAs leave a gap between the ramps", r, hops)
    return Verdict(Outcome.VALID, "the up-ramp and down-ramp meet", r, hops)


def _hop(origin_first: Sequence[int], i: int) -> str:
    return f"AS{origin_first[i - 1]} -> AS{origin_first[i]}"
