from pathlib import Path

import numpy as np
import pandas as pd
import seaborn as sns
import yaml
import matplotlib.pyplot as plt
from cdk.instruments import platereader as pr

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "figures" / "yield-vs-control.svg"

ref = yaml.safe_load((ROOT / "measurements" / "plate-reader-01.ref").read_text())
data_file = (ROOT / "measurements" / ref["file"]["path"]).resolve()

result = pr.load_platereader_data(
    data_file=str(data_file),
    platemap_file=str(ROOT / "build" / "platemap.csv"),
    platereader="biotek",
)
# Block 0 is the GFP kinetic read at gain 35, one row per well and time.
df = result[0].data.copy()
df["Hours"] = df["Time"].dt.total_seconds() / 3600
ORDER = ['Cytosol Control', 'Smix incubation -2 hrs', 'Pmix incubation -2 hrs', 'Ribo incubation -2 hrs', 'tRNA incubation -2 hrs', 'RIM incubation -2 hrs', 'DNA incubation -2 hrs']
CONTROL = 'Cytosol Control'
df = df[df["Name"].isin(ORDER)]
palette = dict(zip(ORDER, sns.color_palette("viridis", len(ORDER))))
palette[CONTROL] = "#222222"

last = df[df["Time"] == df["Time"].max()]
control_mean = last.loc[last["Name"] == CONTROL, "Data"].mean()
last = last.assign(Percent=100 * last["Data"] / control_mean)

fig, ax = plt.subplots(figsize=(8, 4.8))
sns.barplot(data=last, y="Name", x="Percent", order=ORDER, palette=palette, hue="Name",
            hue_order=ORDER, errorbar=None, legend=False, ax=ax)
sns.stripplot(data=last, y="Name", x="Percent", order=ORDER, color="black", size=4, ax=ax)
ax.axvline(100, color="#888888", lw=1, ls="--")
ax.set(xlabel="GFP at the last read, % of control", ylabel="")
sns.despine(fig)
fig.tight_layout()
fig.savefig(OUT)
print(f"wrote {OUT}")
