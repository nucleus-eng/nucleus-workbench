"""Chunks 2 and 3: the shared write-and-check function and container creation,
served over HTTP.

Chunk 2 is decisions 4 and 5 from PHASE2-SCOPE.md: one function writes
`build/platemap.csv` and updates `build/provenance.yaml`, then runs the real
`check-platemap.py` and parses its findings. The widget's direct-edit path
(this server) and the eventual chat/SDK path (chunk 4) both call this same
function, so the two cannot disagree on file format.

Chunk 3 is PHASE2-SCOPE.md's "implicit scope: container creation" item:
nothing earlier in the MVP creates a container, so this is where a new
experiment's UUID and skeleton get written, before any chat turn exists to
do it. New containers go under experiments/, left empty-plate until chunk 4
(chat) or a manual edit gives them wells; examples/ stays reserved for the
hand-built Phase 0 reference.

Chunk 4 adds the narrowed chat, per the 2026-10-17 re-scope: platemap authoring
stays outside the app, so chat reviews rather than generates. It explains
`check-platemap.py` findings and checks the platemap against
`build/composition.csv` and the DNA parts in `provenance.yaml`, grounded in
the real `build-platemap` skill, vendored at `vendor/nucleus-platemap-plugin/`
rather than re-derived. Chat keeps edit access, but only through the
`apply_platemap_edit` tool below, which calls `write_and_check`, the same
function the widget's direct-edit path calls. The assistant gets no Bash and
no generic Write or Edit tool: it cannot touch `build/platemap.csv` any other
way.

Run with:
    source .venv-app/bin/activate
    uvicorn app.server:app --reload --port 8765
(or launched for you by app/pywebview_main.py)

Chat needs a real `ANTHROPIC_API_KEY` in the environment this process runs
in. Decision 3 in PHASE2-SCOPE.md defers the shared internal-proxy credential
to the real rollout; a first build uses a plain local key.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import csv
import datetime
import hashlib
import hmac
import io
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import openpyxl
import yaml
from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    ResultMessage,
    TextBlock,
    ToolUseBlock,
    create_sdk_mcp_server,
    tool,
)
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

try:
    import resource  # POSIX only -- absent on Windows, not a target host here
except ImportError:
    resource = None  # type: ignore[assignment]

# Not covered by setting_sources, per the Agent SDK's own docs: auto memory
# reads ~/.claude/projects/<project>/memory/ regardless. Disabled the same
# way for the same isolation reason, before any session connects.
os.environ.setdefault("CLAUDE_CODE_DISABLE_AUTO_MEMORY", "1")


def _resources_root() -> Path:
    """Read-only assets: app/web, the vendored skill/plugin, and the bundled
    example container's seed content. In a packaged `.app` this is
    `Contents/Resources` (read-only, part of the signed bundle); in a dev
    checkout it is just the repo root, same as always.
    """
    if getattr(sys, "frozen", False):
        if hasattr(sys, "_MEIPASS"):
            return Path(sys._MEIPASS)
        return Path(sys.executable).resolve().parent.parent / "Resources"
    return Path(__file__).resolve().parents[1]


def _data_root() -> Path:
    """Read-write data: experiments/, examples/ (the running app writes into
    its MyST build, figures, and drafts, not just reads it), and the three
    top-level JSON files. A signed `.app` bundle must not be written to, so a
    packaged build gets a real per-user directory instead; a dev checkout
    keeps using the repo root, exactly as before this split.

    A third case, added for the Docker/Railway path in WEBHOST-SCOPE.md:
    `NUCLEUS_BENCH_DATA_DIR`, set to a mounted volume's path, so the image's
    own baked-in code and `examples/` stay read-only while experiments,
    credentials, and usage survive a redeploy. Checked before `sys.frozen`,
    since a container is never a frozen py2app build either way.
    """
    env_root = os.environ.get("NUCLEUS_BENCH_DATA_DIR")
    if env_root:
        root = Path(env_root)
        root.mkdir(parents=True, exist_ok=True)
        # Resolved, because _container_dir compares resolved paths against it,
        # and a macOS temporary folder is reached through a symlink.
        return root.resolve()
    if getattr(sys, "frozen", False):
        root = Path.home() / "Library" / "Application Support" / "Nucleus Bench"
        root.mkdir(parents=True, exist_ok=True)
        return root
    return Path(__file__).resolve().parents[1]


try:  # run as app.server (uvicorn from the repo root) ...
    from app.version import __version__ as APP_VERSION  # noqa: E402
except ImportError:  # ... or as server (the desktop launcher and the packaged app)
    from version import __version__ as APP_VERSION  # noqa: E402

RESOURCES_ROOT = _resources_root()
DATA_ROOT = _data_root()


def _ensure_data_root_seeded() -> None:
    """One-time copy of the bundled example container into the writable data
    root, the first time a packaged build runs. Dev mode is always a no-op:
    RESOURCES_ROOT and DATA_ROOT are the same directory there, so the
    "copy" would just be examples/ onto itself.
    """
    if RESOURCES_ROOT == DATA_ROOT:
        return
    # A container's myst.yml names plugins as ../../plugins/..., which has to
    # resolve from inside the data root, not only from the bundled code.
    plugins_link = DATA_ROOT / "plugins"
    if not plugins_link.exists() and (RESOURCES_ROOT / "plugins").is_dir():
        plugins_link.symlink_to(RESOURCES_ROOT / "plugins", target_is_directory=True)
    # The demo project and its sequence files, once, on a fresh data root.
    if not (DATA_ROOT / "projects.json").exists() and (RESOURCES_ROOT / "projects.json").is_file():
        shutil.copy2(RESOURCES_ROOT / "projects.json", DATA_ROOT / "projects.json")
    bundled_files = RESOURCES_ROOT / "project-files"
    if bundled_files.is_dir() and not (DATA_ROOT / "project-files").exists():
        shutil.copytree(bundled_files, DATA_ROOT / "project-files")
    seeded_examples = DATA_ROOT / "examples"
    # A source checkout keeps the clean set apart from the working copies in
    # examples/. A packaged app carries only the clean set, as examples/.
    bundled_examples = RESOURCES_ROOT / "starter-examples"
    if not bundled_examples.is_dir():
        bundled_examples = RESOURCES_ROOT / "examples"
    if not bundled_examples.is_dir():
        return
    seeded_examples.mkdir(parents=True, exist_ok=True)
    # Per example, not all-or-nothing: a volume or app-support folder that
    # was seeded by an older build still gets any example added since. An
    # example already present is never touched, so a scientist's own edits
    # to it survive an upgrade.
    for bundled in sorted(bundled_examples.iterdir()):
        target = seeded_examples / bundled.name
        if bundled.is_dir() and not target.exists():
            shutil.copytree(bundled, target)


_ensure_data_root_seeded()

DEFAULT_CONTAINER = "examples/20260506-cytosol-lifetime-1-preincubation"
if not (DATA_ROOT / DEFAULT_CONTAINER).is_dir() and (DATA_ROOT / "examples/20260925-dna-titration").is_dir():
    DEFAULT_CONTAINER = "examples/20260925-dna-titration"  # an older data folder
EXPERIMENTS_ROOT = DATA_ROOT / "experiments"
EXAMPLES_ROOT = DATA_ROOT / "examples"
CHECKER_SCRIPT = RESOURCES_ROOT / "tools/nucleus-skills/build-platemap/check-platemap.py"
PLUGIN_PATH = RESOURCES_ROOT / "vendor" / "nucleus-platemap-plugin"
REQUIRED_COLUMNS = ["Date", "Experiment", "Well", "Name", "Type"]
SHARED_COLUMNS = [*REQUIRED_COLUMNS, "Rxn Volume (uL)"]

# Phase 4, chunk 3: push over the GitHub REST API directly, no local git
# install needed, the same reasoning MANIFEST_V0.md already used to decline
# bundling git for provenance hashing. GITHUB_API_BASE is only ever
# overridden in tests, to point at a local stand-in server instead of a real
# GitHub, since this environment has no real repo or token to push to.
#
# The token/repo pair itself follows the same "plain local credential, with a
# real in-app settings affordance" pattern as the Anthropic key above, added
# once the MVP needed verifying against a real private repo rather than only
# the stand-in test server: get_github_credentials() below checks
# credentials.json first, falling back to GITHUB_TOKEN/GITHUB_REPO in the
# launching shell's environment, so an existing env-var-based setup still
# works unchanged.
GITHUB_API_BASE = os.environ.get("GITHUB_API_BASE", "https://api.github.com")

# The "plain local key" half of PHASE2-SCOPE.md decision 3: a first,
# single-user build skips the shared internal proxy and uses a plain
# Anthropic API key instead, the same way GITHUB_TOKEN works above. Unlike
# GITHUB_TOKEN, this key gets a real in-app settings affordance rather than
# only an environment variable, since the credential pain this solves
# (a missing or stale key with no way to fix it short of quitting the app) is
# the thing it was built for. Stored at the repo root like projects.json,
# gitignored, never committed. A stored key always wins, so saving a new one
# here overrides a stale `ANTHROPIC_API_KEY` or expired `claude` CLI OAuth
# session in the launching shell; with nothing stored, that ambient
# environment variable still works, so an existing dev setup is not broken.
CREDENTIALS_PATH = DATA_ROOT / "credentials.json"
ANTHROPIC_API_VERSION = "2023-06-01"


def _read_credentials() -> dict[str, Any]:
    if not CREDENTIALS_PATH.is_file():
        return {}
    return json.loads(CREDENTIALS_PATH.read_text(encoding="utf-8"))


def _write_credentials(data: dict[str, Any]) -> None:
    CREDENTIALS_PATH.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def get_anthropic_api_key() -> str | None:
    return _read_credentials().get("anthropic_api_key") or os.environ.get("ANTHROPIC_API_KEY") or None


def _mask_key(key: str) -> str:
    if len(key) <= 10:
        return "*" * len(key)
    return f"{key[:6]}…{key[-4:]}"


def get_credential_status() -> dict[str, Any]:
    stored = _read_credentials().get("anthropic_api_key")
    if stored:
        return {"configured": True, "source": "stored", "masked": _mask_key(stored)}
    env_key = os.environ.get("ANTHROPIC_API_KEY")
    if env_key:
        return {"configured": True, "source": "environment", "masked": _mask_key(env_key)}
    return {"configured": False, "source": None, "masked": None}


def _validate_anthropic_key(key: str) -> tuple[bool, str | None]:
    """A cheap, free check: GET /v1/models needs no completion tokens, so a
    pasted-in typo surfaces immediately at save time, not on the first real
    chat turn.
    """
    request = urllib.request.Request("https://api.anthropic.com/v1/models")
    request.add_header("x-api-key", key)
    request.add_header("anthropic-version", ANTHROPIC_API_VERSION)
    try:
        with urllib.request.urlopen(request, timeout=15):
            return True, None
    except urllib.error.HTTPError as err:
        if err.code == 401:
            return False, "Anthropic rejected this key (401 Unauthorized). Check it was copied in full."
        return False, f"Anthropic returned an unexpected error ({err.code})."
    except urllib.error.URLError as err:
        return False, f"Could not reach the Anthropic API to check this key: {err.reason}"


def _require_anthropic_key() -> str:
    key = get_anthropic_api_key()
    if not key:
        raise HTTPException(
            400,
            "No Anthropic API key configured. Open Settings, in the global toolbar, to add one.",
        )
    return key


# WEBHOST-SCOPE.md central question 4: a soft spend cap on the one shared
# Anthropic key, since nothing anywhere limited spend before this. Real
# field, not guessed: `ResultMessage.total_cost_usd`, confirmed directly
# against the installed `claude_agent_sdk`'s own types.py. Each of the three
# chat websocket handlers adds its own ResultMessage's cost here, then
# refuses the next turn once the running total crosses the configured cap --
# never mid-turn, and never Analyze's plain "Run" button, which has no model
# call behind it to meter. Scoped to this deployment's whole lifetime, not a
# daily reset, matching the short, one-off test window this was built for.
USAGE_PATH = DATA_ROOT / "usage.json"
DEFAULT_SPEND_CAP_USD = 20.0


def _read_usage() -> dict[str, Any]:
    if not USAGE_PATH.is_file():
        return {"total_cost_usd": 0.0}
    return json.loads(USAGE_PATH.read_text(encoding="utf-8"))


def _record_chat_cost(cost: float | None) -> None:
    if not cost:
        return
    usage = _read_usage()
    usage["total_cost_usd"] = usage.get("total_cost_usd", 0.0) + cost
    USAGE_PATH.write_text(json.dumps(usage, indent=2) + "\n", encoding="utf-8")


def get_spend_cap() -> float:
    stored = _read_credentials().get("spend_cap_usd")
    return float(stored) if stored is not None else DEFAULT_SPEND_CAP_USD


def get_spend_status() -> dict[str, Any]:
    spent = _read_usage().get("total_cost_usd", 0.0)
    cap = get_spend_cap()
    return {"spent_usd": round(spent, 4), "cap_usd": cap, "exceeded": spent >= cap}


def set_spend_cap(cap_usd: float) -> dict[str, Any]:
    if cap_usd <= 0:
        raise HTTPException(400, "The cap must be a positive number.")
    creds = _read_credentials()
    creds["spend_cap_usd"] = cap_usd
    _write_credentials(creds)
    return get_spend_status()


def get_github_credentials() -> tuple[str | None, str | None]:
    creds = _read_credentials()
    token = creds.get("github_token") or os.environ.get("GITHUB_TOKEN") or None
    repo = creds.get("github_repo") or os.environ.get("GITHUB_REPO") or None
    return token, repo


def get_github_credential_status() -> dict[str, Any]:
    creds = _read_credentials()
    stored_token = creds.get("github_token")
    stored_repo = creds.get("github_repo")
    if stored_token and stored_repo:
        return {"configured": True, "source": "stored", "masked": _mask_key(stored_token), "repo": stored_repo}
    env_token = os.environ.get("GITHUB_TOKEN")
    env_repo = os.environ.get("GITHUB_REPO")
    if env_token and env_repo:
        return {"configured": True, "source": "environment", "masked": _mask_key(env_token), "repo": env_repo}
    return {"configured": False, "source": None, "masked": None, "repo": None}


def _validate_github_credentials(token: str, repo: str) -> tuple[bool, str | None]:
    """A cheap, free check: GET on the repo itself needs no write call, so a
    pasted-in typo or an under-scoped token surfaces at save time, not on the
    first real push. Also confirms the token can actually push, not just
    read, since a read-only token would otherwise pass this check and only
    fail later, mid-push.
    """
    if repo.count("/") != 1:
        return False, "Repo must be in 'owner/repo' form."
    owner, name = repo.split("/", 1)
    if not owner or not name:
        return False, "Repo must be in 'owner/repo' form."
    try:
        status, body = _github_request("GET", f"/repos/{owner}/{name}", token)
    except urllib.error.URLError as err:
        return False, f"Could not reach GitHub to check this repo: {err.reason}"
    if status == 401:
        return False, "GitHub rejected this token (401 Unauthorized). Check it was copied in full."
    if status == 404:
        return False, f"GitHub repo '{repo}' was not found, or this token cannot see it."
    if status != 200:
        return False, f"GitHub returned an unexpected error ({status})."
    permissions = (body or {}).get("permissions") or {}
    if not permissions.get("push"):
        return False, f"This token can see '{repo}' but cannot push to it. Use a token with write access."
    return True, None


def _require_github_credentials() -> tuple[str, str]:
    token, repo = get_github_credentials()
    if not token:
        raise HTTPException(400, "No GitHub token configured. Open Settings, in the global toolbar, to add one.")
    if not repo:
        raise HTTPException(400, "No GitHub repo configured (expected 'owner/repo'). Open Settings to add one.")
    return token, repo


# WEBHOST-SCOPE.md central questions 2 and 3: a small access gate for a
# web-hosted deployment reached by a few trusted testers over a link, not
# real per-person accounts. Set only when NUCLEUS_BENCH_PASSPHRASE is
# configured; unset (the desktop app, a plain local dev checkout), this
# whole gate is a no-op, so nothing changes for an existing setup. A tester
# enters the one shared passphrase plus a free-text name, checked against
# nothing but used as the real key for their own chat session (see
# _get_chat_session and friends below) and attached to their feedback.
LOGIN_PASSPHRASE = os.environ.get("NUCLEUS_BENCH_PASSPHRASE")
LOGIN_COOKIE_NAME = "nb_session"
SESSION_SECRET_PATH = DATA_ROOT / "session_secret.txt"


def _get_session_secret() -> bytes:
    if SESSION_SECRET_PATH.is_file():
        return SESSION_SECRET_PATH.read_text(encoding="utf-8").strip().encode("utf-8")
    secret = secrets.token_hex(32)
    SESSION_SECRET_PATH.write_text(secret, encoding="utf-8")
    return secret.encode("utf-8")


_SESSION_SECRET = _get_session_secret()


def _sign_visitor_name(name: str) -> str:
    encoded = base64.urlsafe_b64encode(name.encode("utf-8")).decode("ascii")
    signature = hmac.new(_SESSION_SECRET, encoded.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{encoded}.{signature}"


def _verify_session_cookie(value: str | None) -> str | None:
    """Returns the visitor's own free-text name when `value` is a cookie
    this process itself signed, else None. The name is a label, not a
    credential -- nothing here checks it against a roster, per the
    "per-person identity is not worth building" call in WEBHOST-SCOPE.md.
    """
    if not value or "." not in value:
        return None
    encoded, _, signature = value.rpartition(".")
    expected = hmac.new(_SESSION_SECRET, encoded.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature, expected):
        return None
    try:
        return base64.urlsafe_b64decode(encoded.encode("ascii")).decode("utf-8")
    except (ValueError, binascii.Error):
        return None


def _cookie_header_value(scope_headers: list[tuple[bytes, bytes]]) -> str | None:
    for key, value in scope_headers:
        if key == b"cookie":
            return value.decode("latin-1")
    return None


def _visitor_from_cookie_header(cookie_header: str | None) -> str | None:
    if not cookie_header:
        return None
    jar: SimpleCookie = SimpleCookie()
    jar.load(cookie_header)
    morsel = jar.get(LOGIN_COOKIE_NAME)
    return _verify_session_cookie(morsel.value if morsel else None)


def _visitor_from_request(request: Request) -> str | None:
    return _verify_session_cookie(request.cookies.get(LOGIN_COOKIE_NAME))


class _LoginGateMiddleware:
    """Plain ASGI middleware, not `BaseHTTPMiddleware`, since a websocket
    connection needs the same gate and Starlette's HTTP-only middleware base
    never sees one. A no-op whenever LOGIN_PASSPHRASE is unset.
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if not LOGIN_PASSPHRASE or scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        if path == "/login":
            await self.app(scope, receive, send)
            return
        cookie_header = _cookie_header_value(scope.get("headers") or [])
        if _visitor_from_cookie_header(cookie_header) is not None:
            await self.app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 4401})
            return
        if path.startswith("/api") or path.startswith("/ws"):
            response: Any = JSONResponse({"detail": "Not logged in. Open /login first."}, status_code=401)
        else:
            response = RedirectResponse("/login")
        await response(scope, receive, send)


LOGIN_PAGE_HTML = """<!doctype html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Nucleus Bench</title>
<style>
  body { margin: 0; min-height: 100vh; display: flex; align-items: center; justify-content: center;
    font-family: system-ui, -apple-system, "Segoe UI", sans-serif; background: #0a0a09; color: #e7e7e5; }
  form { width: 280px; display: flex; flex-direction: column; gap: 10px; }
  h1 { font-size: 16px; margin: 0 0 4px; }
  input { padding: 8px 10px; border-radius: 6px; border: 1px solid #333; background: #161615;
    color: inherit; font: inherit; }
  button { padding: 8px 10px; border-radius: 6px; border: none; background: #2563eb; color: #fff;
    font: inherit; cursor: pointer; }
  button:disabled { opacity: 0.6; cursor: default; }
  #error { color: #f87171; font-size: 12.5px; min-height: 1em; }
</style>
</head>
<body>
<form id="login-form">
  <h1>Nucleus Bench</h1>
  <input id="passphrase" type="password" placeholder="Passphrase" autocomplete="off" required>
  <input id="name" type="text" placeholder="Your name" autocomplete="off" required>
  <button type="submit">Open</button>
  <div id="error"></div>
</form>
<script>
  const form = document.getElementById("login-form");
  const errorEl = document.getElementById("error");
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    errorEl.textContent = "";
    const button = form.querySelector("button");
    button.disabled = true;
    try {
      const res = await fetch("/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          passphrase: document.getElementById("passphrase").value,
          name: document.getElementById("name").value,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || `${res.status} ${res.statusText}`);
      location.href = "/app/web/index.html";
    } catch (err) {
      errorEl.textContent = err.message;
      button.disabled = false;
    }
  });
</script>
</body>
</html>"""


class LoginRequest(BaseModel):
    passphrase: str
    name: str


