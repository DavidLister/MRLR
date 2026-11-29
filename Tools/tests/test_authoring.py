"""Authoring tools: S-curve profile, lineage, lossless SMI export, splice, lint, lower. Synthetic data only."""

from __future__ import annotations

import struct
import unittest

from mrlr import codec, export_smi, lint, lower, smi, splice, validate
from mrlr.align import fingerprint
from mrlr.convert_smi import smi_to_recipe
from mrlr.timeline import expect, s_curve, sample_analog

# A made-up tool in IPBuilder's real file layout (flag at column 14). Covers what the plain fixture does not:
# a sensor (no ramp, no states), a valve whose states the CFG does not name, and an off-canvas channel (block 0).
CHANNELS = (
    ("LABEL", "SEN_90", None, ("IDLE", "HEAT", "GROW", "COOL")),
    ("TEMP_A", "TEMP_01", "Ramp01", ()),
    ("MFC_A", "MFC_03", "Ramp03", ("RUN", "VENT")),
    ("MFC_B", "MFC_04", "Ramp04", ()),
    ("SENSOR_A", "SEN_07", None, ()),
    ("SWITCH_A", "VALVE_08", None, ()),
    ("MFC_OFF", "MFC_09", "Ramp09", ()),
)
TICKS = (10, 20, 30, 15)
RAW = {  # raw setpoints, ramp flags, state codes per step
    "LABEL":    ((0, 0, 0, 0),           (0, 0, 0, 0), (1, 1, 2, 3)),
    "TEMP_A":   ((6000, 10000, 10000, 3000), (1, 1, 0, 1), (0, 0, 0, 0)),
    "MFC_A":    ((0, 505, 753, 0),       (0, 0, 1, 0), (1, 0, 0, 1)),
    "MFC_B":    ((10000, 20000, 15000, 10000), (0, 1, 1, 0), (0, 0, 0, 0)),
    "SENSOR_A": ((0, 0, 0, 0),           (0, 0, 0, 0), (0, 0, 0, 0)),
    "SWITCH_A": ((0, 0, 0, 0),           (0, 0, 0, 0), (1, 2, 2, 0)),
    "MFC_OFF":  ((0, 0, 0, 0),           (0, 0, 0, 0), (0, 0, 0, 0)),
}
BLOCKS = {"LABEL": 3, "TEMP_A": 6, "MFC_A": 27, "MFC_B": 13, "SENSOR_A": 0, "SWITCH_A": 75, "MFC_OFF": 0}
TICK = 1.0295


def _lp(s: str) -> bytes:
    b = s.encode("ascii")
    return struct.pack("<H", len(b)) + b


def cfg_bytes() -> bytes:
    out = struct.pack("<H", len(CHANNELS))
    for name, type_label, ramp_label, states in CHANNELS:
        strings = ["%s,0" % name, name.replace("_", " "), type_label]
        if ramp_label:
            strings.append(ramp_label)
        if states:
            strings.append("STATE")
            strings.extend(states)
        out += b"".join(_lp(s) for s in strings) + b"\x00" * 16
    return out


def rcp_text(raw=RAW) -> str:
    def row(v):
        return " " + "  ".join(str(x) for x in v) + " "
    lines = [row((len(TICKS), len(CHANNELS))), row(TICKS), row((0,))]
    for name, *_ in CHANNELS:
        sp, rp, code = raw[name]
        lines.append((" %d" % BLOCKS[name]).ljust(14) + "False")
        lines += [row(sp), row(rp), row(code)]
    return "\r\n".join(lines) + "\r\n"


def load(raw=RAW, **kw):
    return smi_to_recipe(smi.parse_rcp(rcp_text(raw)), smi.parse_cfg(cfg_bytes()), name="syn", source_name="syn.rcp",
                         tick_s=TICK, **kw)


