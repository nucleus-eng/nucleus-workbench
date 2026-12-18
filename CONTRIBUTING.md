# Contributing to Nucleus Bench

This project has no automated test suite yet. Set your checkout up the same way the steps below describe, then check that your change works before you open a pull request.

## Set up a development checkout

Clone the repository, then run these steps from its root.

Create the app's own virtual environment and install its dependencies.

```bash
python3.12 -m venv .venv-app
.venv-app/bin/pip install -r app/requirements.txt
```

Create a second virtual environment for nucleus-cdk, the library the Analyze and Write screens call for plate-reader and microscopy data.

```bash
python3.12 -m venv .venv-cdk
.venv-cdk/bin/pip install nucleus-cdk==0.6.2
```

Install Node 20, then the `myst` CLI, for the Write tab's live preview.

```bash
npm install -g mystmd@1.10.1
```

Start the dev server.

```bash
.venv-app/bin/uvicorn app.server:app --port 8765
```

Open `http://localhost:8765` in a browser. The app loads its bundled example container on first launch.

## Before you open a pull request

Run the app and test it for yourself to make sure it works.

## Reporting a security vulnerability

Do not open a public issue for a vulnerability. Follow the process in [SECURITY.md](SECURITY.md) instead.

## Reporting a bug or requesting a feature

Open a GitHub issue. Describe what you expected, what happened instead, and the steps that reproduce it.

## License

By submitting a change, you agree to license it under this project's [MIT license](LICENSE).