# A corner "Feedback" button, scoped deliberately small for its first pass:
# a free-text note plus an optional thumbs up/down, stored locally only.
# ANALYZE-FEEDBACK-SCOPE.md's own feedback half is superseded by this
# simpler, screen-agnostic shape -- the user asked for a general note-taking
# button, not one tied to a single CDK draft's own iteration history. Stored
# at the repo root like projects.json, gitignored like credentials.json,
# since this is personal notes-to-self, not something meant to ship. The
# user's own stated path for this to grow later (a GitHub issue, or a
# channel back to developers once this app has more than one user) is
# explicitly future work, not built here.
FEEDBACK_PATH = DATA_ROOT / "feedback.json"


def _read_feedback() -> list[dict[str, Any]]:
    if not FEEDBACK_PATH.is_file():
        return []
    return json.loads(FEEDBACK_PATH.read_text(encoding="utf-8"))


def _write_feedback(entries: list[dict[str, Any]]) -> None:
    FEEDBACK_PATH.write_text(json.dumps(entries, indent=2) + "\n", encoding="utf-8")


# WEBHOST-SCOPE.md central question 5: a hosted tester's feedback.json lives
# on a machine the user is not sitting at, so a webhook is the real
# destination; the local file stays a backup, not a replacement. Reuses the
# same plain urllib.request pattern push_pack() already uses for GitHub's
# REST API, no new dependency.
SLACK_FEEDBACK_WEBHOOK_URL = os.environ.get("SLACK_FEEDBACK_WEBHOOK_URL")


