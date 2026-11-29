"""Best-effort lowering of a recipe to what a tool can run (pure).

A recipe may use features a tool cannot execute (Spec 00 §3: S-curve profiles; later, conditional terminations).
``lower`` rewrites them into the nearest form the tool can run and reports every change, so the intent survives
and the approximation is visible. Rules now:

- **S-curve -> Linear**, one ramp per edge (not a staircase of small ramps): same entry, same target, same
  duration. The largest deviation of a linear ramp from the S-curve is |target - entry| * max|u - s(u)|, 0.147
  of the change, where u(1 - u) = 1/sqrt(30) (u = 0.240 and 0.760); it is reported per channel.

Later (needs conditional terminations in v0): T2-T4 edges -> fixed durations from a tool model, reported with
the assumption.
"""

from __future__ import annotations

import dataclasses
import math
from collections.abc import Iterable
from dataclasses import dataclass

from .model import PROFILE_LINEAR, PROFILE_S_CURVE, PROFILE_STEP, Recipe, frozen_map

# max over u of |u - (6u^5 - 15u^4 + 10u^3)|: d/du = 1 - 30 u^2 (1 - u)^2 = 0, so u (1 - u) = 1/sqrt(30)
_U_MAX_DEV = (1 - math.sqrt(1 - 4 / math.sqrt(30))) / 2                          # 0.2403
S_CURVE_LINEAR_MAX_DEV = abs(_U_MAX_DEV - _U_MAX_DEV ** 3 * (10 - 15 * _U_MAX_DEV + 6 * _U_MAX_DEV ** 2))  # 0.1467


@dataclass(frozen=True)
class Lowered:
    edge: str
    step: int
    channel: str
    was: str
    now: str
    max_deviation: float        # channel unit; 0 if exact
    message: str


def lower(r: Recipe, *, profiles: Iterable[str] = (PROFILE_STEP, PROFILE_LINEAR)) -> tuple[Recipe, tuple[Lowered, ...]]:
    """Rewrite profiles the tool cannot run into ones it can. Raises ValueError for a profile with no rule."""
    allowed = set(profiles)
    changes = []
    edges = []
    for k, e in enumerate(r.edges):
        prof = dict(e.profiles)
        for cid, p in e.profiles.items():
            if p in allowed:
                continue
            if p == PROFILE_S_CURVE and PROFILE_LINEAR in allowed:
                prof[cid] = PROFILE_LINEAR
                change = r.nodes[k + 1].setpoints[cid].value - r.nodes[k].setpoints[cid].value
                dev = abs(change) * S_CURVE_LINEAR_MAX_DEV
                if dev == 0:
                    continue        # an S-curve with no motion: nothing changes
                changes.append(Lowered(e.id, k + 1, cid, p, PROFILE_LINEAR, dev,
                                       "%s: S-curve -> one linear ramp over %g s (max deviation %.3g, at 24 %% "
                                       "and 76 %% of the edge)" % (cid, e.terminate.seconds, dev)))
            else:
                raise ValueError("%s: no rule to lower profile %r for %s to %s" % (e.id, p, cid, sorted(allowed)))
        edges.append(dataclasses.replace(e, profiles=frozen_map(prof.items())) if prof != dict(e.profiles) else e)
    return dataclasses.replace(r, edges=tuple(edges)), tuple(changes)
