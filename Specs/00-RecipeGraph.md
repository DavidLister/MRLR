# Spec 00 — Recipe Graph (strawman v0)

Formalizes the recipe representation from `Brainstorming/01-InternalRepresentation.md`.
Status: strawman for critique. Positions taken deliberately strongly; see §9 for
cases designed to break them and §10 for open questions.

Validation status (2026-07-17, SMI prototype — `Prototypes/GraphView/NOTES.md`):
empirically validated on real data: linear chains, T1 edges, left-limit node
semantics, full-state nodes, `expect`, alignment by graph position. Untested:
concurrency (§5), `Carried` values, conditional terminations/timeouts, loops.
2026-11-24: time base fixed to physical seconds (§3); initial node = idle
state (§2); break cases 13–15 added. 2026-11-25: scope fixed (§0); target
layers (§6); structures grouped by kind, results as attachments (§8).

## 0. Scope

MRLR specifies three kinds of data and how they join:

- **Intent**: the recipe graph (§2–§6), including target layers.
- **Raw run data**: tool logs, in-situ reflectance and other sensor streams,
  converted faithfully from their source files.
- **Analysis results**: growth rates, measured thicknesses, any derived
  quantity. Produced outside MRLR, attached to a run.

The join frame is the RealizedRecipe (§8): physical time and graph position
for time series; nominal steps and layers for per-step and per-layer results.
In scope: the structures, the reference projections that define what a
recipe means (`compile`, `expect`, `align`), and converters from vendor
formats. Out of scope: analysis algorithms (growth-rate fitting, thickness
inference, tool-response models, experiment design); MRLR fixes only their
input and output structures. Reflectance is in scope only as raw data
(ReflectanceSet) and as the feature vocabulary T3 terminations reference.

## 1. Channels and apparatus state

A **Channel** is a reference to a command endpoint of a Device in the tool's
SystemDefinition (`Specs/01-SystemDefinition.md`), which carries the unit
(with provenance: inferred vs confirmed), quantity, domain, and any discrete
state enum. The recipe is pure command intent: it references only setpoint
endpoints. Readbacks exist only in run data, bound to measure endpoints
through the SystemDefinition's relations (`readback_of`, `mirror_of`,
`derived`) — recipe and run data join through the SystemDefinition, never
directly.

The apparatus state at any instant is two vectors: **S(t)** (setpoints, over
the recipe's channels) and **R(t)** (readbacks, over the tool's measure
endpoints). They are asymmetric:

- R lags S. Thermal mass gives heaters seconds-to-minutes of lag; MFCs settle in
  ~1 s; pressure loops are in between. R never equals S during a transient.
- Not bijective. A pyrometer reads wafer temperature with no setpoint; a run/vent
  valve has a setpoint but often no readback.
- R = S at steady state does not imply the physics matches: a drifted MFC reports
  its own (wrong) flow. See break case 9.7.

## 2. Nodes

A **Node** is an expected apparatus state with no built-in time.

```
Node:
  id:        string
  setpoint:  {channel_id: Value | Carried}   # total over setpoint channels
  achieved:  [Predicate over R]              # optional, e.g. |T_pyro − 1050 degC| < 2 degC
  labels:    [string]                        # nominal-step markers, see §6
```

Positions taken:

- **Full state, not delta.** Every node assigns every setpoint channel. Deltas make
  a node's meaning depend on path history; full state makes every node a valid
  comparison anchor and restart point. The reactor physically has a complete state
  at all times — partial description is hidden state. Verbosity is an authoring
  problem, solved by sugar (§8), not by the core representation.
  Exception: nodes inside a concurrent branch assign only the branch's owned
  channels (§5); the full-state rule holds at Fork/Join synchronization points.
