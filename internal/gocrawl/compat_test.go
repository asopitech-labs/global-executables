package gocrawl

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"testing"
	"time"
)

func TestCompatibilityImportAndExportPreserveOtherSources(t *testing.T) {
	directory := t.TempDir()
	catalogPath := filepath.Join(directory, "go-modules.txt")
	statePath := filepath.Join(directory, "registry-state.json")
	observationsPath := filepath.Join(directory, "go.jsonl")
	reportPath := filepath.Join(directory, "report.json")
	if err := os.WriteFile(catalogPath, []byte("example.com/a\nexample.com/b\nexample.com/c\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	stateBody := `{
  "version": 1,
  "sources": {
    "pypi": {"cursor": 99, "sentinel": true},
    "go": {
      "cursor": 1,
      "catalog_complete": true,
      "catalog_since": "2026-08-21T03:30:55Z",
      "catalog_etag": "\"pypi-etag\"",
      "catalog_fetched_at": "2026-11-28T01:02:03Z",
      "catalog_live_size": 951489,
      "catalog_missing": 3558,
      "catalog_refresh_error": "",
      "catalog_serial": 44281061,
      "modules_file": "data/production/go-modules.txt",
      "failures": {"example.com/retry": "HTTP 503"},
      "failure_attempts": {"example.com/retry": 2},
      "retry_modules": ["example.com/retry"],
      "unavailable": {"example.com/gone": "HTTP 404"}
    }
  }
}`
	if err := os.WriteFile(statePath, []byte(stateBody), 0o644); err != nil {
		t.Fatal(err)
	}
	row := Observation{Command: "old", Confidence: "direct", Ecosystem: "go", Language: "go", LatestVersion: "v1.0.0", Package: "example.com/a", Registry: "go", Source: "old.zip", SourceType: "language_package", Version: "v1.0.0"}
	rowBody, _ := json.Marshal(row)
	if err := os.WriteFile(observationsPath, append(rowBody, '\n'), 0o644); err != nil {
		t.Fatal(err)
	}

	imported, document, err := LoadCompatibility(statePath, observationsPath, catalogPath)
	if err != nil {
		t.Fatal(err)
	}
	if imported.Cursor != 1 || imported.CatalogSize != 3 || imported.CatalogOffset != int64(len("example.com/a\n")) {
		t.Fatalf("imported=%+v", imported)
	}
	if imported.Retries["example.com/retry"].Attempts != 2 || len(imported.Observations) != 1 {
		t.Fatalf("imported=%+v", imported)
	}

	store, err := OpenBoltStore(filepath.Join(directory, "crawl.db"), StoreOptions{FailureAttemptLimit: 3})
	if err != nil {
		t.Fatal(err)
	}
	defer store.Close()
	if err := store.Import(context.Background(), imported); err != nil {
		t.Fatal(err)
	}
	if err := store.Commit(context.Background(), []ModuleResult{{
		Work:         ModuleWork{CatalogIndex: 1, CatalogOffset: int64(len("example.com/a\nexample.com/b\n")), Module: "example.com/b", Attempt: 1},
		Verdict:      VerdictSuccess,
		Observations: []Observation{{Command: "b", Confidence: "direct", Ecosystem: "go", Language: "go", LatestVersion: "v1.0.0", Package: "example.com/b", Registry: "go", Source: "b.zip", SourceType: "language_package", Version: "v1.0.0"}},
	}}); err != nil {
		t.Fatal(err)
	}
	snapshot, err := store.Progress(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	report := PassReport{StartedAt: time.Unix(100, 0).UTC(), FinishedAt: time.Unix(160, 0).UTC(), Processed: 1, Records: 1}
	if err := ExportStoreCompatibility(context.Background(), ExportPaths{State: statePath, Observations: observationsPath, Report: reportPath}, document, store, report); err != nil {
		t.Fatal(err)
	}

	var exported map[string]any
	stateBytes := readStateForTest(t, statePath)
	if _, err := os.Stat(statePath); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("legacy state file survived the export: %v", err)
	}
	if err := json.Unmarshal(stateBytes, &exported); err != nil {
		t.Fatal(err)
	}
	sources := exported["sources"].(map[string]any)
	if sources["pypi"].(map[string]any)["cursor"] != float64(99) {
		t.Fatalf("other source changed: %s", stateBytes)
	}
	goState := sources["go"].(map[string]any)
	if goState["cursor"] != float64(2) || goState["catalog_size"] != float64(3) ||
		goState["snapshot_generation"] != float64(snapshot.Generation) {
		t.Fatalf("go state=%v", goState)
	}
	rows, _ := os.ReadFile(observationsPath)
	if got := len(bytesLines(rows)); got != 2 {
		t.Fatalf("observation rows=%d: %s", got, rows)
	}
	var exportedReport map[string]any
	reportBytes, _ := os.ReadFile(reportPath)
	if err := json.Unmarshal(reportBytes, &exportedReport); err != nil {
		t.Fatal(err)
	}
	if exportedReport["snapshot_generation"] != float64(snapshot.Generation) {
		t.Fatalf("report=%s", reportBytes)
	}
	reportedSource := exportedReport["sources"].(map[string]any)["go"].(map[string]any)
	if reportedSource["catalog_missing"] != float64(3558) ||
		reportedSource["catalog_serial"] != float64(44281061) ||
		reportedSource["catalog_etag"] != `"pypi-etag"` {
		t.Fatalf("catalog refresh metadata missing from report: %s", reportBytes)
	}
}

func bytesLines(body []byte) [][]byte {
	var lines [][]byte
	for line := range bytes.SplitSeq(body, []byte{'\n'}) {
		if len(line) > 0 {
			lines = append(lines, line)
		}
	}
	return lines
}

func TestDeadReasonIsConservative(t *testing.T) {
	tests := map[string]bool{
		"HTTP 404: Not Found":         true,
		"origin HTTP Error 410: Gone": true,
		"gem is yanked":               true,
		"gave up after 3 attempts: context deadline exceeded":      false,
		"gave up after 3 attempts: HTTP 503":                       false,
		"HTTP 404: Not Found; retry timed out":                     false,
		"HTTP 404: Not Found; rate limited":                        false,
		"HTTP 404: Not Found; connection error":                    false,
		"HTTP 404: Not Found; origin HTTP 403: Forbidden":          false,
		"HTTP 404: Not Found; HTTP 451":                            false,
		"HTTP 404: Not Found; permission denied":                   false,
		"HTTP 404 at https://example.test/rate-limit/x: Not Found": true,
		"HTTP 404 at https://example.test/forbidden/x: Not Found":  true,
		"HTTP 405: Method Not Allowed":                             false,
		"HTTP 451: Unavailable For Legal Reasons":                  false,
		"module example.com/network-policy declares module x":      false,
	}
	for reason, want := range tests {
		if got := deadReason(reason); got != want {
			t.Errorf("deadReason(%q)=%v, want %v", reason, got, want)
		}
	}
}

func TestStaleChecksCannotCancelLiveUnresolvedEntries(t *testing.T) {
	catalogPath := filepath.Join(t.TempDir(), "catalog.txt")
	if err := os.WriteFile(catalogPath, []byte("ambiguous\ncurrent\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	snapshot := Snapshot{ImportSnapshot: ImportSnapshot{
		Cursor:      2,
		CatalogSize: 2,
		ModulesFile: catalogPath,
		Unavailable: map[string]string{"ambiguous": "gave up after 3 attempts: bad archive"},
		Checks: map[string]string{
			"ambiguous": EncodeCheck(Check{Day: 1, Outcome: HasCommands, Version: "1"}),
			"current":   EncodeCheck(Check{Day: 1, Outcome: HasCommands, Version: "1"}),
			"old":       EncodeCheck(Check{Day: 1, Outcome: HasCommands, Version: "1"}),
		},
	}}
	got, err := countCatalogCoverage(snapshot)
	if err != nil {
		t.Fatal(err)
	}
	if got.Checked != 1 || got.Unresolved != 1 || got.Fulfillment != 0.5 {
		t.Fatalf("coverage=%+v", got)
	}
}

func TestCountCatalogCoverageUsesLiveDenominator(t *testing.T) {
	catalogPath := filepath.Join(t.TempDir(), "catalog.txt")
	if err := os.WriteFile(catalogPath, []byte("gone\nslow\na\nb\nc\nd\ne\nunreadable\nunknown\nz\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	snapshot := Snapshot{ImportSnapshot: ImportSnapshot{
		Cursor:      10,
		CatalogSize: 10,
		ModulesFile: catalogPath,
		Unavailable: map[string]string{
			"gone": "HTTP 404: Not Found",
			"slow": "context deadline exceeded",
		},
		Checks: map[string]string{
			"a":          EncodeCheck(Check{Day: 1, Outcome: HasCommands, Version: "1"}),
			"b":          EncodeCheck(Check{Day: 1, Outcome: HasCommands, Version: "1"}),
			"c":          EncodeCheck(Check{Day: 1, Outcome: HasCommands, Version: "1"}),
			"d":          EncodeCheck(Check{Day: 1, Outcome: NoCommands, Version: "1"}),
			"e":          EncodeCheck(Check{Day: 1, Outcome: NoCommands, Version: "1"}),
			"z":          EncodeCheck(Check{Day: 1, Outcome: NoCommands, Version: "1"}),
			"unknown":    EncodeCheck(Check{Day: 1, Outcome: NoCommands, Version: "1"}),
			"unreadable": EncodeCheck(Check{Day: 1, Outcome: Unreadable, Version: "1"}),
		},
	}}
	got, err := countCatalogCoverage(snapshot)
	if err != nil {
		t.Fatal(err)
	}
	if got.Discovered != 10 || got.Dead != 1 || got.Live != 9 || got.Checked != 7 ||
		got.Resolved != 8 || got.Unresolved != 2 || got.Fulfillment != 7.0/9.0 {
		t.Fatalf("coverage=%+v", got)
	}
}
