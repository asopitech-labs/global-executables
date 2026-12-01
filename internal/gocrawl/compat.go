package gocrawl

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"maps"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"time"
)

var (
	deadHTTPStatus  = regexp.MustCompile(`(?i)(?:\bHTTP(?: Error)?[ :]|\bhttp_)(404|410)\b`)
	anyHTTPStatus   = regexp.MustCompile(`(?i)(?:\bHTTP(?: Error)?[ :]|\bhttp_)([1-5][0-9]{2})\b`)
	accessDenied    = regexp.MustCompile(`(?i)(?:^|[;:]\s)(?:forbidden|unauthorized|permission denied|access denied|authentication required|authorization required)`)
	transientReason = regexp.MustCompile(`(?i)(?:context deadline exceeded|i/o timeout|timed out|timeout|TLS handshake timeout|connection (?:reset|refused|aborted|closed|error|failed)|network is unreachable|no such host|server misbehaving|temporary failure|temporarily unavailable|unexpected EOF|IncompleteRead|(?:^|[;:]\s)(?:rate[ -]?limit(?:ed|ing)?|too many requests|service unavailable|bad gateway|gateway timeout|internal server error|try again)|(?:\bHTTP(?: Error)?[ :]|\bhttp_)(?:429|5[0-9]{2})\b)`)
	notFoundReason  = regexp.MustCompile(`(?i)(?:^|:\s)(?:(?:artifact|module|package|project|release|version)\s+)?(?:not[ _-]?found|gone|retracted)(?:\s|[.:;]|$)`)
)

type catalogCoverage struct {
	Discovered  uint64
	Dead        uint64
	Live        uint64
	Checked     uint64
	Resolved    uint64
	Unresolved  uint64
	Fulfillment float64
}

func deadReason(reason string) bool {
	reason = strings.TrimSpace(reason)
	if reason == "" || transientReason.MatchString(reason) || accessDenied.MatchString(reason) {
		return false
	}
	for _, match := range anyHTTPStatus.FindAllStringSubmatch(reason, -1) {
		if match[1] != "404" && match[1] != "410" {
			return false
		}
	}
	lowered := strings.ToLower(reason)
	return deadHTTPStatus.MatchString(reason) || notFoundReason.MatchString(reason) ||
		strings.HasPrefix(lowered, "gem is yanked") ||
		strings.HasPrefix(lowered, "crate has no non-yanked version:") ||
		strings.HasPrefix(lowered, "module has no latest version:")
}

func countCatalogCoverage(snapshot Snapshot) (catalogCoverage, error) {
	file, err := os.Open(snapshot.ModulesFile)
	if err != nil {
		return catalogCoverage{}, fmt.Errorf("open coverage catalog: %w", err)
	}
	defer file.Close()
	scanner := bufio.NewScanner(file)
	scanner.Buffer(make([]byte, 64*1024), 4*1024*1024)
	discovered, dead, checked := uint64(0), uint64(0), uint64(0)
	for scanner.Scan() {
		module := strings.TrimSpace(scanner.Text())
		if module == "" {
			continue
		}
		discovered++
		if reason, unavailable := snapshot.Unavailable[module]; unavailable {
			if deadReason(reason) {
				dead++
			}
			continue
		}
		if _, retrying := snapshot.Retries[module]; retrying {
			continue
		}
		check, ok := ParseCheck(snapshot.Checks[module])
		if ok && (check.Outcome == HasCommands || check.Outcome == NoCommands) {
			checked++
		}
	}
	if err := scanner.Err(); err != nil {
		return catalogCoverage{}, fmt.Errorf("read coverage catalog: %w", err)
	}
	if discovered != snapshot.CatalogSize {
		return catalogCoverage{}, fmt.Errorf(
			"coverage catalog has %d entries, snapshot declares %d", discovered, snapshot.CatalogSize,
		)
	}
	live := discovered - dead
	fulfillment := 1.0
	if live > 0 {
		fulfillment = float64(checked) / float64(live)
	}
	return catalogCoverage{
		Discovered:  discovered,
		Dead:        dead,
		Live:        live,
		Checked:     checked,
		Resolved:    checked + dead,
		Unresolved:  live - checked,
		Fulfillment: fulfillment,
	}, nil
}

