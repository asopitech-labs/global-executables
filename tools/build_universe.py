"""Build a bounded package sample from one immutable dictionary revision."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import hashlib
import heapq
import json
import os
import random
import re
from datetime import date
from pathlib import Path
import subprocess
from threading import Condition
from time import sleep
from urllib.error import HTTPError, URLError
from tempfile import NamedTemporaryFile
from urllib.parse import quote
from urllib.request import urlopen

import igraph

GALAXIES = {
    "C/C++": ("vcpkg", "conan", "xmake"),
    "C# / .NET": ("nuget",),
    "Clojure": ("clojars",),
    "D": ("dub",),
    "Dart": ("pub",),
    "Elixir / Erlang": ("hex",),
    "Elm": ("elm",),
    "Go": ("go",),
    "Haskell": ("hackage",),
    "Java / JVM": ("maven", "coursier", "jbang-app", "sdkman"),
    "JavaScript / TypeScript": ("npm",),
    "Julia": ("julia",),
    "Lua": ("luarocks",),
    "Nim": ("nimble",),
    "OCaml": ("opam",),
    "Perl": ("cpan",),
    "PHP": ("packagist",),
    "Python": ("pypi",),
    "R": ("cran",),
    "Racket": ("racket",),
    "Ruby": ("rubygems",),
    "Rust": ("crates",),
    "Scala": ("scala",),
    "Swift": ("swift",),
    "Zig": ("zig",),
    "Shell and system tools": ("arch", "debian", "homebrew", "macos", "msys2",
                               "scoop", "shell", "ubuntu", "windows", "winget"),
}
MAX_BYTES = 1024 * 1024
MAX_RECORD_BYTES = 2 * 1024 * 1024
MAX_DOWNLOAD_BYTES = 64 * 1024 * 1024
SAMPLE_PER_REGISTRY = 480
SEED_PER_REGISTRY = SAMPLE_PER_REGISTRY // 2
MAX_EDGES = 20000


def git(repo, *args, **kwargs):
    return subprocess.check_output(["git", "-C", str(repo), *args], **kwargs)


class Dictionary:
    def __init__(self, repo, revision, raw_url):
        self.repo = repo
        self.revision = revision
        self.raw_url = raw_url
        self.downloaded = 0
        self.in_flight = 0
        self.budget = Condition()

    def download(self, path, max_size):
        if not self.raw_url:
            raise ValueError(f"Missing local dictionary object: {path}")
        for delay in (0.2, 0.8, None):
            try:
                return self.download_once(path, max_size)
            except HTTPError as error:
                if delay is None or (error.code != 429 and not 500 <= error.code < 600):
                    raise
            except (URLError, OSError):
                if delay is None:
                    raise
            sleep(delay)

    def download_once(self, path, max_size):
        reserved = max_size + 1
        with self.budget:
            while self.downloaded + self.in_flight + reserved > MAX_DOWNLOAD_BYTES:
                if self.downloaded + reserved > MAX_DOWNLOAD_BYTES:
                    raise ValueError("Dictionary transfer exceeds 64 MiB")
                self.budget.wait()
            self.in_flight += reserved
        payload = b""
        try:
            with urlopen(f"{self.raw_url}/{self.revision}/{quote(path)}", timeout=12) as response:
                payload = response.read(reserved)
        finally:
            with self.budget:
                # Charge the reservation if the download failed after a partial read.
                self.downloaded += len(payload) if payload else reserved
                self.in_flight -= reserved
                self.budget.notify_all()
        if len(payload) > max_size:
            raise ValueError(f"Dictionary record exceeds limit: {path}")
        return json.loads(payload)

    def read(self, paths, max_size=MAX_RECORD_BYTES):
        paths = list(dict.fromkeys(paths))
        if not paths:
            return {}
        if self.raw_url:
            with ThreadPoolExecutor(max_workers=24) as pool:
                return dict(zip(paths, pool.map(lambda path: self.download(path, max_size), paths),
                                strict=True))

        documents = {}
        with subprocess.Popen(["git", "-C", str(self.repo), "cat-file", "--batch"],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              env={**os.environ, "GIT_NO_LAZY_FETCH": "1"}) as batch:
            for path in paths:
                batch.stdin.write(f"{self.revision}:{path}\n".encode())
                batch.stdin.flush()
                header = batch.stdout.readline().split()
                if len(header) != 3 or header[1] != b"blob":
                    raise ValueError(f"Missing dictionary record: {path}")
                size = int(header[2])
                if size > max_size:
                    raise ValueError(f"Dictionary record exceeds limit: {path}")
                documents[path] = json.loads(batch.stdout.read(size))
                batch.stdout.read(1)
            batch.stdin.close()
            if batch.wait():
                raise ValueError("Dictionary blob reader failed")
        return documents


def sample_paths(repo, revision, registry):
    path = f"data/packages/{registry}/"
    with subprocess.Popen(["git", "-C", str(repo), "ls-tree", "-r", revision, "--", path],
                          stdout=subprocess.PIPE) as tree:
        def eligible():
            for line in tree.stdout:
                mode, _, name = line.split(maxsplit=3)[1:]
                if mode == b"blob" and name.rstrip().endswith(b".json"):
                    name = name.rstrip()
                    yield hashlib.sha256(name).digest(), name.decode()

        chosen = heapq.nsmallest(SEED_PER_REGISTRY, eligible())
        if tree.wait():
            raise ValueError(f"Cannot enumerate {registry}")
    return [path for _, path in chosen]


def release(record, key):
    entry = record.get(key)
    if entry:
        return date.fromisoformat(entry["published_at"][:10]).isoformat()


def normalize(registry, name):
    if registry == "pypi":
        return re.sub(r"[-_.]+", "-", name.lower())
    return name.lower() if registry in {"nuget", "cpan"} else name


def add_dependency_targets(dictionary, records):
    # Round out the stable seed with commonly referenced dependency endpoints.
    targets = {}
    for registry, sample in records.items():
        existing = {normalize(registry, record["package"]) for record in sample}
        counts = Counter(dep["name"] for record in sample for dep in record["dependencies"]
                         if normalize(registry, dep["name"]) not in existing)
        for name, _ in counts.most_common(SEED_PER_REGISTRY):
            digest = hashlib.sha256(name.encode()).hexdigest()
            folded = name.casefold()
            shard = (folded + "_")[:2] if re.fullmatch(r"[a-z0-9][a-z0-9._+@-]*", folded) else "_" + digest[:2]
            filename = name if re.fullmatch(r"[A-Za-z0-9._+@-]+", name) else digest
            targets[f"data/packages/{registry}/{shard}/{filename}.json"] = registry
    if not targets:
        return
    listing = git(dictionary.repo, "ls-tree", "-r", dictionary.revision, "--", *targets)
    existing = [line.split("\t", 1)[1] for line in listing.decode().splitlines()]
    for path, record in dictionary.read(existing).items():
        records[targets[path]].append(record)


def assemble(records, snapshot, revision, limit):
    galaxies = []
    for label, registries in GALAXIES.items():
        stars, edges, dependencies = [], [], []
        for registry in registries:
            index = {}
            selected = records.get(registry, [])[:limit]
            for record in selected:
                name = record["package"]
                first = release(record, "first_version")
                last = release(record, "last_version")
                key = normalize(registry, name)
                if not first or first > snapshot or key in index:
                    continue
                index[key] = len(stars)
                stars.append([name, registry, first, last, (record.get("last_version") or {}).get("version")])
                dependencies.append(
                    [record["dependency_version"], dict(sorted(Counter(
                        dep["kind"] for dep in record["dependencies"]
                    ).items()))] if record["dependency_status"] == "known" else None
                )
            pairs = set()
            for record in selected:
                source = index.get(normalize(registry, record["package"]))
                if source is None:
                    continue
                for dependency in record["dependencies"]:
                    target = index.get(normalize(registry, dependency["name"]))
                    if target is not None and source != target:
                        pairs.add(tuple(sorted((source, target))))
            edges.extend(sorted(pairs)[:MAX_EDGES - len(edges)])

        if edges:
            graph = igraph.Graph(n=len(stars), edges=edges)
            membership = graph.community_leiden(objective_function="modularity", n_iterations=4).membership
        else:
            membership = list(range(len(stars)))
        for star, cluster in zip(stars, membership, strict=True):
            star.append(cluster)
        galaxies.append({"name": label, "stars": stars, "edges": edges, "dependencies": dependencies})
    go = next(galaxy for galaxy in galaxies if galaxy["name"] == "Go")
    if not go["stars"]:
        # The checkpoint records index observations. It does not include dependency manifests.
        seed = json.loads(Path(__file__).with_name("universe_go_seed.json").read_text())
        if seed["through"][:10] <= snapshot:
            go.pop("dependencies")
            go["source"] = "go-index"
            go["stars"] = [[name, "go", first, last, version, cluster]
                           for cluster, (name, first, last, version) in enumerate(seed["modules"][:limit])]
    return {"version": 1, "snapshot": snapshot, "revision": revision, "galaxies": galaxies}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", type=Path)
    parser.add_argument("revision")
    parser.add_argument("output", type=Path)
    parser.add_argument("--raw-url", help="Base URL of the raw dictionary file service")
    args = parser.parse_args()
    revision = git(args.repo, "rev-parse", args.revision).decode().strip()
    dictionary = Dictionary(args.repo, revision, args.raw_url)
    documents = dictionary.read(["data/metadata.json", "data/aggregates.json"], max_size=32 * 1024 * 1024)
    metadata = documents["data/metadata.json"]
    aggregates = documents["data/aggregates.json"]
    snapshot = date.fromisoformat(metadata["snapshot"]).isoformat()
    if (snapshot != aggregates["snapshot"]
            or metadata["unique_executables"] != aggregates["unique_executables"]):
        raise ValueError("Dictionary metadata and aggregates have different snapshots")
    samples = {registry: sample_paths(args.repo, revision, registry)
               for registries in GALAXIES.values() for registry in registries}
    blobs = dictionary.read(path for sample in samples.values() for path in sample)
    records = {registry: [blobs[path] for path in sample] for registry, sample in samples.items()}
    add_dependency_targets(dictionary, records)
    # Leiden uses igraph's process-wide random generator.
    igraph.set_random_number_generator(random.Random(191))
    limit = SAMPLE_PER_REGISTRY
    while limit:
        result = assemble(records, snapshot, revision, limit)
        payload = json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode()
        if len(payload) <= MAX_BYTES:
            break
        limit //= 2
    if not limit or not any(galaxy["stars"] for galaxy in result["galaxies"]):
        raise ValueError("No usable bounded package sample")
    with NamedTemporaryFile(dir=args.output.parent, delete=False) as output:
        temp = Path(output.name)
        try:
            output.write(payload)
            output.close()
            temp.chmod(0o644)
            temp.replace(args.output)
        finally:
            temp.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
