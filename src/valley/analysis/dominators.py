"""Transit dominators: which single network every upstream path of an AS must cross.

Build a flow graph with a virtual root above the transit-free clique (the Tier-1s
CAIDA lists in each serial-2 header) and an edge provider -> customer for every
customer-to-provider link. AS d dominates AS x if every path from the root down
to x passes through d. Then x has no way to buy its way to the rest of the
internet that avoids d: if d fails or de-peers, x is cut off from transit.

The immediate dominator (idom) relation is a tree. A node's subtree is its blast
radius. Algorithm: Cooper, Harvey, Kennedy, "A Simple, Fast Dominance Algorithm"
(Rice TR, 2001): iterate intersect() over reverse postorder until fixpoint.

Peering links are ignored on purpose: a settlement-free peer gives reach into that
peer's customer cone, not to the whole internet, so it is not a transit escape.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

ROOT = -1


@dataclass(frozen=True, slots=True)
class DominatorTree:
    idom: dict[int, int]  # AS -> immediate dominator (ROOT for clique members / multi-path)
    radius: dict[int, int]  # AS -> number of ASes it dominates (excluding itself)
    unreachable: int  # ASes with no provider chain up to the clique

    def dominated_by(self, d: int) -> set[int]:
        children: dict[int, list[int]] = {}
        for x, p in self.idom.items():
            children.setdefault(p, []).append(x)
        out, stack = set(), list(children.get(d, []))
        while stack:
            x = stack.pop()
            out.add(x)
            stack.extend(children.get(x, []))
        return out


def compute(p2c: Iterable[tuple[int, int]], clique: Iterable[int]) -> DominatorTree:
    """p2c: (customer, provider) pairs. clique: the transit-free core."""
    succ: dict[int, list[int]] = {ROOT: sorted(set(clique))}
    pred: dict[int, list[int]] = {c: [ROOT] for c in succ[ROOT]}
    for c, p in p2c:
        succ.setdefault(p, []).append(c)
        pred.setdefault(c, []).append(p)

    # iterative DFS for postorder from ROOT
    order: list[int] = []
    seen = {ROOT}
    stack: list[tuple[int, int]] = [(ROOT, 0)]
    while stack:
        node, i = stack[-1]
        kids = succ.get(node, [])
        if i < len(kids):
            stack[-1] = (node, i + 1)
            k = kids[i]
            if k not in seen:
                seen.add(k)
                stack.append((k, 0))
        else:
            stack.pop()
            order.append(node)
    po = {n: i for i, n in enumerate(order)}  # postorder number
    rpo = list(reversed(order))

    idom: dict[int, int] = {ROOT: ROOT}

    def intersect(a: int, b: int) -> int:
        while a != b:
            while po[a] < po[b]:
                a = idom[a]
            while po[b] < po[a]:
                b = idom[b]
        return a

    changed = True
    while changed:
        changed = False
        for n in rpo:
            if n == ROOT:
                continue
            ps = [p for p in pred.get(n, []) if p in idom]
            if not ps:
                continue
            new = ps[0]
            for p in ps[1:]:
                new = intersect(p, new)
            if idom.get(n) != new:
                idom[n] = new
                changed = True

    del idom[ROOT]
    radius = dict.fromkeys(idom, 0)
    for n in order:  # postorder: children before parents
        if n == ROOT:
            continue
        d = idom[n]
        if d != ROOT:
            radius[d] += radius[n] + 1
    all_nodes = set(pred) | set(succ)
    all_nodes.discard(ROOT)
    return DominatorTree(idom, radius, len(all_nodes - set(idom)))


def read_clique(lines: Iterable[str]) -> list[int]:
    for line in lines:
        if line.startswith(("# input clique:", "# inferred clique:")):
            return [int(x) for x in line.split(":", 1)[1].split()]
        if not line.startswith("#"):
            break
    raise ValueError("no clique header in CAIDA serial-2 file")
