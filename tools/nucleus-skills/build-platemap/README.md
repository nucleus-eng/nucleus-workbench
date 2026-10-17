# build-platemap checker scripts

`check-platemap.py` and `platemap_common.py`, pulled from `nucleus-eng/nucleus-skills`'s `build-platemap` skill (`plugins/nucleus/skills/build-platemap/scripts/`). Both are standard library Python and run on their own, no install step.

Pull fresh from that repo rather than hand-editing a copy here, the same convention `nucleus-skills` itself uses for its own vendored files. Run against this project's own platemaps like so:

```bash
python3 tools/nucleus-skills/build-platemap/check-platemap.py <platemap.csv> --instrument platereader --plate 384 --provenance <platemap>.provenance.yaml
```
