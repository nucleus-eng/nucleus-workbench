"""Figure 1: 0.1 nM sensor DNA, single vs. dual operator, minus and plus AHSL.

Adapted from the published DevNote's platereader.ipynb (label cn-20260925-fig1),
reading from this container's own measurements/*.ref and build/platemap.csv
instead of a Google Drive download. Requires nucleus-cdk==0.6.2 (pip install
nucleus-cdk==0.6.2).
"""
from pathlib import Path

import matplotlib.pyplot as plt
import seaborn as sns
import yaml
from cdk.instruments import platereader as pr

HERE = Path(__file__).parent
MEASUREMENTS_DIR = HERE.parent / "measurements"
PLATEMAP_FILE = HERE.parent / "build" / "platemap.csv"

ref = yaml.safe_load((MEASUREMENTS_DIR / "plate-reader-01.ref").read_text())
data_file = (MEASUREMENTS_DIR / ref["file"]["path"]).resolve()

result = pr.load_platereader_data(
    data_file=str(data_file),
    platemap_file=str(PLATEMAP_FILE),
    platereader="biotek",
)
data = result[1]  # GFP-Gext read: same block index the source notebook uses

data_esao_01 = data.select(name=["EsaO-mNG + 0.1nM DNA", "EsaO-mNG + 0.1nM DNA + AHSL"])
data_esao2_01 = data.select(name=["[EsaO]2-mNG + 0.1nM DNA", "[EsaO]2-mNG + 0.1nM DNA + AHSL"])

df_1 = data_esao_01.data
df_2 = data_esao2_01.data

for df in (df_1, df_2):
    df["Time_hrs"] = df["Time"].dt.total_seconds() / 3600

fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(10, 5), sharey=True)
fig.suptitle("7 µL pre-expressed EsaR / 0.1 nM DNA / 5 µM AHSL", x=0.55)

sns.lineplot(data=df_1, x="Time_hrs", y="Data", hue="Name", ax=ax1)
sns.lineplot(data=df_2, x="Time_hrs", y="Data", hue="Name", ax=ax2)

ax1.set(title="Single operator", ylabel="", xlabel="")
ax2.set(title="Dual operator", ylabel="", xlabel="")
fig.supxlabel("Time (hrs)", x=0.55)
fig.supylabel("RFU")

for ax in (ax1, ax2):
    ax.legend(frameon=False)
ax1.legend(loc="lower center", frameon=False)

sns.despine(fig)
fig.tight_layout()

fig.savefig(HERE / "fig-01.svg")
print(f"wrote {HERE / 'fig-01.svg'}")
