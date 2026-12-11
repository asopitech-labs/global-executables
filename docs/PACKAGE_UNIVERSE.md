# Package universe: release dates and dependency edges

Issue [#191](https://github.com/asopitech-labs/global-executables/issues/191)
tracks this work. This document defines the first implementation phase; it does
not authorize a production-wide crawl.

## Purpose and identity

The visual model calls an ecosystem a **galaxy**, a provider package a **star**,
direct dependency edges **constellations**, and an executable/CLI a **quasar**.
The data model keeps the less poetic identities explicit:

```text
command -> provider(ecosystem, package) -> package-universe record
                                      \-> direct dependency package names
```

`ecosystem + package` is the package foreign key. The same package reached by
two install routes is one star, not a collision. Executable collisions remain
claims by different provider packages to the same command name; this phase does
not change that policy.

Birth is the earliest known first-version publication/registration timestamp in
the registry's release history. The last-version timestamp is the most recent
publication time in that history, not the crawl time and not the project-page
modification time. A later visualization may decay brightness from that
last-version timestamp, but canonical data stores facts rather than a
score.

## Canonical record and dictionary layout

[`schema/package-metadata.schema.json`](../schema/package-metadata.schema.json)
is the strict contract. Unknown releases are `null`; missing dependency metadata
uses `dependency_status: unavailable`, while a known empty dependency set uses
`known` plus `[]`. Each release carries the exact metadata URL that established
it, and each acquisition carries source URL, UTC collection time, and method.

Records are deterministic two-space JSON at:

```text
data/packages/{ecosystem}/{package-shard}/{safe-package-filename}.json
```

The existing provider's `ecosystem` and `package` fields resolve this path.
Scoped npm names and other path-unsafe package names use the same SHA-256-safe
filename rules as executable records. `Dataset.get_package()` works for both a
local dictionary checkout and the existing remote on-demand reader.

Dependency edges describe declarations of `dependency_version`, normally the
registry-selected current stable version. They are
not a solved lock graph. The record preserves the declared requirement, kind,
optional flag, and target expression where the registry supplies them.

## Phase 1 collectors

| Ecosystem | Version dates | Dependencies | Acquisition |
| --- | --- | --- | --- |
| PyPI | Earliest and most recent file upload across releases | `info.requires_dist` for `info.version` | One project-level JSON response |
| npm | Earliest and most recent version entries in full packument `time` | Runtime, development, peer, optional, and accepted maps for `dist-tags.latest` | One full packument |
| crates.io | Earliest and most recent `versions.csv.created_at`, including a later yanked publication as history | `dependencies.csv` joined to the latest non-yanked selected version and target crate | One official daily database dump, no per-crate API sweep |
| RubyGems | Earliest and most recent `created_at` in the versions API | Runtime and development dependencies for current gem `version` | Two API reads per gem, paced below the published 10 requests/second limit |

The bounded crates.io pilot may use two official API reads per named crate so a
2.47 GB daily dump is not downloaded merely to test five names. That pilot path
is paced at one request/second. Registry-scale collection must use the database
dump collector in the preceding row.

The collectors preserve an unknown instead of borrowing project creation dates,
repository commit dates, package archive mtimes, or semantic-version ordering as
a timestamp. PyPI release time is the earliest upload for that release because a
release can contain several files uploaded seconds apart. crates.io selection
uses publication order from the dump; it does not infer recency from semver.

## Bounded queue, politeness, and recovery

The HTTP pilot accepts a fixed package-name file, hashes the ecosystem plus
sorted population, and refuses to reuse a checkpoint with a different queue.
It checkpoints every package verdict atomically. Successful names are skipped
on restart; failed names remain pending with bounded diagnostic text. The caller
sets a package budget per pass.

Requests reuse the registry crawler's identifying User-Agent, bounded retries,
`Retry-After` handling, timeouts, and per-host token buckets. RubyGems is paced
at no more than 10 API requests/second. The crates collector uses the bulk dump
recommended by crates.io instead of a package loop. A later distributed rollout
must assign queue/hash ranges through the existing work ledger so CI and boosters
cannot own the same unit.

## Bounded pilot

The first PR ran a small, named-package pilot at 2026-12-11 17:10 JST
(collection timestamp `2026-12-11T08:10:00Z`). The sample deliberately uses
well-known packages to exercise non-empty history and dependency shapes; it is
not a registry-wide yield estimate.

| Source | Named packages | Endpoint requests | Records with both dates | Direct dependency edges | Final failures | Final 429 / timeout failures | Elapsed |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| PyPI (`black`, `pip`, `poetry`, `pytest`, `requests`) | 5 | 5 | 5 | 60 | 0 | 0 / 0 | 0.930 s |
| npm (`commander`, `eslint`, `prettier`, `typescript`, `vite`) | 5 | 5 | 5 | 194 | 0 | 0 / 0 | 5.027 s |
| RubyGems (`bundler`, `rails`, `rake`, `rspec`, `rubocop`) | 5 | 10 | 5 | 26 | 0 | 0 / 0 | 2.083 s |
| crates.io API pilot (`bat`, `cargo-edit`, `ripgrep`, `serde`, `tokio`) | 5 | 10 | 5 | 131 | 0 | 0 / 0 | 10.680 s |

The four runs collected 20/20 dated package records and 411 direct dependency
edges in 30 endpoint requests. The elapsed figures are wall-clock observations
from this single run, not throughput promises. No package records or queue state
from the pilot are committed to `main`. A HEAD request measured the 2026-12-11
official crates.io dump at 2,473,759,697 bytes, so the five-crate pilot used the
paced API path rather than transferring the full bulk snapshot.

## Remaining ecosystems

Each later phase must first document its ecosystem-specific meaning of birth,
latest release, selected version, and direct dependency; review rights and API
policy; then run a bounded pilot.

- Go: use the module index/proxy timestamps for versions and `.mod` requirements
  for the selected version. Module paths, `/vN` identities, replacements, excludes,
  retracts, and tool submodules require explicit handling.
- Packagist: Composer v2 metadata exposes version times and `require`/
  `require-dev`; reuse the static-file concurrency ceiling and current feed/rotation
  ownership.
- NuGet: join catalog registration times and dependency groups for the selected
  package version; retain target framework groups rather than flattening them.
- Conan: recipe revisions and package binaries do not share one version timeline;
  define the star as the recipe reference before collecting requirements.
- Debian, Ubuntu, Arch, MSYS2 and other OS repositories: package indexes generally
  expose current versions and dependencies but not first registration. Store birth
  as unknown unless an official snapshot/history source establishes it; preserve
  architecture, distribution release, alternatives and virtual-package semantics.
- Homebrew: formula API/history can supply current version and dependencies, but
  first appearance requires official repository history; bottles are routes, not
  separate stars.
- Scoop, winget, vcpkg and xmake: manifests/recipe repositories can supply current
  dependency declarations. First registration needs repository history and must
  not be guessed from a current file timestamp.
- Hackage, pub.dev, Julia General, CPAN, Hex and SwiftPM: prefer their bulk index or
  versioned registry. Dynamic build files must not be executed merely to discover
  dependencies.
- Maven Central/Gradle and CRAN remain deferred for executable-name coverage, but
  package-universe support can be evaluated separately only after the star identity
  and direct-dependency contract are defined.

Production rollout is a separate PR: it must add publication manifests/counts,
dictionary validation, work-ledger ownership, and a retention/update policy before
the generated `data/packages/**` tree becomes part of scheduled refreshes.
