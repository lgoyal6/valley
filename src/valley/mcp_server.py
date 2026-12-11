"""Valley as an MCP server: typed tools over the Relate store, plus memory write-back.

The agent's working context is the store itself: the internet's AS graph across
three snapshots, ASPA attestations, transit dominators, the replayed 2019 leak,
the live RIS feed, and every incident the agent has written down before.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field

from valley import queries as Q
from valley.live import LiveIngester
from valley.service import StoreActor, Valley

INSTRUCTIONS = """\
You are a network-operations analyst. Your working context is a Relate graph of the
internet's autonomous systems (CAIDA AS relationships for Jun 2019, Nov 2026 and Dec
2026), RPKI ASPA attestations, transit-dominator edges (DEPENDS_ON: every upstream path
of x crosses d), the replayed 2019-06-24 Verizon/DQE route leak, and a live RIPE RIS feed.

Method:
1. Before answering, call `recall` to see whether you have investigated this before.
2. Resolve names with `lookup`. Never guess an ASN.
3. Prefer the typed tools; use `cypher` (read-only) for anything they do not cover.
   Schema: (:AS {asn,name,org,cc,clique,aspa,aspa_none,blast_radius,blast_radius_2019,
   last_seen}) -[:CUSTOMER_OF {snaps}]->(:AS), -[:PEERS_WITH {snaps}]-(:AS),
   -[:ATTESTS]->(:AS) (ASPA), -[:DEPENDS_ON {snap}]->(:AS); (:Incident)<-[:PART_OF]-
   (:LeakedRoute {path,prefixes,outcome_today}); (:Observation)-[:SUSPECTS]->(:AS) (live).
4. When you reach a conclusion worth keeping, call `remember_incident` with the ASNs it
   affects and one finding per claim, each with the query that supports it.
