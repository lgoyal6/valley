"""Build the Valley store: three CAIDA snapshots, org names, ASPA, transit dominators,
and the replayed 2019 leak, in one Relate store.

Time model: every relationship carries `snaps`, the list of CAIDA snapshot dates
(yyyymmdd) in which it was observed. A query "as of" date D filters `D IN r.snaps`.
Dominator edges are per snapshot because they are derived from that month's graph.
"""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

from valley.analysis import dominators, replay
from valley.aspa import USPAS
from valley.fetch import ORG_SNAPSHOT, SNAPSHOTS
from valley.ingest.sources import Topology, read_as2org, read_aspas, read_caida_rel
from valley.store import SCHEMA, Store, timed

CURRENT = int(SNAPSHOTS[-1])
LEAK_SNAPSHOT = 20190601
LEAK_ID = "2019-06-24-verizon-dqe"
LEAKER = 396531


def leak_rows(raw: Path, derived: Path, uspas: USPAS, true_providers, log=print) -> dict:
    """Replay the 2019 window once and cache the per-route result (small, committed)."""
    out = derived / "leak2019.json"
    if out.exists():
        return json.loads(out.read_text())
    topo = Topology()
    topo.add_snapshot(
        LEAK_SNAPSHOT, read_caida_rel(raw / "caida" / f"{LEAK_SNAPSHOT}.as-rel2.txt.bz2")
    )
    rel = replay.Relations(topo.p2c.keys(), topo.p2p.keys())
    with timed("replay RIS MRT (3 collectors, 10:25-12:45 UTC)", log):
        routes, n = replay.replay(sorted((raw / "ris2019").glob("*.gz")), rel)
    summary = replay.summarize(routes, uspas, rel, LEAKER, true_providers)
    rows = []
    for r in routes.values():
        if r.leak.leaker != LEAKER:
            continue
        outcome, why, _ = replay.judge(r, uspas, rel)
        rows.append(
            {
                "path": list(r.wire_path),
                "origin": r.wire_path[-1],
                "prefixes": sorted(r.prefixes),
                "collectors": sorted(r.collectors),
                "outcome_today": outcome.value,
                "why": why,
            }
        )
    stopped = replay.stopped_prefixes(rows)
    summary["stopped_prefixes_strict"] = len(stopped)
    doc = {"announcements_scanned": n, "summary": summary, "routes": rows}
    derived.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, indent=1, default=list))
    return doc


