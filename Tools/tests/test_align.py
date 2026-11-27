"""align / match / RunLog v0 on synthetic logs (no real data: the repo is public).

Rows are generated from the synthetic recipe's expected timeline (`expect`), then perturbed: a stale first row and
idle before the run, a pause, a step ended early, a skipped step, a live edit, a different routed source.
"""

from __future__ import annotations

import datetime as dt
import unittest
from dataclasses import replace

from mrlr.align import Tolerances, align, fingerprint, match, route_agreement
from mrlr.convert_smi import smi_to_recipe
from mrlr.edit import SetState, apply
from mrlr.runlog import Clock, LogRow, Source, pattern_fraction, runlog_from_obj, runlog_to_obj, summarize
from mrlr.smi import SMI_TICK_S, parse_cfg, parse_rcp
from mrlr.smi_log import Counts, iter_rows, layout
from mrlr.system import LogBinding, RouteRule, SystemDefinition, bindings_from_smi_cfg, resolve
from mrlr.timeline import expect, sample

from tests import synthetic_smi

TICK = SMI_TICK_S
DEFS = parse_cfg(synthetic_smi.cfg_bytes())
ECHO = tuple(f"AO{d.analog_no}" for d in DEFS if d.ramp_no is not None)
ANALOG = tuple(d.name for d in DEFS if d.ramp_no is not None)
DOUT = ("DO1", "DO2", "DO3")
# routes: MFC_A in RUN = DO1 on; VALVE_A OPEN = DO2 on; DO3 is an unrelated output
ROUTES = (RouteRule("MFC_A", "RUN", ("DO1",), (), None, None, None, "confirmed"),
          RouteRule("VALVE_A", "OPEN", ("DO2",), (), None, None, None, "confirmed"))
LOOSE = Tolerances(min_checks=10)


def recipe():
    return smi_to_recipe(parse_rcp(synthetic_smi.rcp_text()), DEFS, name="synthetic", source_name="synthetic.rcp",
                         tick_s=TICK)


def system(routes=True):
    return SystemDefinition("synthetic", bindings_from_smi_cfg(DEFS), ROUTES if routes else ())


def rows_for(r, *, ticks=None, pause=None, skip=(), live=None, stale=True, idle=0, states_override=None):
    """Rows of a run of recipe `r`. ticks: per-edge tick counts (default: nominal). pause: (edge, after_tick, n).
    skip: edges with zero rows. live: (edge, channel, value from mid-edge on). states_override: {edge: {ch: state}}."""
    tl = expect(r)
    n = len(r.edges)
    ticks = list(ticks or [round(e.terminate.seconds / TICK) for e in r.edges])
    out = []
    stamp = lambda i: f"row{i}"  # noqa: E731

    def row(step, state, t, edge):
        sp = sample(r, tl, t)
        echo = []
        for cid in ANALOG:
            v = sp[cid].value
            if live and live[0] == edge and live[1] == cid and t >= t_edge[edge] + 0.5 * r.edges[edge].terminate.seconds:
                v = live[2]
            echo.append(round(v, 6))
        st = {cid: sp[cid].state for cid in ("MFC_A", "VALVE_A")}
        if states_override and edge in states_override:
            st.update(states_override[edge])
        dout = ("1" if st["MFC_A"] == "RUN" else "0") + ("1" if st["VALVE_A"] == "OPEN" else "0") + "0"
        rb = tuple(x + 0.01 for x in echo)
        return LogRow(step, n, 0, state, stamp(len(out)), tuple(echo), rb, dout)

    t_edge = [sum(e.terminate.seconds for e in r.edges[:k]) for k in range(n)]
    if stale:
        out.append(LogRow(3, n, 0, "RUN", "stale", (0.0,) * len(ANALOG), (0.0,) * len(ANALOG), "000"))
    for _ in range(idle):
        out.append(LogRow(0, 0, 0, "IDLE", stamp(len(out)), (0.0,) * len(ANALOG), (0.0,) * len(ANALOG), "000"))
    for k in range(n):
        if k in skip:
            continue
        dur = r.edges[k].terminate.seconds
        for j in range(ticks[k]):
            # SMI convention: a ramp reaches its target on the step's last tick (sample at the tick's end,
            # left limit at the edge end so the next edge's jump isn't seen)
            t = min(t_edge[k] + (j + 1) * dur / max(ticks[k], 1), t_edge[k] + dur - 1e-9)
            out.append(row(k + 1, "RUN", t, k))
            if pause and pause[0] == k and j == pause[1]:
                for _ in range(pause[2]):
                    out.append(row(k + 1, "PAUSE", t, k))
    return out


