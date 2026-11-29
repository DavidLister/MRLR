"""CLI tests through the pure core (``cli.run``) with in-memory inputs."""

from __future__ import annotations

import csv
import io
import json
import os
import tempfile
import unittest

from mrlr import cli, codec

from . import synthetic_smi, test_authoring as syn


def run(argv, inputs):
    args = cli.build_parser().parse_args(argv)
    return cli.run(args, inputs)


def imported() -> bytes:
    out = run(["import-smi", "s.rcp", "--cfg", "c.cfg"],
              {"s.rcp": synthetic_smi.rcp_text().encode("ascii"),
               "c.cfg": synthetic_smi.cfg_bytes()})
    assert out.code == 0, out.stderr
    ((path, text),) = out.writes
    assert path == "-"
    return text.encode()


class Cli(unittest.TestCase):
    def setUp(self):
        self.recipe = imported()
        self.inp = {"r.json": self.recipe}

    def test_import_name_and_idle(self):
        out = run(["import-smi", "dir/s.rcp", "--cfg", "c", "--idle", "TEMP_A=25",
                   "-o", "x.json"],
                  {"dir/s.rcp": synthetic_smi.rcp_text().encode(),
                   "c": synthetic_smi.cfg_bytes()})
        self.assertEqual(out.code, 0, out.stderr)
        (path, text), = out.writes
        r = codec.loads(text)
        self.assertEqual((path, r.name, r.provenance.source_name), ("x.json", "s", "s.rcp"))
        self.assertEqual(r.nodes[0].setpoints["TEMP_A"].value, 25.0)

    def test_import_bad_idle_channel(self):
        out = run(["import-smi", "s", "--cfg", "c", "--idle", "NOPE=1"],
                  {"s": synthetic_smi.rcp_text().encode(), "c": synthetic_smi.cfg_bytes()})
        self.assertEqual(out.code, cli.EXIT_USAGE)

    def test_validate_json(self):
        out = run(["validate", "--json", "r.json"], self.inp)
        self.assertEqual(out.code, 0)
        self.assertTrue(json.loads(out.stdout)["r.json"]["ok"])

    def test_validate_format_error(self):
        out = run(["validate", "bad.json"], {"bad.json": b"{}"})
        self.assertEqual(out.code, cli.EXIT_FAIL)
        self.assertIn("format error", out.stdout)

    def test_show_json(self):
        out = run(["show", "--json", "r.json"], self.inp)
        s = json.loads(out.stdout)
        self.assertEqual(s["counts"]["edges"], 5)
        e2 = s["edges"][2]
        self.assertIn({"channel": "VALVE_A", "field": "state", "from": "CLOSED",
                       "to": "OPEN"}, e2["changes"])

    def test_timeline_dt(self):
        out = run(["timeline", "r.json", "--dt", "10", "--channel", "TEMP_A"], self.inp)
        rows = list(csv.reader(io.StringIO(out.stdout)))
        self.assertEqual(rows[0], ["t_s", "edge", "step", "TEMP_A (C)"])
        self.assertEqual(rows[1][:3], ["0", "e00", "IDLE"])
        self.assertEqual(float(rows[-1][0]), 87.5075)   # end appended
        self.assertEqual(float(rows[-1][3]), 300.0)

    def test_timeline_rejects_outside(self):
        out = run(["timeline", "r.json", "--at", "1000"], self.inp)
        self.assertEqual(out.code, cli.EXIT_USAGE)

    def test_edit_then_diff(self):
        out = run(["edit", "r.json", "--set", "n03:TEMP_A=1050",
                   "--duration", "2=60", "--labels", "n03=ANNEAL"], self.inp)
        self.assertEqual(out.code, 0, out.stderr)
        edited = out.writes[0][1].encode()
        d = run(["diff", "--json", "r.json", "e.json"],
                {"r.json": self.recipe, "e.json": edited})
        self.assertEqual(d.code, cli.EXIT_FAIL)
        wheres = {c["where"] for c in json.loads(d.stdout)}
        self.assertEqual(wheres, {"node[3] TEMP_A value", "edge[2] duration_s",
                                  "node[3] labels"})

    def test_edit_ops_in_order(self):
        out = run(["edit", "r.json", "--set", "1:TEMP_A=1", "--set", "1:TEMP_A=2"], self.inp)
        self.assertEqual(codec.loads(out.writes[0][1]).nodes[1].setpoints["TEMP_A"].value, 2.0)

    def test_edit_in_place_target(self):
        out = run(["edit", "r.json", "-i", "--name", "x"], self.inp)
        self.assertEqual(out.writes[0][0], "r.json")

    def test_edit_invalid_result_not_written(self):
        out = run(["edit", "r.json", "--profile", "e00:TEMP_A=linear",
                   "--duration", "e00=0"], self.inp)
        self.assertEqual((out.code, out.writes), (cli.EXIT_FAIL, ()))

    def test_fmt_check(self):
        self.assertEqual(run(["fmt", "--check", "r.json"], self.inp).code, 0)
        ugly = json.dumps(json.loads(self.recipe)).encode()
        self.assertEqual(run(["fmt", "--check", "u.json"], {"u.json": ugly}).code,
                         cli.EXIT_FAIL)



def _write(out) -> str:
    ((path, text),) = out.writes
    return text