type StateDocument map[string]json.RawMessage

type ExportPaths struct {
	State        string
	Observations string
	Report       string
}

type PassReport struct {
	StartedAt         time.Time
	FinishedAt        time.Time
	Processed         uint64
	Refreshed         uint64
	Records           uint64
	DownloadedBytes   uint64
	BudgetExhausted   bool
	Interrupted       bool
	Error             string
	Workers           int
	CatalogDiscovered uint64
	CatalogRequests   uint64
	CatalogError      string
	Complete          bool
	PackageBudget     int
	Requests          uint64
	RateLimited       uint64
	Timeouts          uint64
	CircuitOpens      uint64
	HostConcurrency   int
	// Change-driven refresh accounting: rotation entries skipped as not due, looks that
	// found the recorded version, work a feed announced, and the feed poll itself.
	Unchanged    uint64
	Skipped      uint64
	FeedWorks    uint64
	FeedEvents   uint64
	FeedEnqueued uint64
	FeedRequests uint64
	FeedBytes    uint64
	FeedResync   bool
	FeedError    string
	// Packages read in full this pass, split by what they turned out to ship.
	ReadNoCommands   uint64
	ReadWithCommands uint64
}

type CompatibilityProfile struct {
	Source                 string
	CatalogField           string
	RetryField             string
	CatalogCompleteDefault bool
}

func CompatibilityProfileFor(source string) CompatibilityProfile {
	switch source {
	case "npm":
		return CompatibilityProfile{Source: source, CatalogField: "packages_file", RetryField: "retry_npm", CatalogCompleteDefault: true}
	case "pypi":
		return CompatibilityProfile{Source: source, CatalogField: "projects_file", RetryField: "retry_projects", CatalogCompleteDefault: true}
	case "rubygems":
		return CompatibilityProfile{Source: source, CatalogField: "names_file", RetryField: "retry_gems", CatalogCompleteDefault: true}
	case "packagist":
		return CompatibilityProfile{Source: source, CatalogField: "packages_file", RetryField: "retry_packagist", CatalogCompleteDefault: true}
	default:
		return CompatibilityProfile{Source: "go", CatalogField: "modules_file", RetryField: "retry_modules"}
	}
}

type compatibilityState struct {
	Cursor          uint64            `json:"cursor"`
	CatalogSize     uint64            `json:"catalog_size"`
	CatalogComplete *bool             `json:"catalog_complete"`
	CatalogSince    string            `json:"catalog_since"`
	RefreshCursor   uint64            `json:"refresh_cursor"`
	ModulesFile     string            `json:"modules_file"`
	PackagesFile    string            `json:"packages_file"`
	ProjectsFile    string            `json:"projects_file"`
	NamesFile       string            `json:"names_file"`
	Failures        map[string]string `json:"failures"`
	FailureAttempts map[string]int    `json:"failure_attempts"`
	RetryModules    []string          `json:"retry_modules"`
	RetryNPM        []string          `json:"retry_npm"`
	RetryProjects   []string          `json:"retry_projects"`
	RetryGems       []string          `json:"retry_gems"`
	RetryPackagist  []string          `json:"retry_packagist"`
	Unavailable     map[string]string `json:"unavailable"`
	// Checks, FeedCursor, FeedPending, DueFloor and ExtractionRevision are the
	// change-driven refresh fields (docs/OPERATIONS.md "Change-driven refresh").
	Checks             map[string]string    `json:"checked"`
	FeedCursor         string               `json:"feed_cursor"`
	FeedPending        map[string]FeedEntry `json:"feed_pending"`
	DueFloor           int                  `json:"due_floor"`
	ExtractionRevision int                  `json:"extraction_revision"`
}

func LoadCompatibility(statePath, observationsPath, catalogPath string) (ImportSnapshot, StateDocument, error) {
	return LoadSourceCompatibility(statePath, observationsPath, catalogPath, CompatibilityProfileFor("go"))
}

