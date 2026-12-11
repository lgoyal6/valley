"""The MCP server over a real MCP client session, on a tiny hand-built store.

Topology (customer -> provider), snapshot 20261201 and 20190601:
    T1(1)  T2(2)            clique, both publish AS0 ASPA
    A(11) -> T1, X(21) -> A, Z(31) -> X       X and Z are stranded behind A
    L(41) -> 701? no: L -> T1 and L -> T2     multihomed leaker
"""

import json

import pytest
from mcp.client.client import Client

from valley.mcp_server import build_server
from valley.service import LEAK_2019, StoreActor, Valley
from valley.store import SCHEMA

SNAP, OLD = 20261201, 20190601


def _seed(s):
    for stmt in SCHEMA:
        s.q(stmt)
    for asn, name, radius in [
        (1, "T1", 3),
        (2, "T2", 0),
        (11, "A", 2),
        (21, "X", 1),
        (31, "Z", 0),
        (41, "L", 0),
        (701, "UUNET", 0),
        (396531, "ATI", 0),
        (33154, "DQE", 0),
    ]:
        s.q(
            "CREATE (:AS {asn: $a, name: $n, org: $n, cc: 'US', clique: $c, aspa: $p, "
            "aspa_none: $p, blast_radius: $r, blast_radius_2019: $r})",
            {"a": asn, "n": name, "c": asn in (1, 2), "p": asn in (1, 2), "r": radius},
        )
    for c, p in [(11, 1), (21, 11), (31, 21), (41, 1), (41, 2)]:
        s.q(
            "MATCH (c:AS {asn: $c}), (p:AS {asn: $p}) CREATE (c)-[:CUSTOMER_OF {snaps: $s}]->(p)",
            {"c": c, "p": p, "s": [OLD, SNAP]},
        )
    s.q(
        "MATCH (a:AS {asn: 1}), (b:AS {asn: 2}) CREATE (a)-[:PEERS_WITH {snaps: $s}]->(b)",
        {"s": [OLD, SNAP]},
    )
    for x, d in [(11, 1), (21, 11), (31, 21)]:
        for snap in (OLD, SNAP):
            s.q(
                "MATCH (x:AS {asn: $x}), (d:AS {asn: $d}) CREATE (x)-[:DEPENDS_ON {snap: $s}]->(d)",
                {"x": x, "d": d, "s": snap},
            )
    s.q(
        "CREATE (:Incident {id: $id, kind: 'historical', title: 't', started: '2019-06-24'})",
        {"id": LEAK_2019},
    )
    # a leaked route whose origin's provider (T1) attests no providers: Invalid today
    s.q(
        "MATCH (i:Incident {id: $id}), (o:AS {asn: 11}) "
        "CREATE (i)<-[:PART_OF]-(:LeakedRoute {path: [701, 396531, 33154, 1, 11], "
        "prefixes: ['10.0.0.0/24'], n_prefixes: 1, outcome_today: 'Invalid', why: 'w'})"
        "-[:ORIGINATED_BY]->(o)",
        {"id": LEAK_2019},
    )


@pytest.fixture(scope="module")
def valley():
    actor = StoreActor(":memory:")
    actor.call(_seed)
    yield Valley(actor)
    actor.close()


def _json(result):
    assert not result.is_error, result.content
    if result.structured_content is not None:
        sc = result.structured_content
        return sc.get("result", sc) if isinstance(sc, dict) else sc
    return json.loads(result.content[0].text)


@pytest.mark.anyio
async def test_tools_listed(valley):
    async with Client(build_server(valley)) as c:
        names = {t.name for t in (await c.list_tools()).tools}
    assert {"who_is_stuck", "verify_path", "cypher", "remember_incident", "recall"} <= names


@pytest.mark.anyio
async def test_who_is_stuck_follows_dominator_chain(valley):
    async with Client(build_server(valley)) as c:
        out = _json(await c.call_tool("who_is_stuck", {"carrier_asn": 11}))
    assert out["stranded_networks"] == 2
    assert {r["asn"] for r in out["largest"]} == {21, 31}


@pytest.mark.anyio
async def test_cypher_tool_refuses_writes(valley):
    async with Client(build_server(valley)) as c:
        ok = _json(await c.call_tool("cypher", {"statement": "MATCH (a:AS) RETURN count(a) AS n"}))
        bad = await c.call_tool("cypher", {"statement": "CREATE (:Evil)"})
    assert ok["rows"][0]["n"] == 9
    assert bad.is_error


@pytest.mark.anyio
async def test_memory_round_trip(valley):
    async with Client(build_server(valley)) as c:
        saved = _json(
            await c.call_tool(
                "remember_incident",
                {
                    "title": "A outage drill",
                    "summary": "X and Z lose transit",
                    "affected_asns": [21, 31],
                    "findings": [{"claim": "2 stranded", "query": "WHO_IS_STUCK", "value": "2"}],
                },
            )
        )
        hits = _json(await c.call_tool("recall", {"text": "outage drill"}))
        full = _json(await c.call_tool("get_incident", {"incident_id": saved["id"]}))
    assert saved["linked"] == 2
    assert hits and hits[0]["id"] == saved["id"]
    assert full["evidence"][0]["claim"] == "2 stranded"


@pytest.mark.anyio
async def test_verify_path_flags_leak(valley):
    async with Client(build_server(valley)) as c:
        out = _json(await c.call_tool("verify_path", {"as_path": [2, 41, 1, 11]}))
    # 41 learned from provider 1 and sent to provider 2: a valley, and T1's AS0 ASPA
    # makes hop 1 -> 41 "Not Provider+" so the up-ramp breaks.
    assert out["leak"]["leaker"] == 41
    assert out["outcome"] == "Invalid"


@pytest.mark.anyio
async def test_publish_impact_counts_prefixes(valley):
    async with Client(build_server(valley)) as c:
        out = _json(await c.call_tool("publish_impact", {"asns": []}))
    assert out["leaked_prefixes"] == 1 and out["blocked_today"] == 1


@pytest.fixture
def anyio_backend():
    return "asyncio"
