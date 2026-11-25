#!/usr/bin/env python3
"""Regression: graph -> timeline must reproduce the reference simulator.

The reference (Prototypes/SMI/simulate_recipe_log.py) works in tool ticks
and emits, for each tick n, the value at the END of that tick (a LinRamp
reaches its target on the step's last row). The Timeline is continuous and
in seconds (tick n spans [n, n+1) * SMI_TICK_S), so equivalence is:

    sample_analog(trace, (n + 1) * tick - 1 ns) == reference row n   (3 dp)

(the left limit at the tick's end: a jump at the next step's start must not
count). States and the process label compare at the tick's midpoint.

Always runs on the synthetic recipe (synthetic.py), plus direct physics
checks. If real data exists in the gitignored ``local/SMI/`` (an
IPBUILDER.CFG and .rcp files), those are checked too.

    python3 test_regression.py
"""

from __future__ import annotations

import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SMI_DIR = os.path.join(HERE, "..", "SMI")
LOCAL_SMI = os.path.join(HERE, "..", "..", "local", "SMI")
sys.path.insert(0, SMI_DIR)

import simulate_recipe_log as ref  # noqa: E402

import synthetic  # noqa: E402
from project import expect, sample_analog, smi_to_graph, state_at  # noqa: E402
from smi import (SMI_TICK_S, impure_read_cfg, impure_read_rcp,  # noqa: E402
                 parse_cfg, parse_rcp)

MAX_REPORT = 5


def check_recipe(cfg_path: str, rcp_path: str) -> list[str]:
    """Return a list of mismatch descriptions (empty == pass)."""
    defs = impure_read_cfg(cfg_path)
    recipe = impure_read_rcp(rcp_path)
    graph = smi_to_graph(recipe, defs, os.path.basename(rcp_path), SMI_TICK_S)
    timeline = expect(graph)

    ref_defs = ref.read_cfg(cfg_path)
    ref_recipe = ref.read_rcp(rcp_path)
    header, rows = ref.simulate(ref_recipe, ref_defs)

    col = {name: i for i, name in enumerate(header)}
    analog_by_col = {}
    for tr in timeline.analog:
        name = ("%s (%s)" % (tr.channel.id, tr.channel.unit)
                if tr.channel.unit else tr.channel.id)
        analog_by_col[name] = tr
    state_by_col = {"%s state" % tr.channel.id: tr for tr in timeline.states}
    span_label = {s.edge_index: s.label for s in timeline.spans}

    missing = [n for n in header[5:]
               if n not in analog_by_col and n not in state_by_col]
    errors = ["column not produced: %s" % n for n in missing]

    for row in rows:
        tick = int(row[col["elapsed_s"]])
        t_end = (tick + 1) * SMI_TICK_S - 1e-9
        t_mid = (tick + 0.5) * SMI_TICK_S
        step = int(row[col["layer"]]) - 1
        if span_label.get(step, "") != row[col["process_state"]]:
            errors.append("tick %d process_state: %r != %r"
                          % (tick, span_label.get(step, ""),
                             row[col["process_state"]]))
        for name, tr in analog_by_col.items():
            # Reference values are rounded to 3 dp; comparing unrounded against
            # rounded with a half-ulp bound avoids .xxx5 float-noise flips.
            mine = sample_analog(tr, t_end)
            theirs = float(row[col[name]])
            if abs(mine - theirs) > 0.0005 + 1e-9:
                errors.append("tick %d %s: %s != %s" % (tick, name, mine, theirs))
        for name, tr in state_by_col.items():
            mine = state_at(tr, t_mid)
            if mine != row[col[name]]:
                errors.append("tick %d %s: %r != %r"
                              % (tick, name, mine, row[col[name]]))
        if len(errors) > 50:
            break
    return errors


def check_synthetic_physics() -> list[str]:
    """Direct checks on the synthetic recipe, independent of the simulator."""
    graph = smi_to_graph(parse_rcp(synthetic.rcp_text()),
                         parse_cfg(synthetic.cfg_bytes()), "synthetic",
                         SMI_TICK_S)
    tl = expect(graph)
    tr = {t.channel.id: t for t in tl.analog}
    st = {t.channel.id: t for t in tl.states}
    tick = SMI_TICK_S
    errors = []

    def close(what: str, got: float, want: float, tol: float = 1e-9):
        if abs(got - want) > tol:
            errors.append("%s: %r != %r" % (what, got, want))

    # Durations are physical seconds: 85 ticks.
    close("duration_s", tl.duration_s, 85 * tick, 1e-9)
    # Step 0 LinRamp starts from idle (0), not from its 40 C target.
    close("TEMP_A at t=0", sample_analog(tr["TEMP_A"], 0.0), 0.0)
    close("TEMP_A mid step 0", sample_analog(tr["TEMP_A"], 5 * tick), 20.0)
    close("TEMP_A end step 0", sample_analog(tr["TEMP_A"], 10 * tick), 40.0)
    # Physical ramp rate in step 1: (600 - 40) C over 20 ticks.
    rate = ((sample_analog(tr["TEMP_A"], 25 * tick)
             - sample_analog(tr["TEMP_A"], 15 * tick)) / (10 * tick))
    close("TEMP_A rate step 1 (C/s)", rate, 560 / (20 * tick))
    # A plain step jumps at step start: MFC_A is 50.5 just after t(step 2).
    close("MFC_A after step-2 start", sample_analog(tr["MFC_A"], 30 * tick + 1e-6), 50.5)
    # States switch at step start.
    if state_at(st["VALVE_A"], 30 * tick + 1e-6) != "OPEN":
        errors.append("VALVE_A not OPEN at step 2 start")
    if state_at(st["MFC_A"], 30 * tick - 1e-6) != "VENT":
        errors.append("MFC_A not VENT before step 2")
    # One label across two steps opens one nominal step.
    labels = [n.labels for n in graph.nodes]
    if labels != [("IDLE",), ("HEAT",), ("GROW",), (), ("COOL",), ()]:
        errors.append("node labels: %r" % (labels,))
    return errors


def impure_check_synthetic_vs_reference() -> list[str]:
    """Write the synthetic files to a temp dir (the reference reads paths)."""
    with tempfile.TemporaryDirectory() as d:
        cfg = os.path.join(d, "IPBUILDER.CFG")
        rcp = os.path.join(d, "synthetic.rcp")
        with open(cfg, "wb") as fh:
            fh.write(synthetic.cfg_bytes())
        with open(rcp, "w", encoding="ascii", newline="") as fh:
            fh.write(synthetic.rcp_text())
        return check_recipe(cfg, rcp)


def report(name: str, errors: list[str]) -> bool:
    if errors:
        print("FAIL %s (%d mismatches)" % (name, len(errors)))
        for e in errors[:MAX_REPORT]:
            print("   ", e)
        return False
    print("PASS %s" % name)
    return True


def main() -> int:
    ok = report("synthetic: physics", check_synthetic_physics())
    ok &= report("synthetic: vs reference simulator",
                 impure_check_synthetic_vs_reference())

    cfg = os.path.join(LOCAL_SMI, "IPBUILDER.CFG")
    if os.path.isfile(cfg):
        for name in sorted(f for f in os.listdir(LOCAL_SMI) if f.endswith(".rcp")):
            ok &= report("local: %s" % name,
                         check_recipe(cfg, os.path.join(LOCAL_SMI, name)))
    else:
        print("skip local data (no %s)" % os.path.relpath(cfg, HERE))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
