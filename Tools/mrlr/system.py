"""Minimal SystemDefinition v0 (Spec 01 §2-3): log bindings and route rules, each valid over an interval (epoch).

What `align` needs and nothing more:

- **LogBinding:** a recipe channel's command echo or readback is log column `column_key` (scaled), valid between
  two dates. Channel meaning changes over a tool's life (channels added, devices swapped), so bindings carry validity
  intervals and a provenance (`inferred` | `confirmed`).
- **RouteRule:** a recipe channel in state `state` means these discrete outputs are all on (and these all off), and
  optionally a readback is above a floor (`guard`). The guard is the condition that survives a valve retrofit: "the
  group-V flow readback is non-zero" holds where a valve's meaning changed.

`resolve(system, date)` picks what is valid on a day (day precision, so clock drift inside a day is harmless). The
full plumbing graph is deferred.
"""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from .model import frozen_map

FORMAT = "mrlr-system"
FORMAT_VERSION = 0
ROLES = ("echo", "readback")


@dataclass(frozen=True)
class LogBinding:
    channel_id: str
    role: str                        # "echo" (command echo) | "readback"
    column_key: str                  # raw log column, e.g. "AO3"
    scale: float                     # engineering value = raw x scale
    valid_from: dt.date | None       # inclusive; None = open
    valid_to: dt.date | None         # inclusive; None = open
    provenance: str                  # "inferred" | "confirmed"


@dataclass(frozen=True)
class RouteRule:
    channel_id: str
    state: str                       # the recipe state this rule describes, e.g. "RUN_CHAM"
    all_on: tuple[str, ...]          # discrete-output columns that must all be on
    all_off: tuple[str, ...]         # ... and all off
    guard: tuple[str, float] | None  # (readback column, minimum value) or None
    valid_from: dt.date | None
    valid_to: dt.date | None
    provenance: str


@dataclass(frozen=True)
class SystemDefinition:
    """A tool profile: what `align`/`match` need to know about one tool. Everything tool-specific lives here (or in
    its importer), never in the core: bindings, route rules, and the matching tolerances tuned for this tool, with a
    `validation` note saying on what evidence (`unvalidated` until checked on that tool's runs)."""

    name: str
    bindings: tuple[LogBinding, ...]
    routes: tuple[RouteRule, ...]
    tolerances: Mapping[str, float] | None = None     # overrides of align.Tolerances fields
    validation: Mapping[str, str] | None = None       # {"status": "unvalidated" | "validated", "evidence": ...}


@dataclass(frozen=True)
class SystemView:
    """A SystemDefinition resolved for one date."""

    date: dt.date | None
    echo: Mapping[str, LogBinding]       # channel id -> binding
    readback: Mapping[str, LogBinding]
    routes: Mapping[str, tuple[RouteRule, ...]]   # channel id -> rules


EMPTY = SystemDefinition("empty", (), ())


def _valid(x, day) -> bool:
    if day is None:
        return x.valid_from is None and x.valid_to is None
    return (x.valid_from is None or x.valid_from <= day) and (x.valid_to is None or day <= x.valid_to)


def resolve(system: SystemDefinition, day: dt.date | None) -> SystemView:
    """Bindings and rules valid on `day`. Two bindings for one (channel, role) on one day is an error: the epoch
    boundary is ambiguous and must be made explicit. With `day` None only open-ended entries apply."""
    echo, rb = {}, {}
    for b in system.bindings:
        if not _valid(b, day):
            continue
        tgt = echo if b.role == "echo" else rb
        if b.channel_id in tgt:
            raise ValueError(f"two {b.role} bindings for {b.channel_id} valid on {day}")
        tgt[b.channel_id] = b
    routes: dict[str, list[RouteRule]] = {}
    for r in system.routes:
        if _valid(r, day):
            routes.setdefault(r.channel_id, []).append(r)
    return SystemView(day, frozen_map(echo), frozen_map(rb), frozen_map((k, tuple(v)) for k, v in routes.items()))


