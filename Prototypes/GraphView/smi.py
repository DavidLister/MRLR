"""SMI IPBuilder format boundary: pure parsers + thin impure file readers.

Formats are documented in ``Prototypes/SMI/simulate_recipe_log.py`` (the
reference implementation); parsing logic here is adapted from it into pure
functions over already-loaded text/bytes, returning frozen structures.

Raw setpoints are engineering * 10; conversion to engineering units happens in
the projection (project.smi_to_graph), not here — this module reports the file
contents faithfully.
"""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass
from datetime import datetime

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
    durations_s: tuple[int, ...]
    loops: int
    channels: tuple[SmiChannel, ...]


def parse_rcp(text: str) -> SmiRecipe:
    lines = text.split("\r\n")
    if lines and lines[-1] == "":
        lines.pop()

    def ints(line: str) -> tuple[int, ...]:
        return tuple(int(tok) for tok in line.split())

    n_steps, n_channels = ints(lines[0])
    durations = ints(lines[1])
    loops = int(lines[2].split()[0])

    channels = []
    idx = 3
    for _ in range(n_channels):
        id_parts = lines[idx].split()
        channels.append(SmiChannel(
            block_id=int(id_parts[0]),
            enabled=id_parts[1] == "True",
            setpoints=ints(lines[idx + 1]),
            ramp_flags=ints(lines[idx + 2]),
            state_codes=ints(lines[idx + 3])))
        idx += 4

    return SmiRecipe(n_steps, n_channels, durations, loops, tuple(channels))


def impure_read_rcp(path: str) -> SmiRecipe:
    with open(path, "r", encoding="ascii", newline="") as fh:
        return parse_rcp(fh.read())


# --------------------------------------------------------------------------- #
# IPBUILDER.CFG channel/state definition
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class SmiChannelDef:
    """Definition of a channel position: name, type, ramp no., unit, states."""

    pos: int
    name: str
    dev_type: str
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
        dev_type = None
        ramp_no = None
        states: tuple[str, ...] = ()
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
            states = tuple(rec[j + 1:])

        defs.append(SmiChannelDef(
            pos=len(defs), name=name, dev_type=dev_type or "", ramp_no=ramp_no,
            unit=UNIT_BY_TYPE.get(dev_type or "", ""), states=states))

    return tuple(defs[:count])  # header count == number of .rcp channel slots


def impure_read_cfg(path: str) -> tuple[SmiChannelDef, ...]:
    with open(path, "rb") as fh:
        return parse_cfg(fh.read())


# --------------------------------------------------------------------------- #
# Datalog CSV (real run log)
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class SmiDatalog:
    """One run's 1 Hz log. Column groups are raw I/O indices (no names).

    ``analog_in``/``analog_out`` rows are aligned with ``elapsed_s``; digital
    groups are ints (0/1). ``layer`` is the 1-based recipe step index — the
    recipe<->log alignment key. Tuples-of-tuples keep the structure immutable;
    convert to numpy at the use site for math.
    """

    n_rows: int
    elapsed_s: tuple[int, ...]        # seconds since first row
    process_state: tuple[str, ...]    # RUN/...
    layer: tuple[int, ...]            # 1-based step index
    di: tuple[tuple[int, ...], ...]         # [row][DI 1..32]
    do: tuple[tuple[int, ...], ...]         # [row][DO 1..160]
    analog_in: tuple[tuple[float, ...], ...]   # [row][AI 1..80]
    analog_out: tuple[tuple[float, ...], ...]  # [row][AO 1..80]


def parse_datalog(text: str) -> SmiDatalog:
    lines = text.splitlines()
    # 4 preamble lines: title, version, group names, group counts; then header.
    counts = tuple(int(tok) for tok in lines[3].split(","))
    n_di, n_do, n_ai, n_ao = counts
    header = [h.strip() for h in lines[4].split(",")]
    n_meta = header.index("DI1")

    elapsed, proc, layer, di, do, ai, ao = [], [], [], [], [], [], []
    t0 = None
    for line in lines[5:]:
        if not line.strip():
            continue
        cells = [c.strip() for c in line.split(",")]
        ts = datetime.strptime(cells[0] + " " + cells[1], "%m/%d/%Y %I:%M:%S %p")
        if t0 is None:
            t0 = ts
        proc.append(cells[2])
        layer.append(int(cells[5]))
        base = n_meta
        di.append(tuple(int(c) for c in cells[base:base + n_di]))
        base += n_di
        do.append(tuple(int(c) for c in cells[base:base + n_do]))
        base += n_do
        ai.append(tuple(float(c) for c in cells[base:base + n_ai]))
        base += n_ai
        ao.append(tuple(float(c) for c in cells[base:base + n_ao]))
        elapsed.append(int((ts - t0).total_seconds()))

    return SmiDatalog(
        n_rows=len(elapsed), elapsed_s=tuple(elapsed),
        process_state=tuple(proc), layer=tuple(layer),
        di=tuple(di), do=tuple(do),
        analog_in=tuple(ai), analog_out=tuple(ao))


def impure_read_datalog(path: str) -> SmiDatalog:
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        return parse_datalog(fh.read())
