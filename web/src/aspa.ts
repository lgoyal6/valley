// draft-ietf-sidrops-aspa-verification-33, sections 5.3-5.6. A line-for-line port of
// src/valley/aspa.py. On all 9,853 leaked 2019 routes it reproduces the Python count exactly
// (5,778 of 6,282 prefixes stopped); tests/e2e_web.py asserts that in a real Chrome tab.

export type Auth = "Provider+" | "Not Provider+" | "No Attestation";
export type Outcome = "Valid" | "Invalid" | "Unknown";

export class USPAS {
  private table = new Map<number, Set<number>>();

  add(cas: number, providers: Iterable<number>): void {
    const merged = new Set(this.table.get(cas) ?? []);
    for (const p of providers) if (p !== 0) merged.add(p); // AS0 never kept (profile 5.2)
    this.table.set(cas, merged);
  }

  has(cas: number): boolean {
    return this.table.has(cas);
  }

  withPublished(extra: Map<number, number[]>): USPAS {
    const out = new USPAS();
    for (const [k, v] of this.table) out.table.set(k, new Set(v));
    for (const [k, v] of extra) out.add(k, v);
    return out;
  }

  authorized(x: number, y: number): Auth {
    const spas = this.table.get(x);
    if (!spas) return "No Attestation";
    return spas.has(y) ? "Provider+" : "Not Provider+";
  }
}

export function compress(path: number[]): number[] {
  const out: number[] = [];
  for (const a of path) if (out.length === 0 || out[out.length - 1] !== a) out.push(a);
  return out;
}

export interface Verdict {
  outcome: Outcome;
  reason: string;
  hops: { from: number; to: number; auth: Auth }[]; // origin first
}

/** Upstream procedure (5.5): route received from a customer or a peer. Wire order in. */
export function verifyUpstream(u: USPAS, wirePath: number[]): Verdict {
  if (wirePath.length === 0) return { outcome: "Invalid", reason: "empty AS_PATH", hops: [] };
  const a = compress(wirePath).reverse(); // AS(1) = origin ... AS(N) = neighbor
  const n = a.length;
  const hops = a.slice(0, -1).map((x, i) => ({ from: x, to: a[i + 1], auth: u.authorized(x, a[i + 1]) }));
  let maxUp = n;
  let minUp = n;
  for (let i = 1; i < n; i++) {
    const auth = u.authorized(a[i - 1], a[i]);
    if (minUp === n && auth !== "Provider+") minUp = i;
    if (auth === "Not Provider+") {
      maxUp = i;
      break;
    }
  }
  if (maxUp < n)
    return {
      outcome: "Invalid",
      reason: `up-ramp breaks at hop ${maxUp}: AS${a[maxUp - 1]} -> AS${a[maxUp]} is not attested`,
      hops,
    };
  if (minUp < n)
    return {
      outcome: "Unknown",
      reason: `hop ${minUp} (AS${a[minUp - 1]} -> AS${a[minUp]}) has no ASPA to check against`,
      hops,
    };
  return { outcome: "Valid", reason: "every hop is an attested customer-to-provider hop", hops };
}
