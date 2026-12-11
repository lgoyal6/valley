"""Valley's domain API over one Relate store.

Relate is one writer per store, and a Python connection is bound to the thread
that opened it. StoreActor owns the connection on a dedicated thread and runs
every statement there, so the MCP server, the RIS Live ingester and the CLI can
all share one writable store from asyncio or plain threads.
"""

from __future__ import annotations

import asyncio
import concurrent.futures as cf
import datetime as dt
import queue
import threading
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

from valley import queries as Q
from valley.analysis.replay import Relations, find_leak, stopped_prefixes
from valley.aspa import USPAS, Direction, compress, verify
from valley.store import Store

T = TypeVar("T")
LEAK_2019 = "2019-06-24-verizon-dqe"


class StoreActor:
    def __init__(self, path: str | Path, read_only: bool = False) -> None:
        self._jobs: queue.Queue[tuple[Callable[[Store], Any], cf.Future] | None] = queue.Queue()
        self._ready = threading.Event()
        self._err: BaseException | None = None
        self._t = threading.Thread(target=self._run, args=(path, read_only), daemon=True)
        self._t.start()
        self._ready.wait()
        if self._err:
            raise self._err

    def _run(self, path: str | Path, read_only: bool) -> None:
        try:
            store = Store(path, read_only=read_only)
        except BaseException as e:  # surfaced to the constructor
            self._err = e
            self._ready.set()
            return
        self._ready.set()
        while (job := self._jobs.get()) is not None:
            fn, fut = job
            if fut.set_running_or_notify_cancel():
                try:
                    fut.set_result(fn(store))
                except BaseException as e:
                    fut.set_exception(e)
        store.close()

    def submit(self, fn: Callable[[Store], T]) -> cf.Future[T]:
        fut: cf.Future[T] = cf.Future()
        self._jobs.put((fn, fut))
        return fut

    def call(self, fn: Callable[[Store], T]) -> T:
        return self.submit(fn).result()

    async def acall(self, fn: Callable[[Store], T]) -> T:
        return await asyncio.wrap_future(self.submit(fn))

    def q(self, cypher: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        return self.call(lambda s: s.q(cypher, params))

    def close(self) -> None:
        self._jobs.put(None)
        self._t.join(timeout=30)


class Valley:
    """Domain operations. Sync methods; the MCP layer runs them off the event loop."""

    def __init__(self, actor: StoreActor, snap: int = Q.CURRENT) -> None:
        self.actor = actor
        self.snap = snap
        self.uspas, self.rel = self._load_models()

    def _load_models(self) -> tuple[USPAS, Relations]:
        def load(s: Store):
            aspa = s.q(
                "MATCH (c:AS) WHERE c.aspa OPTIONAL MATCH (c)-[:ATTESTS]->(p:AS) "
                "RETURN c.asn AS c, collect(p.asn) AS ps"
            )
            p2c = s.q(
                "MATCH (c:AS)-[r:CUSTOMER_OF]->(p:AS) WHERE $s IN r.snaps "
                "RETURN c.asn AS c, p.asn AS p",
                {"s": self.snap},
            )
            p2p = s.q(
                "MATCH (a:AS)-[r:PEERS_WITH]->(b:AS) WHERE $s IN r.snaps "
                "RETURN a.asn AS a, b.asn AS b",
                {"s": self.snap},
            )
            return aspa, p2c, p2p

        aspa, p2c, p2p = self.actor.call(load)
        u = USPAS({r["c"]: r["ps"] for r in aspa})
        rel = Relations(((r["c"], r["p"]) for r in p2c), ((r["a"], r["b"]) for r in p2p))
        return u, rel

    # ---- questions -------------------------------------------------------------------------

    def lookup(self, text: str) -> list[dict]:
        t = text.strip().upper().removeprefix("AS")
        asn = int(t) if t.isdigit() else -1
        return self.actor.q(Q.LOOKUP, {"asn": asn, "text": text.strip()})

    def who_is_stuck(self, asn: int, snap: int | None = None, limit: int = 25) -> dict:
        p = {"asn": asn, "snap": snap or self.snap}
        rows = self.actor.q(Q.WHO_IS_STUCK, p)
        by_cc = self.actor.q(Q.STUCK_BY_COUNTRY, p)
        me = self.actor.q("MATCH (a:AS {asn: $asn}) RETURN a {.*} AS a", {"asn": asn})
        return {
            "carrier": me[0]["a"] if me else {"asn": asn},
            "snapshot": p["snap"],
            "stranded_networks": len(rows),
            "by_country": by_cc,
            "largest": rows[:limit],
            "cypher": Q.WHO_IS_STUCK.strip(),
        }

    def compare_years(self, asn: int) -> dict:
        now = self.actor.q(Q.WHO_IS_STUCK, {"asn": asn, "snap": self.snap})
        then = self.actor.q(Q.WHO_IS_STUCK, {"asn": asn, "snap": 20190601})
        a, b = {r["asn"] for r in then}, {r["asn"] for r in now}
        return {
            "asn": asn,
            "stranded_2019": len(a),
            "stranded_now": len(b),
            "escaped_since_2019": len(a - b),
            "newly_dependent": len(b - a),
            "still_stuck_since_2019": len(a & b),
        }

    def single_points(self, min_strands: int = 50, limit: int = 25) -> list[dict]:
        return self.actor.q(Q.SINGLE_POINTS, {"min": min_strands, "limit": limit})

    def dependency_chain(self, asn: int) -> list[dict]:
        rows = self.actor.q(Q.DEPENDENCY_CHAIN, {"asn": asn, "snap": self.snap})
        return rows[0]["chain"] if rows else []

    def verify_path(self, as_path: list[int], from_relationship: str = "auto") -> dict:
        """ASPA verdict for a wire-order path, as its receiver would compute it."""
        wire = compress(as_path)
        direction = Direction.UPSTREAM
        if from_relationship == "provider":
            direction = Direction.DOWNSTREAM
        v = verify(self.uspas, wire, direction)
        leak = find_leak(list(reversed(wire)), self.rel)
        return {
            "path": wire,
            "direction": direction.value,
            "outcome": v.outcome.value,
            "accepted_under_rfc_policy": v.accepted,
            "reason": v.reason,
            "hops_origin_first": [
                {"from": a, "to": b, "aspa": auth.value} for a, b, auth in v.hops
            ],
            "valley_free_by_caida": leak is None,
            "leak": None
            if leak is None
            else {
                "leaker": leak.leaker,
                "learned_from": leak.learned_from,
                "leaked_to": leak.leaked_to,
                "kind": leak.kind,
            },
            "standard": "draft-ietf-sidrops-aspa-verification-33 sections 5.3-5.6",
        }

    def publish_impact(self, asns: list[int]) -> dict:
        """Re-run the real 2019 leak with these networks also publishing their true providers."""
        rows = self.actor.q(
            "MATCH (:Incident {id: $id})<-[:PART_OF]-(r:LeakedRoute) "
            "RETURN r.path AS path, r.prefixes AS prefixes, r.outcome_today AS outcome_today",
            {"id": LEAK_2019},
        )
        extra = {}
        for a in asns:
            provs = self.actor.q(Q.PROVIDERS_ASOF, {"asn": a, "snap": self.snap})
            extra[a] = [p["asn"] for p in provs]
        trial = self.uspas.with_published(extra)
        for r in rows:
            received = r["path"][r["path"].index(396531) :]
            r["outcome_trial"] = verify(trial, received, Direction.UPSTREAM).outcome.value
        total = len({p for r in rows for p in r["prefixes"]})
        before = len(stopped_prefixes(rows))
        after = len(stopped_prefixes(rows, "outcome_trial"))
        return {
            "incident": LEAK_2019,
            "assumed_publishers": extra,
            "leaked_prefixes": total,
            "blocked_today": before,
            "blocked_if_published": after,
            "note": "Every leaked path replayed; a prefix counts as stopped only if all its leaked paths are Invalid. Assumes the receiving network enforces ASPA.",
        }

    def incident(self, incident_id: str = LEAK_2019, limit: int = 15) -> dict:
        head = self.actor.q(Q.INCIDENT, {"id": incident_id})
        return {
            "incident": head[0] if head else None,
            "still_accepted_today": self.actor.q(
                Q.INCIDENT_STILL_ACCEPTED, {"id": incident_id, "limit": limit}
            ),
        }

    def cypher_read(self, statement: str, params: dict | None = None, limit: int = 200) -> dict:
        def run(s: Store):
            kind = s.db.classify(statement, params or {}).query_type
            if kind != "r":
                raise PermissionError(f"read-only tool: statement classified as '{kind}'")
            return s.q(statement, params)

        rows = self.actor.call(run)
        return {"rows": rows[:limit], "truncated": len(rows) > limit, "count": len(rows)}

    # ---- memory ----------------------------------------------------------------------------

    def remember(
        self,
        title: str,
        summary: str,
        affected_asns: list[int],
        findings: list[dict],
        follows: str | None = None,
        author: str = "agent",
    ) -> dict:
        """Write an incident into the graph, linked to the networks and evidence it rests on."""
        iid = f"inc-{dt.datetime.now(dt.UTC):%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:4]}"
        now = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")

        def write(s: Store):
            s.q(
                "CREATE (i:Incident {id: $id, kind: 'agent', title: $title, summary: $summary, "
                "created: $now, author: $author})",
                {"id": iid, "title": title, "summary": summary, "now": now, "author": author},
            )
            s.q(
                "MATCH (i:Incident {id: $id}) UNWIND $asns AS a MATCH (x:AS {asn: a}) "
                "CREATE (i)-[:AFFECTS]->(x)",
                {"id": iid, "asns": affected_asns},
            )
            s.q(
                "MATCH (i:Incident {id: $id}) UNWIND $f AS f "
                "CREATE (i)-[:EVIDENCE]->(:Finding {claim: f.claim, query: f.query, value: f.value})",
                {
                    "id": iid,
                    "f": [
                        {
                            "claim": str(f.get("claim", "")),
                            "query": str(f.get("query", "")),
                            "value": str(f.get("value", "")),
                        }
                        for f in findings
                    ],
                },
            )
            if follows:
                s.q(
                    "MATCH (i:Incident {id: $id}), (p:Incident {id: $p}) CREATE (i)-[:FOLLOWS]->(p)",
                    {"id": iid, "p": follows},
                )
            return s.q(
                "MATCH (i:Incident {id: $id}) OPTIONAL MATCH (i)-[:AFFECTS]->(a) "
                "RETURN i.id AS id, count(a) AS linked",
                {"id": iid},
            )[0]

        return self.actor.call(write)

    def recall(self, text: str = "", limit: int = 10) -> list[dict]:
        rows = self.actor.q(Q.INCIDENTS, {"limit": 200})
        t = text.lower()
        hits = [
            r
            for r in rows
            if not t or t in (r["title"] or "").lower() or t in (r["summary"] or "").lower()
        ]
        return hits[:limit]

    def incident_memory(self, incident_id: str) -> dict:
        return self.actor.q(
            "MATCH (i:Incident {id: $id}) "
            "OPTIONAL MATCH (i)-[:EVIDENCE]->(f:Finding) "
            "OPTIONAL MATCH (i)-[:FOLLOWS]->(p:Incident) "
            "RETURN i {.*} AS incident, collect(DISTINCT f {.*}) AS evidence, "
            "collect(DISTINCT p.id) AS follows",
            {"id": incident_id},
        )[0]
