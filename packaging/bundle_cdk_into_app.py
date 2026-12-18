"""Copies `build/cdk-bundle` into `dist/Nucleus Bench.app/Contents/Resources/venv-cdk`,
after `python packaging/setup.py py2app` has already finished.

This runs as a separate step, not as one of `setup.py`'s own `data_files`, because
py2app's own Mach-O rewrite step (macholib's `MachOStandalone`) walks every compiled
binary anywhere in its output, `data_files` included, not just its own frameworks. A
first attempt at bundling `build/cdk-bundle` through `data_files` failed there, on
`nh3`'s extension module: "New Mach-O header is too large to relocate ... (new
size=2072, max size=2064, delta=64)". `build/cdk-bundle` was already verified
relocatable on its own, by `build_cdk_bundle.py` and the test in PORTABILITY-SCOPE.md.
It must never go through that rewrite step. Copying it in after `py2app` has already
finished its own build keeps it out of that step entirely.

Usage, from the repo root, after `python packaging/setup.py py2app`:
    python packaging/bundle_cdk_into_app.py
"""

import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CDK_BUNDLE_DIR = REPO_ROOT / "build" / "cdk-bundle"
APP_PATH = REPO_ROOT / "dist" / "Nucleus Bench.app"


def main() -> None:
    if not CDK_BUNDLE_DIR.is_dir():
        print(
            "No build/cdk-bundle found. Run `python packaging/build_cdk_bundle.py` "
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

    dest = APP_PATH / "Contents" / "Resources" / "venv-cdk"
    if dest.exists():
        shutil.rmtree(dest)
    print(f"Copying {CDK_BUNDLE_DIR} to {dest}...")
    shutil.copytree(CDK_BUNDLE_DIR, dest, symlinks=True)
    print("Done.")


if __name__ == "__main__":
    main()
