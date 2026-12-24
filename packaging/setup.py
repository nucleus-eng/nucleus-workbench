"""py2app build script for Nucleus Bench.

Produces `dist/Nucleus Bench.app`, a standalone macOS app bundling the
FastAPI backend (app/server.py), the vanilla-JS frontend (app/web/), the
vendored platemap skill/plugin, and the bundled example container.

This follows pywebview's own documented macOS packaging path: its freezing
guide (pywebview.flowrl.com/guide/freezing.html) says "macOS: Use py2app"
and reserves PyInstaller for Windows/Linux. OPTIONS['includes'] below is
taken directly from pywebview's own reference template
(examples/py2app_setup.py in github.com/r0x0r/pywebview), which forces in
the PyObjC bridge modules ("WebKit", "Foundation", "webview") its Cocoa
backend needs -- modules py2app's static dependency analysis does not
reliably find on its own.

Usage, from the repo root:
    source .venv-app/bin/activate
    pip install py2app   # once; not a runtime dependency, so not in
                          # app/requirements.txt
    python packaging/setup.py py2app

The result is a working .app, not yet a .dmg -- wrapping it for download is
a separate, later step.
"""

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from setuptools import setup

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "app"))
from version import __version__ as APP_VERSION  # noqa: E402

ENTRY_POINT = [str(REPO_ROOT / "app" / "pywebview_main.py")]


def _find_needed_dylibs(base_prefix: str) -> list[str]:
    """Every @rpath dylib the base interpreter's own C extensions
    (lib-dynload/*.so) need, resolved to real files under base_prefix/lib.

    .venv-app's base interpreter is Anaconda's, not python.org/Homebrew (the
    two pywebview's own FAQ assumes), and these libs (libssl, libffi, and
    others) are dlopen'd by compiled extension modules at runtime -- ctypes
    and ssl both failed to load this way on the first two build attempts,
    each with "Library not loaded: @rpath/lib....dylib" -- rather than
    reached through the Python import graph py2app's static analysis
    follows, so they must be forced in explicitly.
    """
    pyver = f"{sys.version_info.major}.{sys.version_info.minor}"
    dynload = os.path.join(base_prefix, "lib", f"python{pyver}", "lib-dynload")
    if not os.path.isdir(dynload):
        return []
    needed: set[str] = set()
    for name in os.listdir(dynload):
        if not name.endswith(".so"):
            continue
        try:
            out = subprocess.run(
                ["otool", "-L", os.path.join(dynload, name)], capture_output=True, text=True, check=True
            ).stdout
        except (subprocess.CalledProcessError, FileNotFoundError):
            continue
        needed.update(re.findall(r"@rpath/(\S+\.dylib)", out))
    resolved = [os.path.join(base_prefix, "lib", libname) for libname in sorted(needed)]
    return [path for path in resolved if os.path.isfile(path)]


_NEEDED_DYLIBS = _find_needed_dylibs(sys.base_prefix)


def _git_ignored(path: Path) -> frozenset[str]:
    """Absolute paths of the files under `path` that git ignores: local drafts,
    pack snapshots and caches that must not ship to another machine.
    """
    out = subprocess.run(
        ["git", "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--", str(path)],
        cwd=REPO_ROOT, capture_output=True, text=True, check=True,
    ).stdout
    return frozenset(str(REPO_ROOT / name) for name in out.split("\0") if name)


def _tree(
    src: Path,
    dest_prefix: str,
    skip_dirnames: frozenset[str] = frozenset(),
    skip_files: frozenset[str] = frozenset(),
) -> list[tuple[str, list[str]]]:
    """A `data_files`-shaped list for everything under `src`, landing at
    `dest_prefix/<same relative path>` inside the bundle's Resources.
    Mirrors pywebview's own `tree()` helper (same reference template above),
    with the addition of skipping named directories -- used to leave the
    regenerable `_build/` (146M of the bundled example container's 147M)
    out of the bundle.
    """
    entries = []
    for root, dirnames, filenames in os.walk(src):
        dirnames[:] = [d for d in dirnames if d not in skip_dirnames]
        filenames = [
            f for f in filenames
            if os.path.join(root, f) not in skip_files
        ]
        if not filenames:
            continue
        rel = os.path.relpath(root, src)
        dest = dest_prefix if rel == "." else os.path.join(dest_prefix, rel)
        entries.append((dest, [os.path.join(root, f) for f in filenames]))
    return entries


