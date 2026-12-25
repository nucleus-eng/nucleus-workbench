# Container manifest v0

This is the first written version of the Nucleus Bench container format, drawn from a hand-built DNA titration example (an early working copy; the examples that ship with the app are in `starter-examples/`), not designed in the abstract. It is a draft. When Phase 2 or Phase 3 finds a gap, update it and record the reason in `ROADMAP.md`.

## Container layout

A container is one folder with a fixed shape:

```
<experiment>/
  manifest.json
  experiment.md
  myst.yml
  microscopy.json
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
| `packed_with` | object | Written by Pack. `nucleus_bench` is the app version that made the pack, and `build` is its commit. Optional. |
| `resolved_items` | array of strings | A short history of gaps this container's own assembly found and fixed. Optional, and only useful while the format is still new. |

`files` holds: `narrative` (the path to `experiment.md`), `platemap`, `composition`, `provenance`, `parts` (an array), `measurements` (an array), and `figures` (an array).

## build/platemap.csv

Five columns are required in every platemap: `Date`, `Experiment`, `Well`, `Name`, `Type`. This list comes from `nucleus-skills`' `build-platemap` skill (`platemap_common.PLATEMAP_COLUMNS`), confirmed independently against the `{platemap}` MyST plugin's own required-column list in `nucleus-eng/devstudio-board`. A file missing any of these fails to render. Every other column is a composition field specific to the experiment, for example `DNA Template (nM)` or `[AHSL] (uM)`.

Resolved: the schema's one true owner is `nucleus-devnote-archive-1/devnotes/2026-bhasin-platemaps/main.md`. `nucleus-skills`' `build-platemap` skill says so directly and calls its own copy a port that must stay in sync. A separately published tutorial disagrees with the DevNote in two places, and the DevNote wins both times: it does not make `Rxn Volume (uL)` a sixth required column, and it does not drop `Blank` from the type vocabulary. This manifest is a fourth copy. It defers to the same DevNote here, rather than restating the rule independently.

## build/provenance.yaml

This file follows `nucleus-skills`' `build-platemap` schema exactly, verified by running its real `scripts/check-platemap.py` against it. Four top-level keys matter. `platemap_kind` is `prospective` (a plan) or `retrospective` (a record of a completed run). `source` names where this platemap came from, and `recipe` names the composition its columns derive from. `columns` holds one entry per platemap column. `source` and `recipe` are each a `{path, blob}` pin, where `blob` is `git hash-object`'s digest, not a `sha256` checksum. That choice is deliberate on the skill's part, and it differs from this manifest's own `measurements/*.ref`, noted below. Each `columns` entry carries a state and, optionally, a `note`. The four states are `source` (typed in by a person), `derived` (computed from other fields), `imputed` (inferred from context), and `assumed` (chosen and needing review).

A `container_extensions` key holds what this schema does not cover. Right now that is `parts`, a list of the DNA constructs this build depends on. Each entry has a `name`, a `path` (local or URL), and a `role` stating how it was used: directly in a well, or one step removed, such as a construct used to pre-express a protein added to the plate. The checker ignores this key rather than rejecting it, so it is safe to extend.

Resolved: `manifest.json`'s `mode` stays the one place this project decides plan versus record, at the scope of the whole container, not the platemap alone. `provenance.yaml`'s `platemap_kind` still has to carry the same fact in the skill's own words, `prospective` or `retrospective`, since `check-platemap.py` reads that exact key. It is written from `mode`, though, not decided separately. Neither field is otherwise very useful on its own. What actually changes a platemap's checking behavior is the instrument, plate reader or microscope. `check-platemap.py --instrument` takes that directly, and it decides whether an edge well is a warning or a blocking finding. This container now records that on each measurement instead: `measurements/*.ref` carries an `instrument_class` of `platereader` or `microscope`, alongside the specific `instrument` model (`synergy2`), see below.

## measurements/*.ref

One file per raw measurement. A `.ref` names the `instrument`, a specific model such as `synergy2`, and an `instrument_class`, either `platereader` or `microscope`. That class feeds `check-platemap.py --instrument` directly. A `.ref` also names a `read_type`, and a `file` block. The `file` block holds either a `path` (local) or a `url`, plus a `sha256` checksum. The `.ref` also names the `platemap` it belongs to. A relative `path` resolves against the `.ref` file's own folder, not the container root. Getting this wrong fails silently until something actually reads the file. Phase 2's implementation needs to resolve the path and make sure it exists at write time, not leave it to be discovered later.

Resolved: this stays file-relative, on purpose, since a desktop app can always find a file's own folder without caring what directory the app itself launched from. `build-platemap`'s own `source`/`recipe` pins resolve differently, against wherever `check-platemap.py` is invoked from. That convention was written for a command run by hand from a repository root. Changing that tool is not this project's call. When Phase 2 shells out to it, the app sets the subprocess's working directory to the container root explicitly. It does not depend on wherever the app itself happened to start. Even a pin whose path does not resolve is not a failure: `check-platemap.py` treats that case as informational, since the `blob` carries the pin's real identity.

## microscopy.json

A list of named wells a scientist points the Analyze microscopy viewer at: `{"wells":
[{"label": "D4", "source": "https://…/SH-0925-D4_….zarr/D/4/0", "colors": ["00FF00",
"FF0000"], "contrast_limits": [[800, 4000], [1000, 7000]]}, …]}`. `label` is whatever a
scientist calls the well in the picker. `source` is the exact URL vizarr's own `addImage`
takes, a full OME-Zarr store, or one well's own path inside an OME-NGFF plate store.
`colors` and `contrast_limits` are both optional, one entry per channel, in the store's own
channel order. Left out, a well opens at whatever color and contrast window the store's own
`omero` metadata carries. A real acquisition tends to set that to the detector's full range,
far wider than where real signal sits. This file is absent until a scientist adds a first
well, same as `measurements/` before a first measurement is attached.

Resolved: this is a new file, not an entry under `measurements/*.ref`, on purpose. A `.ref`
names one downloadable file and a hash of its exact bytes. A zarr store is a tree of many
small chunk files, not one, so nothing in that format applies to it. This file also never
copies or downloads anything: the app's own server has no code path that fetches a vizarr
source URL, and the data stays wherever it is already hosted.

## figures/fig-NN.json

The figure record for `fig-NN.svg`, generated by `fig-NN.py`. It holds the CDK version used, and the measurement and platemap this figure was built from, each with a checksum. It also holds the exact conditions shown, and any warnings the analysis code raised while running. A figure stays reproducible as long as this record, the code, and the checksums it names all still resolve to the same bytes.

A kept figure is not always a plate-reader plot. Analyze's microscopy "export this region" action keeps one too. It writes the same trio, `<name>.py`, `<name>.png`, and `<name>.json`, with a PNG standing in for the SVG. Its own JSON record carries `"kind": "microscopy"` instead of the CDK fields above, plus the well, store, colors, contrast, and bbox the crop was made from. `<name>.py` calls `microscopy_crop.render_fov_crop` (`app/microscopy_crop.py`) with those same values written in as literal arguments. That reproduces the exact same PNG on its own, the same way a plate-reader figure's own script does.

## Hashing: sha256 by default, git only where required

`measurements/*.ref` uses `sha256` and stays that way. `build/provenance.yaml`'s `source`/`recipe` pins use `git hash-object` instead. `check-platemap.py` itself computes and compares that specific digest, so this is not a choice this project is free to make differently there.

The reason this project does not adopt `git hash-object` more broadly: Nucleus Bench is meant to ship as a desktop app for bench scientists. A bench scientist must not need git installed for the app to work. Bundling git is feasible, other desktop apps do it, but it adds a real cost. It means a platform-specific binary for macOS, Windows and Linux each, tens of megabytes per platform. It also means code-signing and notarization work on macOS, plus an ongoing update burden, all to support one feature. When git is absent, `check-platemap.py`'s own `check_pin` already degrades gracefully. It reports an unverified pin as informational, not as a failure. That degrade is an acceptable outcome, so this project does not plan to bundle git. `sha256` needs nothing beyond Python's standard library, and it verifies the same way regardless of what else is installed. That is why it stays the default for anything this project's own format controls.

## Carried-over open items

Resolved since the previous draft: the `mode`/`platemap_kind` naming question, the `measurements/*.ref` versus `build-platemap` pin path-resolution question, and the hashing-scheme question, all noted above.

Out of scope for now, by the user's own call. `nucleus-cdk` pulls in `torch` and several imaging libraries, though its own README describes only plate reader and liposome analysis. It also raised loader warnings on this container's raw data. Both are treated as the CDK's own concern, abstracted away behind its container, not a Nucleus Bench problem to solve here.

`extract-conditions`, the skill upstream of `build-platemap`, is read but not yet built on. Deferred deliberately. `nucleus-skills` itself says a content review of its skills has never been done. `extract-conditions`' own condition-table description already contradicts `build-platemap` on whether `Rxn Volume (uL)` is required. That contradiction is worth resolving before this project depends on it.