def runlog(rows):
    return summarize(rows, echo_keys=ECHO, readback_keys=tuple(k.replace("AO", "AI") for k in ECHO), dout_keys=DOUT,
                     source=Source("synthetic", "synthetic.log", None, None), clock=Clock("tool", TICK, 1.0, None))


class TestAlign(unittest.TestCase):
    def setUp(self):
        self.r = recipe()
        self.view = resolve(system(), None)

    def test_clean_run_with_stale_row_and_idle(self):
        log = runlog(rows_for(self.r, idle=500))
        self.assertTrue(log.stale_first_row)
        rr = align(log, self.r, self.view)
        self.assertEqual(rr.status, "aligned")
        self.assertEqual(rr.start_row, 501)          # stale row 0 + 500 idle rows
        self.assertTrue(rr.completed)
        self.assertEqual(rr.score, 1.0)
        self.assertTrue(all(e.status == "reached" for e in rr.edges))
        self.assertTrue(all(e.duration_ok in (True, None) for e in rr.edges))
        self.assertGreater(rr.checks.n_state, 0)

    def test_pause_early_end_and_skip(self):
        nominal = [round(e.terminate.seconds / TICK) for e in self.r.edges]
        ticks = list(nominal)
        ticks[1] = nominal[1] // 2                   # edge 1 ended early by the operator
        log = runlog(rows_for(self.r, ticks=ticks, pause=(2, 5, 7), skip=(3,)))
        rr = align(log, self.r, self.view)
        e1, e2, e3, e4 = rr.edges[1], rr.edges[2], rr.edges[3], rr.edges[4]
        self.assertIn("ended_early", e1.flags)
        self.assertIn("paused", e2.flags)
        self.assertAlmostEqual(e2.pause_s, 7 * TICK, places=2)
        self.assertEqual(e3.status, "skipped")
        self.assertEqual(e4.status, "reached")
        # Carried: the edge after a skip starts from the logged value, not the skipped node's target
        self.assertIsNotNone(e4.channels["TEMP_A"].entry)
        self.assertTrue(rr.completed)

    def test_live_edit_on_a_hold(self):
        # MFC_B holds 2000 on edge 2 (Step); the operator moves it to 2500 halfway
        log = runlog(rows_for(self.r, live=(2, "MFC_B", 2500.0)))
        rr = align(log, self.r, self.view)
        ch = rr.edges[2].channels["MFC_B"]
        self.assertTrue(ch.live_edit)
        self.assertIn("live_edit", rr.edges[2].flags)
        self.assertAlmostEqual(ch.exit, 2500.0)

    def test_match_states_only_difference(self):
        r1 = self.r
        # r2: same analog values and the same switching steps (VALVE_A still opens on edges 2-3), but MFC_A stays on
        # VENT: a different routed source at the same steps. Only route rules can tell them apart.
        r2 = replace(apply(r1, [SetState(r1.edges[k].to_node, "MFC_A", "VENT") for k in (2, 3)]), name="other")
        self.assertNotEqual(fingerprint(r1), fingerprint(r2))
        log = runlog(rows_for(r1))
        with_rules = match(log, [r1, r2], resolve(system(True), None), LOOSE)
        self.assertEqual(with_rules.status, "identified")
        self.assertEqual(with_rules.best, ("synthetic",))
        without = match(log, [r1, r2], resolve(system(False), None), LOOSE)
        self.assertEqual(without.status, "ambiguous")
        self.assertTrue(any("MFC_A state" in d for d in without.differs_in))
        # copies are one candidate
        r1b = replace(r1, name="copy")
        res = match(log, [r1, r1b, r2], resolve(system(True), None), LOOSE)
        self.assertEqual(set(res.best), {"synthetic", "copy"})

    def test_route_agreement_finds_an_over_firing_rule(self):
        # a rule missing a condition: "MFC_A RUN" also fires when only DO3 differs... model it as a rule on VALVE_A
        # that ignores the valve and keys on an always-on output: it over-fires wherever the recipe says CLOSED
        bad = RouteRule("VALVE_A", "OPEN", (), ("DO3",), None, None, None, "inferred")   # DO3 is always 0
        view = resolve(SystemDefinition("x", bindings_from_smi_cfg(DEFS), (ROUTES[0], bad)), None)
        rr = align(runlog(rows_for(self.r)), self.r, view)
        agg = route_agreement([("p1", rr)])
        good = agg[("MFC_A=RUN", "p1")]
        over = agg[("VALVE_A=OPEN", "p1")]
        self.assertEqual(good["miss_on"] + good["miss_off"], 0)
        self.assertGreater(over["miss_off"], 0)
        self.assertEqual(over["miss_on"], 0)

    def test_fragment_is_insufficient(self):
        nominal = [round(e.terminate.seconds / TICK) for e in self.r.edges]
        rows = rows_for(self.r)
        cut = 1 + nominal[0] + 3                    # stale row + edge 0 + 3 ticks of edge 1
        res = match(runlog(rows[:cut]), [self.r], self.view)     # default min_checks = 60
        self.assertEqual(res.status, "insufficient")


