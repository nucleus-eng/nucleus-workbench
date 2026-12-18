# Deploying the web-hosted build to Railway

This is the practical deploy guide for `WEBHOST-SCOPE.md`'s Railway choice. It assumes a Railway
account and this repo pushed to GitHub. This guide ran once against a real Railway service, which
is where the `Dockerfile`'s `VOLUME` note and the `docker-entrypoint.sh` `mkdir -p` fix came from.
Treat it as checked once, not as exhaustively tested.

## One-time setup

1. In Railway, create a new service from this GitHub repo. Railway detects the root `Dockerfile`
   automatically.
2. Add a volume to the service. Set its mount path to `/data`. This is where experiments,
   credentials, and usage live, and it is what survives a redeploy.
3. Set these environment variables on the service:
   - `NUCLEUS_BENCH_PASSPHRASE`: the one shared passphrase testers type into `/login`. Required
     for the access gate to turn on at all. Leave it unset, and anyone with the link gets
     straight in.
   - `SLACK_FEEDBACK_WEBHOOK_URL`: a Slack incoming webhook URL, for the Feedback button.
   - `GITHUB_TOKEN` / `GITHUB_REPO`: optional, needed only for testers to use Pack & push.
     Can also be set later, through the app's own Settings screen instead, stored on the volume.
   - Leave `ANTHROPIC_API_KEY` unset here. Set the real key once, after the first deploy, through
     the app's own Settings screen (`/app/web/index.html`, after logging in). It is stored on the
     volume at `/data/credentials.json`, not baked into the image or the environment.
4. Deploy. The first boot on a fresh volume copies `.venv-cdk` in from the image (about 2 GB,
   one time only, see `packaging/docker-entrypoint.sh`). Expect the first start to take longer
   than every one after it.

## After the first deploy

1. Open the Railway-assigned URL. It redirects to `/login`.
2. Log in with the passphrase and any name, then open Settings and paste in a real Anthropic
   key. Chat will not work until this is done.
3. If Pack & push matters for this round, also set the GitHub token and repo from Settings.
4. Check the spend cap at `/api/settings/spend-cap` (or from Settings, once that screen has a
   field for it). The default is $20 for the whole deployment's lifetime, not a daily reset.

## What is NOT handled by this Dockerfile

- Node/mystmd, for Write's Preview pane. It was left out on purpose, per `WEBHOST-SCOPE.md`:
  Preview fails cleanly without it, and nothing else depends on it.
- Real per-tester accounts. One shared passphrase, plus a free-text name, is the whole gate.
- Tearing the deployment down. This was scoped as a short, one-off round. Once the feedback round
  is over, delete the Railway service. Delete the volume too, unless it needs to persist.
