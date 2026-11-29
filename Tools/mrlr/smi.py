"""SMI IPBuilder formats: pure parsers (file I/O is the caller's job).

Formats are documented in ``Prototypes/SMI/simulate_recipe_log.py`` (the
reference implementation). This is the same parser as the GraphView
prototype's ``smi.py``; parsing logic here is pure functions over
already-loaded text/bytes, returning frozen structures.

Raw setpoints are engineering * 10; conversion to engineering units happens in
the converter (convert_smi.smi_to_recipe), not here — this module reports the file
contents faithfully. Likewise recipe durations are reported in the tool's own
ticks; conversion to seconds (SMI_TICK_S) happens in the converter.
"""

from __future__ import annotations

import csv
import re
import struct
from dataclasses import dataclass
from datetime import datetime

SCALE_FACTOR = 10  # raw setpoint == round(engineering * SCALE_FACTOR)

# Clock model (Spec 01 §3). IPBuilder counts recipe time in ticks it calls
# seconds ("nominal seconds"); the datalog writes one row per tick. Measured
# 2026-11 on two independent clocks (the logging PC's timestamps and an
# NTP-disciplined host timing layer changes): one tick lasts 1.0295 s
# (long layers 1.029-1.031). Unit: seconds per tick.
SMI_TICK_S = 1.0295

# Engineering unit per device type (inferred; cosmetic, unit_provenance=inferred).
UNIT_BY_TYPE = {
    "MFC": "sccm", "LPMFC": "sccm", "LPDMFC": "sccm", "LDPMFC": "sccm",
    "PC": "Torr", "PRESS": "Torr", "Press": "Torr",
    "TEMP": "C", "ROT": "rpm", "PIEZO": "%", "SEN": "", "Sen": "",
}

# The channel that carries the overall process state (IDLE/HEAT/DEPOSIT/...).
LABEL_CHANNEL = "LABEL"


# --------------------------------------------------------------------------- #
# .rcp recipe
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class SmiChannel:
    """One channel across all steps; identity is POSITION in the file."""

    block_id: int                    # opaque, varies per recipe
    enabled: bool
    setpoints: tuple[int, ...]       # raw ints (engineering * 10)
    ramp_flags: tuple[int, ...]      # 1 = LinRamp, 0 = None
    state_codes: tuple[int, ...]     # index into the channel's state enum


@dataclass(frozen=True)
class SmiRecipe:
    n_steps: int
    n_channels: int
    durations_ticks: tuple[int, ...]  # tool ticks ("nominal seconds"), see SMI_TICK_S
    loops: int
    channels: tuple[SmiChannel, ...]


_INT_RE = re.compile(r"-?\d+")
_TOKEN_RE = re.compile(r"[^\s,]+")


def _int(tok: str) -> int:
    if not _INT_RE.fullmatch(tok):
        raise ValueError("not an integer: %r (old recipe format?)" % tok)
    return int(tok)


def parse_rcp(text: str) -> SmiRecipe:
    """Parse .rcp text (current format only).

    Token-based: whitespace- or comma-separated, so IPBuilder's comma-separated
    ``Runtime.RCP`` copy parses too. Old-format recipes (decimal setpoints,
    different flag position) raise ValueError, as do truncated files and
    trailing data.
    """
    tokens = _TOKEN_RE.findall(text)
    pos = 0

    def take(n: int) -> tuple[int, ...]:
        nonlocal pos
        if pos + n > len(tokens):
            raise ValueError("recipe truncated")
        out = tuple(_int(t) for t in tokens[pos:pos + n])
        pos += n
        return out

    def take_flag() -> bool:
        nonlocal pos
        if pos >= len(tokens):
            raise ValueError("recipe truncated")
        flag = tokens[pos]
        pos += 1
        if flag not in ("True", "False"):
            raise ValueError("expected True/False, got %r (old recipe format?)"
                             % flag)
        return flag == "True"

    n_steps, n_channels = take(2)
    durations = take(n_steps)
    (loops,) = take(1)
    channels = []
    for _ in range(n_channels):
        (block_id,) = take(1)
        enabled = take_flag()
        channels.append(SmiChannel(
            block_id=block_id, enabled=enabled,
            setpoints=take(n_steps), ramp_flags=take(n_steps),
            state_codes=take(n_steps)))
    if pos != len(tokens):
        raise ValueError("trailing data after last channel")

    return SmiRecipe(n_steps, n_channels, durations, loops, tuple(channels))



