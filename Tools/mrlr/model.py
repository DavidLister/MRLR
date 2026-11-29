"""Recipe data structures (Spec 00), the subset implemented in format v0.

Implemented: channels, full-state nodes, T1 Duration edges with Step/Linear/SCurve
profiles, nominal-step labels, layers with targets, provenance, lineage (where each
edge came from) and opaque vendor passthrough.
Not yet: Carried values, T2-T4 terminations, loops, fork/join, `achieved`
predicates. v0 recipes are linear chains: edges[k] runs nodes[k] -> nodes[k+1].

Units: every analog setpoint is in its channel's ``unit``; every time is in
physical seconds (Spec 00 §3); thicknesses in nm. All structures are frozen;
mappings are read-only views (``frozen_map``).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

FORMAT = "mrlr-recipe"
FORMAT_VERSION = 0

PROFILE_STEP = "step"        # jump to the target at edge start, hold
PROFILE_LINEAR = "linear"    # linear from the entry value, reaching the target at edge end
PROFILE_S_CURVE = "s_curve"  # entry + (target - entry) * (6u^5 - 15u^4 + 10u^3), u = t / T: C2, no overshoot
PROFILES = (PROFILE_STEP, PROFILE_LINEAR, PROFILE_S_CURVE)
RAMP_PROFILES = (PROFILE_LINEAR, PROFILE_S_CURVE)   # reach the target at edge end (not at edge start)

UNIT_PROVENANCES = ("inferred", "confirmed")


def frozen_map(items) -> Mapping:
    """Read-only mapping preserving insertion order."""
    return MappingProxyType(dict(items))


@dataclass(frozen=True)
class Channel:
    """A command endpoint of the tool (Spec 00 §1)."""

    id: str
    kind: str                  # device type, e.g. "MFC", "TEMP"
    unit: str                  # unit of analog setpoints; "" if unitless/none
    unit_provenance: str       # "inferred" | "confirmed"
    analog: bool               # has an analog setpoint
    states: tuple[str, ...]    # discrete states; () if none


@dataclass(frozen=True)
class Setpoint:
    """One channel's commanded value in a node."""

    value: float | None        # in channel.unit; None iff channel is not analog
    state: str | None          # None iff channel has no states


@dataclass(frozen=True)
class Node:
    """Expected apparatus state on arrival (left limit), no built-in time."""

    id: str
    setpoints: Mapping[str, Setpoint]   # channel id -> setpoint, total
    labels: tuple[str, ...]             # nominal steps opened here (Spec 00 §6)


@dataclass(frozen=True)
class Duration:
    """T1 termination: the edge lasts a fixed time."""

    seconds: float


@dataclass(frozen=True)
class EdgeOrigin:
    """Where an edge was copied from (lineage, Spec 00 §8): a recipe, its content fingerprint, the edge there."""

    recipe: str                         # source recipe name
    fingerprint: str                    # source content sha256 (align.fingerprint); "" if unknown
    edge: str                           # source edge id; "" for a newly authored edge


@dataclass(frozen=True)
class Edge:
    """Transition between nodes. Discrete changes (states, Step-profile
    jumps) apply at edge start; ``profiles`` lists channels whose profile is
    not Step. ``origin`` and ``notes`` are lineage and never change what the
    edge commands. ``vendor`` is round-trip data for the vendor converter: it
    can hold commands of channels the graph does not represent (an SMI valve
    whose states the CFG does not name, unless the import is given their
    names), so it matters to the tool, but it is opaque to every other MRLR
    operation and excluded from the fingerprint, diff and lint. Name such
    states at import (state_labels) to make them graph channels."""

    id: str
    from_node: str
    to_node: str
    terminate: Duration
    profiles: Mapping[str, str]         # channel id -> profile name
    origin: EdgeOrigin | None = None    # lineage: the edge this one was copied from
    notes: tuple[str, ...] = ()         # why it differs from its origin (free text)
    vendor: str | None = None           # opaque vendor data, canonical JSON text; round-trip only


@dataclass(frozen=True)
class LayerTarget:
    thickness_nm: float                 # net, after all signed contributions
    material: str


@dataclass(frozen=True)
class Layer:
    id: str
    contributions: tuple[tuple[str, int], ...]   # (node id opening the step, ±1)
    target: LayerTarget | None


@dataclass(frozen=True)
class Provenance:
    """Where the recipe came from and what was assumed on import."""

    source_format: str                  # e.g. "smi-ipbuilder"; "" if authored
    source_name: str                    # file name as given; "" if none
    tool_tick_s: float | None           # vendor time unit in s, if converted
    assumptions: tuple[str, ...]


@dataclass(frozen=True)
class Parent:
    """A recipe this one was derived from (lineage, Spec 00 §8)."""

    recipe: str                         # name
    fingerprint: str                    # content sha256; "" if unknown
    role: str                           # free text, e.g. "base", "steps 11-24", "spliced"


@dataclass(frozen=True)
class Recipe:
    name: str
    channels: tuple[Channel, ...]
    nodes: tuple[Node, ...]
    edges: tuple[Edge, ...]
    layers: tuple[Layer, ...]
    provenance: Provenance
    parents: tuple[Parent, ...] = ()    # lineage: recipes it was derived from
    vendor: str | None = None           # opaque vendor data, canonical JSON text; round-trip only

    def channel(self, channel_id: str) -> Channel:
        for c in self.channels:
            if c.id == channel_id:
                return c
        raise KeyError(channel_id)

    def node(self, node_id: str) -> Node:
        for n in self.nodes:
            if n.id == node_id:
                return n
        raise KeyError(node_id)

    def node_index(self, node_id: str) -> int:
        for i, n in enumerate(self.nodes):
            if n.id == node_id:
                return i
        raise KeyError(node_id)

    def edge_index(self, edge_id: str) -> int:
        for i, e in enumerate(self.edges):
            if e.id == edge_id:
                return i
        raise KeyError(edge_id)


def edge_profile(edge: Edge, channel_id: str) -> str:
    return edge.profiles.get(channel_id, PROFILE_STEP)


def step_labels(r: Recipe) -> list[str]:
    """The nominal-step label in force on each edge (node k's first label opens edge k; "" before any)."""
    out, current = [], ""
    for k in range(len(r.edges)):
        if r.nodes[k].labels:
            current = r.nodes[k].labels[0]
        out.append(current)
    return out
