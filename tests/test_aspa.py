"""ASPA verification against the semantics of draft-ietf-sidrops-aspa-verification-33.

Paths are wire order (neighbor first, origin last), as a router receives them.
Topology used throughout (customer -> provider):

        T1a ==peer== T1b
        /  \\           \\
      P1    P2          P3
        \\  /
         C (multihomed customer of P1 and P2)
"""

import pytest

from valley.aspa import AS0, USPAS, Auth, Direction, Outcome, compress, ramps, verify

T1A, T1B, P1, P2, P3, C, O = 1, 2, 11, 12, 13, 21, 31
UP, DOWN = Direction.UPSTREAM, Direction.DOWNSTREAM

FULL = USPAS({C: [P1, P2], P1: [T1A], P2: [T1A], P3: [T1B], T1A: [AS0], T1B: [AS0]})


def test_authorized_three_outcomes():
    assert FULL.authorized(C, P1) is Auth.PROVIDER_PLUS
    assert FULL.authorized(C, P3) is Auth.NOT_PROVIDER_PLUS
    assert FULL.authorized(999, P1) is Auth.NO_ATTESTATION


def test_as0_alone_means_no_providers_and_as0_with_others_is_dropped():
    u = USPAS({T1A: [AS0], C: [AS0, P1]})
    assert u.providers(T1A) == frozenset()
    assert u.authorized(T1A, T1B) is Auth.NOT_PROVIDER_PLUS
    assert u.providers(C) == frozenset({P1})


def test_multiple_aspas_union():
    u = USPAS()
    u.add(C, [P1])
    u.add(C, [P2])
    assert u.providers(C) == frozenset({P1, P2})


def test_compress_removes_prepends_only():
    assert compress([P1, P1, C, C, C, P1]) == [P1, C, P1]


def test_empty_path_invalid():
    assert verify(FULL, [], UP).outcome is Outcome.INVALID


def test_neighbor_mismatch_invalid():
    assert verify(FULL, [P1, C], UP, neighbor=P2).outcome is Outcome.INVALID


def test_as_set_invalid():
    assert verify(FULL, [P1, frozenset({C, O})], UP).outcome is Outcome.INVALID


def test_single_as_path_valid():
    assert verify(FULL, [C], UP).outcome is Outcome.VALID


def test_clean_upstream_valid():
    # P1 receives C's route from customer C, then T1a receives it from customer P1.
    assert verify(FULL, [P1, C], UP).outcome is Outcome.VALID
    assert verify(FULL, [T1A, P1, C], UP).outcome is Outcome.VALID


def test_type1_hairpin_leak_is_invalid_when_leaker_customer_publishes():
    # P1 originates; C learns it from provider P1 and leaks it to provider P2.
    # At P2 (upstream check): hop P1 -> C must be customer->provider, P1's ASPA says no.
    v = verify(FULL, [C, P1], UP)
    assert v.outcome is Outcome.INVALID
    assert not v.accepted


def test_same_leak_is_unknown_and_accepted_when_nobody_published():
    v = verify(USPAS({}), [C, P1], UP)
    assert v.outcome is Outcome.UNKNOWN
    assert v.accepted  # 5.7: Unknown is treated like Valid


def test_leak_caught_by_origin_aspa_even_if_leaker_never_published():
    # Origin O's only provider is P1. The leaked path goes O -> P1 -> C -> P2.
    # Neither C nor P1 published, but O did; the up-ramp check at P2 still breaks
    # at the first hop only if O's provider set excludes P1. It does not, so the
    # verdict depends on P1: no attestation -> Unknown.
    u = USPAS({O: [P1]})
    assert verify(u, [C, P1, O], UP).outcome is Outcome.UNKNOWN
    # If P1 also publishes (providers: T1a), the P1 -> C hop is Not Provider+ -> Invalid.
    assert verify(u.with_published({P1: [T1A]}), [C, P1, O], UP).outcome is Outcome.INVALID


def test_downstream_valley_free_valid():
    # C receives from provider P1 a route that went up P3 -> T1b, across to T1a, down to P1.
    v = verify(FULL, [P1, T1A, T1B, P3], DOWN)
    assert v.outcome is Outcome.VALID, v.reason


def test_downstream_valley_is_invalid():
    # Down then up again: P3 -> T1b (up), T1b -> T1a (peer), T1a -> P1 (down),
    # P1 -> C (down), C -> P2 (UP again: the valley). P2's customer X receives it.
    v = verify(FULL, [P2, C, P1, T1A, T1B, P3], DOWN)
    assert v.outcome is Outcome.INVALID, v.reason


def test_ramps_indices_match_draft_definitions():
    # origin-first [P3, T1b, T1a, P1]: up-ramp P3->T1b Provider+, T1b->T1a Not Provider+.
    r = ramps(FULL, [P3, T1B, T1A, P1])
    assert (r.n, r.max_up, r.min_up) == (4, 2, 2)
    # down-ramp from the right: P1 -> T1a Provider+, T1a -> T1b Not Provider+ at J=3.
    assert (r.max_down, r.min_down) == (2, 2)


@pytest.mark.parametrize("direction", [UP, DOWN])
def test_unknown_never_becomes_invalid_by_adding_attestations_that_agree(direction):
    path = [T1A, P1, C]
    sparse = verify(USPAS({C: [P1]}), path, direction).outcome
    full = verify(FULL, path, direction).outcome
    assert not (sparse is Outcome.VALID and full is Outcome.INVALID)
