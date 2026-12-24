# Cytosol lifetime 1: pre-incubating the full reaction at 37 °C

Source: this is one of four experiments in the DevNote "Characterizing the Limited Operational Lifetime of Cytosol Reactions" (https://github.com/nucleus-eng/nucleus-devnote-archive-1/tree/main/devnotes/2026-yadav-cytosol-lifetime). The project page for Cytosol lifetime lists all four.

Build date: 2026-05-06. Plate reader: Cytation3, kinetic GFP read every 5 minutes for 6 hours at 37 °C, 10 µL reactions in a 384-well plate, three replicate wells per condition.

## Aim

Test whether Cytosol components lose activity at 37 °C when nothing is being made. The full reaction mix, without DNA, sits at 37 °C for 0, 30, 60, 90 or 120 minutes. Then DNA is added and GFP is read for 6 hours.

## What we did

We assembled a 35 µL mastermix per reaction without DNA and incubated it at 37 °C for the times above. We then added pOpen-deGFP template (3 nM final) and dispensed 10 µL in triplicate into a 384-well plate. A PURExpress reaction and a 1 µM fluorescein well serve as references.

```{platemap} build/platemap.csv
```

## Results

Yield falls as the pre-incubation gets longer. At the last read it is about 86% of the untreated control after 30 minutes, 60% after 60 minutes, 35% after 90 minutes and 13% after 120 minutes. No protein was being made during the incubation, so something is lost while the mix sits at 37 °C.

This points to something that is lost while the mix sits at 37 °C. It could be a macromolecule such as PMix or ribosomes, or a small molecule such as SMix or tRNA.

```{figure} figures/kinetics.svg
:label: kinetics

GFP fluorescence over time for each pre-incubation time, mean of three wells with a band for the spread.
```

```{figure} figures/yield-vs-control.svg
:label: yield-vs-control

GFP yield at the last read, as a percent of the untreated control, per condition. Dots are single wells.
```

## Next

Experiment 2 asks whether tRNA charging, which could burn energy during the wait, is the cause.
