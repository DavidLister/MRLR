"""Recipe data structures (Spec 00), the subset implemented in format v0.

Implemented: channels, full-state nodes, T1 Duration edges with Step/Linear
profiles, nominal-step labels, layers with targets, provenance.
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

PROFILE_STEP = "step"      # jump to the target at edge start, hold
PROFILE_LINEAR = "linear"  # linear from the entry value, reaching the target at edge end
PROFILES = (PROFILE_STEP, PROFILE_LINEAR)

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
class Edge:
    """Transition between nodes. Discrete changes (states, Step-profile
    jumps) apply at edge start; ``profiles`` lists channels whose profile is
    not Step."""

    id: str
    from_node: str
    to_node: str
    terminate: Duration
    profiles: Mapping[str, str]         # channel id -> profile name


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
class Recipe:
    name: str
    channels: tuple[Channel, ...]
    nodes: tuple[Node, ...]
    edges: tuple[Edge, ...]
    layers: tuple[Layer, ...]
    provenance: Provenance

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
