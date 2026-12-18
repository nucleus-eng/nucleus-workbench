# Nucleus Bench

A scientist's experiment record today sits split across a spreadsheet, a lab notebook, and a plate reader's own export, and the three rarely agree. We build Nucleus Bench to close that gap, as part of the Nucleus ecosystem for synthetic cell engineering. One app takes an experiment from a plate layout to a published GitHub record, checking every step against the experiment's own files along the way.

![The Design screen, checking a real plate layout against its experiment's other files](docs/screenshot-design.jpg)

## The Screens

- Design: the app checks a plate layout against the experiment's other files, and flags a well that does not match. The layout follows the [Nucleus platemap tutorial](https://docs.nucleus.engineering/guides/platemap-tutorial/)'s own column rules: one row per well, with `Well`, `Name`, `Type`, and the rest of its required columns.
- Write: the scientist writes up the experiment as a live-previewed MyST document.
- Analyze: the scientist runs figures and statistics against the experiment's own data, through [nucleus-cdk](https://pypi.org/project/nucleus-cdk/), the Cell Development Kit (CDK) behind Nucleus's own [kinetics tutorial](https://docs.nucleus.engineering/guides/kinetics-tutorial/main/).
- Pack and push: the app commits the finished record to a GitHub repository, as one container. A later, separate step bundles a container like this into a [Developer Note](https://devnotes.nucleus.engineering/), the write-up Nucleus uses to document one result end to end. A Developer Note is open and Jupyter-based: its code, data, and decisions travel together as one package.

## Where This Stands

Nucleus Bench is early. No packaged installer exists yet. See [CONTRIBUTING.md](CONTRIBUTING.md) to set up a development checkout and run the app from source.

## License

Nucleus Bench is released under the [MIT license](LICENSE).
