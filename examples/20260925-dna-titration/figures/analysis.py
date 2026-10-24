"""New analysis, against this experiment's own real data."""
from pathlib import Path

import yaml
from cdk.instruments import platereader as pr

ROOT = Path('/Users/antonmolina/Documents/code/nucleus-workbench/examples/20260925-dna-titration')
OUT = ROOT / "figures" / "analysis.svg"

ref = yaml.safe_load((ROOT / "measurements" / 'plate-reader-01.ref').read_text())
data_file = (ROOT / "measurements" / ref["file"]["path"]).resolve()

result = pr.load_platereader_data(
    data_file=str(data_file),
    platemap_file=str(ROOT / "build" / "platemap.csv"),
    platereader="biotek",
)

# result.data (or result[i]) is a list of blocks, one per distinct read the
# instrument took. Print this to see what this file actually has before
# picking one.
print([block.shape for block in result.data])

data = result[1]

# A format-aware one-liner: picks a sensible plot for whatever this block
# actually is. Check nucleus-cdk's own fit_kinetics(), ratio(), normalize(),
# and the rest of PlateReaderData's own methods before hand-rolling
# something a built-in method may already do.
g = data.plot()
g.savefig(OUT)
print(f"wrote {OUT}")
