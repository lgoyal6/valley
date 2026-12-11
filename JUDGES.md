# Judging Valley

## 1 minute: open the page

Open https://lgoyal6.github.io/valley/ and wait 10 to 20 s while Relate builds the transit graph in your tab. The status bar shows the timing.

- **Panel 1:** Lumen and Cogent sit at the top of the single-points-of-failure board. Click either one to see how many networks lose transit if it fails. Flip the toggle to June 2019 to compare.
- **Panel 3:** the 2019 Verizon leak, replayed against today's ASPA records. Today 92.0% of the leaked prefixes are stopped. Tick "DQE publishes ASPA" and it goes to 100%.

Everything you see comes from Cypher queries against relate-wasm in your browser. Each panel has a "Cypher" fold that shows the query and its in-tab time.

## 5 minutes: check that it is not a replay

- **Panel 2:** type your own ISP, university or employer. The search runs locally and nothing leaves the tab. Try `AS558` (stranded behind Cogent) or `comcast` (has two independent ways up).
- **Panel 4:** once the status bar says "full graph", run the samples or write your own Cypher. Schema: `(:AS)-[:CUSTOMER_OF|PEERS_WITH|ATTESTS|DEPENDS_ON]->(:AS)`. For example:

```cypher
MATCH (:AS {asn: 174})<-[:CUSTOMER_OF]-+(c) RETURN count(DISTINCT c)
```

- **Validation:** [`reports/validation.json`](reports/validation.json) checks random stranded networks against RIPE RIS paths and IHR hegemony. Neither source was used to build the graph.

## 15 minutes: run the agent side

```bash
uv sync && uv run valley fetch && uv run valley build --bundle
uv run valley serve                                   # MCP on :8765, RIS Live streaming in
claude mcp add --transport http valley http://127.0.0.1:8765/mcp
```

Then ask Claude Code:

> Cogent just went down. Who is stuck, how does that compare with 2019, and is anything leaking right now? Remember what you find.

- The agent's findings land in the same store as `Incident` and `Finding` nodes.
- A second question ("what did we learn last time about Cogent?") reads them back with `recall`.
- While the server writes, a second process can follow the write-ahead log:

```bash
relate --read-only=live -d data/valley --json "MATCH (l:LiveFeed) RETURN l.announcements"
```

Tests: `uv run pytest -q` runs 26 tests, including a real MCP client session. `tests/e2e_web.py` drives the built site in Chrome and asserts that the browser numbers match Python's.
