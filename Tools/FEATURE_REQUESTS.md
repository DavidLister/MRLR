# Feature requests — mrlr CLI

For users (people or programs) of `python3 -m mrlr`. Add a request when the
tool can't do a task, does it awkwardly, or behaves unexpectedly.

**This repository is public.** Requests must not contain real recipes,
tool configuration, run data, recipe or sample file names, real channel
names or setpoint values, or details of private lab software. Describe the
need generically; use placeholders (`TEMP_A`, `MFC_B`, `recipe.json`) or the
synthetic recipe (`tests/synthetic_smi.py`) in examples.

## How to add one

Append a section using this template; number requests sequentially. Leave
**Status** as `open`; the maintainer updates it.

```
## FR-NNN: <short title>

- **Task:** what you were trying to do, and why (the workflow, not the feature).
- **Tried:** commands run and what happened (exit code, message), generic.
- **Want:** the behaviour or interface you'd like; an example invocation
  and output if you can.
- **Priority:** blocking | important | nice-to-have
- **Status:** open
```

Bugs go here too: title them `Bug: ...` and include the expected vs actual
behaviour.

## Requests

## FR-001: Compare a recipe with a tool log, including state channels

- **Task:** decide which of several candidate recipes a run log followed, and whether it followed it, to link runs
  to recipe versions across years of history.
- **Tried:** analog setpoint matching per step outside mrlr. Two recipes with identical analog setpoints but
  different routed sources were indistinguishable; one- or two-step fragments matched almost anything.
- **Want:** `mrlr match RECIPE.json LOG.json` (or `align`) reporting per step: duration agreement, analog
  agreement, and state-channel agreement (a source routed to the chamber or not), with counts of checked values and
  a status (`identified` only above a minimum number of checks). JSON output for indexing.
- **Priority:** important
- **Status:** done (align-v0: `mrlr match`, `mrlr align`)

## FR-002: Import a tool log into a RunLog with segmentation

- **Task:** feed realized runs to `align`/`match`.
- **Tried:** nothing in mrlr reads logs yet.
- **Want:** `mrlr import-smi-log LOG.csv` → RunLog JSON with segments keyed by (step, loop pass, state), the first
  row flagged when it is the previous run's state, and the realized start at the first RUN row. Per segment:
  per-channel summary statistics (mean/min/max/first/last, mode for setpoints) and the time integral, so large logs
  don't have to be loaded whole downstream.
- **Priority:** important
- **Status:** done (align-v0: `mrlr import-smi-log`, RunLog v0)

## FR-003: Recipe provenance fields for version evidence

- **Task:** record which recipe *version* ran when the file was re-saved after the run.
- **Want:** optional provenance keys in format v0: `source_mtime`, `source_sha256`, and on a realized run,
  `recipe_version_evidence` (`snapshot` | `content_match` | `mtime_before_start`).
- **Priority:** nice-to-have
- **Status:** open. Data note (2026-11-27): a snapshot of the recipe taken at run start can be the only
  record of what ran (the file may never have been kept), and can show a run loading another run's file; such a
  snapshot is the strongest `recipe_version_evidence`, so `snapshot` should rank first.
