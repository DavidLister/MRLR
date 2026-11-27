"""RunLog v0 (Spec 00 §8): a tool log as per-segment summaries, a pure projection of its rows.

A *segment* is a maximal run of rows with constant (step, loop pass, tool state). Each segment carries summary
statistics of the logged command echoes (setpoints), readbacks and discrete outputs, so `align` and `match` never
need the raw rows (tool logs reach GB size). Raw rows stay in the vendor file; ``source`` points at it.

Units: values are in raw log units keyed by raw column (no SystemDefinition needed to build a RunLog). The row index
is the time base: one row per tool tick (``clock.tick_s``, seconds). Stamps are kept as recorded (strings, no zone):
they are evidence, interpreted through the clock binding (Spec 01 §3). Time integrals are mean x n_rows x tick_s.

Discrete outputs are stored as a histogram of bit patterns, not per-bit fractions: a route is an AND of bits, which
fractions cannot reconstruct. At most ``MAX_PATTERNS`` per segment; ``overflow`` counts rows beyond them.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from .model import frozen_map

FORMAT = "mrlr-runlog"
FORMAT_VERSION = 0
MAX_PATTERNS = 16


@dataclass(frozen=True)
class LogRow:
    """One logged tick, as the importer reads it."""

    step: int                   # 1-based recipe step (position channel)
    total_steps: int            # step count of the running recipe (0 if none)
    loop_pass: int              # 0 on the first pass
    state: str                  # tool state as logged: RUN / PAUSE / IDLE / ...
    stamp: str                  # timestamp as recorded
    echo: tuple[float, ...]     # command echoes, aligned with RunLog.echo_keys
    readback: tuple[float, ...]  # readbacks, aligned with RunLog.readback_keys
    dout: str                   # discrete outputs as a '0'/'1' string, aligned with RunLog.dout_keys


@dataclass(frozen=True)
class EchoStat:
    """A command echo (setpoint) over a segment; raw log units."""

    mode: float
    mode_fraction: float        # fraction of the segment's rows at the mode
    min: float
    max: float
    first: float
    last: float


@dataclass(frozen=True)
class ReadStat:
    """A readback over a segment; raw log units."""

    mean: float
    std: float
    min: float
    max: float
    first: float
    last: float


@dataclass(frozen=True)
class Segment:
    seq: int
    row0: int                   # index of the segment's first row in the log
    n_rows: int
    step: int
    total_steps: int            # most common total-steps value in the segment
    loop_pass: int
    state: str
    stamp_first: str
    stamp_last: str
    echo: Mapping[str, EchoStat]
    readback: Mapping[str, ReadStat]
    dout: tuple[tuple[str, int], ...]   # (bit string, rows), most common first
    dout_overflow: int                  # rows whose pattern is not listed


@dataclass(frozen=True)
class Clock:
    id: str                     # e.g. "tool_pc"
    tick_s: float               # seconds per row (physical)
    stamp_resolution_s: float
    offset_s: tuple[float, float] | None   # stamp - true time, as an interval; None if unknown


@dataclass(frozen=True)
class Integrity:
    rows: int
    bad_rows: int               # malformed rows skipped
    nul_lines: int              # lines containing NUL bytes (zero-filled copies)
    truncated: bool             # the last line was cut


@dataclass(frozen=True)
class Source:
    format: str
    name: str
    size_bytes: int | None
    sha256: str | None


@dataclass(frozen=True)
class RunLog:
    source: Source
    clock: Clock
    integrity: Integrity
    stale_first_row: bool       # segment 0 is one row of the previous run's state
    echo_keys: tuple[str, ...]
    readback_keys: tuple[str, ...]
    dout_keys: tuple[str, ...]
    segments: tuple[Segment, ...]


class _Acc:
    """Streaming accumulator for one segment (internal; never escapes `summarize`)."""

    def __init__(self, seq, row0, row: LogRow, n_echo, n_rb):
        self.seq, self.row0 = seq, row0
        self.key = (row.step, row.loop_pass, row.state)
        self.n = 0
        self.totals = Counter()
        self.stamp_first = row.stamp
        self.stamp_last = row.stamp
        self.echo = [Counter() for _ in range(n_echo)]
        self.echo_first = row.echo
        self.echo_last = row.echo
        self.s = [0.0] * n_rb
        self.ss = [0.0] * n_rb
        self.mn = [math.inf] * n_rb
        self.mx = [-math.inf] * n_rb
        self.rb_first = row.readback
        self.rb_last = row.readback
        self.dout = Counter()

    def add(self, row: LogRow):
        self.n += 1
        self.totals[row.total_steps] += 1
        self.stamp_last = row.stamp
        for c, v in zip(self.echo, row.echo):
            c[v] += 1
        self.echo_last = row.echo
        for i, v in enumerate(row.readback):
            self.s[i] += v
            self.ss[i] += v * v
            if v < self.mn[i]:
                self.mn[i] = v
            if v > self.mx[i]:
                self.mx[i] = v
        self.rb_last = row.readback
        self.dout[row.dout] += 1

    def freeze(self, echo_keys, rb_keys) -> Segment:
        n = self.n
        echo = {}
        for k, c, f, l in zip(echo_keys, self.echo, self.echo_first, self.echo_last):
            mode, cnt = max(c.items(), key=lambda kv: (kv[1], -kv[0]))
            echo[k] = EchoStat(mode, cnt / n, min(c), max(c), f, l)
        rb = {}
        for i, k in enumerate(rb_keys):
            mean = self.s[i] / n
            rb[k] = ReadStat(mean, math.sqrt(max(self.ss[i] / n - mean * mean, 0.0)), self.mn[i], self.mx[i],
                             self.rb_first[i], self.rb_last[i])
        common = self.dout.most_common()
        kept = tuple(common[:MAX_PATTERNS])
        step, loop_pass, state = self.key
        return Segment(self.seq, self.row0, n, step, self.totals.most_common(1)[0][0], loop_pass, state,
                       self.stamp_first, self.stamp_last, frozen_map(echo), frozen_map(rb), kept,
                       sum(c for _, c in common[MAX_PATTERNS:]))


def summarize(rows: Iterable[LogRow], *, echo_keys: Sequence[str], readback_keys: Sequence[str],
              dout_keys: Sequence[str], source: Source, clock: Clock, bad_rows: int = 0, nul_lines: int = 0,
              truncated: bool = False) -> RunLog:
    """Rows -> RunLog. Pure and streaming: holds one segment's accumulators at a time."""
    segs = []
    acc = None
    n_rows = 0
    for i, row in enumerate(rows):
        n_rows += 1
        key = (row.step, row.loop_pass, row.state)
        if acc is None or key != acc.key:
            if acc is not None:
                segs.append(acc.freeze(echo_keys, readback_keys))
            acc = _Acc(len(segs), i, row, len(echo_keys), len(readback_keys))
        acc.add(row)
    if acc is not None:
        segs.append(acc.freeze(echo_keys, readback_keys))
    stale = len(segs) > 1 and segs[0].n_rows == 1
    return RunLog(source, clock, Integrity(n_rows, bad_rows, nul_lines, truncated), stale, tuple(echo_keys),
                  tuple(readback_keys), tuple(dout_keys), tuple(segs))