- **`Carried` values.** A channel value may be `Carried`: defined as whatever the
  value is when the node is entered at runtime. Required because a
  condition-terminated ramp (e.g. "ramp T until reflectance minimum, then switch
  valve") ends at a setpoint not known a priori. `Carried` is the honest encoding;
  the tool model (§7) bounds it to an interval for validation. Constraint: a
  `Carried` chain must terminate at a literal value earlier in every path reaching
  the node.
  In a RealizedRecipe, Carried resolves to the logged entry value; a skipped step or a live edit makes any node's
  entry Carried for the realized run (break case 14), whether or not the recipe declared it.
- **`achieved` predicates are on R, setpoints are on S.** "Be at 1050 °C" is a
  readback fact, not a setpoint fact. Edges that wait for a state to be reached
  reference the target node's `achieved` predicates.
- **The initial node is the tool's idle state.** Before the first edge the
  apparatus sits at its idle setpoints, which belong to the SystemDefinition
  (Spec 01), not the recipe. The first edge transitions from idle like any
  other: a `Linear` profile on it ramps from the idle value, not from the
  first target (SMI does exactly this; a parser that seeds node 0 with the
  first step's targets gets the start-up ramps wrong). Idle values a tool's
  files don't record are an explicit, flagged assumption at import.

## 3. Edges

An **Edge** is the transition between two nodes.

```
Edge:
  from, to:   node_id
  profiles:   {channel_id: TransitionProfile}
  terminate:  Condition
  timeout:    (duration, Abort | Hold | Proceed)   # mandatory for T2–T4
```

- **Discrete changes are the diff** between the endpoint node states, applied
  at edge start — there is no separate actions list (one source of truth;
  validated against SMI, where an explicit list was pure redundancy). The
  physics still holds: a valve setpoint changes instantly, the gas composition
  at the wafer changes after a transport delay τ (seconds, geometry- and
  flow-dependent); τ belongs to the SystemDefinition's plumbing paths, not the
  recipe.
- **TransitionProfile** is a parameterized function family: the setpoint
  trajectory s(t) from the entry value to the target over the edge. Defined
  now: `Step` (jump at edge start, hold), `Linear(rate: unit/s)` and `SCurve`.
  The family is open by construction — an acceleration-limited
  `SCurve(rate, accel)` and `ToolNative(params)` are anticipated extensions,
  not structural changes. R follows S through the tool dynamics; the recipe
  never specifies R trajectories.
- **`SCurve`** (format name `s_curve`): with entry value a, target b, edge
  duration T and u = t/T, s(t) = a + (b − a)(6u⁵ − 15u⁴ + 10u³). Value, slope
  and curvature match a hold at both ends, so a chain of holds and S-curves is
  C2 (continuous curvature) and never overshoots a or b. The setpoint pauses
  at every node (zero rate there), so consecutive S-curve edges are not one
  continuous sweep. It is the reference semantics for simulation (`expect`). A
  tool that cannot run it gets a **lowered** recipe (§8): one `Linear` edge
  with the same entry, target and duration, never a staircase of small ramps;
  the largest deviation is 0.147 |b − a|, at u = 0.24 and 0.76. A host system
  that executes S-curves natively runs the edge as specified.
  *(Added 2026-11-27, branch recipe-authoring.)*
- **The graph is continuous-time, in physical seconds.** Every duration,
  rate and timeout is in SI seconds. A vendor's recipe time unit is converted
  at import through the tool's clock model (Spec 01 §3): SMI recipe
  "seconds" are controller ticks of ~1.03 s, so a 1000-tick step is ~1030 s
  in the graph. Vendor discrete-time conventions (e.g. SMI's
  ramp-reaches-target-on-the-last-tick sampling) likewise belong to parsers
  and the clock model, never to the graph semantics. *(Decided 2026-11-24.)*
- **Termination** taxonomy:
  - **T1 Duration** — fixed Δt.
  - **T2 Readback predicate** — e.g. T_pyro ≥ 1000 degC; typically the target
    node's `achieved` predicates.
  - **T3 In-situ signal feature** — e.g. Nth reflectance extremum, slope change.
    Reserved in the taxonomy; the feature vocabulary is in scope (§0), its
    definitions deferred with the reflectance representation.
  - **T4 External** — operator or host-system release.
  - **Compound** — `AllOf([...])` / `AnyOf([...])` over the above.
- **Timeout is mandatory** for T2–T4: any condition can fail to trigger (drifted
  sensor, dead heater). Disposition is explicit: Abort, Hold (safe-state, wait for
  operator), or Proceed.

## 4. Loops

```
Loop:
  body:   subgraph (single entry, single exit)
  count:  int                                  # static at compile time
  vars:   {name: [value per iteration]}        # loop-local, e.g. QW In flow grading
```

Loops are authoring structure only: the canonical form is the **unrolled DAG**,
with loop vars substituted per iteration. `count` must be static so the unrolled
graph is well-defined. Condition-terminated loops ("repeat until thickness X") are
deliberately excluded in v0 — see break case 9.8.

## 5. Branch/merge — scoped concurrency

v0 dropped branches; critique reinstated them. Preparing a source on the vent
line (route to vent, set flow, stabilize against flow/pressure readback) while
another source deposits is an internally condition-gated sequence that overlaps
the main timeline (break case 9.5). Compound termination cannot express it: the
actions *following* each independent condition differ, so `AllOf`/`AnyOf` on one
edge is not enough. Single edges still act on many channels; branches exist only
for overlapping *sequences*.

Rules:

- **Fork/Join.** A Fork node splits into branches; its Join is a barrier — all
  branches complete before the graph continues.
- **Channel ownership.** Each branch declares the setpoint channels it writes
  (discrete changes and profiles); owned sets of concurrent branches are
  disjoint.
  Termination conditions may *read* any channel — reads don't conflict
  physically.
- **Hold at completion.** A branch that finishes early holds its owned channels
  at their branch-exit values until the Join. This removes any path-length
  matching rule: branch durations are unconstrained.
- **Branch nodes are partial.** Nodes inside a branch assign only the branch's
  owned channels. §2's full-state rule applies at synchronization points: a
  Fork projects the state vector onto disjoint sub-vectors, the Join
  reassembles a full state.
- **Nesting.** Forks may nest; ownership disjointness applies within each
  scope.

Timeout dispositions (§3) interact with concurrency: if one branch Holds, the
siblings are still running — whether Hold is per-subsystem or whole-apparatus
is open (§10).

## 6. Nominal steps and layers

- A node label opens a **nominal step** (bake, nucleation, LT GaN, anneal,
  HT GaN, QW, barrier, ...); the step runs until the next labeled node. Steps
  partition the timeline.
- A **Layer** is a physical entity in the final stack. Mapping is not 1:1:

```
Layer:
  id:            string
  contributions: [(nominal_step, sign)]   # sign ∈ {+1, −1}
  target:        LayerTarget | None       # intent, authored with the recipe

LayerTarget:
  thickness:     nm                       # net, after all signed contributions
  material:      string                   # e.g. "GaN"; representation open (§10)
```

A step may add material to a layer or remove it from an *earlier* layer: the
anneal step etches the LT GaN layer deposited by the previous step. Layer
thickness is the signed sum of its contributions' thicknesses.

- **Targets are intent.** The recipe still commands durations, not
  thicknesses; the two are linked by growth rate, which comes from a tool
  model (§7) or past runs, not from the recipe. A recipe whose durations and
  targets disagree under the current growth-rate estimate is flagged, not
  corrected. Measured thicknesses are analysis results attached to a run
  (§8), never written back into the recipe.
- **Z-stack**: layers ordered by final position. Z(t) per wafer point is
  ∫ g(t′) dt′ with g the (signed) growth rate; etch-back makes Z(t) non-monotonic,
  so the Z-stack is the *final* projection — intermediate profiles (roughening,
  recovery) are properties of the timeline, not the stack.
- **Target vs measured Z-stack.** The target Z-stack (from LayerTargets) is
  part of the recipe and is what transfers between tools (use case 8). The
  measured Z-stack is a result of one run.

## 7. Tool-response model — interface only

Conditional edges (T2/T3) have no a-priori duration. The recipe graph does not
contain the tool model; it consumes one through a fixed interface:

```
estimate(edge, entry_state) -> (duration: Distribution, trajectories: {channel_id: R(t) expected})
```

Implementations range from "median of historical runs" to fitted dynamics models.
The models themselves live in the SystemDefinition (Spec 01 §4, deferred) —
attached to devices and plumbing paths, and necessarily dependent on system
state beyond the target channel alone. The graph is valid without any model;
estimates only add expected timing.

## 8. Data structures and projections

Core structures (each a future spec or section), grouped by kind (§0):

| Kind      | Structure         | Content                                                        |
|-----------|-------------------|----------------------------------------------------------------|
| Intent    | RecipeGraph       | §2–§6 as authored (loops, sugar intact, target layers)         |
| Intent    | CanonicalGraph    | unrolled, desugared DAG; partial order with Fork/Join intact   |
| Tool      | SystemDefinition  | Spec 01: devices, relations, log bindings, clock model, dynamics |
| Intent    | ExpectedTimeline  | piecewise S(t), expected R(t), expected step durations         |
| Raw       | RunLog            | faithful-to-source ordered samples (see below)                 |
| Raw       | ReflectanceSet    | raw in-situ optical data (representation deferred)             |
| Join      | RealizedRecipe    | CanonicalGraph topology + realized durations/trajectories/residuals |
| Result    | Attachment        | a result keyed to a run (see below)                            |
| Result    | GrowthRecord      | g(t) and derived features per nominal step (an Attachment)     |
| Result    | ZStack (measured) | ordered layers with signed thicknesses (an Attachment)         |

**Attachment** carries any analysis result into the join frame:

```
Attachment:
  run:        RealizedRecipe id
  key:        Interval(t0: s, t1: s) | Step(nominal_step) | Layer(layer_id)
  quantity:   name, unit
  value:      Value | samples over the interval
  provenance: producer, producer version, inputs (data ids)
```

Raw streams other than the tool log (reflectance, pyrometry, external
sensors) enter as their own Raw structures, each with a clock binding
(Spec 01 §3) so `align` can place them on the run's time axis.

**RunLog** records what the file says, nothing more: ordered samples of R(t)
(and S(t) where the tool logs command echoes), raw column keys, timestamps as
recorded. Sample index is the ground truth (monotone, complete); timestamps
are *evidence*, interpreted through the tool's clock model (Spec 01 §3 — SMI:
one row per ~1.03 s controller tick, stamped at 1 s resolution, so stamps
skip a second every ~33 rows; no rows are dropped). Input formats cannot be changed; nothing here is required of
them.

A RunLog may carry its rows, or **per-segment summaries plus a pointer to the source** (tool logs reach GB size).
A segment is a maximal run of rows with constant (position, loop pass, tool state); summaries are a pure projection
of the rows (command-echo and readback statistics, and a histogram of discrete-output patterns, since a route is
an AND of outputs). A first row holding the previous run's state is flagged, not dropped. *(Added 2026-11-27 on
branch align-v0, from linking ~800 runs of one tool; Tools `runlog.py`.)*

