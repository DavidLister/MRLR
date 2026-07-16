# Spec 00 — Recipe Graph (strawman v0)

Formalizes the recipe representation from `Brainstorming/01-InternalRepresentation.md`.
Status: strawman for critique. Positions taken deliberately strongly; see §9 for
cases designed to break them and §10 for open questions.

## 1. Channels and apparatus state

A **Channel** is one controllable or measurable quantity of the tool.

```
Channel:
  id:            string            # stable, tool-scoped, e.g. "mfc.tmga.run"
  kind:          MFC | PC | Valve | Heater | Rotation | Sensor
  unit:          Unit              # explicit, always; e.g. sccm, Torr, degC, rpm, bool
  domain:        Interval | DiscreteSet
  has_setpoint:  bool
  has_readback:  bool
```

The apparatus state at any instant is two vectors over the channel set:
**S(t)** (setpoints, over channels with `has_setpoint`) and **R(t)** (readbacks,
over channels with `has_readback`). They are asymmetric:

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
- **`achieved` predicates are on R, setpoints are on S.** "Be at 1050 °C" is a
  readback fact, not a setpoint fact. Edges that wait for a state to be reached
  reference the target node's `achieved` predicates.

## 3. Edges

An **Edge** is the transition between two nodes.

```
Edge:
  from, to:     node_id
  actions:      [(channel_id, value)]        # discrete changes applied at edge start
  ramps:        {channel_id: Step | Linear(rate: unit/s) | ToolDefault}
  terminate:    Condition
  timeout:      (duration, Abort | Hold | Proceed)   # mandatory for T2–T4
```

- **Actions** are near-instantaneous discrete changes (valve switches). Note the
  physics: the setpoint changes instantly, the gas composition at the wafer changes
  after a transport delay τ (seconds, geometry- and flow-dependent). τ belongs to
  the tool model, not the recipe.
- **Ramps** interpolate S per channel between `from` and `to` values. `Linear` is
  in setpoint units per second. R follows S through the tool dynamics; the recipe
  never specifies R trajectories.
- **Termination** taxonomy:
  - **T1 Duration** — fixed Δt.
  - **T2 Readback predicate** — e.g. T_pyro ≥ 1000 degC; typically the target
    node's `achieved` predicates.
  - **T3 In-situ signal feature** — e.g. Nth reflectance extremum, slope change.
    Reserved in the taxonomy; feature definitions deferred with the reflectance
    representation.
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
  (actions and ramps); owned sets of concurrent branches are disjoint.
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
```

A step may add material to a layer or remove it from an *earlier* layer: the
anneal step etches the LT GaN layer deposited by the previous step. Layer
thickness is the signed sum of its contributions' thicknesses.

- **Z-stack**: layers ordered by final position. Z(t) per wafer point is
  ∫ g(t′) dt′ with g the (signed) growth rate; etch-back makes Z(t) non-monotonic,
  so the Z-stack is the *final* projection — intermediate profiles (roughening,
  recovery) are properties of the timeline, not the stack.

## 7. Tool-response model — interface only

Conditional edges (T2/T3) have no a-priori duration. The recipe graph does not
contain the tool model; it consumes one through a fixed interface:

```
estimate(edge, entry_state) -> (duration: Distribution, trajectories: {channel_id: R(t) expected})
```

Implementations range from "median of historical runs" to fitted dynamics models.
How the model is built from logs is a separate spec. The graph is valid without
any model; estimates only add expected timing.

## 8. Data structures and projections

Core structures (each a future spec or section):

| Structure         | Content                                                        |
|-------------------|----------------------------------------------------------------|
| RecipeGraph       | §2–§6 as authored (loops, sugar intact)                        |
| CanonicalGraph    | unrolled, desugared DAG; partial order with Fork/Join intact   |
| ToolModel         | §7 implementor + static tool facts (τ delays, channel dynamics)|
| ExpectedTimeline  | piecewise S(t), expected R(t), expected step durations         |
| RunLog            | sampled R(t) (and S(t) if logged) at nominal fixed interval    |
| AlignedRun        | RunLog samples ↦ CanonicalGraph edges/steps + residuals        |
| ReflectanceSet    | raw in-situ optical data (representation deferred)             |
| GrowthRecord      | g(t) and derived features per nominal step                     |
| ZStack            | ordered layers with signed thicknesses                         |

Fundamental operations are pure projections:

```
compile : RecipeGraph                -> CanonicalGraph
expect  : CanonicalGraph, ToolModel  -> ExpectedTimeline
align   : RunLog, CanonicalGraph     -> AlignedRun          # use case 1: validation = align residuals
extract : ReflectanceSet, AlignedRun -> GrowthRecord        # use case 2, 3
stack   : AlignedRun, GrowthRecord   -> ZStack              # use case 8 transferability target
```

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
   force-fitting them.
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

## 10. Open questions

- Quantity representation before the unit spec exists: (value, unit) pairs assumed;
  canonical unit system deferred (per CLAUDE.md).
- Should `achieved` predicates be required for any node targeted by a T2 edge, or
  can T2 conditions be free-standing?
- Ramp shapes beyond Linear (tool-native S-curves, PID-internal profiles): is
  `ToolDefault` + tool model enough?
- Where does wafer/carrier identity live? A run is one timeline but many wafers;
  ZStack is per wafer (or per position, given uniformity).
- Timeout disposition under concurrency: if one branch's timeout says Hold, what
  do sibling branches do? Physically a "hold" usually means the whole apparatus
  goes to a safe state, which suggests Hold/Abort escalate to the run, not the
  branch — but a per-branch Proceed stays local.
- Can a branch's condition read a channel a sibling is actively writing?
  Physically harmless (reads are sensors), but it couples branch durations —
  does `expect` need to model that coupling?
