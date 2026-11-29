"""Command-line interface.

Functional core / imperative shell: ``run`` is pure. It takes the parsed
arguments and the bytes of every input file and returns an Outcome (stdout
text, stderr text, files to write, exit code). ``impure_main`` is the shell
that reads the inputs, calls ``run`` and performs the Outcome.

Exit codes: 0 ok; 1 check failed (validation errors, differences found,
file not canonical); 2 bad usage or unreadable input.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass

from . import __version__, codec, edit, export_smi, lint, lower, system as msystem, validate
from .align import Tolerances, align as align_run, match as match_run, to_obj
from .runlog import runlog_from_obj, runlog_to_obj
from .convert_smi import smi_to_recipe
from .diff import diff
from .model import Recipe, edge_profile
from .smi import SMI_TICK_S, parse_cfg, parse_rcp
from .timeline import expect, sample, span_at

EXIT_OK, EXIT_FAIL, EXIT_USAGE = 0, 1, 2
STDIO = "-"


@dataclass(frozen=True)
class Outcome:
    code: int
    stdout: str = ""
    stderr: str = ""
    writes: tuple[tuple[str, str], ...] = ()   # (path, text); "-" = stdout


class UsageError(Exception):
    pass


# --------------------------------------------------------------------------- #
# helpers (pure)
# --------------------------------------------------------------------------- #


def _text(inputs: Mapping[str, bytes], path: str) -> str:
    try:
        return inputs[path].decode("utf-8")
    except UnicodeDecodeError:
        raise UsageError("%s: not UTF-8 text" % path) from None


def _load(inputs: Mapping[str, bytes], path: str) -> Recipe:
    try:
        return codec.loads(_text(inputs, path))
    except codec.FormatError as exc:
        raise UsageError("%s: %s" % (path, exc)) from None


def _json(obj) -> str:
    return json.dumps(obj, indent=2, ensure_ascii=False) + "\n"


def _num(x: float) -> str:
    return format(x, ".10g")


def _kv(text: str, opt: str) -> tuple[str, str]:
    if "=" not in text:
        raise UsageError("%s %r: expected KEY=VALUE" % (opt, text))
    k, v = text.split("=", 1)
    return k, v


def _float(text: str, opt: str) -> float:
    try:
        return float(text)
    except ValueError:
        raise UsageError("%s: %r is not a number" % (opt, text)) from None


def _ref_ch(text: str, opt: str) -> tuple[str, str, str]:
    """'REF:CHANNEL=VALUE' -> (ref, channel, value)."""
    k, v = _kv(text, opt)
    if ":" not in k:
        raise UsageError("%s %r: expected REF:CHANNEL=VALUE" % (opt, text))
    ref, ch = k.split(":", 1)
    return ref, ch, v


def _output(text: str, args) -> Outcome:
    """Write recipe text to -o / --in-place target, or stdout."""
    target = getattr(args, "output", None) or STDIO
    if getattr(args, "in_place", False):
        target = args.file
    return Outcome(EXIT_OK, writes=((target, text),))


def _issues_obj(issues) -> list[dict]:
    return [{"level": i.level, "where": i.where, "message": i.message} for i in issues]


# --------------------------------------------------------------------------- #
# commands (pure)
# --------------------------------------------------------------------------- #


def cmd_import_smi(args, inputs) -> Outcome:
    try:
        defs = parse_cfg(inputs[args.cfg])
        rec = parse_rcp(inputs[args.rcp].decode("ascii", errors="replace"))
    except (ValueError, IndexError) as exc:
        raise UsageError("SMI parse error: %s" % exc) from None
    idle = {k: _float(v, "--idle") for k, v in (_kv(t, "--idle") for t in args.idle)}
    base = os.path.basename(args.rcp) if args.rcp != STDIO else ""
    name = args.name or (os.path.splitext(base)[0] if base else "recipe")
    labels = None
    if args.state_labels:
        try:
            labels = {k: tuple(v) for k, v in json.loads(_text(inputs, args.state_labels)).items()}
        except (ValueError, AttributeError) as exc:
            raise UsageError("--state-labels: expected a JSON object {channel: [state, ...]}: %s" % exc) from None
    try:
        r = smi_to_recipe(rec, defs, name=name, source_name=base,
                          tick_s=args.tick_s, idle=idle, state_labels=labels,
                          off_canvas_at_idle=args.off_canvas_idle, keep_vendor=args.lossless)
    except ValueError as exc:
        raise UsageError(str(exc)) from None
    issues = validate.check(r)
    out = _output(codec.dumps(r), args)
    err = "".join("mrlr: %s\n" % validate.format_issue(i) for i in issues)
    return Outcome(EXIT_FAIL if validate.errors(issues) else EXIT_OK,
                   stderr=err, writes=out.writes)


def _load_runlog(inputs, path):
    try:
        return runlog_from_obj(json.loads(_text(inputs, path)))
    except (ValueError, KeyError, TypeError) as exc:
        raise UsageError("%s: not a RunLog v0 (%s)" % (path, exc)) from None


def _view(args, inputs):
    import datetime as _dt
    sysdef = msystem.EMPTY
    if args.system:
        try:
            sysdef = msystem.loads(_text(inputs, args.system))
        except (ValueError, KeyError) as exc:
            raise UsageError("%s: %s" % (args.system, exc)) from None
    try:
        day = _dt.date.fromisoformat(args.date) if args.date else None
    except ValueError:
        raise UsageError("--date must be YYYY-MM-DD") from None
    return msystem.resolve(sysdef, day)


def _tol(args, inputs=None) -> Tolerances:
    """The profile's tolerances (if --system has any), then --min-checks on top."""
    import dataclasses
    tol = Tolerances()
    if getattr(args, "system", None) and inputs is not None:
        tol = msystem.tolerances_of(msystem.loads(_text(inputs, args.system)))
    if getattr(args, "min_checks", None) is not None:
        tol = dataclasses.replace(tol, min_checks=args.min_checks)
    return tol