func LoadSourceCompatibility(statePath, observationsPath, catalogPath string, profile CompatibilityProfile) (ImportSnapshot, StateDocument, error) {
	if profile.Source == "" || profile.CatalogField == "" || profile.RetryField == "" {
		return ImportSnapshot{}, nil, errors.New("compatibility profile is incomplete")
	}
	document, err := LoadStateDocument(statePath)
	if err != nil {
		return ImportSnapshot{}, nil, err
	}
	var sources map[string]json.RawMessage
	if raw := document["sources"]; len(raw) > 0 {
		if err := json.Unmarshal(raw, &sources); err != nil {
			return ImportSnapshot{}, nil, fmt.Errorf("read state sources: %w", err)
		}
	}
	if sources == nil {
		sources = make(map[string]json.RawMessage)
	}
	var state compatibilityState
	if raw := sources[profile.Source]; len(raw) > 0 {
		if err := json.Unmarshal(raw, &state); err != nil {
			return ImportSnapshot{}, nil, fmt.Errorf("read %s state: %w", profile.Source, err)
		}
	}
	catalogSize, err := CountCatalog(catalogPath)
	if err != nil {
		return ImportSnapshot{}, nil, err
	}
	if state.Cursor > catalogSize {
		return ImportSnapshot{}, nil, fmt.Errorf("state cursor %d exceeds catalog size %d", state.Cursor, catalogSize)
	}
	offset, err := LocateCatalogOffset(catalogPath, state.Cursor)
	if err != nil {
		return ImportSnapshot{}, nil, err
	}
	if state.RefreshCursor > catalogSize {
		return ImportSnapshot{}, nil, fmt.Errorf("state refresh cursor %d exceeds catalog size %d", state.RefreshCursor, catalogSize)
	}
	refreshOffset, err := LocateCatalogOffset(catalogPath, state.RefreshCursor)
	if err != nil {
		return ImportSnapshot{}, nil, err
	}
	retries := make(map[string]RetryEntry)
	for module, reason := range state.Failures {
		attempts := state.FailureAttempts[module]
		retries[module] = RetryEntry{Error: reason, Attempts: attempts}
	}
	retryNames := state.RetryModules
	if profile.RetryField == "retry_npm" {
		retryNames = state.RetryNPM
	} else if profile.RetryField == "retry_projects" {
		retryNames = state.RetryProjects
	} else if profile.RetryField == "retry_gems" {
		retryNames = state.RetryGems
	} else if profile.RetryField == "retry_packagist" {
		retryNames = state.RetryPackagist
	}
	for _, module := range retryNames {
		if _, exists := retries[module]; !exists {
			retries[module] = RetryEntry{Error: state.Failures[module], Attempts: state.FailureAttempts[module]}
		}
	}
	observations, err := loadObservations(observationsPath)
	if err != nil {
		return ImportSnapshot{}, nil, err
	}
	if state.Unavailable == nil {
		state.Unavailable = make(map[string]string)
	}
	catalogComplete := profile.CatalogCompleteDefault
	if state.CatalogComplete != nil {
		catalogComplete = *state.CatalogComplete
	}
	// catalogPath is authoritative: CountCatalog and both cursor offsets above were
	// computed from it, so coverage membership must use that same file even when an old
	// persisted path exists and happens to contain the same number of different names.
	catalogFile := catalogPath
	checks, feedPending := state.Checks, state.FeedPending
	if state.ExtractionRevision != 0 && state.ExtractionRevision < ExtractionRevision {
		// The extraction logic changed since these checks were recorded, so they can
		// no longer vouch that stored rows match what the current code would produce.
		checks = nil
	}
	return ImportSnapshot{
		Checks: checks, FeedCursor: state.FeedCursor, FeedPending: feedPending, DueFloor: state.DueFloor,
		Cursor: state.Cursor, CatalogOffset: offset, CatalogSize: catalogSize,
		CatalogComplete: catalogComplete, CatalogSince: state.CatalogSince,
		RefreshCursor: state.RefreshCursor, RefreshCatalogOffset: refreshOffset,
		ModulesFile: catalogFile, Retries: retries, Unavailable: state.Unavailable,
		Observations: observations,
	}, document, nil
}