def bindings_from_smi_cfg(defs, provenance: str = "inferred") -> tuple[LogBinding, ...]:
    """Open-ended bindings from an SMI IPBUILDER.CFG: channel <TYPE>_<nn> echoes to AO<nn> and reads back on AI<nn>
    (smi.parse_cfg). Valid only for the configuration epoch the CFG describes: the caller narrows the interval."""
    out = []
    for cd in defs:
        n = getattr(cd, "analog_no", None)
        if n is None or cd.ramp_no is None:
            continue
        out.append(LogBinding(cd.name, "echo", f"AO{n}", 1.0, None, None, provenance))
        out.append(LogBinding(cd.name, "readback", f"AI{n}", 1.0, None, None, provenance))
    return tuple(out)


# ---------------------------------------------------------------- JSON
def _date(s):
    return dt.date.fromisoformat(s) if s else None


def system_from_obj(obj) -> SystemDefinition:
    if obj.get("format") != FORMAT or obj.get("version") != FORMAT_VERSION:
        raise ValueError(f"not a {FORMAT} v{FORMAT_VERSION} document")
    bs = []
    for b in obj.get("bindings", []):
        if b["role"] not in ROLES:
            raise ValueError(f"binding role must be one of {ROLES}: {b['role']!r}")
        bs.append(LogBinding(b["channel"], b["role"], b["column"], float(b.get("scale", 1.0)), _date(b.get("from")),
                             _date(b.get("to")), b.get("provenance", "inferred")))
    rs = []
    for r in obj.get("routes", []):
        g = r.get("guard")
        rs.append(RouteRule(r["channel"], r["state"], tuple(r.get("all_on", ())), tuple(r.get("all_off", ())),
                            (g["column"], float(g["min"])) if g else None, _date(r.get("from")), _date(r.get("to")),
                            r.get("provenance", "inferred")))
    known = {"format", "version", "name", "bindings", "routes", "tolerances", "validation"}
    extra = set(obj) - known
    if extra:
        raise ValueError(f"unknown keys in {FORMAT}: {sorted(extra)}")
    tol = obj.get("tolerances")
    if tol is not None:
        from .align import Tolerances
        bad = set(tol) - set(Tolerances.__dataclass_fields__)
        if bad:
            raise ValueError(f"unknown tolerances: {sorted(bad)}")
    return SystemDefinition(obj.get("name", ""), tuple(bs), tuple(rs), frozen_map(tol.items()) if tol else None,
                            frozen_map(obj["validation"].items()) if obj.get("validation") else None)


def tolerances_of(system: SystemDefinition):
    """align.Tolerances with this profile's overrides applied."""
    from .align import Tolerances
    return Tolerances(**dict(system.tolerances or {}))


def system_to_obj(s: SystemDefinition) -> dict:
    iso = lambda d: d.isoformat() if d else None  # noqa: E731
    return {"format": FORMAT, "version": FORMAT_VERSION, "name": s.name,
            "bindings": [{"channel": b.channel_id, "role": b.role, "column": b.column_key, "scale": b.scale,
                          "from": iso(b.valid_from), "to": iso(b.valid_to), "provenance": b.provenance}
                         for b in s.bindings],
            "routes": [{"channel": r.channel_id, "state": r.state, "all_on": list(r.all_on),
                        "all_off": list(r.all_off),
                        "guard": {"column": r.guard[0], "min": r.guard[1]} if r.guard else None,
                        "from": iso(r.valid_from), "to": iso(r.valid_to), "provenance": r.provenance}
                       for r in s.routes],
            "tolerances": dict(s.tolerances) if s.tolerances else None,
            "validation": dict(s.validation) if s.validation else {"status": "unvalidated"}}


def loads(text: str) -> SystemDefinition:
    return system_from_obj(json.loads(text))


def merge(base: SystemDefinition, bindings: Sequence[LogBinding] = (), routes: Sequence[RouteRule] = ()
          ) -> SystemDefinition:
    return SystemDefinition(base.name, base.bindings + tuple(bindings), base.routes + tuple(routes), base.tolerances,
                            base.validation)