def _post_slack_webhook(text: str) -> None:
    if not SLACK_FEEDBACK_WEBHOOK_URL:
        return
    request = urllib.request.Request(
        SLACK_FEEDBACK_WEBHOOK_URL,
        data=json.dumps({"text": text}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=10):
            pass
    except urllib.error.URLError:
        # Best-effort only: feedback.json already has the entry regardless,
        # so a dead or misconfigured webhook never loses a submission.
        pass


def add_feedback(
    text: str,
    sentiment: str | None,
    screen: str | None,
    container: str | None,
    visitor: str | None = None,
) -> dict[str, Any]:
    text = text.strip()
    if not text:
        raise HTTPException(400, "Enter a message first.")
    entry = {
        "id": str(uuid.uuid4()),
        "text": text,
        "sentiment": sentiment if sentiment in ("positive", "negative") else None,
        "screen": screen,
        "container": container,
        "visitor": visitor,
        "created_at": datetime.datetime.now().isoformat(timespec="seconds"),
    }
    entries = _read_feedback()
    entries.append(entry)
    _write_feedback(entries)
    mood = {"positive": " [+]", "negative": " [-]"}.get(entry["sentiment"], "")
    who = f" from {visitor}" if visitor else ""
    where = f" on {screen}" if screen else ""
    _post_slack_webhook(f"Nucleus Bench feedback{mood}{where}{who}: {text}")
    return entry


def list_feedback() -> list[dict[str, Any]]:
    return _read_feedback()


WELL_RE = re.compile(r"^([A-Pa-p])0?(\d{1,2})$")
# Matches a well-shaped token in a checker message, e.g. "A1" or "P24", so a
# finding can be attributed to every well it mentions. This is a pattern
# match over free text, not a stable contract check-platemap.py promises to
# keep, see PHASE2-SCOPE.md's "Surfacing checker findings" section.
WELL_TOKEN_RE = re.compile(r"\b([A-P])(\d{1,2})\b")


def _container_dir(container: str) -> Path:
    # Resolve, then check containment, so a request cannot read or write
    # outside the data root via a path like "../../etc".
    candidate = (DATA_ROOT / container).resolve()
    if DATA_ROOT not in candidate.parents and candidate != DATA_ROOT:
        raise HTTPException(400, f"container path escapes the data root: {container}")
    if not candidate.is_dir():
        raise HTTPException(404, f"no such container: {container}")
    return candidate


def _read_manifest(container_dir: Path) -> dict[str, Any] | None:
    path = container_dir / "manifest.json"
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _update_manifest(
    container_dir: Path,
    status: dict[str, bool] | None = None,
    add_files: dict[str, list[str]] | None = None,
) -> None:
    """Flip a `status` boolean, or add a path to a `files` list, on the one
    container that has a manifest.json. A container without one (none exist
    yet, but the field is optional per MANIFEST_V0.md) is left alone, since
    there is nothing to update. `examples/20260925-dna-titration` is hand-built
    and never passes through this function, so its own status fields stay
    exactly as recorded by hand.
    """
    path = container_dir / "manifest.json"
    if not path.is_file():
        return
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if status:
        manifest.setdefault("status", {}).update(status)
    for files_key, new_paths in (add_files or {}).items():
        existing = manifest.setdefault("files", {}).setdefault(files_key, [])
        for new_path in new_paths:
            if new_path not in existing:
                existing.append(new_path)
    path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


def _read_platemap(container_dir: Path) -> tuple[list[str], list[dict[str, str]]]:
    path = container_dir / "build" / "platemap.csv"
    if not path.is_file():
        # A freshly created container (chunk 3) has no platemap yet -- an
        # empty plate with the required headers, not a missing-file error.
        # Placing a well there for the first time is the assistant's job
        # once chunk 4 exists; this just needs to not crash before that.
        return list(REQUIRED_COLUMNS), []
    with path.open(newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        rows = list(reader)
        header = reader.fieldnames or []
    return header, rows


def _write_platemap(container_dir: Path, header: list[str], rows: list[dict[str, str]]) -> None:
    path = container_dir / "build" / "platemap.csv"
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=header)
        writer.writeheader()
        writer.writerows(rows)


def _workbook_path(container_dir: Path) -> Path:
    return container_dir / "build" / "workbook.json"


def _read_workbook_file(container_dir: Path) -> dict[str, Any]:
    path = _workbook_path(container_dir)
    if not path.is_file():
        # No workbook uploaded yet for this container -- an empty sheet
        # list, not a missing-file error, same as _read_platemap above.
        return {"sheets": []}
    return json.loads(path.read_text(encoding="utf-8"))


def _write_workbook_file(container_dir: Path, data: dict[str, Any]) -> None:
    _workbook_path(container_dir).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _workbook_cell_value(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        return value.isoformat()
    return str(value)


def _workbook_from_xlsx(content: bytes) -> dict[str, Any]:
    try:
        wb = openpyxl.load_workbook(io.BytesIO(content), data_only=True)
    except Exception as err:
        raise HTTPException(400, f"could not parse the uploaded workbook: {err}")
    sheets = []
    for name in wb.sheetnames:
        rows = [[_workbook_cell_value(v) for v in row] for row in wb[name].iter_rows(values_only=True)]
        sheets.append({"name": name, "rows": rows})
    return {"sheets": sheets}


def _parse_well(well: str) -> tuple[str, int] | None:
    m = WELL_RE.match((well or "").strip())
    if not m:
        return None
    col = int(m.group(2))
    if not (1 <= col <= 24):
        return None
    return m.group(1).upper(), col


def _composition_columns(header: list[str]) -> list[str]:
    return [c for c in header if c not in SHARED_COLUMNS][:3]


def _wells_projection(rows: list[dict[str, str]], composition_columns: list[str]) -> list[dict[str, Any]]:
    wells = []
    for row in rows:
        pos = _parse_well(row.get("Well", ""))
        if not pos:
            continue
        r, c = pos
        wells.append({
            "row": r,
            "col": c,
            "type": (row.get("Type") or "").strip(),
            "name": row.get("Name") or "",
            "fields": [{"label": col, "value": row.get(col, "")} for col in composition_columns],
        })
    return wells


def _update_provenance(container_dir: Path, edited_columns: set[str]) -> None:
    path = container_dir / "build" / "provenance.yaml"
    if not path.is_file() or not edited_columns:
        return
    doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    columns = doc.setdefault("columns", {})
    for column in edited_columns:
        # A direct widget edit is unambiguous: a human typed it, so it is
        # `source`, with no judgment call needed. This drops any prior note,
        # since that note explained a value this edit has now replaced.
        columns[column] = {"state": "source"}
    path.write_text(yaml.safe_dump(doc, sort_keys=False, allow_unicode=True), encoding="utf-8")


def _find_executable(name: str) -> str | None:
    """`shutil.which` against this process's own PATH, then the two common
    Homebrew prefixes. A packaged `.app` launched from Finder inherits a
    minimal PATH (no Homebrew, no activated venv), so a plain `shutil.which`
    can miss a real, working install.
    """
    found = shutil.which(name)
    if found:
        return found
    for extra_dir in ("/opt/homebrew/bin", "/usr/local/bin"):
        candidate = Path(extra_dir) / name
        if candidate.is_file():
            return str(candidate)
    return None


def _checker_python() -> str | None:
    # Not frozen: pin to this process's own interpreter (the active venv),
    # strictly more reliable than trusting whatever "python3" PATH resolves
    # to. Frozen: sys.executable is this app's own bundled binary, not a
    # usable "run an arbitrary .py script" interpreter, so a real system
    # python3 has to be found instead -- the checker is stdlib-only, so any
    # python3 works.
    if not getattr(sys, "frozen", False):
        return sys.executable
    return _find_executable("python3")


def _run_checker(container_dir: Path) -> str:
    platemap = container_dir / "build" / "platemap.csv"
    provenance = container_dir / "build" / "provenance.yaml"
    python3 = _checker_python()
    if python3 is None:
        raise HTTPException(
            500,
            "no python3 interpreter found to run the platemap checker. Install Python 3 "
            "(python.org or Homebrew) and make sure `python3` is on PATH.",
        )
    cmd = [python3, str(CHECKER_SCRIPT), str(platemap), "--plate", "384", "--instrument", "platereader"]
    if provenance.is_file():
        cmd += ["--provenance", str(provenance)]
    # The checker's own source/recipe pins resolve against the invocation
    # directory, per MANIFEST_V0.md's path-resolution decision, so cwd is
    # set to the container root explicitly rather than left to whatever
    # directory this process happened to start in.
    result = subprocess.run(cmd, cwd=container_dir, capture_output=True, text=True, timeout=60)
    return result.stdout


FINDING_RE = re.compile(r"^\s*\[(blocking|warn|info)\s*\]\s+(.*)$")


def _parse_findings(checker_output: str) -> tuple[list[dict[str, Any]], dict[str, int]]:
    findings = []
    for line in checker_output.splitlines():
        m = FINDING_RE.match(line)
        if not m:
            continue
        level, message = m.group(1), m.group(2)
        wells = sorted({f"{r}{c}" for r, c in WELL_TOKEN_RE.findall(message)})
        findings.append({"level": level, "message": message, "wells": wells})
    summary = {
        "blocking": sum(1 for f in findings if f["level"] == "blocking"),
        "warn": sum(1 for f in findings if f["level"] == "warn"),
        "info": sum(1 for f in findings if f["level"] == "info"),
    }
    return findings, summary


def _write_platemap_and_check(
    container_dir: Path, header: list[str], rows: list[dict[str, str]], source_columns: set[str]
) -> dict[str, Any]:
    """The shared tail: write the file, mark the given columns `source` in
    provenance, run the real checker, and keep `manifest.json.status` honest.
    Both a direct edit and a platemap upload call this, so the two can never
    disagree about what counts as a successful write.
    """
    _write_platemap(container_dir, header, rows)
    _update_provenance(container_dir, source_columns)
    checker_output = _run_checker(container_dir)
    findings, summary = _parse_findings(checker_output)

    any_filled = any(v.strip() for row in rows for k, v in row.items() if k != "Well")
    _update_manifest(container_dir, status={"platemap_recorded": any_filled})

    composition_columns = _composition_columns(header)
    return {
        "header": header,
        "rows": rows,
        "wells": _wells_projection(rows, composition_columns),
        "findings": findings,
        "summary": summary,
        "checker_raw": checker_output,
    }


def write_and_check(container: str, well_ids: list[str], edits: dict[str, str]) -> dict[str, Any]:
    """The shared function. Chunk 4's assistant tool use calls this too."""
    container_dir = _container_dir(container)
    header, rows = _read_platemap(container_dir)

    targets = {w.strip().upper() for w in well_ids}
    edited_columns = {c for c in edits if c in header}
    for row in rows:
        if row.get("Well", "").strip().upper() in targets:
            for column, value in edits.items():
                if column in header:
                    row[column] = value

    return _write_platemap_and_check(container_dir, header, rows, edited_columns)


def upload_platemap(container: str, csv_content: str) -> dict[str, Any]:
    """Reverses part of the 2026-10-17 decision that dropped file upload, after
    discussion: a scientist can now bring in a platemap built elsewhere
    through a file picker. This is a transport step for a file already
    authored outside the app, same as placing it on disk directly, so it does
    not touch the separate 'chat reviews, it does not generate' decision.
    """
    container_dir = _container_dir(container)
    (container_dir / "build").mkdir(exist_ok=True)
    try:
        reader = csv.DictReader(io.StringIO(csv_content))
        header = reader.fieldnames or []
        # Sanitized against the header, not trusted as-is: an uploaded file
        # can have ragged rows (a trailing comma, a short row) in a way the
        # app's own previously-written files never do.
        rows = [{col: (row.get(col) or "") for col in header} for row in reader]
    except csv.Error as err:
        raise HTTPException(400, f"could not parse the uploaded CSV: {err}")
    if not header:
        raise HTTPException(400, "the uploaded file has no header row")

    return _write_platemap_and_check(container_dir, header, rows, set(header) - {"Well"})


def read_platemap(container: str) -> dict[str, Any]:
    container_dir = _container_dir(container)
    header, rows = _read_platemap(container_dir)
    composition_columns = _composition_columns(header)
    experiment = rows[0].get("Experiment", "") if rows else ""
    return {
        "experiment": experiment,
        "header": header,
        "rows": rows,
        "wells": _wells_projection(rows, composition_columns),
    }


def upload_workbook(container: str, content_base64: str) -> dict[str, Any]:
    """A scientist's real build file, as-is: every sheet of a multi-tab
    .xlsx, stored and shown for review and light edits, not fed into
    check-platemap.py (which only reads CSV/TSV) or authored from scratch.
    """
    container_dir = _container_dir(container)
    (container_dir / "build").mkdir(exist_ok=True)
    try:
        content = base64.b64decode(content_base64)
    except (ValueError, binascii.Error) as err:
        raise HTTPException(400, f"could not decode the uploaded workbook: {err}")
    data = _workbook_from_xlsx(content)
    _write_workbook_file(container_dir, data)
    return data


def read_workbook(container: str) -> dict[str, Any]:
    return _read_workbook_file(_container_dir(container))


def edit_workbook_cell(container: str, sheet: int, row: int, col: int, value: str) -> dict[str, Any]:
    container_dir = _container_dir(container)
    data = _read_workbook_file(container_dir)
    sheets = data.get("sheets", [])
    if not (0 <= sheet < len(sheets)):
        raise HTTPException(400, f"no such sheet index: {sheet}")
    rows = sheets[sheet]["rows"]
    while len(rows) <= row:
        rows.append([])
    target_row = rows[row]
    while len(target_row) <= col:
        target_row.append(None)
    target_row[col] = value
    _write_workbook_file(container_dir, data)
    return sheets[sheet]


def _slugify(title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.strip().lower()).strip("-")
    return slug or "experiment"


# The bare name "article-theme" resolves to the newest theme, which mystmd 1.10
# rejects ("does not support this version of the MyST theme"). This is the
# release mystmd itself names as the newest it supports.
MYST_THEME_TEMPLATE = (
    "https://github.com/jupyter-book/myst-theme/releases/download/"
    "myst-to-react%401.4.1/article-theme.zip"
)


def _myst_yml(experiment_id: str, title: str, build_date: str) -> str:
    # Modeled directly on examples/20260925-dna-titration/myst.yml, the one
    # real container this project has, rather than guessed from the spec
    # alone. The plugin path is relative to this file's own folder, which is
    # the same depth under the repo root for every container.
    escaped_title = title.replace("'", "''")
    return (
        "version: 1\n"
        "project:\n"
        f"  id: {experiment_id}\n"
        f"  title: '{escaped_title}'\n"
        f"  date: '{build_date}'\n"
        "  toc:\n"
        "    - file: experiment.md\n"
        "  plugins:\n"
        "    - ../../plugins/platemap/platemap.mjs\n"
        "site:\n"
        f"  template: {MYST_THEME_TEMPLATE}\n"
    )


def _experiment_status_label(container_dir: Path, manifest: dict[str, Any]) -> str:
    """One word for the catalog's STATUS column, in the wireframe's own
    Planned -> Built -> Measured -> Packed progression. Derived only from
    fields the manifest already tracks, nothing new to maintain.
    """
    packs_dir = container_dir / "_packs"
    if packs_dir.is_dir() and any(packs_dir.iterdir()):
        return "Packed"
    status = manifest.get("status", {})
    if status.get("figures_generated") or status.get("measurements_linked"):
        return "Measured"
    if status.get("platemap_recorded"):
        return "Built"
    return "Planned"


def list_experiments() -> list[dict[str, Any]]:
    """Backs both the toolbar's experiment picker and the Experiments catalog
    screen (added 2026-10-19, reversing this file's earlier 'out of scope for
    this MVP' note on that screen -- a deliberate, confirmed scope change, not
    a silent one). The findability readout (sharing tiers) stays cut per
    PHASE4-SCOPE.md's 2026-10-18 decision, so this still reports nothing about
    sharing.
    """
    found = []
    for root in (EXAMPLES_ROOT, EXPERIMENTS_ROOT):
        if not root.is_dir():
            continue
        for child in sorted(root.iterdir()):
            if not child.is_dir():
                continue
            manifest = _read_manifest(child)
            if manifest is None:
                continue
            _, rows = _read_platemap(child)
            files = manifest.get("files", {})
            found.append({
                "container": f"{root.name}/{child.name}",
                "id": manifest.get("id"),
                "title": manifest.get("title"),
                "version": manifest.get("version"),
                "build_date": manifest.get("build_date"),
                "status_label": _experiment_status_label(child, manifest),
                "wells_used": len(rows),
                "measurements_count": len(files.get("measurements", [])),
                # One figure is a .py, an image and a .json, so count distinct names.
                "figures_count": len({Path(f).stem for f in files.get("figures", [])}),
                "projects": manifest.get("projects", []),
                "readout": _experiment_readout(child, manifest),
            })
    return found


# Projects (added 2026-10-19, from the "1b" wireframe the user supplied):
# grouping experiments into a project is explicitly "a tag on the
# experiment, not a copy" per that wireframe's own caption, which matches
# this project's existing decision log ("projects and series are links and
# queries, not bigger files"). A project is a small, repo-wide registry
# (name + an auto-assigned color), kept separate from any one experiment's
# manifest.json; membership itself lives as a plain list of project names on
# each experiment's own manifest, so a project is deleted just by removing
# it from the registry, never by touching the experiments that reference it.
PROJECTS_PATH = DATA_ROOT / "projects.json"
PROJECT_COLOR_PALETTE = [
    "#2563eb", "#b45309", "#16a34a", "#9333ea", "#dc2626", "#0d9488", "#be185d", "#64748b",
]


def _read_projects() -> list[dict[str, Any]]:
    if not PROJECTS_PATH.is_file():
        return []
    return json.loads(PROJECTS_PATH.read_text(encoding="utf-8"))


def _write_projects(projects: list[dict[str, Any]]) -> None:
    PROJECTS_PATH.write_text(json.dumps(projects, indent=2) + "\n", encoding="utf-8")


def list_projects() -> list[dict[str, Any]]:
    return _read_projects()


def create_project(name: str) -> dict[str, Any]:
    name = name.strip()
    if not name:
        raise HTTPException(400, "a project needs a name")
    projects = _read_projects()
    for project in projects:
        if project["name"] == name:
            return project
    color = PROJECT_COLOR_PALETTE[len(projects) % len(PROJECT_COLOR_PALETTE)]
    project = {"name": name, "color": color, "goal": "", "conclusions": []}
    projects.append(project)
    _write_projects(projects)
    return project


def _find_project(projects: list[dict[str, Any]], name: str) -> dict[str, Any]:
    for project in projects:
        if project["name"] == name:
            return project
    raise HTTPException(404, f"no such project: {name}")


def get_project(name: str) -> dict[str, Any]:
    """The project-home page (wireframe '1c', added 2026-10-19): a project's
    own notes live here, structured as ID-linked claims rather than prose --
    "orienting this around building a graph", per the user's own framing --
    so a working conclusion always cites the experiment it came from, the
    same way a figure record cites its platemap by hash rather than by a
    plain description. Literature and pinned schematics are that wireframe's
    own "longer vision" items and stay out of this first pass.
    """
    projects = _read_projects()
    project = _find_project(projects, name)
    experiments = [exp for exp in list_experiments() if name in exp.get("projects", [])]
    sequences = [
        {**record, **_sequence_summary(_project_sequence_path(name, record["filename"]))}
        for record in project.get("sequences", [])
    ]
    return {**project, "sequences": sequences, "experiments": experiments}


def update_project_notes(name: str, goal: str, conclusions: list[dict[str, Any]]) -> dict[str, Any]:
    projects = _read_projects()
    project = _find_project(projects, name)
    member_ids = {
        exp["id"] for exp in list_experiments() if name in exp.get("projects", []) and exp.get("id")
    }
    cleaned: list[dict[str, Any]] = []
    for conclusion in conclusions:
        text = (conclusion.get("text") or "").strip()
        if not text:
            continue
        experiment_id = conclusion.get("experiment_id") or None
        # A conclusion may only cite an experiment that is actually in this
        # project -- otherwise the "graph" could point at membership the
        # reader can't see from this page.
        if experiment_id not in member_ids:
            experiment_id = None
        cleaned.append({
            "id": conclusion.get("id") or str(uuid.uuid4()),
            "text": text,
            "experiment_id": experiment_id,
        })
    project["goal"] = goal.strip()
    project["conclusions"] = cleaned
    _write_projects(projects)
    return project


# A project's sequences (added 2026-11-15): GenBank or FASTA files kept with
# the project, so any experiment in it can show one in its annotation as an
# interactive map. The files live under project-files/<project>/sequences/;
# the project record in projects.json lists them. An experiment gets its own
# copy of a sequence the first time its annotation uses it (see
# _sync_sequences), so a pack carries the exact file the annotation showed.
PROJECT_FILES_ROOT = DATA_ROOT / "project-files"
_SEQUENCE_MAX_BYTES = 2 * 1024 * 1024
_SEQUENCE_EXTENSIONS = (".gb", ".gbk", ".genbank", ".fasta", ".fa", ".fna")
_GITHUB_BLOB_RE = re.compile(r"^https://github\.com/([^/]+)/([^/]+)/blob/([^/]+)/(.+)$")


def _project_dir_name(name: str) -> str:
    return _slugify(name) or "project"


def _project_sequence_path(project_name: str, filename: str) -> Path:
    return PROJECT_FILES_ROOT / _project_dir_name(project_name) / "sequences" / filename


def _looks_like_sequence(text: str) -> bool:
    head = text.lstrip()[:2000]
    return head.startswith(">") or "LOCUS" in head.split("\n", 3)[0] or head.startswith("LOCUS")


def add_project_sequence(
    project_name: str, url: str = "", filename: str = "", content: str = ""
) -> dict[str, Any]:
    """Adds a sequence to a project, from a link (a GitHub file link works as
    is) or from the file's own text. Adding the same file again reports it as
    already added; the same name with different text replaces the file."""
    projects = _read_projects()
    project = _find_project(projects, project_name)
    source = "uploaded"
    if url.strip():
        raw = url.strip()
        match = _GITHUB_BLOB_RE.match(raw)
        if match:
            owner, repo, ref, path = match.groups()
            raw = f"https://raw.githubusercontent.com/{owner}/{repo}/{ref}/{path}"
        raw = _require_public_url(raw, "The sequence link")
        try:
            request = urllib.request.Request(raw, headers=_FETCH_HEADERS)
            with urllib.request.urlopen(request, timeout=30) as response:
                body = response.read(_SEQUENCE_MAX_BYTES + 1)
        except urllib.error.HTTPError as err:
            raise HTTPException(
                400, f"could not fetch the sequence: the link answered HTTP {err.code}"
                + (" (a private repository cannot be read without a sign-in)" if err.code == 404 else "")
            )
        except (urllib.error.URLError, TimeoutError) as err:
            raise HTTPException(400, f"could not fetch the sequence: {err}")
        content = body.decode("utf-8", errors="replace")
        filename = filename or urllib.parse.unquote(url.strip().split("?")[0].rstrip("/").rsplit("/", 1)[-1])
        source = url.strip()
    if len(content.encode("utf-8")) > _SEQUENCE_MAX_BYTES:
        raise HTTPException(400, "that sequence file is over 2 MB")
    if not _looks_like_sequence(content):
        raise HTTPException(400, "that does not look like a GenBank or FASTA file")
    stem = re.sub(r"[^A-Za-z0-9._-]", "-", Path(filename or "sequence").stem).strip("-.") or "sequence"
    suffix = Path(filename).suffix.lower()
    if suffix not in _SEQUENCE_EXTENSIONS:
        suffix = ".fasta" if content.lstrip().startswith(">") else ".gbk"
    safe_name = f"{stem}{suffix}"

    path = _project_sequence_path(project_name, safe_name)
    path.parent.mkdir(parents=True, exist_ok=True)
    sequences = project.setdefault("sequences", [])
    existing = next((q for q in sequences if q.get("filename") == safe_name), None)
    already = bool(existing and path.is_file() and path.read_text(encoding="utf-8") == content)
    if not already:
        path.write_text(content, encoding="utf-8")
    if existing is None:
        sequences.append({"id": _slugify(stem), "name": stem, "filename": safe_name, "source": source})
    else:
        existing["source"] = source
    _write_projects(projects)
    return {"project": project, "filename": safe_name, "already_added": already}


def remove_project_sequence(project_name: str, filename: str) -> dict[str, Any]:
    projects = _read_projects()
    project = _find_project(projects, project_name)
    project["sequences"] = [q for q in project.get("sequences", []) if q.get("filename") != filename]
    _write_projects(projects)
    return project


def _sequence_summary(path: Path) -> dict[str, Any]:
    """Length, shape and feature count read straight from a GenBank or FASTA
    file, for the project's sequence list. Best effort: a field that cannot be
    read is left out."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    summary: dict[str, Any] = {}
    if text.lstrip().startswith(">"):
        body = [line.strip() for line in text.splitlines() if line.strip() and not line.startswith(">")]
        summary["length"] = sum(len(line) for line in body)
        return summary
    locus = re.match(r"LOCUS\s+(\S+)\s+(\d+)\s+bp\s+(?:\S+\s+)?(circular|linear)?", text)
    if locus:
        summary["locus"] = locus.group(1)
        summary["length"] = int(locus.group(2))
        if locus.group(3):
            summary["topology"] = locus.group(3)
    in_features = False
    features = 0
    for line in text.splitlines():
        if line.startswith("FEATURES"):
            in_features = True
        elif in_features and line[:1].strip():
            break
        elif in_features and re.match(r"^ {5}\S", line) and not line.lstrip().startswith("source"):
            features += 1
    if in_features:
        summary["features"] = features
    return summary


def _container_sequences(container_dir: Path) -> list[tuple[str, dict[str, Any]]]:
    """Sequences of every project this experiment belongs to, as
    (project name, sequence record)."""
    manifest = _read_manifest(container_dir) or {}
    found: list[tuple[str, dict[str, Any]]] = []
    wanted = set(manifest.get("projects", []))
    for project in _read_projects():
        if project["name"] in wanted:
            for record in project.get("sequences", []):
                if _project_sequence_path(project["name"], record["filename"]).is_file():
                    found.append((project["name"], record))
    return found


_SEQVIZ_PLUGIN_LINE = "    - ../../plugins/seqviz/seqviz.mjs\n"


def _sync_sequences(container_dir: Path, md_text: str) -> None:
    """Makes an annotation that shows a sequence buildable and packable: the
    container gets a copy of each sequence file it names under sequences/,
    the seqviz plugin in its myst.yml, and the widget file beside the
    annotation. Only acts when the annotation actually uses `{seqviz}`."""
    if "{seqviz}" not in md_text:
        return
    by_name = {rec["filename"]: proj for proj, rec in _container_sequences(container_dir)}
    for rel in set(re.findall(r"sequences/([A-Za-z0-9._-]+)", md_text)):
        dest = container_dir / "sequences" / rel
        if dest.is_file() or rel not in by_name:
            continue
        dest.parent.mkdir(exist_ok=True)
        shutil.copy2(_project_sequence_path(by_name[rel], rel), dest)
    widget = container_dir / "seqviz-widget.mjs"
    if not widget.is_file():
        shutil.copy2(RESOURCES_ROOT / "plugins" / "seqviz" / "seqviz-widget.mjs", widget)
    myst_yml = container_dir / "myst.yml"
    if myst_yml.is_file():
        text = myst_yml.read_text(encoding="utf-8")
        if "plugins/seqviz/seqviz.mjs" not in text and "  plugins:\n" in text:
            lines = text.split("\n")
            idx = lines.index("  plugins:")
            j = idx + 1
            while j < len(lines) and lines[j].startswith("    - "):
                j += 1
            lines.insert(j, _SEQVIZ_PLUGIN_LINE.rstrip("\n"))
            myst_yml.write_text("\n".join(lines), encoding="utf-8")


def tag_experiment(container: str, projects: list[str]) -> dict[str, Any]:
    container_dir = _container_dir(container)
    path = container_dir / "manifest.json"
    if not path.is_file():
        raise HTTPException(400, f"no manifest.json to tag: {container}")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    # De-duplicated, in the order the caller gave them, dropping anything
    # blank -- the frontend sends the experiment's full intended membership
    # each time, not one project to add or remove.
    seen: list[str] = []
    for name in projects:
        name = name.strip()
        if name and name not in seen:
            seen.append(name)
    manifest["projects"] = seen
    path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return {"container": container, "projects": seen}


READOUT_TYPES = ("platereader", "microscopy")


def _experiment_readout(container_dir: Path, manifest: dict[str, Any]) -> str:
    """The kind of data this experiment produces, declared when it is created
    (manifest "readout"). Older containers have no such field, so it is read
    from an attached measurement's own instrument class, and falls back to a
    plate reader, which is what every earlier container was.
    """
    declared = manifest.get("readout")
    if declared in READOUT_TYPES:
        return declared
    for ref in sorted((container_dir / "measurements").glob("*.ref")):
        if re.search(r"^instrument_class:\s*microscope\s*$", ref.read_text(encoding="utf-8"), re.MULTILINE):
            return "microscopy"
    return "platereader"


def create_experiment(title: str, readout: str = "platereader") -> dict[str, Any]:
    """Implicit Phase 2 scope: mint the UUID and write the container skeleton
    before any chat turn exists, since nothing earlier in the MVP does this.
    """
    title = title.strip() or "Untitled experiment"
    if readout not in READOUT_TYPES:
        raise HTTPException(400, f"readout must be one of {', '.join(READOUT_TYPES)}")
    build_date = datetime.date.today().isoformat()
    slug = _slugify(title)
    dirname = f"{build_date.replace('-', '')}-{slug}"
    container_dir = EXPERIMENTS_ROOT / dirname
    if container_dir.exists():
        raise HTTPException(409, f"container already exists: experiments/{dirname}")

    experiment_id = str(uuid.uuid4())
    (container_dir / "build").mkdir(parents=True)

    manifest = {
        "manifest_version": "v0-draft",
        "id": experiment_id,
        "version": 1,
        "title": title,
        "build_date": build_date,
        "mode": "plan",
        "readout": readout,
        "files": {
            "narrative": "experiment.md",
            "platemap": "build/platemap.csv",
            "composition": "build/composition.csv",
            "provenance": "build/provenance.yaml",
            "parts": [],
            "measurements": [],
            "figures": [],
        },
        "status": {
            "platemap_recorded": False,
            "measurements_linked": False,
            "figures_generated": False,
            "annotation_written": False,
        },
    }
    (container_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    (container_dir / "experiment.md").write_text(f"# {title}\n", encoding="utf-8")
    (container_dir / "myst.yml").write_text(_myst_yml(experiment_id, title, build_date), encoding="utf-8")
    # mystmd resolves an anywidget's ESM path against the document's own
    # folder, not the plugin's, confirmed from the real plugin's own README
    # during Phase 0. Every container needs its own copy beside experiment.md,
    # the same way the hand-built Phase 0 example carries one. Missing here
    # until a stress test of a container the app itself created, not the
    # hand-built one, caught it: Preview silently failed to render the widget.
    shutil.copy2(
        RESOURCES_ROOT / "plugins" / "platemap" / "platemap-widget.mjs",
        container_dir / "platemap-widget.mjs",
    )
    # Same reasoning, for the vizarr microscopy widget -- but myst build does
    # not follow this file's own imports the way host.js's bundler-free
    # setup does: a stress test against a real container found that myst
    # copies only the one file a devnote's `:::{anywidget}` block names, not
    # that file's own relative imports, so the split, lazy-loading
    # plugins/vizarr/vizarr-viewer.mjs (built for app/web/host.js, which does
    # follow them) renders blank here instead of failing loudly. Confirmed
    # against a real `myst build`: this single-file, pre-bundled copy, with
    # vizarr inlined and no imports of its own, is the one that actually
    # renders. See plugins/vizarr/vizarr-vendor/README.md for how it is
    # built.
    shutil.copy2(
        RESOURCES_ROOT / "plugins" / "vizarr" / "vizarr-viewer.devnote.mjs",
        container_dir / "vizarr-viewer.devnote.mjs",
    )

    return {"container": f"experiments/{dirname}", "id": experiment_id, "title": title}


# Some hosts (Cloudflare in front of data.nucleus.engineering, for one) refuse
# Python's default urllib User-Agent with a 403, so every fetch names itself.
_FETCH_HEADERS = {"User-Agent": "nucleus-bench/0.1"}
# Above this size the browser build records the server's size and ETag instead
# of reading the whole file just to checksum it: the desktop app is where very
# large data is meant to be handled.
_HASH_URL_MAX_BYTES = 50 * 1024 * 1024


def _sha256_url(url: str) -> str:
    digest = hashlib.sha256()
    request = urllib.request.Request(url, headers=_FETCH_HEADERS)
    with urllib.request.urlopen(request, timeout=60) as response:
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _url_file_block(url: str) -> dict[str, Any]:
    """The `file:` block of a .ref for a URL source: a real checksum for a
    small file, or the server's own size and ETag (a version marker) for a
    large one, found with a HEAD request that downloads nothing.
    """
    try:
        head = urllib.request.Request(url, headers=_FETCH_HEADERS, method="HEAD")
        with urllib.request.urlopen(head, timeout=30) as response:
            size = int(response.headers.get("content-length") or 0)
            etag = (response.headers.get("etag") or "").strip('"')
    except urllib.error.HTTPError as err:
        if err.code not in (405, 501):
            raise
        size, etag = 0, ""
    if size > _HASH_URL_MAX_BYTES:
        block: dict[str, Any] = {"url": url, "size_bytes": size}
        if etag:
            block["etag"] = etag
        return block
    return {"url": url, "sha256": _sha256_url(url)}


_WELL_ID_RE = re.compile(r"^([A-Pa-p])0?(\d{1,2})$")


def _seed_microscopy_wells(container_dir: Path, image_store: str) -> int:
    """After an image store is attached, adds one viewer entry per platemap
    well that is not there yet, so Analyze's Image viewer lists the plate's
    wells instead of asking for a store path per well. A plate-level store
    keeps each well at <store>/<row>/<column>/0. Returns how many were added.
    """
    _, rows = _read_platemap(container_dir)
    path = container_dir / MICROSCOPY_FILENAME
    state = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"wells": []}
    have = {w.get("label") for w in state.get("wells", [])}
    base = image_store.rstrip("/")
    added = 0
    for row in rows:
        match = _WELL_ID_RE.match((row.get("Well") or "").strip())
        if not match:
            continue
        letter, number = match.group(1).upper(), int(match.group(2))
        label = f"{letter}{number}"
        if label in have:
            continue
        have.add(label)
        state.setdefault("wells", []).append({"label": label, "source": f"{base}/{letter}/{number}/0"})
        added += 1
    if added:
        path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    return added


_STORE_MARKER_FILES = (".zmetadata", ".zattrs", "zarr.json")


def _store_marker(store_url: str) -> dict[str, str] | None:
    """A light integrity marker for a zarr store: the checksum of its small
    top-level metadata file. A store is a tree of many chunk files with no one
    checksum, so this catches a rewritten or replaced store, not a change to a
    single chunk. None when the store shows no metadata file at all.
    """
    base = store_url.rstrip("/")
    for name in _STORE_MARKER_FILES:
        try:
            request = urllib.request.Request(f"{base}/{name}", headers=_FETCH_HEADERS)
            with urllib.request.urlopen(request, timeout=30) as response:
                body = response.read(5 * 1024 * 1024)
        except (urllib.error.URLError, TimeoutError):
            continue
        return {"file": name, "sha256": hashlib.sha256(body).hexdigest()}
    return None


def _check_url_file(file_block: dict[str, Any]) -> tuple[str, str]:
    """Compares a .ref's recorded url file block with what the link serves now."""
    url = _require_public_url(str(file_block["url"]), "The data link")
    try:
        head = urllib.request.Request(url, headers=_FETCH_HEADERS, method="HEAD")
        with urllib.request.urlopen(head, timeout=30) as response:
            size = int(response.headers.get("content-length") or 0)
            etag = (response.headers.get("etag") or "").strip('"')
    except urllib.error.HTTPError as err:
        return "unreachable", f"the link answered HTTP {err.code}"
    except (urllib.error.URLError, TimeoutError) as err:
        return "unreachable", f"could not reach the link: {err}"
    if file_block.get("sha256") and size <= _HASH_URL_MAX_BYTES:
        if _sha256_url(url) == file_block["sha256"]:
            return "unchanged", "checksum matches"
        return "changed", "checksum differs from the one recorded"
    notes = []
    if file_block.get("etag"):
        if etag != file_block["etag"]:
            return "changed", "the server's ETag differs from the one recorded"
        notes.append("ETag matches")
    if file_block.get("size_bytes"):
        if size != file_block["size_bytes"]:
            return "changed", f"size is now {size} bytes, recorded {file_block['size_bytes']}"
        notes.append("size matches")
    if not notes:
        if file_block.get("sha256"):
            return "unchecked", (
                f"link is reachable ({size} bytes), but it is too large to re-read here to compare "
                "its checksum. The desktop app can verify it."
            )
        return "unchecked", "no checksum, ETag or size was recorded for this link"
    return "unchanged", " and ".join(notes)


def check_links(container: str) -> dict[str, Any]:
    """Does each attached link still exist, and does it still hold the same
    data? Only compares markers recorded at attach time (size and ETag, or a
    checksum for a small file, or a store's metadata checksum), so it never
    downloads a large file. Reports; it changes nothing.
    """
    container_dir = _container_dir(container)
    results: list[dict[str, str]] = []
    for ref in sorted((container_dir / "measurements").glob("*.ref")):
        try:
            doc = yaml.safe_load(ref.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError:
            continue
        if not isinstance(doc, dict):
            continue
        file_block = doc.get("file") or {}
        if file_block.get("url"):
            status, detail = _check_url_file(file_block)
            results.append({"ref": ref.name, "kind": "Data", "link": file_block["url"],
                            "status": status, "detail": detail})
        elif file_block.get("path"):
            local = (ref.parent / file_block["path"]).resolve()
            if not local.is_file():
                status, detail = "unreachable", "the local file is missing"
            elif file_block.get("sha256") and _sha256_file(local) == file_block["sha256"]:
                status, detail = "unchanged", "checksum matches"
            else:
                status, detail = "changed", "checksum differs from the one recorded"
            results.append({"ref": ref.name, "kind": "Data", "link": str(file_block["path"]),
                            "status": status, "detail": detail})
        store = doc.get("image_store")
        if store:
            recorded = doc.get("image_store_marker") or {}
            try:
                now = _store_marker(_require_public_url(str(store), "The image store link"))
            except HTTPException as err:
                now, detail_err = None, str(err.detail)
            else:
                detail_err = ""
            if now is None:
                status, detail = "unreachable", detail_err or "no metadata file answered at the store link"
            elif not recorded:
                status, detail = "unchecked", "reachable, but no marker was recorded when it was attached"
            elif recorded.get("sha256") == now["sha256"]:
                status, detail = "unchanged", f"{now['file']} matches (a light check, not every chunk)"
            else:
                status, detail = "changed", f"{now['file']} differs from the one recorded"
            results.append({"ref": ref.name, "kind": "Image store", "link": str(store),
                            "status": status, "detail": detail})
    return {"links": results}


def attach_measurement(
    container: str,
    source_kind: str,
    source_value: str,
    instrument: str,
    instrument_class: str,
    read_type: str,
    image_store: str = "",
) -> dict[str, Any]:
    """Pulled forward from the 'Build & measure' phase, after discussion:
    that phase's own merge-check and multi-measurement handling stay
    deferred, but a container built through the app had no way at all to
    reference a measurement, so Write's CDK tool had nothing real to analyze
    except the one hand-built example. Matches the real `.ref` format from
    MANIFEST_V0.md exactly, the same one `examples/20260925-dna-titration`
    already uses, rather than inventing a new one.

    Measurement data is never copied into the container, by the same
    principle `measurements/*.ref` already follows: a `path` source is read
    once, in place, to compute its checksum, and `check-platemap.py` and the
    CDK read it the same way afterward. A `url` source is fetched once, the
    same way, to compute that checksum, and nothing downloaded is kept.
    """
    if source_kind not in ("path", "url"):
        raise HTTPException(400, "source_kind must be 'path' or 'url'")
    if instrument_class not in ("platereader", "microscope"):
        raise HTTPException(400, "instrument_class must be 'platereader' or 'microscope'")

    source_value = source_value.strip()
    image_store = image_store.strip()
    instrument = instrument.strip()
    if not source_value and not image_store:
        raise HTTPException(400, "Add a data file or link, an image store link, or both.")
    if source_value and source_kind == "path" and LOGIN_PASSPHRASE:
        raise HTTPException(400, "Local files can only be added in the desktop app. Use a link here.")
    if source_value and source_kind == "url":
        source_value = _require_public_url(source_value, "The data link")
    if image_store:
        image_store = _require_public_url(image_store, "The image store link")

    container_dir = _container_dir(container)
    measurements_dir = container_dir / "measurements"
    measurements_dir.mkdir(exist_ok=True)

    file_block: dict[str, Any] = {}
    sha256 = None
    if not source_value:
        # An image store with no table: the store is the whole measurement.
        name_hint = image_store.rstrip("/").rsplit("/", 1)[-1] or "image-store"
    elif source_kind == "path":
        source_path = Path(source_value).expanduser().resolve()
        if not source_path.is_file():
            raise HTTPException(400, f"no such file: {source_value}")
        sha256 = _sha256_file(source_path)
        # Relative to measurements/ itself, per MANIFEST_V0.md: a .ref's path
        # resolves against its own folder, not the container root.
        file_block = {"path": os.path.relpath(source_path, measurements_dir), "sha256": sha256}
        name_hint = source_path.stem
    else:
        try:
            file_block = _url_file_block(source_value)
        except (urllib.error.URLError, TimeoutError) as err:
            raise HTTPException(400, f"could not fetch the URL: {err}")
        sha256 = file_block.get("sha256")
        name_hint = source_value.rstrip("/").rsplit("/", 1)[-1] or "measurement"

    slug = _slugify(f"{instrument}-{name_hint}" if instrument else name_hint)
    # Adding the same link again updates its record instead of making a copy.
    def _link_key(block: dict[str, Any] | None, store: str | None) -> tuple[str, str]:
        block = block or {}
        return (str(block.get("url") or block.get("path") or ""), str(store or "").rstrip("/"))

    new_key = _link_key(file_block, image_store)
    ref_path = None
    old_doc: dict[str, Any] | None = None
    for existing in sorted(measurements_dir.glob("*.ref")):
        try:
            old = yaml.safe_load(existing.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError:
            continue
        if isinstance(old, dict) and new_key != ("", "") and _link_key(old.get("file"), old.get("image_store")) == new_key:
            ref_path = existing
            old_doc = old
            break
    if ref_path is None:
        ref_path = measurements_dir / f"{slug}.ref"
        suffix = 2
        while ref_path.exists():
            ref_path = measurements_dir / f"{slug}-{suffix}.ref"
            suffix += 1

    doc = {
        "kind": "measurement",
        "instrument": instrument or "unspecified",
        "instrument_class": instrument_class,
        "read_type": read_type or "unspecified",
        **({"file": file_block} if file_block else {}),
        "platemap": "../build/platemap.csv",
    }
    if image_store:
        doc["image_store"] = image_store
        store_marker = _store_marker(image_store)
        if store_marker:
            doc["image_store_marker"] = store_marker
    rel_ref = f"measurements/{ref_path.name}"
    if old_doc is not None:
        # The same link again: nothing to do if it still holds the same data.
        unchanged = (
            (old_doc.get("file") or {}) == (doc.get("file") or {})
            and (old_doc.get("image_store_marker") or {}) == (doc.get("image_store_marker") or {})
        )
        if unchanged:
            return {
                "ok": True, "already_added": True, "ref": rel_ref,
                "sha256": sha256, "size_bytes": file_block.get("size_bytes"),
                "has_etag": bool(file_block.get("etag")), "image_store": bool(image_store),
                "store_marker": (doc.get("image_store_marker") or {}).get("file"), "wells_added": 0,
            }
    ref_path.write_text(yaml.safe_dump(doc, sort_keys=False, allow_unicode=True), encoding="utf-8")
    _update_manifest(container_dir, status={"measurements_linked": True}, add_files={"measurements": [rel_ref]})

    wells_added = _seed_microscopy_wells(container_dir, image_store) if image_store else 0
    return {
        "ok": True,
        "updated": old_doc is not None,
        "ref": rel_ref,
        "sha256": sha256,
        "size_bytes": file_block.get("size_bytes"),
        "has_etag": bool(file_block.get("etag")),
        "image_store": bool(image_store),
        "store_marker": (doc.get("image_store_marker") or {}).get("file"),
        "wells_added": wells_added,
    }


# Phase 3, chunk 2: the annotation editor and the block-insertion panel.
# `experiment.md` is one raw Markdown file the scientist edits directly, not
# a set of fields the app reassembles. The block panel only inserts text at
# the scientist's own cursor; it never edits the file on its own. Decided in
# PHASE3-SCOPE.md: `{platemap}` is the one real custom directive, figures use
# MyST's own native `figure` directive, and `{nucleus-conditions}`,
# `{nucleus-measurements}`, and `{nucleus-provenance}` are either deferred or
# dropped entirely, so this function only ever offers platemap and figure
# blocks.


def _read_experiment_md(container_dir: Path) -> str:
    path = container_dir / "experiment.md"
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def _available_blocks(container_dir: Path) -> list[dict[str, str]]:
    blocks: list[dict[str, str]] = []
    if (container_dir / "build" / "platemap.csv").is_file():
        blocks.append({
            "id": "platemap",
            "label": "Plate layout",
            "snippet": "```{platemap} build/platemap.csv\n```",
        })

    figures_dir = container_dir / "figures"
    if figures_dir.is_dir():
        for json_path in sorted(figures_dir.glob("*.json")):
            stem = json_path.stem
            # A plate-reader figure is always an SVG; a microscopy crop
            # (export_microscopy_crop) is always a PNG. Matches the same
            # either-sibling check get_analyze_state's kept-figures list
            # already uses, so a captured region is citable here too.
            image_name = next(
                (f"{stem}.{ext}" for ext in ("png", "svg") if (figures_dir / f"{stem}.{ext}").is_file()),
                None,
            )
            if image_name is None:
                continue
            try:
                record = json.loads(json_path.read_text(encoding="utf-8"))
            except ValueError:
                continue
            caption = record.get("caption", "")
            blocks.append({
                "id": f"figure-{stem}",
                "label": f"Figure: {stem}",
                "image": f"figures/{image_name}",
                "caption": caption,
                "snippet": f"```{{figure}} figures/{image_name}\n:label: {stem}\n\n{caption}\n```",
            })
    for project_name, record in _container_sequences(container_dir):
        blocks.append({
            "id": f"sequence-{record['id']}",
            "label": f"Sequence: {record['name']}",
            "kind": "sequence",
            "snippet": f":::{{seqviz}} sequences/{record['filename']}\n:height: 400px\n:::",
        })
    return blocks


def get_write_state(container: str) -> dict[str, Any]:
    container_dir = _container_dir(container)
    return {
        "experiment_md": _read_experiment_md(container_dir),
        "blocks": _available_blocks(container_dir),
    }


def save_experiment_md(container: str, content: str) -> dict[str, Any]:
    container_dir = _container_dir(container)
    (container_dir / "experiment.md").write_text(content, encoding="utf-8")
    _sync_sequences(container_dir, content)
    has_narrative = any(line.strip() and not line.strip().startswith("#") for line in content.splitlines())
    _update_manifest(container_dir, status={"annotation_written": has_narrative})
    return {"ok": True}


SYSTEM_PROMPT = (
    "You are Nucleus Bench's Design-screen assistant. Platemap authoring happens outside "
    "this app, in Excel or by hand. Your job is review and integration, not generation. "
    "Explain check-platemap.py findings in plain language, using the build-platemap skill's "
    "own rules, not rules you make up yourself. Check the platemap against "
    "build/composition.csv and the DNA parts in provenance.yaml, for the kind of mismatch "
    "the checker's mechanical rules miss. When you find a concrete fix, apply it with the "
    "apply_platemap_edit tool. You have no other way to write files, and you must not try "
    "to edit, create, or run anything outside that one tool."
)


def _make_edit_tool(container: str, last_result: dict[str, Any]):
    """One instance of this tool per chat session, bound by closure to that
    session's own container, so the assistant can never target another
    experiment's files even if it tried to. `last_result` is a shared dict
    the chat websocket reads after each turn, since the tool's return value
    goes to the model, not back to our own handler.
    """

    @tool(
        "apply_platemap_edit",
        "Write an edit to one or more wells in this experiment's platemap. Updates "
        "build/platemap.csv and provenance.yaml, then runs the real checker. This is the "
        "only way to change the platemap in this session.",
        {"wells": list, "edits": dict},
    )
    async def apply_platemap_edit(args: dict[str, Any]) -> dict[str, Any]:
        result = write_and_check(container, args["wells"], args["edits"])
        last_result["value"] = result
        lines = [
            f"{result['summary']['blocking']} blocking, {result['summary']['warn']} warn, "
            f"{result['summary']['info']} info"
        ]
        for finding in result["findings"]:
            wells = ", ".join(finding["wells"]) or "plate-wide"
            lines.append(f"[{finding['level']}] ({wells}) {finding['message']}")
        return {"content": [{"type": "text", "text": "\n".join(lines)}]}

    return apply_platemap_edit


# One persistent ClaudeSDKClient per open experiment (decision 2), not one
# global session. Keyed by container path, created on first chat message,
# left connected across turns so context carries without resending the
# transcript by hand.
# WEBHOST-SCOPE.md central question 3: keyed by (container, visitor), not
# container alone, so two testers on the same example container no longer
# share one ClaudeSDKClient and interleave turns in one chat log. `visitor`
# is the login cookie's own free-text name; with the login gate off
# (LOGIN_PASSPHRASE unset), every caller passes "", which collapses back to
# today's single-session-per-container behavior exactly.
_CHAT_SESSIONS: dict[tuple[str, str], ClaudeSDKClient] = {}
_CHAT_LAST_EDIT: dict[tuple[str, str], dict[str, Any]] = {}


async def _get_chat_session(container: str, visitor: str = "") -> ClaudeSDKClient:
    key = (container, visitor)
    if key in _CHAT_SESSIONS:
        return _CHAT_SESSIONS[key]

    api_key = _require_anthropic_key()
    container_dir = _container_dir(container)
    last_result: dict[str, Any] = {}
    _CHAT_LAST_EDIT[key] = last_result
    edit_tool = _make_edit_tool(container, last_result)
    nucleus_bench_tools = create_sdk_mcp_server(
        name="nucleus_bench", version="0.1.0", tools=[edit_tool]
    )
    options = ClaudeAgentOptions(
        cwd=str(container_dir),
        plugins=[{"type": "local", "path": str(PLUGIN_PATH)}],
        mcp_servers={"nucleus_bench": nucleus_bench_tools},
        # Merged over this process's own environment by the SDK itself,
        # overriding any inherited ANTHROPIC_API_KEY -- the one place the
        # configured credential actually reaches the CLI subprocess. No
        # `ClaudeAgentOptions` field takes a key directly; this is the
        # documented mechanism, confirmed by reading the installed SDK's own
        # `types.py` rather than assumed.
        env={"ANTHROPIC_API_KEY": api_key},
        # The locked-down pattern the Agent SDK docs themselves recommend:
        # allowed_tools plus permission_mode "dontAsk" means exactly these
        # tools run, and every other call is denied rather than prompted.
        allowed_tools=["Skill", "Read", "mcp__nucleus_bench__apply_platemap_edit"],
        permission_mode="dontAsk",
        system_prompt={"type": "preset", "preset": "claude_code", "append": SYSTEM_PROMPT},
        # Without this, the session also loads whatever skills, plugins, and
        # CLAUDE.md files happen to exist in ~/.claude/ on the machine Nucleus
        # Bench runs on, same as an interactive Claude Code session would.
        # Confirmed by testing: an unset setting_sources pulled in every
        # unrelated skill installed on this development machine alongside
        # build-platemap. The Agent SDK's own docs call default query()
        # options unsafe for this kind of isolation.
        setting_sources=[],
    )
    client = ClaudeSDKClient(options=options)
    await client.connect()
    _CHAT_SESSIONS[key] = client
    return client


# Phase 3, chunk 1: the local MyST preview. One-shot build, not a live dev
# server. `myst build --html --ci` writes static output to the container's
# own `_build/html/`, which the existing repo-root static mount below
# already serves, so there is nothing extra to wire up once it is built.
MYST_BUILD_TIMEOUT = 180  # a cold run downloads and caches a template; later runs are fast


def _myst_command() -> tuple[list[str], str] | None:
    """The argv to run `myst` with, and the directory to prepend to `PATH` for it.

    Checks a bundled `node-myst` first, built by `packaging/build_node_bundle.py`
    into `RESOURCES_ROOT`. Runs its `node` directly against its own
    `node_modules/.bin/myst`, rather than relying on a shebang line and `PATH`
    alone, since a packaged `.app` launched from Finder inherits no `PATH` myst
    could find its own `node` through otherwise. myst also shells out internally
    to check its own `node`/`npm` versions, so that bundled `node`'s directory
    still has to go on `PATH` too, not just be the one invoked here. Falls back to
    `_find_executable("myst")` on the system's own PATH, exactly as before this
    bundling work, with nothing to prepend. Returns None if neither is available.
    """
    bundled_dir = RESOURCES_ROOT / "node-myst"
    bundled_node = bundled_dir / "bin" / "node"
    bundled_myst = bundled_dir / "node_modules" / ".bin" / "myst"
    if bundled_node.is_file() and bundled_myst.is_file():
        return [str(bundled_node), str(bundled_myst)], str(bundled_dir / "bin")
    myst_bin = _find_executable("myst")
    if myst_bin is None:
        return None
    return [myst_bin], ""


def build_preview(container: str) -> dict[str, Any]:
    container_dir = _container_dir(container)
    narrative = container_dir / "experiment.md"
    if narrative.is_file():
        _sync_sequences(container_dir, narrative.read_text(encoding="utf-8"))
    # Containers made before the pin still say `template: article-theme`.
    myst_yml = container_dir / "myst.yml"
    if myst_yml.is_file():
        text = myst_yml.read_text(encoding="utf-8")
        if "template: article-theme\n" in text:
            myst_yml.write_text(
                text.replace("template: article-theme\n", f"template: {MYST_THEME_TEMPLATE}\n"),
                encoding="utf-8",
            )
    url_path = f"/{container}/_build/html"
    command = _myst_command()
    if command is None:
        raise HTTPException(
            500,
            "the `myst` CLI is not installed or not on PATH. Install Node.js, then "
            "`npm install -g mystmd`.",
        )
    argv, extra_path_dir = command
    # mystmd's own build log names this exact fix: "To set a baseurl (e.g.
    # GitHub pages) use the BASE_URL environment variable." Without it, every
    # asset path in the built HTML is root-relative, which 404s here, since
    # this container is served from a path nested under the repo root, not
    # from the server's own root. Confirmed by a real build: unset, every JS
    # and CSS asset 404s and the platemap widget never renders; set, it works.
    env = {**os.environ, "BASE_URL": url_path}
    if extra_path_dir:
        env["PATH"] = f"{extra_path_dir}{os.pathsep}{env.get('PATH', '')}"
    try:
        result = subprocess.run(
            [*argv, "build", "--html", "--ci"],
            cwd=container_dir,
            capture_output=True,
            text=True,
            # myst's own output has emoji in it ("\U0001f50c Platemap Plugin...").
            # A packaged `.app` launched from Finder sets no locale environment
            # variables, so `text=True`'s default decoding falls back to ASCII,
            # not UTF-8, and raises UnicodeDecodeError on that output. Found by
            # actually calling this endpoint inside a frozen build for the first
            # time, with a bundled myst to call at all.
            encoding="utf-8",
            timeout=MYST_BUILD_TIMEOUT,
            env=env,
        )
    except subprocess.TimeoutExpired:
        raise HTTPException(504, f"myst build did not finish within {MYST_BUILD_TIMEOUT}s")

    log = ((result.stdout or "") + (result.stderr or ""))[-4000:]
    index = container_dir / "_build" / "html" / "index.html"
    if not index.is_file():
        raise HTTPException(500, f"myst build did not produce index.html -- log:\n{log}")

    return {"ok": result.returncode == 0, "url": f"{url_path}/index.html", "log": log}


# Phase 3, chunk 3: `run_cdk_analysis` and Write's own chat session. Settled
# in PHASE3-SCOPE.md: the user wants a figure generated in place, combining
# the platemap and a measurement file through the real CDK, with variants,
# not only a reference to a figure made elsewhere. One custom tool writes and
# runs a script, the same narrow-tool pattern as `apply_platemap_edit`, in
# `.venv-cdk`'s own interpreter, kept separate from `.venv-app` since
# `nucleus-cdk` pulls in `torch` and several imaging libraries Design's own
# tool surface does not need. This runs in its own session, not Design's:
# `ClaudeAgentOptions` is fixed once a session connects, so a session locked
# to three tools with no execution cannot also be the one that writes and
# runs code.
def _cdk_python() -> Path:
    """The bundled `venv-cdk/bin/python3.12` first, built by
    `packaging/build_cdk_bundle.py` into `RESOURCES_ROOT`, a read-only part of the
    signed bundle in a packaged `.app`. Falls back to `DATA_ROOT/.venv-cdk`, the
    documented path for a user installing their own `nucleus-cdk`. A dev checkout
    always takes this fallback, since no `venv-cdk` resource exists there and
    `RESOURCES_ROOT`/`DATA_ROOT` are the same directory anyway. See
    `PORTABILITY-SCOPE.md` for why a bundled `.venv-cdk` needs this build step
    rather than a plain copy.
    """
    bundled = RESOURCES_ROOT / "venv-cdk" / "bin" / "python3.12"
    if bundled.is_file():
        return bundled
    return DATA_ROOT / ".venv-cdk" / "bin" / "python3"


CDK_PYTHON = _cdk_python()
CDK_TIMEOUT = 180  # CDK's own imports (torch, imaging libraries) are not fast to load

# WEBHOST-SCOPE.md central question 2: every subprocess that runs script
# content this app did not author itself (a CDK-generated figure, a
# microscopy crop) goes through this one function, not a bare subprocess.run
# call. A bare call inherits this whole process's own environment, handing a
# script GITHUB_TOKEN and a stored ANTHROPIC_API_KEY (when it comes from the
# environment rather than credentials.json) for the price of one
# print(os.environ); this keeps only what the interpreter itself needs. It
# also caps memory, generously, as a backstop against a runaway script, on
# top of the timeout that already existed. Neither fix stops a script from
# reading credentials.json directly off disk by path; that needs a real
# OS-user boundary, named as an escalation path in WEBHOST-SCOPE.md, not
# built in this pass.
# A host with many cores can need more address space than this default (thread
# stacks and malloc arenas count toward RLIMIT_AS), so it can be raised by env.
CDK_MEMORY_LIMIT_MB = int(os.environ.get("NUCLEUS_BENCH_CDK_MEMORY_MB", "4096"))


def _minimal_subprocess_env(**extra: str) -> dict[str, str]:
    base = {
        key: os.environ[key]
        # The *_NUM_THREADS caps matter on a many-core host: the RLIMIT_AS cap
        # below counts every thread's stack, so OpenBLAS starting one thread per
        # core (48 on Railway) fails with pthread_create errors. A host sets
        # these to a small number; unset, nothing changes.
        for key in (
            "PATH", "HOME", "LANG", "LC_ALL", "TMPDIR",
            "OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "MALLOC_ARENA_MAX",
        )
        if key in os.environ
    }
    base.update(extra)
    return base


def _bundled_cdk_env() -> dict[str, str]:
    """Extra environment for the interpreter bundled inside a packaged app.

    Without PYTHONHOME, that interpreter searches upward, finds py2app's own
    `Resources/lib/python312.zip`, and loads the app's trimmed standard library
    instead of its own, so `torch`, `seaborn` and `cellpose` fail to import.
    PYTHONDONTWRITEBYTECODE keeps it from writing into the signed bundle.
    """
    if CDK_PYTHON.parent.parent != RESOURCES_ROOT / "venv-cdk":
        return {}
    return {"PYTHONHOME": str(CDK_PYTHON.parent.parent), "PYTHONDONTWRITEBYTECODE": "1"}


def _cdk_preexec_fn() -> Any:
    if resource is None:  # Windows has no `resource` module; skip the cap there
        return None
    limit_bytes = CDK_MEMORY_LIMIT_MB * 1024 * 1024

    def _apply() -> None:
        # Real finding from testing this on macOS: Darwin's own setrlimit(2)
        # rejects a finite RLIMIT_AS even when both the soft and hard limits
        # already read as RLIM_INFINITY, raising "current limit exceeds
        # maximum limit" -- a platform quirk, not a bug in the limit chosen.
        # This runs after fork and before exec, so any exception here must
        # never propagate: subprocess.run re-raises it in the parent and the
        # script never runs at all, turning an optional backstop into a hard
        # outage. Linux (the real deployment target) accepts this limit.
        try:
            resource.setrlimit(resource.RLIMIT_AS, (limit_bytes, limit_bytes))
        except (ValueError, OSError):
            pass

    return _apply


def _run_cdk_subprocess(
    args: list[str],
    cwd: Path | None = None,
    timeout: int = CDK_TIMEOUT,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=_minimal_subprocess_env(**_bundled_cdk_env(), **(extra_env or {})),
        preexec_fn=_cdk_preexec_fn(),
    )


CDK_API_GUIDANCE = (
    "Before writing plotting or statistics code by hand, check nucleus-cdk's own API for a "
    "higher-level method that already does it: PlateReaderData.plot() is a format-aware one-liner "
    "for a quick view (kinetic data defaults to a Time line plot, aggregating replicate wells to "
    "mean with a 95% CI); fit_kinetics() fits each well's own kinetic curve and returns a Kinetics "
    "object, whose summary property is a dataframe of per-well fitted parameters (e.g. Steady "
    "State) and whose plot_response(x, y, hue=...) draws a response-vs-dose plot directly -- this "
    "is almost always the right tool for an endpoint or dose-response figure, not a hand-rolled "
    "groupby and errorbar plot; ratio(), normalize(), standardize(), and blank() cover common "
    "read-level transforms. An existing script under figures/ may predate this and hand-roll its "
    "own seaborn or matplotlib plotting code -- read it for the data-loading pattern "
    "(load_platereader_data, the .ref file, the platemap), not as a model for the analysis or "
    "plotting code itself. When unsure what nucleus-cdk exposes, read its own installed source "
    "directly rather than reimplementing something it may already do. "
    "MICROSCOPY: if this container's measurements are a per-object parquet (a .parquet file in "
    "measurements/, or a .ref whose note names one), use `from cdk.analysis import cell as m`, "
    "not PlateReaderData. First read an existing script under _drafts/ or figures/ for the exact "
    "load pattern, then copy it: m.load(parquet_path, platemap_path, sample=None) returns one row "
    "per liposome with the platemap merged on Well, so columns like Name, Person, Membrane and "
    "DNA are available, plus Timepoint, Well, Volume (um^3), and 'Intensity Mean (GFP)' style "
    "channel columns. Pick the per-object table that is stored locally in measurements/ (a "
    "sampled copy of the full table is fine, and its note says so); never download the full file. "
    "To plot a subset, filter the dataframe first, for example data[data.Name.isin([...])]. "
    "Ready-made plots, all taking the dataframe plus hue= or facet=: m.plot_quantile_ribbon "
    "(median and bands over time), m.plot_positive_fraction, m.plot_size_expression "
    "(timepoints=[...]), m.plot_ecdf, m.plot_density_over_time, m.plot_summary, m.plot_size, "
    "m.plot_fogplot. They return a seaborn FacetGrid or a matplotlib figure: save it with "
    "(g.figure if getattr(g, 'figure', None) is not None else g).savefig(OUT). "
    "m.plot_cell_grid(data, zarr_url, n=4, pyramid_level=2) draws onto the current "
    "matplotlib figure instead and returns a dataframe, so save plt.gcf(). Always call "
    "matplotlib.use('Agg') before importing m. Write the plotting script in one shot; do not "
    "run probe scripts to inspect signatures."
)

WRITE_SYSTEM_PROMPT = (
    "You are Nucleus Bench's Write-screen assistant. You have two jobs. First, draft the "
    "experiment's narrative text (Aim, What we did, Observations, Next) from its own data when "
    "asked, as plain prose the scientist copies into their own annotation by hand. Second, "
    "generate a figure, or a variant of one, a relabeling, a subset by condition, a downsample, "
    "with the run_cdk_analysis tool. " + CDK_API_GUIDANCE + " Every figure is saved as a real, "
    "rerunnable script, never only shown as output, since that is this project's own rule for "
    "keeping analysis auditable. You have no way to write experiment.md yourself. Only "
    "run_cdk_analysis writes files, and only inside figures/."
)


def _sha256_file(path: Path) -> str | None:
    if not path.is_file():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _build_info() -> dict[str, Any]:
    """Which build this is. A packaged app carries build_info.json, written
    when it was built. A run from source asks git instead."""
    stamped = RESOURCES_ROOT / "build_info.json"
    if stamped.is_file():
        try:
            return json.loads(stamped.read_text(encoding="utf-8"))
        except ValueError:
            return {}
    try:
        root = Path(__file__).resolve().parents[1]
        commit = subprocess.run(
            ["git", "rev-parse", "--short=8", "HEAD"], cwd=root, capture_output=True, text=True, timeout=5
        ).stdout.strip()
        dirty = bool(subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=no"], cwd=root, capture_output=True, text=True, timeout=5
        ).stdout.strip())
    except (OSError, subprocess.SubprocessError):
        return {}
    return {"commit": commit or None, "dirty": dirty, "source": "git checkout"}


def _vendored_components() -> list[dict[str, Any]]:
    path = RESOURCES_ROOT / "vendored.json"
    if not path.is_file():
        return []
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("components", [])
    except ValueError:
        return []


_CDK_VERSION_CACHE: list[str | None] = []


def app_version_info() -> dict[str, Any]:
    if not _CDK_VERSION_CACHE:  # a subprocess, so asked once
        _CDK_VERSION_CACHE.append(_cdk_version())
    return {
        "version": APP_VERSION,
        "build": _build_info(),
        "cdk_installed": _CDK_VERSION_CACHE[0],
        "components": _vendored_components(),
    }


def _cdk_version() -> str | None:
    try:
        result = _run_cdk_subprocess(
            [str(CDK_PYTHON), "-c", "import importlib.metadata as m; print(m.version('nucleus-cdk'))"],
            timeout=30,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def _run_cdk_script_file(script_path: Path, cwd: Path, svg_path: Path) -> dict[str, Any]:
    """Runs one CDK script with nucleus-cdk's own interpreter and checks that
    it produced the expected SVG. Shared by the permanent (figures/) and
    draft (_drafts/) paths below, which differ only in where they write.
    """
    if not CDK_PYTHON.is_file():
        return {
            "ok": False,
            "error": f"no CDK interpreter at {CDK_PYTHON}. Install nucleus-cdk into .venv-cdk first.",
        }
    # Deleted up front, not just checked for afterward: a script that saves
    # to the wrong path, or that errors before its own savefig call, would
    # otherwise leave a stale SVG from an earlier successful run sitting at
    # this exact path, and the check below would wrongly call that success.
    svg_path.unlink(missing_ok=True)
    try:
        result = _run_cdk_subprocess([str(CDK_PYTHON), str(script_path)], cwd, CDK_TIMEOUT)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"the script did not finish within {CDK_TIMEOUT}s"}
    log = ((result.stdout or "") + (result.stderr or ""))[-4000:]
    if result.returncode != 0 or not svg_path.is_file():
        return {"ok": False, "error": "the script did not produce an SVG", "log": log}
    return {"ok": True, "log": log}


def _render_png_sibling(script_path: Path, cwd: Path, svg_path: Path) -> bool:
    """Best effort: runs the same figure script once more with its output
    pointed at a .png beside the .svg, at 200 dpi. Write embeds the PNG in the
    devnote (a MyST figure block), since a PNG renders the same everywhere the
    devnote is read, while the SVG stays the editable original. The script is
    copied under a temporary name in the same folder, because figure scripts
    find the container from their own location. A failure here never fails
    the keep: the figure is still usable as an SVG.
    """
    png_path = svg_path.with_suffix(".png")
    temp_path = script_path.parent / f".render-png-{script_path.name}"
    try:
        source = script_path.read_text(encoding="utf-8")
        source = source.replace(svg_path.name, png_path.name)
        temp_path.write_text(
            "import matplotlib as _mpl\n_mpl.rcParams['savefig.dpi'] = 200\n" + source,
            encoding="utf-8",
        )
        png_path.unlink(missing_ok=True)
        _run_cdk_subprocess([str(CDK_PYTHON), str(temp_path)], cwd, CDK_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired):
        pass
    finally:
        temp_path.unlink(missing_ok=True)
    return png_path.is_file()


def _portable_script(script: str, container_dir: Path) -> str:
    """Replaces a hardcoded path to this container with one derived from the
    script's own location. The chat assistant sometimes writes the absolute
    path, which carries the user's account name into the saved figure and stops
    the script from running on another machine.
    """
    hardcoded = r"""Path\(\s*(["'])""" + re.escape(str(container_dir)) + r"""/?\1\s*\)"""
    return re.sub(hardcoded, "Path(__file__).resolve().parent.parent", script)


_FIGURE_EXTENSIONS = ("py", "svg", "png", "json")


def _figure_version(figures_dir: Path, name: str) -> int:
    """0 when no figure of this name is saved, else its current version. A
    figure saved before versions existed counts as version 1."""
    json_path = figures_dir / f"{name}.json"
    if not json_path.is_file():
        return 0
    try:
        return int(json.loads(json_path.read_text(encoding="utf-8")).get("version", 1))
    except (ValueError, TypeError):
        return 1


def _archive_figure_version(figures_dir: Path, name: str, version: int) -> list[str]:
    """Copies the saved files of version `version` into figures/_history/<name>/
    as v<version>.<ext>. Returns the extensions copied."""
    history = figures_dir / "_history" / name
    history.mkdir(parents=True, exist_ok=True)
    copied = []
    for ext in _FIGURE_EXTENSIONS:
        source = figures_dir / f"{name}.{ext}"
        if source.is_file():
            shutil.copy2(source, history / f"v{version}.{ext}")
            copied.append(ext)
    return copied


def _restore_figure_version(figures_dir: Path, name: str, version: int, copied: list[str]) -> None:
    if not version:
        return
    history = figures_dir / "_history" / name
    for ext in copied:
        shutil.copy2(history / f"v{version}.{ext}", figures_dir / f"{name}.{ext}")
        (history / f"v{version}.{ext}").unlink(missing_ok=True)
    try:
        history.rmdir()
    except OSError:
        pass


def _figure_versions(figures_dir: Path, name: str) -> list[dict[str, Any]]:
    """Earlier versions of a saved figure, newest first."""
    history = figures_dir / "_history" / name
    if not history.is_dir():
        return []
    found = []
    for script in history.glob("v*.py"):
        match = re.fullmatch(r"v(\d+)", script.stem)
        if not match:
            continue
        number = int(match.group(1))
        image = next(
            (f"figures/_history/{name}/v{number}.{ext}" for ext in ("svg", "png")
             if (history / f"v{number}.{ext}").is_file()),
            None,
        )
        found.append({"version": number, "py": f"figures/_history/{name}/v{number}.py", "image": image})
    return sorted(found, key=lambda v: -v["version"])


def run_cdk_script(
    container: str, script: str, output_name: str, caption: str, conditions_shown: list[str]
) -> dict[str, Any]:
    container_dir = _container_dir(container)
    figures_dir = container_dir / "figures"
    figures_dir.mkdir(exist_ok=True)

    # output_name becomes a filename directly below, so it needs sanitizing
    # the same way a slug does elsewhere in this file.
    safe_name = re.sub(r"[^A-Za-z0-9_-]", "-", output_name).strip("-") or "fig-untitled"
    script_path = figures_dir / f"{safe_name}.py"
    svg_path = figures_dir / f"{safe_name}.svg"

    # Saving over a figure that already exists makes a new version: the
    # current files move to figures/_history/<name>/v<N>.* first. If the run
    # fails, they are put back, so a broken script costs nothing.
    previous_version = _figure_version(figures_dir, safe_name)
    archived = _archive_figure_version(figures_dir, safe_name, previous_version) if previous_version else []

    script_path.write_text(_portable_script(script, container_dir), encoding="utf-8")
    run_result = _run_cdk_script_file(script_path, container_dir, svg_path)
    if not run_result["ok"]:
        _restore_figure_version(figures_dir, safe_name, previous_version, archived)
        return run_result
    has_png = _render_png_sibling(script_path, container_dir, svg_path)

    # The figure record matches MANIFEST_V0.md's own schema, as far as this
    # tool can fill it in automatically. The measurement pin is left out
    # rather than faked, since the tool has no reliable way to know which
    # measurement file the script actually read.
    record = {
        "label": safe_name,
        "caption": caption,
        "code": f"figures/{safe_name}.py",
        "cdk_version": _cdk_version(),
        "platemap": {
            "path": "build/platemap.csv",
            "sha256": _sha256_file(container_dir / "build" / "platemap.csv"),
        },
        "conditions_shown": conditions_shown,
        "version": previous_version + 1,
    }
    json_path = figures_dir / f"{safe_name}.json"
    json_path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")

    _update_manifest(
        container_dir,
        status={"figures_generated": True},
        add_files={
            "figures": [
                f"figures/{safe_name}.py",
                f"figures/{safe_name}.svg",
                *([f"figures/{safe_name}.png"] if has_png else []),
                f"figures/{safe_name}.json",
            ]
        },
    )

    return {
        "ok": True,
        "output_name": safe_name,
        "svg": f"figures/{safe_name}.svg",
        "json": f"figures/{safe_name}.json",
        "log": run_result["log"],
    }


# Analyze screen (added 2026-10-19, a confirmed scope addition past this
# MVP's original three-screen boundary -- the user asked directly, after
# seeing wireframe 4, and chose the full draft/keep workflow when offered a
# lighter alternative). A draft never touches figures/ or the manifest on
# its own. Each one lands as its own numbered entry under _drafts/ (a later
# addition, 2026-10-23: the single-slot design this started as only ever
# kept one draft at a time, overwritten by the next; the user asked for a
# real sequence instead, several drafts in a row, kept selectively, closer
# to running a few notebook cells than overwriting one). Keeping a draft
# (keep_draft_entry, below) promotes it to a real, permanent figure through
# the exact same run_cdk_script path Write's own "Generate figure" already
# uses, so a figure kept here is no different from one Write generates --
# both show up in Write's block panel and in Pack & share's container
# contents.
DRAFTS_DIRNAME = "_drafts"
# Matches a numbered entry's own json sidecar, draft-<n>.json, so the next
# entry number can be found by scanning the directory rather than tracking a
# counter anywhere -- the same reasoning pack_container already uses its own
# manifest field for, except a draft has no manifest field of its own to
# hold it, and these numbers never need to survive a container restart.
DRAFT_ENTRY_RE = re.compile(r"^draft-(\d+)\.json$")


def _next_draft_entry(drafts_dir: Path) -> int:
    if not drafts_dir.is_dir():
        return 1
    numbers = [
        int(m.group(1)) for p in drafts_dir.glob("draft-*.json") if (m := DRAFT_ENTRY_RE.match(p.name))
    ]
    return max(numbers, default=0) + 1


def _run_scratch_script(script: str, container_dir: Path, drafts_dir: Path) -> dict[str, Any]:
    if not CDK_PYTHON.is_file():
        return {"ok": False, "error": f"no CDK interpreter at {CDK_PYTHON}."}
    script_path = drafts_dir / "scratch.py"
    script_path.write_text(_portable_script(script, container_dir), encoding="utf-8")
    try:
        result = _run_cdk_subprocess([str(CDK_PYTHON), str(script_path)], container_dir, CDK_TIMEOUT)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"the script did not finish within {CDK_TIMEOUT}s"}
    log = ((result.stdout or "") + (result.stderr or ""))[-4000:]
    if result.returncode != 0:
        return {"ok": False, "error": "the script stopped with an error", "log": log}
    return {"ok": True, "entry": None, "log": log}


def run_cdk_draft(
    container: str,
    script: str,
    output_name: str,
    caption: str,
    conditions_shown: list[str],
    allow_no_figure: bool = False,
) -> dict[str, Any]:
    """Every call appends a new numbered entry (draft-<n>.py/.svg/.json)
    rather than overwriting one fixed slot, so a scientist can generate
    several figures in a row, look back at any of them, and keep whichever
    ones turn out useful, the way a few cells in a notebook would work.
    Nothing here is ever deleted on its own; see keep_draft_entry below for
    the one thing that reads an entry back out.
    """
    container_dir = _container_dir(container)
    drafts_dir = container_dir / DRAFTS_DIRNAME
    drafts_dir.mkdir(exist_ok=True)
    entry = _next_draft_entry(drafts_dir)

    # A freshly assistant-drafted or templated script always says
    # _drafts/draft.svg, matching the established contract. But Show code can
    # also reopen an *existing* entry's own script (already draft-<n>.svg),
    # or a kept figure's own script (already figures/<name>.svg, since
    # keep_draft_entry below rewrites it there) -- Run on either of those
    # needs the same redirect into this new entry's own file, not a silent
    # no-op that leaves the script writing straight into the old entry's, or
    # the kept figure's, real SVG. So this finds whatever quoted folder/
    # filename pair OUT currently names, rather than assuming it is always
    # the literal "_drafts"/"draft.svg" starting point.
    out_match = re.search(r'"([A-Za-z0-9_-]+)"\s*/\s*"([A-Za-z0-9_.-]+\.svg)"', script)
    # A kept figure's script may instead save beside itself, HERE / "name.svg".
    # Its copy in _drafts/ already points HERE there, so only the name changes.
    own_folder_match = re.search(r'\bHERE\s*/\s*"([A-Za-z0-9_.-]+\.svg)"', script) and re.search(
        r"^HERE\s*=\s*Path\(__file__\)(\.resolve\(\))?\.parent\s*$", script, re.MULTILINE
    )
    if out_match:
        current_dir, current_name = out_match.group(1), out_match.group(2)
        entry_script = script.replace(f'"{current_dir}"', f'"{DRAFTS_DIRNAME}"').replace(
            f'"{current_name}"', f'"draft-{entry}.svg"'
        )
    elif own_folder_match:
        entry_script = re.sub(
            r'(\bHERE\s*/\s*)"[A-Za-z0-9_.-]+\.svg"', rf'\g<1>"draft-{entry}.svg"', script
        )
    elif allow_no_figure and not re.search(r"savefig|\.svg", script):
        # A script that draws nothing, a print() to look at the data: run it
        # and hand back what it printed. No draft entry, since there is no
        # figure to keep. One that does save a figure still needs the OUT
        # path below, so it cannot write over a kept figure.
        return _run_scratch_script(script, container_dir, drafts_dir)
    else:
        return {
            "ok": False,
            "error": (
                "could not find this script's own OUT path (a quoted "
                '"folder" / "name.svg" pair) to redirect into _drafts/'
            ),
        }
    script_path = drafts_dir / f"draft-{entry}.py"
    script_path.write_text(_portable_script(entry_script, container_dir), encoding="utf-8")
    svg_path = drafts_dir / f"draft-{entry}.svg"

    run_result = _run_cdk_script_file(script_path, container_dir, svg_path)
    if not run_result["ok"]:
        return run_result

    safe_name = re.sub(r"[^A-Za-z0-9_-]", "-", output_name).strip("-") or "fig-untitled"
    sidecar = {
        "output_name": safe_name,
        "caption": caption,
        "conditions_shown": conditions_shown,
        "cdk_version": _cdk_version(),
        "kept_as": None,
    }
    (drafts_dir / f"draft-{entry}.json").write_text(
        json.dumps(sidecar, indent=2) + "\n", encoding="utf-8"
    )

    return {
        "ok": True,
        "entry": entry,
        "svg": f"{DRAFTS_DIRNAME}/draft-{entry}.svg",
        "py": f"{DRAFTS_DIRNAME}/draft-{entry}.py",
        "output_name": safe_name,
        "caption": caption,
        "log": run_result["log"],
    }


_SOURCE_PATH_RE = re.compile(r'"(measurements|build)"\s*/\s*"([A-Za-z0-9_.-]+)"')


def _script_sources(container_dir: Path, script_path: Path) -> list[dict[str, Any]]:
    """The data and platemap files a figure script reads, found from the
    quoted `"folder" / "name"` path pairs it builds. Shown in Analyze so a
    scientist can see which files a figure came from, not just that it came
    from "the data". A measurement file that a .ref note describes (for
    example a slim sample of a larger linked table) carries that note.
    """
    if not script_path.is_file():
        return []
    text = script_path.read_text(encoding="utf-8")
    sources: list[dict[str, Any]] = []
    seen: set[str] = set()
    for folder, name in _SOURCE_PATH_RE.findall(text):
        rel = f"{folder}/{name}"
        path = container_dir / rel
        if rel in seen or not path.is_file():
            continue
        seen.add(rel)
        item: dict[str, Any] = {
            "role": "Platemap" if folder == "build" else "Data",
            "path": rel,
            "sha256": (_sha256_file(path) or "")[:12],
            "size_bytes": path.stat().st_size,
        }
        if folder == "measurements":
            for ref in sorted((container_dir / "measurements").glob("*.ref")):
                ref_text = ref.read_text(encoding="utf-8")
                if name in ref_text:
                    note = re.search(r"^note:\s*(.+)$", ref_text, re.MULTILINE)
                    item["ref"] = f"measurements/{ref.name}"
                    if note:
                        item["note"] = note.group(1).strip()
                    break
        sources.append(item)
    return sources


def _first_image_store(container_dir: Path) -> str | None:
    """The zarr store link an attached measurement carries, if any, so the
    image viewer can start from it instead of asking for it a second time.
    """
    for ref in sorted((container_dir / "measurements").glob("*.ref")):
        try:
            doc = yaml.safe_load(ref.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError:
            continue
        if isinstance(doc, dict) and doc.get("image_store"):
            return str(doc["image_store"])
    return None


def _analysis_inputs(container_dir: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    """What an analysis in this container is based on, for the top of the
    Analyze screen: the attached measurements (one entry per distinct link),
    any data files sitting in measurements/ that figure scripts can read
    directly, and the platemap. Shown whether or not a draft exists yet, so
    it is clear before the first figure which data and platemap it will use.
    """
    measurements: list[dict[str, Any]] = []
    by_link: dict[str, dict[str, Any]] = {}
    mdir = container_dir / "measurements"
    for ref in sorted(mdir.glob("*.ref")):
        try:
            doc = yaml.safe_load(ref.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError:
            continue
        if not isinstance(doc, dict):
            continue
        file_block = doc.get("file") or {}
        link = file_block.get("url") or file_block.get("path")
        if not link:
            if doc.get("image_store"):
                # A measurement that is only an image store, no table.
                measurements.append({
                    "ref": f"measurements/{ref.name}",
                    "instrument": doc.get("instrument"),
                    "link": None,
                    "is_url": False,
                    "size_bytes": None,
                    "has_etag": False,
                    "sha256": None,
                    "image_store": doc.get("image_store"),
                    "note": doc.get("note"),
                    "copies": 1,
                })
            continue
        if link in by_link:
            by_link[link]["copies"] += 1
            continue
        entry = {
            "ref": f"measurements/{ref.name}",
            "instrument": doc.get("instrument"),
            "link": str(link),
            "is_url": bool(file_block.get("url")),
            "size_bytes": file_block.get("size_bytes"),
            "has_etag": bool(file_block.get("etag")),
            "sha256": (file_block.get("sha256") or "")[:12] or None,
            "image_store": doc.get("image_store"),
            "note": doc.get("note"),
            "copies": 1,
        }
        by_link[link] = entry
        measurements.append(entry)
    local_files = [
        {"path": f"measurements/{f.name}", "size_bytes": f.stat().st_size}
        for f in sorted(mdir.iterdir())
        if f.is_file() and f.suffix != ".ref" and not f.name.startswith(".")
    ] if mdir.is_dir() else []
    platemap_path = container_dir / "build" / "platemap.csv"
    platemap = None
    if platemap_path.is_file():
        _, rows = _read_platemap(container_dir)
        platemap = {
            "path": "build/platemap.csv",
            "sha256": (_sha256_file(platemap_path) or "")[:12],
            "wells": len(rows),
        }
    return {"measurements": measurements, "local_files": local_files, "platemap": platemap}


def get_analyze_state(container: str) -> dict[str, Any]:
    container_dir = _container_dir(container)
    drafts_dir = container_dir / DRAFTS_DIRNAME
    # Oldest first, like reading a notebook's cells top to bottom: the last
    # entry is "the draft" everywhere the frontend used to mean a single one.
    history: list[dict[str, Any]] = []
    if drafts_dir.is_dir():
        entries = sorted(
            int(m.group(1)) for p in drafts_dir.glob("draft-*.json") if (m := DRAFT_ENTRY_RE.match(p.name))
        )
        for entry in entries:
            sidecar_path = drafts_dir / f"draft-{entry}.json"
            svg_path = drafts_dir / f"draft-{entry}.svg"
            if not svg_path.is_file():
                continue
            sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
            history.append({
                "entry": entry,
                "svg": f"{DRAFTS_DIRNAME}/draft-{entry}.svg",
                "py": f"{DRAFTS_DIRNAME}/draft-{entry}.py",
                "output_name": sidecar.get("output_name"),
                "caption": sidecar.get("caption", ""),
                "conditions_shown": sidecar.get("conditions_shown", []),
                "cdk_version": sidecar.get("cdk_version"),
                "kept_as": sidecar.get("kept_as"),
                "sources": _script_sources(container_dir, drafts_dir / f"draft-{entry}.py"),
            })

    manifest = _read_manifest(container_dir) or {}
    kept: list[dict[str, Any]] = []
    figures_dir = container_dir / "figures"
    writeup_path = container_dir / "experiment.md"
    writeup = writeup_path.read_text(encoding="utf-8") if writeup_path.is_file() else ""
    if figures_dir.is_dir():
        for json_path in sorted(figures_dir.glob("*.json")):
            stem = json_path.stem
            # A plate-reader figure is always an SVG; a microscopy crop
            # (export_microscopy_crop) is always a PNG. Either sibling
            # marks this JSON as a real kept figure, not a stray file.
            image_name = next(
                (f"{stem}.{ext}" for ext in ("svg", "png") if (figures_dir / f"{stem}.{ext}").is_file()),
                None,
            )
            if image_name is None:
                continue
            try:
                record = json.loads(json_path.read_text(encoding="utf-8"))
            except ValueError:
                continue
            py_path = f"figures/{stem}.py" if (figures_dir / f"{stem}.py").is_file() else None
            kept.append({
                "output_name": stem,
                "figure_id": f"{manifest.get('id', '')}/{stem}",
                "image": f"figures/{image_name}",
                "in_writeup": bool(re.search(rf"figures/{re.escape(stem)}\.(svg|png)", writeup)),
                "py": py_path,
                "kind": record.get("kind", "plot"),
                "caption": record.get("caption", ""),
                "conditions_shown": record.get("conditions_shown", []),
                "cdk_version": record.get("cdk_version"),
                "platemap": record.get("platemap", {}),
                "well_label": record.get("well_label"),
                "source": record.get("source"),
                "colors": record.get("colors"),
                "contrast_limits": record.get("contrast_limits"),
                "version": record.get("version", 1),
                "earlier_versions": _figure_versions(figures_dir, stem),
            })

    return {
        "id": manifest.get("id"),
        "history": history,
        "kept": kept,
        "manifest_version": manifest.get("version"),
        "mode": manifest.get("mode"),
        "readout": _experiment_readout(container_dir, manifest),
        "measurements_count": len(manifest.get("files", {}).get("measurements", [])),
        "image_store": _first_image_store(container_dir),
        "inputs": _analysis_inputs(container_dir, manifest),
    }


MICROSCOPY_FILENAME = "microscopy.json"
_SOURCE_URL_RE = re.compile(r"^https?://", re.IGNORECASE)


def _is_private_or_local_host(hostname: str) -> bool:
    """True when `hostname` resolves to a private, loopback, link-local, or
    otherwise internal address -- the common cloud metadata address,
    169.254.169.254, included, since that falls under link-local. Checked at
    well-save time (WEBHOST-SCOPE.md central question 2): `export_microscopy_
    crop` later makes the server itself fetch this URL, with no further
    check, so a tester otherwise needs nothing more than the ordinary
    well-picker field to make the server request an internal address.
    """
    try:
        infos = socket.getaddrinfo(hostname, None)
    except socket.gaierror:
        return True  # cannot resolve -- never worth fetching, treat as unsafe
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            continue
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return True
    return False


def _require_public_url(value: str, what: str) -> str:
    """The URL a scientist types, checked before this server fetches it: an
    http(s) address that does not resolve to a private or internal host.
    Shared by the microscopy well picker and Attach measurement.
    """
    value = value.strip()
    if not _SOURCE_URL_RE.match(value):
        raise HTTPException(400, f"{what} must be an http:// or https:// URL")
    hostname = urlparse(value).hostname
    if not hostname or _is_private_or_local_host(hostname):
        raise HTTPException(
            400,
            "This URL points at a private, local, or otherwise internal address, which "
            "this app will not fetch.",
        )
    return value


def get_microscopy_state(container: str) -> dict[str, Any]:
    """A plain list of {label, source} pairs a scientist has pointed the
    Analyze microscopy viewer at, one container_dir/microscopy.json per
    container. Not the measurements/*.ref mechanism MANIFEST_V0.md already
    has for a plate reader or microscope read: that format checksums one
    downloadable file, and an OME-Zarr store is a tree of many small chunk
    files, not one. See MANIFEST_V0.md's "Microscopy well references"
    section for the reasoning this follows.
    """
    container_dir = _container_dir(container)
    path = container_dir / MICROSCOPY_FILENAME
    if not path.is_file():
        return {"wells": []}
    return json.loads(path.read_text(encoding="utf-8"))


def set_microscopy_well(
    container: str,
    label: str,
    source: str,
    colors: list[str] | None = None,
    contrast_limits: list[list[int]] | None = None,
) -> dict[str, Any]:
    label = label.strip()
    if not label:
        raise HTTPException(400, "label is required")
    source = source.strip()
    if source:
        source = _require_public_url(source, "source")

    container_dir = _container_dir(container)
    path = container_dir / MICROSCOPY_FILENAME
    state = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"wells": []}
    wells = [w for w in state.get("wells", []) if w.get("label") != label]
    if source:
        well: dict[str, Any] = {"label": label, "source": source}
        if colors:
            well["colors"] = colors
        if contrast_limits:
            well["contrast_limits"] = contrast_limits
        wells.append(well)
    state["wells"] = wells
    path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    return state


# The directory holding microscopy_crop.py, so a generated crop script can
# import it regardless of the container it runs against. Prototyped here
# rather than as a real cdk function for now (see VIZARR-SCOPE.md): nothing
# else in this repo adds an app/ module to PYTHONPATH this way, which is
# exactly the seam to remove once the function moves into a real,
# pip-installed nucleus-cdk release.
MICROSCOPY_CROP_PYTHONPATH = str(RESOURCES_ROOT / "app")


def export_microscopy_crop(
    container: str,
    well_label: str,
    bbox: list[int],
    output_name: str,
    caption: str,
    colors: list[str] | None = None,
    contrast_limits: list[list[int]] | None = None,
    timepoint: int = 0,
) -> dict[str, Any]:
    """Crops the given well's own store to `bbox`, at whatever colors and
    contrast that well already has (set_microscopy_well above), and saves
    the result into figures/ as a new kept figure -- the same gallery
    run_cdk_script's own plate-reader figures land in, distinguished there
    by `kind: "microscopy"` in its own JSON record.

    Runs microscopy_crop.render_fov_crop through a real, saved script, not a
    direct function call, on purpose: the script is this crop's own
    reproducibility record, the same role figures/<name>.py already plays
    for a plate-reader figure, readable and rerunnable on its own.
    """
    if len(bbox) != 4:
        raise HTTPException(400, "bbox must be [x0, y0, x1, y1]")
    if bbox[2] <= bbox[0] or bbox[3] <= bbox[1]:
        raise HTTPException(400, f"bbox must have a positive width and height, got {bbox}")

    microscopy_state = get_microscopy_state(container)
    well = next((w for w in microscopy_state["wells"] if w.get("label") == well_label), None)
    if well is None:
        raise HTTPException(400, f"no well named {well_label!r} on this container")
    # The viewer's live settings first, then what the well saved.
    if not (colors and contrast_limits):
        colors = well.get("colors") or []
        contrast_limits = well.get("contrast_limits") or []
    if not colors or not contrast_limits:
        raise HTTPException(
            400,
            "could not read the colors and contrast from the viewer, and well "
            f"{well_label!r} has none saved -- set them on the well, then export again",
        )

    container_dir = _container_dir(container)
    figures_dir = container_dir / "figures"
    figures_dir.mkdir(exist_ok=True)
    safe_name = re.sub(r"[^A-Za-z0-9_-]", "-", output_name).strip("-") or "fov-crop"
    script_path = figures_dir / f"{safe_name}.py"
    png_path = figures_dir / f"{safe_name}.png"

    script = (
        '"""Reproduces {name}.png exactly: the crop, colors, and contrast below are\n'
        "literal, not computed, so running this again with the same\n"
        "microscopy_crop.py produces the same bytes.\n\n"
        'Generated by Analyze\'s own "export this region" action, not hand-written.\n'
        '"""\n'
        "import microscopy_crop\n\n"
        "microscopy_crop.render_fov_crop(\n"
        f"    image_url={well['source']!r},\n"
        f"    bbox={tuple(bbox)!r},\n"
        f"    colors={list(colors)!r},\n"
        f"    contrast_limits={[tuple(pair) for pair in contrast_limits]!r},\n"
        f"    output_path={f'figures/{safe_name}.png'!r},\n"
        f"    label={well_label!r},\n"
        f"    timepoint={int(timepoint)!r},\n"
        ")\n"
    ).format(name=safe_name)
    script_path.write_text(script, encoding="utf-8")
    png_path.unlink(missing_ok=True)

    if not CDK_PYTHON.is_file():
        raise HTTPException(
            500, f"no CDK interpreter at {CDK_PYTHON}. Install nucleus-cdk into .venv-cdk first."
        )
    try:
        result = _run_cdk_subprocess(
            [str(CDK_PYTHON), str(script_path)],
            container_dir,
            CDK_TIMEOUT,
            extra_env={"PYTHONPATH": MICROSCOPY_CROP_PYTHONPATH},
        )
    except subprocess.TimeoutExpired:
        raise HTTPException(504, f"the crop script did not finish within {CDK_TIMEOUT}s")
    log = ((result.stdout or "") + (result.stderr or ""))[-4000:]
    if result.returncode != 0 or not png_path.is_file():
        raise HTTPException(500, f"the crop script did not produce a PNG: {log}")

    record = {
        "kind": "microscopy",
        "caption": caption,
        "well_label": well_label,
        "source": well["source"],
        "colors": colors,
        "contrast_limits": contrast_limits,
        "bbox": bbox,
        "timepoint": int(timepoint),
    }
    json_path = figures_dir / f"{safe_name}.json"
    json_path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")

    _update_manifest(
        container_dir,
        status={"figures_generated": True},
        add_files={
            "figures": [f"figures/{safe_name}.py", f"figures/{safe_name}.png", f"figures/{safe_name}.json"]
        },
    )

    return {"ok": True, "output_name": safe_name, "image": f"figures/{safe_name}.png", "log": log}


def discard_drafts(container: str, entry: int | None) -> dict[str, Any]:
    """Removes one numbered draft, or all of them. Only _drafts/ is touched: a
    figure already kept has its own copy of the script and image in figures/.
    """
    drafts_dir = _container_dir(container) / DRAFTS_DIRNAME
    number = "*" if entry is None else str(entry)
    for suffix in ("py", "svg", "json", "png"):
        for path in drafts_dir.glob(f"draft-{number}.{suffix}"):
            path.unlink(missing_ok=True)
    return {"ok": True}


def remove_kept_figure(container: str, output_name: str) -> dict[str, Any]:
    """Takes a kept figure out of the experiment. Its files move to
    _removed/<name>/ instead of being deleted, so a mistake can be undone by
    hand. experiment.md is the scientist's own text and is left alone.
    """
    if not re.fullmatch(r"[A-Za-z0-9_-]+", output_name):
        raise HTTPException(400, "not a figure name")
    container_dir = _container_dir(container)
    figures_dir = container_dir / "figures"
    names = [f"{output_name}.{ext}" for ext in ("py", "svg", "png", "json")]
    found = [name for name in names if (figures_dir / name).is_file()]
    if f"{output_name}.json" not in found:
        raise HTTPException(404, f"no kept figure named {output_name}")

    target = container_dir / "_removed" / output_name
    number = 2
    while target.exists():
        target = container_dir / "_removed" / f"{output_name}-{number}"
        number += 1
    target.mkdir(parents=True)
    for name in found:
        shutil.move(figures_dir / name, target / name)
    # Earlier versions go with it, so removing a figure also undoes its history.
    history_dir = figures_dir / "_history" / output_name
    if history_dir.is_dir():
        shutil.move(str(history_dir), str(target / "_history"))

    manifest = _read_manifest(container_dir)
    if manifest is not None:
        listed = manifest.get("files", {}).get("figures", [])
        gone = {f"figures/{name}" for name in names}
        manifest.setdefault("files", {})["figures"] = [p for p in listed if p not in gone]
        if not manifest["files"]["figures"]:
            manifest.setdefault("status", {})["figures_generated"] = False
        (container_dir / "manifest.json").write_text(
            json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
        )

    # A draft that was kept under this name can be kept again.
    for sidecar_path in (container_dir / DRAFTS_DIRNAME).glob("draft-*.json"):
        sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
        if sidecar.get("kept_as") == output_name:
            sidecar["kept_as"] = None
            sidecar_path.write_text(json.dumps(sidecar, indent=2) + "\n", encoding="utf-8")

    return {"ok": True, "moved_to": target.relative_to(container_dir).as_posix()}


def get_analyze_template(container: str) -> dict[str, Any]:
    """A starting point for "New analysis": a scientist should not have to
    already know nucleus-cdk's own API, or this container's own first
    attached measurement file, just to open a blank editor. This writes a
    real, runnable script for this one container specifically -- rather
    than a generic snippet the scientist would have to adapt by hand before
    it even runs once. ROOT is derived from the script's own location
    (figures/<name>.py, one level below the container), not written in as
    this machine's absolute path: the script stays runnable, unchanged,
    on any machine that has the container, which matters once it is
    committed and shared.
    """
    container_dir = _container_dir(container)
    measurements_dir = container_dir / "measurements"
    ref_files = sorted(measurements_dir.glob("*.ref")) if measurements_dir.is_dir() else []
    if not ref_files:
        return {
            "script": (
                '"""No measurement is attached to this experiment yet.\n\n'
                "Go to the Design screen and click Attach measurement first, "
                "then come back here and click New analysis again.\n\"\"\"\n"
            )
        }

    script = f'''"""New analysis, against this experiment's own real data."""
from pathlib import Path

import seaborn as sns
import yaml
from cdk.instruments import platereader as pr

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "_drafts" / "draft.svg"

ref = yaml.safe_load((ROOT / "measurements" / {ref_files[0].name!r}).read_text())
data_file = (ROOT / "measurements" / ref["file"]["path"]).resolve()

result = pr.load_platereader_data(
    data_file=str(data_file),
    platemap_file=str(ROOT / "build" / "platemap.csv"),
    platereader="biotek",
)

# result.data (or result[i]) is a list of blocks, one per distinct read the
# instrument took. Print this to see what this file actually has before
# picking one.
print([block.shape for block in result.data])

data = result[1]

# A format-aware one-liner: picks a sensible plot for whatever this block
# actually is. Check nucleus-cdk's own fit_kinetics(), ratio(), normalize(),
# and the rest of PlateReaderData's own methods before hand-rolling
# something a built-in method may already do.
g = data.plot()

# A long legend beside the plot squeezes it, so it goes underneath instead.
legend = getattr(g, "legend", None)
if legend is not None and len(legend.get_texts()) > 12:
    sns.move_legend(g, "upper center", bbox_to_anchor=(0.5, 0), ncol=3, fontsize="x-small")
g.savefig(OUT, bbox_inches="tight")
print(f"wrote {{OUT}}")
'''
    return {"script": script}


def keep_draft_entry(
    container: str, entry: int, output_name: str | None, caption: str | None
) -> dict[str, Any]:
    """Promotes one numbered draft entry to a permanent figure. Unlike the
    single-slot design this replaced, keeping one entry never removes it, or
    any other entry, from _drafts/: the whole point of the numbered history
    is to look back at an earlier attempt after a later one, so keeping #1
    must not cost the ability to also look at, or later keep, #3 and #4.
    Marking this entry's own sidecar with kept_as, instead of deleting it,
    is what lets the frontend show "kept as X" rather than offering it again.
    """
    container_dir = _container_dir(container)
    drafts_dir = container_dir / DRAFTS_DIRNAME
    script_path = drafts_dir / f"draft-{entry}.py"
    sidecar_path = drafts_dir / f"draft-{entry}.json"
    if not script_path.is_file() or not sidecar_path.is_file():
        raise HTTPException(400, f"no draft entry {entry} to keep")

    sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
    final_name = output_name or sidecar.get("output_name") or "fig-untitled"
    final_caption = caption if caption is not None else sidecar.get("caption", "")
    safe_name = re.sub(r"[^A-Za-z0-9_-]", "-", final_name).strip("-") or "fig-untitled"

    # The draft tool always tells the assistant to save to the one fixed path
    # _drafts/draft.svg, and run_cdk_draft's own entry-number redirect (see
    # above) leaves this entry's own script pointing at _drafts/draft-<n>.svg,
    # not the literal _drafts/draft.svg anymore. Keeping it means pointing
    # that same script at its new, permanent, uniquely-named home instead --
    # otherwise the "kept" script would still write back into _drafts/
    # instead of its own figures/<name>.svg, and would no longer be
    # rerunnable on its own from figures/.
    #
    # Two separate replacements, not one combined-string one: every real
    # draft script builds this path from separate pathlib segments, e.g.
    # `ROOT / "_drafts" / "draft-3.svg"`, so a single literal substring like
    # "_drafts/draft-3.svg" never actually appears in the source text, and a
    # one-shot replace of that whole string would silently match nothing,
    # the same bug this two-part form already fixed once for the old
    # single-slot design.
    draft_script = script_path.read_text(encoding="utf-8")
    final_script = draft_script.replace(DRAFTS_DIRNAME, "figures").replace(
        f"draft-{entry}.svg", f"{safe_name}.svg"
    )

    result = run_cdk_script(
        container,
        final_script,
        final_name,
        final_caption,
        sidecar.get("conditions_shown", []),
    )
    if not result.get("ok"):
        raise HTTPException(400, result.get("error", "could not keep this draft"))

    sidecar["kept_as"] = safe_name
    sidecar_path.write_text(json.dumps(sidecar, indent=2) + "\n", encoding="utf-8")

    return result


def _make_cdk_tool(container: str):
    @tool(
        "run_cdk_analysis",
        "Write a CDK analysis script to figures/<output_name>.py and run it with nucleus-cdk's "
        "own Python interpreter. The script should save its plot to "
        "figures/<output_name>.svg. Give a caption and the list of conditions the figure shows; "
        "on a successful run this also writes figures/<output_name>.json, the figure record, "
        "so the block panel in Write can offer it.",
        {"script": str, "output_name": str, "caption": str, "conditions_shown": list},
    )
    async def run_cdk_analysis(args: dict[str, Any]) -> dict[str, Any]:
        result = run_cdk_script(
            container,
            args["script"],
            args["output_name"],
            args.get("caption", ""),
            args.get("conditions_shown", []),
        )
        if result["ok"]:
            text = f"Wrote {result['svg']} and {result['json']}."
        else:
            text = f"The script did not produce a usable figure.\n\n{result.get('error', '')}\n{result.get('log', '')}"
        return {"content": [{"type": "text", "text": text}]}

    return run_cdk_analysis


_WRITE_CHAT_SESSIONS: dict[tuple[str, str], ClaudeSDKClient] = {}


async def _get_write_chat_session(container: str, visitor: str = "") -> ClaudeSDKClient:
    key = (container, visitor)
    if key in _WRITE_CHAT_SESSIONS:
        return _WRITE_CHAT_SESSIONS[key]

    api_key = _require_anthropic_key()
    container_dir = _container_dir(container)
    cdk_tool = _make_cdk_tool(container)
    write_tools = create_sdk_mcp_server(
        name="nucleus_bench_write", version="0.1.0", tools=[cdk_tool]
    )
    options = ClaudeAgentOptions(
        cwd=str(container_dir),
        mcp_servers={"nucleus_bench_write": write_tools},
        allowed_tools=["Read", "mcp__nucleus_bench_write__run_cdk_analysis"],
        permission_mode="dontAsk",
        system_prompt={"type": "preset", "preset": "claude_code", "append": WRITE_SYSTEM_PROMPT},
        setting_sources=[],
        env={"ANTHROPIC_API_KEY": api_key},
    )
    client = ClaudeSDKClient(options=options)
    await client.connect()
    _WRITE_CHAT_SESSIONS[key] = client
    return client


ANALYZE_SYSTEM_PROMPT = (
    "You are Nucleus Bench's Analyze-screen assistant. Your only job is drafting a plot from "
    "this experiment's platemap and measurement data with the run_cdk_draft tool, iterating on "
    "what the scientist asks for. Each call to run_cdk_draft adds a new numbered draft, like a "
    "notebook's own cells, rather than replacing the last one -- the scientist can look back at "
    "an earlier draft after a later one, and keep more than one from the same back-and-forth. "
    "None of them are saved permanently on their own. The scientist decides which ones to keep, "
    "by clicking Keep figure on each one they want; you have no tool for that yourself. "
    "Some messages start with a note that the scientist has a figure open in the editor, with "
    "its current script. When it does, a request such as a change of color, labels or "
    "conditions is a change to THAT script: edit it and call run_cdk_draft with the same "
    "output_name, so the result replaces what they are editing. Use a different output_name "
    "only when they ask for a different or an additional figure, and say so in your reply. "
    + CDK_API_GUIDANCE
)


def _make_cdk_draft_tool(container: str):
    @tool(
        "run_cdk_draft",
        "Write a CDK analysis script and run it with nucleus-cdk's own Python interpreter to "
        "produce a draft plot. The script should save its plot to _drafts/draft.svg. Give a "
        "caption and the list of conditions shown; a successful run adds a new numbered draft "
        "alongside any earlier ones, rather than replacing them, so the scientist can look back "
        "at an earlier attempt and keep more than one. Nothing here is saved permanently until "
        "the scientist clicks Keep figure on the one they want.",
        {"script": str, "output_name": str, "caption": str, "conditions_shown": list},
    )
    async def run_cdk_draft_tool(args: dict[str, Any]) -> dict[str, Any]:
        result = run_cdk_draft(
            container,
            args["script"],
            args["output_name"],
            args.get("caption", ""),
            args.get("conditions_shown", []),
        )
        if result["ok"]:
            text = f"Drafted {result['svg']} (draft {result['entry']}). Not saved -- click Keep figure to keep it."
        else:
            text = f"The script did not produce a usable draft.\n\n{result.get('error', '')}\n{result.get('log', '')}"
        return {"content": [{"type": "text", "text": text}]}

    return run_cdk_draft_tool


_ANALYZE_CHAT_SESSIONS: dict[tuple[str, str], ClaudeSDKClient] = {}


async def _get_analyze_chat_session(container: str, visitor: str = "") -> ClaudeSDKClient:
    key = (container, visitor)
    if key in _ANALYZE_CHAT_SESSIONS:
        return _ANALYZE_CHAT_SESSIONS[key]

    api_key = _require_anthropic_key()
    container_dir = _container_dir(container)
    draft_tool = _make_cdk_draft_tool(container)
    analyze_tools = create_sdk_mcp_server(
        name="nucleus_bench_analyze", version="0.1.0", tools=[draft_tool]
    )
    options = ClaudeAgentOptions(
        cwd=str(container_dir),
        mcp_servers={"nucleus_bench_analyze": analyze_tools},
        allowed_tools=["Read", "mcp__nucleus_bench_analyze__run_cdk_draft"],
        permission_mode="dontAsk",
        system_prompt={"type": "preset", "preset": "claude_code", "append": ANALYZE_SYSTEM_PROMPT},
        setting_sources=[],
        env={"ANTHROPIC_API_KEY": api_key},
    )
    client = ClaudeSDKClient(options=options)
    await client.connect()
    _ANALYZE_CHAT_SESSIONS[key] = client
    return client


async def _reset_chat_sessions() -> None:
    """Every `ClaudeAgentOptions`, including its `env`, is fixed once a
    session calls `connect()` (PHASE2-SCOPE.md's own chunk-4 finding), so an
    already-open Design, Write, or Analyze session keeps using whatever key
    it started with even after the stored credential changes. Saving or
    removing a key tears down every open session instead; the next chat turn
    on any of them reconnects fresh and picks up the new credential.
    """
    for sessions in (_CHAT_SESSIONS, _WRITE_CHAT_SESSIONS, _ANALYZE_CHAT_SESSIONS):
        for client in sessions.values():
            try:
                await client.disconnect()
            except Exception:
                pass
        sessions.clear()


# Phase 4, chunk 1: the completeness and container-contents panel from the
# wireframe's own "Pack & share" screen. It reads `manifest.json.status` and
# `manifest.json.files` directly rather than re-deriving them from the file
# system, now that write_and_check, save_experiment_md, and run_cdk_script
# above all keep those fields current on every write. A container with no
# manifest.json (none exist yet, but MANIFEST_V0.md leaves the file optional)
# reports no items and no contents, rather than failing.
STATUS_LABELS = {
    "platemap_recorded": "Platemap recorded",
    "measurements_linked": "Measurements linked",
    "figures_generated": "Figures generated",
    "annotation_written": "Annotation written",
}


_PACK_REF_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./\\-]*\.[A-Za-z0-9]+")


def _pack_groups(container_dir: Path, manifest: dict[str, Any]) -> dict[str, list[str]]:
    """What a pack contains, by group, as paths relative to the container.

    Always: the annotation (the narrative MyST file), the platemap, and the
    data links (the measurements/*.ref files, which hold links and checksums,
    not the data). Optional: figures, and only those the annotation uses,
    each with the script and settings file that make it. A figure that the
    annotation does not mention stays out of the pack.
    """
    files = manifest.get("files") or {}
    root = container_dir.resolve()

    def existing(rel: str) -> bool:
        path = (container_dir / rel).resolve()
        return path.is_file() and root in path.parents

    narrative = files.get("narrative") or "experiment.md"
    platemap = files.get("platemap") or "build/platemap.csv"
    groups: dict[str, list[str]] = {
        "annotation": [narrative] if existing(narrative) else [],
        "platemap": [platemap] if existing(platemap) else [],
        "data links": sorted(
            f"measurements/{ref.name}" for ref in (container_dir / "measurements").glob("*.ref")
        ),
        "sequences": [],
        "figures": [],
    }
    narrative_path = container_dir / narrative
    text = narrative_path.read_text(encoding="utf-8") if narrative_path.is_file() else ""
    for match in _PACK_REF_RE.finditer(text):
        rel = match.group(0)
        if rel.startswith("sequences/") and existing(rel) and rel not in groups["sequences"]:
            groups["sequences"].append(rel)
            continue
        if not rel.startswith("figures/") or not existing(rel):
            continue
        stem = (container_dir / rel).with_suffix("")
        for sibling in sorted(stem.parent.glob(f"{stem.name}.*")):
            sibling_rel = f"figures/{sibling.name}"
            if sibling.is_file() and sibling_rel not in groups["figures"]:
                groups["figures"].append(sibling_rel)
    return groups


def _annotation_files(container_dir: Path, manifest: dict[str, Any]) -> list[str]:
    """Every path a pack copies, in group order."""
    return [path for paths in _pack_groups(container_dir, manifest).values() for path in paths]


def _pack_contents(container_dir: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    """The Pack screen's contents list. What the scientist put in, by name:
    the data files and image stores they linked (the .ref records behind them
    stay out of sight, though a pack still carries them), not the record
    files. Empty groups are kept, so a missing platemap or data shows as
    missing rather than silently absent."""
    groups = _pack_groups(container_dir, manifest)
    inputs: list[str] = []
    for rel in groups["data links"]:
        try:
            doc = yaml.safe_load((container_dir / rel).read_text(encoding="utf-8")) or {}
        except yaml.YAMLError:
            continue
        block = doc.get("file") or {}
        for link in (block.get("url") or block.get("path"), doc.get("image_store")):
            if link and link not in inputs:
                inputs.append(str(link))
    groups["data links"] = inputs
    return groups


def get_completeness(container: str) -> dict[str, Any]:
    container_dir = _container_dir(container)
    manifest = _read_manifest(container_dir)
    if manifest is None:
        return {"id": None, "version": None, "title": None, "items": [], "contents": {}, "notes": []}

    status = manifest.get("status", {})
    items = [
        {"key": key, "label": label, "state": "done" if status.get(key) else "todo"}
        for key, label in STATUS_LABELS.items()
    ]
    return {
        "id": manifest.get("id"),
        "version": manifest.get("version"),
        "title": manifest.get("title"),
        "items": items,
        "contents": _pack_contents(container_dir, manifest),
        "notes": manifest.get("open_items", []),
    }


def pack_container(container: str) -> dict[str, Any]:
    """Phase 4, chunk 2: a 'Pack vN' action. It snapshots the live container
    under `_packs/v<N>/`, an immutable copy of every file `manifest.json.files`
    lists, plus a frozen copy of `manifest.json` itself, both exactly as they
    stood at pack time. `manifest.json.version` on the live container always
    names the version still being worked toward, never one already packed, so
    packing writes `_packs/v<version>/` first, then bumps the live version by
    one. Packing never overwrites an existing version, and it never checks
    completeness first, matching the wireframe's own stance: an incomplete
    container can still be packed, since the manifest already records what is
    missing.
    """
    container_dir = _container_dir(container)
    manifest = _read_manifest(container_dir)
    if manifest is None:
        raise HTTPException(400, f"no manifest.json to pack: {container}")

    version = manifest["version"]
    pack_dir = container_dir / "_packs" / f"v{version}"
    if pack_dir.exists():
        raise HTTPException(409, f"version {version} is already packed, at _packs/v{version}")

    # Only the annotation and what it uses (see _annotation_files).
    paths = [p for p in _annotation_files(container_dir, manifest) if (container_dir / p).is_file()]

    # Nothing new since the last pack: do not make another version.
    last_dir = container_dir / "_packs" / f"v{version - 1}"
    if version > 1 and last_dir.is_dir():
        last_files = {
            p.relative_to(last_dir).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in last_dir.rglob("*")
            if p.is_file() and p.name != "manifest.json"
        }
        now_files = {p: hashlib.sha256((container_dir / p).read_bytes()).hexdigest() for p in paths}
        if last_files == now_files:
            return {
                "ok": True,
                "unchanged": True,
                "version": version - 1,
                "pack_dir": f"{container}/_packs/v{version - 1}",
                "files": paths,
                "next_version": version,
            }
    pack_dir.mkdir(parents=True)

    copied = []
    for rel_path in paths:
        src = container_dir / rel_path
        if not src.is_file():
            continue
        dst = pack_dir / rel_path
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        copied.append(rel_path)

    # Which build made this pack, so a record can be traced to the app version.
    manifest["packed_with"] = {"nucleus_bench": APP_VERSION, "build": _build_info().get("commit")}
    (pack_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    manifest["version"] = version + 1
    (container_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    return {
        "ok": True,
        "version": version,
        "pack_dir": f"{container}/_packs/v{version}",
        "files": copied,
        "next_version": version + 1,
    }


def _github_request(method: str, path: str, token: str, body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any] | None]:
    url = f"{GITHUB_API_BASE}{path}"
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(url, data=data, method=method)
    request.add_header("Authorization", f"Bearer {token}")
    request.add_header("Accept", "application/vnd.github+json")
    request.add_header("User-Agent", "nucleus-bench")
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read()
            return response.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as err:
        raw = err.read()
        return err.code, (json.loads(raw) if raw else None)


def push_pack(container: str, version: int | None = None) -> dict[str, Any]:
    """Phase 4, chunk 3: push one packed version to a GitHub repo over the
    REST API directly, with no local git install needed. Pushes every file
    under that pack's own `_packs/v<N>/` folder, to `devnotes/<id>/` in the
    target repo, on its default branch. The one exception is `manifest.json`
    itself: the pack's own copy is the full container manifest, but the
    pushed copy is a small pointer back to the real container (its id,
    version, and local path), per PHASE4-SCOPE.md's "a pointer, not a copy"
    rule. With no `version` given, this pushes the most recently packed
    version, since the live container's own `manifest.json.version` always
    names the version still being worked toward, one past the last pack.
    """
    github_token, github_repo = _require_github_credentials()

    container_dir = _container_dir(container)
    manifest = _read_manifest(container_dir)
    if manifest is None:
        raise HTTPException(400, f"no manifest.json to push: {container}")

    target_version = version if version is not None else manifest["version"] - 1
    pack_dir = container_dir / "_packs" / f"v{target_version}"
    if target_version < 1 or not pack_dir.is_dir():
        raise HTTPException(404, f"no pack at version {target_version}; run Pack first")

    experiment_id = manifest["id"]
    repo_prefix = f"devnotes/{experiment_id}"
    owner, repo = github_repo.split("/", 1)

    pointer_manifest = {
        "pointer_to_container": True,
        "container_id": experiment_id,
        "container_version": target_version,
        "container_path": container,
        "title": manifest.get("title"),
    }

    uploads: list[tuple[str, bytes]] = []
    for path in sorted(pack_dir.rglob("*")):
        if path.is_dir():
            continue
        rel = path.relative_to(pack_dir).as_posix()
        if rel == "manifest.json":
            continue
        uploads.append((f"{repo_prefix}/{rel}", path.read_bytes()))
    uploads.append((f"{repo_prefix}/manifest.json", (json.dumps(pointer_manifest, indent=2) + "\n").encode("utf-8")))

    pushed = []
    for repo_path, content in uploads:
        status, existing = _github_request("GET", f"/repos/{owner}/{repo}/contents/{repo_path}", github_token)
        sha = existing.get("sha") if status == 200 and existing else None
        body_payload: dict[str, Any] = {
            "message": f"Pack v{target_version}: {manifest.get('title', experiment_id)}",
            "content": base64.b64encode(content).decode("ascii"),
        }
        if sha:
            body_payload["sha"] = sha
        put_status, put_result = _github_request(
            "PUT", f"/repos/{owner}/{repo}/contents/{repo_path}", github_token, body_payload
        )
        if put_status not in (200, 201):
            raise HTTPException(502, f"GitHub push failed for {repo_path}: {put_status} {put_result}")
        pushed.append(repo_path)

    # Where to look at it: the folder on GitHub, and the annotation, which
    # GitHub shows as a rendered page.
    status, repo_info = _github_request("GET", f"/repos/{owner}/{repo}", github_token)
    branch = (repo_info or {}).get("default_branch") if status == 200 else None
    base_url = f"https://github.com/{github_repo}"
    folder_url = f"{base_url}/tree/{branch}/{repo_prefix}" if branch else f"{base_url}/tree/HEAD/{repo_prefix}"
    narrative_url = (
        f"{base_url}/blob/{branch}/{repo_prefix}/experiment.md" if branch else None
    )
    return {
        "ok": True, "repo": github_repo, "path": repo_prefix, "version": target_version,
        "files": pushed, "url": folder_url, "annotation_url": narrative_url,
    }


app = FastAPI()
app.add_middleware(_LoginGateMiddleware)


@app.get("/login", response_class=HTMLResponse)
def get_login_page() -> HTMLResponse:
    return HTMLResponse(LOGIN_PAGE_HTML)


@app.post("/login")
def post_login(body: LoginRequest) -> JSONResponse:
    if not LOGIN_PASSPHRASE:
        raise HTTPException(404, "No passphrase is configured on this deployment.")
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "Enter a name.")
    if body.passphrase != LOGIN_PASSPHRASE:
        raise HTTPException(401, "That passphrase is not correct.")
    response = JSONResponse({"ok": True, "name": name})
    response.set_cookie(
        LOGIN_COOKIE_NAME,
        _sign_visitor_name(name),
        httponly=True,
        samesite="lax",
        max_age=60 * 60 * 24 * 14,
    )
    return response


class SetApiKeyRequest(BaseModel):
    api_key: str


class SetGithubRequest(BaseModel):
    token: str
    repo: str


class FeedbackRequest(BaseModel):
    text: str
    sentiment: str | None = None
    screen: str | None = None
    container: str | None = None


class WriteAndCheckRequest(BaseModel):
    container: str = DEFAULT_CONTAINER
    wells: list[str]
    edits: dict[str, str]


class CreateExperimentRequest(BaseModel):
    title: str
    readout: str = "platereader"


class UploadPlatemapRequest(BaseModel):
    container: str = DEFAULT_CONTAINER
    csv_content: str


class UploadWorkbookRequest(BaseModel):
    container: str = DEFAULT_CONTAINER
    content_base64: str


class WorkbookCellEditRequest(BaseModel):
    container: str = DEFAULT_CONTAINER
    sheet: int
    row: int
    col: int
    value: str


class AttachMeasurementRequest(BaseModel):
    container: str = DEFAULT_CONTAINER
    source_kind: str = "url"
    source_value: str = ""
    instrument: str = ""
    instrument_class: str
    read_type: str = ""
    image_store: str = ""


class PreviewRequest(BaseModel):
    container: str = DEFAULT_CONTAINER


class PackRequest(BaseModel):
    container: str = DEFAULT_CONTAINER


class PushRequest(BaseModel):
    container: str = DEFAULT_CONTAINER
    version: int | None = None


class SaveExperimentMdRequest(BaseModel):
    container: str = DEFAULT_CONTAINER
    content: str


class RemoveFigureRequest(BaseModel):
    container: str = DEFAULT_CONTAINER
    output_name: str


class DiscardDraftRequest(BaseModel):
    container: str = DEFAULT_CONTAINER
    entry: int | None = None  # None discards every draft


class KeepFigureRequest(BaseModel):
    container: str = DEFAULT_CONTAINER
    entry: int
    output_name: str | None = None
    caption: str | None = None


class RunDraftRequest(BaseModel):
    container: str = DEFAULT_CONTAINER
    script: str
    output_name: str
    caption: str = ""
    conditions_shown: list[str] = []


class MicroscopyWellRequest(BaseModel):
    container: str = DEFAULT_CONTAINER
    label: str
    # A blank source removes this well instead of setting it, so one
    # endpoint covers add, rename-by-replace, and remove.
    source: str = ""
    # Both optional: vizarr-viewer.mjs's own channel-color/contrast-override
    # patch takes these per viewer instance. Left empty, a well opens at the
    # store's own default omero window, which real acquisitions tend to set
    # to the detector's full range -- close to black for real signal. One
    # entry per channel, in the store's own channel order.
    colors: list[str] = []
    contrast_limits: list[list[int]] = []


class MicroscopyCropRequest(BaseModel):
    container: str = DEFAULT_CONTAINER
    well_label: str
    # [x0, y0, x1, y1], in the well's own full-resolution (s0) pixel
    # coordinates -- the same coordinate space vizarr's own `target` uses,
    # so the frontend's drag-to-select converts straight into this, with no
    # extra coordinate system of its own.
    bbox: list[int]
    output_name: str
    caption: str = ""
    # What the viewer is showing right now (its own channel panel). When
    # given, these win over whatever the well has saved, so the export
    # matches the screen.
    colors: list[str] = []
    contrast_limits: list[list[int]] = []
    # The viewer's T slider, so the export shows the same timepoint.
    timepoint: int = 0


class CreateProjectRequest(BaseModel):
    name: str


class TagExperimentRequest(BaseModel):
    container: str = DEFAULT_CONTAINER
    projects: list[str]


class ConclusionIn(BaseModel):
    id: str | None = None
    text: str
    experiment_id: str | None = None


class UpdateProjectNotesRequest(BaseModel):
    name: str
    goal: str = ""
    conclusions: list[ConclusionIn] = []


@app.get("/api/settings/anthropic-key")
def get_anthropic_key_status() -> dict[str, Any]:
    return get_credential_status()


@app.post("/api/settings/anthropic-key")
async def post_anthropic_key(body: SetApiKeyRequest) -> dict[str, Any]:
    key = body.api_key.strip()
    if not key:
        return {"ok": False, "error": "Enter a key first."}
    # _validate_anthropic_key is a blocking network call (up to 15s on a
    # timeout); run it off the event loop so it cannot stall every other
    # request -- the Design/Write/Analyze websockets included -- for the
    # duration of the check.
    valid, error = await asyncio.to_thread(_validate_anthropic_key, key)
    if not valid:
        return {"ok": False, "error": error}
    creds = _read_credentials()
    creds["anthropic_api_key"] = key
    _write_credentials(creds)
    await _reset_chat_sessions()
    return {"ok": True, **get_credential_status()}


@app.delete("/api/settings/anthropic-key")
async def delete_anthropic_key() -> dict[str, Any]:
    creds = _read_credentials()
    creds.pop("anthropic_api_key", None)
    _write_credentials(creds)
    await _reset_chat_sessions()
    return get_credential_status()


@app.get("/api/settings/github")
def get_github_settings() -> dict[str, Any]:
    return get_github_credential_status()


@app.post("/api/settings/github")
async def post_github_settings(body: SetGithubRequest) -> dict[str, Any]:
    token = body.token.strip()
    repo = body.repo.strip()
    if not token or not repo:
        return {"ok": False, "error": "Enter both a token and a repo (owner/repo)."}
    # Same reasoning as _validate_anthropic_key: a blocking network call, run
    # off the event loop so it cannot stall other requests while it waits.
    valid, error = await asyncio.to_thread(_validate_github_credentials, token, repo)
    if not valid:
        return {"ok": False, "error": error}
    creds = _read_credentials()
    creds["github_token"] = token
    creds["github_repo"] = repo
    _write_credentials(creds)
    return {"ok": True, **get_github_credential_status()}


@app.delete("/api/settings/github")
async def delete_github_settings() -> dict[str, Any]:
    creds = _read_credentials()
    creds.pop("github_token", None)
    creds.pop("github_repo", None)
    _write_credentials(creds)
    return get_github_credential_status()


class SetSpendCapRequest(BaseModel):
    cap_usd: float


@app.get("/api/settings/spend-cap")
def get_spend_cap_endpoint() -> dict[str, Any]:
    return get_spend_status()


@app.post("/api/settings/spend-cap")
def post_spend_cap_endpoint(body: SetSpendCapRequest) -> dict[str, Any]:
    return set_spend_cap(body.cap_usd)


@app.post("/api/feedback")
def post_feedback(body: FeedbackRequest, request: Request) -> dict[str, Any]:
    return add_feedback(
        body.text, body.sentiment, body.screen, body.container, visitor=_visitor_from_request(request)
    )


@app.get("/api/feedback")
def get_feedback() -> list[dict[str, Any]]:
    return list_feedback()


@app.get("/api/platemap")
def get_platemap(container: str = DEFAULT_CONTAINER) -> dict[str, Any]:
    return read_platemap(container)


@app.get("/api/completeness")
def get_completeness_endpoint(container: str = DEFAULT_CONTAINER) -> dict[str, Any]:
    return get_completeness(container)


@app.post("/api/pack")
def post_pack(body: PackRequest) -> dict[str, Any]:
    return pack_container(body.container)


@app.post("/api/push")
def post_push(body: PushRequest) -> dict[str, Any]:
    return push_pack(body.container, body.version)


@app.post("/api/write-and-check")
def post_write_and_check(body: WriteAndCheckRequest) -> dict[str, Any]:
    return write_and_check(body.container, body.wells, body.edits)


@app.post("/api/platemap/upload")
def post_upload_platemap(body: UploadPlatemapRequest) -> dict[str, Any]:
    return upload_platemap(body.container, body.csv_content)


@app.get("/api/workbook")
def get_workbook(container: str = DEFAULT_CONTAINER) -> dict[str, Any]:
    return read_workbook(container)


@app.post("/api/workbook/upload")
def post_upload_workbook(body: UploadWorkbookRequest) -> dict[str, Any]:
    return upload_workbook(body.container, body.content_base64)


@app.post("/api/workbook/cell")
def post_workbook_cell(body: WorkbookCellEditRequest) -> dict[str, Any]:
    return edit_workbook_cell(body.container, body.sheet, body.row, body.col, body.value)


@app.post("/api/pick-file")
def post_pick_file() -> dict[str, Any]:
    """Opens the operating system's own file chooser on the machine running
    this server and returns the chosen path. Only meaningful when the server
    runs on the scientist's own computer (the desktop app, or a local dev
    checkout in a browser): a hosted deployment's "this machine" is not the
    visitor's, so it refuses. Without it, a plain browser can only paste a
    path, since a browser never reveals a chosen file's real location.
    """
    if LOGIN_PASSPHRASE:
        raise HTTPException(400, "Choosing a local file is only available in the desktop app.")
    if sys.platform != "darwin":
        raise HTTPException(501, "No file chooser is available here. Paste the file's full path instead.")
    result = subprocess.run(
        ["osascript", "-e", 'POSIX path of (choose file with prompt "Choose a measurement file")'],
        capture_output=True, text=True, timeout=600,
    )
    if result.returncode != 0:
        return {"path": None}  # cancelled
    return {"path": result.stdout.strip() or None}


@app.get("/api/app-info")
def get_app_info() -> dict[str, Any]:
    # A deployment behind the access gate is a hosted one, where "a local
    # file" would mean a file on the server, not on the visitor's computer.
    return {"hosted": bool(LOGIN_PASSPHRASE)}


@app.get("/api/links/check")
def get_links_check(container: str = DEFAULT_CONTAINER) -> dict[str, Any]:
    return check_links(container)


@app.post("/api/measurements/attach")
def post_attach_measurement(body: AttachMeasurementRequest) -> dict[str, Any]:
    return attach_measurement(
        body.container, body.source_kind, body.source_value,
        body.instrument, body.instrument_class, body.read_type, body.image_store,
    )


@app.get("/api/version")
def get_version() -> dict[str, Any]:
    return app_version_info()


@app.get("/api/experiments")
def get_experiments() -> list[dict[str, Any]]:
    return list_experiments()


@app.post("/api/experiments")
def post_create_experiment(body: CreateExperimentRequest) -> dict[str, Any]:
    return create_experiment(body.title, body.readout)


@app.get("/api/projects")
def get_projects() -> list[dict[str, Any]]:
    return list_projects()


@app.post("/api/projects")
def post_create_project(body: CreateProjectRequest) -> dict[str, Any]:
    return create_project(body.name)


@app.post("/api/experiments/tag")
def post_tag_experiment(body: TagExperimentRequest) -> dict[str, Any]:
    return tag_experiment(body.container, body.projects)


@app.get("/api/project")
def get_project_endpoint(name: str) -> dict[str, Any]:
    return get_project(name)


class ProjectSequenceRequest(BaseModel):
    project: str
    url: str = ""
    filename: str = ""
    content: str = ""


class RemoveProjectSequenceRequest(BaseModel):
    project: str
    filename: str


@app.post("/api/project/sequences")
def post_project_sequence(body: ProjectSequenceRequest) -> dict[str, Any]:
    return add_project_sequence(body.project, body.url, body.filename, body.content)


@app.post("/api/project/sequences/remove")
def post_remove_project_sequence(body: RemoveProjectSequenceRequest) -> dict[str, Any]:
    return remove_project_sequence(body.project, body.filename)


@app.get("/api/project/sequence-file")
def get_project_sequence_file(project: str, filename: str) -> Response:
    path = _project_sequence_path(project, filename)
    if not path.is_file() or path.parent != _project_sequence_path(project, "x").parent:
        raise HTTPException(404, "no such sequence")
    return Response(path.read_text(encoding="utf-8"), media_type="text/plain")


@app.post("/api/project/notes")
def post_project_notes(body: UpdateProjectNotesRequest) -> dict[str, Any]:
    return update_project_notes(body.name, body.goal, [c.model_dump() for c in body.conclusions])


@app.post("/api/preview")
def post_preview(body: PreviewRequest) -> dict[str, Any]:
    return build_preview(body.container)


@app.get("/api/write")
def get_write(container: str = DEFAULT_CONTAINER) -> dict[str, Any]:
    return get_write_state(container)


@app.post("/api/write")
def post_write(body: SaveExperimentMdRequest) -> dict[str, Any]:
    return save_experiment_md(body.container, body.content)


@app.get("/api/analyze")
def get_analyze(container: str = DEFAULT_CONTAINER) -> dict[str, Any]:
    return get_analyze_state(container)


@app.get("/api/analyze/template")
def get_analyze_template_endpoint(container: str = DEFAULT_CONTAINER) -> dict[str, Any]:
    return get_analyze_template(container)


@app.post("/api/analyze/keep")
def post_keep_figure(body: KeepFigureRequest) -> dict[str, Any]:
    return keep_draft_entry(body.container, body.entry, body.output_name, body.caption)


@app.post("/api/analyze/discard")
def post_discard_draft(body: DiscardDraftRequest) -> dict[str, Any]:
    return discard_drafts(body.container, body.entry)


@app.post("/api/analyze/remove")
def post_remove_figure(body: RemoveFigureRequest) -> dict[str, Any]:
    return remove_kept_figure(body.container, body.output_name)


@app.post("/api/analyze/run")
def post_run_draft(body: RunDraftRequest) -> dict[str, Any]:
    return run_cdk_draft(
        body.container,
        body.script,
        body.output_name,
        body.caption,
        body.conditions_shown,
        allow_no_figure=True,
    )


@app.get("/api/microscopy")
def get_microscopy(container: str = DEFAULT_CONTAINER) -> dict[str, Any]:
    return get_microscopy_state(container)


@app.post("/api/microscopy/well")
def post_microscopy_well(body: MicroscopyWellRequest) -> dict[str, Any]:
    return set_microscopy_well(
        body.container, body.label, body.source, body.colors, body.contrast_limits
    )


def _store_plate_wells(store_url: str) -> list[dict[str, str]]:
    """The wells a plate-level OME-Zarr store lists in its own metadata, as
    [{"label": "D5", "path": "D/5", "source": "<store>/D/5/0"}], in the
    store's order. Empty when the store is not a plate or cannot be read.
    """
    base = _require_public_url(store_url, "The image store link").rstrip("/")
    plate = None
    for name in ("zarr.json", ".zattrs"):
        try:
            request = urllib.request.Request(f"{base}/{name}", headers=_FETCH_HEADERS)
            with urllib.request.urlopen(request, timeout=30) as response:
                doc = json.loads(response.read(5 * 1024 * 1024))
        except (urllib.error.URLError, TimeoutError, ValueError):
            continue
        attrs = doc.get("attributes", doc) if isinstance(doc, dict) else {}
        plate = (attrs.get("ome") or attrs).get("plate")
        if plate:
            break
    wells: list[dict[str, str]] = []
    for entry in (plate or {}).get("wells", []):
        path = str(entry.get("path", "")).strip("/")
        row, _, column = path.partition("/")
        if not (row and column.isdigit()):
            continue
        wells.append(
            {"label": f"{row.upper()}{int(column)}", "path": path, "source": f"{base}/{path}/0"}
        )
    return wells


@app.get("/api/microscopy/store-wells")
def get_microscopy_store_wells(container: str = DEFAULT_CONTAINER) -> dict[str, Any]:
    """The wells of this experiment's linked image store, for the picker in
    Analyze's Image viewer. No store linked is not an error: the list is empty.
    """
    store = _first_image_store(_container_dir(container))
    if not store:
        return {"store": None, "wells": []}
    try:
        return {"store": store, "wells": _store_plate_wells(store)}
    except HTTPException:
        raise
    except Exception as err:  # a flaky network must not break the viewer tab
        return {"store": store, "wells": [], "error": str(err)}


@app.post("/api/microscopy/crop")
def post_microscopy_crop(body: MicroscopyCropRequest) -> dict[str, Any]:
    return export_microscopy_crop(
        body.container, body.well_label, body.bbox, body.output_name, body.caption,
        body.colors, body.contrast_limits, body.timepoint,
    )


SPEND_CAP_MESSAGE = (
    "This deployment has reached its configured spend cap. Chat is paused until the cap is "
    "raised from Settings."
)


@app.websocket("/ws/chat")
async def chat_ws(websocket: WebSocket, container: str = DEFAULT_CONTAINER) -> None:
    await websocket.accept()
    visitor = _verify_session_cookie(websocket.cookies.get(LOGIN_COOKIE_NAME)) or ""
    key = (container, visitor)
    try:
        client = await _get_chat_session(container, visitor)
    except HTTPException as exc:
        await websocket.send_json({"type": "error", "message": exc.detail})
        await websocket.close()
        return

    try:
        while True:
            user_text = await websocket.receive_text()
            if get_spend_status()["exceeded"]:
                await websocket.send_json({"type": "error", "message": SPEND_CAP_MESSAGE})
                continue
            await client.query(user_text)
            async for message in client.receive_response():
                if isinstance(message, AssistantMessage):
                    for block in message.content:
                        if isinstance(block, TextBlock):
                            await websocket.send_json({"type": "text", "text": block.text})
                        elif isinstance(block, ToolUseBlock):
                            await websocket.send_json(
                                {"type": "tool_use", "name": block.name, "input": block.input}
                            )
                elif isinstance(message, ResultMessage):
                    _record_chat_cost(message.total_cost_usd)
                    # After any turn, resend the platemap state fresh, the same
                    # way the widget's own apply path does, so an edit the
                    # assistant made shows up without a second round trip.
                    # Prefer the edit tool's own result when this turn made
                    # one, since it carries this turn's findings too, which a
                    # plain re-read of the CSV would not reconstruct.
                    last = _CHAT_LAST_EDIT.get(key, {}).pop("value", None)
                    if last is not None:
                        await websocket.send_json({"type": "state", **last})
                    else:
                        await websocket.send_json(
                            {"type": "state", **read_platemap(container), "findings": []}
                        )
    except WebSocketDisconnect:
        pass


@app.websocket("/ws/write-chat")
async def write_chat_ws(websocket: WebSocket, container: str = DEFAULT_CONTAINER) -> None:
    await websocket.accept()
    visitor = _verify_session_cookie(websocket.cookies.get(LOGIN_COOKIE_NAME)) or ""
    try:
        client = await _get_write_chat_session(container, visitor)
    except HTTPException as exc:
        await websocket.send_json({"type": "error", "message": exc.detail})
        await websocket.close()
        return

    try:
        while True:
            user_text = await websocket.receive_text()
            if get_spend_status()["exceeded"]:
                await websocket.send_json({"type": "error", "message": SPEND_CAP_MESSAGE})
                continue
            await client.query(user_text)
            async for message in client.receive_response():
                if isinstance(message, AssistantMessage):
                    for block in message.content:
                        if isinstance(block, TextBlock):
                            await websocket.send_json({"type": "text", "text": block.text})
                        elif isinstance(block, ToolUseBlock):
                            await websocket.send_json(
                                {"type": "tool_use", "name": block.name, "input": block.input}
                            )
                elif isinstance(message, ResultMessage):
                    _record_chat_cost(message.total_cost_usd)
                    # A figure may have been written this turn. The block
                    # panel does not track state of its own, so this just
                    # tells the frontend to re-fetch it rather than trying to
                    # carry the new block through this message too.
                    await websocket.send_json({"type": "done"})
    except WebSocketDisconnect:
        pass


def _with_open_figure(raw: str) -> str:
    """The Analyze chat sends either plain text or JSON {"text", "editing"},
    where "editing" names the figure open in the editor and carries its
    current script (with any edits not yet run). The assistant gets that as a
    note ahead of the message, so a request to change the plot changes this
    script instead of starting a new, unrelated one."""
    if not raw.startswith("{"):
        return raw
    try:
        message = json.loads(raw)
        text = str(message["text"])
    except (ValueError, KeyError, TypeError):
        return raw
    editing = message.get("editing")
    if not isinstance(editing, dict) or not editing.get("script"):
        return text
    name = str(editing.get("name", ""))
    saved = editing.get("saved_version")
    state = f"saved as version {saved}" if saved else "not saved yet"
    return (
        f"[The scientist has the figure \"{name}\" open in the editor ({state}). "
        f"Its current script, including any edits they have not run:\n```python\n"
        f"{editing['script']}\n```\n"
        f"Unless they ask for a different or additional figure, change this script and call "
        f"run_cdk_draft with output_name \"{name}\".]\n\n{text}"
    )


@app.websocket("/ws/analyze-chat")
async def analyze_chat_ws(websocket: WebSocket, container: str = DEFAULT_CONTAINER) -> None:
    await websocket.accept()
    visitor = _verify_session_cookie(websocket.cookies.get(LOGIN_COOKIE_NAME)) or ""
    try:
        client = await _get_analyze_chat_session(container, visitor)
    except HTTPException as exc:
        await websocket.send_json({"type": "error", "message": exc.detail})
        await websocket.close()
        return

    try:
        while True:
            user_text = _with_open_figure(await websocket.receive_text())
            if get_spend_status()["exceeded"]:
                await websocket.send_json({"type": "error", "message": SPEND_CAP_MESSAGE})
                continue
            await client.query(user_text)
            async for message in client.receive_response():
                if isinstance(message, AssistantMessage):
                    for block in message.content:
                        if isinstance(block, TextBlock):
                            await websocket.send_json({"type": "text", "text": block.text})
                        elif isinstance(block, ToolUseBlock):
                            await websocket.send_json(
                                {"type": "tool_use", "name": block.name, "input": block.input}
                            )
                elif isinstance(message, ResultMessage):
                    _record_chat_cost(message.total_cost_usd)
                    # The draft (or its absence, on a failed run) lives only
                    # on disk under _drafts/; the frontend re-fetches
                    # /api/analyze rather than carrying it through this
                    # message, same as write-chat does for kept figures.
                    await websocket.send_json({"type": "done"})
    except WebSocketDisconnect:
        pass


# Registered after the /api/* routes above: Starlette matches routes in
# registration order, so these mounts never shadow them (their prefixes do
# not overlap /api or /ws either way). Narrowed to exactly the paths the
# frontend fetches (app/web/host.js's own fetch/containerUrl calls), instead
# of mounting the whole repo root: a packaged build's resources root and
# data root are two different directories, and serving either one whole
# would also expose credentials.json and feedback.json over HTTP.
# StaticFiles refuses to mount a directory that does not exist yet, which a
# fresh checkout's gitignored experiments/ (and, in a packaged build before
# its first launch, examples/) would not be.
EXPERIMENTS_ROOT.mkdir(parents=True, exist_ok=True)
EXAMPLES_ROOT.mkdir(parents=True, exist_ok=True)
app.mount("/app/web", StaticFiles(directory=str(RESOURCES_ROOT / "app" / "web"), html=True), name="app-web")
app.mount("/plugins", StaticFiles(directory=str(RESOURCES_ROOT / "plugins")), name="plugins")
app.mount("/examples", StaticFiles(directory=str(EXAMPLES_ROOT), html=True), name="examples")
app.mount("/experiments", StaticFiles(directory=str(EXPERIMENTS_ROOT), html=True), name="experiments")
