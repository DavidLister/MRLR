"""SMI IPBuilder recipe -> Recipe (pure).

SMI step model (validated against real datalogs): at step start, discrete
states switch and non-ramping analog channels jump to their target; a
LinRamp channel moves linearly from its previous value, reaching the target
at the step's end. A LinRamp on step 0 starts from the channel's idle
(pre-run) value. In graph terms: node 0 is the idle state, node k (k >= 1)
the state on arrival at step k, and edge k is step k.

Conversions: raw setpoints / SCALE_FACTOR -> engineering units; durations
ticks * tick_s -> seconds (Spec 01 §3 clock model).

Lossless option (``keep_vendor``): what the graph cannot hold -- block ids and
enable flags, the loop count, and per step every raw field no channel
represents (sensor channels, state codes of channels whose states the CFG
does not name, the setpoints of state-only channels and of off-canvas analog
channels, which export_smi always writes from vendor data) -- goes into the
recipe's and edges' opaque ``vendor`` data, so export_smi can rebuild the
file byte for byte. ``state_labels`` names the states of channels the CFG
leaves unnamed (a tool profile's knowledge, not the CFG's), which makes them
state channels. ``off_canvas_at_idle``: a channel with block id 0 is not on
IPBuilder's canvas and the tool holds it at idle; with idle values given, its
analog setpoints become those (the file's numbers are kept in vendor data).
"""

from __future__ import annotations

import dataclasses

from collections.abc import Mapping

from .codec import canonical_vendor
from .model import (PROFILE_LINEAR, Channel, Duration, Edge, Node, Provenance,
                    Recipe, Setpoint, frozen_map)
from .smi import LABEL_CHANNEL, SCALE_FACTOR, SmiChannelDef, SmiRecipe

SOURCE_FORMAT = "smi-ipbuilder"


def apply_state_labels(defs: tuple[SmiChannelDef, ...],
                       state_labels: Mapping[str, tuple[str, ...]] | None) -> tuple[SmiChannelDef, ...]:
    """CFG defs with state names added for channels the CFG leaves unnamed (refuses to rename named states)."""
    if not state_labels:
        return defs
    by_name = {cd.name: cd for cd in defs}
    unknown = sorted(set(state_labels) - set(by_name))
    if unknown:
        raise ValueError("state labels for unknown channel(s): %s" % ", ".join(unknown))
    out = []
    for cd in defs:
        labels = state_labels.get(cd.name)
        if labels is None:
            out.append(cd)
            continue
        if cd.states:
            raise ValueError("%s: the CFG already names its states %s" % (cd.name, cd.states))
        out.append(dataclasses.replace(cd, states=tuple(labels)))
    return tuple(out)


def _unrepresented(cd: SmiChannelDef, analog_from_vendor: bool) -> tuple[bool, bool, bool]:
    """Which of (setpoint, ramp flag, state code) of this channel the graph does not hold."""
    if cd.name == LABEL_CHANNEL:
        return True, True, False
    analog = cd.ramp_no is not None
    return (not analog or analog_from_vendor), (not analog), (not cd.states)


def smi_to_recipe(recipe: SmiRecipe, defs: tuple[SmiChannelDef, ...], *,
                  name: str, source_name: str, tick_s: float,
                  idle: Mapping[str, float] | None = None,
                  state_labels: Mapping[str, tuple[str, ...]] | None = None,
                  off_canvas_at_idle: bool = False,
                  keep_vendor: bool = False) -> Recipe:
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
    defs = apply_state_labels(defs, state_labels)
    idle = dict(idle or {})
    off_canvas = {cd.name for ch, cd in zip(recipe.channels, defs) if ch.block_id == 0}
    at_idle = {n for n in off_canvas if off_canvas_at_idle and
               next(cd for cd in defs if cd.name == n).ramp_no is not None}
    missing_idle = sorted(at_idle - set(idle))
    if missing_idle:
        raise ValueError("off_canvas_at_idle needs idle values for: %s" % ", ".join(missing_idle))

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
                       float(idle.get(cd.name, 0.0)) if analog_from_idle or cd.name in at_idle else
                       ch.setpoints[step] / SCALE_FACTOR),
                state=state_text(cd, ch.state_codes[step]) if cd.states else None))
            for ch, cd in cmd)

    def edge_vendor(step: int) -> str | None:
        if not keep_vendor:
            return None
        raw = {}
        for ch, cd in pairs:
            # an off-canvas analog channel's file numbers are written back from vendor data (export_smi), so keep
            # them whether or not the graph holds its idle value instead
            sp_u, rp_u, code_u = _unrepresented(cd, cd.name in at_idle or ch.block_id == 0)
            fields = [ch.setpoints[step] if sp_u else None, ch.ramp_flags[step] if rp_u else None,
                      ch.state_codes[step] if code_u else None]
            if any(f not in (None, 0) for f in fields):
                raw[cd.name] = fields
        return canonical_vendor({"raw": raw})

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
                 if cd.ramp_no is not None and ch.ramp_flags[k] == 1),
             vendor=edge_vendor(k))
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
    if at_idle:
        assumptions.append("%d off-canvas analog channel(s) (block id 0) set to their idle values: %s"
                           % (len(at_idle), ", ".join(sorted(at_idle))))
    if state_labels:
        assumptions.append("state names supplied for channel(s) the CFG leaves unnamed: %s"
                           % ", ".join(sorted(state_labels)))
    vendor = None
    if keep_vendor:
        vendor = canonical_vendor({
            "format": SOURCE_FORMAT, "loops": recipe.loops, "n_channels": recipe.n_channels,
            "blocks": [[k, cd.name, ch.block_id, ch.enabled] for k, (ch, cd) in enumerate(pairs)],
            "state_labels": {k: list(v) for k, v in sorted((state_labels or {}).items())}})

    return Recipe(
        name=name, channels=channels, nodes=tuple(nodes), edges=edges, layers=(),
        provenance=Provenance(source_format=SOURCE_FORMAT, source_name=source_name,
                              tool_tick_s=tick_s, assumptions=tuple(assumptions)),
        vendor=vendor)
