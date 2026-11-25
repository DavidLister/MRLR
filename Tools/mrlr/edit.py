"""Recipe edits as data (pure).

Each operation is a frozen dataclass; ``apply`` returns a new Recipe. Node
and edge references accept an id or a 0-based index. Edits don't validate
the result; callers run ``validate.check`` afterwards.

Reminder of the graph semantics: node k is the state on arrival after edge
k-1, so "the target of edge k" is node k+1.
"""

from __future__ import annotations

import dataclasses
import math
from dataclasses import dataclass

from .model import PROFILE_STEP, PROFILES, Recipe, Setpoint, frozen_map


class EditError(ValueError):
    pass


@dataclass(frozen=True)
class SetValue:
    node: str
    channel: str
    value: float          # channel unit


@dataclass(frozen=True)
class SetState:
    node: str
    channel: str
    state: str


@dataclass(frozen=True)
class SetDuration:
    edge: str
    seconds: float


@dataclass(frozen=True)
class SetProfile:
    edge: str
    channel: str
    profile: str


@dataclass(frozen=True)
class SetLabels:
    node: str
    labels: tuple[str, ...]


@dataclass(frozen=True)
class SetName:
    name: str


Op = SetValue | SetState | SetDuration | SetProfile | SetLabels | SetName


def _resolve(ids: list[str], ref: str, what: str) -> int:
    if ref in ids:
        return ids.index(ref)
    try:
        k = int(ref)
    except ValueError:
        raise EditError("no %s %r" % (what, ref)) from None
    if not 0 <= k < len(ids):
        raise EditError("%s index %d out of range (0..%d)" % (what, k, len(ids) - 1))
    return k


def _channel(r: Recipe, cid: str):
    try:
        return r.channel(cid)
    except KeyError:
        raise EditError("no channel %r" % cid) from None


def _replace_node_sp(r: Recipe, ref: str, cid: str, **change) -> Recipe:
    k = _resolve([n.id for n in r.nodes], ref, "node")
    n = r.nodes[k]
    sp = n.setpoints.get(cid, Setpoint(None, None))
    sps = dict(n.setpoints)
    sps[cid] = dataclasses.replace(sp, **change)
    nodes = list(r.nodes)
    nodes[k] = dataclasses.replace(n, setpoints=frozen_map(sps.items()))
    return dataclasses.replace(r, nodes=tuple(nodes))


def apply_op(r: Recipe, op: Op) -> Recipe:
    if isinstance(op, SetValue):
        c = _channel(r, op.channel)
        if not c.analog:
            raise EditError("channel %r has no analog setpoint" % op.channel)
        if not math.isfinite(op.value):
            raise EditError("value must be finite")
        return _replace_node_sp(r, op.node, op.channel, value=float(op.value))
    if isinstance(op, SetState):
        c = _channel(r, op.channel)
        if op.state not in c.states:
            raise EditError("channel %r has no state %r (one of %s)"
                            % (op.channel, op.state, ", ".join(c.states) or "none"))
        return _replace_node_sp(r, op.node, op.channel, state=op.state)
    if isinstance(op, SetDuration):
        if not math.isfinite(op.seconds) or op.seconds < 0:
            raise EditError("duration must be >= 0 s")
        k = _resolve([e.id for e in r.edges], op.edge, "edge")
        edges = list(r.edges)
        edges[k] = dataclasses.replace(
            edges[k], terminate=dataclasses.replace(edges[k].terminate,
                                                    seconds=float(op.seconds)))
        return dataclasses.replace(r, edges=tuple(edges))
    if isinstance(op, SetProfile):
        if op.profile not in PROFILES:
            raise EditError("unknown profile %r (one of %s)"
                            % (op.profile, ", ".join(PROFILES)))
        if not _channel(r, op.channel).analog:
            raise EditError("channel %r has no analog setpoint" % op.channel)
        k = _resolve([e.id for e in r.edges], op.edge, "edge")
        prof = {c: p for c, p in r.edges[k].profiles.items() if c != op.channel}
        if op.profile != PROFILE_STEP:
            prof[op.channel] = op.profile
        # Keep channel order for canonical output.
        order = [c.id for c in r.channels]
        prof = sorted(prof.items(), key=lambda kv: order.index(kv[0])
                      if kv[0] in order else len(order))
        edges = list(r.edges)
        edges[k] = dataclasses.replace(edges[k], profiles=frozen_map(prof))
        return dataclasses.replace(r, edges=tuple(edges))
    if isinstance(op, SetLabels):
        k = _resolve([n.id for n in r.nodes], op.node, "node")
        nodes = list(r.nodes)
        nodes[k] = dataclasses.replace(nodes[k], labels=tuple(op.labels))
        return dataclasses.replace(r, nodes=tuple(nodes))
    if isinstance(op, SetName):
        return dataclasses.replace(r, name=op.name)
    raise TypeError(op)


def apply(r: Recipe, ops) -> Recipe:
    for op in ops:
        r = apply_op(r, op)
    return r
