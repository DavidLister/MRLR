"""Spec-00 recipe-graph data structures, restricted to what SMI recipes express.

SMI recipes are a linear chain: every edge is T1 Duration-terminated, there are
no forks/joins and no conditional terminations. Structures follow
``Specs/00-RecipeGraph.md``:

- a Node is a full expected apparatus state with no built-in time
- an Edge carries the transition: per-channel ramp policy, discrete state
  changes (implicit as the diff between its endpoint nodes, applied at edge
  start), and a duration

Node channel values are aligned by position with ``RecipeGraph.channels``.
All structures are frozen; all values are engineering units (unit on Channel).
"""

from __future__ import annotations

from dataclasses import dataclass

RAMP_STEP = "step"      # jump to target at edge start, hold
RAMP_LINEAR = "linear"  # linear in setpoint from edge start value to target


@dataclass(frozen=True)
class Channel:
    """One controllable quantity of the tool (Spec 00 §1)."""

    id: str                    # tool-scoped name, e.g. "TMGa_MFC"
    kind: str                  # device type from the machine config, e.g. "MFC"
    unit: str                  # engineering unit, e.g. "sccm"; "" if unitless
    states: tuple[str, ...]    # discrete state labels, index == state code
    is_analog: bool            # has a rampable analog setpoint

    def state_text(self, code: int) -> str:
        if 0 <= code < len(self.states):
            return self.states[code]
        return "STATE_%d" % code


@dataclass(frozen=True)
class Node:
    """Expected apparatus state; values are the left limit (state on arrival).

    ``analog[i]``/``state[i]`` correspond to ``RecipeGraph.channels[i]``;
    None where the channel has no analog value / no state enum.
    """

    id: str
    analog: tuple[float | None, ...]
    state: tuple[int | None, ...]
    labels: tuple[str, ...]    # nominal-step labels opened on arrival here


@dataclass(frozen=True)
class Edge:
    """Transition between two nodes, T1 Duration-terminated (Spec 00 §3).

    Discrete state changes are the diff node[from].state -> node[to].state,
    applied at edge start. ``ramps[i]`` is RAMP_STEP or RAMP_LINEAR for analog
    channels, None otherwise.
    """

    from_node: int
    to_node: int
    duration_s: float
    ramps: tuple[str | None, ...]


@dataclass(frozen=True)
class RecipeGraph:
    name: str
    channels: tuple[Channel, ...]
    nodes: tuple[Node, ...]
    edges: tuple[Edge, ...]


# --------------------------------------------------------------------------- #
# Timeline: the `expect` projection target (Spec 00 §8), trivial tool model
# (readback == setpoint, zero lag) since only setpoints are known here.
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class StepSpan:
    """One edge's span on the time axis."""

    edge_index: int
    t0: float
    t1: float
    label: str                 # nominal-step label active during the span


@dataclass(frozen=True)
class AnalogTrace:
    """Piecewise-linear setpoint trajectory: value is linear between breakpoints."""

    channel: Channel
    times: tuple[float, ...]
    values: tuple[float, ...]


@dataclass(frozen=True)
class StateSpan:
    t0: float
    t1: float
    text: str


@dataclass(frozen=True)
class StateTrace:
    channel: Channel
    spans: tuple[StateSpan, ...]


@dataclass(frozen=True)
class Timeline:
    name: str
    duration_s: float
    spans: tuple[StepSpan, ...]
    analog: tuple[AnalogTrace, ...]
    states: tuple[StateTrace, ...]
