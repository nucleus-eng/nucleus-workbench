"""Builds `build/cdk-bundle`, a self-contained CDK interpreter for `packaging/setup.py`
to bundle into the signed app.

A plain copy of the dev `.venv-cdk` does not work for this: its `bin/python3` symlinks
out to `/opt/anaconda3`, the real interpreter lives outside the repo entirely, and
`conda-pack` does not apply either, since `.venv-cdk` has no `conda-meta` folder (it is
a plain venv layered on the system Anaconda install, not a true conda environment).

The fix, found by actually building and relocating both versions, is to skip venvs
entirely. `uv python install` downloads a `python-build-standalone` build, built to be
portable: checked with `otool -L`, its own dynamic library dependencies are all system
frameworks, and a recursive search finds no symlink anywhere in it pointing outside its
own folder. Copying that standalone interpreter directly, then installing
`requirements-cdk.txt`'s pinned packages straight into its own site-packages, produces
one self-contained tree with no external references at all. This was verified against
`torch` and `cellpose` directly: copied to an unrelated path, with `PATH` stripped to
`/usr/bin:/bin`, a real CDK figure script, a `torch` matrix multiply, and a `cellpose`
model import all still ran correctly. See `PORTABILITY-SCOPE.md` for the full test.

Usage, from the repo root:
    python packaging/build_cdk_bundle.py

Safe to run again. It always rebuilds `build/cdk-bundle` from a clean copy, so a stale
previous attempt never lingers in the bundled result.
"""

import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BUNDLE_DIR = REPO_ROOT / "build" / "cdk-bundle"
REQUIREMENTS = Path(__file__).resolve().parent / "requirements-cdk.txt"

# Pinned to the exact build this bundling approach was verified against. Bump this only
# after rerunning the relocation test in PORTABILITY-SCOPE.md.
PYTHON_VERSION = "3.12.16"


def _find_uv() -> str:
    found = shutil.which("uv")
    if found:
        return found
    for candidate in (
        Path.home() / "Library" / "Python" / "3.9" / "bin" / "uv",
        Path.home() / ".local" / "bin" / "uv",
        Path("/opt/homebrew/bin/uv"),
    ):
        if candidate.is_file():
            return str(candidate)
    print(
        "uv is not installed. Install it first, for example with "
        "`brew install uv` or `pip install --user uv`.",
        file=sys.stderr,
    )
    sys.exit(1)


def _no_external_symlinks(root: Path) -> list[Path]:
    """Every symlink under `root` that resolves to an absolute path outside it. An
    empty list is what makes this tree safe to copy onto another machine.
    """
    offenders = []
    for path in root.rglob("*"):
        if not path.is_symlink():
            continue
        target = path.readlink()
        if target.is_absolute():
            offenders.append(path)
    return offenders


def main() -> None:
    uv = _find_uv()

    print(f"Installing the uv-managed Python {PYTHON_VERSION} build...")
    subprocess.run([uv, "python", "install", PYTHON_VERSION], check=True)
    managed_python = subprocess.run(
        [uv, "python", "find", PYTHON_VERSION], check=True, capture_output=True, text=True
    ).stdout.strip()
    standalone_root = Path(managed_python).resolve().parent.parent

    if BUNDLE_DIR.exists():
        shutil.rmtree(BUNDLE_DIR)
    BUNDLE_DIR.parent.mkdir(parents=True, exist_ok=True)
    print(f"Copying the standalone interpreter from {standalone_root}...")
    shutil.copytree(standalone_root, BUNDLE_DIR, symlinks=True)

    offenders = _no_external_symlinks(BUNDLE_DIR)
    if offenders:
        for path in offenders:
            print(f"  external symlink: {path} -> {path.readlink()}", file=sys.stderr)
        print(
            "The copied interpreter carries a symlink pointing outside its own folder. "
            "That breaks on another machine. Stopping before installing packages into it.",
            file=sys.stderr,
        )
        sys.exit(1)

    bundled_python = BUNDLE_DIR / "bin" / f"python{PYTHON_VERSION.rsplit('.', 1)[0]}"
    print(f"Installing {REQUIREMENTS.name}'s pinned packages into the copy...")
    subprocess.run(
        [
            uv,
            "pip",
            "install",
            "--break-system-packages",
            "--python",
            str(bundled_python),
            "-r",
            str(REQUIREMENTS),
        ],
        check=True,
    )

    offenders = _no_external_symlinks(BUNDLE_DIR)
    if offenders:
        for path in offenders:
            print(f"  external symlink: {path} -> {path.readlink()}", file=sys.stderr)
        print(
            "A package install added a symlink pointing outside the bundle. "
            "Investigate before shipping this build.",
            file=sys.stderr,
        )
        sys.exit(1)

    size_mb = sum(f.stat().st_size for f in BUNDLE_DIR.rglob("*") if f.is_file()) / 1_000_000
    print(f"Done. {BUNDLE_DIR} is ready to bundle, {size_mb:.0f}MB.")


if __name__ == "__main__":
    main()
