# Building the macOS app

This process produces `dist/Nucleus Bench.app`, then wraps it into
`dist/Nucleus Bench.dmg`. It is a standalone app. It bundles the FastAPI
backend (`app/server.py`) and the frontend (`app/web/`). It also bundles the
vendored platemap skill and plugin, plus a seed copy of the bundled example
container.

This is a working, ad-hoc signed `.dmg`. It carries no Apple Developer
signature or notarization yet. See "Not done yet" below for what that means
for someone opening it on another Mac.

## Build

Run these commands from the repo root.

```bash
python packaging/build_cdk_bundle.py
python packaging/build_node_bundle.py
source .venv-app/bin/activate
pip install -r packaging/requirements-build.txt
python packaging/setup.py py2app
python packaging/bundle_cdk_into_app.py
python packaging/bundle_node_into_app.py
python packaging/scrub_paths.py
python packaging/sign_app.py
python packaging/smoke_test_cdk.py
python packaging/build_dmg.py
```

The first command builds a relocatable CDK interpreter into `build/cdk-bundle`.
Skip it, and the rest of the build still works. CDK analysis then falls back to
`DATA_ROOT/.venv-cdk`, described below. The second command builds a relocatable
Node and `mystmd` install into `build/node-bundle`, the same way. Skip it too, and
the local MyST preview falls back to a system `myst` on `PATH`, exactly as before
this bundling work. The third command activates the app's own virtual environment.
The fourth command installs `py2app`, a build-time tool, not a runtime dependency.
The fifth command runs the main build. The sixth and seventh commands copy in
`build/cdk-bundle` and `build/node-bundle`. Each is a separate step. Neither is
one of the fifth command's own `data_files`. See "What gets bundled, and where
it lands" below for why that separation matters.

The eighth command, `scrub_paths.py`, removes this machine's folder paths from
the app. The next command re-signs the whole app ad-hoc, covering the two bundles the
sixth and seventh commands just added. Never skip this step once either bundle is
in place: a real test found that a quarantined copy with a broken signature does
not just show the usual Gatekeeper warning. It gets killed outright, with no
recoverable dialog at all. See "The unsigned install experience" below for that
test. The command after that imports the CDK packages and runs example figure scripts with the
bundled Python. If it fails, do not build the `.dmg`. The last command wraps the signed app into `dist/Nucleus Bench.dmg`, with
`hdiutil`, already part of every Mac.

The result is `dist/Nucleus Bench.app`. Launch it the normal way: double
click it in Finder, or run `open "dist/Nucleus Bench.app"`. Do not launch
the bundled executable directly from a shell. See "Why `open`, not the raw
binary" below for the reason.

If you change `packaging/setup.py` or any bundled asset, remove the old
build first: `rm -rf build dist`.

## Why py2app, not PyInstaller

