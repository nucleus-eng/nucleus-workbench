# Cytosol lifetime 2: leaving out DNA and tRNA during pre-incubation

Source: this is one of four experiments in the DevNote "Characterizing the Limited Operational Lifetime of Cytosol Reactions" (https://github.com/nucleus-eng/nucleus-devnote-archive-1/tree/main/devnotes/2026-yadav-cytosol-lifetime). The project page for Cytosol lifetime lists all four.

Build date: 2026-05-21. Plate reader: Cytation3, kinetic GFP read every 5 minutes for 6 hours at 37 °C, 10 µL reactions in a 384-well plate, three replicate wells per condition.

## Aim

Test whether tRNA charging drains the energy supply during the wait. The mix is incubated for 2 hours at 37 °C without both DNA and tRNA, and these are added back just before the read.

## What we did

The mastermix held SMix, PMix, ribosomes and RNase inhibitor. After 2 hours at 37 °C we added DNA template and tRNA and measured GFP for 6 hours. An untreated reaction is the control, and a 1 µM fluorescein well is the reference.

```{platemap} build/platemap.csv
```

## Results

Leaving out tRNA did not rescue the yield. The pre-incubated reaction reaches only about 19% of the untreated control. So tRNA charging is not the main cause of the loss.

Two explanations remain. A single component could be unstable at 37 °C, or a different process could use up energy.

```{figure} figures/kinetics.svg
:label: kinetics

GFP fluorescence over time, untreated against 2 hours without DNA and tRNA.
```

```{figure} figures/yield-vs-control.svg
:label: yield-vs-control

GFP yield at the last read, as a percent of the untreated control. Dots are single wells.
```

## Next

Experiment 3 incubates each component on its own, to find an unstable one.
