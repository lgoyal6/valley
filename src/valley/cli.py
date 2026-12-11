"""valley: the internet's routing graph as an agent's working context, in one Relate store."""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path.cwd()
RAW, DERIVED = ROOT / "data" / "raw", ROOT / "data" / "derived"
STORE, BUNDLE = ROOT / "data" / "valley", ROOT / "dist" / "valley.rl"


def _valley(store: Path, read_only: bool = False):
    from valley.service import StoreActor, Valley

    return Valley(StoreActor(store, read_only=read_only))


def _print(obj) -> None:
    print(json.dumps(obj, indent=2, default=str))


def cmd_fetch(a) -> None:
    from valley.fetch import fetch_all

    fetch_all(RAW)


def cmd_build(a) -> None:
    from valley.build import build

    if STORE.exists():
        if not a.force:
            sys.exit(f"{STORE} exists; pass --force to rebuild")
        shutil.rmtree(STORE)
    t = time.perf_counter()
    build(RAW, STORE, DERIVED)
    print(f"built in {time.perf_counter() - t:.1f}s")
    if a.bundle:
        cmd_bundle(a)


def cmd_bundle(a) -> None:
    """Copy the directory store into one .rl file with Relate's own clone."""
    BUNDLE.parent.mkdir(exist_ok=True)
    BUNDLE.unlink(missing_ok=True)
    subprocess.run(["relate", "clone", str(STORE), str(BUNDLE)], check=True)
    print(f"{BUNDLE} ({BUNDLE.stat().st_size / 1e6:.1f} MB)")


def cmd_stuck(a) -> None:
    v = _valley(STORE, read_only=True)
    out = v.who_is_stuck(a.asn, 20190601 if a.year == "2019" else None, a.limit)
    out.pop("cypher")
    _print(out)


def cmd_spof(a) -> None:
    _print(_valley(STORE, read_only=True).single_points(a.min, a.limit))


def cmd_verify(a) -> None:
    _print(_valley(STORE, read_only=True).verify_path([int(x) for x in a.path], a.received_from))


def cmd_leak(a) -> None:
    v = _valley(STORE, read_only=True)
    _print(v.incident(limit=a.limit))
    if a.publish:
        _print(v.publish_impact([int(x) for x in a.publish]))


def cmd_serve(a) -> None:
    from valley.mcp_server import serve

    asyncio.run(serve(STORE, "stdio" if a.stdio else "http", a.host, a.port, not a.no_live, a.ris))


def cmd_live(a) -> None:
    from valley.live import LiveIngester

    v = _valley(STORE)
    stats = asyncio.run(LiveIngester(v.actor, v.uspas, v.rel, host=a.ris).run(a.seconds))
    _print(stats.__dict__)
    v.actor.close()


def cmd_ask(a) -> None:
    from valley.agent import ask

    v = _valley(STORE)
    print(asyncio.run(ask(v, " ".join(a.question))))
    v.actor.close()


def cmd_validate(a) -> None:
    from valley.analysis.validate import validate

    rep = validate(_valley(STORE, read_only=True), a.carriers, a.n, ROOT / "data" / "cache")
    out = ROOT / "reports" / "validation.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(rep, indent=1))
    _print(
        {k: {kk: vv for kk, vv in v.items() if kk != "rows"} for k, v in rep["carriers"].items()}
    )


def cmd_export_web(a) -> None:
    from valley.export import export_web

    export_web(STORE, ROOT / "web" / "public" / "graph")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="valley", description=__doc__)
    p.add_argument("--store", help="store directory (default data/valley)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("fetch", help="download CAIDA, rpki-client and RIS inputs").set_defaults(
        f=cmd_fetch
    )
    b = sub.add_parser("build", help="build data/valley from data/raw")
    b.add_argument("--force", action="store_true")
    b.add_argument("--bundle", action="store_true", help="also write dist/valley.rl")
    b.set_defaults(f=cmd_build)
    sub.add_parser("bundle", help="clone the store into dist/valley.rl").set_defaults(f=cmd_bundle)
    s = sub.add_parser("stuck", help="networks with no transit path avoiding ASN")
    s.add_argument("asn", type=int)
    s.add_argument("--year", choices=["now", "2019"], default="now")
    s.add_argument("--limit", type=int, default=20)
    s.set_defaults(f=cmd_stuck)
    sp = sub.add_parser("spof", help="single points of failure by blast radius")
    sp.add_argument("--min", type=int, default=100)
    sp.add_argument("--limit", type=int, default=25)
    sp.set_defaults(f=cmd_spof)
    v = sub.add_parser("verify", help="ASPA verdict for a wire-order AS path")
    v.add_argument("path", nargs="+")
    v.add_argument("--received-from", choices=["customer", "peer", "provider"], default="customer")
    v.set_defaults(f=cmd_verify)
    lk = sub.add_parser("leak", help="the 2019 leak replayed against today's ASPA")
    lk.add_argument("--limit", type=int, default=10)
    lk.add_argument("--publish", nargs="*", help="what if these ASNs published ASPA")
    lk.set_defaults(f=cmd_leak)
    sv = sub.add_parser("serve", help="MCP server (HTTP or stdio) + live RIS ingester")
    sv.add_argument("--stdio", action="store_true")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8765)
    sv.add_argument("--no-live", action="store_true")
    sv.add_argument("--ris", default="rrc00", help="RIS collector to follow")
    sv.set_defaults(f=cmd_serve)
    lv = sub.add_parser("live", help="ingest RIS Live for N seconds")
    lv.add_argument("--seconds", type=float, default=60)
    lv.add_argument("--ris", default="rrc00")
    lv.set_defaults(f=cmd_live)
    ak = sub.add_parser("ask", help="headless agent (needs Anthropic credentials)")
    ak.add_argument("question", nargs="+")
    ak.set_defaults(f=cmd_ask)
    va = sub.add_parser("validate", help="check stranded sets against RIPE RIS and IHR")
    va.add_argument("--carriers", nargs="+", type=int, default=[174, 3356, 13335])
    va.add_argument("--n", type=int, default=25)
    va.set_defaults(f=cmd_validate)
    sub.add_parser("export-web", help="write the browser graph files").set_defaults(
        f=cmd_export_web
    )
    a = p.parse_args(argv)
    if a.store:
        global STORE
        STORE = Path(a.store).resolve()
    a.f(a)


if __name__ == "__main__":
    main()
