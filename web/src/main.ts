import "./style.css";
import { USPAS, verifyUpstream } from "./aspa";
import type { WorkerMsg } from "./worker";

type Row = Record<string, any>;
type Queries = Record<string, string>;

const $ = <T extends HTMLElement = HTMLElement>(sel: string) => document.querySelector(sel) as T;
const fmt = (n: number) => n.toLocaleString("en-US");
const esc = (s: unknown) =>
  String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]!);

// ---- Relate in a worker --------------------------------------------------------------

const worker = new Worker(new URL("./worker.ts", import.meta.url), { type: "module" });
let nextId = 1;
const pending = new Map<number, { ok: (r: { rows: Row[]; ms: number }) => void; err: (e: Error) => void }>();

worker.onmessage = (e: MessageEvent<WorkerMsg>) => {
  const m = e.data;
  if (m.kind === "progress") return onProgress(m);
  if (m.kind === "fatal") return void ($("#status").textContent = `engine failed: ${m.message}`);
  const p = pending.get(m.id);
  if (!p) return;
  pending.delete(m.id);
  if (m.kind === "result") p.ok({ rows: m.rows, ms: m.ms });
  else p.err(new Error(m.message));
};

function cypher(q: string, params: Row = {}): Promise<{ rows: Row[]; ms: number }> {
  const id = nextId++;
  return new Promise((ok, err) => {
    pending.set(id, { ok, err });
    worker.postMessage({ id, cypher: q, params });
  });
}

let Q: Queries = {};
const NOW = 20261201;
const loaded = { phase1: 0, phase2: 0 };

function onProgress(m: Extract<WorkerMsg, { kind: "progress" }>) {
  if (m.done && m.phase === 1) loaded.phase1 = m.seconds;
  if (m.done && m.phase === 2) loaded.phase2 = m.seconds;
  const s = $("#status");
  if (loaded.phase2)
    s.innerHTML = `<b>Relate 1.6 (WASM)</b> in this tab · full graph in ${loaded.phase2.toFixed(1)} s · no server`;
  else if (loaded.phase1)
    s.innerHTML = `<b>Relate 1.6 (WASM)</b> · transit graph ready in ${loaded.phase1.toFixed(1)} s · loading peering links…`;
  else s.textContent = `building graph in your browser: ${m.stage} (${m.seconds.toFixed(1)} s)`;
  if (m.done && m.phase === 1) start();
}

// ---- shared bits -----------------------------------------------------------------------

function showCypher(el: HTMLElement, q: string, ms: number, params: Row = {}) {
  const p = Object.keys(params).length ? `\n// params ${JSON.stringify(params)}` : "";
  el.innerHTML = `<summary>Cypher · ${ms.toFixed(0)} ms in-tab</summary><pre>${esc(q)}${esc(p)}</pre>`;
}

function chip(asn: number, name?: string, cls = "") {
  return `<button class="chip ${cls}" data-asn="${asn}" title="${esc(name)}">AS${asn}${
    name ? ` <span>${esc(name)}</span>` : ""
  }</button>`;
}

document.addEventListener("click", (e) => {
  const b = (e.target as HTMLElement).closest<HTMLElement>("[data-asn]");
  if (b) selectCarrier(Number(b.dataset.asn), true);
});

// ---- 1. single points of failure -------------------------------------------------------

let year: "now" | "2019" = "now";
let current = 174;

async function loadLeaderboard() {
  const params = { min: 150, limit: 14 };
  const { rows, ms } = await cypher(Q.SINGLE_POINTS, params);
  const max = Math.max(...rows.map((r) => r.strands));
  $("#board").innerHTML = rows
    .map(
      (r) => `<li><button data-asn="${r.asn}" class="${r.asn === current ? "on" : ""}">
        <span class="who">${esc(r.org || r.name)}<small>AS${r.asn}${r.tier1 ? " · Tier 1" : ""}${
          r.publishes_aspa ? " · ASPA" : ""
        }</small></span>
        <span class="bar"><i style="width:${(100 * r.strands) / max}%"></i></span>
        <b>${fmt(r.strands)}</b></button></li>`,
    )
    .join("");
  showCypher($("#board-cy"), Q.SINGLE_POINTS, ms, params);
}