class TestRunLog(unittest.TestCase):
    def test_summary_equals_brute_force_and_json_roundtrip(self):
        r = recipe()
        rows = rows_for(r, pause=(1, 3, 4))
        log = runlog(rows)
        # brute force per segment
        segs = []
        for row in rows:
            key = (row.step, row.loop_pass, row.state)
            if not segs or segs[-1][0] != key:
                segs.append([key, []])
            segs[-1][1].append(row)
        self.assertEqual(len(segs), len(log.segments))
        for (key, rs), s in zip(segs, log.segments):
            self.assertEqual((s.step, s.loop_pass, s.state), key)
            self.assertEqual(s.n_rows, len(rs))
            for i, k in enumerate(ECHO):
                vals = [x.echo[i] for x in rs]
                self.assertEqual(s.echo[k].min, min(vals))
                self.assertEqual(s.echo[k].last, vals[-1])
            frac = pattern_fraction(s, DOUT, ("DO1",))
            self.assertAlmostEqual(frac, sum(x.dout[0] == "1" for x in rs) / len(rs))
        self.assertEqual(runlog_from_obj(runlog_to_obj(log)), log)

    def test_smi_rows_with_nul_tail_and_short_row(self):
        header = ("Date,Time,State,Warning,Alarm,Layer,Total Layer,Loop,Loop Count,Loop Counter,"
                  "DO1,DO2,AI1,AO1")
        lay = layout(header)
        lines = ["1/2/2026,1:00:00 PM,RUN,False,False,1,2,0,0,0,1,0,10.5,10\n",
                 "1/2/2026,1:00:01 PM,RUN,False,False,1,2,0,0,0,1,0,10.6,10\n",
                 "1/2/2026,1:00:02 PM,RUN,False,False,2,2,0,0,0,0,1,20.1,20\n",
                 "1/2/2026,1:00:03 PM,RUN,False\n",
                 "\x00\x00\x00\x00\n"]
        counts = Counts()
        rows = list(iter_rows(lines, lay, counts))
        self.assertEqual(len(rows), 3)
        self.assertEqual(counts.bad_rows, 1)
        self.assertEqual(counts.nul_lines, 1)
        self.assertEqual(rows[2].dout, "01")
        self.assertEqual(rows[0].echo, (10.0,))


