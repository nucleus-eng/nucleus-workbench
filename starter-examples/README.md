# Starter examples

The clean test experiments that the app loads on first start. The packaged app
copies them from here. `examples/` holds working copies, which change as you use
the app.

To start the app from a source checkout with a fresh copy of this set, run:

    NUCLEUS_BENCH_DATA_DIR="$(mktemp -d)" .venv-app/bin/python app/pywebview_main.py

Keep this folder free of personal paths, scratch figures and private data.
