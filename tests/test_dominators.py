from valley.analysis.dominators import ROOT, compute

#        T1 ---- T2          clique
#        |  \     |
#        A   B    C
#        |    \  /
#        X     Y           X single-homed under A (A dominates X, T1 dominates A and X)
#        |                 Y multihomed to B and C (no single dominator)
#        Z
P2C = [("A", "T1"), ("B", "T1"), ("C", "T2"), ("X", "A"), ("Y", "B"), ("Y", "C"), ("Z", "X")]
IDS = {n: i for i, n in enumerate(["T1", "T2", "A", "B", "C", "X", "Y", "Z", "ORPHAN"], 1)}


def _tree():
    pairs = [(IDS[c], IDS[p]) for c, p in P2C] + [(IDS["ORPHAN"], 999)]
    return compute(pairs, [IDS["T1"], IDS["T2"]])


def test_idom_relation():
    t = _tree()
    assert t.idom[IDS["X"]] == IDS["A"]
    assert t.idom[IDS["Z"]] == IDS["X"]
    assert t.idom[IDS["A"]] == IDS["T1"]
    assert t.idom[IDS["Y"]] == ROOT  # two disjoint ways up


def test_blast_radius():
    t = _tree()
    assert t.radius[IDS["T1"]] == 4  # A, B, X, Z
    assert t.radius[IDS["A"]] == 2
    assert t.radius[IDS["T2"]] == 1  # C only; Y escapes via B
    assert t.dominated_by(IDS["A"]) == {IDS["X"], IDS["Z"]}


def test_unreachable_counted():
    # ORPHAN and its made-up provider 999 never reach the clique
    assert _tree().unreachable == 2
