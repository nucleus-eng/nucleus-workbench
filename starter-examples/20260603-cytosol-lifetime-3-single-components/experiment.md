# Cytosol lifetime 3: pre-incubating each component alone

Source: this is one of four experiments in the DevNote "Characterizing the Limited Operational Lifetime of Cytosol Reactions" (https://github.com/nucleus-eng/nucleus-devnote-archive-1/tree/main/devnotes/2026-yadav-cytosol-lifetime). The project page for Cytosol lifetime lists all four.

Build date: 2026-06-03. Plate reader: Cytation3, kinetic GFP read every 5 minutes for 6 hours at 37 °C, 10 µL reactions in a 384-well plate, three replicate wells per condition.

## Aim

Find out whether any one component is unstable at 37 °C. SMix, PMix, ribosomes, tRNA, RNase inhibitor (RIM) and DNA are each incubated alone for 2 hours, then used to build a normal reaction.

## What we did

Each component sat alone at 37 °C for 2 hours. Reactions were then assembled from the incubated part and fresh copies of the rest, and 10 µL went into a 384-well plate in triplicate. A reaction built from fresh parts is the control.

```{platemap} build/platemap.csv
```

## Results

No single component lost activity, with one exception. Reactions with pre-incubated SMix, PMix, ribosomes, tRNA or RNase inhibitor reach 103 to 107% of the control. The reaction with pre-incubated DNA reaches about 51%. This is probably DNA breakdown by contaminating DNases.

The result is odd. The full mix loses activity after 2 hours, yet each part is stable alone. The loss must need several components together.

```{figure} figures/kinetics.svg
:label: kinetics

GFP fluorescence over time for each single pre-incubated component.
```

```{figure} figures/yield-vs-control.svg
:label: yield-vs-control

GFP yield at the last read, as a percent of the control built from fresh parts. Dots are single wells.
```

## Next

Experiment 4 incubates pairs and the triple mix of SMix, PMix and ribosomes.
