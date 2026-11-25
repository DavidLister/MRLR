"""Synthetic SMI IPBuilder files for tests: made-up channels and recipe.

This repository is public, so tests never use real recipes or tool
configuration. These pure functions build a small IPBUILDER.CFG (bytes) and
.rcp (text) in the vendor formats documented in
``Prototypes/SMI/simulate_recipe_log.py``. The recipe exercises the cases the
projection must get right:

- a LinRamp on step 0 (ramps from the idle value, not the step-0 target)
- LinRamps between steps, and a LinRamp whose start equals its target
- plain steps (jump at step start, hold)
- discrete states on an MFC (run/vent) and a state-only valve
- the LABEL pseudo-channel (nominal steps), with one label spanning two steps
"""

from __future__ import annotations

import struct

# (name, type label, ramp label or None, state labels)
CHANNELS: tuple[tuple[str, str, str | None, tuple[str, ...]], ...] = (
    ("LABEL", "SEN_90", None, ("IDLE", "HEAT", "GROW", "COOL")),
    ("TEMP_A", "TEMP_01", "Ramp01", ()),
    ("PRESS_A", "PC_02", "Ramp02", ()),
    ("MFC_A", "MFC_03", "Ramp03", ("RUN", "VENT")),
    ("MFC_B", "MFC_04", "Ramp04", ()),
    ("VALVE_A", "VALVE_05", None, ("CLOSED", "OPEN")),
)

DURATIONS_TICKS = (10, 20, 30, 15, 10)

# Per channel: engineering setpoints, ramp flags (1 = LinRamp), state codes.
STEPS: dict[str, tuple[tuple[float, ...], tuple[int, ...], tuple[int, ...]]] = {
    "LABEL":   ((0, 0, 0, 0, 0),              (0, 0, 0, 0, 0), (0, 1, 2, 2, 3)),
    "TEMP_A":  ((40, 600, 1000, 1000, 300),   (1, 1, 1, 0, 1), (0, 0, 0, 0, 0)),
    "PRESS_A": ((100, 100, 200, 200, 100),    (0, 0, 1, 1, 0), (0, 0, 0, 0, 0)),
    "MFC_A":   ((0, 0, 50.5, 75.3, 0),        (0, 0, 0, 1, 0), (1, 1, 0, 0, 1)),
    "MFC_B":   ((1000, 2000, 2000, 1500, 1000), (0, 1, 0, 1, 1), (0, 0, 0, 0, 0)),
    "VALVE_A": ((0, 0, 0, 0, 0),              (0, 0, 0, 0, 0), (0, 0, 1, 1, 0)),
}


def _lp(s: str) -> bytes:
    """2-byte little-endian length-prefixed ASCII string."""
    b = s.encode("ascii")
    return struct.pack("<H", len(b)) + b


def cfg_bytes() -> bytes:
    """IPBUILDER.CFG: channel count, then per channel its string run and a
    binary block (zeros stand in for the vendor's geometry data)."""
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


def _row(values) -> str:
    return " " + "  ".join(str(v) for v in values) + " "


def rcp_text() -> str:
    """.rcp recipe: CRLF lines, raw setpoints = engineering * 10."""
    lines = [_row((len(DURATIONS_TICKS), len(CHANNELS))),
             _row(DURATIONS_TICKS), _row((0,))]
    for k, (name, _, _, _) in enumerate(CHANNELS):
        setpoints, ramps, states = STEPS[name]
        lines.append(" %d            True" % (1000 + k))
        lines.append(_row(round(v * 10) for v in setpoints))
        lines.append(_row(ramps))
        lines.append(_row(states))
    return "\r\n".join(lines) + "\r\n"
