# Internal Representation

## What the data is
- A recipe file for a tool may have various levels of abstraction, for this program we want to use the PC/MFC/Valve positions as the base internal representation.
    - Abstractions could be built on top later, but the fundamental definition is the nominal flow and thermodynamic conditions.
- The logs from most tools are these raw flow data over time at a nominally-fixed internal.
- Raw reflectance varies a lot by tool and manufacturer. A simple case could be single point reflectance on a single wafer for a single wavelength at a coarse (~10s) interval. The opposite side could be spectral reflectance data at a ~100Hz rate on a planetary susceptor with multiple pockets with different wafers.
    - Here we need to think more about the internal representations, but that's differed until the recipe definition has moved forward
- Time is the fundamental axis for the growth, and Z is the fundamental axis for the final growth stack. Relating the two will be key.

## Recipe files
Right now, I want to ignore _how_ the files would be parsed into this representation and focus entirely on the structure of a recipe file in the abstract.

Consider the state of the apparatus, it can be seen as two vectors: the setpoint and the readback. Each dimension of the setpoint vector corresponds to a PC, MFC, valve or some other device, while the readback will often be the corresponding measured values, but could also include other sensors. It's not necessarily true that all set values are read and vice versa.

These two vectors evolve over time. The log files, handled in more detail later, are just the readback at intervals. The setpoint is more complicated.

A recipe involves setting many valve states over time, and sometimes conditional events are used to trigger the next step. Prior run data is needed to even make an estimate of this duration, to build a model of the tool. For example, a heating command could be to ramp the SP at a certain rate until the temperature is X, however the real value will not follow the SP perfectly and it's crucial that the real temperature be used to drive the process. To describe this as a setpoint vector over time naively would be an approach fraught with issues.

Instead, the current idea is to define a recipe as a graph. The nodes are expected states, but without a built-in time. Edges define the transition between states: both whether and how to ramp, valve states to change (at the start of the edge) and the time taken to do the transition or the condition for transition. The graph would be a DAG, where loops with local variable are allowed, to create structures such as MQWs and SLs, with varying parameters if desired.

Branching and merging is also allowed, but here certain rules would have to be followed. ~~All paths from nodes A -> E would have to be the same length or one path would have to be flexible. The flexibility has to work with causality. That is, a wait step cannot be the first for on branch if the last step on the other branch is a conditional.~~ *(Superseded 2026-07-16: with a barrier join and hold-at-completion — a branch that finishes early holds its owned channels at their exit values until all branches complete — branch durations are unconstrained and no path-length rule is needed. See `Specs/00-RecipeGraph.md` §5.)* Second, the same variable can't be changed in two places at the same time. I'm not sure yet whether each branch should have unique variables, or this should fit into the causality structure. *(Resolved as channel ownership: concurrent branches declare disjoint sets of setpoint channels they write; conditions may read anything. See `Specs/00-RecipeGraph.md` §5.)*

Some notion of the system response will be needed to estimate conditional step times. In normal cases, historical data can be mined for this. Ideally this tool will build an ever-more-accurate model of the machine's dynamics (response and growth) to enable faster process development.

Nodes can also have labels to define when a new "Nominal Step" is started. These nominal steps could be: bake, anneal, deposit X, etc. One or more nominal steps will be assigned as physical layers.

An important caveat are deposition layers that are later etched. LT GaN for example is mostly etched by the follow-on anneal layer ahead of HT GaN. Both the deposition and the etching are visible in the reflectance data, as is the roughening that takes place right after during the initial HT GaN growth. Other materials may have other unexpected corner cases.

Next steps:
- Refine this conceptually and formalize the specification.
- Try to find cases that break this, and find solutions to those cases.

