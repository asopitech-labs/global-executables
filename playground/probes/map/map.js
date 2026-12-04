const RAW_BASE = "https://raw.githubusercontent.com/asopitech-labs/global-executables/dictionary";
const SVG_NS = document.getElementById("svg-namespace").namespaceURI;

const byId = (id) => document.getElementById(id);
const formatNumber = (value) => new Intl.NumberFormat("en-US").format(value);
const MAX_CELL = 25;
const MIN_CELL = 9;
const MAX_AXIS_FONT = 10;
let shardRequestId = 0;

async function fetchJson(path) {
  const response = await fetch(`${RAW_BASE}/${path}`);
  if (!response.ok) throw new Error(`Request failed (${response.status}) for ${path}`);
  return response.json();
}

function svgElement(name, attributes = {}) {
  const element = document.createElementNS(SVG_NS, name);
  for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, String(value));
  return element;
}

function shade(count, maximum) {
  return 0.12 + 0.88 * Math.sqrt(count / Math.max(maximum, 1));
}

function heatmapCharacterClass(character) {
  if (/^[0-9]$/.test(character)) return 0;
  if (/^[a-z]$/.test(character)) return 1;
  return 2;
}

function compareHeatmapCharacters(left, right) {
  const classDifference = heatmapCharacterClass(left) - heatmapCharacterClass(right);
  if (classDifference) return classDifference;
  return left < right ? -1 : left > right ? 1 : 0;
}

function chartContentWidth(container) {
  const style = getComputedStyle(container);
  return Math.floor(
    container.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight),
  );
}

function observeChartWidth(container, render) {
  let lastWidth = 0;
  const update = () => {
    const width = chartContentWidth(container);
    if (width < 1 || width === lastWidth) return;
    lastWidth = width;
    render(width);
  };
  update();
  if ("ResizeObserver" in window) {
    new ResizeObserver(update).observe(container);
  } else {
    window.addEventListener("resize", update);
  }
}

function setResponsiveMetrics(svg, cell, bandCount) {
  const labelFont = Math.min(MAX_AXIS_FONT, Math.max(MIN_CELL, cell));
  svg.style.setProperty("--axis-font-size", `${labelFont}px`);
  svg.dataset.cellPitch = cell.toFixed(2);
  svg.dataset.labelFontSize = labelFont.toFixed(2);
  svg.dataset.columnBands = String(bandCount);
}

function renderIntro(aggregates) {
  const unique = aggregates.unique_executables;
  const ecosystemCounts = aggregates.ecosystem_counts;
  const providerCounts = aggregates.commands_by_provider_count;
  const measuredCounts = [unique, ecosystemCounts.go, ecosystemCounts.pypi, providerCounts["1"], providerCounts["3+"]];
  if (unique <= 0 || !measuredCounts.every(Number.isFinite)) return;

  const ecosystemTotal = Object.keys(ecosystemCounts).length;
  const goPypiShare = Math.round(100 * (ecosystemCounts.go + ecosystemCounts.pypi) / unique);
  const singleShare = Math.round(100 * providerCounts["1"] / unique);
  const multiShare = Math.round(100 * providerCounts["3+"] / unique);
  const intro = byId("map-intro");
  intro.textContent = `This page maps ${formatNumber(unique)} executable names indexed across ${ecosystemTotal} ecosystems (snapshot ${aggregates.snapshot}). Two of them — Go and PyPI — account for about ${goPypiShare}% of all names. Most names live in a single ecosystem: ${singleShare}% are shipped by exactly one provider, and only about ${multiShare}% appear under three or more.`;
  intro.hidden = false;
}