// LoadStateDocument reads the shared registry state at statePath in either layout
// (see statestore.go), returning an empty version 1 document when none exists.
func LoadStateDocument(statePath string) (StateDocument, error) {
	document, _, err := ReadStateDocument(statePath)
	if err != nil {
		return nil, err
	}
	if len(document) == 0 {
		document = StateDocument{"version": json.RawMessage("1"), "sources": json.RawMessage("{}")}
	}
	return document, nil
}

func loadObservations(path string) ([]Observation, error) {
	file, err := os.Open(path)
	if errors.Is(err, os.ErrNotExist) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	defer file.Close()
	scanner := bufio.NewScanner(file)
	scanner.Buffer(make([]byte, 64*1024), 16*1024*1024)
	observations := make([]Observation, 0)
	for scanner.Scan() {
		if len(bytes.TrimSpace(scanner.Bytes())) == 0 {
			continue
		}
		var observation Observation
		if err := json.Unmarshal(scanner.Bytes(), &observation); err != nil {
			return nil, fmt.Errorf("read observation: %w", err)
		}
		observations = append(observations, observation)
	}
	return observations, scanner.Err()
}

func ExportCompatibility(paths ExportPaths, document StateDocument, snapshot Snapshot, pass PassReport) error {
	return ExportSourceCompatibility(paths, document, snapshot, pass, CompatibilityProfileFor("go"))
}

func ExportSourceCompatibility(paths ExportPaths, document StateDocument, snapshot Snapshot, pass PassReport, profile CompatibilityProfile) error {
	observations := func(yield func(Observation) error) error {
		for _, observation := range snapshot.Observations {
			if err := yield(observation); err != nil {
				return err
			}
		}
		return nil
	}
	return exportCompatibility(paths, document, snapshot, observations, pass, profile)
}

func ExportStoreCompatibility(
	ctx context.Context,
	paths ExportPaths,
	document StateDocument,
	store *BoltStore,
	pass PassReport,
) error {
	return ExportSourceStoreCompatibility(ctx, paths, document, store, pass, CompatibilityProfileFor("go"))
}

func ExportSourceStoreCompatibility(
	ctx context.Context,
	paths ExportPaths,
	document StateDocument,
	store *BoltStore,
	pass PassReport,
	profile CompatibilityProfile,
) error {
	return store.ViewSnapshot(ctx, func(snapshot Snapshot, observations ObservationSequence) error {
		return exportCompatibility(paths, document, snapshot, observations, pass, profile)
	})
}