class TestSystem(unittest.TestCase):
    def test_epoch_resolution(self):
        a = LogBinding("MFC_A", "echo", "AO3", 1.0, None, dt.date(2025, 1, 31), "confirmed")
        b = LogBinding("MFC_A", "echo", "AO7", 1.0, dt.date(2025, 2, 1), None, "confirmed")
        s = SystemDefinition("x", (a, b), ())
        self.assertEqual(resolve(s, dt.date(2025, 1, 31)).echo["MFC_A"].column_key, "AO3")
        self.assertEqual(resolve(s, dt.date(2025, 2, 1)).echo["MFC_A"].column_key, "AO7")
        c = LogBinding("MFC_A", "echo", "AO9", 1.0, dt.date(2025, 1, 15), dt.date(2025, 2, 15), "inferred")
        with self.assertRaises(ValueError):
            resolve(SystemDefinition("x", (a, b, c), ()), dt.date(2025, 2, 1))


if __name__ == "__main__":
    unittest.main()


class TestCliAlign(unittest.TestCase):
    """End to end through the CLI: a synthetic datalog CSV -> RunLog -> align / match."""

    def test_import_align_match(self):
        import json
        import os
        import tempfile
        from mrlr import cli, codec
        r = recipe()
        rows = rows_for(r)
        with tempfile.TemporaryDirectory() as d:
            # synthetic datalog in the vendor's column layout (AO/AI/DO keyed by number)
            n_ai = len(ECHO)
            header = ["Date", "Time", "State", "Warning", "Alarm", "Layer", "Total Layer", "Loop", "Loop Count",
                      "Loop Counter"] + list(DOUT) + [k.replace("AO", "AI") for k in ECHO] + list(ECHO)
            lines = ["IPBuilder Datolog File", "Version 1.0", ",".join(header)]
            for i, row in enumerate(rows):
                lines.append(",".join(["1/2/2026", f"1:{i // 60:02d}:{i % 60:02d} PM", row.state, "False", "False",
                                       str(row.step), str(row.total_steps), "0", "0", str(row.loop_pass)]
                                      + list(row.dout) + [f"{v}" for v in row.readback] + [f"{v}" for v in row.echo]))
            log_p = os.path.join(d, "run.csv")
            with open(log_p, "w") as fh:
                fh.write("\n".join(lines) + "\n")
            rl_p = os.path.join(d, "run.json")
            self.assertEqual(cli.impure_main(["import-smi-log", log_p, "-o", rl_p]), 0)
            with open(rl_p, "rb") as fh:
                rl_bytes = fh.read()
            inputs = {"r.json": codec.dumps(r).encode(), "run.json": rl_bytes,
                      "c.cfg": synthetic_smi.cfg_bytes()}
            args = cli.build_parser().parse_args(["system-from-smi", "--cfg", "c.cfg"])
            out = cli.run(args, inputs)
            sysobj = json.loads(out.writes[0][1])
            sysobj["routes"] = [{"channel": "MFC_A", "state": "RUN", "all_on": ["DO1"], "all_off": []}]
            inputs["sys.json"] = json.dumps(sysobj).encode()
            args = cli.build_parser().parse_args(["align", "run.json", "r.json", "--system", "sys.json", "--json"])
            out = cli.run(args, inputs)
            self.assertEqual(out.code, 0, out.stderr)
            rr = json.loads(out.stdout)
            self.assertEqual(rr["format"], "mrlr-realized")
            self.assertEqual(rr["score"], 1.0)
            args = cli.build_parser().parse_args(["match", "run.json", "r.json", "--system", "sys.json",
                                                  "--min-checks", "10"])
            out = cli.run(args, inputs)
            self.assertEqual(out.code, 0, out.stdout + out.stderr)
            self.assertIn("identified", out.stdout)


