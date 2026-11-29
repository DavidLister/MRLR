"""`expect` (Spec 00 §8) under the trivial tool model, plus sampling (pure).

The trivial model has readback == setpoint with no lag, so the timeline is
the commanded setpoint trajectory S(t). Times are seconds from the start of
edge 0. Sampling is right-continuous: at an edge boundary, the jumps and
state switches of the edge starting there have already happened.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from .model import PROFILE_S_CURVE, RAMP_PROFILES, Recipe, Setpoint, edge_profile, frozen_map
from .validate import errors, check


@dataclass(frozen=True)
class Span:
    edge_id: str
    t0_s: float
    t1_s: float
    label: str                 # nominal step active during the edge


def s_curve(u: float) -> float:
    """The S-curve profile's shape (Spec 00 §3): 6u^5 - 15u^4 + 10u^3 on [0, 1]. Value, slope and curvature
    match a hold at both ends (s(0) = 0, s(1) = 1, s' = s'' = 0 there), so the setpoint is C2 and never
    overshoots."""
    return u * u * u * (10.0 + u * (-15.0 + 6.0 * u))


@dataclass(frozen=True)
class AnalogTrace:
    """Piecewise linear or S-curve; a repeated time is a jump (later value wins).

    ``shapes[j]`` is the segment from times_s[j] to times_s[j + 1]: "linear" or "s_curve". Empty means all
    linear (traces built before S-curves existed)."""

    times_s: tuple[float, ...]
    values: tuple[float, ...]  # channel unit
    shapes: tuple[str, ...] = ()


@dataclass(frozen=True)
class StateTrace:
    """Piecewise constant: states[j] holds on [times_s[j], times_s[j+1])."""

    times_s: tuple[float, ...]
    states: tuple[str, ...]


@dataclass(frozen=True)
class Timeline:
    duration_s: float
    spans: tuple[Span, ...]
    analog: Mapping[str, AnalogTrace]
    states: Mapping[str, StateTrace]


def expect(r: Recipe) -> Timeline:
    """Recipe -> expected setpoint timeline. Raises ValueError if the recipe
    has validation errors."""
    errs = errors(check(r))
    if errs:
        raise ValueError("recipe has %d validation error(s); first: %s: %s"
                         % (len(errs), errs[0].where, errs[0].message))

    starts = [0.0]
    for e in r.edges:
        starts.append(starts[-1] + e.terminate.seconds)

    spans = []
    label = ""
    for k, e in enumerate(r.edges):
        entry = r.nodes[k]
        label = entry.labels[0] if entry.labels else label
        spans.append(Span(e.id, starts[k], starts[k + 1], label))

    analog = {}
    for c in r.channels:
        if not c.analog:
            continue
        times = [0.0]
        values = [r.nodes[0].setpoints[c.id].value]
        shapes: list[str] = []
        for k, e in enumerate(r.edges):
            target = r.nodes[k + 1].setpoints[c.id].value
            profile = edge_profile(e, c.id)
            if profile in RAMP_PROFILES:
                times.append(starts[k + 1])
                values.append(target)
                shapes.append("s_curve" if profile == PROFILE_S_CURVE else "linear")
            else:
                if target != values[-1]:
                    times.append(starts[k])
                    values.append(target)
                    shapes.append("linear")      # zero-length segment: the jump
                times.append(starts[k + 1])
                values.append(target)
                shapes.append("linear")
        analog[c.id] = AnalogTrace(tuple(times), tuple(values), tuple(shapes))

    states = {}
    for c in r.channels:
        if not c.states:
            continue
        times: list[float] = []
        sts: list[str] = []
        for k in range(len(r.edges)):
            # During edge k the state is the to-node's (switch at edge start).
            s = r.nodes[k + 1].setpoints[c.id].state
            if not sts or sts[-1] != s:
                times.append(starts[k])
                sts.append(s)
        if not sts:  # no edges: the initial node's state
            times, sts = [0.0], [r.nodes[0].setpoints[c.id].state]
        states[c.id] = StateTrace(tuple(times), tuple(sts))

    return Timeline(duration_s=starts[-1], spans=tuple(spans),
                    analog=frozen_map(analog.items()),
                    states=frozen_map(states.items()))


def _last_at_or_before(times: tuple[float, ...], t: float) -> int:
    j = 0
    for i, ti in enumerate(times):
        if ti <= t:
            j = i
        else:
            break
    return j


def sample_analog(tr: AnalogTrace, t: float) -> float:
    if t < tr.times_s[0]:
        return tr.values[0]
    j = _last_at_or_before(tr.times_s, t)
    if j == len(tr.times_s) - 1:
        return tr.values[j]
    t0, t1 = tr.times_s[j], tr.times_s[j + 1]
    v0, v1 = tr.values[j], tr.values[j + 1]
    u = (t - t0) / (t1 - t0)
    if tr.shapes and tr.shapes[j] == PROFILE_S_CURVE:
        u = s_curve(u)
    return v0 + (v1 - v0) * u


def sample_state(tr: StateTrace, t: float) -> str:
    return tr.states[_last_at_or_before(tr.times_s, t)]


def span_at(tl: Timeline, t: float) -> Span | None:
    """The edge active at t (right-continuous; the last edge at t = end)."""
    for s in tl.spans:
        if s.t0_s <= t < s.t1_s:
            return s
    return tl.spans[-1] if tl.spans and t == tl.duration_s else None


def sample(r: Recipe, tl: Timeline, t: float) -> Mapping[str, Setpoint]:
    """All channels' commanded setpoints at time t (s)."""
    return frozen_map(
        (c.id, Setpoint(
            value=sample_analog(tl.analog[c.id], t) if c.analog else None,
            state=sample_state(tl.states[c.id], t) if c.states else None))
        for c in r.channels)