def cmd_align(args, inputs) -> Outcome:
    r = _load(inputs, args.recipe)
    rr = align_run(_load_runlog(inputs, args.runlog), r, _view(args, inputs), _tol(args, inputs))
    if args.json:
        return Outcome(EXIT_OK if rr.status == "aligned" else EXIT_FAIL, stdout=_json(to_obj(rr)))
    lines = ["%s: %s, score %s, checks %d (duration %d, analog %d, state %d), completed %s, unmodeled %d"
             % (r.name, rr.status, rr.score, rr.checks.n, rr.checks.n_duration, rr.checks.n_analog,
                rr.checks.n_state, rr.completed, len(rr.unmodeled))]
    for e in rr.edges:
        bad = [k for k, c in e.channels.items() if c.ok is False and c.driven]
        sbad = [k for k, st in e.states.items() if st.ok is False]
        lines.append("  %-6s %-11s run %7.1f s / %7.1f s%s%s%s" % (
            e.edge_id, e.status, e.run_s, e.expected_s, ("  " + ",".join(e.flags)) if e.flags else "",
            ("  off: " + ",".join(bad)) if bad else "", ("  states: " + ",".join(sbad)) if sbad else ""))
    return Outcome(EXIT_OK if rr.status == "aligned" else EXIT_FAIL, stdout="\n".join(lines) + "\n")


def cmd_match(args, inputs) -> Outcome:
    log = _load_runlog(inputs, args.runlog)
    recipes = [_load(inputs, p) for p in args.recipes]
    res = match_run(log, recipes, _view(args, inputs), _tol(args, inputs))
    obj = to_obj(res)
    obj.pop("realized", None)
    if args.json:
        return Outcome(EXIT_OK if res.status == "identified" else EXIT_FAIL, stdout=_json(obj))
    text = "%s: %s (score %s, checks %s, margin %s)\n" % (", ".join(res.best) or "-", res.status, res.score,
                                                          res.checks, res.margin)
    for c in res.rivals:
        text += "  rival %s: score %s\n" % (", ".join(c.names), c.score)
    if res.differs_in:
        text += "  tied recipes differ in: %s\n" % "; ".join(res.differs_in[:10])
    return Outcome(EXIT_OK if res.status == "identified" else EXIT_FAIL, stdout=text)


def cmd_system_from_smi(args, inputs) -> Outcome:
    try:
        defs = parse_cfg(inputs[args.cfg])
    except (ValueError, IndexError) as exc:
        raise UsageError("SMI parse error: %s" % exc) from None
    sd = msystem.SystemDefinition(args.name, msystem.bindings_from_smi_cfg(defs), ())
    return _output(_json(msystem.system_to_obj(sd)), args)


