# Probe hosting on Vercel

This document defines the two-stage move of the three observation probes to a
dedicated Vercel project. Phase A prepares the repository without changing the live
GitHub Pages routes; phase B switches the links only after the new deployment is
verified.

## Layout and current state

The probes use pattern 2: the main Global Executables site remains on GitHub Pages,
while a separate Vercel project serves only the static files under
`playground/probes/`. Vercel publishes the contents of `dist-probes/` at the output
root, so the three entry points are `/map/`, `/preflight/`, and
`/policy-compare/` rather than paths below a `/probes/` prefix.

The repository is currently prepared for phase A. The owner still needs to create and
verify the Vercel project; the existing Pages build and links remain authoritative
until phase B is approved.

## Two-phase migration

Phase A adds the Vercel build configuration, Web Analytics snippet, permitted custom
events, tests, and this operating note. GitHub Pages continues to publish the probes,
and the main Playground continues to link to the Pages copies.

Phase B must happen in a separate pull request only after the Vercel URL is fixed and
the owner has completed a final check. That change will stop
`tools/build_playground.py` from copying probes into the Pages output and will replace
the two probe links in `playground/index.html` with the Vercel URLs. Deploying and
checking the new destination before removing the old copies avoids a window in which
the main-site links return 404.

After phase B, the old GitHub Pages `/probes/...` URLs will return 404. GitHub Pages
does not provide a redirect mechanism for these paths, and this is an accepted
migration constraint.

## Vercel build

The repository-root `vercel.json` deliberately supplies both `buildCommand` and
`outputDirectory`. Omitting the build command lets Vercel select its instant-static
path; in that mode `/_vercel/insights/*` is not available and Web Analytics does not
work. The configured dependency-free shell command copies the complete
`playground/probes/` tree into `dist-probes/` without using Python or Node.

## Owner steps for phase A

The owner will import this repository as a separate Vercel project, keep the repository
root as the project root, and use the Git integration so pushes to `main` deploy the
configuration in `vercel.json`. The owner will enable Web Analytics in the project,
verify the three probe routes and `policy-compare/result.json`, and record the stable
deployment URL. Detailed dashboard and project-creation steps are delivered separately.

The phase-B pull request is allowed only after that URL is fixed and the owner has
confirmed the deployed pages and analytics setup. Creating the Vercel project, changing
DNS, and performing phase B are outside phase A.
