# MRLR — MOCVD Recipe / Log / Reflectance unification

Unifies MOCVD reactor recipes, tool logs, and in-situ reflectance data into a
common representation. Time is the fundamental axis of growth; Z is the
fundamental axis of the final stack; relating the two is the core problem.
Current thinking lives in `Brainstorming/` — read it before design work.

## Public repository

This repo is public. Its scope is an open specification for MOCVD recipes
plus small conversion tools — not more. The spec covers recipe intent, raw
run data (logs, reflectance), and the structures analysis results attach to
(Spec 00 §0); analysis algorithms live elsewhere. Never commit real recipes, tool
configuration files, run logs or other lab data, or details of private
projects (lab infrastructure, control/monitoring software). Real data stays
in gitignored local directories; tests use synthetic fixtures.

## Physics first

The data describes a physical process (gas flows, pressures, temperatures,
thin-film interference). When writing, ideating, or coding, always reason
about the physical effects behind the data — e.g., readback lags setpoint,
deposited layers can be etched by later steps, reflectance oscillations encode
growth rate and roughness. If a design or result conflicts with the physics,
say so.

Units must be explicit in every data structure definition. The canonical
internal unit system will be fixed in a spec (deferred for now).

## Collaboration

Ask for input frequently and often — questions are the most impactful way to
steer this project. Prefer asking over assuming, especially on domain and
design decisions.

## Documentation

Specs and docs are concise and specific. State the fact; skip the preamble
and flowery language.

## Code style

Python for now (prototyping speed; a Rust port may come later).

Functional core, imperative shell:
- All functions are pure unless permission is granted first. Approved impure
  functions carry an `impure_` name prefix for future auditing.
- All I/O (file parsing, DB access, etc.) is confined to thin boundary
  modules; everything inside operates on already-loaded immutable data.
- State is managed strictly: immutable data structures (e.g., frozen
  dataclasses); no hidden mutation.
- The fundamental operations are projection functions between well-described
  data structures. Define the structures precisely first; the transformations
  follow.