State limits plainly: CAIDA relationships are inferred; DEPENDS_ON ignores peering, so a
stranded network loses transit, not every route; ASPA outcomes assume the receiver enforces.
"""

RO = ToolAnnotations(readOnlyHint=True, openWorldHint=False)


def build_server(valley: Valley, ingester: LiveIngester | None = None) -> MCPServer:
    mcp = MCPServer("valley", instructions=INSTRUCTIONS, version="0.1.0")

    async def run(fn: Callable[[], Any]) -> Any:
        return await asyncio.to_thread(fn)

    @mcp.tool(annotations=RO)
    async def lookup(
        query: Annotated[str, Field(description="ASN like 'AS3356' or a name like 'lumen'")],
    ) -> list[dict]:
        """Find autonomous systems by number, network name or organization."""
        return await run(lambda: valley.lookup(query))

    @mcp.tool(annotations=RO)
    async def who_is_stuck(
        carrier_asn: int,
        as_of: Literal["now", "2019"] = "now",
        limit: int = 25,
    ) -> dict:
        """Networks whose every transit path crosses this AS: if it fails, they lose transit."""
        snap = 20190601 if as_of == "2019" else Q.CURRENT
        return await run(lambda: valley.who_is_stuck(carrier_asn, snap, limit))

    @mcp.tool(annotations=RO)
    async def compare_with_2019(carrier_asn: int) -> dict:
        """How this AS's set of dependent networks changed between Jun 2019 and Dec 2026."""
        return await run(lambda: valley.compare_years(carrier_asn))

    @mcp.tool(annotations=RO)
    async def single_points_of_failure(min_strands: int = 100, limit: int = 25) -> list[dict]:
        """Every AS ranked by how many networks it alone connects to transit (blast radius)."""
        return await run(lambda: valley.single_points(min_strands, limit))

    @mcp.tool(annotations=RO)
    async def dependency_chain(asn: int) -> list[dict]:
        """The chain of single points of failure above an AS, nearest first."""
        return await run(lambda: valley.dependency_chain(asn))

    @mcp.tool(annotations=RO)
    async def verify_path(
        as_path: Annotated[list[int], Field(description="Wire order: neighbor first, origin last")],
        received_from: Literal["customer", "peer", "provider"] = "customer",
    ) -> dict:
        """ASPA verdict (draft-ietf-sidrops-aspa-verification-33) plus a CAIDA valley check."""
        rel = "provider" if received_from == "provider" else "customer"
        return await run(lambda: valley.verify_path(as_path, rel))

    @mcp.tool(annotations=RO)
    async def replay_2019_leak(limit: int = 15) -> dict:
        """The real 2019-06-24 leak replayed from RIS archives against today's ASPA set."""
        return await run(lambda: valley.incident(limit=limit))

    @mcp.tool(annotations=RO)
    async def publish_impact(asns: list[int]) -> dict:
        """Re-run the 2019 leak as if these ASes also published ASPA with their true providers."""
        return await run(lambda: valley.publish_impact(asns))

    @mcp.tool(annotations=RO)
    async def live_status(carrier_asn: int | None = None) -> dict:
        """Live RIS feed counters; with a carrier, how many of its stranded networks are announcing now."""

        def go():
            feed = valley.actor.q("MATCH (l:LiveFeed) RETURN l {.*} AS l")
            out: dict[str, Any] = {"feed": feed[0]["l"] if feed else None}
            if ingester:
                out["process"] = ingester.stats.__dict__
            out["top_suspected_leakers"] = valley.actor.q(
                "MATCH (o:Observation)-[:SUSPECTS]->(l:AS) "
                "RETURN l.asn AS asn, l.name AS name, o.aspa AS aspa, count(*) AS n "
                "ORDER BY n DESC LIMIT 8"
            )
            if carrier_asn:
                out["stranded_and_announcing"] = valley.actor.q(
                    "MATCH (:AS {asn: $a})<-[:DEPENDS_ON {snap: $s}]-+(x:AS) "
                    "RETURN count(x) AS stranded, "
                    "sum(CASE WHEN x.last_seen IS NOT NULL THEN 1 ELSE 0 END) AS seen_live",
                    {"a": carrier_asn, "s": Q.CURRENT},
                )[0]
            return out

        return await run(go)

    @mcp.tool(annotations=RO)
    async def cypher(statement: str, parameters: dict[str, Any] | None = None) -> dict:
        """Run a read-only Cypher statement. Writes are refused by Relate's planner (classify)."""
        return await run(lambda: valley.cypher_read(statement, parameters))

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False))
    async def remember_incident(
        title: str,
        summary: str,
        affected_asns: list[int],
        findings: Annotated[
            list[dict[str, str]],
            Field(description="Each {claim, query, value}: what you concluded and the evidence"),
        ],
        follows: str | None = None,
    ) -> dict:
        """Write an investigation into the graph, linked to the ASes and evidence behind it."""
        return await run(lambda: valley.remember(title, summary, affected_asns, findings, follows))

    @mcp.tool(annotations=RO)
    async def recall(text: str = "") -> list[dict]:
        """Incidents already in the graph (historical and ones you wrote), newest first."""
        return await run(lambda: valley.recall(text))

    @mcp.tool(annotations=RO)
    async def get_incident(incident_id: str) -> dict:
        """One remembered incident with its evidence and the incident it follows."""
        return await run(lambda: valley.incident_memory(incident_id))

    return mcp


async def serve(
    store: Path,
    transport: Literal["stdio", "http"] = "http",
    host: str = "127.0.0.1",
    port: int = 8765,
    live: bool = True,
    ris_host: str | None = "rrc00",
) -> None:
    actor = StoreActor(store)
    valley = Valley(actor)
    ingester = LiveIngester(actor, valley.uspas, valley.rel, host=ris_host) if live else None
    server = build_server(valley, ingester)
    task = asyncio.create_task(ingester.run()) if ingester else None
    try:
        if transport == "stdio":
            await server.run_stdio_async()
        else:
            await server.run_streamable_http_async(host=host, port=port)
    finally:
        if ingester and task:
            ingester.stop()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(task, 10)
        actor.close()
