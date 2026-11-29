"""Structural checks on a decoded recipe (pure).

Errors make a recipe unusable (``expect`` and edits refuse it); warnings
flag things that are legal but likely wrong.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass

from .model import (PROFILES, RAMP_PROFILES, UNIT_PROVENANCES, Recipe)

ERROR = "error"
WARNING = "warning"


@dataclass(frozen=True)
class Issue:
    level: str        # ERROR | WARNING
    where: str        # e.g. "node n03", "edge e02", "channel TEMP_A"
    message: str


def _dupes(ids) -> list[str]:
    return [k for k, v in Counter(ids).items() if v > 1]


def check(r: Recipe) -> tuple[Issue, ...]:
    out: list[Issue] = []

    def err(where, msg):
        out.append(Issue(ERROR, where, msg))

    def warn(where, msg):
        out.append(Issue(WARNING, where, msg))

    for what, ids in (("channel", [c.id for c in r.channels]),
                      ("node", [n.id for n in r.nodes]),
                      ("edge", [e.id for e in r.edges]),
                      ("layer", [ly.id for ly in r.layers])):
        for d in _dupes(ids):
            err("%s %s" % (what, d), "duplicate id")

    channels = {c.id: c for c in r.channels}
    for c in r.channels:
        w = "channel %s" % c.id
        if not c.analog and not c.states:
            err(w, "neither analog nor discrete: not a command endpoint")
        if c.unit_provenance not in UNIT_PROVENANCES:
            err(w, "unit_provenance must be one of %s" % ", ".join(UNIT_PROVENANCES))
        for d in _dupes(c.states):
            err(w, "duplicate state %r" % d)
        if not c.analog and c.unit:
            warn(w, "unit %r on a channel with no analog setpoint" % c.unit)

    for n in r.nodes:
        w = "node %s" % n.id
        for cid in n.setpoints:
            if cid not in channels:
                err(w, "setpoint for unknown channel %r" % cid)
        for c in r.channels:
            sp = n.setpoints.get(c.id)
            if sp is None:
                err(w, "no setpoint for channel %r (nodes are full states)" % c.id)
                continue
            if c.analog and sp.value is None:
                err(w, "%s: analog channel needs a value" % c.id)
            if not c.analog and sp.value is not None:
                err(w, "%s: channel has no analog setpoint" % c.id)
            if c.states and sp.state is None:
                err(w, "%s: channel needs a state" % c.id)
            if not c.states and sp.state is not None:
                err(w, "%s: channel has no states" % c.id)
            if sp.state is not None and c.states and sp.state not in c.states:
                err(w, "%s: unknown state %r (one of %s)"
                    % (c.id, sp.state, ", ".join(c.states)))
        for lb in n.labels:
            if not lb:
                err(w, "empty label")

    node_ids = {n.id for n in r.nodes}
    for e in r.edges:
        w = "edge %s" % e.id
        for end in (e.from_node, e.to_node):
            if end not in node_ids:
                err(w, "unknown node %r" % end)
        d = e.terminate.seconds
        if not math.isfinite(d) or d < 0:
            err(w, "duration must be >= 0 s, got %r" % d)
        elif d == 0:
            warn(w, "zero duration")
        for cid, prof in e.profiles.items():
            c = channels.get(cid)
            if c is None:
                err(w, "profile for unknown channel %r" % cid)
            elif not c.analog:
                err(w, "profile on non-analog channel %r" % cid)
            if prof not in PROFILES:
                err(w, "%s: unknown profile %r (one of %s)"
                    % (cid, prof, ", ".join(PROFILES)))
            elif prof in RAMP_PROFILES and d == 0:
                err(w, "%s: %s profile on a zero-duration edge" % (cid, prof))

    # v0 topology: a linear chain in file order.
    if not r.nodes:
        err("recipe", "no nodes (needs at least the initial idle node)")
    elif len(r.edges) != len(r.nodes) - 1:
        err("recipe", "v0 supports linear chains only: need %d edges for %d "
            "nodes, have %d" % (len(r.nodes) - 1, len(r.nodes), len(r.edges)))
    else:
        for k, e in enumerate(r.edges):
            want = (r.nodes[k].id, r.nodes[k + 1].id)
            if (e.from_node, e.to_node) != want:
                err("edge %s" % e.id, "v0 supports linear chains only: edge %d "
                    "must run %s -> %s" % (k, want[0], want[1]))

    labeled = {n.id for n in r.nodes if n.labels}
    for ly in r.layers:
        w = "layer %s" % ly.id
        if not ly.contributions:
            warn(w, "no contributions")
        for nid, sign in ly.contributions:
            if nid not in node_ids:
                err(w, "contribution from unknown node %r" % nid)
            elif nid not in labeled:
                err(w, "contribution node %r opens no nominal step (no label)" % nid)
            if sign not in (1, -1):
                err(w, "sign must be +1 or -1")
        if ly.contributions and all(s == -1 for _, s in ly.contributions):
            warn(w, "only negative contributions (etch without deposition)")
        if ly.target is not None and ly.target.thickness_nm < 0:
            err(w, "negative target thickness")

    return tuple(out)


def errors(issues: tuple[Issue, ...]) -> tuple[Issue, ...]:
    return tuple(i for i in issues if i.level == ERROR)


def format_issue(i: Issue) -> str:
    return "%s: %s: %s" % (i.level, i.where, i.message)
