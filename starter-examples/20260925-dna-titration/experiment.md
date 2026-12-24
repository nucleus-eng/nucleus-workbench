# EsaO-mNG / [EsaO]2-mNG DNA template titration +/- AHSL

Build date: 2026-09-25. See `build/provenance.yaml` for a note on a date mismatch inside the platemap file itself.

## Aim

A previous titration held sensor DNA at 12 nM and varied EsaR. That run showed no difference between the on and off states. This build lowers the sensor DNA concentration instead. The aim is to test whether excess DNA was the cause.

## What we did

We fixed pre-expressed EsaR at 14 µL, the highest dose used previously. We varied sensor DNA from 0.1 nM to 9 nM, across both the single-operator (EsaO-mNG) and dual-operator ([EsaO]2-mNG) reporter constructs. Half of each condition received 5 µM AHSL. The plate ran on a Synergy2 plate reader.

```{platemap} build/platemap.csv
```

## Observations

Repression failed above 1 nM DNA. At 0.5 nM and 0.1 nM, fluorescence fold change reached about 2 and 1.5. Fluorescence yield at these lower DNA amounts still matched the constitutive control. The carryover from pre-expressed EsaR likely supplies extra reaction capacity, beyond the repressor itself.

## Next

The 2026-09-26 build tests whether a longer EsaR pre-expression time changes this result.


```{figure} figures/fig-01.svg
:label: fig-01

0.1 nM sensor DNA at 7 µL pre-expressed EsaR and 5 µM AHSL, single operator against dual operator.
```
