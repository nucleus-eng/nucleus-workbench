"""Removes this build machine's folder paths from the built app.

py2app and pip record where they ran: in `Info.plist`, in the bundled Python's
command scripts, in its build settings file, and inside compiled `.pyc` files.
Run this with the same Python that ran py2app, before `sign_app.py`.

Usage, from the repo root:
    python packaging/scrub_paths.py
"""

import marshal
import plistlib
import subprocess
import sys
import types
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_PATH = REPO_ROOT / "dist" / "Nucleus Bench.app"
HOME = str(Path.home())
# Longest first, so the repo path is replaced before the home path inside it.
PREFIXES = [str(REPO_ROOT / "build" / "cdk-bundle"), str(REPO_ROOT), HOME]


def _clean_text(text: str) -> str:
    for prefix in PREFIXES:
        text = text.replace(prefix, "/build")
    return text


def _clean_code(code: types.CodeType) -> types.CodeType:
    consts = tuple(
        _clean_code(c) if isinstance(c, types.CodeType) else _clean_text(c) if isinstance(c, str) else c
        for c in code.co_consts
    )
    return code.replace(co_filename=_clean_text(code.co_filename), co_consts=consts)


def _clean_pyc(data: bytes) -> bytes:
    if HOME.encode() not in data:
        return data
    return data[:16] + marshal.dumps(_clean_code(marshal.loads(data[16:])))


def main() -> None:
    if not APP_PATH.is_dir():
        sys.exit(f"{APP_PATH} does not exist. Build the app first.")
    contents = APP_PATH / "Contents"

    plist_path = contents / "Info.plist"
    plist = plistlib.loads(plist_path.read_bytes())
    info = plist.get("PythonInfoDict", {})
    if "PythonExecutable" in info:
        info["PythonExecutable"] = _clean_text(info["PythonExecutable"])
    plist_path.write_bytes(plistlib.dumps(plist))

    # Command-line wrappers whose first line points at the build folder. The app
    # only ever runs the interpreter itself.
    for script in (contents / "Resources" / "venv-cdk" / "bin").glob("*"):
        if not script.name.startswith("python"):
            script.unlink()

    # The Python library records the folder it was installed from as its own
    # name. Changing it breaks its signature, so sign that one file again.
    libpython = contents / "Resources" / "venv-cdk" / "lib" / "libpython3.12.dylib"
    if libpython.is_file():
        subprocess.run(["install_name_tool", "-id", f"@rpath/{libpython.name}", str(libpython)], check=True)
        subprocess.run(["codesign", "--force", "--sign", "-", str(libpython)], check=True)

    for path in contents.rglob("*"):
        if path.is_symlink() or not path.is_file():
            continue
        if path.name.startswith("_sysconfigdata") and path.suffix == ".py":
            path.write_text(_clean_text(path.read_text()))
        elif path.suffix == ".pyc":
            data = path.read_bytes()
            cleaned = _clean_pyc(data)
            if cleaned != data:
                path.write_bytes(cleaned)
        elif path.suffix == ".zip":
            with zipfile.ZipFile(path) as source:
                entries = [(item, source.read(item)) for item in source.infolist()]
            with zipfile.ZipFile(path, "w") as target:
                for item, data in entries:
                    target.writestr(item, _clean_pyc(data) if item.filename.endswith(".pyc") else data)
    print("Done.")


if __name__ == "__main__":
    main()