def build(raw: Path, store_path: Path, derived: Path, log=print) -> None:
    topo = Topology()
    with timed("parse CAIDA snapshots", log):
        for s in SNAPSHOTS:
            topo.add_snapshot(int(s), read_caida_rel(raw / "caida" / f"{s}.as-rel2.txt.bz2"))
    orgs = read_as2org(raw / "caida" / f"{ORG_SNAPSHOT}.as-org2info.jsonl.gz")
    aspas = read_aspas(raw / "rpki" / "rpki.json")
    uspas = USPAS({a.customer: a.providers for a in aspas})
    true_providers: dict[int, set[int]] = defaultdict(set)
    for (c, p), snaps in topo.p2c.items():
        if CURRENT in snaps:
            true_providers[c].add(p)

    doms = {}
    for s in (LEAK_SNAPSHOT, CURRENT):
        path = raw / "caida" / f"{s}.as-rel2.txt.bz2"
        clique = dominators.read_clique(read_caida_rel(path))
        edges = [e for e, snaps in topo.p2c.items() if s in snaps]
        doms[s] = (dominators.compute(edges, clique), set(clique))

    leak = leak_rows(raw, derived, uspas, true_providers, log)

    db = Store(store_path)
    for stmt in SCHEMA:
        db.q(stmt)
    cur_dom, cur_clique = doms[CURRENT]
    old_dom, _ = doms[LEAK_SNAPSHOT]
    aspa_by = {a.customer: a for a in aspas}
    asns = topo.asns | set(aspa_by)
    with timed(f"write {len(asns)} AS nodes", log):
        db.batched(
            "UNWIND $b AS r CREATE (:AS {asn: r.asn, name: r.name, org: r.org, cc: r.cc, "
            "clique: r.clique, aspa: r.aspa, aspa_none: r.aspa_none, "
            "blast_radius: r.radius, blast_radius_2019: r.radius19})",
            [
                {
                    "asn": a,
                    "name": orgs[a].name if a in orgs else "",
                    "org": orgs[a].org if a in orgs else "",
                    "cc": orgs[a].country if a in orgs else "",
                    "clique": a in cur_clique,
                    "aspa": a in aspa_by,
                    "aspa_none": a in aspa_by and not aspa_by[a].providers,
                    "radius": cur_dom.radius.get(a, 0),
                    "radius19": old_dom.radius.get(a, 0),
                }
                for a in sorted(asns)
            ],
        )
    with timed(f"write {len(topo.p2c)} CUSTOMER_OF", log):
        db.batched(
            "UNWIND $b AS e MATCH (c:AS {asn: e[0]}), (p:AS {asn: e[1]}) "
            "CREATE (c)-[:CUSTOMER_OF {snaps: e[2]}]->(p)",
            [[c, p, s] for (c, p), s in topo.p2c.items()],
        )
    with timed(f"write {len(topo.p2p)} PEERS_WITH", log):
        db.batched(
            "UNWIND $b AS e MATCH (a:AS {asn: e[0]}), (b:AS {asn: e[1]}) "
            "CREATE (a)-[:PEERS_WITH {snaps: e[2]}]->(b)",
            [[a, b, s] for (a, b), s in topo.p2p.items()],
        )
    attests = [[a.customer, p] for a in aspas for p in a.providers]
    with timed(f"write {len(attests)} ATTESTS (ASPA)", log):
        db.batched(
            "UNWIND $b AS e MATCH (c:AS {asn: e[0]}) MERGE (p:AS {asn: e[1]}) "
            "CREATE (c)-[:ATTESTS]->(p)",
            attests,
        )
    for snap, (tree, _) in doms.items():
        rows = [[x, d] for x, d in tree.idom.items() if d != dominators.ROOT]
        with timed(f"write {len(rows)} DEPENDS_ON for {snap}", log):
            db.batched(
                "UNWIND $b AS e MATCH (x:AS {asn: e[0]}), (d:AS {asn: e[1]}) "
                f"CREATE (x)-[:DEPENDS_ON {{snap: {snap}}}]->(d)",
                rows,
            )
    s = leak["summary"]
    db.q(
        "CREATE (i:Incident {id: $id, kind: 'historical', title: $title, started: $started, "
        "source: 'RIPE RIS rrc00, rrc01, rrc03 MRT updates', announcements_scanned: $n, "
        "leaked_prefixes: $pfx, blocked_by_aspa_today: $blocked, author: 'valley build'}) "
        "WITH i MATCH (l:AS {asn: 396531}), (v:AS {asn: 701}), (d:AS {asn: 33154}) "
        "CREATE (i)-[:LEAKED_BY]->(l), (i)-[:LEAKED_TO]->(v), (i)-[:LEARNED_FROM]->(d)",
        {
            "id": LEAK_ID,
            "title": "Verizon accepts DQE more-specifics leaked by Allegheny Technologies",
            "started": "2019-06-24T10:30:00Z",
            "n": leak["announcements_scanned"],
            "pfx": s["focus_prefixes"],
            "blocked": s["stopped_prefixes_strict"],
        },
    )
    with timed(f"write {len(leak['routes'])} LeakedRoute", log):
        db.batched(
            "UNWIND $b AS r MATCH (i:Incident {id: '" + LEAK_ID + "'}), (o:AS {asn: r.origin}) "
            "CREATE (i)<-[:PART_OF]-(:LeakedRoute {path: r.path, prefixes: r.prefixes, "
            "n_prefixes: size(r.prefixes), collectors: r.collectors, "
            "outcome_today: r.outcome_today, why: r.why})-[:ORIGINATED_BY]->(o)",
            leak["routes"],
            size=2000,
        )
    db.close()
    log(f"store written: {store_path}")
