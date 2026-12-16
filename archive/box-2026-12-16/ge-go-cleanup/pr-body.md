## Problem

#120 made the Go walk skip directories that cannot be an import path, but names published by earlier walks stay in the dictionary: Go coverage is `partial`, so the rebuild preserves unobserved Go providers, and the Go observations are not re-read.

Measured on `dictionary` @ d5e01d9 (snapshot 2026-11-27, 930,476 names):

- 8,852 names have a Go provider whose name fails `module.CheckImportPath` (e.g. `" 01_facade"`, `"Zadatak 1"`, `"01_选择排序"`, `"#21-Errors"`).
- 63 of them have leading/trailing whitespace; every whitespace name in the dictionary is one of these Go names.
- 8,851 of the 8,852 are Go-only and would leave the dictionary; `{}` keeps its PyPI provider.

## Change

- `model.go_installable_command` mirrors `CheckImportPath` (importPath kind): allowed characters, dots, Windows reserved names, short-name `~N`.
- The rebuild rejects such Go rows (`reason: not an installable command name for this ecosystem`) and drops such Go providers already in the dictionary.
- The shrink guard accepts a removal without `--allow-shrink-reason` only when every removed provider is replaced-source-owned or fails this rule; any other drop still raises `DatasetShrinkError`.
- `internal/goproxy/testdata/command-names.json` is checked from Go (`module.CheckImportPath`) and Python so the rules stay in step.

No module is re-read and no new requests are made (chosen over bumping the extractor version, which would re-read ~1.26M Go rows).

## Expected effect

Next `Refresh generated dataset`: unique executables drop by 8,851 (before new additions); 0 whitespace names remain.

## Validation

- `pytest -q` (422 passed)
- `go test ./internal/goproxy`
