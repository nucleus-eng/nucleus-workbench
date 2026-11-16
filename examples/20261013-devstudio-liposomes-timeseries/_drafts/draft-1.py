from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from cdk.analysis import cell as m

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "_drafts" / "draft-1.svg"

# 7 percent per-well, per-timepoint sample of the full 2.3 million object table
# linked in measurements/cephla-liposomes-timeseries.ref. sample=None keeps every row.
data = m.load(
    str(ROOT / "measurements" / "liposomes-slim.parquet"),
    str(ROOT / "build" / "platemap.csv"),
    sample=None,
)

# plot_cell_grid draws onto the current figure and returns the objects it drew.
objects = m.plot_cell_grid(data, "https://data.nucleus.engineering/microscopy/nucleus-bnext-01/20261013-devstudio-liposomes-timeseries_2026-10-13_12-07-24.011026.zarr", n=4, pyramid_level=2, random_state=0)

fig = plt.gcf()
fig.savefig(OUT)
print(f"wrote {OUT}")
