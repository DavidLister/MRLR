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
  device's dynamics. Not all commands have one (SMI: no readback found for the
  carrier-gas MFCs or rotation in the logged AI set).
- `mirror_of(command, command)` — one logical setpoint drives multiple
  physical branches (SMI: GRPV/GRPIII run PCs and inner/outer pairs are
  byte-identical in the logs).
- `derived(measure, command, relation)` — a different physical quantity on the
  same loop (SMI: AI29 tracks PORT_PURGE's AO53 at scale ≈ 0.6 — flow vs
  pressure on one line).
- Plumbing paths: source → manifold → chamber routes; transport delay τ and
  shared-line coupling are path properties, not device properties.

## 3. Log bindings

Per log format, the mapping raw column ↔ endpoint (+ scale), with evidence.
`Prototypes/GraphView/channel_map.json` is the first instance (SMI: AO = command
echoes in engineering units, AI = measures, DO = valve states; corr ≥ 0.9998
across three runs for all varying AO matches).

A tool's **clock model** also lives here: how log timestamps relate to true
sample time (SMI: nominal 1 Hz command loop with ~3% cycle overhead,
timestamps quantized to 1 s — sample index is ground truth, timestamps are
evidence).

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