def impure_cmd_import_smi_log(args) -> Outcome:
    """Streaming (a datalog can be GB): the one command that reads its input in the shell, not through `run`."""
    from .smi_log import impure_read_smi_log
    try:
        log = impure_read_smi_log(args.log, hash_file=not args.no_hash)
    except (ValueError, OSError) as exc:
        return Outcome(EXIT_USAGE, stderr="mrlr: %s: %s\n" % (args.log, exc))
    out = _output(_json(runlog_to_obj(log)), args)
    it = log.integrity
    if it.bad_rows or it.nul_lines or it.truncated:
        # the RunLog is written, but the exit code says the log was damaged (red team 2026-11-27)
        return Outcome(EXIT_FAIL, writes=out.writes,
                       stderr="mrlr: %s: %d malformed rows, %d NUL lines, truncated=%s (written; check the log)\n"
                       % (args.log, it.bad_rows, it.nul_lines, it.truncated))
    return out


def cmd_export_smi(args, inputs) -> Outcome:
    r = _load(inputs, args.file)
    try:
        defs = parse_cfg(inputs[args.cfg])
    except (ValueError, IndexError) as exc:
        raise UsageError("SMI parse error: %s" % exc) from None
    blocks = None
    if args.blocks_from:
        tmpl = _load(inputs, args.blocks_from)
        vb = export_smi.recipe_vendor(tmpl).get("blocks")
        if not vb:
            raise UsageError("%s has no SMI block data (import it with --lossless)" % args.blocks_from)
        blocks = [(b[2], b[3]) for b in vb]
    try:
        text = export_smi.recipe_to_rcp_text(r, defs, tick_s=args.tick_s, blocks=blocks)
    except (export_smi.ExportError, ValueError) as exc:
        return Outcome(EXIT_FAIL, stderr="mrlr: export-smi: %s\n" % exc)
    return _output(text, args)


def cmd_lint(args, inputs) -> Outcome:
    r = _load(inputs, args.file)
    found = lint.check(r, channels=args.channel or None, jump_abs=args.jump_abs, jump_rel=args.jump_rel,
                       include_first=args.include_first)
    if args.json:
        return Outcome(EXIT_FAIL if any(f.level == lint.WARNING for f in found) else EXIT_OK,
                       stdout=_json([f.__dict__ for f in found]))
    lines = ["%s step %d (%s): %s: %s" % (f.level, f.step, f.edge, f.kind, f.message) for f in found]
    lines.append("%d finding(s)" % len(found))
    return Outcome(EXIT_FAIL if any(f.level == lint.WARNING for f in found) else EXIT_OK,
                   stdout="\n".join(lines) + "\n")


def cmd_lower(args, inputs) -> Outcome:
    r = _load(inputs, args.file)
    try:
        low, changes = lower.lower(r, profiles=args.profiles.split(","))
    except ValueError as exc:
        return Outcome(EXIT_FAIL, stderr="mrlr: lower: %s\n" % exc)
    report = "".join("mrlr: lowered step %d (%s): %s\n" % (c.step, c.edge, c.message) for c in changes)
    out = _output(codec.dumps(low), args)
    return Outcome(EXIT_OK, stdout=out.stdout, stderr=report, writes=out.writes)


def cmd_validate(args, inputs) -> Outcome:
    results = {}
    failed = False
    for path in args.files:
        try:
            issues = validate.check(_load(inputs, path))
        except UsageError as exc:
            results[path] = {"ok": False, "format_error": str(exc), "issues": []}
            failed = True
            continue
        bad = bool(validate.errors(issues)) or (args.strict and bool(issues))
        failed |= bad
        results[path] = {"ok": not bad, "issues": _issues_obj(issues)}
    if args.json:
        return Outcome(EXIT_FAIL if failed else EXIT_OK, stdout=_json(results))
    lines = []
    for path, res in results.items():
        if "format_error" in res:
            lines.append("%s: format error: %s" % (path, res["format_error"]))
            continue
        for i in res["issues"]:
            lines.append("%s: %s: %s: %s" % (path, i["level"], i["where"], i["message"]))
        lines.append("%s: %s" % (path, "ok" if res["ok"] else "FAILED"))
    return Outcome(EXIT_FAIL if failed else EXIT_OK, stdout="\n".join(lines) + "\n")


