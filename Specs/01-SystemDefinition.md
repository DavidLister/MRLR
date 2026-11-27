# Spec 01 — System Definition (strawman v0)

Per-tool catalog of what the apparatus IS, separate from what recipes command
(Spec 00) and what runs record (RunLog). Recipes reference command endpoints;
logs bind to endpoints via this document's mappings; recipe and run data never
reference each other directly — this is the join.

Status: strawman. Structure motivated by the SMI prototype findings
(`Prototypes/GraphView/NOTES.md`); dynamics deliberately deferred
(`Brainstorming/02-SystemKnowledge.md`).

## 1. Devices and endpoints

A **Device** is a physical entity: MFC, pressure controller, heater zone,
valve/manifold, rotation drive, bare sensor.

```
Device:
  id:        string                  # tool-scoped, e.g. "mfc.tmga"
  kind:      MFC | PC | Heater | Valve | Rotation | Sensor
  commands:  [Endpoint]              # setpoint signals it accepts
  measures:  [Endpoint]              # signals it emits

Endpoint:
  id:        string                  # e.g. "mfc.tmga.flow.sp"
  quantity:  string                  # flow, pressure, temperature, position...
  unit:      Unit
  unit_provenance: inferred | confirmed   # inferred units are untrusted
  domain:    Interval | DiscreteSet
```

A recipe graph channel (Spec 00 §1) is a reference to a command endpoint.
Readback values exist only in run data, bound to measure endpoints.

## 2. Relations

Facts about how endpoints relate physically. Each carries its evidence
(configured, or discovered with correlation/scale stats).

- `readback_of(measure, command)` — the measure tracks the command through the
  device's dynamics. Not all commands have one (SMI: some MFCs and the
  rotation have no readback in the logged analog inputs).
- `mirror_of(command, command)` — one logical setpoint drives multiple
  physical branches (SMI: several pressure-controller and MFC pairs carry
  byte-identical setpoints in the logs).
- `derived(measure, command, relation)` — a different physical quantity on the
  same loop (SMI: a purge line's measured input tracks its flow setpoint at
  a fixed scale — flow vs pressure on one line).
- Plumbing paths: source → manifold → chamber routes; transport delay τ and
  shared-line coupling are path properties, not device properties.
- **Route rules** (minimal plumbing fact, v0): a command channel in state X means these discrete outputs are all on
  and these all off, optionally with a readback guard (a flow readback above a floor). Validate rules by their
  agreement rate per period across many runs: a rule right in one period and wrong in another marks an epoch
  boundary; a rule that over-fires everywhere lacks a condition (e.g. a changeover that sends carrier, not reagent,
  through the same line). *(Added 2026-11-27, align-v0.)*

## 3. Log bindings

Per log format, the mapping raw column ↔ endpoint (+ scale), with evidence.
For SMI the mapping was discovered by correlating logged columns against the
projected recipe (analog outputs = command echoes in engineering units,
analog inputs = measures, digital outputs = valve states; corr ≥ 0.9998
across three runs for all varying outputs). A tool's bindings are its own
configuration and are not published with this spec.

Bindings and route rules carry **validity intervals** (definition epochs) and a provenance (inferred |
confirmed): channels are added to a tool's configuration over the years, devices are swapped, valves retrofitted.
Resolving a SystemDefinition for a run uses the run's date at day precision; two bindings for one endpoint valid on
the same day are an error. *(Added 2026-11-27, align-v0.)*

A tool's **clock model** also lives here: how log timestamps relate to true
sample time, and how the tool's recipe time unit relates to physical
seconds. SMI: the controller counts recipe time in ticks it calls seconds;
one tick is 1.0295 s (measured 2026-11 on two independent clocks; long steps
1.029–1.031 s), and the log writes one row per tick with timestamps quantized
to 1 s. Sample index is ground truth, timestamps are evidence, and recipe
durations are converted ticks × tick length at import (Spec 00 §3).

The clock binding carries an **offset interval**, not a constant: a controller PC can drift by minutes over years
and be reset; instrument PCs can carry wrong dates and zones. `align` prefers content anchors (position changes)
over wall clocks. *(Added 2026-11-27, align-v0.)*

Open: is the tick length constant per tool, or does it vary with controller
load (number of active channels, logging) and need a per-run fit?

## 4. Dynamics — deferred

Device response and transient prediction belong here (thermal lag, MFC
settling, path transport delays), consumed by Spec 00 §7's `estimate`
interface. Known requirements, from discussion:

- Response depends on more than the device's own command (chamber pressure,
  total flow, thermal state) — single-channel models are insufficient.
- Physically motivated models preferred; black-box regressors acceptable as
  interim.

Details, and the versioning of fitted parameters against maintenance history
(definition epochs), are deferred to a focused project — questions recorded in
`Brainstorming/02-SystemKnowledge.md`.
