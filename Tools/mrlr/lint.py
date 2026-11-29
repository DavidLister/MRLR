"""Transient checks on a recipe graph (pure; no tool knowledge).

A recipe's own commands can make transients the process sees: an analog setpoint that jumps (Step profile)
instead of ramping, a ramp whose channel is re-routed in the same instant, many discrete switches at one
instant. These are found from the graph alone. Whether a jump matters (a flow to the wafer, or one to vent) is
tool knowledge: callers pass ``channels`` to restrict the check, and tool profiles add their own rules
elsewhere.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from .model import RAMP_PROFILES, Recipe, edge_profile

INFO, WARNING = "INFO", "WARNING"


@dataclass(frozen=True)
class Finding:
    level: str          # INFO | WARNING
    kind: str           # jump | ramp_while_switching | many_switches
    edge: str
    step: int           # 1-based (edge k is step k+1)
    channel: str        # "" for edge-level findings
    message: str


def check(r: Recipe, *, channels: Iterable[str] | None = None, jump_abs: float = 0.0, jump_rel: float = 0.0,
          many_switches: int = 4, include_first: bool = False) -> tuple[Finding, ...]:
    """jump: an analog channel's target differs from its entry value on an edge where its profile is Step, by more
    than max(jump_abs, jump_rel * |entry|). ramp_while_switching: a channel's state changes on an edge where its
    analog value ramps (the ramp and the re-route start together). many_switches: at least ``many_switches``
    state changes at one edge start (INFO). The first edge starts from node 0, the pre-run state, whose values
    are often unknown (an import without idle values sets them to 0): it is skipped unless include_first."""
    wanted = set(channels) if channels is not None else None
    out = []
    for k, e in enumerate(r.edges):
        if k == 0 and not include_first:
            continue
        a, b = r.nodes[k], r.nodes[k + 1]
        switches = 0
        for c in r.channels:
            if wanted is not None and c.id not in wanted:
                continue
            sa, sb = a.setpoints[c.id], b.setpoints[c.id]
            changed_state = bool(c.states) and sa.state != sb.state
            switches += changed_state
            if not c.analog:
                continue
            d = sb.value - sa.value
            prof = edge_profile(e, c.id)
            if prof not in RAMP_PROFILES and abs(d) > max(jump_abs, jump_rel * abs(sa.value)) and d != 0:
                out.append(Finding(WARNING, "jump", e.id, k + 1, c.id,
                                   "%s jumps %g -> %g %s at step start" % (c.id, sa.value, sb.value, c.unit)))
            if prof in RAMP_PROFILES and d != 0 and changed_state:
                out.append(Finding(WARNING, "ramp_while_switching", e.id, k + 1, c.id,
                                   "%s ramps %g -> %g while switching %s -> %s" % (c.id, sa.value, sb.value,
                                                                                 sa.state, sb.state)))
        if switches >= many_switches:
            out.append(Finding(INFO, "many_switches", e.id, k + 1, "", "%d state changes at once" % switches))
    return tuple(out)