def pattern_fraction(seg: Segment, dout_keys: Sequence[str], all_on: Sequence[str], all_off: Sequence[str] = ()
                     ) -> float | None:
    """Fraction of the segment's rows whose discrete outputs have every `all_on` bit set and every `all_off` bit
    clear. None if the histogram overflowed (the answer is not recoverable)."""
    if seg.dout_overflow:
        return None
    idx = {k: i for i, k in enumerate(dout_keys)}
    on = [idx[k] for k in all_on]
    off = [idx[k] for k in all_off]
    hit = sum(c for bits, c in seg.dout if all(bits[i] == "1" for i in on) and all(bits[i] == "0" for i in off))
    return hit / seg.n_rows


# ---------------------------------------------------------------- JSON
def runlog_to_obj(log: RunLog) -> dict:
    def seg(s: Segment) -> dict:
        return {"seq": s.seq, "row0": s.row0, "n_rows": s.n_rows, "step": s.step, "total_steps": s.total_steps,
                "loop_pass": s.loop_pass, "state": s.state, "stamp_first": s.stamp_first, "stamp_last": s.stamp_last,
                "echo": {k: [v.mode, v.mode_fraction, v.min, v.max, v.first, v.last] for k, v in s.echo.items()},
                "readback": {k: [v.mean, v.std, v.min, v.max, v.first, v.last] for k, v in s.readback.items()},
                "dout": [[b, n] for b, n in s.dout], "dout_overflow": s.dout_overflow}
    return {"format": FORMAT, "version": FORMAT_VERSION,
            "source": {"format": log.source.format, "name": log.source.name, "size_bytes": log.source.size_bytes,
                       "sha256": log.source.sha256},
            "clock": {"id": log.clock.id, "tick_s": log.clock.tick_s,
                      "stamp_resolution_s": log.clock.stamp_resolution_s,
                      "offset_s": list(log.clock.offset_s) if log.clock.offset_s else None},
            "integrity": {"rows": log.integrity.rows, "bad_rows": log.integrity.bad_rows,
                          "nul_lines": log.integrity.nul_lines, "truncated": log.integrity.truncated},
            "stale_first_row": log.stale_first_row,
            "columns": {"echo": list(log.echo_keys), "readback": list(log.readback_keys),
                        "discrete_out": list(log.dout_keys)},
            "segments": [seg(s) for s in log.segments],
            "_stat_order": {"echo": ["mode", "mode_fraction", "min", "max", "first", "last"],
                            "readback": ["mean", "std", "min", "max", "first", "last"]}}


_TOP_KEYS = {"format", "version", "source", "clock", "integrity", "stale_first_row", "columns", "segments",
             "_stat_order"}


def runlog_from_obj(obj) -> RunLog:
    """Strict, like recipe decoding: unknown keys are errors."""
    if obj.get("format") != FORMAT or obj.get("version") != FORMAT_VERSION:
        raise ValueError(f"not a {FORMAT} v{FORMAT_VERSION} document")
    extra = set(obj) - _TOP_KEYS
    if extra:
        raise ValueError(f"unknown keys in {FORMAT}: {sorted(extra)}")
    so, cl, it, co = obj["source"], obj["clock"], obj["integrity"], obj["columns"]
    segs = tuple(Segment(s["seq"], s["row0"], s["n_rows"], s["step"], s["total_steps"], s["loop_pass"], s["state"],
                         s["stamp_first"], s["stamp_last"],
                         frozen_map((k, EchoStat(*v)) for k, v in s["echo"].items()),
                         frozen_map((k, ReadStat(*v)) for k, v in s["readback"].items()),
                         tuple((b, n) for b, n in s["dout"]), s["dout_overflow"]) for s in obj["segments"])
    return RunLog(Source(so["format"], so["name"], so["size_bytes"], so["sha256"]),
                  Clock(cl["id"], cl["tick_s"], cl["stamp_resolution_s"],
                        tuple(cl["offset_s"]) if cl["offset_s"] else None),
                  Integrity(it["rows"], it["bad_rows"], it["nul_lines"], it["truncated"]), obj["stale_first_row"],
                  tuple(co["echo"]), tuple(co["readback"]), tuple(co["discrete_out"]), segs)
