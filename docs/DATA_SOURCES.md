# Data sources and rights

This page lists every external source that the Global Executables collectors,
crawlers, workflows and tools read, what is taken from each, the license and
terms that apply, the attribution each source asks for, and whether this
project complies today. It was compiled from the code on `main` and from the
primary documents linked in each section, checked on 2026-10-19 and with the
npm package-universe route rechecked on 2026-12-18. It is a
record of what we found, not legal advice. Anything we could not confirm from
a primary document is marked **unverified**.

`tests/test_data_sources_doc.py` fails when a host that appears in a collector,
crawler, tool, workflow, Dockerfile or the playground is missing from this page.

## Installation-method references

The installation resolver links package-manager command documentation for users.
It does not fetch these pages or copy their content into the dictionary. These
links establish command syntax, not whether an indexed package is available or
installs the expected executable on a particular target:

- `manpages.debian.org`: Debian apt-get manual.
- `docs.brew.sh`: Homebrew install command manual.
- `docs.npmjs.com`: npm install command manual.
- `pip.pypa.io`: pip install command manual.

## Package Universe reference links

Package details link to package or catalog pages. These links open when a
visitor follows them. The visualization reads its dictionary snapshot to
display package metadata and dependencies.

- `vcpkg.io`, `xrepo.xmake.io` and `conan.io` link to C/C++ package or recipe pages.
- `www.nuget.org`, `pub.dev`, `hex.pm`, `pkg.go.dev` and `hackage.haskell.org`
  link to package or module pages.
- `www.npmjs.com`, `juliahub.com`, `metacpan.org`, `packagist.org`,
  `pypi.org`, `rubygems.org` and `crates.io` link to package pages.
- `scoop.sh` opens a Scoop catalog search, and `winget.run` links to a WinGet
  package entry in a third-party catalog.

## What the dataset contains

The published dataset (the `dictionary` branch, the GitHub Pages playground and
the MCP server) contains, for each executable name: the name, the ecosystem,
the provider package name and version, a repository or homepage URL as the
upstream declares it, the source URL the evidence came from, and how the name
was derived. It does not contain package archives, source code, descriptions,
READMEs, maintainer data or download counts. A command name and the fact that
a package installs it are facts about the package.

### Inventory observations are separate from upstream acquisition

Inspecting packages already present on a local PC or inside a container, and
publishing their names, versions, executable names and observed state, is the
inventory workflow. This page does not classify that observation or factual
state publication as a rights gap. It does not redistribute package contents.

The rights and policy questions recorded below concern different actions:
requesting data from an external service, copying a third-party dataset, or
redistributing third-party source/fixture excerpts. Image/OS provisioning and
runtime license conditions belong to provisioning, not to the inventory output.
An upstream software license or an unreviewed host license must not be used on
its own to label local package inspection or publication of factual state as
restricted. A missing external-service terms reference is likewise not a
finding against the local inventory workflow.

## Summary

Status values: **OK** means we found no conflict with the source's published
terms. **Gap** means something has to change or be decided; the per-source
notes say what. **Unverified** means the source publishes no terms we could find
or a point could not be confirmed.

