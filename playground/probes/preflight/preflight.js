// This file intentionally duplicates only the check semantics from playground/app.js.
// Keep these helpers in sync whenever the main Playground changes its check behavior.
const RAW_BASE = "https://raw.githubusercontent.com/asopitech-labs/global-executables/dictionary";
const DATA_BASE = `${RAW_BASE}/data`;
const state = { metadata: null };
const $ = (id) => document.getElementById(id);

async function json(url) {
  const response = await fetch(url, { cache: "no-store" });
  if (!response.ok) throw new Error(`${response.status} ${response.statusText}: ${url}`);
  return response.json();
}

async function asset(path) { return json(`${DATA_BASE}/${path}`); }

function limitedPopulation(source) {
  return Boolean(source.scope) || Object.keys(source).some((key) => key.startsWith("catalog_"));
}
function coverageScope(metadata, scope = null) {
  const coverage = metadata?.coverage || {};
  if ((scope && Object.keys(scope).length) || metadata?.negative_lookup !== "exhaustive" || !Object.keys(coverage).length) return "unknown";
  return Object.values(coverage).every((source) => source.status === "success" && source.coverage_kind === "exhaustive" && !limitedPopulation(source)) ? "exhaustive" : "unknown";
}
function coverageWarnings(metadata) {
  const npm = metadata?.coverage?.npm || {};
  if (npm.status === "success" && npm.coverage_kind === "exhaustive" && !limitedPopulation(npm)) return [];
  const provenance = Object.fromEntries(["status", "coverage_kind", "source", "scope", "catalog_complete", "catalog_packages", "catalog_discovered", "catalog_dead", "catalog_live", "catalog_checked", "catalog_resolved", "catalog_unresolved", "fulfillment", "catalog_snapshot", "catalog_source", "catalog_digest"].filter((key) => Object.hasOwn(npm, key)).map((key) => [key, npm[key]]));
  return [{ code: "npm_coverage_incomplete", ecosystem: "npm", message: "npm coverage is incomplete or limited to a declared population. A missing result is not proof that no npm package uses this executable and is not permission to adopt the name.", coverage: provenance, reference: "https://github.com/asopitech-labs/global-executables/issues/54" }];
}

