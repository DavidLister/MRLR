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
- *(Added 2026-11-24.)* A LinRamp on step 0 ramps from the channel's idle
  (pre-run) value, not from the step-0 target; both this projection and the
  reference simulator had it wrong. Node 0 is now the idle state. Idle values
  are tool configuration, not in the CFG; 0 is assumed (exact for the
  temperature channels, the ones that ramp on step 0).

## Datalog alignment (the first real `align`)

- Per-step row counts equal nominal durations exactly in all three logs.
  ~~The apparent +159 s (5544 s wall clock vs 5385 s nominal) is entirely
  dropped logger rows.~~ *(Corrected 2026-11-24: no rows are dropped. The
  controller's recipe "second" is a tick of ~1.0295 s, measured on two
  independent clocks; one row per tick, 1 s timestamps, so the stamps skip a
  second every ~33 rows. The run really took ~5544 s. Graph times are now
  physical seconds: ticks × `smi.SMI_TICK_S`.)*
- Consequence for the spec: alignment keys on the tool's own step counter
  (`Layer` column + within-step row index), not timestamps.
  `project.align_rows` does this.
- Every log's row 0 carries the previous run's final layer number (stale
  logger state) — dropped.

## Channel mapping (tool-specific; the mapping and its script are kept
## out of this public repo)

- Logged analog outputs are commanded setpoints in **engineering units**
  (scale 1.0; the ×10 raw scaling exists only inside .rcp files). All varying
  channels matched at corr ≥ 0.9998; identical across all three runs.
- Readbacks found for a subset of channels. Physics visible: temperature
  readbacks lag their setpoint ramps (corr 0.98–0.99, ~10 C behind
  mid-ramp); the pressure loop is tight (0.9998); MFC readbacks show settling
  transients after jumps. Some MFCs and the rotation have no logged readback.
- Several output pairs carry byte-identical signals — one setpoint drives two
  plumbing branches.
- Valve states matched to digital outputs by state-transition patterns;
  ambiguous ones (tied candidates) deliberately excluded.
- Some logged outputs match nothing in the recipe (controller parameters
  outside the recipe's channels).

## Spec 00 feedback for the next critique session

1. **RunLog needs a "tool step index" field**, not just sampled R(t): real logs
   carry the controller's own position in the recipe (Layer), and it — not
   wall clock — is the reliable alignment key. Spec §8 RunLog should include it.
2. ~~**Sampling gaps**: rows drop.~~ *(Corrected 2026-11-24: no rows drop;
   see above. RealizedRecipe should still be able to represent missing
   samples for tools whose logs do drop them.)*
3. **Channel identity vs plumbing**: mirrored output pairs mean one logical setpoint,
   two physical lines. The Channel structure may need a notion of shared/derived
   channels for the transferability use case (Brainstorming 00 #8).
4. **Setpoint logs**: this tool logs S(t) alongside R(t). Spec §1
   assumed logs are readback; "S(t) if logged" (already in §8's RunLog row) is
   confirmed real and useful — real S(t) matched `expect` exactly, which is the
   validation use case working end-to-end.

## Viewer

Iterations: normalize toggle (mixed units made the absolute view useless),
real-log overlay (dashed = real setpoint, dotted = readback; thermal lag
clearly visible zoomed), nominal-step color bands tying plot to graph pane.
(Screenshots of real recipes are kept out of this public repo.)

Not done (candidates for next round): valve/state track under the plot,
reflectance (no data yet), per-unit y-axes, editing.
