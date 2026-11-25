"""CLI tests through the pure core (``cli.run``) with in-memory inputs."""

from __future__ import annotations

import csv
import io
import json
import unittest

from mrlr import cli, codec

from . import synthetic_smi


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


if __name__ == "__main__":
    unittest.main()