def _edge_changes(r: Recipe, k: int) -> list[dict]:
    e, a, b = r.edges[k], r.nodes[k], r.nodes[k + 1]
    out = []
    for c in r.channels:
        sa, sb = a.setpoints[c.id], b.setpoints[c.id]
        prof = edge_profile(e, c.id) if c.analog else None
        if c.analog and sa.value != sb.value:
            out.append({"channel": c.id, "field": "value", "from": sa.value,
                        "to": sb.value, "unit": c.unit, "profile": prof})
        if c.states and sa.state != sb.state:
            out.append({"channel": c.id, "field": "state", "from": sa.state,
                        "to": sb.state})
    return out


def _change_text(ch: dict) -> str:
    if ch["field"] == "state":
        return "%s %s->%s" % (ch["channel"], ch["from"], ch["to"])
    unit = " " + ch["unit"] if ch["unit"] else ""
    ramp = {"linear": " ramp", "s_curve": " s-curve"}.get(ch["profile"], "")
    return "%s %s->%s%s%s" % (ch["channel"], _num(ch["from"]), _num(ch["to"]),
                              unit, ramp)


def cmd_show(args, inputs) -> Outcome:
    r = _load(inputs, args.file)
    issues = validate.check(r)
    if validate.errors(issues):
        return Outcome(EXIT_FAIL, stderr="".join(
            "mrlr: %s: %s\n" % (args.file, validate.format_issue(i)) for i in issues))
    tl = expect(r)
    edges = []
    for k, (e, s) in enumerate(zip(r.edges, tl.spans)):
        edges.append({"index": k, "id": e.id, "from": e.from_node, "to": e.to_node,
                      "t0_s": s.t0_s, "duration_s": e.terminate.seconds,
                      "step": s.label, "opens_step": list(r.nodes[k].labels),
                      "changes": _edge_changes(r, k)})
    p = r.provenance
    summary = {
        "name": r.name,
        "provenance": {"source_format": p.source_format, "source_name": p.source_name,
                       "tool_tick_s": p.tool_tick_s, "assumptions": list(p.assumptions)},
        "duration_s": tl.duration_s,
        "counts": {"channels": len(r.channels), "nodes": len(r.nodes),
                   "edges": len(r.edges), "layers": len(r.layers)},
        "edges": edges,
        "layers": codec.recipe_to_obj(r)["layers"],
        "issues": _issues_obj(issues),
    }
    if args.json:
        return Outcome(EXIT_OK, stdout=_json(summary))

    src = ("%s: %s" % (p.source_format, p.source_name or "-")) if p.source_format else "authored"
    lines = ["recipe: %s  (%s)" % (r.name, src),
             "duration: %s s (%.2f min)   channels: %d   nodes: %d   edges: %d   layers: %d"
             % (_num(round(tl.duration_s, 6)), tl.duration_s / 60, len(r.channels),
                len(r.nodes), len(r.edges), len(r.layers))]
    if p.assumptions:
        lines.append("assumptions:")
        lines += ["  - " + a for a in p.assumptions]
    for i in issues:
        lines.append(validate.format_issue(i))
    rows = [("edge", "from->to", "t0_s", "dur_s", "step", "changes at/over edge")]
    for ed in edges:
        step = ed["step"] + (" *" if ed["opens_step"] else "")
        rows.append((ed["id"], "%s->%s" % (ed["from"], ed["to"]),
                     "%.1f" % ed["t0_s"], _num(ed["duration_s"]), step,
                     "; ".join(_change_text(c) for c in ed["changes"]) or "-"))
    widths = [max(len(row[j]) for row in rows) for j in range(5)]
    for row in rows:
        lines.append("  ".join(row[j].ljust(widths[j]) for j in range(5)) + "  " + row[5])
    lines.append("(* = edge opens a nominal step; values in channel units, times in s)")
    for ly in r.layers:
        tgt = ("%s nm %s" % (_num(ly.target.thickness_nm), ly.target.material)
               if ly.target else "no target")
        contrib = ", ".join("%s%s" % ("+" if s > 0 else "-", n) for n, s in ly.contributions)
        lines.append("layer %s: %s  [%s]" % (ly.id, tgt, contrib))
    return Outcome(EXIT_OK, stdout="\n".join(lines) + "\n")


