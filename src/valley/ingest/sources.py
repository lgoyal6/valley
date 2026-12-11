"""Parsers for the raw inputs. Pure functions over files; no graph access here."""

from __future__ import annotations

import bz2
import gzip
import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

P2C, P2P = -1, 0


@dataclass(slots=True)
class Topology:
    """Union of several CAIDA snapshots. Each edge remembers which snapshots saw it."""

    snapshots: list[int] = field(default_factory=list)
    # (customer, provider) -> snapshots ; peers stored with the smaller ASN first
    p2c: dict[tuple[int, int], list[int]] = field(default_factory=dict)
    p2p: dict[tuple[int, int], list[int]] = field(default_factory=dict)
    asns: set[int] = field(default_factory=set)

    def add_snapshot(self, snap: int, lines: Iterator[str]) -> int:
        self.snapshots.append(snap)
        n = 0
        for line in lines:
            if not line or line[0] == "#":
                continue
            a, b, rel, *_ = line.rstrip("\n").split("|")
            x, y, r = int(a), int(b), int(rel)
            self.asns.add(x)
            self.asns.add(y)
            if r == P2C:  # serial-2: <provider>|<customer>|-1
                self.p2c.setdefault((y, x), []).append(snap)
            elif r == P2P:
                self.p2p.setdefault((min(x, y), max(x, y)), []).append(snap)
            else:
                continue
            n += 1
        return n


def read_caida_rel(path: Path) -> Iterator[str]:
    opener = bz2.open if path.suffix == ".bz2" else open
    with opener(path, "rt") as f:  # type: ignore[operator]
        yield from f


@dataclass(frozen=True, slots=True)
class OrgInfo:
    name: str
    org: str
    country: str


def read_as2org(path: Path) -> dict[int, OrgInfo]:
    """CAIDA as-org2info JSONL: ASN records point at Organization records."""
    orgs: dict[str, tuple[str, str]] = {}
    ases: list[dict] = []
    with gzip.open(path, "rt") as f:
        for line in f:
            rec = json.loads(line)
            if rec.get("type") == "Organization":
                orgs[rec["organizationId"]] = (rec.get("name", ""), rec.get("country", ""))
            elif rec.get("type") == "ASN":
                ases.append(rec)
    out: dict[int, OrgInfo] = {}
    for rec in ases:
        org, cc = orgs.get(rec.get("organizationId", ""), ("", ""))
        out[int(rec["asn"])] = OrgInfo(rec.get("name", ""), org, cc)
    return out


@dataclass(frozen=True, slots=True)
class Aspa:
    customer: int
    providers: tuple[int, ...]  # () means the customer declared AS0: no providers
    expires: int


def read_aspas(path: Path) -> list[Aspa]:
    """rpki-client validated cache JSON. Each object has customer_asid and providers."""
    with path.open() as f:
        doc = json.load(f)
    out = []
    for a in doc.get("aspas", []):
        provs = tuple(sorted({int(p) for p in a.get("providers", []) if int(p) != 0}))
        out.append(Aspa(int(a["customer_asid"]), provs, int(a.get("expires", 0))))
    return out


def snapshot_id(path: Path) -> int:
    return int(path.name.split(".")[0])
