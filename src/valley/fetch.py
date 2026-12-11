"""Download every public input Valley builds from. Idempotent: existing files are kept.

Sources (all public, no account):
  CAIDA AS relationships, serial-2  (Luckie et al., IMC 2013)
  CAIDA AS-to-organization mapping
  rpki-client validated output JSON (ASPA objects)
  RIPE RIS raw MRT updates for the 2019-06-24 route-leak window
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import httpx

CAIDA_REL = "https://publicdata.caida.org/datasets/as-relationships/serial-2/{d}.as-rel2.txt.bz2"
CAIDA_ORG = "https://publicdata.caida.org/datasets/as-organizations/{d}.as-org2info.jsonl.gz"
RPKI_JSON = "https://console.rpki-client.org/rpki.json"
RIS_UPDATES = "https://data.ris.ripe.net/{rrc}/{ym}/updates.{ymd}.{hm}.gz"

SNAPSHOTS = ("20190601", "20261101", "20261201")
ORG_SNAPSHOT = "20261201"
# Verizon / DQE / Allegheny Technologies leak: 10:30 to 12:40 UTC (Cloudflare and
# BGPmon incident reports). RIS writes one updates file per 5 minutes per collector.
LEAK_START = dt.datetime(2019, 6, 24, 10, 25)
LEAK_END = dt.datetime(2019, 6, 24, 12, 45)
LEAK_COLLECTORS = ("rrc00", "rrc01", "rrc03")


def _get(client: httpx.Client, url: str, dest: Path) -> Path:
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    with client.stream("GET", url) as r:
        r.raise_for_status()
        with tmp.open("wb") as f:
            for chunk in r.iter_bytes(1 << 20):
                f.write(chunk)
    tmp.rename(dest)
    return dest


def leak_window_files() -> list[tuple[str, str]]:
    out = []
    t = LEAK_START
    while t <= LEAK_END:
        for rrc in LEAK_COLLECTORS:
            url = RIS_UPDATES.format(
                rrc=rrc, ym=t.strftime("%Y.%m"), ymd=t.strftime("%Y%m%d"), hm=t.strftime("%H%M")
            )
            out.append((url, f"{rrc}.updates.{t:%Y%m%d.%H%M}.gz"))
        t += dt.timedelta(minutes=5)
    return out


def fetch_all(raw: Path, log=print) -> None:
    with httpx.Client(timeout=120, follow_redirects=True) as c:
        for d in SNAPSHOTS:
            log(f"caida as-rel {d}")
            _get(c, CAIDA_REL.format(d=d), raw / "caida" / f"{d}.as-rel2.txt.bz2")
        log(f"caida as2org {ORG_SNAPSHOT}")
        _get(
            c,
            CAIDA_ORG.format(d=ORG_SNAPSHOT),
            raw / "caida" / f"{ORG_SNAPSHOT}.as-org2info.jsonl.gz",
        )
        log("rpki-client json (ASPA)")
        _get(c, RPKI_JSON, raw / "rpki" / "rpki.json")
        files = leak_window_files()
        log(f"RIS MRT updates for the 2019 leak window ({len(files)} files)")
        for url, name in files:
            _get(c, url, raw / "ris2019" / name)
