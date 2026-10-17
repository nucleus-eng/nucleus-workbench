# Container manifest v0

This is the first written version of the Nucleus Bench container format, drawn from the hand-built example at `examples/20260925-dna-titration/`, not designed in the abstract. It is a draft. When Phase 2 or Phase 3 finds a gap, update it and record the reason in `ROADMAP.md`.

## Container layout

A container is one folder with a fixed shape:

```
<experiment>/
  manifest.json
  experiment.md
  myst.yml
  build/
    platemap.csv
    composition.csv
    provenance.yaml
  parts/
    <construct>.gbk
  measurements/
    <measurement>.ref
  figures/
    fig-NN.py
    fig-NN.svg
    fig-NN.json
```

`parts/` and `figures/` are empty until the experiment has constructs or kept figures. Every other path is expected once the experiment reaches record mode.

## The self-contained rule

A container copies in everything that is small and specific to this one experiment: the platemap, the provenance file, the build composition, and the DNA construct files. Only raw measurement data stays a reference rather than a copy. That is the one category that can get large, especially once microscopy is in scope. The same reference choice extends to DNA parts. A part can point at a local file or at a URL. The URL case fits a shared parts repository, so there is no separate copy to keep in sync.

## manifest.json

| Field | Type | Meaning |
| --- | --- | --- |
| `manifest_version` | string | The manifest format version this file follows, `"v0-draft"` for now. |
| `id` | string (UUID) | Assigned at design time. Stays fixed across every later version of this experiment. |
| `version` | integer | Starts at 1. A new version keeps the same `id`. |
| `title` | string | Human-readable experiment title. |
| `build_date` | string (date) | The date this build was physically run. |
| `mode` | `"plan"` or `"record"` | Plan: the layout the assistant proposed. Record: the layout locked to what was actually run. |
| `source` | object | Where this container came from. Not needed once the Design screen writes containers directly. Present here because this one was hand-built. |
| `files` | object | Paths to every other file in the container, grouped by kind (see below). |
| `status` | object | Completeness flags the Pack & share screen reads, one boolean per major piece. |
| `open_items` | array of strings | Known gaps or unresolved questions about this specific container. Optional. Most containers have none. |
| `resolved_items` | array of strings | A short history of gaps this container's own assembly found and fixed. Optional, and only useful while the format is still new. |

`files` holds: `narrative` (the path to `experiment.md`), `platemap`, `composition`, `provenance`, `parts` (an array), `measurements` (an array), and `figures` (an array).

## build/platemap.csv

Five columns are required in every platemap: `Date`, `Experiment`, `Well`, `Name`, `Type`. This list comes from `nucleus-skills`' `build-platemap` skill (`platemap_common.PLATEMAP_COLUMNS`), confirmed independently against the `{platemap}` MyST plugin's own required-column list in `nucleus-eng/devstudio-board`. A file missing any of these fails to render. Every other column is a composition field specific to the experiment, for example `DNA Template (nM)` or `[AHSL] (uM)`.

Resolved: the schema's one true owner is `nucleus-devnote-archive-1/devnotes/2026-bhasin-platemaps/main.md`. `nucleus-skills`' `build-platemap` skill says so directly and calls its own copy a port that must stay in sync. A separately published tutorial disagrees with the DevNote in two places, and the DevNote wins both times: it does not make `Rxn Volume (uL)` a sixth required column, and it does not drop `Blank` from the type vocabulary. This manifest is a fourth copy. It defers to the same DevNote here, rather than restating the rule independently.

## build/provenance.yaml

This file follows `nucleus-skills`' `build-platemap` schema exactly, verified by running its real `scripts/check-platemap.py` against it. Four top-level keys matter. `platemap_kind` is `prospective` (a plan) or `retrospective` (a record of a completed run). `source` names where this platemap came from, and `recipe` names the composition its columns derive from. `columns` holds one entry per platemap column. `source` and `recipe` are each a `{path, blob}` pin, where `blob` is `git hash-object`'s digest, not a `sha256` checksum. That choice is deliberate on the skill's part, and it differs from this manifest's own `measurements/*.ref`, noted below. Each `columns` entry carries a state and, optionally, a `note`. The four states are `source` (typed in by a person), `derived` (computed from other fields), `imputed` (inferred from context), and `assumed` (chosen and needing review).

A `container_extensions` key holds what this schema does not cover. Right now that is `parts`, a list of the DNA constructs this build depends on. Each entry has a `name`, a `path` (local or URL), and a `role` stating how it was used: directly in a well, or one step removed, such as a construct used to pre-express a protein added to the plate. The checker ignores this key rather than rejecting it, so it is safe to extend.

Nucleus Bench's own `mode` field, `plan` or `record` in `manifest.json`, names the same distinction as the skill's `platemap_kind`. The words just differ. Phase 2 needs to either rename one field to match the other, or declare the mapping once and keep both.

## measurements/*.ref

One file per raw measurement. A `.ref` names the `instrument`, a `read_type`, and a `file` block. The `file` block holds either a `path` (local) or a `url`, plus a `sha256` checksum. The `.ref` also names the `platemap` it belongs to. A relative `path` resolves against the `.ref` file's own folder, not the container root. Getting this wrong fails silently until something actually reads the file. Phase 2's implementation needs to resolve the path and make sure it exists at write time, not leave it to be discovered later.

This disagrees with `build-platemap`'s own `source`/`recipe` pins. Those resolve against wherever the checker is invoked from, not against the provenance file's own folder. Both conventions are reasonable on their own. A container that uses both needs to say which rule applies where.

## figures/fig-NN.json

The figure record for `fig-NN.svg`, generated by `fig-NN.py`. It holds the CDK version used, and the measurement and platemap this figure was built from, each with a checksum. It also holds the exact conditions shown, and any warnings the analysis code raised while running. A figure stays reproducible as long as this record, the code, and the checksums it names all still resolve to the same bytes.

## Carried-over open items

These came out of Phase 0 and are not yet settled:

- The `mode`/`platemap_kind` naming mismatch, noted above.
- The `measurements/*.ref` versus `build-platemap` pin path-resolution mismatch, noted above.
- The `sha256` versus `git hash-object` mismatch between `measurements/*.ref` and `build/provenance.yaml`'s pins. One hashing scheme for the whole container stays simpler than carrying both.

Out of scope for now, by the user's own call. `nucleus-cdk` pulls in `torch` and several imaging libraries, though its own README describes only plate reader and liposome analysis. It also raised loader warnings on this container's raw data. Both are treated as the CDK's own concern, abstracted away behind its container, not a Nucleus Bench problem to solve here.