func exportCompatibility(
	paths ExportPaths,
	document StateDocument,
	snapshot Snapshot,
	observations ObservationSequence,
	pass PassReport,
	profile CompatibilityProfile,
) error {
	if document == nil {
		document = StateDocument{}
	}
	var sources map[string]json.RawMessage
	if raw := document["sources"]; len(raw) > 0 {
		if err := json.Unmarshal(raw, &sources); err != nil {
			return err
		}
	}
	if sources == nil {
		sources = make(map[string]json.RawMessage)
	}
	failures := make(map[string]string, len(snapshot.Retries))
	attempts := make(map[string]int, len(snapshot.Retries))
	retryModules := slices.Sorted(maps.Keys(snapshot.Retries))
	for module, entry := range snapshot.Retries {
		failures[module] = entry.Error
		if entry.Attempts > 0 {
			attempts[module] = entry.Attempts
		}
	}
	var sourceState map[string]any
	if raw := sources[profile.Source]; len(raw) > 0 {
		if err := json.Unmarshal(raw, &sourceState); err != nil {
			return fmt.Errorf("read existing %s state: %w", profile.Source, err)
		}
	}
	if sourceState == nil {
		sourceState = make(map[string]any)
	}
	outcomes := checkOutcomes(snapshot.Checks)
	accounting, err := countCatalogCoverage(snapshot)
	if err != nil {
		return err
	}
	fulfillmentComplete := snapshot.CatalogComplete && snapshot.Cursor >= snapshot.CatalogSize &&
		len(snapshot.Retries) == 0 && accounting.Unresolved == 0
	for _, key := range []string{"modules_file", "packages_file", "projects_file", "names_file", "retry_modules", "retry_npm", "retry_projects", "retry_gems", "retry_packagist"} {
		delete(sourceState, key)
	}
	// #65 stored every check here; they are cache now. Dropping the key migrates the
	// branch on the next save (LoadSourceCompatibility still reads it for one release).
	delete(sourceState, "checked")
	maps.Copy(sourceState, map[string]any{
		"catalog_complete":             snapshot.CatalogComplete,
		"catalog_fulfillment_complete": fulfillmentComplete,
		"catalog_discovered":           accounting.Discovered,
		"catalog_dead":                 accounting.Dead,
		"catalog_live":                 accounting.Live,
		"catalog_checked":              accounting.Checked,
		"catalog_resolved":             accounting.Resolved,
		"catalog_unresolved":           accounting.Unresolved,
		"fulfillment":                  accounting.Fulfillment,
		"catalog_size":                 snapshot.CatalogSize,
		"catalog_since":                snapshot.CatalogSince,
		"cursor":                       snapshot.Cursor,
		// The rotation position and the per-package checks are cache, not history: they
		// live in the schedule cache (cache.go) and never reach the state branch.
		"refresh_cursor":      0,
		"failure_attempts":    attempts,
		"failures":            failures,
		"snapshot_generation": snapshot.Generation,
		"unavailable":         snapshot.Unavailable,
		"feed_cursor":         snapshot.FeedCursor,
		"feed_pending":        snapshot.FeedPending,
		"due_floor":           snapshot.DueFloor,
		"extraction_revision": ExtractionRevision,
		profile.CatalogField:  snapshot.ModulesFile,
		profile.RetryField:    retryModules,
	})
	sourceRaw, err := json.Marshal(sourceState)
	if err != nil {
		return err
	}
	sources[profile.Source] = sourceRaw
	sourcesRaw, err := json.Marshal(sources)
	if err != nil {
		return err
	}
	document["sources"] = sourcesRaw
	if _, exists := document["version"]; !exists {
		document["version"] = json.RawMessage("1")
	}

	complete := fulfillmentComplete
	coverage := "partial"
	if complete {
		coverage = "exhaustive"
	}
	status := "success"
	if pass.Error != "" {
		status = "failed"
	}
	duration := pass.FinishedAt.Sub(pass.StartedAt).Seconds()
	packagesPerMinute := float64(0)
	if duration > 0 {
		packagesPerMinute = float64(pass.Processed) * 60 / duration
	}
	sourceReport := map[string]any{
		"budget_exhausted":           pass.BudgetExhausted,
		"catalog_complete":           complete,
		"catalog_discovery_complete": snapshot.CatalogComplete,
		"catalog_discovered":         accounting.Discovered,
		"catalog_dead":               accounting.Dead,
		"catalog_live":               accounting.Live,
		"catalog_checked":            accounting.Checked,
		"catalog_resolved":           accounting.Resolved,
		"catalog_unresolved":         accounting.Unresolved,
		"fulfillment":                accounting.Fulfillment,
		"catalog_size":               snapshot.CatalogSize,
		"catalog_added":              pass.CatalogDiscovered,
		"catalog_requests":           pass.CatalogRequests,
		"circuit_opens":              pass.CircuitOpens,
		"catalog_error":              pass.CatalogError,
		"complete":                   complete,
		"coverage_kind":              coverage,
		"cursor":                     snapshot.Cursor,
		"downloaded_bytes":           pass.DownloadedBytes,
		"duration_seconds":           duration,
		"error":                      pass.Error,
		"failures":                   len(snapshot.Retries),
		"host_concurrency":           pass.HostConcurrency,
		"packages_per_minute":        packagesPerMinute,
		"package_budget":             pass.PackageBudget,
		"processed":                  pass.Processed,
		"refreshed":                  pass.Refreshed,
		"refresh_cursor":             snapshot.RefreshCursor,
		"requests":                   pass.Requests,
		"rate_limited":               pass.RateLimited,
		"records":                    pass.Records,
		"retry_pending":              len(snapshot.Retries),
		"snapshot_generation":        snapshot.Generation,
		"status":                     status,
		"timeouts":                   pass.Timeouts,
		"unavailable":                len(snapshot.Unavailable),
		"workers":                    pass.Workers,
		"unchanged":                  pass.Unchanged,
		"skipped_not_due":            pass.Skipped,
		"feed_works":                 pass.FeedWorks,
		"feed_events":                pass.FeedEvents,
		"feed_enqueued":              pass.FeedEnqueued,
		"feed_requests":              pass.FeedRequests,
		"feed_bytes":                 pass.FeedBytes,
		"feed_resync":                pass.FeedResync,
		"feed_error":                 pass.FeedError,
		"feed_pending":               len(snapshot.FeedPending),
		"checked":                    len(snapshot.Checks),
		"read_no_commands":           pass.ReadNoCommands,
		"read_with_commands":         pass.ReadWithCommands,
		"outcomes":                   outcomes,
		profile.CatalogField:         snapshot.ModulesFile,
	}
	if profile.Source == "go" {
		sourceReport["modules_per_minute"] = packagesPerMinute
	}
	for _, key := range []string{
		"catalog_digest", "catalog_etag", "catalog_fetched_at", "catalog_live_size",
		"catalog_missing", "catalog_refresh_error", "catalog_scope", "catalog_serial",
		"catalog_source", "catalog_snapshot",
	} {
		if value, exists := sourceState[key]; exists {
			sourceReport[key] = value
		}
	}
	report := map[string]any{
		"coverage_kind":       coverage,
		"finished_at":         pass.FinishedAt.UTC().Format(time.RFC3339Nano),
		"interrupted":         pass.Interrupted,
		"snapshot_generation": snapshot.Generation,
		"sources":             map[string]any{profile.Source: sourceReport},
		"started_at":          pass.StartedAt.UTC().Format(time.RFC3339Nano),
		"status":              status,
	}
	reportBody, err := json.MarshalIndent(report, "", "  ")
	if err != nil {
		return err
	}
	reportBody = append(reportBody, '\n')

	// The database is canonical. Write observations first and the report last so a
	// report generation is evidence that both compatibility views were attempted.
	if err := atomicWriteStream(paths.Observations, 0o644, func(writer io.Writer) error {
		buffered := bufio.NewWriterSize(writer, 256*1024)
		encoder := json.NewEncoder(buffered)
		encoder.SetEscapeHTML(false)
		if err := observations(func(observation Observation) error {
			return encoder.Encode(observation)
		}); err != nil {
			return err
		}
		return buffered.Flush()
	}); err != nil {
		return err
	}
	if err := WriteStateDocument(paths.State, document); err != nil {
		return err
	}
	return atomicWrite(paths.Report, reportBody, 0o644)
}

