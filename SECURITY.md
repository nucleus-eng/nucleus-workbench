# Security policy

GitHub lets you report a vulnerability privately, through a form on this repository's Security tab. Open that tab and click "Report a vulnerability". This opens a private draft that only you and the project's maintainers can see.

## What counts as a vulnerability here

Report any of these through that form.

- A way to read or write a file outside one container's own folder, past the data-root check in `_container_dir`.
- A way to read the stored Anthropic API key or GitHub token, from another container, another request, or the network.
- A way to bypass the hosted web build's access gate or its spend cap.

A bug that does not expose data or bypass a control is not a security report. File it as a normal GitHub issue instead.

## Out of scope

`plugins/vizarr/vizarr-vendor/` carries a vendored, pre-built copy of a third-party viewer. Report a bug in that code to its own project, not here.

## What to expect

A maintainer acknowledges a new report within 5 business days. After that, the maintainer and the reporter agree on a fix timeline together, based on the report's severity.

## Supported versions

Nucleus Bench ships no numbered releases yet. Every report applies to the current `main` branch.
