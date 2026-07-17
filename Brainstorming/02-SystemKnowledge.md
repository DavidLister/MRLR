# System Knowledge (deferred questions)

Recorded 2026-07-17 during the Spec 00 v1 revision; deferred to a focused
project. Context: `Specs/01-SystemDefinition.md` §4.

## Dynamics model shape

- A device's response depends on system state beyond its own command: MFC
  settling varies with line pressure, heater response with total flow and
  thermal history, composition at the wafer with path transport delays.
  Single-channel models (one lag constant per channel) will not be enough.
- Preference: physically motivated models (first-order thermal, plug-flow
  delay + mixing) over black-box; something like a random forest could work as
  an interim but sacrifices extrapolation and insight.
- Open: how to factor models — per device, per plumbing path, or a joint state
  model? How does `estimate(edge, entry_state)` (Spec 00 §7) compose them?

## Definition epochs and fitted parameters

- Tool wiring/plumbing changes rarely (maintenance, replumbs, MFC swaps) —
  natural "definition epochs". Fitted model parameters change often (every run
  adds data) and drift within an epoch.
- Parameter drift within an epoch is itself a signal: reagent depletion,
  filament aging → maintenance prediction (use case 7 in `00-UseCases.md`).
- Open: do runs reference an epoch id? Where is the boundary between
  SystemDefinition (structural, slow) and fitted knowledge (statistical,
  fast-moving)? How do we avoid fitted params silently absorbing a hardware
  fault that should have been flagged?

## Related

- The "ever-more-accurate model of the machine" ambition in
  `01-InternalRepresentation.md` is this project.
- First data available: thermal lag and MFC settling visible in the SMI
  AI-vs-AO residuals (`Prototypes/GraphView/NOTES.md`).
