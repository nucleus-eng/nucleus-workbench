# Nucleus Bench — MVP roadmap

This roadmap sequences the work toward the MVP: Design, Write, Push. It builds on the project's decisions log and open questions. If you have not read that doc, read it first. When a phase finishes or a decision changes its scope, update this roadmap.

The MVP delivers three screens from the wireframe: Design (platemap), Write (annotation and preview), and Pack & share (push to GitHub for Curvenote). Build & measure and Analyze come after the MVP.

## Phase 0: Hand-built end-to-end example

Goal: prove the riskiest links before writing app code.

Tasks:
- Choose a real b.next experiment that already has a platemap and plate reader data.
- Assemble the container folder by hand: `manifest.json`, `experiment.md`, `myst.yml`, `build/platemap.csv`, `build/provenance.yaml`, `measurements/*.ref`, `figures/fig-01.{py,svg,json}`.
- Render the DevNote locally with `mystmd`.
- Push the DevNote to a test GitHub repo and publish it with the Curvenote CLI.
- Record every awkward or missing piece. This list becomes manifest v0.

Exit criteria: the DevNote renders locally and through the Curvenote CLI. A reader can trace a figure back to its data and code. The friction list exists.

This phase answers two open questions directly. Does the Curvenote CLI build run the custom MyST plugins and directives (`{platemap}`, a figure-citation directive)? Does a remotely hosted anywidget ESM render in a Curvenote-published page? If the plugin question fails, the fallback is pre-rendering figures at push time. Every later phase that assumes a live container link then needs to account for that.

## Phase 1: Container spec v0

Goal: write down the container format the app will read and write, based on what Phase 0 found.

Tasks:
- Define manifest v0 fields from the friction list, not from first principles.
- Pick one home for the platemap schema (it currently lives in three places: the DevNote, `platemap_common.py`, and the plugin's JS) and point the other two at it.
- Decide whether the container builds on RO-Crate or stays custom.
- Decide the GitHub layout for DevNotes: one repo for all experiments, a folder per experiment, or a branch naming convention.

Exit criteria: a written container spec that Phase 2 and Phase 3 can build against without guessing.

## Phase 2: Design

Goal: chat plus an interactive plate widget that writes a schema-valid platemap and provenance into the experiment container.

Tasks:
- Wrap the `build-platemap` skill from `nucleus-skills` as the assistant's domain logic for this screen, instead of re-deriving plan/record rules, edge rules, or the checker.
- Build the plate widget as the one anywidget component shared between the app (editable) and published MyST pages (read-only), at a pinned version.
- Wire chat edits and widget edits to the same platemap CSV, so the two paths cannot disagree.
- Surface the checker's findings (warnings, assumptions, info) in the UI, matching the wireframe.
- Assign the experiment UUID at design time, before a build or measurement exists.

Exit criteria: a scientist describes an experiment in chat and gets a proposed 384-well layout with replicates, controls, and edge rules applied. The scientist corrects it by chat or by clicking wells, then saves a platemap and provenance file that passes the checker.

## Phase 3: Write

Goal: MyST annotation plus directives generated from the experiment's artifacts, previewed locally with the same plugins the DevNote uses.

Tasks:
- Generate the directive blocks (`{platemap}`, `{nucleus-figure}`, `{nucleus-conditions}`, `{nucleus-measurements}`, `{nucleus-provenance}`) from the container, matching what Phase 1's spec defines.
- Build the local MyST preview using the same plugin set the Curvenote CLI will run, so what the scientist sees is what gets published.
- Let the scientist write free-text sections (Aim, What we did, Observations, Next) alongside the generated blocks.

Exit criteria: a scientist opens an experiment and writes the narrative sections. The scientist inserts the generated blocks they want and sees an accurate local preview of the published page.

## Phase 4: Pack & push

Goal: commit the DevNote to a GitHub repo for the Curvenote CLI to publish.

Tasks:
- Show container completeness (done, to-do, and note-only items) before packing, matching the wireframe.
- Write a versioned pack that snapshots the container under its existing UUID, without copying data into the DevNote repo.
- Push the DevNote to the GitHub layout decided in Phase 1.
- Record the three findability tiers: local catalog by UUID, the b.next file server catalog, and the ecosystem once the DevNote is published.

Exit criteria: a scientist can pack an experiment, push it, and get a published DevNote that cites the container and never copies it.

## Sequencing

Phase 0 blocks every later phase, because it tests the assumptions Phase 2 through Phase 4 are built on. Phase 1 blocks Phase 2 and Phase 3, because both need a settled container spec to read and write. Phase 2 and Phase 3 can then proceed in parallel, since Design writes the container and Write only reads it. Phase 4 depends on both.

In parallel with Phase 0 and Phase 1: share the wireframe with the development team and two or three b.next scientists for comments.

## Open questions not yet assigned to a phase

These affect scope but do not block Phase 0:
- What fields does manifest v0 need. (Answered inside Phase 0 and Phase 1, not before.)
- When more than one plate is actually measured, how are multi-plate designs handled? (Affects Phase 2 and the Build & measure phase after the MVP.)
