"""`align` and `match` v0 (Spec 00 §8): a RunLog against a recipe, by the position channel (tier 1 only).

align(log, recipe, view, tol) -> RealizedRecipe
    The run starts at the first RUN segment (an earlier stale row and idle are outside it). Segment (step k, pass 0)
    maps to edge k-1; the map is monotone by construction. A step going backwards, a loop pass > 0 (loops are not in
    format v0) or a step beyond the recipe is an Unmodeled interval, recorded and never force-fitted. Per edge:
    realized duration (RUN ticks; PAUSE apart), per-channel residuals (command echo vs commanded target: the held
    mode for Step profiles, the last value for Linear), readback statistics, and discrete-state agreement through
    the SystemView's route rules (or a transition check when there are none). Skipped edges and live edits are
    flagged; the next edge's entry is the logged value (Carried, break case 14).

match(log, candidates, view, tol) -> MatchResult
    Candidates are grouped by content fingerprint (identical copies are one candidate with several names), filtered
    by step count, aligned, and scored as weighted agreement. 'identified' needs score >= 0.99, a margin >= 0.01 over
    the next group and >= 60 checks; fewer checks is 'insufficient' whatever the score. Two candidates that differ
    only in discrete states can't be told apart without route rules: they come back 'ambiguous' with `differs_in`.

Thresholds and weights are parameters, empirical from one tool (an index of ~800 runs); see Brainstorming 03.
Confidence is the agreement fraction and the check counts, not a probability.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from .codec import recipe_to_obj
from .model import PROFILE_S_CURVE, RAMP_PROFILES, Recipe, edge_profile, frozen_map
from .timeline import s_curve
from .runlog import RunLog, Segment, pattern_fraction
from .system import SystemView

ACTIVE_STATES = ("RUN", "PAUSE")


@dataclass(frozen=True)
class Tolerances:
    duration_ticks: float = 3.0        # absolute floor, ticks
    duration_rel: float = 0.02
    analog_abs: float = 0.15           # absolute floor, channel unit (per-channel floors come later)
    analog_rel: float = 0.005
    state_weight: float = 3.0          # a route-rule check counts as 3 analog checks
    min_checks: int = 60
    identify_score: float = 0.99      # 0.97 let near-copies be 'identified' when the true recipe was absent
                                      # (negative control); 0.99 cuts that sharply for a small loss of true matches
    identify_margin: float = 0.01
    probable_score: float = 0.85


@dataclass(frozen=True)
class ChannelResidual:
    target: float
    realized: float | None             # None: no binding / not logged
    entry: float | None
    exit: float | None
    residual: float | None
    ok: bool | None                    # None: unchecked
    basis: str                         # hold_mode | ramp_last | unchecked
    live_edit: bool
    driven: bool                       # the recipe moves this channel away from 0 somewhere
    readback: Mapping[str, float] | None


@dataclass(frozen=True)
class StateCheck:
    expected_state: str | None
    agree_fraction: float | None
    ok: bool | None
    basis: str                         # route_rule | transition | unchecked


@dataclass(frozen=True)
class RealizedEdge:
    edge_id: str
    status: str                        # reached | skipped | not_reached
    run_s: float
    pause_s: float
    expected_s: float
    duration_ok: bool | None           # None for the last reached edge (the log may end inside it) and unreached
    flags: tuple[str, ...]             # paused, ended_early, overran, live_edit, recipe_mismatch, looped, last_reached
    channels: Mapping[str, ChannelResidual]
    states: Mapping[str, StateCheck]
    repeats: int = 0                   # extra loop passes over this edge (loops can live outside the recipe file)
    repeat_s: float = 0.0              # RUN seconds of those passes


@dataclass(frozen=True)
class Unmodeled:
    row0: int
    n_rows: int
    reason: str


@dataclass(frozen=True)
class Checks:
    n: float                           # weighted
    ok: float
    n_duration: int
    n_analog: int
    n_state: int


@dataclass(frozen=True)
class RealizedRecipe:
    recipe: Mapping[str, str]          # name, content_sha256
    log: Mapping[str, object]          # source name, sha256
    tier: str                          # "position"
    status: str                        # aligned | step_count_mismatch | no_run
    start_row: int | None
    end_row: int | None
    edges: tuple[RealizedEdge, ...]
    unmodeled: tuple[Unmodeled, ...]
    checks: Checks
    completed: bool
    score: float | None                # weighted agreement fraction
    warnings: tuple[str, ...] = ()


def fingerprint(recipe: Recipe) -> str:
    """Content hash of what a run can reveal: the recipe minus its name and provenance."""
    obj = recipe_to_obj(recipe)
    # Lineage and vendor passthrough say where a recipe came from, not what it commands.
    for key in ("name", "provenance", "parents", "vendor"):
        obj.pop(key, None)
    for e in obj["edges"]:
        for key in ("origin", "notes", "vendor"):
            e.pop(key, None)
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def _within(x: float, target: float, abs_: float, rel: float) -> bool:
    return abs(x - target) <= max(abs_, rel * abs(target))


def _run_total_steps(log: RunLog) -> int | None:
    counts: dict[int, int] = {}
    for s in log.segments:
        if s.state in ACTIVE_STATES and s.total_steps:
            counts[s.total_steps] = counts.get(s.total_steps, 0) + s.n_rows
    return max(counts.items(), key=lambda kv: kv[1])[0] if counts else None


def _dominant(seg: Segment) -> str | None:
    return seg.dout[0][0] if seg.dout else None


def align(log: RunLog, recipe: Recipe, view: SystemView, tol: Tolerances = Tolerances()) -> RealizedRecipe:
    tick = log.clock.tick_s
    n_edges = len(recipe.edges)
    ref_r = frozen_map({"name": recipe.name, "content_sha256": fingerprint(recipe)})
    ref_l = frozen_map({"name": log.source.name, "sha256": log.source.sha256})
    segs = list(log.segments[1:] if log.stale_first_row else log.segments)
    first_run = next((i for i, s in enumerate(segs) if s.state == "RUN"), None)
    empty = Checks(0, 0, 0, 0, 0)
    if len(log.segments) == 1 and log.segments[0].n_rows <= 1:
        first_run = None  # a one-row log is the previous run's last state, not a run (red team 2026-11-27)
    if first_run is None or sum(s.n_rows for s in segs[first_run:] if s.state == "RUN") < 2:
        return RealizedRecipe(ref_r, ref_l, "position", "no_run", None, None, (), (), empty, False, None)
    segs = segs[first_run:]
    total = _run_total_steps(log)
    if total != n_edges:
        return RealizedRecipe(ref_r, ref_l, "position", "step_count_mismatch", segs[0].row0,
                              segs[-1].row0 + segs[-1].n_rows - 1, (), (), empty, False, None)
    # monotone map: (step k, pass 0) -> edge k-1
    per_edge: dict[int, list[Segment]] = {}
    repeats: dict[int, list[Segment]] = {}
    unmodeled = []
    max_step = 0
    for s in segs:
        if s.state not in ACTIVE_STATES:
            if s.state != "IDLE" or s is not segs[-1]:
                unmodeled.append(Unmodeled(s.row0, s.n_rows, f"tool state {s.state}"))
            continue
        if s.loop_pass > 0:
            # a loop repeat: on one tool the loop is configured outside the recipe file (which says 0 loops) and only
            # the log shows it, so repeats attach to the edge they repeat
            if 1 <= s.step <= n_edges and s.step <= max_step:
                repeats.setdefault(s.step - 1, []).append(s)
            else:
                unmodeled.append(Unmodeled(s.row0, s.n_rows, f"loop pass {s.loop_pass + 1} at step {s.step} "
                                           "before its first pass"))
            continue
        if s.step < 1 or s.step > n_edges:
            unmodeled.append(Unmodeled(s.row0, s.n_rows, f"step {s.step} outside the recipe"))
            continue
        if s.step < max_step:
            unmodeled.append(Unmodeled(s.row0, s.n_rows, f"step went back to {s.step} after {max_step}"))
            continue
        max_step = s.step
        per_edge.setdefault(s.step - 1, []).append(s)
    warns = []
    dkeys = set(log.dout_keys)
    rkeys = set(log.readback_keys)
    bad_rules = set()
    for ch_id, rules in view.routes.items():
        for rule in rules:
            missing = [c for c in rule.all_on + rule.all_off if c not in dkeys]
            if missing:
                warns.append(f"route rule {ch_id}={rule.state}: log lacks {missing}; unchecked")
                bad_rules.add(id(rule))
            if rule.guard and rule.guard[0] not in rkeys:
                warns.append(f"route rule {ch_id}={rule.state}: guard column {rule.guard[0]} not in the log; unchecked")
                bad_rules.add(id(rule))
    for c in recipe.channels:
        b = view.echo.get(c.id)
        if c.analog and b and b.column_key not in log.echo_keys:
            warns.append(f"binding {c.id} -> {b.column_key}: column not in the log")
    reached = sorted(k for k, v in per_edge.items() if any(x.state == "RUN" for x in v))
    last = reached[-1] if reached else -1
    have_rules = any(view.routes.values())
    driven = {c.id: c.analog and any((n.setpoints[c.id].value or 0.0) != 0.0 for n in recipe.nodes[1:])
              for c in recipe.channels}
    edges = []
    n_dur = n_an = n_st = 0
    wn = wok = 0.0
    prev_dom = None
    prev_states = None
    for k, e in enumerate(recipe.edges):
        node = recipe.nodes[k + 1]
        expected_s = e.terminate.seconds
        ss = per_edge.get(k, [])
        runs = [s for s in ss if s.state == "RUN"]
        pauses = [s for s in ss if s.state == "PAUSE"]
        status = "reached" if runs else ("skipped" if k < last else "not_reached")
        run_s = sum(s.n_rows for s in runs) * tick
        pause_s = sum(s.n_rows for s in pauses) * tick
        flags = []
        if pauses:
            flags.append("paused")
        dur_ok = None
        if status == "reached" and k != last:
            exp_t = expected_s / tick
            got_t = sum(s.n_rows for s in runs)
            dur_ok = _within(got_t, exp_t, tol.duration_ticks, tol.duration_rel)
            if not dur_ok:
                flags.append("ended_early" if got_t < exp_t else "overran")
            n_dur += 1
            wn += 1
            wok += dur_ok
        if k == last:
            flags.append("last_reached")
        chans = {}
        states = {}
        if runs:
            longest = max(runs, key=lambda s: s.n_rows)
            for c in recipe.channels:
                if not c.analog:
                    continue
                target = node.setpoints[c.id].value
                b = view.echo.get(c.id)
                rbb = view.readback.get(c.id)
                rb = None
                if rbb and rbb.column_key in longest.readback:
                    r_ = longest.readback[rbb.column_key]
                    rb = frozen_map({"mean": r_.mean * rbb.scale, "std": r_.std * rbb.scale,
                                     "last": r_.last * rbb.scale})
                if not b or b.column_key not in longest.echo:
                    chans[c.id] = ChannelResidual(target, None, None, None, None, None, "unchecked", False,
                                                  driven[c.id], rb)
                    continue
                st = longest.echo[b.column_key]
                allseg = sorted(runs + pauses, key=lambda x: x.seq)
                entry = runs[0].echo[b.column_key].first * b.scale
                exit_ = allseg[-1].echo[b.column_key].last * b.scale
                linear = edge_profile(e, c.id) in RAMP_PROFILES   # an S-curve also ends at its target
                tgt = target
                if linear and k == last and expected_s > 0 and run_s < expected_s:
                    # the log ends inside this ramp: compare with where the ramp should be by now. The first logged
                    # value is already one tick into the ramp, so step back one tick along the logged slope.
                    n_run = sum(x.n_rows for x in runs)
                    slope = (exit_ - entry) / (n_run - 1) if n_run > 1 else 0.0
                    start = entry - slope
                    frac = min(1.0, run_s / expected_s)
                    if edge_profile(e, c.id) == PROFILE_S_CURVE:
                        frac = s_curve(frac)      # where an S-curve is by now (the start estimate is linear: approx.)
                    tgt = start + (target - start) * frac
                realized = exit_ if linear else st.mode * b.scale
                ok = _within(realized, tgt, tol.analog_abs, tol.analog_rel)
                live = False
                if not linear:
                    # a held setpoint that moves within the edge, in RUN or PAUSE segments (edits while paused)
                    vals_min = min(x.echo[b.column_key].min for x in allseg) * b.scale
                    vals_max = max(x.echo[b.column_key].max for x in allseg) * b.scale
                    spread = not _within(vals_max, vals_min, tol.analog_abs, tol.analog_rel)
                    # more than one segment (edits across a pause) or more than the first tick off the mode
                    live = spread and (len(allseg) > 1 or st.mode_fraction < 1 - 1.0 / max(longest.n_rows, 1))
                if live and "live_edit" not in flags:
                    flags.append("live_edit")
                if linear and not ok and dur_ok and "recipe_mismatch" not in flags:
                    flags.append("recipe_mismatch")  # ramped consistently to another value than the recipe's
                chans[c.id] = ChannelResidual(tgt, realized, entry, exit_, realized - tgt, ok,
                                              "ramp_last" if linear else "hold_mode", live, driven[c.id], rb)
                if driven[c.id]:
                    n_an += 1
                    wn += 1
                    wok += ok
            # discrete states through route rules
            for ch_id, rules in view.routes.items():
                if ch_id not in node.setpoints:
                    continue
                want_state = node.setpoints[ch_id].state
                for rule in rules:
                    if id(rule) in bad_rules:
                        states[f"{ch_id}={rule.state}"] = StateCheck(node.setpoints[ch_id].state, None, None,
                                                                     "unchecked")
                        continue
                    fr_rows = 0.0
                    tot = 0
                    unknown = False
                    for s in runs:
                        f = pattern_fraction(s, log.dout_keys, rule.all_on, rule.all_off)
                        if f is None:
                            unknown = True
                            break
                        if rule.guard:
                            g = s.readback.get(rule.guard[0])
                            if g is None or g.mean < rule.guard[1]:
                                f = 0.0
                        fr_rows += f * s.n_rows
                        tot += s.n_rows
                    key = f"{ch_id}={rule.state}"
                    if unknown or not tot:
                        states[key] = StateCheck(want_state, None, None, "unchecked")
                        continue
                    frac = fr_rows / tot
                    expect_on = want_state == rule.state
                    agree = frac if expect_on else 1.0 - frac
                    ok = (frac >= 0.5) == expect_on
                    states[key] = StateCheck(want_state, round(agree, 4), ok, "route_rule")
                    n_st += 1
                    wn += tol.state_weight
                    wok += tol.state_weight * ok
            # without rules: the recipe's state vector changes iff the dominant output pattern changes
            dom = _dominant(longest)
            st_vec = tuple(sorted((cid, sp.state) for cid, sp in node.setpoints.items() if sp.state is not None))
            if not have_rules and prev_dom is not None and dom is not None:
                ok = (st_vec != prev_states) == (dom != prev_dom)
                states["transition"] = StateCheck(None, None, ok, "transition")
                n_st += 1
                wn += 1
                wok += ok
            prev_dom, prev_states = dom, st_vec
        rep = [x for x in repeats.get(k, []) if x.state == "RUN"]
        n_rep = len({x.loop_pass for x in rep})
        if n_rep and "looped" not in flags:
            flags.append("looped")
        edges.append(RealizedEdge(e.id, status, round(run_s, 3), round(pause_s, 3), expected_s, dur_ok, tuple(flags),
                                  frozen_map(chans), frozen_map(states), n_rep,
                                  round(sum(x.n_rows for x in rep) * tick, 3)))
    end = segs[-1].row0 + segs[-1].n_rows - 1
    completed = last == n_edges - 1
    return RealizedRecipe(ref_r, ref_l, "position", "aligned", segs[0].row0, end, tuple(edges), tuple(unmodeled),
                          Checks(wn, wok, n_dur, n_an, n_st), completed, round(wok / wn, 4) if wn else None,
                          tuple(warns))


# ---------------------------------------------------------------- match
@dataclass(frozen=True)
class Candidate:
    fingerprint: str
    names: tuple[str, ...]
    score: float | None
    checks: float
    status: str                        # the align status


@dataclass(frozen=True)
class MatchResult:
    status: str                        # identified | ambiguous | probable | insufficient | none
    best: tuple[str, ...]              # names in the best group (copies)
    score: float | None
    checks: float
    margin: float | None
    rivals: tuple[Candidate, ...]
    differs_in: tuple[str, ...]        # "edge e3: CH (value|state)" where tied groups differ
    realized: RealizedRecipe | None = field(default=None, compare=False)


def _differs(a: Recipe, b: Recipe) -> list[str]:
    """Where two recipes differ: per edge, durations, profiles, setpoint values and states; and channel sets."""
    out = []
    ca, cb = {c.id for c in a.channels}, {c.id for c in b.channels}
    if ca != cb:
        out.append("channel sets differ: %s" % ", ".join(sorted(ca ^ cb)))
    for k, (ea, eb) in enumerate(zip(a.edges, b.edges)):
        if ea.terminate.seconds != eb.terminate.seconds:
            out.append(f"edge {ea.id}: duration")
        for cid in sorted(set(ea.profiles) | set(eb.profiles)):
            if ea.profiles.get(cid) != eb.profiles.get(cid):
                out.append(f"edge {ea.id}: {cid} profile")
        na, nb = a.nodes[k + 1], b.nodes[k + 1]
        for cid, sa in na.setpoints.items():
            sb = nb.setpoints.get(cid)
            if sb is None:
                continue
            if sa.value != sb.value:
                out.append(f"edge {ea.id}: {cid} value")
            if sa.state != sb.state:
                out.append(f"edge {ea.id}: {cid} state")
    return out


def _decisive(ra: RealizedRecipe, rb: RealizedRecipe) -> tuple[int, int]:
    """(checks only A passes, checks only B passes) over checks both made: one decisive miss separates two recipes
    even when the overall scores are within the margin (red team: a 30.9 s vs 308.9 s step)."""
    a_only = b_only = 0
    for ea, eb in zip(ra.edges, rb.edges):
        pairs = [(ea.duration_ok, eb.duration_ok)]
        pairs += [(ea.channels[c].ok, eb.channels[c].ok) for c in ea.channels if c in eb.channels
                  and ea.channels[c].driven and eb.channels[c].driven]
        pairs += [(ea.states[k].ok, eb.states[k].ok) for k in ea.states if k in eb.states]
        for x, y in pairs:
            if x is None or y is None or x == y:
                continue
            if x:
                a_only += 1
            else:
                b_only += 1
    return a_only, b_only


def match(log: RunLog, candidates: Sequence[Recipe], view: SystemView, tol: Tolerances = Tolerances()
          ) -> MatchResult:
    groups: dict[str, list[Recipe]] = {}
    for r in candidates:
        groups.setdefault(fingerprint(r), []).append(r)
    total = _run_total_steps(log)
    scored = []
    for fp, rs in groups.items():
        if len(rs[0].edges) != total:
            continue
        rr = align(log, rs[0], view, tol)
        if rr.status != "aligned" or rr.score is None:
            continue
        scored.append((rr.score, rr.checks.n, fp, sorted(rs, key=lambda r: r.name), rr))
    if not scored:
        return MatchResult("none", (), None, 0, None, (), ())
    scored.sort(key=lambda x: (-x[0], -x[1], x[2]))  # deterministic: input order never decides
    s0, n0, fp0, rs0, rr0 = scored[0]
    nxt = scored[1][0] if len(scored) > 1 else None
    margin = None if nxt is None else round(s0 - nxt, 4)
    rivals = tuple(Candidate(fp, tuple(r.name for r in rs), sc, n, "aligned") for sc, n, fp, rs, _ in scored[1:6])
    # near-ties within the margin, unless the leader wins at least one check the rival fails and loses none
    tied = []
    for x in scored[1:]:
        if x[0] < s0 - tol.identify_margin:
            continue
        a_only, b_only = _decisive(rr0, x[4])
        if a_only > 0 and b_only == 0:
            continue
        tied.append(x)
    differs = []
    for _, _, _, rs, _ in tied:
        differs += _differs(rs0[0], rs[0])
    if n0 < tol.min_checks:
        status = "insufficient"
    elif s0 >= tol.identify_score and not tied:
        status = "identified"
    elif s0 >= tol.identify_score:
        status = "ambiguous"
    elif s0 >= tol.probable_score:
        status = "probable"
    else:
        status = "none"
    return MatchResult(status, tuple(r.name for r in rs0), s0, n0, margin, rivals, tuple(sorted(set(differs))), rr0)


# ---------------------------------------------------------------- JSON
def _plain(x):
    if hasattr(x, "__dataclass_fields__"):
        return {k: _plain(getattr(x, k)) for k in x.__dataclass_fields__}
    if isinstance(x, Mapping):
        return {k: _plain(v) for k, v in x.items()}
    if isinstance(x, (tuple, list)):
        return [_plain(v) for v in x]
    return x


def to_obj(x) -> dict:
    """RealizedRecipe / MatchResult -> JSON-able dict (format 'mrlr-realized' v0 for a RealizedRecipe)."""
    obj = _plain(x)
    if isinstance(x, RealizedRecipe):
        obj = {"format": "mrlr-realized", "version": 0, **obj}
    return obj


# ---------------------------------------------------------------- route-rule validation across runs
def route_agreement(realized: Sequence[tuple[str, RealizedRecipe]]) -> dict:
    """Per (route rule, period) agreement between the recipes' discrete states and the logged outputs, over many
    aligned runs: {(check key, period): {"ok", "miss_on", "miss_off"}}. `realized` pairs a period label (e.g. a year)
    with a RealizedRecipe aligned against the run's identified recipe.

    This is how a SystemDefinition's route rules are validated and their epochs found: a rule that agrees on ~100 % of
    steps in one period and ~50 % in another marks an epoch boundary; one that over-fires (miss_off) in every period
    lacks a condition (a changeover valve that sends carrier, not reagent, through the same line)."""
    out: dict = {}
    for period, rr in realized:
        for e in rr.edges:
            for key, st in e.states.items():
                if st.ok is None or st.basis != "route_rule":
                    continue
                want = st.expected_state == key.split("=", 1)[1]
                c = out.setdefault((key, period), {"ok": 0, "miss_on": 0, "miss_off": 0})
                c["ok" if st.ok else ("miss_on" if want else "miss_off")] += 1
    return out
