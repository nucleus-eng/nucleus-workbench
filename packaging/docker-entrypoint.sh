#!/bin/sh
# WEBHOST-SCOPE.md's Railway deployment. NUCLEUS_BENCH_DATA_DIR (set in the
# Dockerfile) points app/server.py's DATA_ROOT at a mounted Railway volume,
# so experiments, credentials, and usage survive a redeploy. `.venv-cdk`
# is baked into the image at build time at /opt/venv-cdk-seed, not written
# at runtime, but server.py still resolves CDK_PYTHON under DATA_ROOT (the
# same path a desktop user would drop their own .venv-cdk into). The first
# boot on a fresh volume copies the seed in once; every boot after that is a
# no-op check. This trades a slower first start for not changing what
# DATA_ROOT means anywhere else in the app.
set -e

DATA_DIR="${NUCLEUS_BENCH_DATA_DIR:-/data}"

# Real finding from a live Railway deploy with no volume attached yet: `cp
# -r` cannot create $DATA_DIR itself, only a new entry inside an existing
# one, so a missing mount crashed this script on every boot instead of
# degrading to ephemeral storage. mkdir -p first makes a missing volume a
# plain (non-persistent) directory instead of a crash loop, matching the
# rest of this app's own graceful-degradation pattern.
mkdir -p "$DATA_DIR"

if [ ! -d "$DATA_DIR/.venv-cdk" ] && [ -d /opt/venv-cdk-seed ]; then
  # Link, not copy: a Railway free-plan volume is only 500 MB, and the
  # seed is read-only at runtime anyway, so a 2 GB copy buys nothing.
  echo "First boot on this volume: linking the CDK interpreter in..."
  ln -s /opt/venv-cdk-seed "$DATA_DIR/.venv-cdk"
fi

exec uvicorn app.server:app --host 0.0.0.0 --port "${PORT:-8765}"
