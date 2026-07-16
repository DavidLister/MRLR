# GraphView — SMI recipe → Spec-00 graph → interactive viewer

Prototype testing `Specs/00-RecipeGraph.md` against real SMI IPBuilder data.

## Run

```sh
cd Prototypes/GraphView
python3 viewer.py ../SMI/IPBUILDER.CFG \
    ../SMI/S401_2025-07-23_LT_GaN_and_HT_GaN_on_Al2O3_reference01.rcp \
    "../SMI/Datalog 7-23-2025 2-41-47 PM S401.csv"
```

The datalog argument is optional; with it, real setpoints (dashed) and
readbacks (dotted) overlay the expected traces using `channel_map.json`.

Left pane: the recipe graph (nodes = states, boxes = edges/steps). Right:
setpoint trajectories with per-channel checkboxes. Click an edge box or a
plot region to select a step; click a node to mark its instant. "Normalize"
scales each channel to 0–1 (overlays share the expected trace's scale).

Screenshot/CI flags: `--screenshot out.png [--plot-only] [--select-step N]
[--xrange T0:T1]` (works offscreen: `QT_QPA_PLATFORM=offscreen`).

## Files

- `model.py` — frozen Spec-00 structures (Channel/Node/Edge/RecipeGraph, Timeline)
- `smi.py` — SMI parsers: pure `parse_*` + `impure_read_*` file wrappers
- `project.py` — pure projections: `smi_to_graph`, `expect`, `align_rows`
- `viewer.py` — Qt imperative shell
- `test_regression.py` — `expect` must reproduce `../SMI/simulate_recipe_log.py`
- `map_channels.py` / `channel_map.json` — datalog AO/AI/DO ↔ channel mapping
- `NOTES.md` — findings from the overnight build
