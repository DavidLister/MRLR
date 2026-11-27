"""SMI IPBuilder datalog -> RunLog (streaming). Pure row parsing over lines; file I/O only in `impure_read_smi_log`.

Columns as the vendor writes them: Date, Time, State, ..., Layer, Total Layer, ..., Loop Counter, DI*, DO*, AI*, AO*.
AO columns are the command echoes (engineering units as logged), AI the readbacks, DO the discrete outputs. Unlike
`smi.parse_datalog` (whole file in memory), this streams: a GB-size log is summarised in one pass.
"""

from __future__ import annotations

import csv
import hashlib
import math
import os
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from .runlog import Clock, LogRow, RunLog, Source, summarize
from .smi import SMI_TICK_S

_REQUIRED = ("Date", "Time", "State", "Layer", "Total Layer")


@dataclass(frozen=True)
class SmiLogLayout:
    col: dict
    echo: tuple[int, ...]
    readback: tuple[int, ...]
    dout: tuple[int, ...]
    echo_keys: tuple[str, ...]
    readback_keys: tuple[str, ...]
    dout_keys: tuple[str, ...]
    width: int


def _group(header, prefix):
    pat = re.compile(r"^%s(\d+)$" % prefix)
    found = sorted((int(m.group(1)), i, h) for i, h in enumerate(header) if (m := pat.match(h)))
    return tuple(i for _, i, _ in found), tuple(h for _, _, h in found)


def layout(header_line: str) -> SmiLogLayout:
    header = [h.strip() for h in next(csv.reader([header_line]))]
    while header and not header[-1]:
        header.pop()
    col = {h: i for i, h in enumerate(header)}
    missing = [c for c in _REQUIRED if c not in col]
    if missing:
        raise ValueError("not a datalog: header lacks %s" % ", ".join(missing))
    ie, ke = _group(header, "AO")
    ir, kr = _group(header, "AI")
    io, ko = _group(header, "DO")
    return SmiLogLayout(col, ie, ir, io, ke, kr, ko, len(header))


@dataclass
class Counts:
    """Mutable tallies filled while iterating (bad rows, NUL lines); read after the iterator is exhausted."""

    bad_rows: int = 0
    nul_lines: int = 0
    truncated: bool = False


def iter_rows(lines: Iterable[str], lay: SmiLogLayout, counts: Counts) -> Iterator[LogRow]:
    """Data lines (after the header) -> LogRow. Malformed rows are counted, not raised: a tool log's tail can be cut or
    zero-filled. `counts` is the one piece of state, owned by the caller.

    The vendor's Loop Counter is 1-based inside a loop (1, 2, 3 for three passes) and 0 outside: loop_pass is
    counter - 1 (red team 2026-11-27: treating it as 0-based discarded every loop's first pass). A second header line
    is an error (columns could have moved). Non-finite values make the row bad."""
    col = lay.col
    i_loop = col.get("Loop Counter")
    last_line = ""
    for line in lines:
        last_line = line
        if "\x00" in line:
            counts.nul_lines += 1
            line = line.replace("\x00", "")
            if not line.strip():
                continue
        if line.startswith("Date,"):
            raise ValueError("a second header line in the log: columns may have changed; split the file")
        cells = line.rstrip("\r\n").split(",")
        if len(cells) < lay.width:
            counts.bad_rows += 1
            continue
        try:
            row = LogRow(
                step=int(cells[col["Layer"]]), total_steps=int(cells[col["Total Layer"]]),
                loop_pass=max(int(cells[i_loop]) - 1, 0) if i_loop is not None else 0,
                state=cells[col["State"]].strip(),
                stamp=f"{cells[col['Date']].strip()} {cells[col['Time']].strip()}",
                echo=tuple(float(cells[i]) for i in lay.echo), readback=tuple(float(cells[i]) for i in lay.readback),
                dout="".join("1" if cells[i].strip() == "1" else "0" for i in lay.dout))
        except ValueError:
            counts.bad_rows += 1
            continue
        if not all(math.isfinite(v) for v in row.echo) or not all(math.isfinite(v) for v in row.readback):
            counts.bad_rows += 1
            continue
        yield row
    if last_line and not last_line.endswith("\n"):
        counts.truncated = True


def impure_read_smi_log(path: str, *, name: str | None = None, hash_file: bool = True) -> RunLog:
    """Stream one datalog file into a RunLog."""
    counts = Counts()
    sha = hashlib.sha256() if hash_file else None
    size = os.path.getsize(path)
    with open(path, "rb") as fb:
        if sha:
            for chunk in iter(lambda: fb.read(1 << 20), b""):
                sha.update(chunk)
    with open(path, "r", encoding="latin-1", newline="") as fh:
        lay = None
        for line in fh:
            if line.startswith("Date,"):
                lay = layout(line)
                break
        if lay is None:
            raise ValueError("no 'Date,...' header line found")
        rows = iter_rows(fh, lay, counts)
        log = summarize(rows, echo_keys=lay.echo_keys, readback_keys=lay.readback_keys, dout_keys=lay.dout_keys,
                        source=Source("smi-ipbuilder-datalog", name or os.path.basename(path), size,
                                      sha.hexdigest() if sha else None),
                        clock=Clock("tool_pc", SMI_TICK_S, 1.0, None))
    from dataclasses import replace
    return replace(log, integrity=replace(log.integrity, bad_rows=counts.bad_rows, nul_lines=counts.nul_lines,
                                          truncated=counts.truncated))