def _write_build_info() -> Path:
    """Stamps which commit and day this build came from, so a running app can
    say what it is. Read by app/server.py's _build_info()."""
    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=REPO_ROOT, capture_output=True, text=True).stdout.strip()

    info = {
        "version": APP_VERSION,
        "commit": git("rev-parse", "--short=8", "HEAD") or None,
        "dirty": bool(git("status", "--porcelain", "--untracked-files=no")),
        "built_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "source": "packaged app",
    }
    path = REPO_ROOT / "build" / "build_info.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
    return path


DATA_FILES = (
    [("", [str(_write_build_info()), str(REPO_ROOT / "vendored.json")])]
    + _tree(REPO_ROOT / "app" / "web", "app/web")
    + _tree(REPO_ROOT / "tools" / "nucleus-skills", "tools/nucleus-skills")
    + _tree(REPO_ROOT / "vendor" / "nucleus-platemap-plugin", "vendor/nucleus-platemap-plugin")
    + _tree(REPO_ROOT / "plugins", "plugins")
    + _tree(
        REPO_ROOT / "starter-examples",
        "examples",
        skip_dirnames=frozenset({"_build", "_packs", ".ipynb_checkpoints"}),
        skip_files=_git_ignored(REPO_ROOT / "starter-examples"),
    )
    # Not build/cdk-bundle: py2app's own Mach-O rewrite step (macholib's
    # MachOStandalone) walks every compiled binary anywhere in the output,
    # data_files included, not just its own frameworks. It tried to rewrite
    # nh3's extension module inside a first attempt at bundling CDK this way
    # and failed: "New Mach-O header is too large to relocate ... (new
    # size=2072, max size=2064, delta=64)". build/cdk-bundle was already
    # verified relocatable on its own (see PORTABILITY-SCOPE.md), so it must
    # never go through this rewrite step at all. packaging/bundle_cdk_into_app.py
    # copies it in after this build finishes instead.
)

OPTIONS = {
    "argv_emulation": False,
    "strip": True,
    # "_cffi_backend": cryptography's Rust bindings import it conditionally
    # at runtime (via mcp -> cryptography), which py2app's static analysis
    # does not follow -- found by actually launching a build, which failed
    # with "ModuleNotFoundError: No module named '_cffi_backend'".
    "includes": ["WebKit", "Foundation", "webview", "_cffi_backend"],
    "frameworks": _NEEDED_DYLIBS,
    # Forced in whole (not just the .py files py2app's dependency graph
    # thinks are reachable): claude_agent_sdk ships a bundled `claude` CLI
    # binary at claude_agent_sdk/_bundled/claude, which its own _find_cli()
    # looks for at that exact package-relative path -- only a whole-package
    # copy preserves it. The rest are the same kind of dynamic-import-heavy
    # ASGI/HTTP/MCP stack that trips up static analysis in py2app and
    # PyInstaller alike; which of these actually turn out to be required is
    # confirmed by building and running, not predicted here.
    "packages": [
        "claude_agent_sdk",
        "mcp",
        "anyio",
        "httpx2",
        "starlette",
        "uvicorn",
        "sse_starlette",
        "pydantic",
        "pydantic_core",
    ],
    "plist": {
        "CFBundleName": "Nucleus Bench",
        "CFBundleDisplayName": "Nucleus Bench",
        "CFBundleIdentifier": "bio.bnext.nucleus-bench",
        "CFBundleShortVersionString": APP_VERSION,
        "CFBundleVersion": APP_VERSION,
        "NSHighResolutionCapable": True,
    },
    # Drawn by packaging/make_icon.py.
    "iconfile": str(REPO_ROOT / "packaging" / "icon" / "nucleus-bench.icns"),
}

setup(
    app=ENTRY_POINT,
    name="Nucleus Bench",
    data_files=DATA_FILES,
    options={"py2app": OPTIONS},
    setup_requires=["py2app"],
)
