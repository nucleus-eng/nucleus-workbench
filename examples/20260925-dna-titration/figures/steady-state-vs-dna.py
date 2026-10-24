from pathlib import Path

import yaml
from cdk.instruments import platereader as pr

ROOT = Path("/Users/antonmolina/Documents/code/nucleus-workbench/examples/20260925-dna-titration")
OUT = ROOT / "figures" / "steady-state-vs-dna.svg"

ref = yaml.safe_load((ROOT / "measurements" / "plate-reader-01.ref").read_text())
data_file = (ROOT / "measurements" / ref["file"]["path"]).resolve()

result = pr.load_platereader_data(
    data_file=str(data_file),
    platemap_file=str(ROOT / "build" / "platemap.csv"),
    platereader="biotek",
)

# A biotek file with a platemap loads as several "blocks": one per distinct
# read the instrument took (e.g. OD600, a GFP channel, a kinetic timecourse).
# result[i] (or result.data[i]) is one block, a PlateReaderData.
data = result[1]

# The one-liner: format-aware, picks a sensible plot for whatever this block
# actually is (kinetic -> a Time line plot here), aggregates replicate wells
# to mean with a 95% CI, and hues by the platemap's own "Name" column.
g = data.plot()
g.savefig(OUT)
print(f"wrote {OUT}")