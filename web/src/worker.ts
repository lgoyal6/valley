/// <reference lib="webworker" />
// Owns the Relate database. Builds the graph from /graph/* in two phases so the page is
// usable before the 575k peering links finish loading, then answers Cypher requests.
import init, { RelateDb } from "@relate/relate-wasm";

type Req = { id: number; cypher: string; params?: Record<string, unknown> };
export type WorkerMsg =
  | { kind: "progress"; stage: string; seconds: number; done?: boolean; phase: 1 | 2 }
  | { kind: "result"; id: number; rows: Record<string, unknown>[]; ms: number }
  | { kind: "error"; id: number; message: string }
  | { kind: "fatal"; message: string };

const post = (m: WorkerMsg) => postMessage(m);
const t0 = performance.now();
const since = () => (performance.now() - t0) / 1000;
const BATCH = 20000;
// worker lives at /src/worker.ts (dev) or /assets/worker-*.js (build): graph/ is one level up
const GRAPH = new URL("../graph/", self.location.href);

let db: RelateDb;
const queue: Req[] = [];
let ready = false;

function exec(cypher: string, params?: unknown) {
  return JSON.parse(db.execute(cypher, params ? JSON.stringify(params) : null));
}

function batched(cypher: string, rows: unknown[]) {
  for (let i = 0; i < rows.length; i += BATCH) exec(cypher, { b: rows.slice(i, i + BATCH) });
}

function sections(buf: ArrayBuffer): Int32Array[] {
  const v = new DataView(buf);
  const out: Int32Array[] = [];
  let off = 0;
  while (off < buf.byteLength) {
    const n = v.getInt32(off, true);
    out.push(new Int32Array(buf.slice(off + 4, off + 4 + n * 8)));
    off += 4 + n * 8;
  }
  return out;
}

function pairs(a: Int32Array): number[][] {
  const out: number[][] = new Array(a.length / 2);
  for (let i = 0; i < a.length; i += 2) out[i / 2] = [a[i], a[i + 1]];
  return out;
}

function answer(r: Req) {
  const t = performance.now();
  try {
    const res = exec(r.cypher, r.params ?? {});
    post({ kind: "result", id: r.id, rows: res.rows ?? [], ms: performance.now() - t });
  } catch (e) {
    post({ kind: "error", id: r.id, message: String((e as Error)?.message ?? e) });
  }
}

async function build() {
  await init();
  db = new RelateDb();
  post({ kind: "progress", stage: "engine ready", seconds: since(), phase: 1 });
  const [nodes, edgesBuf] = await Promise.all([
    fetch(new URL("nodes.json", GRAPH)).then((r) => r.json()),
    fetch(new URL("edges.bin", GRAPH)).then((r) => r.arrayBuffer()),
  ]);
  const [p2c, dep, dep19, attests, p2p] = sections(edgesBuf);
  exec("CREATE CONSTRAINT as_asn IF NOT EXISTS FOR (a:AS) REQUIRE a.asn IS UNIQUE");
  batched(
    "UNWIND $b AS r CREATE (:AS {asn: r[0], name: r[1], org: r[2], cc: r[3], clique: r[4] % 2 = 1, " +
      "aspa: (r[4] / 2) % 2 = 1, aspa_none: r[4] >= 4, blast_radius: r[5], blast_radius_2019: r[6]})",
    nodes,
  );
  post({ kind: "progress", stage: `${nodes.length.toLocaleString()} networks`, seconds: since(), phase: 1 });
  batched("UNWIND $b AS e MATCH (c:AS {asn: e[0]}), (p:AS {asn: e[1]}) CREATE (c)-[:CUSTOMER_OF {snaps: [20261201]}]->(p)", pairs(p2c));
  batched("UNWIND $b AS e MATCH (x:AS {asn: e[0]}), (d:AS {asn: e[1]}) CREATE (x)-[:DEPENDS_ON {snap: 20261201}]->(d)", pairs(dep));
  batched("UNWIND $b AS e MATCH (x:AS {asn: e[0]}), (d:AS {asn: e[1]}) CREATE (x)-[:DEPENDS_ON {snap: 20190601}]->(d)", pairs(dep19));
  batched("UNWIND $b AS e MATCH (c:AS {asn: e[0]}), (p:AS {asn: e[1]}) CREATE (c)-[:ATTESTS]->(p)", pairs(attests));
  ready = true;
  post({ kind: "progress", stage: "transit + dependency graph", seconds: since(), phase: 1, done: true });
  while (queue.length) answer(queue.shift()!);
  // phase 2: peering, in slices so queries keep being answered between batches
  const pp = pairs(p2p);
  for (let i = 0; i < pp.length; i += BATCH) {
    exec("UNWIND $b AS e MATCH (a:AS {asn: e[0]}), (b:AS {asn: e[1]}) CREATE (a)-[:PEERS_WITH {snaps: [20261201]}]->(b)", {
      b: pp.slice(i, i + BATCH),
    });
    await new Promise((r) => setTimeout(r, 0));
    while (queue.length) answer(queue.shift()!);
  }
  post({ kind: "progress", stage: `${pp.length.toLocaleString()} peering links`, seconds: since(), phase: 2, done: true });
}

onmessage = (e: MessageEvent<Req>) => {
  if (ready) answer(e.data);
  else queue.push(e.data);
};

build().catch((e) => post({ kind: "fatal", message: String(e?.stack ?? e) }));
