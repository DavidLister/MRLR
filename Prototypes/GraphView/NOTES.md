# Findings — 2026-07-17 overnight build

## Projection: SMI → Spec-00 graph

- SMI recipes are the degenerate case of the graph: a linear chain, every edge
  T1 Duration-terminated, no conditions, loops present in the format but 0 here.
  n steps → n+1 nodes, n edges.
- The left-limit convention (node = state on arrival; jumps and state switches
  happen at edge start) mapped cleanly onto SMI's step semantics. No friction
  with Spec 00 §2/§3.
- `expect` under the trivial tool model reproduces the reference simulator
  row-for-row for all three recipes (`test_regression.py`; tolerance one
  half-ulp of the reference's 3-dp rounding).

## Datalog alignment (the first real `align`)

- **The controller runs the recipe at exactly nominal pace.** Per-step row
  counts equal nominal durations exactly in all three logs. The apparent +159 s
  (5544 s wall clock vs 5385 s nominal) is entirely dropped logger rows
  (~0.5–3% per step, worst +30 s in the 1020 s deposit step).
- Consequence for the spec: RunLog wall-clock timestamps are unreliable at the
  tens-of-seconds level; alignment must key on the tool's own step counter
  (`Layer` column + within-step row index). `project.align_rows` does this.
- Every log's row 0 carries the previous run's final layer number (stale
  logger state) — dropped.

## Channel mapping (channel_map.json, via map_channels.py)

- AO columns are commanded setpoints in **engineering units** (scale 1.0; the
  ×10 raw scaling exists only inside .rcp files). 21 varying channels matched
  at corr ≥ 0.9998; identical across all three runs.
- AI readbacks found for 10 channels. Physics visible: temperature readbacks
  lag their setpoint ramps (corr 0.98–0.99, ~10 C behind mid-ramp); pressure
  loop is tight (0.9998); MFC readbacks show settling transients after jumps.
  No AI found for NH3/H2 carrier MFCs or ROTATE — likely on a bus not logged
  in AI1-80.
- Three AO mirror pairs carry byte-identical signals (GRPV/GRPIII run PCs,
  outer/inner pairs) — one setpoint drives two plumbing branches.
- 9 valve DO columns matched by state-transition patterns across all runs;
  ambiguous ones (tied candidates) deliberately excluded.
- AO65=AO66=5.0 constant in all runs matches nothing in the recipe —
  unexplained diagnostic register?

## Spec 00 feedback for the next critique session

1. **RunLog needs a "tool step index" field**, not just sampled R(t): real logs
   carry the controller's own position in the recipe (Layer), and it — not
   wall clock — is the reliable alignment key. Spec §8 RunLog should include it.
2. **Sampling gaps**: "nominal fixed interval" holds, but rows drop. AlignedRun
   must represent missing samples (they are logger artifacts, not tool holds —
   break case 9.4 is distinct from this).
3. **Channel identity vs plumbing**: mirror AO pairs mean one logical setpoint,
   two physical lines. The Channel structure may need a notion of shared/derived
   channels for the transferability use case (Brainstorming 00 #8).
4. **Setpoint-only logs**: this tool logs S(t) (AO) alongside R(t) (AI). Spec §1
   assumed logs are readback; "S(t) if logged" (already in §8's RunLog row) is
   confirmed real and useful — real S(t) matched `expect` exactly, which is the
   validation use case working end-to-end.

## Viewer

Screenshots in `screenshots/` show the iteration sequence: 01 initial,
02 normalize toggle (mixed units made absolute view useless), 03–05 real-log
overlay (dashed = real setpoint, dotted = readback; thermal lag clearly
visible zoomed), 06 nominal-step color bands tying plot to graph pane.

Not done (candidates for next round): valve/state track under the plot,
reflectance (no data yet), per-unit y-axes, editing.
