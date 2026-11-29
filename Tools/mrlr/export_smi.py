"""Recipe -> SMI IPBuilder .rcp (pure): the inverse of convert_smi.smi_to_recipe.

What the graph holds is written from the graph: analog setpoints (x SCALE_FACTOR, refused if finer than the
tool's 0.1 resolution), LinRamp flags from Linear profiles, state codes from state names, step labels into the
LABEL channel, durations as whole ticks (seconds / tick_s, refused if not a whole tick). What it cannot hold comes
from the opaque vendor data that a lossless import (keep_vendor=True) stores: block ids, enable flags and loops
from the recipe's, and per step the raw fields no channel represents from each edge's. An edge with no vendor
data (a newly authored step) gets 0 for those fields, which is what real files carry for sensors.

Refused, so the caller lowers first (lower.py): any profile other than Step and Linear; a non-T1 termination.
Refused too: a state code or ramp on an off-canvas channel (block id 0), which the tool would not run. An
off-canvas channel's setpoints are always written from the vendor data (default 0), never from the graph.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence

from .convert_smi import LABEL_CHANNEL, apply_state_labels
from .model import PROFILE_LINEAR, PROFILE_STEP, Recipe
from .smi import SCALE_FACTOR, SmiChannel, SmiChannelDef, SmiRecipe, format_rcp


class ExportError(ValueError):
    pass


def recipe_vendor(r: Recipe) -> dict:
    """The recipe's SMI vendor data ({} if none)."""
    return json.loads(r.vendor) if r.vendor else {}


def _code(cd: SmiChannelDef, state: str, where: str) -> int:
    if state.startswith("STATE_") and state[6:].isdigit():
        return int(state[6:])
    if state not in cd.states:
        raise ExportError("%s: %s: state %r is not one of %s" % (where, cd.name, state, cd.states))
    return cd.states.index(state)


def _labels(r: Recipe) -> list[str]:
    out, current = [], ""
    for k in range(len(r.edges)):
        if r.nodes[k].labels:
            current = r.nodes[k].labels[0]
        out.append(current)
    return out


def recipe_to_smi(r: Recipe, defs: tuple[SmiChannelDef, ...], *, tick_s: float,
                  blocks: Sequence[tuple[int, bool]] | None = None,
                  state_labels: Mapping[str, Sequence[str]] | None = None) -> SmiRecipe:
    """``blocks``: (block id, enabled) per CFG position; default the recipe's vendor data. ``state_labels``:
    default the ones the recipe was imported with (vendor data)."""
    vendor = recipe_vendor(r)
    if state_labels is None:
        state_labels = {k: tuple(v) for k, v in vendor.get("state_labels", {}).items()}
    defs = apply_state_labels(defs, {k: tuple(v) for k, v in state_labels.items()})
    if blocks is None:
        if "blocks" not in vendor:
            raise ExportError("no block ids: the recipe has no SMI vendor data; pass blocks (e.g. a template recipe's)")
        vb = vendor["blocks"]
        if [b[1] for b in vb] != [cd.name for cd in defs[:len(vb)]]:
            raise ExportError("the recipe's block list does not match this CFG's channel order")
        blocks = [(b[2], b[3]) for b in vb]
    n_channels = len(blocks)
    if n_channels > len(defs):
        raise ExportError("%d blocks but the CFG defines %d channels" % (n_channels, len(defs)))

    n = len(r.edges)
    durations = []
    for e in r.edges:
        ticks = round(e.terminate.seconds / tick_s)
        if abs(ticks * tick_s - e.terminate.seconds) > 1e-5:
            raise ExportError("%s: %r s is not a whole number of %r s ticks" % (e.id, e.terminate.seconds, tick_s))
        durations.append(ticks)
        bad = {c: p for c, p in e.profiles.items() if p not in (PROFILE_STEP, PROFILE_LINEAR)}
        if bad:
            raise ExportError("%s: profile(s) the tool cannot run: %s (lower the recipe first)" % (e.id, bad))

    raws = [json.loads(e.vendor).get("raw", {}) if e.vendor else {} for e in r.edges]
    labels = _labels(r)
    channels_by_id = {c.id: c for c in r.channels}
    out = []
    for pos in range(n_channels):
        cd = defs[pos]
        block_id, enabled = blocks[pos]
        sp, rp, code = [0] * n, [0] * n, [0] * n
        for k in range(n):
            f = raws[k].get(cd.name)
            if f:
                sp[k] = f[0] if f[0] is not None else 0
                rp[k] = f[1] if f[1] is not None else 0
                code[k] = f[2] if f[2] is not None else 0
        if cd.name == LABEL_CHANNEL:
            code = [_code(cd, lab, "label") if lab else 0 for lab in labels]
        elif cd.name in channels_by_id:
            c = channels_by_id[cd.name]
            for k in range(n):
                target = r.nodes[k + 1].setpoints[cd.name]
                where = r.edges[k].id
                if c.analog:
                    # Off canvas (block 0): the tool holds the channel at idle and ignores the file's number, so
                    # write the imported number (vendor data, default 0), not the graph's (which may be the idle).
                    if block_id != 0:
                        raw = round(target.value * SCALE_FACTOR)
                        if abs(raw / SCALE_FACTOR - target.value) > 1e-9:
                            raise ExportError("%s: %s = %r is finer than the tool's 1/%d resolution"
                                              % (where, cd.name, target.value, SCALE_FACTOR))
                        sp[k] = raw
                    rp[k] = 1 if r.edges[k].profiles.get(cd.name) == PROFILE_LINEAR else 0
                if c.states:
                    code[k] = _code(cd, target.state, where)
            if block_id == 0 and (any(code) or any(rp)):
                # Real files never carry a state code or ramp flag on an off-canvas channel (none of ~11,000 rows
                # in 422 recipes): the tool holds it at idle, so a command there would be shown but not run.
                raise ExportError("%s is off the tool's canvas (block id 0) but the recipe gives it state codes %s or "
                                  "ramps: put it on canvas (a block id from a recipe that has it) or leave it alone"
                                  % (cd.name, sorted(set(code)), ))
        out.append(SmiChannel(block_id=block_id, enabled=enabled, setpoints=tuple(sp),
                              ramp_flags=tuple(rp), state_codes=tuple(code)))
    return SmiRecipe(n_steps=n, n_channels=n_channels, durations_ticks=tuple(durations),
                     loops=int(vendor.get("loops", 0)), channels=tuple(out))


def recipe_to_rcp_text(r: Recipe, defs: tuple[SmiChannelDef, ...], *, tick_s: float, **kw) -> str:
    return format_rcp(recipe_to_smi(r, defs, tick_s=tick_s, **kw))