function renderHeatmapDetails(entries, maximum) {
  const details = byId("heatmap-details");
  const annotations = byId("heatmap-annotations");
  const legend = byId("heatmap-legend");
  details.hidden = true;
  annotations.replaceChildren();
  legend.replaceChildren();

  const nonzeroEntries = entries.filter(([, count]) => count > 0);
  if (!nonzeroEntries.length) return;

  const topEntries = [...nonzeroEntries]
    .sort(([leftShard, leftCount], [rightShard, rightCount]) => (
      rightCount - leftCount || leftShard.localeCompare(rightShard)
    ))
    .slice(0, 3);
  topEntries.forEach(([shard, count], index) => {
    const item = document.createElement("li");
    item.textContent = index === 0
      ? `Most names start with '${shard}': ${formatNumber(count)}`
      : `'${shard}': ${formatNumber(count)}`;
    annotations.append(item);
  });

  const minimum = Math.min(...nonzeroEntries.map(([, count]) => count));
  const labels = document.createElement("div");
  labels.className = "legend-labels";
  const fewer = document.createElement("span");
  fewer.textContent = `Fewer · ${formatNumber(minimum)}`;
  const more = document.createElement("span");
  more.textContent = `More · ${formatNumber(maximum)}`;
  labels.append(fewer, more);

  const strip = document.createElement("div");
  strip.className = "legend-strip";
  strip.style.background = `linear-gradient(to right, rgba(200, 255, 99, ${shade(minimum, maximum)}), rgba(200, 255, 99, ${shade(maximum, maximum)}))`;
  strip.setAttribute("aria-hidden", "true");

  const note = document.createElement("p");
  note.className = "legend-note";
  note.textContent = "Shading uses a square-root scale, so mid-range differences stay visible.";
  legend.append(labels, strip, note);
  details.hidden = false;
}

function renderHeatmap(shardCounts, availableWidth) {
  const entries = Object.entries(shardCounts)
    .filter(([shard]) => !/^_[0-9a-f]{2}$/.test(shard))
    .sort(([left], [right]) => left.localeCompare(right));
  const rows = [...new Set(entries.map(([shard]) => shard[0]))].sort(compareHeatmapCharacters);
  const columns = [...new Set(entries.map(([shard]) => shard.slice(1)))].sort(compareHeatmapCharacters);
  const offsetX = 54;
  const offsetY = 44;
  const trailingSpace = 18;
  const usableWidth = Math.max(MIN_CELL, availableWidth - offsetX - trailingSpace);
  const columnsAtMinimumPitch = Math.max(1, Math.floor(usableWidth / MIN_CELL));
  const bandCount = Math.max(1, Math.ceil(columns.length / columnsAtMinimumPitch));
  const columnsPerBand = Math.ceil(columns.length / bandCount);
  const cell = Math.min(MAX_CELL, usableWidth / columnsPerBand);
  const width = offsetX + columnsPerBand * cell + trailingSpace;
  const bandGap = 18;
  const bandPlotHeight = offsetY + rows.length * cell;
  const height = bandCount * bandPlotHeight + (bandCount - 1) * bandGap + 18;
  const maximum = Math.max(0, ...entries.map(([, count]) => count));
  const svg = svgElement("svg", {
    viewBox: `0 0 ${width} ${height}`,
    width,
    height,
    role: "img",
    "aria-label": "Executable name counts by prefix shard",
  });
  setResponsiveMetrics(svg, cell, bandCount);

  for (let band = 0; band < bandCount; band += 1) {
    const bandY = band * (bandPlotHeight + bandGap);
    columns.slice(band * columnsPerBand, (band + 1) * columnsPerBand).forEach((column, index) => {
      const label = svgElement("text", {
        x: offsetX + index * cell + cell / 2,
        y: bandY + 28,
        class: "axis-label",
      });
      label.textContent = column;
      svg.append(label);
    });
    rows.forEach((row, index) => {
      const label = svgElement("text", {
        x: 34,
        y: bandY + offsetY + index * cell + cell / 2,
        class: "axis-label axis-row-label",
      });
      label.textContent = row;
      svg.append(label);
    });
  }

  for (const [shard, count] of entries) {
    const row = rows.indexOf(shard[0]);
    const column = columns.indexOf(shard.slice(1));
    const band = Math.floor(column / columnsPerBand);
    const bandY = band * (bandPlotHeight + bandGap);
    const bandColumn = column % columnsPerBand;
    const rect = svgElement("rect", {
      x: offsetX + bandColumn * cell + 1,
      y: bandY + offsetY + row * cell + 1,
      width: cell - 3,
      height: cell - 3,
      rx: 3,
      class: "heat-cell",
      fill: `rgba(200, 255, 99, ${shade(count, maximum)})`,
      tabindex: 0,
      role: "button",
      "aria-label": `${shard}: ${formatNumber(count)} names`,
    });
    const title = svgElement("title");
    title.textContent = `${shard}: ${formatNumber(count)} names`;
    rect.append(title);
    const select = () => loadShard(shard);
    rect.addEventListener("click", select);
    rect.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        select();
      }
    });
    svg.append(rect);
  }
  byId("heatmap").replaceChildren(svg);
  renderHeatmapDetails(entries, maximum);
}

