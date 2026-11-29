# mrlr — recipe tool

Python package and CLI for the Spec 00 recipe graph
(`../Specs/00-RecipeGraph.md`). Standard library only, Python ≥ 3.11.

```
cd Tools
python3 -m mrlr --help
python3 -m unittest            # tests (synthetic data; local/ data if present)
```

## Commands

| Command      | Does                                                              |
|--------------|-------------------------------------------------------------------|
| `import-smi` | SMI IPBuilder `.rcp` + `IPBUILDER.CFG` → recipe JSON (`--lossless`: keep what the graph cannot hold; `--state-labels`, `--off-canvas-idle`) |
| `export-smi` | recipe JSON → `.rcp` (Step/Linear, T1 only; byte for byte for a lossless import) |
| `lint`       | transient checks: Step jumps, ramps while re-routing, many switches at once |
| `lower`      | best-effort rewrite to what a tool runs (S-curve → one linear ramp), with a report |
| `validate`   | structural checks (`--strict`: warnings fail; `--json`)           |
| `show`       | summary, provenance, edge-by-edge changes (`--json`)              |
| `channels`   | channel list with units and states (`--json`)                     |
| `timeline`   | sample expected setpoints S(t) to CSV/JSON (`--at`, `--dt`, `--channel`) |
| `diff`       | structural differences between two recipes (`--json`)            |
| `edit`       | set values, states, durations, profiles, labels, name             |
| `fmt`        | canonical formatting (`--check`, `-i`)                            |
| `import-smi-log` | SMI IPBuilder datalog CSV → RunLog v0 (segment summaries), streamed |
| `system-from-smi` | SystemDefinition v0 with log bindings from an `IPBUILDER.CFG`     |
| `align`      | RunLog vs one recipe: per-edge durations, residuals, states, flags (`--json`) |
| `match`      | which of several recipes a RunLog followed (`identified` / `ambiguous` / `probable` / `insufficient` / `none`) |

`-` reads stdin / writes stdout, so commands pipe:

```
python3 -m mrlr import-smi run.rcp --cfg IPBUILDER.CFG | python3 -m mrlr show -
python3 -m mrlr edit r.json --set n03:TEMP_A=1050 --duration e02=600 -o r2.json
python3 -m mrlr diff r.json r2.json
```

Exit codes: 0 ok; 1 check failed (validation errors, differences, not
canonical); 2 usage or input error. Messages go to stderr; machine-readable
output (`--json`, CSV) to stdout.

## Format v0 (JSON)

```
{ "format": "mrlr-recipe", "version": 0, "name": ...,
  "provenance": {source_format, source_name, tool_tick_s, assumptions[]},
  "channels": [{id, kind, unit, unit_provenance, analog, states[]}],
  "nodes":    [{id, labels[], setpoints: {CHANNEL: {value?, state?}}}],
  "edges":    [{id, from, to, terminate: {duration_s}, profiles: {CHANNEL: "linear" | "s_curve"},
                origin?: {recipe, fingerprint, edge}, notes?: [str], vendor?: {...}}],
  "layers":   [{id, contributions: [{node, sign}], target: {thickness_nm, material} | null}],
  "parents"?: [{recipe, fingerprint, role}], "vendor"?: {...} }
```

- Times in physical seconds; analog values in the channel's `unit`.
- Nodes are full states: every channel has a setpoint (`value` iff
  `analog`, `state` iff `states` non-empty).
- Node k is the state on arrival after edge k-1; node 0 is the idle state.
  To change what edge k drives a channel to, edit node k+1.
- Edge profiles list only non-Step channels. Step: jump at edge start.
  Linear: from the entry value, reaching the target at edge end. S-curve:
  entry + (target − entry)(6u⁵ − 15u⁴ + 10u³), u = t/T (C2, no overshoot).
- Optional lineage (`parents`, edge `origin`, `notes`) and opaque `vendor` data are omitted when empty and
  excluded from the content fingerprint (`codec.fingerprint`).