_ENABLE_COL = 14  # the True/False flag starts at this column on a channel's first line


def format_rcp(recipe: SmiRecipe) -> str:
    """SmiRecipe -> .rcp text in IPBuilder's layout (CRLF; numeric rows are " " + "  ".join(values) + " ";
    a channel line pads " <block id>" to column 14, then True/False). Inverse of parse_rcp for files in
    that layout (checked byte for byte against real recipes by SMI_Recipe_Format's tests)."""
    def row(values) -> str:
        return " " + "  ".join(str(v) for v in values) + " "

    if len(recipe.durations_ticks) != recipe.n_steps or len(recipe.channels) != recipe.n_channels:
        raise ValueError("recipe counts are inconsistent")
    lines = [row((recipe.n_steps, recipe.n_channels)), row(recipe.durations_ticks), row((recipe.loops,))]
    for ch in recipe.channels:
        for arr in (ch.setpoints, ch.ramp_flags, ch.state_codes):
            if len(arr) != recipe.n_steps:
                raise ValueError("a channel has %d values for %d steps" % (len(arr), recipe.n_steps))
        lines.append((" " + str(ch.block_id)).ljust(_ENABLE_COL) + ("True" if ch.enabled else "False"))
        lines.append(row(ch.setpoints))
        lines.append(row(ch.ramp_flags))
        lines.append(row(ch.state_codes))
    return "\r\n".join(lines) + "\r\n"


# --------------------------------------------------------------------------- #
# IPBUILDER.CFG channel/state definition
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class SmiChannelDef:
    """Definition of a channel position: name, type, analog no., unit, states."""

    pos: int
    name: str
    display: str                     # display name (second string of the record)
    dev_type: str
    analog_no: int | None            # nn of "<TYPE>_<nn>": AO nn setpoint, AI nn readback
    ramp_no: int | None              # None for state-only channels/sensors
    unit: str
    states: tuple[str, ...]          # index == state code


_TYPE_RE = re.compile(r"^([A-Za-z][A-Za-z0-9/ ]*)_(\d+)$")
_RAMP_RE = re.compile(r"^Ramp(\d+)$", re.IGNORECASE)
_PRINTABLE = set(range(0x20, 0x7F)) | {0x09}


def _tokenize_cfg(data: bytes) -> tuple[str, ...]:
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
    return tuple(tokens)


def parse_cfg(data: bytes) -> tuple[SmiChannelDef, ...]:
    """Parse IPBUILDER.CFG into channel defs in .rcp position order."""
    count = struct.unpack_from("<H", data, 0)[0]
    tokens = _tokenize_cfg(data)

    # Records are delimited by the "<name>,0" marker token.
    marker_idx = [i for i, t in enumerate(tokens) if t.endswith(",0")]
    defs = []
    for k, start in enumerate(marker_idx):
        end = marker_idx[k + 1] if k + 1 < len(marker_idx) else len(tokens)
        rec = tokens[start:end]

        name = rec[0][:-2]
        display = rec[1] if len(rec) > 1 else name
        dev_type = None
        analog_no = None
        ramp_no = None
        states: tuple[str, ...] = ()
        j = 2  # rec[1] is the display name; the type label follows
        if j < len(rec):
            m = _TYPE_RE.match(rec[j])
            if m:
                dev_type = m.group(1).strip()
                analog_no = int(m.group(2))
                j += 1
        if j < len(rec):
            rm = _RAMP_RE.match(rec[j])
            if rm:
                ramp_no = int(rm.group(1))
                j += 1
        if j < len(rec) and rec[j] == "STATE":
            states = tuple(rec[j + 1:])

        defs.append(SmiChannelDef(
            pos=len(defs), name=name, display=display, dev_type=dev_type or "",
            analog_no=analog_no, ramp_no=ramp_no,
            unit=UNIT_BY_TYPE.get(dev_type or "", ""), states=states))

    return tuple(defs[:count])  # header count == number of .rcp channel slots