def cmd_channels(args, inputs) -> Outcome:
    r = _load(inputs, args.file)
    rows = [{"id": c.id, "kind": c.kind, "unit": c.unit,
             "unit_provenance": c.unit_provenance, "analog": c.analog,
             "states": list(c.states)} for c in r.channels]
    if args.json:
        return Outcome(EXIT_OK, stdout=_json(rows))
    table = [("id", "kind", "unit", "unit_prov", "analog", "states")] + [
        (x["id"], x["kind"], x["unit"] or "-", x["unit_provenance"],
         "yes" if x["analog"] else "no", ",".join(x["states"]) or "-") for x in rows]
    widths = [max(len(t[j]) for t in table) for j in range(5)]
    return Outcome(EXIT_OK, stdout="".join(
        "  ".join(t[j].ljust(widths[j]) for j in range(5)) + "  " + t[5] + "\n"
        for t in table))


def cmd_timeline(args, inputs) -> Outcome:
    r = _load(inputs, args.file)
    try:
        tl = expect(r)
    except ValueError as exc:
        return Outcome(EXIT_FAIL, stderr="mrlr: %s: %s\n" % (args.file, exc))
    ids = [c.id for c in r.channels]
    chans = args.channel or ids
    unknown = [c for c in chans if c not in ids]
    if unknown:
        raise UsageError("unknown channel(s): %s" % ", ".join(unknown))
    if args.at:
        times = [_float(t, "--at") for t in args.at]
    elif args.dt is not None:
        if args.dt <= 0:
            raise UsageError("--dt must be > 0")
        n = int(tl.duration_s / args.dt + 1e-9)
        times = [k * args.dt for k in range(n + 1)]
        if times[-1] < tl.duration_s - 1e-9:
            times.append(tl.duration_s)
    else:
        times = [s.t0_s for s in tl.spans] + [tl.duration_s]
    bad = [t for t in times if not 0 <= t <= tl.duration_s]
    if bad:
        raise UsageError("time(s) outside 0..%s s: %s"
                         % (_num(tl.duration_s), ", ".join(map(_num, bad))))

    chs = [r.channel(c) for c in chans]
    records = []
    for t in times:
        sp = sample(r, tl, t)
        span = span_at(tl, t)
        rec = {"t_s": t, "edge": span.edge_id if span else "",
               "step": span.label if span else ""}
        for c in chs:
            if c.analog:
                rec[c.id] = sp[c.id].value
            if c.states:
                rec[c.id + " state"] = sp[c.id].state
        records.append(rec)
    if args.format == "json":
        units = {c.id: c.unit for c in chs if c.analog}
        return Outcome(EXIT_OK, stdout=_json({"units": units, "samples": records}))

    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    header = ["t_s", "edge", "step"]
    for c in chs:
        if c.analog:
            header.append("%s (%s)" % (c.id, c.unit) if c.unit else c.id)
        if c.states:
            header.append(c.id + " state")
    w.writerow(header)
    for rec in records:
        w.writerow([_num(v) if isinstance(v, float) else v for v in rec.values()])
    return Outcome(EXIT_OK, stdout=buf.getvalue())


def cmd_diff(args, inputs) -> Outcome:
    changes = diff(_load(inputs, args.a), _load(inputs, args.b))
    code = EXIT_FAIL if changes else EXIT_OK
    if args.json:
        return Outcome(code, stdout=_json([{"where": c.where, "a": c.a, "b": c.b}
                                           for c in changes]))
    return Outcome(code, stdout="".join(
        "%s: %r -> %r\n" % (c.where, c.a, c.b) for c in changes))


def _edit_ops(args) -> list:
    ops = []
    for kind, text in args.ops:
        if kind == "set":
            ref, ch, v = _ref_ch(text, "--set")
            ops.append(edit.SetValue(ref, ch, _float(v, "--set")))
        elif kind == "state":
            ref, ch, v = _ref_ch(text, "--state")
            ops.append(edit.SetState(ref, ch, v))
        elif kind == "duration":
            ref, v = _kv(text, "--duration")
            ops.append(edit.SetDuration(ref, _float(v, "--duration")))
        elif kind == "profile":
            ref, ch, v = _ref_ch(text, "--profile")
            ops.append(edit.SetProfile(ref, ch, v))
        elif kind == "labels":
            ref, v = _kv(text, "--labels")
            ops.append(edit.SetLabels(ref, tuple(x for x in v.split(",") if x)))
        elif kind == "name":
            ops.append(edit.SetName(text))
    return ops


