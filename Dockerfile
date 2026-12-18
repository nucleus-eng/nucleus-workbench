# WEBHOST-SCOPE.md: a short, one-off Railway deployment for a few trusted
# testers. Not written for or tested against the desktop app's own
# RESOURCES_ROOT/DATA_ROOT split (packaging/setup.py, py2app) -- this is a
# separate path, a plain `uvicorn app.server:app` process in a container,
# the same way the dev server already runs. NUCLEUS_BENCH_DATA_DIR points
# server.py's DATA_ROOT at the Railway volume mounted at /data; see
# packaging/docker-entrypoint.sh for why `.venv-cdk` is copied there on
# first boot rather than baked in at that final path directly.
#
# Built and deployed once against a real Railway service (see the VOLUME
# note further down, and packaging/docker-entrypoint.sh, for two real bugs
# that surfaced only by doing that, not by reading this file). Also reviewed
# carefully against the project's own real dependency list (`.venv-cdk`'s
# actual installed packages, checked directly, not guessed).
FROM python:3.12-slim AS base

WORKDIR /app

# System deps for building the app (none of app/requirements.txt or
# nucleus-cdk's own dependency tree needs a compiler on a standard
# linux/amd64 wheel, per the versions already pinned below -- ca-certificates
# is the one real requirement, for pip's own HTTPS fetches and this app's
# own outbound calls to the Anthropic and GitHub APIs).
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# The app's own runtime dependencies (not .venv-cdk; see below), installed
# into this image's system Python directly -- a container is already one
# isolated environment, so there is no second venv to keep separate here the
# way .venv-app exists in a dev checkout.
COPY packaging/requirements-docker.txt /tmp/requirements-docker.txt
RUN pip install --no-cache-dir -r /tmp/requirements-docker.txt

# `.venv-cdk`, built fresh from the one real package this project depends on
# (nucleus-cdk==0.6.2 on PyPI), the exact same version this repo's own dev
# `.venv-cdk` has installed, checked directly rather than guessed. This
# pulls in torch, pandas, numpy, pillow, requests, matplotlib, seaborn, and
# zarr as nucleus-cdk's own dependencies, confirmed by listing the real dev
# venv's installed packages. Built at /opt/venv-cdk-seed, not at the path
# server.py actually looks for it (DATA_ROOT/.venv-cdk): the entrypoint
# copies it onto the mounted volume once, on that volume's first boot, so a
# redeploy never has to rebuild a ~2GB venv the volume already has.
RUN python3 -m venv /opt/venv-cdk-seed \
    && /opt/venv-cdk-seed/bin/pip install --no-cache-dir "nucleus-cdk==0.6.2"

# Node 20 and the `myst` CLI, for the Write tab's preview build. server.py
# finds `myst` on PATH. Node comes from the official image, mystmd is pinned
# to the same version as packaging/build_node_bundle.py.
COPY --from=node:20-slim /usr/local/bin/node /usr/local/bin/node
COPY --from=node:20-slim /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && npm install -g mystmd@1.10.1 \
    && myst --version

# The app's own code and vendored assets. .dockerignore keeps .venv-app/,
# .venv-cdk/ (the real dev one), test-data/, and other dev-only content out
# of this layer.
COPY . /app

COPY packaging/docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod +x /usr/local/bin/docker-entrypoint.sh

# No Dockerfile `VOLUME` here: a real Railway deploy rejected one outright
# ("dockerfile invalid: docker VOLUME ... is not supported, use Railway
# Volumes"), found by actually running this build, not guessed. Railway
# Volumes are attached from the dashboard or `railway volume add
# --mount-path /data`, entirely outside the image; nothing in the Dockerfile
# needs to declare the mount point for that to work.
ENV NUCLEUS_BENCH_DATA_DIR=/data

EXPOSE 8765

ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]
