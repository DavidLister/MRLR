# GraphView — SMI recipe → Spec-00 graph → interactive viewer

Prototype testing `Specs/00-RecipeGraph.md` against SMI IPBuilder files.

## Run

Real recipes, tool configuration and logs are never committed (public repo);
keep them in the gitignored `local/` directory at the repo root.

```sh
cd Prototypes/GraphView
python3 test_regression.py        # synthetic recipe; plus local/SMI/*.rcp if present
python3 viewer.py ../../local/SMI/IPBUILDER.CFG ../../local/SMI/<recipe>.rcp \
    [../../local/SMI/<datalog>.csv] [--channel-map ../../local/channel_map.json]
```

With a datalog and a channel map (datalog column ↔ channel; tool-specific),
real setpoints (dashed) and readbacks (dotted) overlay the expected traces.

Left pane: the recipe graph (nodes = states, boxes = edges/steps). Right:
setpoint trajectories with per-channel checkboxes. Click an edge box or a
plot region to select a step; click a node to mark its instant. "Normalize"
scales each channel to 0–1 (overlays share the expected trace's scale).

Screenshot/CI flags: `--screenshot out.png [--plot-only] [--select-step N]
[--xrange T0:T1]` (works offscreen: `QT_QPA_PLATFORM=offscreen`).

Times are physical seconds: SMI recipe durations are controller ticks,
converted with `smi.SMI_TICK_S` (Spec 01 §3).

## Files

- `model.py` — frozen Spec-00 structures (Channel/Node/Edge/RecipeGraph, Timeline)
- `smi.py` — SMI parsers: pure `parse_*` + `impure_read_*` file wrappers
- `project.py` — pure projections: `smi_to_graph`, `expect`, `align_rows`
- `viewer.py` — Qt imperative shell
- `synthetic.py` — made-up CFG and recipe for tests
- `test_regression.py` — `expect` must reproduce `../SMI/simulate_recipe_log.py`
- `NOTES.md` — findings from the first build
