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
import tempfile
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

    # Outside the repo, so a synced folder cannot tag the signed copy.
    staging_dir = Path(tempfile.mkdtemp(prefix="nucleus-bench-dmg-"))
    # A dmg whose root is just the .app, plus an Applications symlink, is the
    # standard macOS drag-to-install layout: double-click to mount, drag the icon
    # onto Applications.
    staged_app = staging_dir / "Nucleus Bench.app"
    subprocess.run(["ditto", "--noextattr", "--norsrc", str(APP_PATH), str(staged_app)], check=True)
    subprocess.run(["codesign", "-v", "--strict", str(staged_app)], check=True)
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
