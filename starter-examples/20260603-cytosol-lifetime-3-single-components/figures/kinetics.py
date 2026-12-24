from pathlib import Path

import numpy as np
import pandas as pd
import seaborn as sns
import yaml
import matplotlib.pyplot as plt
from cdk.instruments import platereader as pr

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "figures" / "kinetics.svg"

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

fig, ax = plt.subplots(figsize=(8, 4.8))
sns.lineplot(data=df, x="Hours", y="Data", hue="Name", hue_order=ORDER, palette=palette,
             errorbar="sd", ax=ax)
ax.set(xlabel="Time (hours)", ylabel="GFP (RFU)")
ax.legend(title=None, frameon=False, fontsize=8)
sns.despine(fig)
fig.tight_layout()
fig.savefig(OUT)
print(f"wrote {OUT}")
