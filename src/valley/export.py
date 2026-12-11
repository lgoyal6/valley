"""Export the store for the browser: everything the tab needs to rebuild the same graph
inside relate-wasm, as compact files a static host can serve with gzip.

  nodes.json      [[asn, name, org, cc, flags, radius, radius2019], ...]
                  flags: 1 clique, 2 publishes ASPA, 4 ASPA says "no providers"
  edges.bin       little-endian Int32 sections, each [count, a0, b0, a1, b1, ...]:
                  p2c (customer, provider) now, dep now, dep 2019, attests, p2p now
  leak2019.json   {routes: [[path, prefix_ids, outcome]], prefixes: n, meta}
  meta.json       counts, snapshot ids, build time
"""

from __future__ import annotations

import json
import struct
import time
from pathlib import Path

from valley.queries import CURRENT
from valley.store import Store

SECTIONS = ("p2c", "dep", "dep2019", "attests", "p2p")


def export_web(store_path: Path, out: Path) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    s = Store(store_path, read_only=True)
    nodes = s.q(
        "MATCH (a:AS) RETURN a.asn AS asn, a.name AS name, a.org AS org, a.cc AS cc, "
        "a.clique AS clique, a.aspa AS aspa, a.aspa_none AS none, "
        "a.blast_radius AS r, a.blast_radius_2019 AS r19 ORDER BY asn"
    )
    rows = [
        [
            n["asn"],
            n["name"] or "",
            n["org"] or "",
            n["cc"] or "",
            (1 if n["clique"] else 0) | (2 if n["aspa"] else 0) | (4 if n["none"] else 0),
            n["r"] or 0,
            n["r19"] or 0,
        ]
        for n in nodes
    ]
    (out / "nodes.json").write_text(json.dumps(rows, separators=(",", ":")))

    queries = {
        "p2c": (
            "MATCH (c:AS)-[r:CUSTOMER_OF]->(p:AS) WHERE $s IN r.snaps "
            "RETURN c.asn AS a, p.asn AS b",
            {"s": CURRENT},
        ),
        "dep": (
            "MATCH (x:AS)-[:DEPENDS_ON {snap: $s}]->(d:AS) RETURN x.asn AS a, d.asn AS b",
            {"s": CURRENT},
        ),
        "dep2019": (
            "MATCH (x:AS)-[:DEPENDS_ON {snap: 20190601}]->(d:AS) RETURN x.asn AS a, d.asn AS b",
            {},
        ),
        "attests": ("MATCH (c:AS)-[:ATTESTS]->(p:AS) RETURN c.asn AS a, p.asn AS b", {}),
        "p2p": (
            "MATCH (a:AS)-[r:PEERS_WITH]->(b:AS) WHERE $s IN r.snaps RETURN a.asn AS a, b.asn AS b",
            {"s": CURRENT},
        ),
    }
    counts = {}
    with (out / "edges.bin").open("wb") as f:
        for name in SECTIONS:
            cy, p = queries[name]
            pairs = s.q(cy, p)
            counts[name] = len(pairs)
            flat = [x for r in pairs for x in (r["a"], r["b"])]
            f.write(struct.pack("<i", len(pairs)))
            f.write(struct.pack(f"<{len(flat)}i", *flat))

    leak = s.q(
        "MATCH (r:LeakedRoute) RETURN r.path AS path, r.prefixes AS prefixes, "
        "r.outcome_today AS outcome"
    )
    ids: dict[str, int] = {}
    routes = [
        [r["path"], [ids.setdefault(p, len(ids)) for p in r["prefixes"]], r["outcome"]]
        for r in leak
    ]
    inc = s.one("MATCH (i:Incident {id: '2019-06-24-verizon-dqe'}) RETURN i {.*} AS i")
    (out / "leak2019.json").write_text(
        json.dumps(
            {"routes": routes, "prefixes": len(ids), "incident": inc["i"] if inc else None},
            separators=(",", ":"),
        )
    )
    from valley import queries as Q

    named = {k: v.strip() for k, v in vars(Q).items() if k.isupper() and isinstance(v, str)}
    (out / "queries.json").write_text(json.dumps(named, indent=1))
    meta = {
        "nodes": len(rows),
        "edges": counts,
        "snapshot": CURRENT,
        "exported": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    (out / "meta.json").write_text(json.dumps(meta))
    s.close()
    return meta
