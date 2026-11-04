# Vendored vizarr

[hms-dbmi/vizarr](https://github.com/hms-dbmi/vizarr) is a client-side viewer for OME-Zarr and
OME-NGFF images. This folder vendors it two different ways, since two hosts here load a widget
file differently. `vizarr-viewer.mjs` is the one wrapper both hosts share.

- **`vizarr-vendor/dist/`**, vizarr's own multi-file build, lazy-loading codec as it goes.
  `vizarr-viewer.mjs` imports this copy, as `./vizarr-vendor/dist/index.js`, for
  `app/web/host.js`'s Analyze microscopy panel. A plain browser `import` follows that file's
  own further imports on its own, so the split build works there like it does anywhere else.
- **`vizarr-viewer.devnote.mjs`**, a separate, single-file build with vizarr inlined and no
  imports of its own, for a devnote's `:::{anywidget}` block. `myst build` copies only the one
  file a devnote names, never that file's own relative imports, confirmed against a real
  `myst build`: pointing a devnote at the split `vizarr-viewer.mjs` copies that one file in but
  leaves its `vizarr-vendor/dist/index.js` import 404ing, so the widget renders blank. The
  single-file build has nothing left for myst to miss.

Nothing in either build calls out to `hms-dbmi.github.io` or any other host at runtime.

This all sits under `plugins/vizarr/`, not a top-level `vendor/` directory. `myst build` runs
with a container directory as its own project root. A path a devnote references that reaches
outside that directory, such as `../../vendor/...`, does not resolve there. A new
container gets its own copy of `vizarr-viewer.devnote.mjs` instead (see `create_container` in
`app/server.py`), which needs no sibling folder copied alongside it.

- Vendored from commit `be7ccc2`, tagged `v0.3.0`, dated 2026-04-16.
- `vizarr-vendor/dist/` is built with `npx vite build` directly, skipping the `tsc` type pass
  that `npm run build` also runs, on Node 22, per `package.json`'s own `engines` requirement.
  Node 20 fails the build: `vite` and its `rolldown` dependency need Node >=20.19 or >=22.12.
- `vizarr-viewer.devnote.mjs` is built from the wrapper and that same vendored copy with
  `esbuild`, bundled and minified into one file. Left without `--splitting`, `esbuild` inlines
  a dynamic `import()` into the same output file by default. That is what folds vizarr's own
  lazy-loaded codecs in, rather than leaving them as separate chunks.
- Source maps are left out of `vizarr-vendor/dist/`. They are large (most of the vendored
  size) and this copy is never debugged in place.
- The demo-only files in vizarr's own `dist/` (`index.html`, `favicon.*`, `logo.*`,
  `screenshot.png`, `robots.txt`) are left out too. Nothing here imports them.

## Updating this copy

1. Clone `hms-dbmi/vizarr` at the tag or commit to vendor.
2. `npm install --legacy-peer-deps` (needed for Material-UI v4 against React 18), on Node 22.
3. `npx vite build`.
4. Copy every `dist/*.js` file and `dist/LICENSE` into `vizarr-vendor/dist/` here, replacing
   what is there now. Leave out the `.js.map` files and the demo-only assets listed above.
5. From this repository's root, rebuild the single-file devnote copy:
   `npx esbuild plugins/vizarr/vizarr-viewer.mjs --bundle --format=esm --minify --outfile=plugins/vizarr/vizarr-viewer.devnote.mjs`
6. Update the commit, tag, and date above.
