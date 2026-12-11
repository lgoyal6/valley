"""Thin, typed access to the Relate store. Every Cypher statement Valley runs lives here
or in analysis modules as a named constant, so the README can show them verbatim."""

from __future__ import annotations

import time
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import relate

BATCH = 20_000

SCHEMA = [
    "CREATE CONSTRAINT as_asn IF NOT EXISTS FOR (a:AS) REQUIRE a.asn IS UNIQUE",
    "CREATE CONSTRAINT incident_id IF NOT EXISTS FOR (i:Incident) REQUIRE i.id IS UNIQUE",
    "CREATE CONSTRAINT prefix_pfx IF NOT EXISTS FOR (p:Prefix) REQUIRE p.pfx IS UNIQUE",
    "CREATE INDEX as_name IF NOT EXISTS FOR (a:AS) ON (a.name)",
    "CREATE FULLTEXT INDEX as_text IF NOT EXISTS FOR (a:AS) ON EACH [a.name, a.org]",
]


class Store:
    def __init__(self, path: str | Path, read_only: bool = False) -> None:
        self.path = str(path)
        self.db = relate.connect(self.path, read_only=read_only)

    def q(self, cypher: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        return [dict(r) for r in self.db.execute(cypher, params or {})]

    def one(self, cypher: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
        rows = self.q(cypher, params)
        return rows[0] if rows else None

    def batched(self, cypher: str, rows: Sequence[Any] | Iterable[Any], size: int = BATCH) -> int:
        """Run `UNWIND $b AS row ...` over rows in fixed-size batches."""
        buf: list[Any] = []
        n = 0
        for r in rows:
            buf.append(r)
            if len(buf) >= size:
                self.db.execute(cypher, {"b": buf})
                n += len(buf)
                buf = []
        if buf:
            self.db.execute(cypher, {"b": buf})
            n += len(buf)
        return n

    def close(self) -> None:
        self.db.close()


@contextmanager
def timed(label: str, log=print) -> Iterator[None]:
    t = time.perf_counter()
    yield
    log(f"  {label}: {time.perf_counter() - t:.1f}s")


def chunks(xs: Sequence[Any], n: int) -> Iterator[Sequence[Any]]:
    for i in range(0, len(xs), n):
        yield xs[i : i + n]
