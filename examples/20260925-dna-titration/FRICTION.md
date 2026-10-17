# Friction list: 2026-09-25 DNA titration hand-built example

This records every awkward or missing piece found while assembling this container, per the Phase 0 task in the roadmap. This list becomes manifest v0.

## Resolved: the `{platemap}` directive now renders locally

`myst build` first reported `Unknown plugin "../../plugins/platemap/platemap.mjs"` and then `unknown directive: platemap`, since the plugin lives in `nucleus-eng/devstudio-board`, not in this repo. Pulling `plugins/platemap/platemap.mjs` and `platemap-widget.mjs` from that repo fixed it. `platemap-widget.mjs` needed a second copy inside this experiment's own folder too. The plugin's own README explains why: mystmd resolves an anywidget's esm path against the document's folder, not the plugin's. The build now produces a real `anywidget` node with the platemap's wells and conditions, matching the published DevNote's own output.

`build/platemap.csv` already carries all five required columns: `Date`, `Experiment`, `Well`, `Name`, `Type`. These match the plugin's own `REQUIRED_COLUMNS` list, so the file needed no changes.

## Resolved: a figure now exists, via a real CDK run

`nucleus-cdk` turned out to be a public pip package, `pip install nucleus-cdk==0.6.2`, even though its source repository is private. The context doc's note that it is "not publicly readable" was about the repository, not the package. `figures/fig-01.py` adapts the published DevNote's own `platereader.ipynb`, the cell labeled `cn-20260925-fig1`. It reads from this container's own `measurements/plate-reader-01.ref` and `build/platemap.csv` instead of a Google Drive download, and produces `figures/fig-01.svg` plus a `figures/fig-01.json` figure record.

Installing `nucleus-cdk` pulled in a large dependency tree, including `torch` and several imaging libraries. Its README describes only plate reader and liposome analysis. Worth asking whether that is expected, or whether a lighter install extra exists for the plate-reader-only path this project needs first.

Running the real loader also surfaced two warnings worth keeping. `cdk.instruments.platereader` reported a suspected duplicate plate in the raw file. It also found no matching reads for `Count`, `Mean`, `Std Dev`, `CV (%)` in the file's procedural metadata. Neither stopped the figure from being produced. Both are recorded in `figures/fig-01.json` rather than investigated further here.

A separate bug surfaced along the way. `measurements/plate-reader-01.ref`'s `path` was one `../` short, written without actually resolving it against the file's own location. Counting directories instead of guessing fixed it. A relative path inside a reference file can look right on inspection and still fail silently until something actually reads it.

## The platemap's own Date column is wrong

Every row in `build/platemap.csv` reads `2026-09-24`, one day before this build's own file and folder names (`2026-09-25`). This is not a new finding: the DevNote's own unpublished review notes flag the same mismatch for this exact platemap and leave it unresolved. This container notes the mismatch in `build/provenance.yaml` instead of correcting the date. The real run date cannot be confirmed from the files on hand.

## Resolved: build composition is now copied into the container

The reagent volumes for this build now live at `build/composition.csv`, copied in rather than left as an external reference. Decided 2026-10-17: a container stays self-contained wherever practical. Small, experiment-specific files (platemap, provenance, build composition) get copied in. Raw measurement data stays a reference, since that is the one category that can get large, especially once microscopy is in scope.

## Resolved: DNA construct files are now copied into the container

This build's three DNA construct sequence files now live at `parts/`, copied in from the published bundle's `dna/` folder. Decided 2026-10-17: a part reference can be a local path or a URL, the same local-or-URL choice `measurements/*.ref` already makes. Local copies were used here because the files were already on hand and no shared parts repository is known yet.

## Resolved: the checker ran, for real, against this platemap

`nucleus-eng/nucleus-skills` turned out to be a plugin marketplace, not something to clone and import. Its `build-platemap` skill still ships ordinary, standard-library Python scripts that run on their own. `scripts/check-platemap.py` and `scripts/platemap_common.py` were pulled and run against `build/platemap.csv`: zero blocking findings, 84 warnings, zero info. Every warning is one of two kinds. `[Fluorescein] (uM)` is blank on the 75 rows that are not calibration standards, which is correct. Every well's recorded volume columns also sum to less than `Rxn Volume (uL)`. That is real, not a false alarm. This platemap never recorded a per-well water or DNA volume, only `EsaR Vol (uL)`.

The checker also caught something the build process missed. `build/provenance.yaml` was first written with field names this project invented (`mode`, `fields`, `source_files`), not the skill's own schema. That schema names `platemap_kind`, `source`/`recipe` pins, and a four-state `columns` map. The four states are `source`/`derived`/`imputed`/`assumed`, one richer than the three states this project used before. Run with `--provenance`, the tool reported every column as having no provenance entry at all, since it read a shape it did not recognize. `build/provenance.yaml` now follows the skill's actual schema and checks clean against it. Its `source` and `recipe` pins use `git hash-object`, not `sha256`. That is a second real format mismatch, since this project's `measurements/*.ref` uses `sha256`. The parts list that schema does not cover now lives under its own `container_extensions` key in the same file. The tool silently ignores that key rather than rejecting it.

One structural mismatch surfaced along the way. The skill's `source`/`recipe` pins resolve relative to wherever the checker is invoked from. This project's own `measurements/*.ref` resolves relative to the `.ref` file's own folder. Both are reasonable, and they disagree, worth settling in Phase 1 rather than copying whichever one happened to get written first.

## The real plugin is locally bundled, not remotely hosted

The published DevNote's `curvenote.yml` lists its plugins as relative paths (`../../plugins/platemap/platemap.mjs`), not a pinned, remotely hosted ESM module. The decisions log calls for one pinned, remotely hosted widget component. This example did not test that remote-hosting path, so the anywidget-ESM open question is still open.
