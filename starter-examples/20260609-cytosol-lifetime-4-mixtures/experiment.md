# Cytosol lifetime 4: pre-incubating pairs and the triple mix

Source: this is one of four experiments in the DevNote "Characterizing the Limited Operational Lifetime of Cytosol Reactions" (https://github.com/nucleus-eng/nucleus-devnote-archive-1/tree/main/devnotes/2026-yadav-cytosol-lifetime). The project page for Cytosol lifetime lists all four.

Build date: 2026-06-09. Plate reader: Cytation3, kinetic GFP read every 5 minutes for 6 hours at 37 °C, 10 µL reactions in a 384-well plate, three replicate wells per condition.

## Aim

Find which combination of components causes the loss. Pairs and the triple mix of SMix, PMix and ribosomes are incubated for 2 hours at 37 °C before the reaction is assembled.

## What we did

Mixtures of two or three components sat at 37 °C for 2 hours. We then added the remaining parts and measured GFP for 6 hours. A reaction built from fresh parts is the control.

```{platemap} build/platemap.csv
```

## Results

SMix with PMix gives a modest drop, to about 71% of the control. SMix with ribosomes (about 103%) and PMix with ribosomes (about 95%) give no clear drop. The triple mix of SMix, PMix and ribosomes gives by far the largest drop, to about 9%.

The loss therefore needs all three together. A likely cause is a background process that uses up ATP and GTP, driven by the translation factors in PMix acting on ribosomes.

```{figure} figures/kinetics.svg
:label: kinetics

GFP fluorescence over time for each pre-incubated mixture.
```

```{figure} figures/yield-vs-control.svg
:label: yield-vs-control

GFP yield at the last read, as a percent of the control. Dots are single wells.
```

## Next

Together the four experiments rule out translation-coupled depletion and single-component decay. The DevNote discusses the background-drain explanation.
