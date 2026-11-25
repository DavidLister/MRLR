"""SMI IPBuilder recipe -> Recipe (pure).

SMI step model (validated against real datalogs): at step start, discrete
states switch and non-ramping analog channels jump to their target; a
LinRamp channel moves linearly from its previous value, reaching the target
at the step's end. A LinRamp on step 0 starts from the channel's idle
(pre-run) value. In graph terms: node 0 is the idle state, node k (k >= 1)
the state on arrival at step k, and edge k is step k.

Conversions: raw setpoints / SCALE_FACTOR -> engineering units; durations
ticks * tick_s -> seconds (Spec 01 §3 clock model).
"""

from __future__ import annotations

from collections.abc import Mapping

from .model import (PROFILE_LINEAR, Channel, Duration, Edge, Node, Provenance,
                    Recipe, Setpoint, frozen_map)
from .smi import LABEL_CHANNEL, SCALE_FACTOR, SmiChannelDef, SmiRecipe

SOURCE_FORMAT = "smi-ipbuilder"


def smi_to_recipe(recipe: SmiRecipe, defs: tuple[SmiChannelDef, ...], *,
                  name: str, source_name: str, tick_s: float,
                  idle: Mapping[str, float] | None = None) -> Recipe:
    """Convert a parsed .rcp with its CFG channel definitions.

    ``idle`` maps channel name -> pre-run analog value (engineering units);
    the tool files don't record idle values, so missing channels default to
    0 and the assumption is recorded in the provenance. Channels with
    neither an analog setpoint nor states (sensors) are not command
    endpoints and are dropped; the LABEL pseudo-channel becomes node labels.
    """
    if tick_s <= 0:
        raise ValueError("tick_s must be positive, got %r" % tick_s)
    if len(defs) < recipe.n_channels:
        raise ValueError("CFG defines %d channels but recipe has %d"
                         % (len(defs), recipe.n_channels))
    idle = dict(idle or {})

    pairs = tuple(zip(recipe.channels, defs))
    label_pair = next(((ch, cd) for ch, cd in pairs if cd.name == LABEL_CHANNEL),
                      None)
    cmd = tuple((ch, cd) for ch, cd in pairs
                if cd.name != LABEL_CHANNEL and (cd.ramp_no is not None or cd.states))
    dropped = tuple(cd.name for ch, cd in pairs
                    if cd.name != LABEL_CHANNEL and cd.ramp_no is None
                    and not cd.states)
    unknown_idle = sorted(set(idle) - {cd.name for _, cd in cmd
                                       if cd.ramp_no is not None})
    if unknown_idle:
        raise ValueError("idle value for unknown or non-analog channel(s): %s"
                         % ", ".join(unknown_idle))

    channels = tuple(
        Channel(id=cd.name, kind=cd.dev_type, unit=cd.unit,
                unit_provenance="inferred", analog=cd.ramp_no is not None,
                states=cd.states)
        for _, cd in cmd)

    def state_text(cd: SmiChannelDef, code: int) -> str:
        return cd.states[code] if 0 <= code < len(cd.states) else "STATE_%d" % code

    def setpoints(step: int, analog_from_idle: bool):
        return frozen_map(
            (cd.name, Setpoint(
                value=(None if cd.ramp_no is None else
                       float(idle.get(cd.name, 0.0)) if analog_from_idle else
                       ch.setpoints[step] / SCALE_FACTOR),
                state=state_text(cd, ch.state_codes[step]) if cd.states else None))
            for ch, cd in cmd)

    def label(step: int) -> str:
        if label_pair is None or step >= recipe.n_steps:
            return ""
        ch, cd = label_pair
        return state_text(cd, ch.state_codes[step])

    n = recipe.n_steps
    width = max(2, len(str(n)))
    node_ids = tuple("n%0*d" % (width, k) for k in range(n + 1))
    nodes = []
    for k in range(n + 1):
        # Node k: values reached by the end of step k-1 (idle for k = 0).
        # States switch at edge start, so node 0's states never govern any
        # time; step 0's are used (idle states aren't in the tool files).
        opens = label(k)
        labels = (opens,) if opens and (k == 0 or opens != label(k - 1)) else ()
        nodes.append(Node(id=node_ids[k],
                          setpoints=setpoints(max(k - 1, 0), analog_from_idle=k == 0),
                          labels=labels))

    edges = tuple(
        Edge(id="e%0*d" % (width, k), from_node=node_ids[k], to_node=node_ids[k + 1],
             terminate=Duration(round(recipe.durations_ticks[k] * tick_s, 6)),
             profiles=frozen_map(
                 (cd.name, PROFILE_LINEAR) for ch, cd in cmd
                 if cd.ramp_no is not None and ch.ramp_flags[k] == 1))
        for k in range(n))

    analog_ids = [cd.name for _, cd in cmd if cd.ramp_no is not None]
    defaulted = [c for c in analog_ids if c not in idle]
    assumptions = [
        "durations converted at %r s per tool tick (rounded to 1 us)" % tick_s,
        "units inferred from device type",
        "node 0 states copied from step 0 (idle states not in tool files)",
    ]
    if defaulted:
        assumptions.append("idle analog setpoint assumed 0 for %d of %d channels"
                           % (len(defaulted), len(analog_ids)))
    if dropped:
        assumptions.append("dropped %d channel(s) with no setpoint: %s"
                           % (len(dropped), ", ".join(dropped)))
    if recipe.loops:
        assumptions.append("recipe loop count %d ignored (not yet supported)"
                           % recipe.loops)

    return Recipe(
        name=name, channels=channels, nodes=tuple(nodes), edges=edges, layers=(),
        provenance=Provenance(source_format=SOURCE_FORMAT, source_name=source_name,
                              tool_tick_s=tick_s, assumptions=tuple(assumptions)))
