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
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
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
        return root
    if getattr(sys, "frozen", False):
        root = Path.home() / "Library" / "Application Support" / "Nucleus Bench"
        root.mkdir(parents=True, exist_ok=True)
        return root
    return Path(__file__).resolve().parents[1]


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
    seeded_examples = DATA_ROOT / "examples"
    bundled_examples = RESOURCES_ROOT / "examples"
    if not seeded_examples.exists() and bundled_examples.is_dir():
        shutil.copytree(bundled_examples, seeded_examples)


_ensure_data_root_seeded()

DEFAULT_CONTAINER = "examples/20260925-dna-titration"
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
        "  template: article-theme\n"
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
                "figures_count": len(files.get("figures", [])),
                "projects": manifest.get("projects", []),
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
    return {**project, "experiments": experiments}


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


def create_experiment(title: str) -> dict[str, Any]:
    """Implicit Phase 2 scope: mint the UUID and write the container skeleton
    before any chat turn exists, since nothing earlier in the MVP does this.
    """
    title = title.strip() or "Untitled experiment"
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


def _sha256_url(url: str) -> str:
    digest = hashlib.sha256()
    with urllib.request.urlopen(url, timeout=60) as response:
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def attach_measurement(
    container: str,
    source_kind: str,
    source_value: str,
    instrument: str,
    instrument_class: str,
    read_type: str,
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

    container_dir = _container_dir(container)
    measurements_dir = container_dir / "measurements"
    measurements_dir.mkdir(exist_ok=True)

    if source_kind == "path":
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
            sha256 = _sha256_url(source_value)
        except (urllib.error.URLError, TimeoutError) as err:
            raise HTTPException(400, f"could not fetch the URL: {err}")
        file_block = {"url": source_value, "sha256": sha256}
        name_hint = source_value.rstrip("/").rsplit("/", 1)[-1] or "measurement"

    slug = _slugify(f"{instrument}-{name_hint}")
    ref_path = measurements_dir / f"{slug}.ref"
    suffix = 2
    while ref_path.exists():
        ref_path = measurements_dir / f"{slug}-{suffix}.ref"
        suffix += 1

    doc = {
        "kind": "measurement",
        "instrument": instrument,
        "instrument_class": instrument_class,
        "read_type": read_type or "unspecified",
        "file": file_block,
        "platemap": "../build/platemap.csv",
    }
    ref_path.write_text(yaml.safe_dump(doc, sort_keys=False, allow_unicode=True), encoding="utf-8")

    rel_ref = f"measurements/{ref_path.name}"
    _update_manifest(container_dir, status={"measurements_linked": True}, add_files={"measurements": [rel_ref]})

    return {"ok": True, "ref": rel_ref, "sha256": sha256}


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
            if not (figures_dir / f"{stem}.svg").is_file():
                continue
            try:
                record = json.loads(json_path.read_text(encoding="utf-8"))
            except ValueError:
                continue
            caption = record.get("caption", "")
            blocks.append({
                "id": f"figure-{stem}",
                "label": f"Figure: {stem}",
                "snippet": f"```{{figure}} figures/{stem}.svg\n:label: {stem}\n\n{caption}\n```",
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


def build_preview(container: str) -> dict[str, Any]:
    container_dir = _container_dir(container)
    url_path = f"/{container}/_build/html"
    # mystmd's own build log names this exact fix: "To set a baseurl (e.g.
    # GitHub pages) use the BASE_URL environment variable." Without it, every
    # asset path in the built HTML is root-relative, which 404s here, since
    # this container is served from a path nested under the repo root, not
    # from the server's own root. Confirmed by a real build: unset, every JS
    # and CSS asset 404s and the platemap widget never renders; set, it works.
    env = {**os.environ, "BASE_URL": url_path}
    myst_bin = _find_executable("myst")
    if myst_bin is None:
        raise HTTPException(
            500,
            "the `myst` CLI is not installed or not on PATH. Install Node.js, then "
            "`npm install -g mystmd`.",
        )
    try:
        result = subprocess.run(
            [myst_bin, "build", "--html", "--ci"],
            cwd=container_dir,
            capture_output=True,
            text=True,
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
CDK_PYTHON = DATA_ROOT / ".venv-cdk" / "bin" / "python3"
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
CDK_MEMORY_LIMIT_MB = 4096


def _minimal_subprocess_env(**extra: str) -> dict[str, str]:
    base = {
        key: os.environ[key]
        for key in ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR")
        if key in os.environ
    }
    base.update(extra)
    return base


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
        env=_minimal_subprocess_env(**(extra_env or {})),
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
    "directly rather than reimplementing something it may already do."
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
    script_path.write_text(script, encoding="utf-8")
    svg_path = figures_dir / f"{safe_name}.svg"

    run_result = _run_cdk_script_file(script_path, container_dir, svg_path)
    if not run_result["ok"]:
        return run_result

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
    }
    json_path = figures_dir / f"{safe_name}.json"
    json_path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")

    _update_manifest(
        container_dir,
        status={"figures_generated": True},
        add_files={"figures": [f"figures/{safe_name}.py", f"figures/{safe_name}.svg", f"figures/{safe_name}.json"]},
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


def run_cdk_draft(
    container: str, script: str, output_name: str, caption: str, conditions_shown: list[str]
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
    if not out_match:
        return {
            "ok": False,
            "error": (
                "could not find this script's own OUT path (a quoted "
                '"folder" / "name.svg" pair) to redirect into _drafts/'
            ),
        }
    current_dir, current_name = out_match.group(1), out_match.group(2)
    entry_script = script.replace(f'"{current_dir}"', f'"{DRAFTS_DIRNAME}"').replace(
        f'"{current_name}"', f'"draft-{entry}.svg"'
    )
    script_path = drafts_dir / f"draft-{entry}.py"
    script_path.write_text(entry_script, encoding="utf-8")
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
            })

    manifest = _read_manifest(container_dir) or {}
    kept: list[dict[str, Any]] = []
    figures_dir = container_dir / "figures"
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
            })

    return {
        "id": manifest.get("id"),
        "history": history,
        "kept": kept,
        "manifest_version": manifest.get("version"),
        "mode": manifest.get("mode"),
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
    if source and not _SOURCE_URL_RE.match(source):
        raise HTTPException(400, "source must be an http:// or https:// URL")
    if source:
        hostname = urlparse(source).hostname
        if not hostname or _is_private_or_local_host(hostname):
            raise HTTPException(
                400,
                "This URL points at a private, local, or otherwise internal address, which "
                "this app will not fetch.",
            )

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
    container: str, well_label: str, bbox: list[int], output_name: str, caption: str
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
    colors = well.get("colors") or []
    contrast_limits = well.get("contrast_limits") or []
    if not colors or not contrast_limits:
        raise HTTPException(
            400,
            f"well {well_label!r} has no colors/contrast_limits set -- add them on the "
            "well before exporting a crop from it",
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


def get_analyze_template(container: str) -> dict[str, Any]:
    """A starting point for "New analysis": a scientist should not have to
    already know nucleus-cdk's own API, or this container's own real file
    paths, just to open a blank editor. This writes a real, runnable script
    for this one container specifically -- its own absolute path, and its
    own first attached measurement file -- rather than a generic snippet
    the scientist would have to adapt by hand before it even runs once.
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

import yaml
from cdk.instruments import platereader as pr

ROOT = Path({str(container_dir)!r})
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
g.savefig(OUT)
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
        "contents": manifest.get("files", {}),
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
    pack_dir.mkdir(parents=True)

    files = manifest.get("files", {})
    paths = [p for p in (files.get("narrative"), files.get("platemap"),
                          files.get("composition"), files.get("provenance")) if p]
    for key in ("parts", "measurements", "figures"):
        paths.extend(files.get(key, []))

    copied = []
    for rel_path in paths:
        src = container_dir / rel_path
        if not src.is_file():
            continue
        dst = pack_dir / rel_path
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        copied.append(rel_path)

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

    return {"ok": True, "repo": github_repo, "path": repo_prefix, "version": target_version, "files": pushed}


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
    source_kind: str
    source_value: str
    instrument: str
    instrument_class: str
    read_type: str = ""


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


@app.post("/api/measurements/attach")
def post_attach_measurement(body: AttachMeasurementRequest) -> dict[str, Any]:
    return attach_measurement(
        body.container, body.source_kind, body.source_value,
        body.instrument, body.instrument_class, body.read_type,
    )


@app.get("/api/experiments")
def get_experiments() -> list[dict[str, Any]]:
    return list_experiments()


@app.post("/api/experiments")
def post_create_experiment(body: CreateExperimentRequest) -> dict[str, Any]:
    return create_experiment(body.title)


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


@app.post("/api/analyze/run")
def post_run_draft(body: RunDraftRequest) -> dict[str, Any]:
    return run_cdk_draft(
        body.container, body.script, body.output_name, body.caption, body.conditions_shown
    )


@app.get("/api/microscopy")
def get_microscopy(container: str = DEFAULT_CONTAINER) -> dict[str, Any]:
    return get_microscopy_state(container)


@app.post("/api/microscopy/well")
def post_microscopy_well(body: MicroscopyWellRequest) -> dict[str, Any]:
    return set_microscopy_well(
        body.container, body.label, body.source, body.colors, body.contrast_limits
    )


@app.post("/api/microscopy/crop")
def post_microscopy_crop(body: MicroscopyCropRequest) -> dict[str, Any]:
    return export_microscopy_crop(
        body.container, body.well_label, body.bbox, body.output_name, body.caption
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
