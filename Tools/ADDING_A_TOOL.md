# Adding a tool (a second reactor, another vendor)

`align` and `match` are tool-neutral; three things are not, and each has one home:

| Tool-specific | Where | For the SMI IPBuilder tool |
|---|---|---|
| Recipe file → `Recipe` | an importer (`convert_smi.py` + `smi.py`) | `.rcp` + `IPBUILDER.CFG` |
| Log file → `LogRow`s → `RunLog` | an importer (`smi_log.py`) feeding `runlog.summarize` | datalog CSV |
| Bindings, route rules, tolerances, validation | a **profile**: `mrlr-system` v0 JSON | written per lab (private) |

Nothing tool-specific goes into `align.py`, `runlog.py` or `system.py`.

## 1. The log importer

Yield one `LogRow` per logged tick: position (1-based step), total steps, loop pass (0 on the first pass), tool state,
the stamp as recorded, command echoes, readbacks, discrete outputs as a bit string. Then `summarize`.

Check each vendor field against a real log before trusting it; these were wrong at first on the first tool:

- **Loop counters** can be 1-based inside a loop and 0 outside.
- **The first row** can be the previous run's last state; a log can start hours before the recipe (IDLE).
- **Tails** can be cut or zero-filled; rows can be malformed. Count them (`Integrity`), don't drop them silently.
- **Loops can be configured outside the recipe file** (the file says 0 loops; only the log shows the repeats).
- **Time:** one row per controller tick is the time base; the tick need not be 1 s (one tool: 1.0295 s). Stamps are
  evidence, through a clock binding with an offset interval.

## 2. The recipe importer

Full-state nodes, physical seconds, the tool's state lists per channel. Old recipe files with fewer channels may be
prefixes of the current channel order (check it). Idle values the files don't record are explicit assumptions.

## 3. The profile (`mrlr system-from-smi`, then by hand)

```json
{"format": "mrlr-system", "version": 0, "name": "my-tool",
 "bindings":  [{"channel": "MFC_A", "role": "echo", "column": "AO3", "scale": 1.0, "from": null, "to": null}],
 "routes":    [{"channel": "MFC_A", "state": "RUN", "all_on": ["DO1"], "all_off": ["DO9"],
                "guard": {"column": "AI3", "min": 50}, "from": "2025-03-01", "to": null}],
 "tolerances": {"identify_score": 0.99, "min_checks": 60},
 "validation": {"status": "unvalidated", "evidence": ""}}
```

Tolerances not listed take the defaults in `align.Tolerances`, which were tuned on one tool only.

## 4. Validate before trusting `identified`

1. **Route rules:** align many runs against recipes known from outside the log and run `route_agreement` per year (or
   per maintenance period). Near 100 % everywhere: keep. Right in one period and wrong in another: an epoch boundary
   (set `from`/`to`). Over-firing everywhere (the rule says "on" when the recipe says otherwise): a missing
   condition, e.g. a changeover valve that sends carrier through the same line.
2. **Negative control:** match each log again with its best candidate removed. Count how often the result is still
   `identified`: that is the wrongly-confident rate when the true recipe is absent (files get overwritten and
   renamed). Raise `identify_score` until it is acceptable, and record the trade-off.
3. **Held-out labels:** keep a set of runs whose recipe is known independently (a person's record, a snapshot), never
   tune on it, and report precision per status on it.
4. Write what you did into the profile's `validation` (`status`, `evidence`) so a user can see how far to trust it.
