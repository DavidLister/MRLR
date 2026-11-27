# Lessons from linking a tool's history (2026-11-27)

Recorded while linking one reactor's recipes, tool logs, in-situ and ex-situ results over several
years. No data here; each point is what the data forced on the representation.
Positions are proposals for Spec 00/01, for critique.

## Identity

- **A wafer has attempts.** One wafer can see several aborted starts (fell off, paused in the bake, restarted)
  before, or instead of, one completed growth. Proposal: a RealizedRecipe has a role toward a wafer: `growth` or
  `attempt`; a wafer has 0..n attempts and at most one growth. Pieces (cross-section lamellae) are children of a
  wafer. (Spec 00 §10, "where does wafer identity live".)
- **Names typed by people are one correlated piece of evidence**, however many places they appear (log file name,
  reflectance folder, monitoring label). Content (does the log follow the recipe?) outranks them; in practice, typed names
  can be swapped between runs while the content is unambiguous.

## Recipe versions

- **The recipe file on disk is not reliably what ran.** Files are edited and re-saved after runs, copies are made
  later from an old recipe, and an operator can edit setpoints live. Proposal: a RealizedRecipe cites the recipe
  *version* that ran and how that was established (snapshot at run start, content match, file mtime before the run
  start), extending break case 13.
- **Identification needs enough evidence.** A run that reached one or two steps matches almost any recipe of that
  length; require a minimum number of checked values before calling a match an identification.
- **Discrete states are intent.** Two recipes can have identical analog setpoints and differ only in which source
  is routed to the chamber. `align` and identification must compare state channels (routes) as well as analog
  values. The recipe's state codes index the tool's state list per channel.

## Logs

- **Segment by (step, loop pass, state).** PAUSE and RUN alternate within one step; loops repeat steps; a log's
  first row can be the previous run's state; hours of idle can precede the recipe start in the same file. The
  realized start is the first RUN row, the end the last row.
- **Readbacks guard valve logic.** "Group-III and group-V routed to the chamber" is not growth unless the heater
  readback is hot and the group-V flow readback is non-zero. Valve semantics can change across a retrofit; a readback
  condition survives the change where a valve rule does not.
- **A delivered-amount projection is useful and cheap:** per tick, the source's flow readback while its route to
  the chamber is open, summed × tick. Moles need the bubbler model (Spec 01 §4); the route needs plumbing paths
  (Spec 01 §2).

- **Vendor counters need checking, not assuming.** One tool's loop counter is 1-based inside a loop and 0 outside;
  read as 0-based, every loop's first pass was thrown away and looped steps looked skipped. Each vendor field an
  importer interprets deserves one test against a real log.
- **Loops can live outside the recipe file.** A recipe file can record 0 loops while the log shows steps
  repeated (loop flag, count and counter). The RealizedRecipe must carry repeats per edge from
  the log; `compile`'s unrolling only helps when the recipe declares its loops.
- **Edits happen while paused.** Operators change setpoints during PAUSE segments, so live-edit detection must look
  across all segments of a step, and a ramp that consistently reaches another value than the recipe's is a
  different finding (`recipe_mismatch`) from a mid-step edit.
- **The last step of an aborted run is partial:** check a ramp against where it should be by then, or an aborted run
  can never match its own recipe.
- **A one-row log is not a run** (the logger's previous state), and ties must never depend on input order.
- **One decisive check can separate two candidates** whose overall scores are within the margin (a 30 s step vs a
  300 s step); compare candidates pairwise, not only by total score.

- **Run a negative control on any matcher:** match each log again with its best candidate removed. The true recipe
  is often genuinely absent (overwritten, renamed, edited after the run), and near-copies then look like a match.
  A bar that looks strict can still leave a sizeable share of runs "identified" with
  the best removed; raising it trades a few true identifications for far fewer false ones. Report the wrongly-confident count, not only agreement.

## SystemDefinition epochs

- **Channel meaning is per epoch.** Over the years channels were added to the configuration (recipe channel count
  grew stepwise, older recipes are prefixes of the newer channel order), devices were swapped, and valves
  retrofitted. Proposal: log bindings and plumbing semantics carry validity intervals and an
  inferred/confirmed flag; queries by physical device name resolve through the epoch.
- **Bakes and conditioning runs are epoch evidence.** They repeat the same recipe for years; their readbacks (base
  pressure, heater power for a setpoint) trend with hardware changes and are a cheap maintenance signal (use case 7).

- **Validate route rules by agreement rate per period, across many runs** (`align.route_agreement`). A rule can over-fire
  everywhere because it lacks a condition: for example, a changeover valve that sends carrier, not reagent, through
  the same line (the flow controller still reads flow). Adding the condition fixes it in every period, so no epoch
  is needed. A rule that is right in one period and wrong in another marks an epoch boundary; a rule
  that over-fires everywhere lacks a condition.
- **The few steps where a validated rule still disagrees are worth a human look**, not a model change: for example, a step whose valve
  state contradicts the recipe (a manual override, or a deliberate change).

## Clocks

- **Every raw stream needs a clock binding with an uncertainty**, not an offset: controller and
  instrument PC clocks drift by minutes, get reset, and carry wrong or changing time zones and dates.
  `align` should take an offset distribution and prefer content anchors (step switches) over wall clocks.
- **Overlap beats start time.** An in-situ recording can begin during an aborted start and continue through the
  restarted run; attach it to the realization it overlaps most.

## Results

- **Attachments need location keys**: measurement point index, radius, pattern cell, and piece, in addition to
  Interval/Step/Layer (Spec 00 §10, attachment keys).
