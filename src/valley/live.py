"""RIPE RIS Live -> the Valley store, through the single writer.

For every BGP announcement on the stream:
  * the origin AS gets `last_seen` (so "who is stuck behind Lumen" can be joined with
    "who is announcing routes right now");
  * the path is checked for a valley against the current CAIDA snapshot, and any
    candidate leak is judged with ASPA at its first receiver and written as an
    (:Observation)-[:SUSPECTS]->(:AS) node.
Writes are batched every `flush_s` seconds so the WAL sees a few statements a
second, not thousands. A capped ring keeps the newest `max_observations`.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from dataclasses import dataclass, field

import websockets

from valley.analysis.replay import DOWN, Relations, find_leak
from valley.aspa import USPAS, Direction, compress, verify
from valley.service import StoreActor
from valley.store import Store

RIS_LIVE = "wss://ris-live.ripe.net/v1/ws/?client=valley-relate-hackathon"


@dataclass
class LiveStats:
    started: float = field(default_factory=time.time)
    messages: int = 0
    announcements: int = 0
    suspected_leaks: int = 0
    invalid: int = 0
    unknown: int = 0
    valid: int = 0
    flushes: int = 0
    last_error: str = ""


class LiveIngester:
    def __init__(
        self,
        actor: StoreActor,
        uspas: USPAS,
        rel: Relations,
        host: str | None = "rrc00",
        flush_s: float = 2.0,
        max_observations: int = 5000,
    ) -> None:
        self.actor, self.uspas, self.rel = actor, uspas, rel
        self.host, self.flush_s, self.max_obs = host, flush_s, max_observations
        self.stats = LiveStats()
        self._seen: dict[int, float] = {}
        self._obs: list[dict] = []
        self._stop = asyncio.Event()

    def handle(self, msg: dict) -> None:
        """Process one RIS Live message (pure apart from the in-memory buffers)."""
        self.stats.messages += 1
        data = msg.get("data") or {}
        if msg.get("type") != "ris_message" or data.get("type") != "UPDATE":
            return
        path = data.get("path") or []
        if not path or any(isinstance(x, list) for x in path):  # AS_SET present
            return
        anns = data.get("announcements") or []
        if not anns:
            return
        self.stats.announcements += 1
        ts = float(data.get("timestamp", time.time()))
        wire = compress([int(x) for x in path])
        self._seen[wire[-1]] = ts
        leak = find_leak(list(reversed(wire)), self.rel)
        if leak is None:
            return
        self.stats.suspected_leaks += 1
        received = wire[wire.index(leak.leaker) :]
        direction = (
            Direction.DOWNSTREAM
            if self.rel.hop(leak.leaker, leak.leaked_to) == DOWN
            else Direction.UPSTREAM
        )
        v = verify(self.uspas, received, direction)
        setattr(
            self.stats, v.outcome.value.lower(), getattr(self.stats, v.outcome.value.lower()) + 1
        )
        prefixes = [p for a in anns for p in a.get("prefixes", [])][:20]
        self._obs.append(
            {
                "ts": ts,
                "path": wire,
                "prefixes": prefixes,
                "collector": data.get("host", ""),
                "leaker": leak.leaker,
                "kind": leak.kind,
                "aspa": v.outcome.value,
                "why": v.reason,
            }
        )

    def _flush(self, s: Store) -> None:
        seen = [[a, t] for a, t in self._seen.items()]
        obs, self._seen, self._obs = self._obs, {}, []
        if seen:
            s.batched("UNWIND $b AS r MATCH (a:AS {asn: r[0]}) SET a.last_seen = r[1]", seen)
        if obs:
            s.batched(
                "UNWIND $b AS o MATCH (l:AS {asn: o.leaker}) "
                "CREATE (:Observation {ts: o.ts, path: o.path, prefixes: o.prefixes, "
                "collector: o.collector, kind: o.kind, aspa: o.aspa, why: o.why})-[:SUSPECTS]->(l)",
                obs,
            )
            n = s.one("MATCH (o:Observation) RETURN count(o) AS n")["n"]
            if n > self.max_obs:
                s.q(
                    "MATCH (o:Observation) WITH o ORDER BY o.ts ASC LIMIT $k DETACH DELETE o",
                    {"k": n - self.max_obs},
                )
        st = self.stats
        s.q(
            "MERGE (l:LiveFeed {id: 'ris-live'}) SET l.started = $started, l.updated = $now, "
            "l.announcements = $ann, l.suspected_leaks = $sus, l.invalid = $inv, "
            "l.unknown = $unk, l.host = $host",
            {
                "started": st.started,
                "now": time.time(),
                "ann": st.announcements,
                "sus": st.suspected_leaks,
                "inv": st.invalid,
                "unk": st.unknown,
                "host": self.host or "all",
            },
        )
        st.flushes += 1

    async def _flusher(self) -> None:
        while not self._stop.is_set():
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), self.flush_s)
            await self.actor.acall(self._flush)

    async def run(self, seconds: float | None = None) -> LiveStats:
        flusher = asyncio.create_task(self._flusher())
        deadline = time.time() + seconds if seconds else None
        sub = {"type": "ris_subscribe", "data": {"type": "UPDATE", "socketOptions": {}}}
        if self.host:
            sub["data"]["host"] = self.host
        try:
            while not self._stop.is_set():
                try:
                    async with websockets.connect(RIS_LIVE, max_size=2**22, ping_interval=20) as ws:
                        await ws.send(json.dumps(sub))
                        async for raw in ws:
                            self.handle(json.loads(raw))
                            if deadline and time.time() > deadline:
                                self._stop.set()
                                break
                except (OSError, websockets.WebSocketException) as e:
                    self.stats.last_error = f"{type(e).__name__}: {e}"
                    await asyncio.sleep(3)  # reconnect with a pause
        finally:
            self._stop.set()
            await flusher
        return self.stats

    def stop(self) -> None:
        self._stop.set()
