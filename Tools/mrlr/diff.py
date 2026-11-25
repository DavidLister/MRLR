"""Structural difference between two recipes (pure).

Channels and layers are matched by id; nodes and edges by position (v0
recipes are chains, so position is graph position). ``None`` on one side
means absent.
"""

from __future__ import annotations

from dataclasses import dataclass

from .model import Recipe, edge_profile


@dataclass(frozen=True)
class Change:
    where: str        # e.g. "node[3] TEMP_A value", "edge[2] duration_s"
    a: object
    b: object


def diff(a: Recipe, b: Recipe) -> tuple[Change, ...]:
    out: list[Change] = []

    def cmp(where, x, y):
        if x != y:
            out.append(Change(where, x, y))

    cmp("name", a.name, b.name)

    ca, cb = {c.id: c for c in a.channels}, {c.id: c for c in b.channels}
    for cid in list(ca) + [k for k in cb if k not in ca]:
        x, y = ca.get(cid), cb.get(cid)
        if x is None or y is None:
            out.append(Change("channel %s" % cid, x and "present", y and "present"))
            continue
        for f in ("kind", "unit", "unit_provenance", "analog", "states"):
            cmp("channel %s %s" % (cid, f), getattr(x, f), getattr(y, f))

    cmp("node count", len(a.nodes), len(b.nodes))
    shared = [c for c in ca if c in cb]
    for k, (na, nb) in enumerate(zip(a.nodes, b.nodes)):
        cmp("node[%d] id" % k, na.id, nb.id)
        cmp("node[%d] labels" % k, na.labels, nb.labels)
        for cid in shared:
            sa, sb = na.setpoints.get(cid), nb.setpoints.get(cid)
            cmp("node[%d] %s value" % (k, cid), sa and sa.value, sb and sb.value)
            cmp("node[%d] %s state" % (k, cid), sa and sa.state, sb and sb.state)

    cmp("edge count", len(a.edges), len(b.edges))
    for k, (ea, eb) in enumerate(zip(a.edges, b.edges)):
        cmp("edge[%d] id" % k, ea.id, eb.id)
        cmp("edge[%d] duration_s" % k, ea.terminate.seconds, eb.terminate.seconds)
        for cid in shared:
            cmp("edge[%d] %s profile" % (k, cid),
                edge_profile(ea, cid), edge_profile(eb, cid))

    la, lb = {x.id: x for x in a.layers}, {x.id: x for x in b.layers}
    for lid in list(la) + [k for k in lb if k not in la]:
        x, y = la.get(lid), lb.get(lid)
        if x is None or y is None:
            out.append(Change("layer %s" % lid, x and "present", y and "present"))
            continue
        cmp("layer %s contributions" % lid, x.contributions, y.contributions)
        cmp("layer %s target" % lid, x.target, y.target)

    return tuple(out)