def cmd_edit(args, inputs) -> Outcome:
    if not args.ops:
        raise UsageError("edit: no operations given")
    r = _load(inputs, args.file)
    try:
        r = edit.apply(r, _edit_ops(args))
    except edit.EditError as exc:
        raise UsageError("edit: %s" % exc) from None
    issues = validate.check(r)
    err = "".join("mrlr: %s\n" % validate.format_issue(i) for i in issues)
    if validate.errors(issues) and not args.force:
        return Outcome(EXIT_FAIL, stderr=err + "mrlr: not written (use --force)\n")
    out = _output(codec.dumps(r), args)
    return Outcome(EXIT_FAIL if validate.errors(issues) else EXIT_OK,
                   stderr=err, writes=out.writes)


def cmd_fmt(args, inputs) -> Outcome:
    if args.in_place and args.check:
        raise UsageError("fmt: --check and --in-place are exclusive")
    if len(args.files) > 1 and not (args.check or args.in_place):
        raise UsageError("fmt: several files need --check or --in-place")
    writes, msgs, code = [], [], EXIT_OK
    for path in args.files:
        canon = codec.dumps(_load(inputs, path))
        same = canon == _text(inputs, path)
        if args.check:
            if not same:
                msgs.append("%s: not canonical" % path)
                code = EXIT_FAIL
        elif args.in_place:
            if not same:
                writes.append((path, canon))
        else:
            writes.append((STDIO, canon))
    return Outcome(code, stdout="".join(m + "\n" for m in msgs), writes=tuple(writes))


# --------------------------------------------------------------------------- #
# argument parsing (pure)
# --------------------------------------------------------------------------- #


class _OpAction(argparse.Action):
    """Collect edit operations in command-line order as (kind, text)."""

    def __call__(self, parser, ns, value, option_string=None):
        ops = list(getattr(ns, "ops", None) or [])
        ops.append((self.const, value))
        ns.ops = ops


