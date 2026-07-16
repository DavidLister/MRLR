"""Pure projections: SMI structures -> RecipeGraph -> Timeline (Spec 00 §8).

Physics of the SMI step model (validated against real datalogs by the
reference simulator): at step start, discrete states switch and non-ramping
analog channels jump to their target; a ramping channel moves linearly from
its previous end value, reaching the target on the step's last second. In
graph terms: node_k is the state on arrival (left limit), edge_k applies the
discrete/step changes at its start and ramps across its duration.
"""

from __future__ import annotations

from model import (RAMP_LINEAR, RAMP_STEP, AnalogTrace, Channel, Edge, Node,
                   RecipeGraph, StateSpan, StateTrace, StepSpan, Timeline)
from smi import LABEL_CHANNEL, SCALE_FACTOR, SmiChannelDef, SmiRecipe


def smi_to_graph(recipe: SmiRecipe, defs: tuple[SmiChannelDef, ...],
                 name: str) -> RecipeGraph:
    """Project an SMI step-list recipe onto the Spec-00 graph.

    n steps -> n+1 nodes and n edges. The LABEL pseudo-channel becomes node
    labels (nominal steps), not a graph channel. Raw setpoints become
    engineering units here (raw / SCALE_FACTOR).
    """
    if len(defs) < recipe.n_channels:
        raise ValueError("CFG defines %d channels but recipe has %d"
                         % (len(defs), recipe.n_channels))

    pairs = [(ch, cd) for ch, cd in zip(recipe.channels, defs)
             if cd.name != LABEL_CHANNEL]
    label_pairs = [(ch, cd) for ch, cd in zip(recipe.channels, defs)
                   if cd.name == LABEL_CHANNEL]

    channels = tuple(
        Channel(id=cd.name, kind=cd.dev_type, unit=cd.unit, states=cd.states,
                is_analog=cd.ramp_no is not None)
        for _, cd in pairs)

    def analog_at(step: int) -> tuple[float | None, ...]:
        return tuple(
            ch.setpoints[step] / SCALE_FACTOR if cd.ramp_no is not None else None
            for ch, cd in pairs)

    def states_at(step: int) -> tuple[int | None, ...]:
        return tuple(
            ch.state_codes[step] if cd.states else None
            for ch, cd in pairs)

    def label_at(step: int) -> str:
        if not label_pairs:
            return ""
        ch, cd = label_pairs[0]
        code = ch.state_codes[step]
        if 0 <= code < len(cd.states):
            return cd.states[code]
        return "STATE_%d" % code

    n = recipe.n_steps
    nodes = []
    for k in range(n + 1):
        # Left limit: values reached by the end of step k-1 (step 0 for node 0).
        prev = max(k - 1, 0)
        opens = label_at(k) if k < n else ""
        labels = (opens,) if opens and (k == 0 or opens != label_at(k - 1)) else ()
        nodes.append(Node(
            id="n%02d" % k, analog=analog_at(prev), state=states_at(prev),
            labels=labels))

    edges = tuple(
        Edge(from_node=k, to_node=k + 1,
             duration_s=float(recipe.durations_s[k]),
             ramps=tuple(
                 (RAMP_LINEAR if ch.ramp_flags[k] == 1 and k > 0 else RAMP_STEP)
                 if cd.ramp_no is not None else None
                 for ch, cd in pairs))
        for k in range(n))

    return RecipeGraph(name=name, channels=channels, nodes=tuple(nodes),
                       edges=edges)


def expect(graph: RecipeGraph) -> Timeline:
    """RecipeGraph -> Timeline under the trivial tool model (R == S, no lag)."""
    starts = [0.0]
    for e in graph.edges:
        starts.append(starts[-1] + e.duration_s)
    duration = starts[-1]

    spans = []
    label = ""
    for k, e in enumerate(graph.edges):
        entry = graph.nodes[e.from_node]
        label = entry.labels[0] if entry.labels else label
        spans.append(StepSpan(edge_index=k, t0=starts[k], t1=starts[k + 1],
                              label=label))

    analog_traces = []
    for i, ch in enumerate(graph.channels):
        if not ch.is_analog:
            continue
        times = [0.0]
        values = [graph.nodes[0].analog[i]]
        for k, e in enumerate(graph.edges):
            target = graph.nodes[e.to_node].analog[i]
            if e.ramps[i] == RAMP_LINEAR:
                times.append(starts[k + 1])       # linear from previous point
                values.append(target)
            else:
                if target != values[-1]:          # jump at edge start
                    times.append(starts[k])
                    values.append(target)
                times.append(starts[k + 1])       # hold to edge end
                values.append(target)
        analog_traces.append(AnalogTrace(
            channel=ch, times=tuple(times), values=tuple(values)))

    state_traces = []
    for i, ch in enumerate(graph.channels):
        if not ch.states:
            continue
        spans_i: list[StateSpan] = []
        for k, e in enumerate(graph.edges):
            # State during step k switches at edge start: it's the *to* node's
            # left-limit state (states of step k).
            code = graph.nodes[e.to_node].state[i]
            text = ch.state_text(code) if code is not None else ""
            if spans_i and spans_i[-1].text == text:
                spans_i[-1] = StateSpan(spans_i[-1].t0, starts[k + 1], text)
            else:
                spans_i.append(StateSpan(starts[k], starts[k + 1], text))
        state_traces.append(StateTrace(channel=ch, spans=tuple(spans_i)))

    return Timeline(name=graph.name, duration_s=duration, spans=tuple(spans),
                    analog=tuple(analog_traces), states=tuple(state_traces))


def sample_analog(trace: AnalogTrace, t: float) -> float:
    """Value of a piecewise-linear trace at time t (clamped to the ends)."""
    times, values = trace.times, trace.values
    if t <= times[0]:
        return values[0]
    for j in range(1, len(times)):
        if t <= times[j]:
            t0, t1 = times[j - 1], times[j]
            if t1 == t0:
                return values[j]
            f = (t - t0) / (t1 - t0)
            return values[j - 1] + (values[j] - values[j - 1]) * f
    return values[-1]


def align_rows(layers: tuple[int, ...], timeline: Timeline) -> tuple[
        tuple[int, ...], tuple[float, ...]]:
    """Map datalog rows onto recipe time: (kept row indices, recipe times).

    Real logs run at exactly the nominal pace but drop occasional rows
    (verified: per-step row counts equal nominal durations), so recipe time
    for a row is its step start plus its within-step row index — wall-clock
    timestamps are NOT used. Leading rows with a stale layer from the previous
    run are dropped, as are rows beyond a step's nominal duration.
    """
    kept: list[int] = []
    times: list[float] = []
    seen_start = False
    step_rows = 0
    prev_layer = None
    for r, layer in enumerate(layers):
        if not seen_start:
            if layer != 1:
                continue
            seen_start = True
        k = layer - 1
        if k >= len(timeline.spans):
            continue
        step_rows = step_rows + 1 if layer == prev_layer else 0
        prev_layer = layer
        span = timeline.spans[k]
        t = span.t0 + step_rows
        if t >= span.t1:
            continue
        kept.append(r)
        times.append(t)
    return tuple(kept), tuple(times)


def state_at(trace: StateTrace, t: float) -> str:
    for s in trace.spans:
        if s.t0 <= t < s.t1:
            return s.text
    return trace.spans[-1].text if trace.spans else ""