| Source | Hosts | What we take | Data license | Terms and usage policy | Attribution required | Status |
|---|---|---|---|---|---|---|
| npm registry | registry.npmjs.org, api.npmjs.org, replicate.npmjs.com | Monthly-download-ranked high-value seed from registry search, abbreviated/full packuments, downloads API, `bin`, factual package creation/release times and selected-version direct dependency declarations; ID-only change feed and package-name index. Published package-universe records carry the exact source URL and UTC acquisition time. | Not stated for factual registry metadata; package contents remain under each package's license and are not copied into package-universe records | npm Open-Source Terms; Public APIs allowed; under 5 million requests a month | No | OK |
| PyPI | pypi.org, files.pythonhosted.org; optional authenticated seed from BigQuery `bigquery-public-data.pypi.distribution_metadata` via cloudresourcemanager.googleapis.com, with provenance and license links to console.cloud.google.com and creativecommons.org | Simple JSON project list, project JSON release upload times and current `requires_dist`, entry points read from wheels and sdists | HTTP metadata license not stated; files under each project's license; BigQuery table and data under CC BY 4.0 | PyPI Terms of Service and API policies | BigQuery-derived records carry attribution, license link, provenance, and a change notice in the dictionary | OK; recurring production uses only authentication-free PyPI HTTP APIs |
| crates.io | static.crates.io, index.crates.io, crates.io | `bin_names`, version publication times and current direct dependencies from the daily database dump | Not stated in the dump | crates.io Data Access Policy | No | OK |
| Go module mirror and index | proxy.golang.org, index.golang.org | Module list, versions, `.mod` files, module zips (`package main` directories) | Each module's own license | Go module services page; `/cached-only` for bulk use | No | OK |
| pkg.go.dev API | pkg.go.dev | `name == "main"` packages of a module | Not stated | API documentation: 45 queries per second per IP block | No | OK; terms of service **unverified** |
| RubyGems.org | rubygems.org, s3-us-west-2.amazonaws.com/rubygems-dumps (S3 XML namespace: s3.amazonaws.com) | Gem metadata JSON and `.gem` files (`executables`), weekly sanitized PostgreSQL dump, compact index checksums, versions/creation times and current runtime/development dependencies | Not stated for metadata; gems under each gem's license | RubyGems.org Terms of Service; 10 requests per second for API; public data-dump guidance | No | OK |
| Packagist | repo.packagist.org, packagist.org | Composer v2 metadata (`bin`), metadata change feed | Not stated | Packagist API best practices: `mailto` in User-Agent, at most 10 (or 20 for static files) concurrent requests | No | **Accepted risk** (repository URL identifies the client; no e-mail is disclosed) |
| NuGet | api.nuget.org, azuresearch-usnc.nuget.org | Search results, `.nupkg` files (tool commands), catalog | Not stated for metadata; packages under each package's license | NuGet.org Terms of Use; rate limits page | No | OK |
| ConanCenter | center2.conan.io, codeload.github.com (conan-io/conan-center-index), api.github.com | Recipe index, package manifests, recipe change feed | Recipes: MIT; manifests not stated | conan.io Terms and Conditions (website); GitHub terms | No | OK; center2 terms **unverified** |
| vcpkg | codeload.github.com (microsoft/vcpkg) | Port files (`vcpkg_copy_tools`) | MIT | GitHub terms | Only for copied excerpts | OK (excerpts noticed in `NOTICE`) |
| xmake-repo | codeload.github.com (xmake-io/xmake-repo) | Package recipes (`set_kind("binary")`) | Apache-2.0 | GitHub terms | Only for copied excerpts | OK (excerpt noticed in `NOTICE`) |
| Coursier Main and Contrib | raw.githubusercontent.com (coursier/apps) | App keys and explicit launcher `name` values | Repository license not stated; factual names only | GitHub terms | No | **Unverified** (repository license not stated) |
| JBang default catalog | raw.githubusercontent.com (jbangdev/jbang-catalog) | Installable alias names; templates excluded | Repository license not stated; factual names only | GitHub terms | No | **Unverified** (repository license not stated) |
| SDKMAN candidates | api.sdkman.io, broker.sdkman.io, candidate vendor artifact hosts | Executable and symlink basenames in the stable linuxx64 distribution directory SDKMAN adds to PATH | SDKMAN CLI/API source is Apache-2.0; candidate artifacts retain their own licenses; factual names only | SDKMAN and candidate-host terms; no common artifact policy found | No | **Unverified** (candidate-host terms vary) |
| Hackage | hackage.haskell.org | Public, potentially buildable executable component names from each latest Cabal manifest in `01-index.tar.gz` | Each package uses its declared open-source license; factual names only | Hackage's bulk security index is the package-manager update path; no numeric request limit found | No | OK |
| pub.dev | pub.dev | Package-name catalog, hosted-package version history, publication times and selected-version direct dependencies | Not stated for registry metadata; packages retain their declared licenses | Public API used by the official Dart tooling; no numeric request limit found | No | **Unverified** (metadata terms not stated) |
| Julia General registry | github.com (JuliaRegistries/General) | Registry package names, version entries, Git registration times, yanks and selected-version dependency/compatibility ranges | MIT | GitHub Terms of Service | Only for copied content; factual metadata only | OK |
| MetaCPAN | fastapi.metacpan.org | Authorized released-distribution history, latest status, release dates and selected-release prerequisites | Not stated for API metadata; distributions retain their licenses | Public MetaCPAN API; no numeric request limit found | No | **Unverified** (metadata terms not stated) |
| Hex | repo.hex.pm | Signed repository package-name index and per-package release metadata, publication times, retirements and selected-release dependencies | Not stated for repository metadata; packages retain their licenses | Repository protocol used by the official Hex client; no numeric request limit found | No | **Unverified** (metadata terms not stated) |
| Debian | deb.debian.org | `Contents-amd64.gz` file lists | Not stated for index files | No published usage terms found | No | **Unverified** |
| Ubuntu | archive.ubuntu.com | `Contents-amd64.gz` file list (noble) | Not stated for index files | Canonical IP rights policy (trademarks, redistribution of Ubuntu) | No | **Unverified** |
| Arch Linux | geo.mirror.pkgbuild.com | `.files` databases (core, extra, multilib) | Not stated for index files | Arch Linux Terms of Service cover interactive services | No | **Unverified** |
| MSYS2 | repo.msys2.org | `.files` databases (msys, mingw64, ucrt64, clang64) | Not stated for index files | No published usage terms found | No | **Unverified** |
| Homebrew | formulae.brew.sh | `formula.json` (`executables`, aliases; current version/dependencies inspected but package-universe dates excluded) | BSD-2-Clause (homebrew-core, formulae.brew.sh) | Public JSON API documentation | Only for copied content | OK |
| Scoop buckets | GitHub repositories / codeload.github.com (10 buckets) | Manifest `bin`, `shortcuts`, selected version/dependencies, and version-bearing Git publication events | Unlicense, MIT or CC0-1.0, per bucket | GitHub terms | Only for copied content | OK |
| winget | cdn.winget.microsoft.com and microsoft/winget-pkgs | `source.msix` index (`Commands`, indexed versions) and manifest snapshot (`ReleaseDate`, package dependencies) | Manifests: MIT; CDN index file itself not stated | Not found for the CDN | No | **Unverified** |
| Windows container images | mcr.microsoft.com | File names on the default PATH inside Server Core and Nano Server layers | Image provisioning: Microsoft Software Supplemental License; output: factual names only | Provisioning conditions are separate from inventory | No | OK (inventory and factual state publication) |
| macOS base system | none (GitHub-hosted macOS runner) | File names in system directories of the runner | OS provisioning: Apple software license; output: factual names only | Runner provisioning is separate from inventory | No | OK (inventory and factual state publication) |
| Shell built-ins | none (shells in debian, alpine, fedora images); pubs.opengroup.org and learn.microsoft.com cited | Built-in names from `compgen -b` and equivalents; embedded lists for `sh` and `cmd` | Names only; shells under their own licenses | Docker Hub terms for the images | No | OK |
| Vercel Web Analytics | api.vercel.com | Daily aggregate counts of name checks by result and referrer hostname; no queried name values | Vercel service data; aggregate report facts only | Vercel Web Analytics API and Vercel terms | No | OK; existing analytics only, no raw-event drain |
| PyPI Stats | pypistats.org | Weekly rolling aggregate downloads for `global-executables`, excluding known mirrors | Derived from the PSF public PyPI download dataset; API response license not separately stated | PyPI Stats API etiquette and IP rate limit | No | **Unverified** (API response license not separately stated; one cached request per week) |
| GitHub | github.com, codeload.github.com, api.github.com, raw.githubusercontent.com | Repository archives above; compare API for ConanCenter; hosting and rolling aggregate traffic for this project | Per repository; aggregate traffic report facts only | GitHub Terms of Service and Acceptable Use Policies | No | OK |

