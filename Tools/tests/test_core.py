"""Core tests: codec, validation, SMI import, expect.

Run from Tools/:  python3 -m unittest

Uses only the synthetic SMI recipe (this repo is public). If real files
exist in the gitignored ``local/SMI/``, they are also imported, validated and
cross-checked against the reference simulator.
"""

from __future__ import annotations

import dataclasses
import json
import os
import sys
import tempfile
import unittest

from mrlr import codec, validate
from mrlr.convert_smi import smi_to_recipe
from mrlr.model import Setpoint, frozen_map
from mrlr.smi import SMI_TICK_S, parse_cfg, parse_rcp
from mrlr.timeline import expect, sample_analog, sample_state, span_at

from . import synthetic_smi

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.normpath(os.path.join(HERE, "..", ".."))
LOCAL_SMI = os.path.join(REPO, "local", "SMI")
sys.path.insert(0, os.path.join(REPO, "Prototypes", "SMI"))
import simulate_recipe_log as ref  # noqa: E402

TICK = SMI_TICK_S


def synthetic_recipe():
    return smi_to_recipe(parse_rcp(synthetic_smi.rcp_text()),
                         parse_cfg(synthetic_smi.cfg_bytes()),
                         name="synthetic", source_name="synthetic.rcp",
                         tick_s=TICK)


class Codec(unittest.TestCase):
    def test_roundtrip(self):
        r = synthetic_recipe()
        text = codec.dumps(r)
        self.assertEqual(codec.loads(text), r)
        self.assertEqual(codec.dumps(codec.loads(text)), text)

    def test_rejects_unknown_key_with_path(self):
        obj = codec.recipe_to_obj(synthetic_recipe())
        obj["nodes"][2]["setpionts"] = {}
        with self.assertRaisesRegex(codec.FormatError, r"\$\.nodes\[2\].*setpionts"):
            codec.recipe_from_obj(obj)

    def test_rejects_other_version(self):
        obj = codec.recipe_to_obj(synthetic_recipe())
        obj["version"] = 99
        with self.assertRaisesRegex(codec.FormatError, "version"):
            codec.recipe_from_obj(obj)

    def test_rejects_non_number(self):
        obj = codec.recipe_to_obj(synthetic_recipe())
        obj["edges"][0]["terminate"]["duration_s"] = "10"
        with self.assertRaisesRegex(codec.FormatError, "duration_s"):
            codec.recipe_from_obj(obj)


class Validate(unittest.TestCase):
    def test_synthetic_clean(self):
        self.assertEqual(validate.check(synthetic_recipe()), ())

    def test_missing_setpoint(self):
        r = synthetic_recipe()
        n = r.nodes[1]
        sp = {k: v for k, v in n.setpoints.items() if k != "TEMP_A"}
        r = dataclasses.replace(r, nodes=(r.nodes[0],
                                          dataclasses.replace(n, setpoints=frozen_map(sp.items())))
                                + r.nodes[2:])
        msgs = [i.message for i in validate.errors(validate.check(r))]
        self.assertTrue(any("TEMP_A" in m and "full state" in m for m in msgs), msgs)

    def test_unknown_state(self):
        r = synthetic_recipe()
        n = r.nodes[2]
        sp = dict(n.setpoints)
        sp["VALVE_A"] = Setpoint(None, "HALF")
        r = dataclasses.replace(r, nodes=r.nodes[:2] + (
            dataclasses.replace(n, setpoints=frozen_map(sp.items())),) + r.nodes[3:])
        self.assertTrue(validate.errors(validate.check(r)))

    def test_non_chain(self):
        r = synthetic_recipe()
        e = dataclasses.replace(r.edges[1], to_node=r.nodes[4].id)
        r = dataclasses.replace(r, edges=(r.edges[0], e) + r.edges[2:])
        msgs = [i.message for i in validate.errors(validate.check(r))]
        self.assertTrue(any("linear chains" in m for m in msgs), msgs)


