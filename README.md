# Valley

**Is your internet one network away from going dark?**

**Live demo: https://lgoyal6.github.io/valley/** (runs entirely in your browser; the transit graph is ready in about 10 to 20 s)

Valley puts the routing graph of the whole internet into one Relate database:

- 95,739 autonomous systems
- 2019 and 2026 CAIDA relationship snapshots
- every published ASPA record
- the replayed 2019 Verizon route leak
- a live RIPE RIS feed

It answers three questions no single public tool answers together:

1. **Who is stranded?** Which networks have no transit path that avoids a given carrier, and so lose transit if that carrier fails? (On Dec 1, 2026 Cogent had a 27-minute outage across 23 countries; on Dec 2 Lumen had a 10-minute one; [ThousandEyes](https://www.networkworld.com/article/4113326/2026-network-outage-report-and-internet-health-check.html).)
2. **Would today's internet stop the 2019 leak?** The leak is replayed from 11.1M real RIS announcements and checked against every ASPA record published today, using the IETF ASPA algorithm.
3. **Who should publish next?** Toggle any network into "publishes ASPA" and recount the leak.

The same store runs three ways, and each one leans on a Relate feature:

| Mode | What runs | Relate feature it depends on |
|---|---|---|
| **In a browser tab** | `web/`: relate-wasm in a Web Worker builds the full graph (95,739 nodes, ~820k edges) from static files, then answers Cypher locally. No server. | `@relate/relate-wasm`, Cypher 25 quantified path patterns |
| **As an agent's working memory** | `valley serve`: an MCP server with 13 tools. RIS Live announcements stream into the same store, and the agent writes incidents and findings back as nodes. | Embedded `relate-db` (one writer thread), `conn.classify()` to refuse writes in the agent's `cypher` tool |
| **As one file** | `valley bundle` turns the directory store into `dist/valley.rl` (18.5 MB), openable by any Relate client. | `relate clone` |

While `valley serve` writes, a second process can follow the write-ahead log read-only:

```bash
relate --read-only=live -d data/live --json "MATCH (l:LiveFeed) RETURN l.announcements, l.invalid"
```

Run three times, four seconds apart, during the build, it read 464, then 4,317, then 6,650 announcements.

## Results (all reproducible, numbers from this repo's own runs)

| Finding | Number | How |
|---|---|---|
| Networks stranded if Lumen (AS3356) fails | **869** (924 in June 2019) | dominator tree, `DEPENDS_ON` |
| Networks stranded if Cogent (AS174) fails | **695** (781 in 2019; 632 escaped since, 546 newly dependent) | same, two snapshots in one store |
| 2019 leak: prefixes stopped by today's ASPA | **5,778 of 6,282 (92.0%)** | draft-33 verification on all 9,853 leaked paths |
| ...if DQE (AS33154) also published ASPA | **6,282 of 6,282 (100%)** | toggle in the browser, or `valley leak --publish` |
| ...if Lumen's three ASNs published ASPA | **6,282 of 6,282 (100%)** | same |
| Live: RIS announcements whose path CAIDA flags as a valley | about 17% (2,912 of 16,815 in one run) | `valley serve`, `LiveFeed` node |

> **Correction:** an earlier design memo for this project guessed that the 2019 leak "would pass today". It would not. Running the real algorithm shows 92% stopped. Most of the credit goes to Cogent's AS0 ASPA, which says "I have no providers".

### Validation against sources Valley did not compute from

`valley validate` draws a seeded random sample of 25 stranded networks per carrier and checks each one two ways:

- **RIPE RIS:** the live RIS paths to the network's announced prefix, via RIPEstat.
- **IHR AS hegemony:** IIJ's independent dependency score (Fontugne et al. 2018).

The full report is [`reports/validation.json`](reports/validation.json).

| Carrier | RIS: all observed paths cross the carrier | IHR hegemony >= 0.9 |
|---|---|---|
| Cogent AS174 | 22 / 22 | 22 / 22 (median 1.0) |
| Lumen AS3356 | 23 / 24 (99.94% of paths) | 24 / 24 (median 1.0) |
| Cloudflare AS13335 | 25 / 25 | 25 / 25 (median 1.0) |

The few sampled networks with no announced prefix are counted as unchecked, not as passes.

## How it works

```
CAIDA as-rel2 (2019-06, 2026-11, 2026-12) ─┐
CAIDA as2org ──────────────────────────────┼─ valley build ─> data/valley (Relate directory store)
rpki-client validated ASPA ────────────────┤                    │       │        │
RIPE RIS MRT, 2019-06-24 10:25-12:45 UTC ──┘                    │       │        └─ relate clone ─> dist/valley.rl
                                                                │       └─ valley export-web ─> web/ (relate-wasm)
RIS Live websocket ─> valley serve (MCP + live ingester, single writer)
                                    └─ relate --read-only=live (second process follows the WAL)
```

**Graph model.** Every relationship except `ATTESTS` carries the snapshot it belongs to, so one store answers "now" and "June 2019":

```
(:AS {asn, name, org, cc, clique, aspa, aspa_none, blast_radius, blast_radius_2019})
(:AS)-[:CUSTOMER_OF {snaps}]->(:AS)     CAIDA p2c, per snapshot
(:AS)-[:PEERS_WITH  {snaps}]->(:AS)     CAIDA p2p
(:AS)-[:ATTESTS]->(:AS)                 ASPA: customer authorizes provider
(:AS)-[:DEPENDS_ON  {snap}]->(:AS)      immediate dominator in the provider DAG
(:Incident)-[:LEAKED_BY|LEAKED_TO|LEARNED_FROM|AFFECTS]->(:AS)
(:LeakedRoute)-[:PART_OF]->(:Incident)  9,853 real 2019 leaked paths, with today's ASPA verdict
(:Observation)-[:SUSPECTS]->(:AS)       live RIS announcements with a valley or an Invalid verdict
(:Incident)-[:EVIDENCE]->(:Finding)     written back by the agent
```

**Stranded = dominated.** Valley computes "stranded behind X" as a dominator tree, using Cooper, Harvey and Kennedy (2001). The graph is the provider DAG with a virtual root above the Tier 1 clique. X dominates N when every customer-to-provider path from N up to the clique passes through X.

That takes 0.2 s for the whole internet. The tree is stored as `DEPENDS_ON` edges, so "everyone stranded by X" becomes one Cypher 25 quantified path:

```cypher
MATCH (d:AS {asn: $asn})<-[:DEPENDS_ON {snap: $snap}]-+(x:AS) RETURN x
```

Valley precomputes the tree instead of asking Cypher for "reachable while avoiding X". In Relate 1.6, an unbounded quantified path with an inline node predicate enumerates trails and ran for over 10 minutes. Plain `-+` reachability takes milliseconds.

**ASPA.** [`src/valley/aspa.py`](src/valley/aspa.py) implements draft-ietf-sidrops-aspa-verification-33 sections 5.3 to 5.6:

- hop authorization;
- up-ramp and down-ramp bounds;
- the upstream and downstream procedures;
- AS0 handling.

It has 17 unit tests. [`web/src/aspa.ts`](web/src/aspa.ts) is a line-for-line port. The browser e2e test asserts that the port reproduces the Python count exactly (5,778).

**Agent.** `valley serve` exposes 13 MCP tools:

- `lookup`, `who_is_stuck`, `compare_with_2019`, `single_points_of_failure`, `dependency_chain`
- `verify_path`, `replay_2019_leak`, `publish_impact`, `live_status`
- `cypher` (read-only, enforced with `classify`)
- `remember_incident`, `recall`, `get_incident`

All store access goes through one owner thread, because Relate connections are thread-affine. Live ingestion and the agent's writes therefore share one writer.

Connect Claude Code:

```bash
claude mcp add --transport http valley http://127.0.0.1:8765/mcp
```

## Run it

```bash
uv sync
uv run valley fetch          # CAIDA, rpki-client, RIS MRT (~215 MB)
uv run valley build --bundle # ~25 s, plus ~40 s RIS replay the first time; writes data/valley and dist/valley.rl
uv run valley stuck 174      # who is stranded behind Cogent
uv run valley leak --publish 3356 209 4323
uv run valley verify 396531 33154 174 14004 --received-from customer   # the 2019 leak as Verizon got it: Invalid
uv run valley serve          # MCP on :8765 + RIS Live
uv run valley validate       # RIPEstat + IHR cross-check, writes reports/validation.json
uv run valley export-web && cd web && pnpm install && pnpm dev
```

Tests:

```bash
uv run pytest -q                       # 26 unit + MCP-client tests
uv run --with playwright python tests/e2e_web.py web/dist /tmp/shots   # real Chrome
```

## What is real and what is not

| Thing | Status |
|---|---|
| Internet topology | Real CAIDA serial-2 data. The relationships are **inferred** (Luckie et al. 2013), not ground truth. |
| ASPA records | Real, from rpki-client's validated output (4,549 customer ASes). |
| 2019 leak paths | Real RIS MRT updates from rrc00, rrc01 and rrc03. The leaker is confirmed by public reports. |
| "Stopped" | Assumes the receiving network (Verizon) **enforces** ASPA. A prefix counts only if every leaked path carrying it is Invalid. |
| "Stranded" | Loss of **transit**. A stranded network may keep its own peering and IXP routes. |
| Live valley flags | Candidates, not confirmed leaks. Many come from CAIDA mislabeling a link. When ASPA says Valid on a flagged path, that is evidence of exactly that. |
| Headless agent (`valley ask`) | Written, not verified end to end. The demo uses Claude Code over MCP instead. |

## Research this builds on

- L. Gao, "On inferring autonomous system relationships in the Internet", IEEE/ACM ToN 2001 (valley-free routing).
- M. Luckie et al., "AS Relationships, Customer Cones, and Validation", IMC 2013 (CAIDA serial-2).
- K. Cooper, T. Harvey, K. Kennedy, "A Simple, Fast Dominance Algorithm", 2001.
- R. Fontugne et al., "AS Hegemony: A Robust Metric for AS Centrality", 2018 (IHR, used here only to validate).
- RFC 7908, route leak problem definition.
- A. Azimov et al., draft-ietf-sidrops-aspa-verification-33.

## Data and licensing

- CAIDA datasets are used under the CAIDA Acceptable Use Agreement. This repo ships the code that downloads and derives them, not the data.
- RIPE RIS and RIPEstat data are RIPE NCC public data. IHR data is from IIJ.

## Built with AI

I built Valley with Claude Code (Claude Opus 5.5) as a pair programmer. I chose the idea, the claims, and what counts as evidence.