class SCurve(unittest.TestCase):
    def test_shape(self):
        self.assertEqual(s_curve(0.0), 0.0)
        self.assertEqual(s_curve(1.0), 1.0)
        self.assertAlmostEqual(s_curve(0.5), 0.5)
        h = 1e-5   # zero slope at the ends
        self.assertLess(abs(s_curve(h) / h), 1e-6)
        self.assertLess(abs((1 - s_curve(1 - h)) / h), 1e-6)
        self.assertTrue(all(0 <= s_curve(i / 100) <= 1 for i in range(101)))   # no overshoot

    def test_timeline_and_validate(self):
        r = load()
        k = 1   # edge e01: MFC_B ramps 1000 -> 2000 sccm
        e = r.edges[k]
        r2 = r.__class__(**{**r.__dict__, "edges": r.edges[:k] + (e.__class__(**{
            **e.__dict__, "profiles": {**e.profiles, "MFC_B": "s_curve"}}),) + r.edges[k + 1:]})
        self.assertFalse(validate.errors(validate.check(r2)))
        tl = expect(r2)
        t0 = sum(x.terminate.seconds for x in r2.edges[:k])
        T = e.terminate.seconds
        tr = tl.analog["MFC_B"]
        self.assertAlmostEqual(sample_analog(tr, t0 + 0.25 * T), 1000 + 1000 * s_curve(0.25))
        self.assertAlmostEqual(sample_analog(tr, t0 + T), 2000)


class LosslessSmi(unittest.TestCase):
    def test_byte_round_trip(self):
        defs = smi.parse_cfg(cfg_bytes())
        for kw in ({}, {"state_labels": {"SWITCH_A": ("OFF", "H2", "N2")}}):
            r = codec.loads(codec.dumps(load(keep_vendor=True, **kw)))
            self.assertEqual(export_smi.recipe_to_rcp_text(r, defs, tick_s=TICK), rcp_text())

    def test_state_labels_make_a_state_channel(self):
        r = load(keep_vendor=True, state_labels={"SWITCH_A": ("OFF", "H2", "N2")})
        self.assertEqual(r.channel("SWITCH_A").states, ("OFF", "H2", "N2"))
        self.assertEqual([n.setpoints["SWITCH_A"].state for n in r.nodes[1:]], ["H2", "N2", "N2", "OFF"])

    def test_off_canvas_at_idle(self):
        r = load(keep_vendor=True, off_canvas_at_idle=True, idle={"MFC_OFF": 20.0})
        self.assertTrue(all(n.setpoints["MFC_OFF"].value == 20.0 for n in r.nodes))
        defs = smi.parse_cfg(cfg_bytes())   # the file's numbers come back from the vendor data
        self.assertEqual(export_smi.recipe_to_rcp_text(r, defs, tick_s=TICK), rcp_text())

    def test_off_canvas_setpoints_round_trip(self):
        # block id 0 with numbers in the file: the graph holds them, but export writes block-0 setpoints from vendor
        # data, so a lossless import must keep them there too (with and without off_canvas_at_idle)
        raw = {**RAW, "MFC_OFF": ((500, 500, 0, 0), (0, 0, 0, 0), (0, 0, 0, 0))}
        defs = smi.parse_cfg(cfg_bytes())
        for kw in ({}, {"off_canvas_at_idle": True, "idle": {"MFC_OFF": 20.0}}):
            r = codec.loads(codec.dumps(load(raw, keep_vendor=True, **kw)))
            self.assertEqual(export_smi.recipe_to_rcp_text(r, defs, tick_s=TICK), rcp_text(raw))

    def test_vendor_must_be_an_object(self):
        obj = codec.recipe_to_obj(load(keep_vendor=True))
        for where in ("recipe", "edge"):
            for bad in ([1, 2], "x", 3, {"x": float("nan")}):
                o = codec.recipe_to_obj(codec.recipe_from_obj(obj))
                (o if where == "recipe" else o["edges"][0])["vendor"] = bad
                with self.assertRaises(codec.FormatError):
                    codec.recipe_from_obj(o)

    def test_default_import_unchanged(self):
        self.assertIsNone(load().vendor)
        self.assertTrue(all(e.vendor is None for e in load().edges))

    def test_refuses_s_curve_and_fractional_ticks(self):
        defs = smi.parse_cfg(cfg_bytes())
        r = load(keep_vendor=True)
        st = splice.steps(r)
        bad = splice.build("b", r, r.nodes[0].setpoints, [splice.modify(st[1], profiles={"MFC_B": "s_curve"})] +
                           list(st[2:]), vendor=r.vendor)
        with self.assertRaises(export_smi.ExportError):
            export_smi.recipe_to_rcp_text(bad, defs, tick_s=TICK)
        bad = splice.build("b", r, r.nodes[0].setpoints, [splice.modify(st[0], seconds=10.0)], vendor=r.vendor)
        with self.assertRaises(export_smi.ExportError):
            export_smi.recipe_to_rcp_text(bad, defs, tick_s=TICK)