# --------------------------------------------------------------------------- #
# Datalog CSV (real run log)
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class SmiDatalog:
    """One run's log: one row per tool tick (SMI_TICK_S), columns as raw I/O
    indices (no names).

    Row 0 carries the *previous* run's state (stale logger state); the run
    proper starts on row 1. ``layer`` is the 1-based recipe step index — the
    recipe<->log alignment key. ``elapsed_s`` is from the logging PC's
    timestamps (1 s resolution, ~3% slower than row count: evidence, not
    ground truth). Tuples-of-tuples keep the structure immutable; convert to
    numpy at the use site for math.
    """

    n_rows: int
    elapsed_s: tuple[int, ...]        # seconds since first row (PC clock)
    process_state: tuple[str, ...]    # RUN/PAUSE/...
    layer: tuple[int, ...]            # 1-based step index
    total_layer: tuple[int, ...]      # step count of the running recipe
    di: tuple[tuple[int, ...], ...]         # [row][DI 1..n]
    do: tuple[tuple[int, ...], ...]         # [row][DO 1..n]
    analog_in: tuple[tuple[float, ...], ...]   # [row][AI 1..n]
    analog_out: tuple[tuple[float, ...], ...]  # [row][AO 1..n]


def _group_indices(header: list[str], prefix: str) -> tuple[int, ...]:
    """Column indices of prefix1, prefix2, ... in numeric order."""
    pat = re.compile(r"^%s(\d+)$" % prefix)
    found = sorted((int(m.group(1)), i) for i, h in enumerate(header)
                   if (m := pat.match(h)))
    return tuple(i for _, i in found)


def parse_datalog(text: str) -> SmiDatalog:
    """Parse datalog text. The header is the line starting 'Date,'; groups
    are located by column name (DI*, DO*, AI*, AO*). Rows that are short or
    whose timestamp doesn't parse are skipped."""
    lines = text.splitlines()
    first = next((i for i, ln in enumerate(lines) if ln.startswith("Date,")),
                 None)
    if first is None:
        raise ValueError("no 'Date,...' header line found")
    header = [h.strip() for h in next(csv.reader([lines[first]]))]
    col = {h: i for i, h in enumerate(header)}
    missing = [c for c in ("Time", "State", "Layer", "Total Layer") if c not in col]
    if missing:
        raise ValueError("not a datalog: header lacks %s" % ", ".join(missing))
    i_di, i_do = _group_indices(header, "DI"), _group_indices(header, "DO")
    i_ai, i_ao = _group_indices(header, "AI"), _group_indices(header, "AO")

    elapsed, proc, layer, total, di, do, ai, ao = ([] for _ in range(8))
    t0 = None
    for cells in csv.reader(lines[first + 1:]):
        if len(cells) < len(header) // 2:
            continue
        cells = [c.strip() for c in cells]
        try:
            ts = datetime.strptime(cells[col["Date"]] + " " + cells[col["Time"]],
                                   "%m/%d/%Y %I:%M:%S %p")
        except (IndexError, ValueError):
            continue
        if t0 is None:
            t0 = ts
        proc.append(cells[col["State"]])
        layer.append(int(cells[col["Layer"]]))
        total.append(int(cells[col["Total Layer"]]))
        di.append(tuple(int(cells[i]) for i in i_di))
        do.append(tuple(int(cells[i]) for i in i_do))
        ai.append(tuple(float(cells[i]) for i in i_ai))
        ao.append(tuple(float(cells[i]) for i in i_ao))
        elapsed.append(int((ts - t0).total_seconds()))

    return SmiDatalog(
        n_rows=len(elapsed), elapsed_s=tuple(elapsed),
        process_state=tuple(proc), layer=tuple(layer), total_layer=tuple(total),
        di=tuple(di), do=tuple(do),
        analog_in=tuple(ai), analog_out=tuple(ao))

