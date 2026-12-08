# Probe hosting on Vercel

This document records the completed two-stage move of the three observation probes to
a dedicated Vercel project. Phase A prepared the repository without changing the live
GitHub Pages routes; phase B switched the links after the new deployment was verified.

## Layout and current state

The probes use pattern 2: the main Global Executables site remains on GitHub Pages,
while a separate Vercel project serves only the static files under
`playground/probes/`. Vercel publishes the contents of `dist-probes/` at the output
root, so the three entry points are `/map/`, `/preflight/`, and
`/policy-compare/` rather than paths below a `/probes/` prefix.

Phase B is complete. The Pages build no longer copies `playground/probes/` into its
output, and the two probe links on the main Playground point to
`https://probes.asopi.tech/preflight/` and `https://probes.asopi.tech/map/`.
The dedicated Vercel project is now authoritative for all three probes.

## Two-phase migration

Phase A added the Vercel build configuration, Web Analytics snippet, permitted custom
events, tests, and this operating note. During phase A, GitHub Pages continued to
publish the probes, and the main Playground continued to link to the Pages copies.

Phase B happened in a separate pull request after the Vercel URL was fixed and the
owner completed a final check. It stopped `tools/build_playground.py` from copying
probes into the Pages output and replaced the two probe links in
`playground/index.html` with the Vercel URLs. Deploying and checking the new
destination before removing the old copies avoided a window in which the main-site
links returned 404.

The old GitHub Pages `/probes/...` URLs now return 404. GitHub Pages does not provide
a redirect mechanism for these paths, and this is an accepted migration constraint.

## Vercel build and deployment

The repository-root `vercel.json` deliberately supplies both `buildCommand` and
`outputDirectory`. Omitting the build command lets Vercel select its instant-static
path; in that mode `/_vercel/insights/*` is not available and Web Analytics does not
work. The configured dependency-free shell command copies the complete
`playground/probes/` tree into `dist-probes/` without using Python or Node.

Production deploys from the generated `probes-deploy` branch. The publish workflow
copies the probe tree and `deploy/probes/vercel.json` into that branch, so the deployed
configuration keeps the canonical-host redirects while serving the already-staged
static files from the branch root. Redirect changes must keep the rules in the root
and deploy configurations identical.

## Owner steps completed for phase A

The owner imported this repository as a separate Vercel project, kept the repository
root as the project root, and used the Git integration so pushes to the generated
`probes-deploy` production branch deploy its `vercel.json`. The owner enabled Web
Analytics in the project, verified the three probe routes and
`policy-compare/result.json`, and recorded the stable deployment URL. Detailed
dashboard and project-creation steps were delivered separately.

The phase-B pull request was allowed only after that URL was fixed and the owner had
confirmed the deployed pages and analytics setup. Creating the Vercel project,
changing DNS, and performing phase B were outside phase A.
