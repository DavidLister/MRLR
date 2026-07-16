#!/usr/bin/env python3
"""Regression: graph -> timeline must reproduce the reference simulator.

The reference (Prototypes/SMI/simulate_recipe_log.py) emits, for each elapsed
second, the value at the END of that second (a LinRamp reaches its target on
the step's last row). The Timeline is continuous, so equivalence is:

    sample_analog(trace, elapsed + 1) == reference row at `elapsed`   (3 dp)

States and the process label compare at `elapsed` directly.

    python3 test_regression.py            # checks all three S40x recipes
"""

from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SMI_DIR = os.path.join(HERE, "..", "SMI")
sys.path.insert(0, SMI_DIR)

import simulate_recipe_log as ref  # noqa: E402

from project import expect, sample_analog, smi_to_graph, state_at  # noqa: E402
from smi import impure_read_cfg, impure_read_rcp  # noqa: E402

MAX_REPORT = 5


def check_recipe(cfg_path: str, rcp_path: str) -> list[str]:
    """Return a list of mismatch descriptions (empty == pass)."""
    defs = impure_read_cfg(cfg_path)
    recipe = impure_read_rcp(rcp_path)
    graph = smi_to_graph(recipe, defs, os.path.basename(rcp_path))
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
        t = float(row[col["elapsed_s"]])
        step = int(row[col["layer"]]) - 1
        if span_label.get(step, "") != row[col["process_state"]]:
            errors.append("t=%d process_state: %r != %r"
                          % (t, span_label.get(step, ""),
                             row[col["process_state"]]))
        for name, tr in analog_by_col.items():
            # Reference values are rounded to 3 dp; comparing unrounded against
            # rounded with a half-ulp bound avoids .xxx5 float-noise flips.
            mine = sample_analog(tr, t + 1.0)
            theirs = float(row[col[name]])
            if abs(mine - theirs) > 0.0005 + 1e-9:
                errors.append("t=%d %s: %s != %s" % (t, name, mine, theirs))
        for name, tr in state_by_col.items():
            mine = state_at(tr, t)
            if mine != row[col[name]]:
                errors.append("t=%d %s: %r != %r"
                              % (t, name, mine, row[col[name]]))
        if len(errors) > 50:
            break
    return errors


def main() -> int:
    cfg = os.path.join(SMI_DIR, "IPBUILDER.CFG")
    rcps = sorted(f for f in os.listdir(SMI_DIR) if f.endswith(".rcp"))
    failed = False
    for name in rcps:
        errors = check_recipe(cfg, os.path.join(SMI_DIR, name))
        if errors:
            failed = True
            print("FAIL %s (%d mismatches)" % (name, len(errors)))
            for e in errors[:MAX_REPORT]:
                print("   ", e)
        else:
            print("PASS %s" % name)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
