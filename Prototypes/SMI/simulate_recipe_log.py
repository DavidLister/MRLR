#!/usr/bin/env python3
"""Simulate a datalog from an SMI MOCVD IPBuilder recipe.

Standalone, single-file, standard-library-only. Give it a machine config
(``IPBUILDER.CFG``) and a recipe (``.rcp``); it prints/writes a time-series CSV
of what the datalog *should* look like for an uninterrupted run: every analog
channel's commanded value (MFC / pressure / temperature / rotation "position")
and every valve/line's decoded state, sampled at 1 Hz (or one row per step).

    python3 simulate_recipe_log.py IPBUILDER.CFG recipe.rcp [out.csv] [--per-step]

This file is meant as a portable starting point for parsing these formats in
other projects -- the parsers below are deliberately small and self-describing.

--------------------------------------------------------------------------------
FORMAT NOTES (reverse-engineered)

.rcp recipe -- ASCII, CRLF line endings, each numeric row is
" " + "  ".join(values) + " " (leading space, two-space separators, trailing):

    <nSteps>  <nChannels>
    <dur_1> ... <dur_n>              # step durations in SECONDS
    <loops>                          # loop count (0 in known recipes)
    <blockId>            <True|False># per channel: opaque id (varies per recipe) + enable
    <setpoint_1..n>                  #   raw setpoints, raw = engineering * 10
    <rampflag_1..n>                  #   1 = LinRamp, 0 = None
    <statecode_1..n>                 #   index into the channel's state enum
    ... nChannels blocks (channel identity == POSITION, not blockId)

IPBUILDER.CFG -- binary: 2-byte little-endian channel count, then one record per
channel as a run of length-prefixed ASCII strings (2-byte LE length + bytes),
each followed by a binary geometry block. The per-channel string run is:
"<name>,0", "<name>", "<TYPE>_<nn>", "Ramp<nn>", optional "STATE" then the state
labels in code order. Record order == .rcp block order.

Scale: raw setpoint = round(engineering * 10). Ramp model (validated against
real datalogs): a LinRamp step ramps linearly from the previous step's final
value to the target, reaching it on the step's last second; a None step steps to
the target immediately and holds. States never ramp.
"""

from __future__ import annotations

import argparse
import csv
import re
import struct
import sys

SCALE_FACTOR = 10  # raw setpoint == round(engineering * SCALE_FACTOR)

# Engineering unit per device type (inferred; cosmetic).
UNIT_BY_TYPE = {
    "MFC": "sccm", "LPMFC": "sccm", "LPDMFC": "sccm", "LDPMFC": "sccm",
    "PC": "Torr", "PRESS": "Torr", "Press": "Torr",
    "TEMP": "C", "ROT": "rpm", "PIEZO": "%", "SEN": "", "Sen": "",
}

# The channel that carries the overall process state (IDLE/HEAT/DEPOSIT/...).
LABEL_CHANNEL = "LABEL"


# --------------------------------------------------------------------------- #
# .rcp recipe parser
# --------------------------------------------------------------------------- #

class Channel:
    """One control channel across all steps (one value per step in each list)."""

    def __init__(self, block_id, enabled, setpoints, ramp_flags, state_codes):
        self.block_id = block_id          # opaque, per-recipe (not the ramp no.)
        self.enabled = enabled
        self.setpoints = setpoints        # raw ints (engineering * 10)
        self.ramp_flags = ramp_flags      # 1 = LinRamp, 0 = None
        self.state_codes = state_codes    # index into the channel's state enum


class Recipe:
    def __init__(self, n_steps, n_channels, durations_sec, loops, channels):
        self.n_steps = n_steps
        self.n_channels = n_channels
        self.durations_sec = durations_sec
        self.loops = loops
        self.channels = channels


def read_rcp(path):
    with open(path, "r", encoding="ascii", newline="") as fh:
        lines = fh.read().split("\r\n")
    if lines and lines[-1] == "":
        lines.pop()

    def ints(line):
        return [int(tok) for tok in line.split()]

    n_steps, n_channels = ints(lines[0])
    durations = ints(lines[1])
    loops = int(lines[2].split()[0])

    channels = []
    idx = 3
    for _ in range(n_channels):
        id_parts = lines[idx].split()
        block_id = int(id_parts[0])
        enabled = id_parts[1] == "True"
        channels.append(Channel(
            block_id, enabled,
            ints(lines[idx + 1]), ints(lines[idx + 2]), ints(lines[idx + 3])))
        idx += 4

    return Recipe(n_steps, n_channels, durations, loops, channels)


# --------------------------------------------------------------------------- #
# IPBUILDER.CFG parser -> channel/state definition
# --------------------------------------------------------------------------- #

_TYPE_RE = re.compile(r"^([A-Za-z][A-Za-z0-9/ ]*)_(\d+)$")
_RAMP_RE = re.compile(r"^Ramp(\d+)$", re.IGNORECASE)
_PRINTABLE = set(range(0x20, 0x7F)) | {0x09}


class ChannelDef:
    """Definition of a channel position: name, type, ramp no., unit, states."""

    def __init__(self, pos, name, dev_type, ramp_no, unit, states):
        self.pos = pos
        self.name = name
        self.dev_type = dev_type
        self.ramp_no = ramp_no            # None for state-only channels/sensors
        self.unit = unit
        self.states = states              # list; index == state code

    def state_text(self, code):
        if 0 <= code < len(self.states):
            return self.states[code]
        return "STATE_%d" % code