class SyntheticPhysics(unittest.TestCase):
    """Direct checks, independent of the reference simulator."""

    def setUp(self):
        self.r = synthetic_recipe()
        self.tl = expect(self.r)

    def a(self, ch, t):
        return sample_analog(self.tl.analog[ch], t)

    def test_duration_in_seconds(self):
        self.assertAlmostEqual(self.tl.duration_s, 85 * TICK, places=5)

    def test_step0_ramp_from_idle(self):
        self.assertEqual(self.a("TEMP_A", 0.0), 0.0)
        self.assertAlmostEqual(self.a("TEMP_A", 5 * TICK), 20.0, places=4)
        self.assertAlmostEqual(self.a("TEMP_A", 10 * TICK), 40.0, places=4)

    def test_ramp_rate(self):
        rate = (self.a("TEMP_A", 25 * TICK) - self.a("TEMP_A", 15 * TICK)) / (10 * TICK)
        self.assertAlmostEqual(rate, 560 / (20 * TICK), places=4)  # C/s

    def test_jump_and_switch_at_edge_start(self):
        t2 = self.tl.spans[2].t0_s
        self.assertEqual(self.a("MFC_A", t2), 50.5)            # right-continuous
        self.assertEqual(self.a("MFC_A", t2 - 1e-6), 0.0)
        self.assertEqual(sample_state(self.tl.states["VALVE_A"], t2), "OPEN")
        self.assertEqual(sample_state(self.tl.states["MFC_A"], t2 - 1e-6), "VENT")

    def test_labels_and_spans(self):
        self.assertEqual([n.labels for n in self.r.nodes],
                         [("IDLE",), ("HEAT",), ("GROW",), (), ("COOL",), ()])
        self.assertEqual([s.label for s in self.tl.spans],
                         ["IDLE", "HEAT", "GROW", "GROW", "COOL"])
        self.assertEqual(span_at(self.tl, self.tl.duration_s).edge_id, "e04")

    def test_sensor_and_label_channels_not_commands(self):
        ids = [c.id for c in self.r.channels]
        self.assertNotIn("LABEL", ids)


def check_vs_reference(cfg_path: str, rcp_path: str) -> list[str]:
    """Compare expect() with the reference simulator, row by row.

    Reference row n is the value at the end of tick n (a LinRamp reaches its
    target on the step's last row): compare at (n+1)*tick - 1 ns. States and
    labels compare at the tick midpoint.
    """
    with open(cfg_path, "rb") as fh:
        defs = parse_cfg(fh.read())
    with open(rcp_path, "r", encoding="ascii", errors="replace", newline="") as fh:
        rec = parse_rcp(fh.read())
    r = smi_to_recipe(rec, defs, name="x", source_name="x", tick_s=TICK)
    tl = expect(r)
    header, rows = ref.simulate(ref.read_rcp(rcp_path), ref.read_cfg(cfg_path))
    col = {h: i for i, h in enumerate(header)}
    units = {c.id: c.unit for c in r.channels}
    errs = []
    for row in rows:
        tick = int(row[col["elapsed_s"]])
        t_end, t_mid = (tick + 1) * TICK - 1e-9, (tick + 0.5) * TICK
        lbl = span_at(tl, t_mid).label
        if lbl != row[col["process_state"]]:
            errs.append("tick %d label %r != %r" % (tick, lbl, row[col["process_state"]]))
        for cid, tr in tl.analog.items():
            name = "%s (%s)" % (cid, units[cid]) if units[cid] else cid
            if name in col and abs(sample_analog(tr, t_end) - float(row[col[name]])) > 0.0005 + 1e-9:
                errs.append("tick %d %s" % (tick, name))
        for cid, tr in tl.states.items():
            name = "%s state" % cid
            if name in col and sample_state(tr, t_mid) != row[col[name]]:
                errs.append("tick %d %s" % (tick, name))
        if len(errs) > 20:
            break
    return errs


class VsReferenceSimulator(unittest.TestCase):
    def test_synthetic(self):
        with tempfile.TemporaryDirectory() as d:
            cfg, rcp = os.path.join(d, "IPBUILDER.CFG"), os.path.join(d, "s.rcp")
            with open(cfg, "wb") as fh:
                fh.write(synthetic_smi.cfg_bytes())
            with open(rcp, "w", encoding="ascii", newline="") as fh:
                fh.write(synthetic_smi.rcp_text())
            self.assertEqual(check_vs_reference(cfg, rcp), [])

    @unittest.skipUnless(os.path.isfile(os.path.join(LOCAL_SMI, "IPBUILDER.CFG")),
                         "no local SMI data")
    def test_local(self):
        cfg = os.path.join(LOCAL_SMI, "IPBUILDER.CFG")
        names = sorted(f for f in os.listdir(LOCAL_SMI) if f.endswith(".rcp"))
        for name in names:
            with self.subTest(recipe=name):
                self.assertEqual(check_vs_reference(cfg, os.path.join(LOCAL_SMI, name)), [])


if __name__ == "__main__":
    unittest.main()