pywebview's own freezing guide says to use py2app on macOS. It reserves
PyInstaller for Windows and Linux. Read the guide at
[pywebview.flowrl.com/guide/freezing.html](https://pywebview.flowrl.com/guide/freezing.html).

`packaging/setup.py`'s `OPTIONS['includes']` list comes directly from
pywebview's own reference template. That template is
`examples/py2app_setup.py` in
[github.com/r0x0r/pywebview](https://github.com/r0x0r/pywebview). It forces
in the PyObjC bridge modules the Cocoa backend needs: `WebKit`,
`Foundation`, and `webview`. py2app's static dependency analysis does not
find these on its own.

py2app only builds for macOS. A later Windows or Linux build uses
PyInstaller instead, per the same guide. This project uses one packaging
tool per platform, not one tool for every platform.

## What gets bundled, and where it lands

- `app/web/`, `tools/nucleus-skills/`, `vendor/nucleus-platemap-plugin/`,
  and `plugins/` are read-only resources. They go inside the signed
  bundle's `Contents/Resources` folder.
- `starter-examples/` is bundled as `examples/`. It is the clean test set, separate
  from the working copies in `examples/`. That
  folder holds large build output and test data, about 146M of 147M in one
  experiment. The real seed content is about 19MB. The app never writes to this bundled
  copy at runtime.
- The build forces in the whole `claude_agent_sdk` package through
  `OPTIONS['packages']`, instead of leaving it to dependency analysis. The
  package carries a bundled `claude` CLI binary
  (`claude_agent_sdk/_bundled/claude`, about 240M). This step keeps that
  binary at the exact package-relative path its own `_find_cli()` function
  already looks for it. Chat shells out to this binary. No separate Claude
  Code CLI install is needed on the machine that runs the built app.
- When `build/cdk-bundle` exists, `python packaging/bundle_cdk_into_app.py`
  bundles CDK, after the main build. Run `python packaging/build_cdk_bundle.py`
  first to produce it. That script does not just copy the dev `.venv-cdk`. Its
  `bin/python3` symlinks out to `/opt/anaconda3`, which does not exist on
  another machine. `conda-pack` does not apply either, since `.venv-cdk`
  is a plain venv, not a true conda environment. Instead, the script
  copies a `uv`-managed standalone Python build. A check with `otool -L`,
  plus a symlink check, showed that build stays relocatable. The script
  then reinstalls `requirements-cdk.txt`'s pinned packages straight into
  that copy. See `PORTABILITY-SCOPE.md` for the full test this build was
  checked against, `torch` and `cellpose` included. `bundle_cdk_into_app.py`
  copies that finished result in only after `python packaging/setup.py
  py2app` has already run, not as one of that command's own `data_files`.
  A first attempt that went the `data_files` route failed. py2app's own
  Mach-O rewrite step walks every compiled binary in the output. It
  failed to rewrite `nh3`'s extension module inside the bundled CDK tree.
  Skip both CDK scripts, and the main build still works. `app/server.py`
  falls back to `DATA_ROOT/.venv-cdk` instead. When that is missing too,
  it reports "no CDK interpreter at \<path\>. Install nucleus-cdk into
  .venv-cdk first"
  instead of failing.
- When `build/node-bundle` exists, `python packaging/bundle_node_into_app.py`
  bundles Node and `mystmd`, after the main build, the same way the CDK
  scripts do. Run `python packaging/build_node_bundle.py` first to produce
  it. That script downloads the official Node binary distribution directly.
  It checks that download against its own published checksum. This is
  cleaner than reusing the dev machine's `nvm`-managed install. That install
  carries unrelated global packages. It bloats to several times the size a
  clean install needs. `mystmd` installs into the clean copy with `npm`. See
  `PORTABILITY-SCOPE.md` for the
  relocation test this was checked against. Skip both Node scripts, and the
  main build still works. `app/server.py`'s `build_preview` falls back to
  `_find_executable("myst")` on the system's own `PATH` instead, exactly as
  before this bundling work. When that finds nothing either, it reports
  "the `myst` CLI is not installed or not on PATH. Install Node.js, then
  `npm install -g mystmd`" instead of failing.

## Where the app keeps its data

On first launch, the app creates `~/Library/Application Support/Nucleus
Bench/`. It seeds this folder with a copy of the bundled example container,
plus an empty `experiments/` folder. `credentials.json`, `projects.json`,
and `feedback.json` live there too once the app creates them.

This split comes from two functions in `app/server.py`:
`_resources_root()` and `_data_root()`. The signed bundle's
`Contents/Resources` folder stays read-only. Everything the app writes at
runtime goes to this separate, per-user folder instead.

In a dev checkout, not a frozen build, both roots point to the repo root,
exactly as before this split. Nothing moves and nothing needs migrating.

## Three build problems that only running the app could find

`.venv-app`'s base interpreter comes from Anaconda, not from python.org or
Homebrew. pywebview's own FAQ assumes one of those last two. None of the
three problems below showed up from reading the code or py2app's own docs.
Each one took a build, a run, and a fix.

1. The app failed to launch with "Library not loaded:
   @rpath/libffi.8.dylib", then the same error for `libssl.3.dylib` and
   others. `packaging/setup.py` fixes this with a function called
   `_find_needed_dylibs()`. It runs `otool -L` on every `.so` file in the
   base interpreter's own `lib-dynload` folder. It collects every
   `@rpath/*.dylib` entry it finds, then forces all of them into
   `OPTIONS['frameworks']`. py2app's static dependency walker misses these
   because compiled extension modules load them at runtime, not through
   the Python import graph the walker follows.
2. The app failed with "ModuleNotFoundError: No module named
   '_cffi_backend'". The `cryptography` package, pulled in by `mcp`, loads
   its Rust bindings through this module at runtime, conditionally. Adding
   `_cffi_backend` to `OPTIONS['includes']` fixed it.
3. The app launched, loaded its content, then quit within a few seconds,
   with no error at all. A direct shell launch of the built binary is the
   only case that shows this. It is not a packaging bug. See the next
   section.

## Why `open`, not the raw binary

Launching `dist/Nucleus Bench.app/Contents/MacOS/Nucleus Bench` directly
from a backgrounded shell job still loads and renders the window. Setting
`PYWEBVIEW_LOG=debug` verifies this: the `before_load`, `_pywebviewready`,
and `loaded` events all fire. The process then exits cleanly a few seconds
later, with no error.

Launching the same build with `open "dist/Nucleus Bench.app"`, the normal
way a user starts it from Finder or the Dock, works correctly and keeps
running. `webview.start()` needs a real window-server session, the kind
Finder and LaunchServices set up and a raw shell launch does not.

Use the raw binary only to read its stdout and stderr while debugging.
Judge whether the build works by launching it with `open`.

## Verified against the bundled server

The test launched the app with `open`, found its listening port with
`lsof -p <pid> -iTCP -sTCP:LISTEN`, and called each screen's backing
endpoint directly. Every one of these returned real data read from the
seeded data folder: `/app/web/index.html`, `/api/platemap`,
`/api/experiments`, `/api/write`, `/api/analyze`, `/api/analyze/template`,
`/api/completeness`, and a static figure SVG served from the seeded
`examples/` container.

## Not done yet

- **A real Apple Developer signature, and notarization.** `sign_app.py` only
  applies an ad-hoc signature. That is enough to keep the app's own code
  signature valid after the CDK and Node bundles are added. It is not
  enough to satisfy Gatekeeper's trust policy. Without a real signature,
  Gatekeeper still blocks the first open attempt on any Mac other than the
  one that built it. See `PORTABILITY-SCOPE.md` for the documented
  workaround, and the exact dialog text a real download showed. This is a
  real requirement for a public download, not an optional polish step.
  This pass does not attempt it.
- **Windows and Linux builds.** These use PyInstaller, per pywebview's own
  guide. This pass does not attempt them.
- **An app icon, checked in the Dock.** `packaging/icon/nucleus-bench.icns` is
  drawn by `packaging/make_icon.py` and set as the bundle's `iconfile`. It has
  not been looked at in a built `.app` yet. A launch from source sets the same
  image as the Dock icon.
- **A universal2 build.** This build targets one architecture only, the one
  that `.venv-app`'s interpreter and the bundled `claude` CLI binary use
  (arm64, on the machine that built it). It does not support both Intel and
  Apple Silicon in one file.