function bucketLengths(lengths) {
  const buckets = Array.from({length: 21}, () => 0);
  for (const [rawLength, count] of Object.entries(lengths)) {
    const length = Number(rawLength);
    buckets[Math.min(length, 21) - 1] += count;
  }
  return buckets;
}

function renderLengthChart(lengthByEcosystem, availableWidth) {
  const ecosystems = Object.keys(lengthByEcosystem).sort();
  const rows = ecosystems.map((ecosystem) => bucketLengths(lengthByEcosystem[ecosystem]));
  const maximum = Math.max(0, ...rows.flat());
  const trailingSpace = 18;
  const offsetX = Math.min(126, Math.max(74, availableWidth - 21 * MAX_CELL - trailingSpace));
  const offsetY = 48;
  const cell = Math.min(MAX_CELL, (availableWidth - offsetX - trailingSpace) / 21);
  const width = offsetX + 21 * cell + trailingSpace;
  const height = offsetY + ecosystems.length * cell + 18;
  const svg = svgElement("svg", {
    viewBox: `0 0 ${width} ${height}`,
    width,
    height,
    role: "img",
    "aria-label": "Executable name lengths by ecosystem",
  });
  setResponsiveMetrics(svg, cell, 1);

  Array.from({length: 21}, (_, index) => index + 1).forEach((length, index) => {
    const label = svgElement("text", {x: offsetX + index * cell + cell / 2, y: 30, class: "axis-label"});
    label.textContent = length === 21 ? "21+" : String(length);
    svg.append(label);
  });
  ecosystems.forEach((ecosystem, row) => {
    const label = svgElement("text", {
      x: offsetX - 12,
      y: offsetY + row * cell + cell / 2,
      class: "ecosystem-label axis-row-label",
    });
    label.textContent = ecosystem;
    svg.append(label);
    rows[row].forEach((count, column) => {
      const rect = svgElement("rect", {
        x: offsetX + column * cell + 1,
        y: offsetY + row * cell + 1,
        width: cell - 3,
        height: cell - 3,
        rx: 3,
        fill: count ? `rgba(112, 225, 206, ${shade(count, maximum)})` : "rgba(255, 255, 255, .025)",
      });
      const title = svgElement("title");
      title.textContent = `${ecosystem}, ${column === 20 ? "21+" : column + 1}: ${formatNumber(count)} names`;
      rect.append(title);
      svg.append(rect);
    });
  });
  byId("length-chart").replaceChildren(svg);
}

async function loadShard(shard) {
  const requestId = ++shardRequestId;
  const heading = byId("shard-heading");
  const count = byId("shard-count");
  const names = byId("shard-names");
  const error = byId("shard-error");
  heading.textContent = `Shard ${shard}`;
  count.textContent = "Loading names…";
  names.replaceChildren();
  error.hidden = true;
  try {
    const shardNames = await fetchJson(`data/indexes/prefix/${encodeURIComponent(shard)}.json`);
    if (requestId !== shardRequestId) return;
    count.textContent = `${formatNumber(shardNames.length)} names · showing the first ${Math.min(100, shardNames.length)}`;
    for (const name of shardNames.slice(0, 100)) {
      const item = document.createElement("li");
      item.textContent = name;
      names.append(item);
    }
  } catch (requestError) {
    if (requestId !== shardRequestId) return;
    count.textContent = "Names could not be loaded.";
    error.textContent = requestError.message;
    error.hidden = false;
  }
}

async function boot() {
  const warning = byId("warning");
  try {
    const [aggregates, metadata] = await Promise.all([
      fetchJson("data/aggregates.json"),
      fetchJson("data/metadata.json"),
    ]);
    byId("snapshot").textContent = metadata.snapshot;
    byId("total").textContent = formatNumber(metadata.unique_executables);
    if (
      aggregates.snapshot !== metadata.snapshot
      || aggregates.unique_executables !== metadata.unique_executables
    ) {
      warning.textContent = "The namespace map does not match the published dataset snapshot. The charts are not shown.";
      warning.hidden = false;
      return;
    }
    renderIntro(aggregates);
    observeChartWidth(byId("heatmap"), (width) => renderHeatmap(aggregates.shard_counts, width));
    observeChartWidth(byId("length-chart"), (width) => renderLengthChart(aggregates.length_by_ecosystem, width));
  } catch (error) {
    warning.textContent = `The namespace map could not be loaded. ${error.message}`;
    warning.hidden = false;
  }
}

boot();