class TestRedTeamFixes(unittest.TestCase):
    """Cases from the 2026-11-27 red team (synthetic stand-ins)."""

    def setUp(self):
        self.r = recipe()
        self.view = resolve(system(), None)

    def test_one_row_log_is_no_run(self):
        rows = rows_for(self.r)[:1]
        self.assertEqual(align(runlog(rows), self.r, self.view).status, "no_run")

    def test_loop_counter_is_one_based(self):
        lay = layout("Date,Time,State,Warning,Alarm,Layer,Total Layer,Loop,Loop Count,Loop Counter,DO1,AI1,AO1")
        lines = [f"1/2/2026,1:00:0{i} PM,RUN,False,False,2,3,1,3,{c},0,1.0,1\n" for i, c in enumerate((1, 1, 2, 3))]
        rows = list(iter_rows(lines, lay, Counts()))
        self.assertEqual([x.loop_pass for x in rows], [0, 0, 1, 2])

    def test_live_edit_while_paused(self):
        # MFC_B held on edge 2; the operator changes it during a pause
        rows = rows_for(self.r, pause=(2, 5, 4))
        out = []
        seen_pause = False
        for row in rows:
            if row.step == 3 and row.state == "PAUSE":
                seen_pause = True
            if row.step == 3 and seen_pause:
                i = ANALOG.index("MFC_B")
                row = replace(row, echo=row.echo[:i] + (2300.0,) + row.echo[i + 1:])
            out.append(row)
        rr = align(runlog(out), self.r, self.view)
        self.assertTrue(rr.edges[2].channels["MFC_B"].live_edit)
        self.assertAlmostEqual(rr.edges[2].channels["MFC_B"].exit, 2300.0)

    def test_partial_last_ramp_is_not_a_miss(self):
        nominal = [round(e.terminate.seconds / TICK) for e in self.r.edges]
        rows = rows_for(self.r)
        cut = 1 + sum(nominal[:1]) + nominal[1] // 2       # half-way through edge 1 (a ramp on TEMP_A)
        rr = align(runlog(rows[:cut]), self.r, self.view)
        self.assertTrue(rr.edges[1].channels["TEMP_A"].ok)

    def test_missing_rule_column_is_unchecked_with_warning(self):
        view = resolve(SystemDefinition("x", bindings_from_smi_cfg(DEFS),
                                        (RouteRule("MFC_A", "RUN", ("DO9",), (), None, None, None, "inferred"),)),
                       None)
        rr = align(runlog(rows_for(self.r)), self.r, view)
        self.assertTrue(any("DO9" in w for w in rr.warnings))
        self.assertEqual(rr.score, 1.0)

    def test_match_is_order_independent(self):
        r2 = replace(self.r, name="zz-copy-with-other-name")
        log = runlog(rows_for(self.r))
        a = match(log, [self.r, r2], self.view, LOOSE)
        b = match(log, [r2, self.r], self.view, LOOSE)
        self.assertEqual(a.best, b.best)


class TestLoops(unittest.TestCase):
    def test_loop_repeats_attach_to_their_edges(self):
        r = recipe()
        rows = rows_for(r)
        # repeat edges 1-2 twice more after the first pass (loop passes 1 and 2), as the log shows a loop
        body = [x for x in rows if x.step in (2, 3)]
        out = []
        for x in rows:
            out.append(x)
            if x is [y for y in rows if y.step == 3][-1]:
                for p in (1, 2):
                    out += [replace(y, loop_pass=p) for y in body]
        rr = align(runlog(out), r, resolve(system(), None))
        self.assertEqual(rr.edges[1].repeats, 2)
        self.assertEqual(rr.edges[2].repeats, 2)
        self.assertIn("looped", rr.edges[1].flags)
        self.assertEqual(rr.unmodeled, ())
        self.assertEqual(rr.score, 1.0)


