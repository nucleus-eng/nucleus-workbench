"""Wraps `dist/Nucleus Bench.app` into `dist/Nucleus Bench.dmg`, with `hdiutil`,
already part of every Mac.

This produces an unsigned `.dmg`. A Mac that downloads it will see Gatekeeper block
the first open attempt, since nothing here is signed or notarized yet. See
PORTABILITY-SCOPE.md's "The unsigned install experience" for the two documented
workarounds, and for a real test of both against a simulated quarantined download,
not just this build step.

Usage, from the repo root, after `python packaging/setup.py py2app` (plus the two
`bundle_*_into_app.py` steps, to include CDK and MyST):
    python packaging/build_dmg.py
"""

import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_PATH = REPO_ROOT / "dist" / "Nucleus Bench.app"
DMG_PATH = REPO_ROOT / "dist" / "Nucleus Bench.dmg"


def main() -> None:
    if not APP_PATH.is_dir():
        print(
            f'"{APP_PATH}" does not exist. Run `python packaging/setup.py py2app` '
            "first.",
            file=sys.stderr,
        )
        sys.exit(1)

    if DMG_PATH.exists():
        DMG_PATH.unlink()

    staging_dir = REPO_ROOT / "build" / "_dmg_staging"
    if staging_dir.exists():
        shutil.rmtree(staging_dir)
    staging_dir.mkdir(parents=True)
    # A dmg whose root is just the .app, plus an Applications symlink, is the
    # standard macOS drag-to-install layout: double-click to mount, drag the icon
    # onto Applications.
    shutil.copytree(APP_PATH, staging_dir / "Nucleus Bench.app", symlinks=True)
    (staging_dir / "Applications").symlink_to("/Applications")

    print(f"Building {DMG_PATH}...")
    subprocess.run(
        [
            "hdiutil",
            "create",
            "-volname",
            "Nucleus Bench",
            "-srcfolder",
            str(staging_dir),
            "-ov",
            "-format",
            "UDZO",
            str(DMG_PATH),
        ],
        check=True,
    )
    shutil.rmtree(staging_dir)

    size_mb = DMG_PATH.stat().st_size / 1_000_000
    print(f"Done. {DMG_PATH} is ready, {size_mb:.0f}MB.")


if __name__ == "__main__":
    main()