async function selectCarrier(asn: number, scroll = false) {
  current = asn;
  document.querySelectorAll("#board button").forEach((b) => b.classList.toggle("on", Number((b as HTMLElement).dataset.asn) === asn));
  const snap = year === "2019" ? 20190601 : NOW;
  const params = { asn, snap };
  const [stuck, cc, me] = await Promise.all([
    cypher(Q.WHO_IS_STUCK, params),
    cypher(Q.STUCK_BY_COUNTRY, params),
    cypher("MATCH (a:AS {asn: $asn}) RETURN a.name AS name, a.org AS org, a.blast_radius AS r, a.blast_radius_2019 AS r19, a.aspa AS aspa", { asn }),
  ]);
  const a = me.rows[0] ?? {};
  $("#carrier-name").textContent = a.org || a.name || `AS${asn}`;
  $("#carrier-asn").textContent = `AS${asn}${a.aspa ? " · publishes ASPA" : " · no ASPA"}`;
  $("#stuck-n").textContent = fmt(stuck.rows.length);
  $("#stuck-delta").textContent =
    year === "now" ? `${fmt(a.r19 ?? 0)} in June 2019` : `${fmt(a.r ?? 0)} in December 2026`;
  $("#cc").innerHTML = cc.rows
    .slice(0, 8)
    .map((r) => `<span><b>${esc(r.cc || "??")}</b> ${fmt(r.networks)}</span>`)
    .join("");
  $("#stuck-list").innerHTML = stuck.rows
    .slice(0, 18)
    .map((r) => `<li>${chip(r.asn)}<span>${esc(r.org || r.name)}</span>${r.also_strands ? `<em>+${r.also_strands} behind it</em>` : ""}</li>`)
    .join("");
  showCypher($("#stuck-cy"), Q.WHO_IS_STUCK, stuck.ms, params);
  drawRings(asn, stuck.rows);
  if (scroll) $("#carrier").scrollIntoView({ behavior: "smooth", block: "start" });
}

// Rings: the carrier at the center, every stranded network on a ring by how many
// single points of failure separate it from the carrier.
async function drawRings(asn: number, rows: Row[]) {
  const snap = year === "2019" ? 20190601 : NOW;
  const { rows: depth } = await cypher(
    "MATCH p = (d:AS {asn: $asn})<-[:DEPENDS_ON {snap: $snap}]-+(x:AS) RETURN x.asn AS asn, length(p) AS d",
    { asn, snap },
  );
  const cv = $("#rings") as HTMLCanvasElement;
  const dpr = window.devicePixelRatio || 1;
  const W = cv.clientWidth;
  cv.width = W * dpr;
  cv.height = W * dpr;
  const g = cv.getContext("2d")!;
  g.scale(dpr, dpr);
  g.clearRect(0, 0, W, W);
  const c = W / 2;
  const maxD = Math.max(1, ...depth.map((r) => r.d));
  const byDepth = new Map<number, number[]>();
  for (const r of depth) byDepth.set(r.d, [...(byDepth.get(r.d) ?? []), r.asn]);
  const strands = new Map(rows.map((r) => [r.asn, r.also_strands as number]));
  g.strokeStyle = "rgba(20,20,20,.12)";
  for (let d = 1; d <= maxD; d++) {
    g.beginPath();
    g.arc(c, c, (d / (maxD + 0.4)) * (c - 10), 0, Math.PI * 2);
    g.stroke();
  }
  for (const [d, list] of byDepth) {
    const R = (d / (maxD + 0.4)) * (c - 10);
    list.forEach((a, i) => {
      const th = (i / list.length) * Math.PI * 2 + d * 0.7;
      const s = strands.get(a) ?? 0;
      g.fillStyle = s > 0 ? "#d7261e" : "rgba(20,20,20,.55)";
      g.beginPath();
      g.arc(c + R * Math.cos(th), c + R * Math.sin(th), 1.6 + Math.sqrt(s) * 0.9, 0, Math.PI * 2);
      g.fill();
    });
  }
  g.fillStyle = "#141414";
  g.beginPath();
  g.arc(c, c, 7, 0, Math.PI * 2);
  g.fill();
}

// ---- 2. your network -------------------------------------------------------------------

let searchTimer = 0;
async function search(text: string) {
  const t = text.trim();
  if (t.length < 2) return void ($("#results").innerHTML = "");
  const n = Number(t.toUpperCase().replace(/^AS/, ""));
  const params = { asn: Number.isFinite(n) ? n : -1, text: t };
  const { rows, ms } = await cypher(Q.LOOKUP, params);
  showCypher($("#search-cy"), Q.LOOKUP, ms, params);
  $("#results").innerHTML = rows.length
    ? rows.map((r) => `<li><button class="pick" data-pick="${r.asn}">${esc(r.org || r.name)} <small>AS${r.asn} · ${esc(r.cc)}</small></button></li>`).join("")
    : "<li class=muted>No match. Try an ASN like AS7922.</li>";
}

