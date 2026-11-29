"""Recipes as sequences of steps: take steps from recipes, change them, join them (pure).

A **Step** is the unit people copy between recipes: one edge (duration, profiles, termination) and the node it
drives to, with the nominal-step label in force. ``steps(r)`` cuts a linear v0 recipe into Steps, each stamped
with its origin (recipe name, content fingerprint, edge id), so a recipe built from them records its lineage
edge by edge. ``build`` joins Steps into a recipe: node 0 is the given initial state, node k+1 the target of
step k, and a label opens on the node where it changes.

Caution when joining: Linear and S-curve profiles start from the *entry* value, which is the previous step's
target. A step moved next to a different neighbour ramps from a different value; ``entry_changes`` lists where
that happens so a builder can decide.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from .align import fingerprint
from .model import (RAMP_PROFILES, Duration, Edge, EdgeOrigin, Node, Parent, Provenance, Recipe,
                    Setpoint, frozen_map)


@dataclass(frozen=True)
class Step:
    label: str                          # nominal step in force during the edge
    seconds: float                      # T1 duration (s)
    profiles: Mapping[str, str]         # channel -> non-Step profile
    target: Mapping[str, Setpoint]      # the node reached at the edge's end (full state)
    origin: EdgeOrigin | None = None
    notes: tuple[str, ...] = ()
    vendor: str | None = None


def step_labels(r: Recipe) -> list[str]:
    """The label in force on each edge (node k's label opens edge k)."""
    out, current = [], ""
    for k in range(len(r.edges)):
        if r.nodes[k].labels:
            current = r.nodes[k].labels[0]
        out.append(current)
    return out


def steps(r: Recipe, *, stamp_origin: bool = True) -> tuple[Step, ...]:
    """All steps of a recipe. With stamp_origin, each step's origin is this recipe (its immediate source);
    otherwise existing origins are kept (to carry an older lineage forward unchanged)."""
    fp = fingerprint(r) if stamp_origin else ""
    labels = step_labels(r)
    out = []
    for k, e in enumerate(r.edges):
        origin = EdgeOrigin(recipe=r.name, fingerprint=fp, edge=e.id) if stamp_origin else e.origin
        out.append(Step(label=labels[k], seconds=e.terminate.seconds, profiles=e.profiles,
                        target=r.nodes[k + 1].setpoints, origin=origin, notes=() if stamp_origin else e.notes,
                        vendor=e.vendor))
    return tuple(out)


def take(r: Recipe, first: int, last: int) -> tuple[Step, ...]:
    """Steps first..last, 1-based and inclusive, as a tool numbers them (step k is edge k-1)."""
    n = len(r.edges)
    if not 1 <= first <= last <= n:
        raise ValueError("%s: steps %d-%d out of range 1-%d" % (r.name, first, last, n))
    return steps(r)[first - 1:last]


def modify(step: Step, *, values: Mapping[str, float] | None = None, states: Mapping[str, str] | None = None,
           profiles: Mapping[str, str] | None = None, seconds: float | None = None, label: str | None = None,
           note: str | None = None, new: bool = False) -> Step:
    """A changed copy of a step. ``profiles`` maps channel -> "step" | "linear" | "s_curve". ``note`` says why
    (kept with the step: the lineage records what changed and the reason). ``new`` marks an authored step: its
    origin becomes (source recipe, "", "") so it is not mistaken for a copy."""
    target = dict(step.target)
    for cid, v in (values or {}).items():
        if cid not in target:
            raise KeyError("no channel %r" % cid)
        target[cid] = dataclasses.replace(target[cid], value=float(v))
    for cid, s in (states or {}).items():
        if cid not in target:
            raise KeyError("no channel %r" % cid)
        target[cid] = dataclasses.replace(target[cid], state=s)
    prof = dict(step.profiles)
    for cid, p in (profiles or {}).items():
        if p == "step":
            prof.pop(cid, None)
        else:
            prof[cid] = p
    origin = step.origin
    if new:
        origin = EdgeOrigin(recipe=step.origin.recipe if step.origin else "", fingerprint="", edge="")
    return dataclasses.replace(
        step, target=frozen_map(target.items()), profiles=frozen_map(prof.items()),
        seconds=step.seconds if seconds is None else float(seconds),
        label=step.label if label is None else label,
        notes=step.notes + ((note,) if note else ()), origin=origin)


def entry_changes(prev_targets: Sequence[Mapping[str, Setpoint]], new_steps: Sequence[Step]) -> list[tuple[int, str, float, float]]:
    """Ramps whose start value differs from where they started in their source recipe: (step index, channel,
    source entry value, new entry value). ``prev_targets[k]`` is the source recipe's entry node of step k
    (None for authored steps); compare with the previous step in ``new_steps``."""
    out = []
    for k, st in enumerate(new_steps):
        if k == 0 or prev_targets[k] is None:
            continue
        for cid, prof in st.profiles.items():
            if prof not in RAMP_PROFILES:
                continue
            was = prev_targets[k][cid].value
            now = new_steps[k - 1].target[cid].value
            if was != now:
                out.append((k, cid, was, now))
    return out


def build(name: str, template: Recipe, initial: Mapping[str, Setpoint], new_steps: Iterable[Step], *,
          parents: Sequence[Parent] = (), provenance: Provenance | None = None,
          vendor: str | None = None) -> Recipe:
    """Join steps into a linear recipe with ``template``'s channels. Every step must cover exactly those
    channels (steps from recipes of another tool configuration are refused)."""
    new_steps = tuple(new_steps)
    if not new_steps:
        raise ValueError("no steps")
    ids = [c.id for c in template.channels]
    for k, st in enumerate(new_steps):
        if list(st.target) != ids and set(st.target) != set(ids):
            raise ValueError("step %d covers other channels than the template" % (k + 1))
    width = max(2, len(str(len(new_steps))))
    node_ids = ["n%0*d" % (width, k) for k in range(len(new_steps) + 1)]
    labels = [()] * (len(new_steps) + 1)
    for k, st in enumerate(new_steps):
        if st.label and (k == 0 or new_steps[k - 1].label != st.label):
            labels[k] = (st.label,)
    order = {cid: i for i, cid in enumerate(ids)}
    nodes = [Node(id=node_ids[0], setpoints=frozen_map((cid, initial[cid]) for cid in ids), labels=labels[0])]
    for k, st in enumerate(new_steps):
        nodes.append(Node(id=node_ids[k + 1], setpoints=frozen_map((cid, st.target[cid]) for cid in ids),
                          labels=labels[k + 1]))
    edges = [Edge(id="e%0*d" % (width, k), from_node=node_ids[k], to_node=node_ids[k + 1],
                  terminate=Duration(st.seconds),
                  profiles=frozen_map(sorted(st.profiles.items(), key=lambda kv: order[kv[0]])),
                  origin=st.origin, notes=st.notes, vendor=st.vendor)
             for k, st in enumerate(new_steps)]
    if provenance is None:
        provenance = Provenance(source_format="", source_name="", tool_tick_s=template.provenance.tool_tick_s,
                                assumptions=())
    return Recipe(name=name, channels=template.channels, nodes=tuple(nodes), edges=tuple(edges), layers=(),
                  provenance=provenance, parents=tuple(parents), vendor=vendor)


def parent(r: Recipe, role: str) -> Parent:
    return Parent(recipe=r.name, fingerprint=fingerprint(r), role=role)
