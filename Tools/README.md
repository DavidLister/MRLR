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
| `import-smi` | SMI IPBuilder `.rcp` + `IPBUILDER.CFG` → recipe JSON              |
| `validate`   | structural checks (`--strict`: warnings fail; `--json`)           |
| `show`       | summary, provenance, edge-by-edge changes (`--json`)              |
| `channels`   | channel list with units and states (`--json`)                     |
| `timeline`   | sample expected setpoints S(t) to CSV/JSON (`--at`, `--dt`, `--channel`) |
| `diff`       | structural differences between two recipes (`--json`)            |
| `edit`       | set values, states, durations, profiles, labels, name             |
| `fmt`        | canonical formatting (`--check`, `-i`)                            |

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
  "edges":    [{id, from, to, terminate: {duration_s}, profiles: {CHANNEL: "linear"}}],
  "layers":   [{id, contributions: [{node, sign}], target: {thickness_nm, material} | null}] }
```

- Times in physical seconds; analog values in the channel's `unit`.
- Nodes are full states: every channel has a setpoint (`value` iff
  `analog`, `state` iff `states` non-empty).
- Node k is the state on arrival after edge k-1; node 0 is the idle state.
  To change what edge k drives a channel to, edit node k+1.
- Edge profiles list only non-Step channels. Step: jump at edge start.
  Linear: from the entry value, reaching the target at edge end.
- v0 recipes are linear chains: `edges[k]` runs `nodes[k] → nodes[k+1]`.
- Decoding is strict: unknown keys are errors.

Not yet supported (Spec 00): `Carried` values, T2–T4 terminations, loops,
fork/join, `achieved` predicates, export back to vendor formats.

## Layout

`mrlr/` — `model` (structures), `codec` (JSON), `validate`, `timeline`
(`expect`, sampling), `diff`, `edit`, `smi` (vendor parsers, same as the
GraphView prototype's), `convert_smi`, `cli` (pure `run` + `impure_main`
shell). `tests/` — unittest; `synthetic_smi.py` builds made-up vendor files.

Feature requests: `FEATURE_REQUESTS.md`.