async function explain(asn: number) {
  const params = { asn, snap: NOW };
  const [chain, provs] = await Promise.all([cypher(Q.DEPENDENCY_CHAIN, params), cypher(Q.PROVIDERS_ASOF, params)]);
  const links: Row[] = chain.rows[0]?.chain ?? [{ asn }];
  const out = $("#explain");
  const upstreams = provs.rows.map((p) => chip(p.asn, p.name, p.publishes_aspa ? "ok" : "")).join(" ") || "<i>none in CAIDA</i>";
  if (links.length <= 1) {
    out.innerHTML = `<p class="big good">No single network can cut AS${asn} off from transit.</p>
      <p>Its upstreams: ${upstreams}</p><p class="muted">Every way up runs through at least two independent providers.</p>`;
  } else {
    const hops = links.slice(1);
    out.innerHTML = `<p class="big bad">${hops.length === 1 ? "One network" : `${hops.length} networks`} can cut AS${asn} off from transit.</p>
      <p class="chain">${links.map((l, i) => chip(l.asn, l.name, i === 0 ? "self" : "spof")).join('<span class="arrow">→</span>')}</p>
      <p>Direct upstreams: ${upstreams}</p>
      <p class="muted">Click a red network to see everyone else stranded behind it.</p>`;
  }
  showCypher($("#explain-cy"), Q.DEPENDENCY_CHAIN, chain.ms, params);
}

// ---- 3. the 2019 leak ------------------------------------------------------------------

type LeakFile = { routes: [number[], number[], string][]; prefixes: number; incident: Row };
let leak: LeakFile;
let baseUSPAS: USPAS;
const truth = new Map<number, number[]>();
const LEVERS = [
  [33154, "DQE Communications", "the network whose routes leaked"],
  [3356, "Lumen (Level 3)", "Tier 1, no ASPA today"],
  [209, "Lumen (Qwest)", "Tier 1, no ASPA today"],
  [4323, "Lumen (tw telecom)", "transit, no ASPA today"],
  [13335, "Cloudflare", "origin of the largest surviving set"],
] as const;

async function loadLeak() {
  leak = await fetch("graph/leak2019.json").then((r) => r.json());
  const { rows, ms } = await cypher(
    "MATCH (c:AS) WHERE c.aspa OPTIONAL MATCH (c)-[:ATTESTS]->(p:AS) RETURN c.asn AS c, collect(p.asn) AS ps",
  );
  baseUSPAS = new USPAS();
  for (const r of rows) baseUSPAS.add(r.c, r.ps);
  for (const [asn] of LEVERS) {
    const p = await cypher(Q.PROVIDERS_ASOF, { asn, snap: NOW });
    truth.set(asn, p.rows.map((x) => x.asn));
  }
  $("#aspa-count").textContent = fmt(rows.length);
  showCypher($("#leak-cy"), "MATCH (c:AS) WHERE c.aspa\nOPTIONAL MATCH (c)-[:ATTESTS]->(p:AS)\nRETURN c.asn AS c, collect(p.asn) AS ps", ms);
  $("#levers").innerHTML = LEVERS.map(
    ([asn, name, why]) => `<label><input type="checkbox" value="${asn}"> <b>${name}</b> publishes ASPA <small>AS${asn} · ${why}</small></label>`,
  ).join("");
  $("#levers").addEventListener("change", recount);
  recount();
}

function recount() {
  const on = [...document.querySelectorAll<HTMLInputElement>("#levers input:checked")].map((i) => Number(i.value));
  const u = on.length ? baseUSPAS.withPublished(new Map(on.map((a) => [a, truth.get(a) ?? []]))) : baseUSPAS;
  const leaked = new Uint8Array(leak.prefixes); // 1 = seen, 2 = some path got through
  let example: { path: number[]; v: ReturnType<typeof verifyUpstream> } | null = null;
  for (const [path, ids] of leak.routes) {
    const received = path.slice(path.indexOf(396531));
    const v = verifyUpstream(u, received);
    for (const id of ids) leaked[id] = v.outcome === "Invalid" ? leaked[id] || 1 : 2;
    if (v.outcome !== "Invalid" && (!example || path[path.length - 1] === 13335)) example = { path, v };
    if (!example && v.outcome === "Invalid") example = { path, v };
  }
  let stopped = 0;
  for (const s of leaked) if (s === 1) stopped++;
  $("#stopped").textContent = fmt(stopped);
  $("#through").textContent = fmt(leak.prefixes - stopped);
  $("#pct").textContent = `${((100 * stopped) / leak.prefixes).toFixed(1)}%`;
  $("#meter i").setAttribute("style", `width:${(100 * stopped) / leak.prefixes}%`);
  if (example) drawPath(example.path, example.v);
}

