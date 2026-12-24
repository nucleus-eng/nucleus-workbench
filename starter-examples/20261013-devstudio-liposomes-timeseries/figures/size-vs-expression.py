from pathlib import Path

import matplotlib
matplotlib.use("Agg")
from cdk.analysis import cell as m

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "figures" / "size-vs-expression.svg"

# 7 percent per-well, per-timepoint sample of the full 2.3 million object table
# linked in measurements/cephla-liposomes-timeseries.ref. sample=None keeps every row.
data = m.load(
    str(ROOT / "measurements" / "liposomes-slim.parquet"),
    str(ROOT / "build" / "platemap.csv"),
    sample=None,
)

g = m.plot_size_expression(data, timepoints=[0, 4, 8])

fig = g.figure if getattr(g, "figure", None) is not None else g
fig.savefig(OUT)
print(f"wrote {OUT}")