class OffCanvas(unittest.TestCase):
    def test_refuses_commands_on_an_off_canvas_channel(self):
        defs = smi.parse_cfg(cfg_bytes())
        r = load(keep_vendor=True)
        st = splice.steps(r)
        # MFC_OFF has block id 0: a ramp on it would be shown but not run by the tool
        bad = splice.build("b", r, r.nodes[0].setpoints,
                           [splice.modify(st[0], values={"MFC_OFF": 5.0}, profiles={"MFC_OFF": "linear"})] + list(st[1:]),
                           vendor=r.vendor)
        with self.assertRaises(export_smi.ExportError):
            export_smi.recipe_to_rcp_text(bad, defs, tick_s=TICK)
        # a value edit alone is not written (the file keeps its own number): the export equals the original
        quiet = splice.build("q", r, r.nodes[0].setpoints,
                             [splice.modify(st[0], values={"MFC_OFF": 5.0})] + list(st[1:]), vendor=r.vendor)
        self.assertEqual(export_smi.recipe_to_rcp_text(quiet, defs, tick_s=TICK), rcp_text())


class Lineage(unittest.TestCase):
    def test_splice_records_origin_and_keeps_fingerprint(self):
        a = load(keep_vendor=True)
        st = splice.take(a, 2, 4)
        self.assertEqual([s.origin.edge for s in st], ["e01", "e02", "e03"])
        self.assertEqual(st[0].origin.fingerprint, fingerprint(a))
        new = splice.modify(st[0], values={"MFC_B": 1800.0}, profiles={"MFC_B": "linear"},
                            note="lower carrier", new=False)
        b = splice.build("b", a, a.nodes[1].setpoints, [new] + list(st[1:]), parents=[splice.parent(a, "steps 2-4")],
                         vendor=a.vendor)
        self.assertFalse(validate.errors(validate.check(b)))
        b2 = codec.loads(codec.dumps(b))
        self.assertEqual(b2.edges[0].notes, ("lower carrier",))
        self.assertEqual(b2.edges[0].origin.recipe, "syn")
        self.assertEqual(b2.parents[0].role, "steps 2-4")
        # lineage is not content: stripping it leaves the fingerprint unchanged
        bare = b.__class__(**{**b.__dict__, "parents": (), "vendor": None,
                              "edges": tuple(e.__class__(**{**e.__dict__, "origin": None, "notes": (), "vendor": None})
                                             for e in b.edges)})
        self.assertEqual(fingerprint(b), fingerprint(bare))
        # a lossless recipe re-labelled keeps its labels where they change
        self.assertEqual(splice.step_labels(b2), ["HEAT", "GROW", "COOL"])

    def test_entry_changes(self):
        a = load()
        st = list(splice.steps(a))
        moved = [st[0], st[2]]   # drop step 2: step 3's ramps (MFC_A, MFC_B) now start from step 1's targets
        self.assertEqual(splice.entry_changes([None, a.nodes[2].setpoints], moved),
                         [(1, "MFC_A", 50.5, 0.0), (1, "MFC_B", 2000.0, 1000.0)])


class LintLower(unittest.TestCase):
    def test_jump_and_ramp_while_switching(self):
        r = load()
        kinds = {(f.kind, f.step, f.channel) for f in lint.check(r)}
        self.assertIn(("jump", 2, "MFC_A"), kinds)            # 0 -> 50.5, Step profile
        self.assertIn(("jump", 4, "MFC_B"), kinds)            # 1500 -> 1000, Step profile
        self.assertNotIn(("jump", 2, "MFC_B"), kinds)         # ramped
        only = {f.channel for f in lint.check(r, channels=["MFC_B"])}
        self.assertEqual(only, {"MFC_B"})

    def test_lower_s_curve(self):
        r = load()
        st = splice.steps(r)
        b = splice.build("b", r, r.nodes[0].setpoints, [st[0], splice.modify(st[1], profiles={"MFC_B": "s_curve"})])
        low, changes = lower.lower(b)
        self.assertEqual(low.edges[1].profiles["MFC_B"], "linear")
        self.assertEqual(len(changes), 1)
        self.assertAlmostEqual(changes[0].max_deviation, 1000 * lower.S_CURVE_LINEAR_MAX_DEV)
        dev = max(abs(i / 1000 - s_curve(i / 1000)) for i in range(1001))
        self.assertAlmostEqual(dev, lower.S_CURVE_LINEAR_MAX_DEV, places=6)


if __name__ == "__main__":
    unittest.main()