func atomicWrite(path string, body []byte, mode os.FileMode) error {
	return atomicWriteStream(path, mode, func(writer io.Writer) error {
		_, err := writer.Write(body)
		return err
	})
}

func atomicWriteStream(path string, mode os.FileMode, write func(io.Writer) error) error {
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return err
	}
	temporary, err := os.CreateTemp(filepath.Dir(path), "."+filepath.Base(path)+".*.tmp")
	if err != nil {
		return err
	}
	temporaryPath := temporary.Name()
	defer os.Remove(temporaryPath)
	if err := temporary.Chmod(mode); err != nil {
		_ = temporary.Close()
		return err
	}
	if err := write(temporary); err != nil {
		_ = temporary.Close()
		return err
	}
	if err := temporary.Sync(); err != nil {
		_ = temporary.Close()
		return err
	}
	if err := temporary.Close(); err != nil {
		return err
	}
	if err := os.Rename(temporaryPath, path); err != nil {
		return err
	}
	directory, err := os.Open(filepath.Dir(path))
	if err != nil {
		return err
	}
	defer directory.Close()
	return directory.Sync()
}

// checkOutcomes counts the recorded checks by what the last look found, like
// refresh_policy.outcome_summary.
func checkOutcomes(checks map[string]string) map[string]int {
	// "unreadable" appears only when there is one, so existing reports stay byte-identical.
	counts := map[string]int{"no_commands": 0, "has_commands": 0, "unknown": 0}
	for _, value := range checks {
		check, ok := ParseCheck(value)
		if !ok {
			continue
		}
		switch check.Outcome {
		case NoCommands:
			counts["no_commands"]++
		case HasCommands:
			counts["has_commands"]++
		case Unreadable:
			counts["unreadable"]++
		default:
			counts["unknown"]++
		}
	}
	return counts
}