class TestProfiles(unittest.TestCase):
    def test_profile_tolerances_reach_match_through_the_cli(self):
        import json
        from mrlr import cli, codec
        from mrlr.runlog import runlog_to_obj
        from mrlr.system import system_to_obj
        r = recipe()
        sysobj = system_to_obj(system())
        sysobj["tolerances"] = {"min_checks": 10}
        sysobj["validation"] = {"status": "validated", "evidence": "synthetic test"}
        inputs = {"r.json": codec.dumps(r).encode(), "run.json": json.dumps(runlog_to_obj(runlog(rows_for(r)))).encode(),
                  "sys.json": json.dumps(sysobj).encode()}
        out = cli.run(cli.build_parser().parse_args(["match", "run.json", "r.json", "--system", "sys.json"]), inputs)
        self.assertIn("identified", out.stdout)      # default min_checks (60) would say 'insufficient'
        sysobj["tolerances"] = {"no_such_knob": 1}
        inputs["sys.json"] = json.dumps(sysobj).encode()
        out = cli.run(cli.build_parser().parse_args(["match", "run.json", "r.json", "--system", "sys.json"]), inputs)
        self.assertEqual(out.code, 2)

    def test_runlog_decoding_is_strict(self):
        from mrlr.runlog import runlog_from_obj, runlog_to_obj
        obj = runlog_to_obj(runlog(rows_for(recipe())))
        obj["surprise"] = 1
        with self.assertRaises(ValueError):
            runlog_from_obj(obj)

    def test_damaged_log_exit_code(self):
        import os
        import tempfile
        from mrlr import cli
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.csv")
            with open(p, "w") as fh:
                self.assertEqual(cli.impure_main(["import-smi-log", log_p, "-o", rl_p]), 0)
            with open(rl_p, "rb") as fh:
                rl_bytes = fh.read()
            inputs = {"r.json": codec.dumps(r).encode(), "run.json": rl_bytes,
                      "c.cfg": synthetic_smi.cfg_bytes()}
            args = cli.build_parser().parse_args(["system-from-smi", "--cfg", "c.cfg"])
            out = cli.run(args, inputs)
            sysobj = json.loads(out.writes[0][1])
            sysobj["routes"] = [{"channel": "MFC_A", "state": "RUN", "all_on": ["DO1"], "all_off": []}]
            inputs["sys.json"] = json.dumps(sysobj).encode()
            args = cli.build_parser().parse_args(["align", "run.json", "r.json", "--system", "sys.json", "--json"])
            out = cli.run(args, inputs)
            self.assertEqual(out.code, 0, out.stderr)
            rr = json.loads(out.stdout)
            self.assertEqual(rr["format"], "mrlr-realized")
            self.assertEqual(rr["score"], 1.0)
            args = cli.build_parser().parse_args(["match", "run.json", "r.json", "--system", "sys.json",
                                                  "--min-checks", "10"])
            out = cli.run(args, inputs)
            self.assertEqual(out.code, 0, out.stdout + out.stderr)
            self.assertIn("identified", out.stdout)


class TestRedTeamFixes(unittest.TestCase):
    """Cases from the 2026-11-27 red team (synthetic stand-ins)."""

    def setUp(self):
        self.r = recipe()
        self.view = resolve(system(), None)

    def test_one_row_log_is_no_run(self):
        rows = rows_for(self.r)[:1]
        self.assertEqual(align(runlog(rows), self.r, self.view).status, "no_run")

    def test_loop_counter_is_one_based(self):
        lay = layout("Date,Time,State,Warning,Alarm,Layer,Total Layer,Loop,Loop Count,Loop Counter,DO1,AI1,AO1")
        lines = [f"1/2/2026,1:00:0{i} PM,RUN,False,False,2,3,1,3,{c},0,1.0,1\n" for i, c in enumerate((1, 1, 2, 3))]
        rows = list(iter_rows(lines, lay, Counts()))
        self.assertEqual([x.loop_pass for x in rows], [0, 0, 1, 2])

    def test_live_edit_while_paused(self):
        # MFC_B held on edge 2; the operator changes it during a pause
        rows = rows_for(self.r, pause=(2, 5, 4))
        out = []
        seen_pause = False
        for row in rows:
            if row.step == 3 and row.state == "PAUSE":
                seen_pause = True
            if row.step == 3 and seen_pause:
                i = ANALOG.index("MFC_B")
                row = replace(row, echo=row.echo[:i] + (2300.0,) + row.echo[i + 1:])
            out.append(row)
        rr = align(runlog(out), self.r, self.view)
        self.assertTrue(rr.edges[2].channels["MFC_B"].live_edit)
        self.assertAlmostEqual(rr.edges[2].channels["MFC_B"].exit, 2300.0)

    def test_partial_last_ramp_is_not_a_miss(self):
        nominal = [round(e.terminate.seconds / TICK) for e in self.r.edges]
        rows = rows_for(self.r)
        cut = 1 + sum(nominal[:1]) + nominal[1] // 2       # half-way through edge 1 (a ramp on TEMP_A)
        rr = align(runlog(rows[:cut]), self.r, self.view)
        self.assertTrue(rr.edges[1].channels["TEMP_A"].ok)

    def test_missing_rule_column_is_unchecked_with_warning(self):
        view = resolve(SystemDefinition("x", bindings_from_smi_cfg(DEFS),
                                        (RouteRule("MFC_A", "RUN", ("DO9",), (), None, None, None, "inferred"),)),
                       None)
        rr = align(runlog(rows_for(self.r)), self.r, view)
        self.assertTrue(any("DO9" in w for w in rr.warnings))
        self.assertEqual(rr.score, 1.0)

    def test_match_is_order_independent(self):
        r2 = replace(self.r, name="zz-copy-with-other-name")
        log = runlog(rows_for(self.r))
        a = match(log, [self.r, r2], self.view, LOOSE)
        b = match(log, [r2, self.r], self.view, LOOSE)
        self.assertEqual(a.best, b.best)


