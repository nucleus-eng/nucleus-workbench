"""Re-applies an ad-hoc code signature to `dist/Nucleus Bench.app`, covering the
CDK and Node bundles too.

`python packaging/setup.py py2app` already signs the app ad-hoc on its own, since
every executable needs a valid signature to run at all on Apple Silicon, a hard OS
requirement separate from Gatekeeper's separate trust policy. `bundle_cdk_into_app.py`
and `bundle_node_into_app.py` then add thousands of files after that signature
already exists, which breaks it: the signed manifest no longer matches the files on
disk.

A real test found what that break actually does. A quarantined copy with a broken
seal does not just show the usual Gatekeeper warning. `syspolicyd`'s own log named
the failure directly: `SecAssessmentCreate failure ... Error Domain=NSOSStatusErrorDomain
Code=-67054` (`errSecCSResourceAltered`), followed by "Prompt could not be shown" and
"Terminating process due to Gatekeeper rejection". The process gets killed outright,
with no recoverable dialog at all, so the documented quarantine workaround in
PORTABILITY-SCOPE.md would not have worked for a real peer. Re-signing after both
bundles are in place fixes this: a quarantined, re-signed copy was tested the same
way and showed the normal, recoverable block instead, "Nucleus Bench" can't be opened
because Apple cannot check it for malicious software, resolved by clearing the
quarantine attribute exactly as documented.

`codesign` also refuses to sign a bundle carrying a resource fork or Finder
information on the top-level `.app` directory itself, "resource fork, Finder
information, or similar detritus not allowed". In a synced folder those attributes
come back as soon as they are removed, so this script signs a clean copy outside it.

Usage, from the repo root, after both `bundle_cdk_into_app.py` and
`bundle_node_into_app.py` (or either one, or neither; this step is harmless either
way):
    python packaging/sign_app.py
"""

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_PATH = REPO_ROOT / "dist" / "Nucleus Bench.app"

def main() -> None:
    if not APP_PATH.is_dir():
        print(
            f'"{APP_PATH}" does not exist. Run `python packaging/setup.py py2app` '
            "first.",
            file=sys.stderr,
        )
        sys.exit(1)

    print(f"Signing {APP_PATH} ad-hoc...")
    # A synced folder (iCloud Documents) keeps putting Finder attributes back on
    # the bundle, which codesign refuses. So sign a copy in the temporary folder,
    # without those attributes, then move it back.
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / APP_PATH.name
        subprocess.run(["ditto", "--noextattr", "--norsrc", str(APP_PATH), str(copy)], check=True)
        subprocess.run(["codesign", "--force", "--deep", "--sign", "-", str(copy)], check=True)
        subprocess.run(["codesign", "-v", str(copy)], check=True)
        shutil.rmtree(APP_PATH)
        shutil.move(str(copy), str(APP_PATH))

    print("Done. Signature verified.")


if __name__ == "__main__":
    main()
