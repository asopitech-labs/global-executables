const byId = (id) => document.getElementById(id);
const raw = (value) => value == null ? "not measured" : String(value);

function metricRow(label, metric) {
  const row = document.createElement("tr");
  const values = [
    label,
    metric.events,
    metric.detected,
    metric.missed,
    metric.miss_rate,
    metric.median_days,
    metric.p90_days,
  ];
  for (const value of values) {
    const cell = document.createElement(values.indexOf(value) === 0 ? "th" : "td");
    cell.textContent = raw(value);
    row.append(cell);
  }
  return row;
}

function policyCard(policy) {
  const card = document.createElement("article");
  card.className = "policy-card";
  const title = document.createElement("h4");
  title.textContent = policy.kind === "current_policy"
    ? `Current policy · plain cap ${raw(policy.max_backoff_days)} days`
    : `Fixed interval · ${raw(policy.interval_days)} days`;
  const budget = document.createElement("p");
  budget.className = "budget";
  budget.textContent = `${raw(policy.total_checks)} checks · ${raw(policy.checks_per_name)} checks per distinct name`;

  const table = document.createElement("table");
  table.innerHTML = "<thead><tr><th>Event scope</th><th>Events</th><th>Detected</th><th>Missed</th><th>Miss rate</th><th>Median days</th><th>p90 days</th></tr></thead>";
  const body = document.createElement("tbody");
  for (const kind of ["appearance", "disappearance", "revival"]) {
    body.append(metricRow(kind, policy.metrics.by_event_type[kind]));
  }
  body.append(metricRow("Overall", policy.metrics.overall));
  table.append(body);

  const dead = policy.metrics.false_dead_evaluation;
  const falseDead = document.createElement("p");
  falseDead.className = "false-dead";
  falseDead.textContent = `False-dead counterfactual: ${raw(dead.later_revivals)} later revivals / ${raw(dead.counterfactual_dead_declarations)} declarations · rate ${raw(dead.false_dead_rate)}`;
  card.append(title, budget, table, falseDead);
  return card;
}

function renderComparisons(report) {
  const target = byId("comparisons");
  const policiesByComparison = new Map();
  for (const policy of report.policies) {
    if (!policiesByComparison.has(policy.comparison)) policiesByComparison.set(policy.comparison, []);
    policiesByComparison.get(policy.comparison).push(policy);
  }
  for (const budget of report.budgets) {
    const section = document.createElement("section");
    section.className = "comparison";
    const heading = document.createElement("h3");
    heading.textContent = budget.comparison;
    const note = document.createElement("p");
    note.textContent = `${raw(budget.total_checks_per_policy)} checks per policy · ${budget.method}`;
    const grid = document.createElement("div");
    grid.className = "policy-grid";
    for (const policy of policiesByComparison.get(budget.comparison) || []) {
      grid.append(policyCard(policy));
    }
    section.append(heading, note, grid);
    target.append(section);
  }
}

async function boot() {
  const error = byId("error");
  try {
    const response = await fetch("./result.json");
    if (!response.ok) throw new Error(`Result request failed (${response.status}).`);
    const report = await response.json();
    const window = report.window;
    byId("window").textContent = `${window.start_date} — ${window.end_date} · ${raw(window.calendar_days)} calendar days`;
    byId("snapshots").textContent = raw(window.snapshot_count);
    byId("names").textContent = raw(window.unique_names);
    byId("events").textContent = `appearance ${raw(window.events.appearance)} · disappearance ${raw(window.events.disappearance)} · revival ${raw(window.events.revival)}`;
    byId("mapping").textContent = report.method.policy_mapping;
    byId("information-boundary").textContent = report.method.information_boundary;
    for (const limitation of report.limitations) {
      const item = document.createElement("li");
      item.textContent = limitation;
      byId("limitations").append(item);
    }
    renderComparisons(report);
  } catch (requestError) {
    error.textContent = `The replay result could not be loaded. ${requestError.message}`;
    error.hidden = false;
  }
}

byId("feedback-link").addEventListener("click", () => {
  window.va("event", { name: "feedback_click", data: { surface: "method" } });
});

boot();
