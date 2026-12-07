const RAW_BASE = "https://raw.githubusercontent.com/asopitech-labs/global-executables/dictionary/data";
const FALLBACK_SNAPSHOT = "2026-12-07";
const CTA_DESTINATIONS = new Set(["preflight", "index_playground", "map", "mcp_setup"]);

const byId = (id) => document.getElementById(id);
const formatNumber = (value) => new Intl.NumberFormat("en-US").format(value);

async function fetchJson(path) {
  const response = await fetch(`${RAW_BASE}/${path}`, { cache: "no-store" });
  if (!response.ok) throw new Error(`Request failed (${response.status}) for ${path}`);
  return response.json();
}

async function refreshSignboard() {
  const showFallbackNote = () => {
    byId("signal-note").textContent = `Showing measured fallback values from snapshot ${FALLBACK_SNAPSHOT}. Published data can lag registry changes.`;
  };
  try {
    const [aggregates, metadata] = await Promise.all([
      fetchJson("aggregates.json"),
      fetchJson("metadata.json"),
    ]);
    const ecosystemCount = Object.keys(aggregates.ecosystem_counts || {}).length;
    const valuesMatch = aggregates.snapshot === metadata.snapshot
      && aggregates.unique_executables === metadata.unique_executables;
    if (!valuesMatch || !metadata.snapshot || !Number.isFinite(metadata.unique_executables) || ecosystemCount < 1) {
      showFallbackNote();
      return;
    }
    byId("indexed-count").textContent = formatNumber(metadata.unique_executables);
    byId("ecosystem-count").textContent = formatNumber(ecosystemCount);
    byId("snapshot").textContent = metadata.snapshot;
  } catch {
    showFallbackNote();
  }
}

function trackCta(destination) {
  if (!CTA_DESTINATIONS.has(destination)) return;
  window.va('event', { name: 'cta_click', data: { destination } });
}

document.querySelectorAll("[data-cta-destination]").forEach((link) => {
  link.addEventListener("click", () => trackCta(link.dataset.ctaDestination));
});
document.querySelectorAll("[data-mcp-setup]").forEach((link) => {
  link.addEventListener("click", () => {
    window.va('event', { name: 'mcp_setup_click' });
  });
});
document.querySelectorAll("[data-copy-target]").forEach((button) => {
  button.addEventListener("click", async () => {
    const source = byId(button.dataset.copyTarget);
    if (!source || !navigator.clipboard) return;
    await navigator.clipboard.writeText(source.textContent);
    button.textContent = "Copied";
    setTimeout(() => {
      button.textContent = button.dataset.copyLabel;
    }, 1200);
  });
});

refreshSignboard();