## Per-source notes

### npm registry

- Code: `tools/npm_critical_catalog.py` reads
  `https://registry.npmjs.org/-/v1/search` for four 250-result pages of each
  unscoped `a-z`/`0-9` and scoped `@a-@z` segment, using npm's default ranking
  and each result's attached monthly downloads. It then reads abbreviated
  packuments from `https://registry.npmjs.org/<encoded-name>` for two dependency
  expansion rounds. Recurring dependency names get monthly counts from
  `https://api.npmjs.org/downloads/point/last-month/<encoded-names>`; unscoped
  names use batches of at most 128, while scoped names are fetched individually.
  The tool selects by monthly downloads descending and name ascending, then writes
  the top 2,500 names alphabetically to `data/production/npm-critical-packages.txt`.
  This is an initial high-value seed, not the broad npm catalog tracked by
  issue #54. `internal/registryinspect/npm.go` reads
  `https://registry.npmjs.org/<name>/latest` for that seed and keeps `bin`.
  `tools/npm_registry_crawl.py` reads the same endpoint for a separate broad
  crawl, and `tools/npm_full_catalog.py` obtains package names from
  `https://replicate.npmjs.com/_all_docs`.
  `tools/package_metadata_crawl.py npm-replication` first derives the npm
  collision-bearing npm executable-provider priority queue from the published
  dictionary, then reads
  IDs from `https://replicate.npmjs.com/_changes` starting at the measured
  sequence 151,964,976. It fetches one full packument per changed ID from
  `registry.npmjs.org`, records `time.created`, the last release,
  `dist-tags.latest`, and the selected version's direct dependency declarations,
  and writes source URL plus UTC `collected_at` provenance. Its checkpoint keeps
  failed IDs pending and is published only after the dictionary records.
  `internal/registryinspect/feeds.go` reads
  `https://replicate.npmjs.com/_changes`, and
  `src/global_executables/live_sources.py` reads one package for a smoke test.
  No package tarball is downloaded. The current replication service no longer
  returns documents through `include_docs`; clients read change IDs and fetch
  the corresponding packument from `registry.npmjs.org`.