class Authoring(unittest.TestCase):
    """import-smi --lossless, export-smi, lint, lower (fixture: tests/test_authoring.py)."""

    def setUp(self):
        self.smi = {"s.rcp": syn.rcp_text().encode("ascii"), "c.cfg": syn.cfg_bytes()}

    def imported(self, *flags) -> bytes:
        out = run(["import-smi", "s.rcp", "--cfg", "c.cfg", *flags], self.smi)
        self.assertEqual(out.code, cli.EXIT_OK, out.stderr)
        return _write(out).encode()

    def test_lossless_round_trip(self):
        self.smi["l.json"] = json.dumps({"SWITCH_A": ["OFF", "H2", "N2"]}).encode()
        for flags in ((), ("--state-labels", "l.json")):
            r = self.imported("--lossless", *flags)
            out = run(["export-smi", "r.json", "--cfg", "c.cfg", "--tick-s", str(syn.TICK)],
                      {"r.json": r, "c.cfg": syn.cfg_bytes()})
            self.assertEqual(out.code, cli.EXIT_OK, out.stderr)
            self.assertEqual(_write(out), syn.rcp_text())

    def test_import_bad_state_labels(self):
        out = run(["import-smi", "s.rcp", "--cfg", "c.cfg", "--state-labels", "l.json"],
                  {**self.smi, "l.json": b"[1, 2]"})
        self.assertEqual(out.code, cli.EXIT_USAGE)
        self.assertIn("--state-labels", out.stderr)

    def test_export_needs_block_ids(self):
        inp = {"r.json": self.imported(), "t.json": self.imported("--lossless"), "c.cfg": syn.cfg_bytes()}
        base = ["export-smi", "r.json", "--cfg", "c.cfg", "--tick-s", str(syn.TICK)]
        out = run(base, inp)
        self.assertEqual(out.code, cli.EXIT_FAIL)
        self.assertIn("no block ids", out.stderr)
        out = run(base + ["--blocks-from", "r.json"], inp)      # a template without vendor data
        self.assertEqual(out.code, cli.EXIT_USAGE)
        out = run(base + ["--blocks-from", "t.json"], inp)
        self.assertEqual(out.code, cli.EXIT_OK, out.stderr)
        # what the plain import holds is written; the rest (sensor, unnamed switch states) comes out as 0
        self.assertTrue(_write(out).startswith(" 4  7 \r\n"))

    def s_curved(self) -> bytes:
        out = run(["edit", "r.json", "--profile", "e01:MFC_B=s_curve"], {"r.json": self.imported("--lossless")})
        self.assertEqual(out.code, cli.EXIT_OK, out.stderr)
        return _write(out).encode()

    def test_lower_then_export(self):
        inp = {"r.json": self.s_curved(), "c.cfg": syn.cfg_bytes()}
        export = ["export-smi", "r.json", "--cfg", "c.cfg", "--tick-s", str(syn.TICK)]
        out = run(export, inp)
        self.assertEqual(out.code, cli.EXIT_FAIL)
        self.assertIn("lower the recipe first", out.stderr)
        out = run(["lower", "r.json"], inp)
        self.assertEqual(out.code, cli.EXIT_OK, out.stderr)
        self.assertIn("lowered step 2 (e01): MFC_B: S-curve -> one linear ramp", out.stderr)
        low = codec.loads(_write(out))
        self.assertEqual(low.edges[1].profiles["MFC_B"], "linear")
        out = run(export, {**inp, "r.json": _write(out).encode()})
        self.assertEqual((out.code, _write(out)), (cli.EXIT_OK, syn.rcp_text()))   # e01 was linear originally

    def test_lower_without_a_rule(self):
        out = run(["lower", "r.json", "--profiles", "step"], {"r.json": self.s_curved()})
        self.assertEqual(out.code, cli.EXIT_FAIL)
        self.assertIn("no rule", out.stderr)
        out = run(["lower", "r.json", "--profiles", "step,linear,s_curve"], {"r.json": self.s_curved()})
        self.assertEqual((out.code, out.stderr), (cli.EXIT_OK, ""))

    def test_lint(self):
        inp = {"r.json": self.imported()}
        out = run(["lint", "r.json"], inp)
        self.assertEqual(out.code, cli.EXIT_FAIL)
        self.assertIn("WARNING step 2 (e01): jump: MFC_A jumps 0 -> 50.5", out.stdout)
        found = json.loads(run(["lint", "r.json", "--json"], inp).stdout)
        self.assertIn(("jump", 4, "MFC_B"), {(f["kind"], f["step"], f["channel"]) for f in found})
        out = run(["lint", "r.json", "--channel", "TEMP_A"], inp)    # ramped everywhere
        self.assertEqual((out.code, out.stdout), (cli.EXIT_OK, "0 finding(s)\n"))
        out = run(["lint", "r.json", "--channel", "MFC_A", "--jump-abs", "100"], inp)
        self.assertEqual(out.code, cli.EXIT_OK, out.stdout)


class Shell(unittest.TestCase):
    def test_export_writes_exact_bytes(self):
        # an .rcp is CRLF: the shell must not translate newlines (it would double the CR on Windows)
        with tempfile.TemporaryDirectory() as d:
            paths = {k: os.path.join(d, k) for k in ("s.rcp", "c.cfg", "r.json", "o.rcp")}
            with open(paths["s.rcp"], "wb") as fh:
                fh.write(syn.rcp_text().encode("ascii"))
            with open(paths["c.cfg"], "wb") as fh:
                fh.write(syn.cfg_bytes())
            self.assertEqual(cli.impure_main(["import-smi", paths["s.rcp"], "--cfg", paths["c.cfg"], "--lossless",
                                              "-o", paths["r.json"]]), cli.EXIT_OK)
            self.assertEqual(cli.impure_main(["export-smi", paths["r.json"], "--cfg", paths["c.cfg"], "--tick-s",
                                              str(syn.TICK), "-o", paths["o.rcp"]]), cli.EXIT_OK)
            with open(paths["o.rcp"], "rb") as fh:
                self.assertEqual(fh.read(), syn.rcp_text().encode("ascii"))

if __name__ == "__main__":
    unittest.main()
