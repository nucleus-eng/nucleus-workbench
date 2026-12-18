"""Copies `build/node-bundle` into `dist/Nucleus Bench.app/Contents/Resources/node-myst`,
after `python packaging/setup.py py2app` has already finished.

This runs as a separate step, not as one of `setup.py`'s own `data_files`, for the same
reason `bundle_cdk_into_app.py` does: py2app's own Mach-O rewrite step walks every
compiled binary anywhere in its output, data_files included, and `build/node-bundle`
carries one, the real `node` executable itself. `build/node-bundle` was already
verified relocatable on its own, so it must never go through that rewrite step.
Copying it in after py2app has already finished its own build keeps it out of that
step entirely.

Usage, from the repo root, after `python packaging/setup.py py2app`:
    python packaging/bundle_node_into_app.py
"""

import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
NODE_BUNDLE_DIR = REPO_ROOT / "build" / "node-bundle"
APP_PATH = REPO_ROOT / "dist" / "Nucleus Bench.app"


def main() -> None:
    if not NODE_BUNDLE_DIR.is_dir():
        print(
            "No build/node-bundle found. Run `python packaging/build_node_bundle.py` "
            "first.",
            file=sys.stderr,
        )
        sys.exit(1)
    if not APP_PATH.is_dir():
        print(
            f'"{APP_PATH}" does not exist. Run `python packaging/setup.py py2app` '
            "first.",
            file=sys.stderr,
        )
        sys.exit(1)

    dest = APP_PATH / "Contents" / "Resources" / "node-myst"
    if dest.exists():
        shutil.rmtree(dest)
    print(f"Copying {NODE_BUNDLE_DIR} to {dest}...")
    shutil.copytree(NODE_BUNDLE_DIR, dest, symlinks=True)
    print("Done.")


if __name__ == "__main__":
    main()