function asciiShard(command) {
  const folded = command.toLowerCase();
  return /^[a-z0-9][a-z0-9._+@-]*$/.test(folded) ? (folded + "_").slice(0, 2) : null;
}
async function digest(value) {
  const bytes = new TextEncoder().encode(value);
  const hash = await crypto.subtle.digest("SHA-256", bytes);
  return [...new Uint8Array(hash)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}
async function executablePath(name) {
  const normalized = asciiShard(name);
  const file = /^[A-Za-z0-9._+@-]+$/.test(name) ? `${name}.json` : `${await digest(name)}.json`;
  const directory = normalized || `_${(await digest(name)).slice(0, 2)}`;
  return `executables/${directory}/${file}`;
}
async function getExecutable(name) {
  if (!name || /[/\\\x00-\x1f\x7f]/.test(name) || name === "." || name === "..") return null;
  try { return await asset(await executablePath(name)); } catch (error) { if (error.message.startsWith("404")) return null; throw error; }
}

async function checkExecutable(name, scope = null) {
  if (!name || [...name].length > 255 || /[/\\\x00-\x1f\x7f]/.test(name) || name === "." || name === "..") throw new Error("invalid executable name: expected 1–255 characters without path separators or controls");
  const record = await getExecutable(name);
  const providers = record?.providers?.filter((provider) => !scope || Object.entries(scope).every(([key, value]) => provider[key] === value));
  const found = Boolean(record && providers?.length);
  const result = { name, found, status: found ? "collision" : coverageScope(state.metadata, scope) === "exhaustive" ? "clear_in_index" : "unknown", snapshot: state.metadata.snapshot, coverage_scope: coverageScope(state.metadata, scope), checked_sources: state.metadata.checked_sources || [], searched_sources: state.metadata.checked_sources || [], coverage: state.metadata.coverage || {}, warnings: coverageWarnings(state.metadata) };
  if (found) result.providers = providers;
  else result.absence = { status: "not_found_in_current_index", confidence: result.coverage_scope === "exhaustive" ? "exhaustive" : "insufficient_coverage", searched_sources: state.metadata.checked_sources || [] };
  if (scope && Object.keys(scope).length) result.scope = scope;
  return result;
}

function formatNumber(value) {
  return new Intl.NumberFormat("en-US").format(Number(value || 0));
}

function safeSourceLink(value) {
  try {
    const url = new URL(value);
    return url.protocol === "https:" ? url.href : null;
  } catch {
    return null;
  }
}

function providerCard(provider) {
  const card = document.createElement("article");
  card.className = "provider-card";
  const heading = document.createElement("div");
  heading.className = "provider-heading";
  const ecosystem = document.createElement("strong");
  ecosystem.textContent = provider.ecosystem || "unknown ecosystem";
  const confidence = document.createElement("span");
  confidence.textContent = provider.confidence || "unknown confidence";
  heading.append(ecosystem, confidence);
  card.append(heading);

  const facts = document.createElement("dl");
  for (const [label, value] of [["Package", provider.package], ["Version", provider.version], ["Source", provider.source]]) {
    const row = document.createElement("div");
    const term = document.createElement("dt");
    term.textContent = label;
    const detail = document.createElement("dd");
    const source = label === "Source" ? safeSourceLink(value) : null;
    if (source) {
      const link = document.createElement("a");
      link.href = source;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = value;
      detail.append(link);
    } else {
      detail.textContent = value ?? "—";
    }
    row.append(term, detail);
    facts.append(row);
  }
  card.append(facts);
  return card;
}

function renderResult(result, record) {
  const providers = $("providers");
  const dates = $("record-dates");
  const badge = $("coverage-badge");
  providers.replaceChildren();
  $("result-error").hidden = true;
  badge.hidden = false;
  badge.textContent = `Coverage: ${result.coverage_scope}`;
  $("result-heading").textContent = result.found ? `Found: ${result.name}` : `Not found: ${result.name}`;
  if (result.found) {
    $("result-summary").textContent = `${result.providers.length} provider record${result.providers.length === 1 ? "" : "s"} found in this index.`;
    $("first-seen").textContent = record?.first_seen || "—";
    $("last-seen").textContent = record?.last_seen || "—";
    dates.hidden = false;
    for (const provider of result.providers) providers.append(providerCard(provider));
  } else {
    $("result-summary").textContent = result.coverage_scope === "exhaustive"
      ? "Not found in this index. A missing result is not proof that the name is free. The current unscoped coverage result is exhaustive."
      : "Not found in this index. A missing result is not proof that the name is free. Coverage is incomplete or limited, so this result remains unknown.";
    dates.hidden = true;
  }
  const warning = result.warnings.find((item) => item.code === "npm_coverage_incomplete");
  $("coverage-warning").textContent = warning?.message || "";
  $("coverage-warning").hidden = !warning;
  $("result-snapshot").textContent = `Snapshot: ${result.snapshot}. Published data can lag registry changes.`;
}

function renderError(error) {
  $("result-heading").textContent = "Check could not run";
  $("result-summary").textContent = "Review the command name and try again.";
  $("result-error").textContent = error.message;
  $("result-error").hidden = false;
  $("coverage-badge").hidden = true;
  $("coverage-warning").hidden = true;
  $("record-dates").hidden = true;
  $("providers").replaceChildren();
}

async function runCheck(event) {
  event.preventDefault();
  const button = $("check-button");
  const name = String(new FormData(event.currentTarget).get("name") || "").trim();
  button.disabled = true;
  button.textContent = "Checking…";
  try {
    const result = await checkExecutable(name);
    const record = result.found ? await getExecutable(name) : null;
    renderResult(result, record);
    window.va("event", { name: "name_check", data: { result: result.status } });
  } catch (error) {
    renderError(error);
    window.va("event", { name: "name_check", data: { result: "error" } });
  } finally {
    button.disabled = false;
    button.textContent = "Check the index";
  }
}

async function boot() {
  try {
    state.metadata = await json(`${DATA_BASE}/metadata.json`);
    $("snapshot").textContent = state.metadata.snapshot || "Unknown";
    $("indexed-count").textContent = formatNumber(state.metadata.unique_executables);
    $("snapshot-note").textContent = `This check uses the published ${state.metadata.snapshot || "unknown"} snapshot, not a current registry scan.`;
    $("result-snapshot").textContent = `Snapshot: ${state.metadata.snapshot || "unknown"}. Published data can lag registry changes.`;
    $("check-button").disabled = false;
  } catch (error) {
    renderError(new Error(`The published dataset metadata could not be loaded. ${error.message}`));
    $("snapshot").textContent = "Load failed";
    $("indexed-count").textContent = "Load failed";
  }
}

$("check-form").addEventListener("submit", runCheck);
document.querySelectorAll(".example-button").forEach((button) => {
  button.addEventListener("click", () => {
    const input = $("command-name");
    input.value = button.dataset.commandName;
    input.dispatchEvent(new Event("input", { bubbles: true }));
    $("check-form").requestSubmit();
  });
});
$('mcp-setup-link').addEventListener("click", () => {
  window.va("event", { name: "cta_click", data: { destination: "mcp_docs" } });
});
$('feedback-link').addEventListener("click", () => {
  window.va("event", { name: "feedback_click", data: { surface: "preflight" } });
});
boot();