EPILOG = """\
recipe files are JSON (format mrlr-recipe v0); "-" reads stdin / writes stdout.
times are physical seconds; analog values are in each channel's unit.
exit codes: 0 ok, 1 check failed / differences, 2 usage or input error.
"""


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="mrlr", description="MRLR recipe tool (Spec 00 recipe graph, format v0).",
        epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version="mrlr " + __version__)
    sub = p.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def out_opts(sp, in_place: bool):
        sp.add_argument("-o", "--output", metavar="FILE",
                        help="write the recipe here (default: stdout)")
        if in_place:
            sp.add_argument("-i", "--in-place", action="store_true",
                            help="overwrite the input file")

    s = sub.add_parser("import-smi", help="convert an SMI IPBuilder .rcp to a recipe")
    s.add_argument("rcp", help=".rcp recipe file")
    s.add_argument("--cfg", required=True, help="the tool's IPBUILDER.CFG")
    s.add_argument("--tick-s", type=float, default=SMI_TICK_S,
                   help="seconds per tool tick (default %(default)s)")
    s.add_argument("--idle", action="append", default=[], metavar="CHANNEL=VALUE",
                   help="pre-run analog value (channel unit); default 0; repeatable")
    s.add_argument("--name", help="recipe name (default: file stem)")
    s.add_argument("--lossless", action="store_true",
                   help="keep block ids and every raw field the graph cannot hold (opaque vendor data), so "
                        "export-smi rebuilds the file byte for byte")
    s.add_argument("--state-labels", metavar="FILE",
                   help="JSON {channel: [state, ...]} naming states the CFG leaves unnamed (a tool profile's)")
    s.add_argument("--off-canvas-idle", action="store_true",
                   help="channels with block id 0 (not on the tool's canvas) take their --idle values")
    out_opts(s, in_place=False)
    s.set_defaults(func=cmd_import_smi,
                   inputs=lambda a: [a.rcp, a.cfg] + ([a.state_labels] if a.state_labels else []))

    s = sub.add_parser("export-smi", help="write a recipe as an SMI IPBuilder .rcp (Step/Linear, T1 only)")
    s.add_argument("file", metavar="FILE")
    s.add_argument("--cfg", required=True, help="the tool's IPBUILDER.CFG")
    s.add_argument("--tick-s", type=float, default=SMI_TICK_S, help="seconds per tool tick (default %(default)s)")
    s.add_argument("--blocks-from", metavar="RECIPE",
                   help="take block ids from this (lossless-imported) recipe instead of FILE's own")
    out_opts(s, in_place=False)
    s.set_defaults(func=cmd_export_smi,
                   inputs=lambda a: [a.file, a.cfg] + ([a.blocks_from] if a.blocks_from else []))

    s = sub.add_parser("lint", help="transient checks: jumps, ramps while re-routing, many switches (exit 1 on a warning)")
    s.add_argument("file", metavar="FILE")
    s.add_argument("--channel", action="append", default=[], help="check only these channels (repeatable)")
    s.add_argument("--jump-abs", type=float, default=0.0, help="ignore jumps up to this size (channel unit)")
    s.add_argument("--jump-rel", type=float, default=0.0, help="ignore jumps up to this fraction of the entry value")
    s.add_argument("--include-first", action="store_true",
                   help="also check step 1 against node 0 (the pre-run state; meaningful only with real idle values)")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_lint, inputs=lambda a: [a.file])

    s = sub.add_parser("lower", help="best-effort rewrite to what a tool can run (S-curve -> one linear ramp)")
    s.add_argument("file", metavar="FILE")
    s.add_argument("--profiles", default="step,linear", help="profiles the tool runs (default %(default)s)")
    out_opts(s, in_place=False)
    s.set_defaults(func=cmd_lower, inputs=lambda a: [a.file])

    s = sub.add_parser("validate", help="check recipe files")
    s.add_argument("files", nargs="+", metavar="FILE")
    s.add_argument("--strict", action="store_true", help="warnings also fail")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_validate, inputs=lambda a: a.files)

    s = sub.add_parser("show", help="summary and edge-by-edge changes")
    s.add_argument("file", metavar="FILE")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_show, inputs=lambda a: [a.file])

    s = sub.add_parser("channels", help="list channels")
    s.add_argument("file", metavar="FILE")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_channels, inputs=lambda a: [a.file])

    s = sub.add_parser("timeline", help="sample expected setpoints S(t)",
                       description="Sample the expected setpoint trajectory "
                       "(trivial tool model: no lag). Default times: each edge "
                       "start and the end. Right-continuous: at an edge start, "
                       "that edge's jumps/switches have happened.")
    s.add_argument("file", metavar="FILE")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--at", action="append", metavar="T", help="sample time (s); repeatable")
    g.add_argument("--dt", type=float, metavar="DT", help="uniform step (s), plus the end")
    s.add_argument("--channel", action="append", metavar="ID", help="only these; repeatable")
    s.add_argument("--format", choices=("csv", "json"), default="csv")
    s.set_defaults(func=cmd_timeline, inputs=lambda a: [a.file])

    s = sub.add_parser("diff", help="structural differences (exit 1 if any)")
    s.add_argument("a", metavar="A")
    s.add_argument("b", metavar="B")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_diff, inputs=lambda a: [a.a, a.b])

    s = sub.add_parser(
        "edit", help="apply edits, write the result",
        description="Operations apply in command-line order. REF is a node or "
        "edge id or 0-based index. Node k is the state reached at the end of "
        "edge k-1, so to change what edge k drives a channel to, edit node k+1.")
    s.add_argument("file", metavar="FILE")
    s.add_argument("--set", action=_OpAction, const="set", metavar="NODE:CHANNEL=VALUE",
                   help="analog setpoint (channel unit)")
    s.add_argument("--state", action=_OpAction, const="state",
                   metavar="NODE:CHANNEL=STATE", help="discrete state")
    s.add_argument("--duration", action=_OpAction, const="duration",
                   metavar="EDGE=SECONDS", help="edge duration (s)")
    s.add_argument("--profile", action=_OpAction, const="profile",
                   metavar="EDGE:CHANNEL=step|linear|s_curve", help="transition profile")
    s.add_argument("--labels", action=_OpAction, const="labels",
                   metavar="NODE=L1,L2", help="nominal-step labels (empty clears)")
    s.add_argument("--name", action=_OpAction, const="name", metavar="NAME",
                   help="rename the recipe")
    s.add_argument("--force", action="store_true",
                   help="write even if the result has validation errors")
    out_opts(s, in_place=True)
    s.set_defaults(func=cmd_edit, inputs=lambda a: [a.file], ops=[])

    s = sub.add_parser("fmt", help="rewrite in canonical form")
    s.add_argument("files", nargs="+", metavar="FILE")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--check", action="store_true", help="exit 1 if not canonical")
    g.add_argument("-i", "--in-place", action="store_true")
    s.set_defaults(func=cmd_fmt, inputs=lambda a: a.files)

    s = sub.add_parser("import-smi-log", help="SMI IPBuilder datalog CSV -> RunLog v0 (segment summaries), streamed")
    s.add_argument("log", help="datalog .csv")
    s.add_argument("--no-hash", action="store_true", help="skip the source sha256")
    out_opts(s, in_place=False)
    s.set_defaults(func=None, impure=impure_cmd_import_smi_log, inputs=lambda a: [])

    def align_opts(sp):
        sp.add_argument("--system", metavar="FILE", help="SystemDefinition v0 JSON (bindings, route rules)")
        sp.add_argument("--date", help="resolve the SystemDefinition for this day (YYYY-MM-DD)")
        sp.add_argument("--min-checks", type=int, help="checks needed for 'identified' (default 60)")
        sp.add_argument("--json", action="store_true", help="machine-readable output")

    s = sub.add_parser("align", help="align a RunLog to a recipe (tier 1: position channel)")
    s.add_argument("runlog")
    s.add_argument("recipe")
    align_opts(s)
    s.set_defaults(func=cmd_align, inputs=lambda a: [a.recipe, a.runlog] + ([a.system] if a.system else []))

    s = sub.add_parser("match", help="which of several recipes a RunLog followed")
    s.add_argument("runlog")
    s.add_argument("recipes", nargs="+")
    align_opts(s)
    s.set_defaults(func=cmd_match, inputs=lambda a: [a.runlog] + a.recipes + ([a.system] if a.system else []))

    s = sub.add_parser("system-from-smi", help="SystemDefinition v0 with log bindings from an IPBUILDER.CFG")
    s.add_argument("--cfg", required=True)
    s.add_argument("--name", default="smi")
    out_opts(s, in_place=False)
    s.set_defaults(func=cmd_system_from_smi, inputs=lambda a: [a.cfg])

    return p