- Library: `splice` (steps as copyable units with their origin: `steps`, `take`, `modify`, `build`,
  `entry_changes`), `lint`, `lower`, `export_smi`.
- v0 recipes are linear chains: `edges[k]` runs `nodes[k] → nodes[k+1]`.
- Decoding is strict: unknown keys are errors.

## RunLog v0, SystemDefinition v0, align / match

```
python3 -m mrlr import-smi-log run.csv -o run.json          # streamed; GB logs are fine
python3 -m mrlr system-from-smi --cfg IPBUILDER.CFG -o sys.json   # then add route rules by hand
python3 -m mrlr align run.json r.json --system sys.json --date 2026-01-02
python3 -m mrlr match run.json a.json b.json c.json --system sys.json --json
```

- **RunLog** (`mrlr-runlog` v0): segments = maximal runs of rows with constant (step, loop pass, tool state), each
  with command-echo stats (mode, mode fraction, min, max, first, last), readback stats (mean, std, min, max, first,
  last) and a histogram of discrete-output bit patterns (a route is an AND of bits; fractions can't rebuild it).
  Raw log units; row index is the time base (`clock.tick_s`); stamps as recorded. `stale_first_row` flags a first
  row that is the previous run's state.
- **SystemDefinition** (`mrlr-system` v0), the **tool profile** (see `ADDING_A_TOOL.md`): `bindings` (channel → log column, role echo/readback, scale, validity
  dates, provenance) and `routes` (channel state → discrete outputs all on / all off, optional readback guard,
  validity dates), optional `tolerances` (overrides of `align.Tolerances`) and `validation` (`status`, `evidence`).
  `resolve` picks what's valid on a day; overlapping bindings are an error. Decoding is strict.
- **align** (tier 1, position channel): run = first RUN segment onwards (a one-row log is `no_run`); step k → edge
  k-1, monotone; loop repeats (passes after the first; the vendor counter is 1-based) attach to the edges they
  repeat (`repeats`, `repeat_s`, flag `looped`): on one tool loops are set outside the recipe file, which says 0
  loops, so only the log knows them. Backwards steps outside a loop and steps beyond the recipe are `unmodeled`. `live_edit` = a held setpoint that moved within the step (also
  across pauses); `recipe_mismatch` = a ramp that consistently reached another value than the recipe's. On the last,
  partly run edge a ramp is checked against where it should be by then. Route rules naming columns the log lacks are
  `unchecked`, with a warning. Per edge: status
  (reached/skipped/not_reached), RUN and PAUSE seconds, duration check, flags (paused, ended_early, overran,
  live_edit, last_reached), per-channel residuals (held mode for Step, last value for Linear; entry/exit are the
  logged values: Carried), readback stats, state checks via route rules (or a transition check without rules).
- **match**: candidates grouped by content fingerprint (copies are one candidate); score = weighted agreement
  (states ×3); `identified` needs score ≥ 0.99, margin ≥ 0.01 (or pairwise dominance) and ≥ 60 checks; fewer checks is `insufficient`;
  near-ties are `ambiguous` with `differs_in` (durations, profiles, values, states, channel sets), unless the leader
  wins a check the rival fails and loses none; order is deterministic (score, checks, fingerprint). Thresholds are parameters (`Tolerances`), empirical from one tool.
- **route_agreement**: per (rule, period) agreement over many aligned runs: validates route rules and finds
  epoch boundaries or missing conditions (Brainstorming 03).

Not yet supported (Spec 00): `Carried` values, T2–T4 terminations, loops,
fork/join, `achieved` predicates, integral terminations (open question §10).

## Layout

`mrlr/` — `model` (structures), `codec` (JSON), `validate`, `timeline`
(`expect`, sampling), `diff`, `edit`, `smi` (vendor parsers, same as the
GraphView prototype's), `convert_smi`, `cli` (pure `run` + `impure_main`
shell). `tests/` — unittest; `synthetic_smi.py` builds made-up vendor files.

Feature requests: `FEATURE_REQUESTS.md`.