function drawPath(path: number[], v: ReturnType<typeof verifyUpstream>) {
  const received = path.slice(path.indexOf(396531));
  const origin = [...received].reverse();
  const hopHtml = v.hops
    .map((h) => `<span class="hop ${h.auth === "Not Provider+" ? "bad" : h.auth === "Provider+" ? "ok" : "unk"}">${h.auth}</span>`);
  $("#path").innerHTML =
    `<div class="ramp">${origin.map((a, i) => `${chip(a)}${i < hopHtml.length ? hopHtml[i] : ""}`).join("")}<span class="hop recv">→ AS701 Verizon</span></div>
     <p class="verdict ${v.outcome}"><b>${v.outcome}</b> · ${esc(v.reason)}</p>`;
}

// ---- 4. console ------------------------------------------------------------------------

const SAMPLES: [string, string][] = [
  ["Who publishes ASPA but CAIDA disagrees?", "MATCH (c:AS)-[:ATTESTS]->(p:AS)\nWHERE NOT (c)-[:CUSTOMER_OF]->(p)\nRETURN c.name AS customer, p.name AS attested_provider LIMIT 25"],
  ["Biggest single points of failure that are not Tier 1", "MATCH (a:AS) WHERE NOT a.clique AND a.blast_radius > 100\nRETURN a.asn, a.org, a.blast_radius ORDER BY a.blast_radius DESC"],
  ["Networks stuck behind the same carrier in 2019 and now", "MATCH (d:AS {asn: 174})<-[:DEPENDS_ON {snap: 20190601}]-+(x)\nWHERE EXISTS { (d)<-[:DEPENDS_ON {snap: 20261201}]-+(x) }\nRETURN x.asn, x.org LIMIT 50"],
  ["Cogent's customer cone", "MATCH (:AS {asn: 174})<-[:CUSTOMER_OF]-+(c)\nRETURN count(DISTINCT c) AS cone"],
];

async function runConsole() {
  const q = ($("#q") as HTMLTextAreaElement).value;
  const out = $("#q-out");
  out.innerHTML = '<p class="muted">running…</p>';
  try {
    const { rows, ms } = await cypher(q);
    const cols = rows.length ? Object.keys(rows[0]) : [];
    out.innerHTML = `<p class="muted">${fmt(rows.length)} rows · ${ms.toFixed(0)} ms</p><table><tr>${cols
      .map((c) => `<th>${esc(c)}</th>`)
      .join("")}</tr>${rows
      .slice(0, 200)
      .map((r) => `<tr>${cols.map((c) => `<td>${esc(typeof r[c] === "object" ? JSON.stringify(r[c]) : r[c])}</td>`).join("")}</tr>`)
      .join("")}</table>`;
  } catch (e) {
    out.innerHTML = `<p class="err">${esc((e as Error).message)}</p>`;
  }
}

// ---- wiring ----------------------------------------------------------------------------

async function start() {
  Q = await fetch("graph/queries.json").then((r) => r.json());
  document.body.classList.add("ready");
  await loadLeaderboard();
  await selectCarrier(current);
  await loadLeak();
}

$("#year").addEventListener("change", (e) => {
  year = (e.target as HTMLInputElement).checked ? "2019" : "now";
  $("#year-label").textContent = year === "2019" ? "June 2019" : "December 2026";
  selectCarrier(current);
});
$("#isp").addEventListener("input", (e) => {
  clearTimeout(searchTimer);
  searchTimer = window.setTimeout(() => search((e.target as HTMLInputElement).value), 180);
});
$("#results").addEventListener("click", (e) => {
  const b = (e.target as HTMLElement).closest<HTMLElement>("[data-pick]");
  if (b) explain(Number(b.dataset.pick));
});
$("#samples").innerHTML = SAMPLES.map(([t], i) => `<button data-sample="${i}">${esc(t)}</button>`).join("");
$("#samples").addEventListener("click", (e) => {
  const b = (e.target as HTMLElement).closest<HTMLElement>("[data-sample]");
  if (!b) return;
  ($("#q") as HTMLTextAreaElement).value = SAMPLES[Number(b.dataset.sample)][1];
  runConsole();
});
$("#run").addEventListener("click", runConsole);
($("#q") as HTMLTextAreaElement).value = SAMPLES[1][1];