def run(args: argparse.Namespace, inputs: Mapping[str, bytes]) -> Outcome:
    try:
        return args.func(args, inputs)
    except UsageError as exc:
        return Outcome(EXIT_USAGE, stderr="mrlr: %s\n" % exc)


# --------------------------------------------------------------------------- #
# shell
# --------------------------------------------------------------------------- #


def impure_main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if getattr(args, "impure", None):
        out = args.impure(args)
        for path, text in out.writes:
            if path == STDIO:
                sys.stdout.write(text)
            else:
                tmp = path + ".tmp"
                with open(tmp, "w", encoding="utf-8", newline="") as fh:
                    fh.write(text)
                os.replace(tmp, path)
        if out.stderr:
            sys.stderr.write(out.stderr)
        return out.code
    requested = list(args.inputs(args))
    paths = list(dict.fromkeys(requested))
    if requested.count(STDIO) > 1:
        print("mrlr: stdin (-) can be used once", file=sys.stderr)
        return EXIT_USAGE
    inputs = {}
    for path in paths:
        try:
            if path == STDIO:
                inputs[path] = sys.stdin.buffer.read()
            else:
                with open(path, "rb") as fh:
                    inputs[path] = fh.read()
        except OSError as exc:
            print("mrlr: %s: %s" % (path, exc.strerror), file=sys.stderr)
            return EXIT_USAGE

    out = run(args, inputs)
    if out.stdout:
        sys.stdout.write(out.stdout)
    for path, text in out.writes:
        if path == STDIO:
            sys.stdout.write(text)
        else:
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8", newline="") as fh:
                fh.write(text)
            os.replace(tmp, path)
    if out.stderr:
        sys.stderr.write(out.stderr)
    return out.code
