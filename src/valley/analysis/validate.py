"""Check the dominator claim against two sources that did not produce it.

For a seeded random sample of networks stranded behind a carrier:
  RIPE RIS (RIPEstat bgp-state): what fraction of the observed paths to the network's
    first announced prefix actually cross the carrier? The claim predicts ~100%.
  IHR AS hegemony (Fontugne et al., 2018): the carrier's hegemony score for that origin,
    computed by IIJ from BGP data with its own method. 1.0 means every path crosses it.
Results are cached under data/cache so a rerun costs no requests.
"""

from __future__ import annotations

import datetime as dt
import json
import random
import time
from pathlib import Path

import httpx

UA = {"User-Agent": "valley-relate-hackathon/0.1 (research)"}


def _get(c: httpx.Client, cache: Path, key: str, url: str, params: dict) -> dict:
    f = cache / f"{key}.json"
    if f.exists():
        return json.loads(f.read_text())
    r = c.get(url, params=params)
    r.raise_for_status()
    d = r.json()
    cache.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(d))
    time.sleep(0.4)
    return d


def check_one(c: httpx.Client, cache: Path, carrier: int, origin: int, day: str) -> dict:
    pf = _get(
        c,
        cache,
        f"pfx-{origin}",
        "https://stat.ripe.net/data/announced-prefixes/data.json",
        {"resource": f"AS{origin}"},
    )["data"]["prefixes"]
    out: dict = {"origin": origin}
    if not pf:
        out["ris"] = "no announced prefix"
    else:
        p = pf[0]["prefix"]
        st = _get(
            c,
            cache,
            f"state-{p.replace('/', '_')}",
            "https://stat.ripe.net/data/bgp-state/data.json",
            {"resource": p},
        )["data"]["bgp_state"]
        paths = [s["path"] for s in st]
        out.update(prefix=p, ris_paths=len(paths), ris_via_carrier=sum(carrier in x for x in paths))
    h = _get(
        c,
        cache,
        f"hege-{origin}-{carrier}-{day}",
        "https://www.ihr.live/ihr/api/hegemony/",
        {
            "originasn": origin,
            "asn": carrier,
            "af": 4,
            "timebin__gte": f"{day}T00:00",
            "timebin__lte": f"{day}T00:15",
        },
    )
    vals = [r["hege"] for r in h.get("results", [])]
    out["ihr_hegemony"] = max(vals) if vals else None
    return out


def validate(valley, carriers: list[int], per_carrier: int, cache: Path, seed: int = 7) -> dict:
    day = (dt.date.today() - dt.timedelta(days=2)).isoformat()
    report: dict = {"method": __doc__.strip(), "ihr_day": day, "seed": seed, "carriers": {}}
    with httpx.Client(timeout=60, headers=UA, follow_redirects=True) as c:
        for carrier in carriers:
            stuck = [
                r["asn"]
                for r in valley.actor.q(
                    "MATCH (:AS {asn: $a})<-[:DEPENDS_ON {snap: 20261201}]-+(x:AS) RETURN x.asn AS asn",
                    {"a": carrier},
                )
            ]
            sample = random.Random(seed).sample(sorted(stuck), min(per_carrier, len(stuck)))
            rows = []
            for o in sample:
                try:
                    rows.append(check_one(c, cache, carrier, o, day))
                except httpx.HTTPError as e:
                    rows.append({"origin": o, "error": str(e)[:120]})
            seen = [r for r in rows if r.get("ris_paths")]
            hege = [r["ihr_hegemony"] for r in rows if r.get("ihr_hegemony") is not None]
            report["carriers"][carrier] = {
                "stranded": len(stuck),
                "sampled": len(sample),
                "ris_checked": len(seen),
                "ris_all_paths_via_carrier": sum(
                    r["ris_via_carrier"] == r["ris_paths"] for r in seen
                ),
                "ris_path_share_via_carrier": round(
                    sum(r["ris_via_carrier"] for r in seen)
                    / max(1, sum(r["ris_paths"] for r in seen)),
                    4,
                ),
                "ihr_checked": len(hege),
                "ihr_hegemony_ge_0_9": sum(h >= 0.9 for h in hege),
                "ihr_hegemony_median": sorted(hege)[len(hege) // 2] if hege else None,
                "rows": rows,
            }
    return report