**Lineage** (optional, never part of a recipe's content fingerprint): a recipe lists the `parents` it was
derived from (`{recipe, fingerprint, role}`), and each edge may carry an `origin` — the edge it was copied from
(`{recipe, fingerprint, edge}`; an authored edge has an empty `edge`) — and `notes` saying why it differs from
that origin. Recipes are usually built from earlier ones (a family tree); lineage lets a tool show the tree,
diff an edge against its origin, and pull an older edge forward knowing where it came from. *(Added
2026-11-27.)*

**Vendor passthrough** (optional, opaque, never part of the fingerprint): a recipe and each edge may carry
`vendor` data, a JSON object only the vendor converter reads. It holds what a vendor file has and the graph
does not (SMI: block ids, enable flags, raw fields of channels the graph does not represent), so a recipe
imported losslessly converts back byte for byte. Other tools copy it with the edge or drop it; they never
interpret it.

**Lowering** (`lower : RecipeGraph, capabilities -> RecipeGraph, report`) is the best-effort projection onto what
a tool can execute: each construct the tool lacks is rewritten into the nearest one it has (now: `SCurve` →
`Linear`), and every rewrite is reported with its approximation error, so the recipe's intent survives and the
loss is visible. Vendor writers accept only lowered recipes. *(Added 2026-11-27.)*

Fundamental operations are pure projections:

```
compile : RecipeGraph                             -> CanonicalGraph
lower   : RecipeGraph, capabilities               -> RecipeGraph, report   # onto what a tool runs; losses reported
expect  : CanonicalGraph, SystemDefinition        -> ExpectedTimeline
align   : RunLog, CanonicalGraph, SystemDefinition -> RealizedRecipe   # use case 1: validation = residuals
extract : ReflectanceSet, RealizedRecipe          -> GrowthRecord      # use cases 2, 3   (external)
stack   : RealizedRecipe, GrowthRecord            -> ZStack            # use case 8       (external)
```

`compile`, `expect` and `align` are the reference semantics and are
specified here. `extract` and `stack` are analysis: MRLR fixes their
signatures and output structures; implementations live outside (§0).

**`align` is an inference**, not a lookup: it infers the monotone map from
samples to graph position from whatever evidence the log offers, in
decreasing strength: (1) an explicit position channel (SMI's `Layer`),
(2) logged setpoint trajectories matched against commanded transitions —
discrete switches are sharp anchors, (3) readbacks through the dynamics
model, (4) wall clock as weakest prior. Its output is the **RealizedRecipe**:
the nominal graph's topology with realized durations, per-channel realized
trajectories, residuals against expectation, and alignment confidence. The
nominal/real distinction is first-class: nominal recipe (commanded intent) and
realized recipe (what the tool did) share structure and are compared
edge-by-edge.

The realized run starts at the first RUN sample; earlier samples (a stale first row, idle before the recipe) are
outside it. Pauses, skipped edges, live edits and early ends are recorded on the realized edges, and intervals the
graph cannot explain (a position going backwards, an unexpected loop pass) are `Unmodeled`: recorded, never fitted.

```
match : RunLog, [CanonicalGraph], SystemDefinition -> MatchResult
```

`match` chooses the recipe a log followed. Candidates identical in content are one candidate. Identification needs
a minimum number of checked values (a one- or two-step fragment matches almost any recipe of that length) and must
compare discrete states, not only analog values: two recipes can be setpoint-identical and differ only in which
source is routed to the chamber. Near-ties are reported as ambiguous with where the candidates differ.
*(Added 2026-11-27, align-v0; thresholds in Tools are empirical from one tool.)*

A recipe is a **partial order** on state changes; a total order in wall-clock
time exists only after the physics supplies durations — estimated (`expect`) or
realized (`align`). Only there do concurrent branches interleave.

I/O (vendor file parsing → RecipeGraph/RunLog/ReflectanceSet) lives in impure
boundary modules per CLAUDE.md. Authoring sugar (defaults, ramp overlays,
templates) compiles down in `compile`; the core semantics never depend on it.

## 9. Breaking-case catalog

Cases chosen to break the model above. Each names what it stresses.

1. **LT GaN → anneal etch → HT GaN roughen/recover.** Signed layer contributions
   (§6); also: during roughening, reflectance drops from diffuse scattering, not
   thickness — `extract` cannot read g(t) from oscillation period there.
2. **Reflectance-triggered valve event mid-ramp.** Forces `Carried` node values
   (§2); the interrupted ramp's end setpoint is unknowable a priori.
3. **Condition never triggers** (pyrometer drifts low, T2 never satisfied).
   Timeout + disposition (§3) — is Hold-then-operator actually representable in
   the log afterward?
4. **Operator hold / manual intervention mid-run.** The log contains segments no
   recipe edge predicts. `align` must tolerate unmodeled intervals rather than
   force-fitting them. Distinct from the tick/timestamp mismatch (SMI:
   timestamps advance ~3% faster than the row count with no physical hold
   at all, because a tick is ~1.03 s) — a hold is real tool behavior; the
   mismatch is a known clock property. The clock model separates them.
5. **Genuinely parallel conditional sequences.** *Confirmed by critique
   (2026-07-16)*: vent-line source preparation — route source to vent, set MFC,
   stabilize on flow/pressure readback — overlaps a deposition step or smooth
   ramp; the run/vent switch at the interface must see a settled source. This
   forced §5's fork/join back in. Remaining stress: the Join encodes "prep done
   before switch," so a slow prep branch stalls the switch at the barrier — is
   stalling ever the wrong physical behavior (e.g. main branch mid-ramp when
   the barrier hits), and what does a per-branch Hold do to siblings (§10)?
6. **Run/vent transport delay.** Valve setpoint changes at t; composition at the
   wafer changes at t+τ. Validation must not flag the delay as error, and growth
   attribution near interfaces (QWs!) is off by τ if ignored.
7. **Drifted MFC.** S = R but true flow is wrong. Undetectable in `align`;
   detectable only downstream (growth rate, composition shift). Defines the limit
   of log-vs-recipe validation.
8. **Grow-until-thickness loop.** SL capped "when total thickness reaches X"
   breaks static loop counts (§4). Is this physically demanded, or always
   avoidable by pre-computing N?
9. **Planetary spectral reflectance.** Multiple pockets/wafers, sampling gated by
   rotation — per-wafer signals are irregularly sampled. Deferred, but §8's
   ReflectanceSet must not preclude it.
10. **Pause/resume or abort/restart.** One physical wafer, two log timelines, a
    cool-down/reheat the recipe never described.
11. **One label, two physics regimes.** "HT GaN" spans 3D recovery then 2D
    steady growth — one nominal step, two growth modes. Nominal steps are not
    homogeneous in physics; anything averaging per-step must know this.
12. **Logs without a position channel.** Some tools log no step counter — the
    only position evidence is user comments, or nothing. `align` must reach
    tier 2 (setpoint trajectory matching) or lower and still produce a
    RealizedRecipe with honest confidence. The SMI case (tier 1 available) has
    not exercised this path.
13. **Recipe edited mid-run.** The operator changes and saves the recipe
    while it runs; later steps follow the new version. One run, several
    nominal recipes: the RealizedRecipe must reference a recipe *version*
    per segment, and "nominal vs realized" comparison must use the version
    in force at each step. Also: the file on disk after the run may not be
    what ran at the start.
    Observed: recipe files re-saved after their run (the file on disk no longer matches what ran) and copies saved
    later from an old recipe. The RealizedRecipe cites the recipe *content hash* and how the version was
    established: `snapshot` (taken at run start) | `content_match` | `mtime_before_start`.
14. **Operator skips a step mid-ramp.** The tool jumps to a later step and
    ramps on from the channel's *current* value, not the skipped step's
    target. The node reached has `Carried` values even in a recipe with no
    conditional edges — `Carried` is not only for T2/T3 terminations.
15. **Actuator saturation set outside the recipe.** A heater controller's
    output limit (tool configuration, changed by hand between runs) caps
    the heater, so the temperature readback settles short of the setpoint
    while every setpoint is followed exactly. Dynamics are not a linear lag
    (§7): `estimate` needs actuator limits from the SystemDefinition, and
    those limits change between runs (definition epochs far shorter than
    replumbs; `Brainstorming/02-SystemKnowledge.md`). A T2 "temperature
    reached" edge would time out here; the timeout disposition is the
    only protection.

## 10. Open questions

- **Integral terminations and back-scheduling** (from a grower, 2026-11-27): "vent the MO for N total moles
  ahead of growth, and at the right time". Two parts: (1) a termination on an integral, ∫ q(t) dt ≥ N, where q is
  a channel or a quantity a SystemDefinition derives (moles of precursor from a carrier flow and a bubbler
  model) — a T2 on an integral predicate, or its own kind?; (2) scheduling an edge relative to a later one (end
  the vent exactly when growth starts, so the vent starts at t_growth − N/q). (2) is not expressible in a linear
  chain of T1 edges without solving for the start; it suggests either a solver at `compile` (backward from the
  anchor) or a fork whose branch ends at a Join with the growth edge. Lowering for a T1-only tool computes fixed
  durations from the SystemDefinition and reports the assumption.

- Quantity representation before the unit spec exists: (value, unit) pairs
  assumed; canonical unit system still deferred. Interim: units carry a
  provenance flag in the SystemDefinition (inferred units are untrusted — the
  SMI "TEMP (C)" channels peaking at ~600 during nominally ~1000 °C growth are
  the standing example).
- Should `achieved` predicates be required for any node targeted by a T2 edge, or
  can T2 conditions be free-standing?
- Where does wafer/carrier identity live? A run is one timeline but many wafers;
  ZStack is per wafer (or per position, given uniformity).
- Timeout disposition under concurrency: if one branch's timeout says Hold, what
  do sibling branches do? Physically a "hold" usually means the whole apparatus
  goes to a safe state, which suggests Hold/Abort escalate to the run, not the
  branch — but a per-branch Proceed stays local.
- LayerTarget `material`: free string, or a structured composition
  (e.g. In fraction x in InₓGa₁₋ₓN, doping in cm⁻³)? Transfer between tools
  needs the structured form; it is also where target and measured
  composition get compared.
- Attachment keys: are Interval/Step/Layer enough, or do results also need
  wafer/position keys (see wafer identity above)?
- Can a branch's condition read a channel a sibling is actively writing?
  Physically harmless (reads are sensors), but it couples branch durations —
  does `expect` need to model that coupling?
