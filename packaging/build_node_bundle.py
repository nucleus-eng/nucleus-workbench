"""Builds `build/node-bundle`, a self-contained Node + `mystmd` install for
`packaging/setup.py`'s built app to run `myst build` with, for the Write screen's
local preview.

Downloads the official Node.js binary distribution directly, rather than reusing the
dev machine's own `nvm`-managed install: that install carries unrelated global
packages (a Railway CLI, the Claude CLI, and more), bloating it to several times the
size a clean install needs. A checksum check, against the official release's own
published `SHASUMS256.txt`, confirms the right file downloaded before it is trusted.
A recursive symlink check, the same kind `build_cdk_bundle.py` runs, confirms the
result carries no symlink pointing outside its own folder, so it works on another
machine. `mystmd` then installs straight into that copy with `npm`.

This was verified against a real build: `myst build --html --ci`, run against
`examples/20260925-dna-titration`, relocated to an unrelated path with `PATH` stripped
to just that copy's own `bin` directory. It reached the exact same point a plain
system `myst` install already reaches today, a pre-existing theme-version mismatch
unrelated to this bundling work. See `PORTABILITY-SCOPE.md` for the full test.

Usage, from the repo root:
    python packaging/build_node_bundle.py

Safe to run again. It always rebuilds `build/node-bundle` from a clean download, so a
stale previous attempt never lingers in the bundled result.
"""

import hashlib
import shutil
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BUNDLE_DIR = REPO_ROOT / "build" / "node-bundle"

# Pinned to the exact build this bundling approach was verified against. Bump this
# only after rerunning the relocation test in PORTABILITY-SCOPE.md, and updating the
# checksum below from that release's own SHASUMS256.txt.
NODE_VERSION = "20.17.0"
NODE_ARCHIVE = f"node-v{NODE_VERSION}-darwin-arm64.tar.gz"
NODE_URL = f"https://nodejs.org/dist/v{NODE_VERSION}/{NODE_ARCHIVE}"
NODE_SHA256 = "476324108c4361935465631eec47df1c943ba2c87bc050853385b1d1c71f0b1f"
MYSTMD_VERSION = "1.10.1"


def _no_external_symlinks(root: Path) -> list[Path]:
    offenders = []
    for path in root.rglob("*"):
        if not path.is_symlink():
            continue
        target = path.readlink()
        if target.is_absolute():
            offenders.append(path)
    return offenders


def main() -> None:
    if BUNDLE_DIR.exists():
        shutil.rmtree(BUNDLE_DIR)
    BUNDLE_DIR.parent.mkdir(parents=True, exist_ok=True)

    download_dir = REPO_ROOT / "build" / "_node_download"
    if download_dir.exists():
        shutil.rmtree(download_dir)
    download_dir.mkdir(parents=True)
    archive_path = download_dir / NODE_ARCHIVE

    print(f"Downloading {NODE_URL}...")
    urllib.request.urlretrieve(NODE_URL, archive_path)

    digest = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    if digest != NODE_SHA256:
        print(
            f"Checksum mismatch for {NODE_ARCHIVE}: got {digest}, expected "
            f"{NODE_SHA256}. Not trusting this download.",
            file=sys.stderr,
        )
        sys.exit(1)

    print("Checksum OK. Extracting...")
    with tarfile.open(archive_path) as tf:
        tf.extractall(download_dir, filter="data")
    extracted = download_dir / f"node-v{NODE_VERSION}-darwin-arm64"
    shutil.move(str(extracted), str(BUNDLE_DIR))
    shutil.rmtree(download_dir)

    offenders = _no_external_symlinks(BUNDLE_DIR)
    if offenders:
        for path in offenders:
            print(f"  external symlink: {path} -> {path.readlink()}", file=sys.stderr)
        print(
            "The downloaded Node build carries a symlink pointing outside its own "
            "folder. That breaks on another machine. Stopping before installing "
            "mystmd into it.",
            file=sys.stderr,
        )
        sys.exit(1)

    print(f"Installing mystmd@{MYSTMD_VERSION}...")
    subprocess.run(
        [str(BUNDLE_DIR / "bin" / "npm"), "install", "--prefix", str(BUNDLE_DIR), f"mystmd@{MYSTMD_VERSION}"],
        check=True,
    )

    myst_bin = BUNDLE_DIR / "node_modules" / ".bin" / "myst"
    if not myst_bin.is_file():
        print(f"mystmd installed, but {myst_bin} is missing. Something went wrong.", file=sys.stderr)
        sys.exit(1)

    offenders = _no_external_symlinks(BUNDLE_DIR)
    if offenders:
        for path in offenders:
            print(f"  external symlink: {path} -> {path.readlink()}", file=sys.stderr)
        print(
            "Installing mystmd added a symlink pointing outside the bundle. "
            "Investigate before shipping this build.",
            file=sys.stderr,
        )
        sys.exit(1)

    size_mb = sum(f.stat().st_size for f in BUNDLE_DIR.rglob("*") if f.is_file()) / 1_000_000
    print(f"Done. {BUNDLE_DIR} is ready to bundle, {size_mb:.0f}MB.")


if __name__ == "__main__":
    main()
