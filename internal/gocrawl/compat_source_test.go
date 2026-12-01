package gocrawl

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
	"time"
)

func TestLoadSourceCompatibilityImportsNPMPythonState(t *testing.T) {
	directory := t.TempDir()
	catalog := filepath.Join(directory, "npm-packages.txt")
	state := filepath.Join(directory, "registry-state.json")
	observations := filepath.Join(directory, "npm.jsonl")
	if err := os.WriteFile(catalog, []byte("alpha\nbeta\ngamma\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(state, []byte(`{"version":1,"sources":{"npm":{"cursor":2,"packages_file":"data/production/npm-packages.txt","failures":{"flaky":"timeout"},"failure_attempts":{"flaky":2},"retry_npm":["flaky"],"unavailable":{"gone":"HTTP 404"},"parser_generation":3}}}`), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(observations, []byte(`{"command":"alpha","confidence":"direct","ecosystem":"npm","language":"javascript","latest_version":"1.0.0","package":"alpha","registry":"npm","repository":null,"source":"fixture","source_type":"language_package","version":"1.0.0"}`+"\n"), 0o644); err != nil {
		t.Fatal(err)
	}

	snapshot, _, err := LoadSourceCompatibility(state, observations, catalog, CompatibilityProfileFor("npm"))
	if err != nil {
		t.Fatal(err)
	}
	if snapshot.Cursor != 2 || snapshot.CatalogSize != 3 || !snapshot.CatalogComplete {
		t.Fatalf("snapshot=%+v", snapshot)
	}
	if snapshot.ModulesFile != catalog || snapshot.Retries["flaky"].Attempts != 2 {
		t.Fatalf("snapshot=%+v", snapshot)
	}
}

func TestLoadSourceCompatibilityUsesTheCallersCatalogWhenPersistedPathExists(t *testing.T) {
	directory := t.TempDir()
	currentCatalog := filepath.Join(directory, "current.txt")
	persistedCatalog := filepath.Join(directory, "persisted.txt")
	statePath := filepath.Join(directory, "state.json")
	if err := os.WriteFile(currentCatalog, []byte("current-a\ncurrent-b\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(persistedCatalog, []byte("old-a\nold-b\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	body, err := json.Marshal(map[string]any{
		"version": 1,
		"sources": map[string]any{"go": map[string]any{
			"cursor": 2, "modules_file": persistedCatalog,
		}},
	})
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(statePath, body, 0o644); err != nil {
		t.Fatal(err)
	}

	snapshot, _, err := LoadCompatibility(statePath, filepath.Join(directory, "rows.jsonl"), currentCatalog)
	if err != nil {
		t.Fatal(err)
	}
	if snapshot.ModulesFile != currentCatalog {
		t.Fatalf("modules file=%q, want caller catalog %q", snapshot.ModulesFile, currentCatalog)
	}
}

func TestLoadSourceCompatibilityImportsRemainingPythonRegistryStates(t *testing.T) {
	tests := []struct {
		source, catalogField, retryField string
	}{
		{"rubygems", "names_file", "retry_gems"},
		{"packagist", "packages_file", "retry_packagist"},
	}
	for _, test := range tests {
		t.Run(test.source, func(t *testing.T) {
			directory := t.TempDir()
			catalog := filepath.Join(directory, "catalog.txt")
			state := filepath.Join(directory, "state.json")
			if err := os.WriteFile(catalog, []byte("alpha\nbeta\n"), 0o644); err != nil {
				t.Fatal(err)
			}
			body := `{"version":1,"sources":{"` + test.source + `":{"cursor":1,"` + test.catalogField + `":"catalog.txt","failures":{"flaky":"invalid archive","network":"timeout"},"failure_attempts":{"flaky":2},"` + test.retryField + `":["flaky","network"]}}}`
			if err := os.WriteFile(state, []byte(body), 0o644); err != nil {
				t.Fatal(err)
			}

			rows := filepath.Join(directory, "rows.jsonl")
			profile := CompatibilityProfileFor(test.source)
			snapshot, document, err := LoadSourceCompatibility(state, rows, catalog, profile)
			if err != nil {
				t.Fatal(err)
			}
			if snapshot.Cursor != 1 || snapshot.CatalogSize != 2 || !snapshot.CatalogComplete ||
				snapshot.Retries["flaky"].Attempts != 2 || snapshot.Retries["network"].Attempts != 0 {
				t.Fatalf("snapshot=%+v", snapshot)
			}
			store, err := OpenBoltStore(filepath.Join(directory, "crawl.db"), StoreOptions{})
			if err != nil {
				t.Fatal(err)
			}
			if err := store.Import(context.Background(), snapshot); err != nil {
				t.Fatal(err)
			}
			paths := ExportPaths{State: state, Observations: rows, Report: filepath.Join(directory, "report.json")}
			if err := ExportSourceStoreCompatibility(context.Background(), paths, document, store, PassReport{}, profile); err != nil {
				t.Fatal(err)
			}
			if err := store.Close(); err != nil {
				t.Fatal(err)
			}
			reopened, err := OpenBoltStore(filepath.Join(directory, "crawl.db"), StoreOptions{})
			if err != nil {
				t.Fatal(err)
			}
			defer reopened.Close()
			restarted, err := reopened.Progress(context.Background())
			if err != nil {
				t.Fatal(err)
			}
			if restarted.Cursor != 1 || restarted.Retries["flaky"].Attempts != 2 || restarted.Retries["network"].Attempts != 0 {
				t.Fatalf("restarted=%+v", restarted)
			}
		})
	}
}

func TestExportSourceCompatibilityPreservesOtherSourcesAndPythonKeys(t *testing.T) {
	directory := t.TempDir()
	catalogPath := filepath.Join(directory, "npm-critical-packages.txt")
	if err := os.WriteFile(catalogPath, []byte("demo\ngone\nother\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	paths := ExportPaths{
		State: filepath.Join(directory, "registry-state.json"), Observations: filepath.Join(directory, "npm.jsonl"),
		Report: filepath.Join(directory, "report.json"),
	}
	document := StateDocument{
		"version": json.RawMessage("1"),
		"sources": json.RawMessage(`{"crates":{"cursor":99},"npm":{"parser_generation":3,"catalog_bytes":123,"catalog_digest":"sha256:abc","catalog_scope":"npm-native high-value population: top 2,500 packages by monthly downloads, discovered via npm registry search and the npm dependency graph","catalog_source":"https://registry.npmjs.org/-/v1/search","catalog_snapshot":"2026-11-30"}}`),
	}
	snapshot := Snapshot{ImportSnapshot: ImportSnapshot{
		Cursor: 3, CatalogSize: 3, CatalogComplete: true, RefreshCursor: 2,
		RefreshCatalogOffset: 17, ModulesFile: catalogPath,
		Retries: map[string]RetryEntry{}, Unavailable: map[string]string{"gone": "HTTP 404"},
		Observations: []Observation{{Command: "demo", Confidence: "direct", Ecosystem: "npm", Language: "javascript", LatestVersion: "1.0.0", Package: "demo", Registry: "npm", Source: "fixture", SourceType: "language_package", Version: "1.0.0"}},
	}, Generation: 7, Processed: 3}
	pass := PassReport{StartedAt: time.Unix(1, 0), FinishedAt: time.Unix(2, 0), Processed: 3, Records: 1, Workers: 16, PackageBudget: 3000}

	if err := ExportSourceCompatibility(paths, document, snapshot, pass, CompatibilityProfileFor("npm")); err != nil {
		t.Fatal(err)
	}
	var state struct {
		Sources map[string]map[string]any `json:"sources"`
	}
	body := readStateForTest(t, paths.State)
	if err := json.Unmarshal(body, &state); err != nil {
		t.Fatal(err)
	}
	if state.Sources["crates"]["cursor"] != float64(99) || state.Sources["npm"]["parser_generation"] != float64(3) {
		t.Fatalf("state=%s", body)
	}
	if state.Sources["npm"]["packages_file"] != catalogPath || state.Sources["npm"]["cursor"] != float64(3) {
		t.Fatalf("state=%s", body)
	}
	// The rotation position is cache (cache.go), never history: it must not reach the state.
	if state.Sources["npm"]["refresh_cursor"] != float64(0) {
		t.Fatalf("state=%s", body)
	}
	if _, exists := state.Sources["npm"]["checked"]; exists {
		t.Fatalf("checks are cache and must not be written to the state: %s", body)
	}
	if _, exists := state.Sources["npm"]["modules_file"]; exists {
		t.Fatalf("Go-only key leaked into npm state: %s", body)
	}
	var report struct {
		Sources map[string]map[string]any `json:"sources"`
	}
	reportBody, _ := os.ReadFile(paths.Report)
	if err := json.Unmarshal(reportBody, &report); err != nil {
		t.Fatal(err)
	}
	if report.Sources["npm"]["packages_per_minute"] != float64(180) || report.Sources["npm"]["package_budget"] != float64(3000) ||
		report.Sources["npm"]["packages_file"] != catalogPath ||
		report.Sources["npm"]["catalog_scope"] != "npm-native high-value population: top 2,500 packages by monthly downloads, discovered via npm registry search and the npm dependency graph" ||
		report.Sources["npm"]["catalog_snapshot"] != "2026-11-30" ||
		report.Sources["npm"]["catalog_digest"] != "sha256:abc" {
		t.Fatalf("report=%s", reportBody)
	}
}