- Terms: npm Open-Source Terms (https://docs.npmjs.com/policies/open-source-terms).
  Permission 2 allows searching and downloading packages "via application
  programming interfaces that npm publicly documents or makes available for
  public use"; Acceptable Use 9 allows replicating data "from the Public
  Registry using the Public APIs"; Acceptable Use 17 says five million requests
  in a month by one party is not reasonable. Condition 4 restricts sharing npm
  security data; we do not read it.
- Data license: the terms leave package content to its publishers ("You
  decide whether and how to license it") and grant no separate license for
  registry metadata. Package-universe output is limited to factual names,
  timestamps and dependency declarations with acquisition provenance; it does
  not copy package archives, source, descriptions, README text or license text.
  The generated package-name seed and the generated Global Executables dataset
  are distributed under this repository's MIT License.
- Volume: the 2026-11-30 regeneration made 3,992 HTTP attempts: 403 registry
  search attempts, 3,203 abbreviated-packument attempts, and 386 downloads-API
  attempts. It used the 500,000 monthly-download expansion threshold and dependency
  frequency threshold 2. The broad workflow
  budgets 10,000 package reads every four hours, with a 200 ms floor between
  requests on one runner, plus a paginated name-index read on its first run and
  every seven days thereafter. New names append to the existing crawl catalog
  so its cursor remains valid.
  The package-universe change lane is separately bounded at 10,000 packuments
  four times daily with eight workers, a 10,000-ID pending-state cap, a 2 GiB
  transfer cap, and a 4 GiB npm-record cap. Together with the broad crawl's
  configured maximum this stays below five million requests in 30 days.
- Status: OK.

### PyPI

- Code: `internal/registryinspect/pypi.go` reads `/pypi/<project>/json`
  (with a Range read for projects whose JSON is over 8 MB) and downloads the
  wheel or sdist it lists from files.pythonhosted.org to read
  `entry_points.txt` and console scripts. The bounded exhaustive rotation
  revisits every project instead of using PyPI's deprecated XML-RPC changelog.
  `src/global_executables/production.py` uses `https://pypi.org/simple/`.
  The package-universe workflow uses the Simple JSON representation as its live
  population and the project JSON endpoint for birth, last release, selected
  version, and direct requirements. Four workers share a 100 ms host gate; each
  run processes at most 50,000 names, checkpoints its queue, refuses unexplained
  shrinkage, and publishes records before advancing the checkpoint.
  Actions identifies the public repository in the User-Agent. A local booster
  may add a contact value explicitly through `CONTACT`.
  `tools/pypi_distribution_metadata.sql` is the bounded projection of the public
  BigQuery metadata table. `tools/pypi_bigquery_after_auth.sh` can use it for an
  authenticated initial seed after a dry run, a fixed 100 GiB billing ceiling,
  live Simple-name intersection, and PEP 440 selection. The seed writes CC BY
  4.0 attribution and a transformation notice beside the PyPI package records;
  the recurring production lane remains the authentication-free HTTP path.
  A 2026-12-15 alternative-route probe also evaluated deps.dev. Its BigQuery
  dataset requires a Google Cloud account and the BigQuery API. Its
  unauthenticated HTTP API has no full-package enumeration and needs a second
  selected-version requirements request. Generated deps.dev data is CC BY 4.0;
  the production lane does not use it or inherit that attribution requirement.
- Terms: PyPI Terms of Service, effective 2025-02-25
  (https://policies.python.org/pypi.org/Terms-of-Service/), API Terms:
  abuse or excessively frequent requests may lead to suspension. API policies
  (https://docs.pypi.org/api/): no edge rate limit; set a unique User-Agent
  with contact information; spread requests out; "No new integrations should
  use the XML-RPC APIs as they are planned for deprecation."
- Data license: uploaded content keeps its own license; the terms grant PSF
  and users a license to reproduce and distribute content uploaded without a
  license. No separate license is stated for HTTP metadata. PyPI documents the
  BigQuery tables and their data as Creative Commons licensed; derived records
  must carry CC BY 4.0 attribution, a license link, and a change notice rather
  than being presented as MIT-only project data.
- Status: OK. The crawler uses the JSON and Simple APIs plus artifact files;
  it does not use the deprecated XML-RPC API. Its Actions User-Agent uniquely
  identifies the public repository; PyPI describes contact information as
  helpful rather than required, so Actions does not disclose an e-mail address.
  The bounded measurements and route decision are recorded in
  `reports/package-universe-pypi-alt-probe.json`.

### crates.io

- Code: `src/global_executables/registry_artifact.py` downloads
  `https://static.crates.io/db-dump.tar.gz` and reads `bin_names` per version.
  `production.py` names `https://index.crates.io/config.json`, and
  `live_sources.py` calls `crates.io/api/v1` twice for a smoke test.
- Terms: crates.io Data Access Policy (https://crates.io/data-access) points
  bulk users to the database dump; the API is limited to 1 request per second
  with an identifying User-Agent.
- Data license: the README inside the dump (checked on the 2026-10-19 dump)
  states no license; it says the CSV files contain metadata "exactly as it
  was submitted".
- Status: OK.

### Go module mirror, index and pkg.go.dev

- Code: `internal/goproxy/` reads `index.golang.org/index`, and from
  `proxy.golang.org` the `@v/list`, `@latest`, `.mod` and `.zip` of each
  module, using `https://proxy.golang.org/cached-only` for archives first. It
  reads `package main` declarations from the source files in the zip and
  publishes command names only. `internal/goproxy/package_index.go` calls
  `https://pkg.go.dev/v1/packages/<module>` with at least 25 ms between calls.
- Package-universe code: `package_metadata.py` streams `index.golang.org/index`
  with its `since` cursor and retains the first and last index event for each
  provider module. It then reads only the last event's `.mod` through the
  proxy's `/cached-only` endpoint. Index timestamps mean when proxy.golang.org
  first cached a version; they are not upstream repository release times.
- Terms: https://proxy.golang.org/ says users "downloading large numbers of
  modules (e.g. for bulk static analysis)" should use `/cached-only`, which we
  do. pkg.go.dev API documentation (https://pkg.go.dev/v1/api) sets 45 queries
  per second per IP block; our interval keeps us at or under 40. The Google
  terms that govern pkg.go.dev were not checked (**unverified**).
- Data license: module contents are under each module's license; the proxy
  only keeps modules long-term when it detects a suitable license.
- Status: OK.

### RubyGems.org

- Code: `internal/registryinspect/rubygems.go` reads
  `/api/v1/gems/<name>.json` and downloads `/gems/<name>-<version>.gem` to read
  `executables`. `tools/package_metadata_bulk.py` reads the official weekly
  sanitized PostgreSQL dump from the RubyGems-owned `rubygems-dumps` S3 bucket
  for release dates and scoped dependency rows. It uses the compact index
  `/versions` checksum as the incremental change signal; the dump remains the
  full-snapshot source.
- Terms: RubyGems.org Terms of Service (https://rubygems.org/policies/terms-of-service),
  section 3(d): users of the service get a license "to download and reproduce"
  content; other use follows each gem's license. Rate limits
  (https://guides.rubygems.org/rubygems-org-rate-limits/): API and website 10
  requests per second; the team may block IPs in extreme cases.
- Status: OK. The crawler keeps its 16 workers for artifact processing, but a
  process-wide 100 ms request interval gates every RubyGems HTTP request and
  keeps aggregate throughput at or below 10 requests per second.

### Packagist

- Code: `internal/registryinspect/packagist.go` reads
  `https://repo.packagist.org/p2/<vendor>/<package>.json` and keeps `bin`;
  `internal/registryinspect/feeds.go` reads
  `https://packagist.org/metadata/changes.json`.
- Terms: API best practices (https://packagist.org/apidoc): send a User-Agent
  that includes `mailto=you@example.com`; at most 10 concurrent requests, or
  up to 20 if only fetching static files; avoid running scheduled jobs on the
  hour.
- Status: OK. The static-file inspector and local completion booster are hard-capped
  at 20 concurrent requests, while the changes feed uses a separate serial client.
  The schedule (`17 */6 * * *`) avoids the top of the hour. CI forwards its configured
  registry contact in the User-Agent, and the local booster refuses to start without
  `CONTACT`; both User-Agents also identify the public repository.
- Package universe: the production provider lane reads the same official Composer
  v2 P2 static files with 20 workers, refuses to start without `REGISTRY_CONTACT`,
  and records Packagist `published-time`/`time` plus selected-version `require` and
  `require-dev` metadata.

### NuGet

- Code: `src/global_executables/registry_artifact.py` queries
  `https://azuresearch-usnc.nuget.org/query`, downloads packages from
  `https://api.nuget.org/v3-flatcontainer` to read tool command names, and
  `src/global_executables/change_feeds.py` reads
  `https://api.nuget.org/v3/catalog0/index.json`.
- Terms: Microsoft Visual Studio Marketplace and NuGet.org Terms of Use
  (https://www.nuget.org/policies/Terms), section 3: obtaining material
  "through any means other than directly from Microsoft's publicly supported
  interfaces" is prohibited. The search host we use is listed as a
  `SearchQueryService` in the service index (https://api.nuget.org/v3/index.json),
  and the V3 search API is not rate limited
  (https://learn.microsoft.com/nuget/api/rate-limits).
- Status: OK. The search URL is hard-coded rather than read from the service
  index; reading it from the index would follow NuGet's documented client
  behaviour if the host changes.
- Package universe: the production provider lane reads the official SemVer 2
  RegistrationBaseUrl and its page objects. It preserves dependency target
  frameworks and treats the documented 1900 unlisting sentinel as an unknown date.

### ConanCenter

- Code: `src/global_executables/registry_artifact.py` downloads the
  conan-center-index archive from codeload.github.com and reads package
  manifests from `https://center2.conan.io/v2/conans`;
  `src/global_executables/change_feeds.py` uses the GitHub compare API on
  `conan-io/conan-center-index`.
- License: conan-center-index is MIT. No license is stated for the manifests
  served by center2.
- Terms: https://conan.io/terms-conditions covers the conan.io website; we
  found no terms specific to the center2 remote (**unverified**).
- Status: OK; center2 terms unverified.
- Package universe: excluded. The bulk index has recipes and requirements but no
  version publication timestamp. Recipe-repository commit time and crawl time are
  not release records, and the center2 API does not document a bulk source joining
  version registration history to option/settings-dependent dependencies.

### vcpkg and xmake-repo

- Code: `production.py` downloads the archives of `microsoft/vcpkg` (MIT) and
  `xmake-io/xmake-repo` (Apache-2.0) from codeload.github.com and parses
  recipes for installed tools.
- Two vcpkg port files and one xmake-repo recipe are excerpted in
  `fixtures/collectors/` and ship in the source distribution. Their license
  notices were missing; this change adds them to `NOTICE` and adds
  `LICENSES/Apache-2.0.txt`.
- Package universe: the production workflow reads Microsoft's official vcpkg
  [Git registry](https://learn.microsoft.com/vcpkg/concepts/registries) with
  complete commit history. Registry version-add commits establish first and last
  registration events, the [default baseline](https://learn.microsoft.com/vcpkg/users/versioning)
  selects the current version, and that version's immutable `git-tree` supplies
  `vcpkg.json` or legacy `CONTROL` dependencies. A provider without a current
  baseline is excluded instead of selecting an arbitrary retained version. xmake
  is excluded: official [dependency APIs](https://xmake.io/api/description/package-dependencies)
  allow version- and configuration-dependent edges from executable `on_load`
  Lua, so a static bulk parser cannot claim a complete selected dependency graph
  without executing repository code across a declared platform/configuration
  matrix.
- Status: OK after this change.

### Bounded JVM command channels

- Code: `production.py` reads Coursier's Main and Contrib listings from
  `raw.githubusercontent.com/coursier/apps`. The collector uses a descriptor's
  explicit `name`, or its app key when `name` is absent, because those fields
  establish the launcher installed by Coursier. It reads the default JBang
  catalog from `raw.githubusercontent.com/jbangdev/jbang-catalog` and keeps only
  `aliases`, which `jbang app install` exposes as commands. JBang templates do
  not install a PATH command and are excluded. For SDKMAN, it enumerates the
  finite candidate list, resolves each stable version for `linuxx64`, downloads
  the distribution through the broker, and reads executable files and symlinks
  from the exact directory SDKMAN adds to PATH. Candidate IDs are never used as
  command names: for example, Maven installs `mvn`, and Scala CLI installs
  `scala-cli`.
- Scope: the Coursier source is limited to the two official bounded listings;
  the JBang source is limited to the bounded default catalog. Custom Coursier
  descriptors, custom JBang catalogs, arbitrary URLs, and JBang `--name`
  overrides are not enumerated. SDKMAN covers one stable version and one declared
  platform. The collector recognizes SDKMAN's standard ZIP, TAR, and Linux Java
  TAR normalization hooks without executing downloaded shell; candidate-specific
  hooks remain explicit partial coverage. Verified candidates are checkpointed so
  retries reuse the same stable artifact observations. Maven coordinates inside
  descriptors identify program content but do not supply an installed filename,
  so Maven Central is not treated as a command catalog. Clojars is likewise a
  library registry rather than a PATH command catalog; Clojure-related commands
  such as Leiningen's `lein` come from bounded distribution artifacts instead.
- License and terms: GitHub reported no detected repository license for either
  repository on 2026-12-09. The collector publishes only factual provider and
  command names, not catalog descriptions, scripts, templates, or source code.
  SDKMAN's own source is Apache-2.0, while candidate artifacts retain their own
  licenses and arrive from multiple vendor hosts. Acquisition follows GitHub's,
  SDKMAN's, and each artifact host's applicable terms.
- Status: Coursier/JBang are **Unverified** because their catalog repository
  licenses are not stated. SDKMAN candidate-host terms vary and remain
  **Unverified**; all three publish factual names only.

### Hackage

- Code: `production.py` downloads Hackage's single `01-index.tar.gz` security
  index and keeps the greatest numeric version and final Cabal-file revision for
  every package. It records `executable <name>` components from those latest
  manifests. A direct `scope: private` component is excluded because Cabal places
  it under `libexec`, and a direct `buildable: false` component is excluded unless
  a conditional branch can make it buildable. The workflow makes no per-package
  requests and never downloads or executes package source.
- Scope: the 2026-12-10 pilot read 19,859 latest manifests and produced 8,201
  provider rows for 7,703 distinct names across 4,836 packages. It excluded 47
  private and 33 unconditionally disabled executable components. Coverage is
  exhaustive only for the latest manifest revisions in that bounded index, not
  for older package versions, private helper programs, or executables generated
  outside Cabal component declarations.
- License and terms: the Hackage upload policy requires uploaded material to use
  an open-source license and states that operators expect rights to distribute
  uploads and format conversions (https://hackage-content-origin.haskell.org/upload).
  The Hackage Security documentation identifies the index tarball as the metadata
  source package clients download (https://github.com/haskell/hackage-security).
  This project republishes factual package, version, and executable names rather
  than Cabal files or package source. No numeric request limit was found; one bulk
  request per scheduled run follows the intended index access pattern.
- Status: OK.

### pub.dev, Julia General, MetaCPAN and Hex

- Code: `remaining_package_metadata.py`, `package_metadata_bulk.py` and
  `package_metadata_crawl.py` read the official bulk or streaming interfaces.
  pub.dev supplies `/api/package-names` and hosted-package responses. Julia's
  package manager reads the MIT-licensed `JuliaRegistries/General` Git registry;
  the collector uses its version, dependency, compatibility and yank tables plus
  the corresponding Git commit times. MetaCPAN supplies a bounded scroll over
  `/v1/release/_search`, restricted to authorized, released distributions. Hex
  supplies the signed protobuf `/names` index and `/packages/<name>` release
  records from `repo.hex.pm`. The workflow downloads no package archives from
  these four sources.
- Scope: pub.dev and Hex use resumable package-name queues. Julia General and
  MetaCPAN are full-snapshot inputs. The collectors publish factual provider,
  version, release-time and direct-dependency metadata only; they do not copy
  descriptions, READMEs, maintainer records or package source.
- License and terms: Julia General declares MIT and is acquired under GitHub's
  terms. The pub.dev API is the public interface used by Dart's official tooling,
  MetaCPAN documents its public API, and Hex documents the repository protocol
  used by its official client. We found no separate metadata license or numeric
  request limit for pub.dev, MetaCPAN or Hex, so those three sources remain
  **Unverified**. The production workflow uses the bulk endpoints where available,
  bounded concurrency for per-package reads, and an identifying User-Agent.
- Status: Julia General is OK. pub.dev, MetaCPAN and Hex are **Unverified** for
  metadata license/terms; the workflow republishes only factual metadata.

### Debian and Ubuntu

- Code: `production.py` downloads `Contents-amd64.gz` for Debian stable
  (main, contrib, non-free, non-free-firmware) and sid main from
  deb.debian.org, and for Ubuntu noble from archive.ubuntu.com.
- Terms: Debian publishes no usage terms for archive index files that we
  could find (https://www.debian.org/legal/). Canonical's IP rights policy
  (https://ubuntu.com/legal/intellectual-property-policy) covers trademarks and
  redistribution of Ubuntu; we use the name "ubuntu" only to label the source.
- Status: **Unverified** (no terms found). These files are published for
  package managers to download in full.

### Arch Linux and MSYS2

- Code: `production.py` downloads the `.files` databases of Arch core, extra
  and multilib from geo.mirror.pkgbuild.com and of four MSYS2 repositories
  from repo.msys2.org.
- Terms: the Arch Linux Terms of Service (https://terms.archlinux.org/docs/terms-of-service/)
  cover registered, interactive services and say nothing about mirror
  downloads. We found no terms for repo.msys2.org.
- Status: **Unverified** (no terms found).

### Homebrew

- Code: `production.py` downloads `https://formulae.brew.sh/api/formula.json`
  and keeps `executables` and aliases; `live_sources.py` reads one formula.
- License: Homebrew/homebrew-core and Homebrew/formulae.brew.sh are
  BSD-2-Clause. The API is documented for public use
  (https://formulae.brew.sh/docs/api/).
- Package universe: excluded. The API has current version/dependency facts, but
  `generated_date` is snapshot generation time. The public formula-history JSON
  is an incomplete annual install aggregate, not package-level version events.
  Generic formula Git touches are not substituted for release events.
- Status: OK.

### Scoop buckets

- Code: `production.py` downloads the archives of ScoopInstaller/Main,
  Extras, Versions, Nirsoft, PHP, Java and Nonportable,
  niheaven/scoop-sysinternals, matthewjberger/scoop-nerd-fonts and
  Calinou/scoop-games from codeload.github.com.
- Package universe: `.github/workflows/package-universe.yml` makes full-history
  clones of the same ten official bucket repositories. The collector streams
  version-bearing Git diffs for registration times and reads selected version
  and `depends` from the manifest; it does not call a per-app endpoint.
- License: Unlicense (Main, Extras, Versions, Java, Nonportable,
  scoop-nerd-fonts), MIT (Nirsoft, PHP, scoop-sysinternals), CC0-1.0
  (scoop-games), as reported by GitHub.
- Status: OK.

### winget

- Code: `production.py` downloads `https://cdn.winget.microsoft.com/cache/source.msix`
  and reads declared `Commands`.
- Package universe: the production workflow downloads the same official source
  MSIX plus a bulk snapshot of the official `microsoft/winget-pkgs` repository.
  The source index establishes indexed versions; manifests supply optional
  `ReleaseDate` and selected-version `PackageDependencies`. Missing dates stay
  unknown rather than using archive or crawl time.
- License: the manifests come from microsoft/winget-pkgs, which is MIT. We
  found no license or terms for the CDN index file itself (**unverified**).
- Status: **Unverified.**

### Windows container base images

- Code: `production.py` reads manifests and layer blobs of
  `windows/servercore` and `windows/nanoserver` (ltsc2022 and ltsc2025) from
  `https://mcr.microsoft.com/v2`, lists file names under the default PATH
  directories, and pins the image digest. Nothing is executed and no file
  content is kept.
- Acquisition reference: Microsoft Software Supplemental License for Windows
  Container Base Image
  (https://mcr.microsoft.com/en-us/artifact/mar/windows/servercore/about).
  This is a reference for image provisioning and runtime conditions. It does
  not turn the separate act of listing installed package/file names and
  publishing factual observations into redistribution of an image or package.
- Status: OK for inventory observation and factual state publication. The
  collector keeps names and the image digest, not image/package contents.
  Provisioning questions must be assessed separately for the actual acquisition
  and runtime workflow; this page does not infer an inventory rights gap from
  the collector's host OS.

### macOS base system

- Code: `.github/workflows/base-commands.yml` runs
  `tools/production_crawl.py --source macos` on a GitHub-hosted macOS runner
  and lists file names in system directories, pinned to the OS build.
- Scope: the collector observes file names on the existing runner and
  publishes factual state. It does not distribute macOS or package contents.
  The runner's OS provisioning is a separate workflow.
- Status: OK for local inventory observation and factual state publication.

### Shell built-ins

- Code: `production.py` asks bash, zsh, fish and ksh for their built-in names
  (`compgen -b` and equivalents) inside `debian:stable-slim`, `alpine:latest`
  and `fedora:latest` containers and on the macOS runner. For `sh` and `cmd`,
  which cannot be asked, it embeds name lists taken from the POSIX.1-2017
  utilities index (https://pubs.opengroup.org/onlinepubs/9699919799/idx/utilities.html)
  and Microsoft's `cmd` reference
  (https://learn.microsoft.com/windows-server/administration/windows-commands/cmd).
- These are lists of command names only.
- Status: OK.

### GitHub

- Hosts: github.com (this repository, workflows, release links),
  codeload.github.com (repository archives above, and the `dictionary`
  archive in `Dockerfile`), api.github.com (ConanCenter compare API, live
  smoke test), raw.githubusercontent.com (the playground, `remote.py` and the
  OpenAPI description read the published `dictionary` branch of this
  repository).
- Terms: GitHub Terms of Service and Acceptable Use Policies
  (https://docs.github.com/en/site-policy/acceptable-use-policies/github-acceptable-use-policies):
  no excessive automated bulk activity; API use follows the API terms and
  rate limits.
- Status: OK.

### Usage measurement aggregates

- The first-party name-check function writes UTC day, result class and a fixed
  campaign bucket to Cloudflare D1 at `api.cloudflare.com`.
  `tools/usage_measurement.py` reads the daily aggregates and prunes expired
  rows. The counter does not send executable names or referrer URLs.
  See https://developers.cloudflare.com/d1/platform/limits/ and
  [Usage measurement](USAGE_MEASUREMENT.md) for retention and publication.
- The same tool reads
  `https://pypistats.org/api/packages/global-executables/recent` once per week
  and retains only `last_week`. PyPI Stats documents that these aggregates come
  from the Python Software Foundation's public download dataset, exclude known
  mirrors, update daily, and should be cached. See https://pypistats.org/api/
  and https://pypistats.org/about.
- `api.github.com` supplies rolling repository views, clones, and popular
  referrers once per week. GitHub documents a 14-day window for these traffic
  endpoints and requires repository access. The report labels that window and
  does not combine it with the seven-day PyPI value.
- Status: Vercel and GitHub are OK under their documented aggregate APIs. The
  separate license of the PyPI Stats API response is unverified; the project
  publishes only a factual aggregate count and makes one cached request weekly.

## Hosts used for build and publishing only

These hosts do not supply data for the dataset.

- asopitech-labs.github.io: this project's playground and homepage.
- probes.asopi.tech: Vercel-hosted observation probes linked from the playground.
- executables.asopi.tech: this project's canonical Vercel-hosted public site.
- static.modelcontextprotocol.io: JSON schema referenced by `server.json`.
- ghcr.io and Docker Hub (`python`, `golang`, `node`, `debian`, `alpine`,
  `fedora` images): container images for builds, tests and the MCP image.
- pypi.org (upload): the release workflow publishes this package.
- json-schema.org: schema identifiers in `schema/`.

## Gaps found

1. Dataset license artifact: the generated dataset is distributed under the
   repository's MIT License, but the `dictionary` branch carries no standalone
   license file.
2. Packagist: #110 reduced default concurrency to 20. The maintainer chose not
   to disclose an e-mail address in automated requests; the public repository
   URL remains in the User-Agent. This is an accepted risk rather than full
   compliance with Packagist's `mailto` recommendation.
3. RubyGems.org: process-wide request pacing was added in #110 to enforce the
   10 requests per second API limit.
4. PyPI: #110 removed the deprecated XML-RPC change feed; bounded exhaustive
   rotation now discovers updates.
5. Test fixtures with vcpkg and xmake-repo excerpts had no license notices.
   Fixed by this change.
6. Unverified external acquisition references: terms for Debian, Ubuntu, Arch and MSYS2 archive files, the
   winget CDN index, ConanCenter's center2 remote, and pkg.go.dev's terms of
   service. These are not findings against local inventory or factual state
   publication.