class TestLoops(unittest.TestCase):
    def test_loop_repeats_attach_to_their_edges(self):
        r = recipe()
        rows = rows_for(r)
        # repeat edges 1-2 twice more after the first pass (loop passes 1 and 2), as the log shows a loop
        body = [x for x in rows if x.step in (2, 3)]
        out = []
        for x in rows:
            out.append(x)
            if x is [y for y in rows if y.step == 3][-1]:
                for p in (1, 2):
                    out += [replace(y, loop_pass=p) for y in body]
        rr = align(runlog(out), r, resolve(system(), None))
        self.assertEqual(rr.edges[1].repeats, 2)
        self.assertEqual(rr.edges[2].repeats, 2)
        self.assertIn("looped", rr.edges[1].flags)
        self.assertEqual(rr.unmodeled, ())
        self.assertEqual(rr.score, 1.0)


class TestProfiles(unittest.TestCase):
    def test_profile_tolerances_reach_match_through_the_cli(self):
        import json
        from mrlr import cli, codec
        from mrlr.runlog import runlog_to_obj
        from mrlr.system import system_to_obj
        r = recipe()
        sysobj = system_to_obj(system())
        sysobj["tolerances"] = {"min_checks": 10}
        sysobj["validation"] = {"status": "validated", "evidence": "synthetic test"}
        inputs = {"r.json": codec.dumps(r).encode(), "run.json": json.dumps(runlog_to_obj(runlog(rows_for(r)))).encode(),
                  "sys.json": json.dumps(sysobj).encode()}
        out = cli.run(cli.build_parser().parse_args(["match", "run.json", "r.json", "--system", "sys.json"]), inputs)
        self.assertIn("identified", out.stdout)      # default min_checks (60) would say 'insufficient'
        sysobj["tolerances"] = {"no_such_knob": 1}
        inputs["sys.json"] = json.dumps(sysobj).encode()
        out = cli.run(cli.build_parser().parse_args(["match", "run.json", "r.json", "--system", "sys.json"]), inputs)
        self.assertEqual(out.code, 2)

    def test_runlog_decoding_is_strict(self):
        from mrlr.runlog import runlog_from_obj, runlog_to_obj
        obj = runlog_to_obj(runlog(rows_for(recipe())))
        obj["surprise"] = 1
        with self.assertRaises(ValueError):
            runlog_from_obj(obj)

    def test_damaged_log_exit_code(self):
        import os
        import tempfile
        from mrlr import cli
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.csv")
            with open(p, "w") as fh:
                fh.write("IPBuilder Datolog File\nDate,Time,State,Warning,Alarm,Layer,Total Layer,Loop,Loop Count,"
                         "Loop Counter,DO1,AI1,AO1\n1/2/2026,1:00:00 PM,RUN,False,False,1,1,0,0,0,1,1.0,1\n"
                         "1/2/2026,1:00:01 PM,RUN,False\n")
            self.assertEqual(cli.impure_main(["import-smi-log", p, "-o", os.path.join(d, "o.json")]), 1)