def _tokenize_cfg(data):
    """Ordered length-prefixed ASCII strings, skipping binary padding."""
    tokens = []
    i, n = 0, len(data)
    while i + 2 <= n:
        length = struct.unpack_from("<H", data, i)[0]
        if 2 <= length <= 40 and i + 2 + length <= n:
            chunk = data[i + 2:i + 2 + length]
            if all(b in _PRINTABLE for b in chunk):
                tokens.append(chunk.decode("ascii").rstrip("\t "))
                i += 2 + length
                continue
        i += 1
    return tokens


def read_cfg(path):
    """Parse IPBUILDER.CFG into a list of ChannelDef in .rcp position order."""
    with open(path, "rb") as fh:
        data = fh.read()
    count = struct.unpack_from("<H", data, 0)[0]
    tokens = _tokenize_cfg(data)

    # Records are delimited by the "<name>,0" marker token.
    marker_idx = [i for i, t in enumerate(tokens) if t.endswith(",0")]
    defs = []
    for k, start in enumerate(marker_idx):
        end = marker_idx[k + 1] if k + 1 < len(marker_idx) else len(tokens)
        rec = tokens[start:end]

        name = rec[0][:-2]
        dev_type = ramp_no = None
        states = []
        j = 2  # rec[1] is the display name; the type label follows
        if j < len(rec):
            m = _TYPE_RE.match(rec[j])
            if m:
                dev_type = m.group(1).strip()
                j += 1
        if j < len(rec):
            rm = _RAMP_RE.match(rec[j])
            if rm:
                ramp_no = int(rm.group(1))
                j += 1
        if j < len(rec) and rec[j] == "STATE":
            states = rec[j + 1:]

        defs.append(ChannelDef(
            len(defs), name, dev_type or "", ramp_no,
            UNIT_BY_TYPE.get(dev_type or "", ""), states))

    return defs[:count]  # header count == number of .rcp channel slots


# --------------------------------------------------------------------------- #
# Simulation
# --------------------------------------------------------------------------- #

def _clock(seconds):
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return "%d:%02d:%02d" % (h, m, s)


def _position_series(setpoints_raw, ramp_flags, durations, per_step, idle=0.0):
    """Per-sample engineering values for one channel across the whole timeline.

    A ramp on step 0 ramps from ``idle`` (the value the channel sits at before
    the run) to the step-0 target -- the machine does this at run start.  The
    CFG doesn't carry idle values, so we assume 0 here; that is exact for the
    temperature channels (idle 0), which are the ones that ramp at start.
    """
    out = []
    prev_end = idle
    for i, dur in enumerate(durations):
        target = setpoints_raw[i] / SCALE_FACTOR
        ramping = ramp_flags[i] == 1
        if per_step:
            out.append(round(target, 3))
        else:
            for j in range(dur):
                if ramping and dur > 0:
                    val = prev_end + (target - prev_end) * (j + 1) / dur
                else:
                    val = target
                out.append(round(val, 3))
        prev_end = target
    return out


def simulate(recipe, defs, per_step=False):
    """Return (header, rows) for the simulated log."""
    if len(defs) < recipe.n_channels:
        raise SystemExit("CFG defines %d channels but recipe has %d"
                         % (len(defs), recipe.n_channels))
    defs = defs[:recipe.n_channels]
    durations = recipe.durations_sec

    # Map each sample to its step index and elapsed seconds.
    sample_step, sample_elapsed = [], []
    t = 0
    for i, d in enumerate(durations):
        reps = 1 if per_step else d
        for _ in range(reps):
            sample_step.append(i)
            sample_elapsed.append(t)
            t += d if per_step else 1

    # Find the process-state (LABEL) channel.
    label_ch = label_def = None
    for ch, cd in zip(recipe.channels, defs):
        if cd.name == LABEL_CHANNEL:
            label_ch, label_def = ch, cd
            break

    # Columns: fixed meta, then per channel a position (if analog) and/or state.
    header = ["elapsed_s", "elapsed", "layer", "step_seconds", "process_state"]
    positions = {}
    col_specs = []  # (kind, channel, def)
    for ch, cd in zip(recipe.channels, defs):
        if cd.name == LABEL_CHANNEL:
            continue
        if cd.ramp_no is not None:
            header.append("%s (%s)" % (cd.name, cd.unit) if cd.unit else cd.name)
            positions[cd.pos] = _position_series(
                ch.setpoints, ch.ramp_flags, durations, per_step)
            col_specs.append(("pos", ch, cd))
        if cd.states:
            header.append("%s state" % cd.name)
            col_specs.append(("state", ch, cd))

    rows = []
    for k, step_i in enumerate(sample_step):
        proc = (label_def.state_text(label_ch.state_codes[step_i])
                if label_ch is not None else "")
        row = [sample_elapsed[k], _clock(sample_elapsed[k]),
               step_i + 1, durations[step_i], proc]
        for kind, ch, cd in col_specs:
            if kind == "pos":
                row.append(positions[cd.pos][k])
            else:
                row.append(cd.state_text(ch.state_codes[step_i]))
        rows.append(row)

    return header, rows


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cfg", help="IPBUILDER.CFG (channel/state definition)")
    ap.add_argument("rcp", help="recipe .rcp file")
    ap.add_argument("output", nargs="?", help="output CSV (default: stdout)")
    ap.add_argument("--per-step", action="store_true",
                    help="one row per recipe step instead of 1 Hz samples")
    args = ap.parse_args(argv)

    defs = read_cfg(args.cfg)
    recipe = read_rcp(args.rcp)
    header, rows = simulate(recipe, defs, per_step=args.per_step)

    if args.output:
        with open(args.output, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(header)
            w.writerows(rows)
        print("wrote %s  (%d rows, %d channels)"
              % (args.output, len(rows), recipe.n_channels), file=sys.stderr)
    else:
        w = csv.writer(sys.stdout)
        w.writerow(header)
        w.writerows(rows)


if __name__ == "__main__":
    main()
