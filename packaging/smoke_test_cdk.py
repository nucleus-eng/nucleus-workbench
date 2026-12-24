"""Runs example figure scripts with the Python inside the built app.

Run after `sign_app.py` and before `build_dmg.py`. It copies the bundled
examples and plugins to a temporary folder, so it never writes into the app,
and it fails the build if a package does not import or a figure script cannot
find its data.

Usage, from the repo root:
    python packaging/smoke_test_cdk.py
"""

import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
RESOURCES = REPO_ROOT / "dist" / "Nucleus Bench.app" / "Contents" / "Resources"
CDK_HOME = RESOURCES / "venv-cdk"
IMPORTS = "import timeit, cdk, numpy, pandas, matplotlib, seaborn, torch, cellpose, zarr"
SCRIPTS = [
    "20260506-cytosol-lifetime-1-preincubation/figures/kinetics.py",
    "20260609-cytosol-lifetime-4-mixtures/figures/yield-vs-control.py",
    "20261013-devstudio-liposomes-timeseries/figures/size-vs-expression.py",
    "20261013-devstudio-liposomes-timeseries/figures/gfp-quantile-ribbon.py",
]


def files_with_home_path() -> list[str]:
    """Every file in the app, zip members included, that names this machine's home folder."""
    home = str(Path.home()).encode()
    found = []
    for path in (RESOURCES.parent).rglob("*"):
        if path.is_symlink() or not path.is_file():
            continue
        if path.suffix == ".zip":
            with zipfile.ZipFile(path) as archive:
                found += [f"{path.name}:{n}" for n in archive.namelist() if home in archive.read(n)]
        elif home in path.read_bytes():
            found.append(str(path.relative_to(RESOURCES.parent)))
    return found


def main() -> None:
    python = CDK_HOME / "bin" / "python3.12"
    if not python.is_file():
        sys.exit(f"no bundled interpreter at {python}")
    failed = []
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        shutil.copytree(RESOURCES / "examples", root / "examples")
        shutil.copytree(RESOURCES / "plugins", root / "plugins")
        # The same environment app/server.py gives a script: nothing inherited
        # from the shell that runs this build.
        env = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(root),
            "PYTHONHOME": str(CDK_HOME),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        checks = [("package imports", ["-c", IMPORTS])]
        checks += [(name, [str(root / "examples" / name)]) for name in SCRIPTS]
        for name, args in checks:
            result = subprocess.run(
                [str(python), *args], cwd=root, env=env, capture_output=True, text=True, timeout=600
            )
            ok = result.returncode == 0
            print(f"{'ok  ' if ok else 'FAIL'} {name}")
            if not ok:
                print(result.stderr[-1500:])
                failed.append(name)
    leaks = files_with_home_path()
    print(f"{'ok  ' if not leaks else 'FAIL'} no home folder paths")
    if leaks:
        print("\n".join(leaks[:20]))
        failed.append("home folder paths")
    if failed:
        sys.exit(f"{len(failed)} check(s) failed")


if __name__ == "__main__":
    main()
