import {
  BASE_LIGHTNESS,
  BASE_SATURATION,
  bucketLengths,
  bucketNameLengths,
  compareHeatmapCharacters,
  deviationHue,
  isHashBucketShard,
  lengthAxisTicks,
  lengthProfileDescription,
  lengthProfileFromAggregates,
  lengthScaleMaximum,
  neutralFill,
  normaliseBuckets,
  shade,
  shardFill,
  shardSummary,
} from "./map-data.mjs";

const RAW_BASE = "https://raw.githubusercontent.com/asopitech-labs/global-executables/dictionary";
const SVG_NS = document.getElementById("svg-namespace").namespaceURI;

const byId = (id) => document.getElementById(id);
const formatNumber = (value) => new Intl.NumberFormat("en-US").format(value);
const MAX_CELL = 25;
const MIN_CELL = 9;
const MAX_AXIS_FONT = 10;
const HOVER_INTENT_MS = 120;
let shardRequestId = 0;
let compressedShardRequestId = 0;
let hoverIntentTimer = null;
let lengthProfile = null;
let compressedChartWidth = 0;
let compressedChartState = null;
const shardNamesCache = new Map();

async function fetchJson(path) {
  const response = await fetch(`${RAW_BASE}/${path}`);
  if (!response.ok) throw new Error(`Request failed (${response.status}) for ${path}`);
  return response.json();
}

function fetchShardNames(shard) {
  if (!shardNamesCache.has(shard)) {
    const request = fetchJson(`data/indexes/prefix/${encodeURIComponent(shard)}.json`)
      .catch((error) => {
        shardNamesCache.delete(shard);
        throw error;
      });
    shardNamesCache.set(shard, request);
  }
  return shardNamesCache.get(shard);
}

function svgElement(name, attributes = {}) {
  const element = document.createElementNS(SVG_NS, name);
  for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, String(value));
  return element;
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

function legendAnchor(label, className, x, y) {
  const anchor = document.createElement("div");
  anchor.className = `deviation-anchor ${className}`;
  const swatch = document.createElement("span");
  swatch.className = "deviation-swatch";
  swatch.style.background = `hsl(${deviationHue({x, y, r: 1})}, ${BASE_SATURATION}%, ${BASE_LIGHTNESS}%)`;
  swatch.setAttribute("aria-hidden", "true");
  const text = document.createElement("span");
  text.textContent = label;
  anchor.append(swatch, text);
  return anchor;
}

function renderDeviationLegend(profile) {
  const section = document.createElement("div");
  section.className = "deviation-legend";

  const compass = document.createElement("div");
  compass.className = "deviation-compass";
  compass.append(
    legendAnchor("Wider spread", "deviation-wider", 0, 1),
    legendAnchor("Shorter", "deviation-shorter", -1, 0),
    legendAnchor("Longer", "deviation-longer", 1, 0),
    legendAnchor("Narrower spread", "deviation-narrower", 0, -1),
  );

  const centre = document.createElement("div");
  centre.className = "deviation-centre";
  const swatch = document.createElement("span");
  swatch.className = "deviation-swatch deviation-neutral";
  swatch.style.background = neutralFill(1, 1);
  swatch.setAttribute("aria-hidden", "true");
  const text = document.createElement("span");
  text.textContent = "Length profile matches the global shape";
  centre.append(swatch, text);
  compass.append(centre);

  const reference = document.createElement("p");
  reference.className = "legend-note deviation-reference";
  reference.textContent = `Reference: global mean ${profile.mean.toFixed(1)}, sd ${profile.sd.toFixed(1)}.`;
  section.append(compass, reference);
  return section;
}

function renderHeatmapDetails(entries, maximum, profile) {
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
  if (profile) legend.append(renderDeviationLegend(profile));
  details.hidden = false;
}

function renderHeatmap(shardCounts, availableWidth, profile) {
  const entries = Object.entries(shardCounts)
    .sort(([left], [right]) => left.localeCompare(right));
  const regularEntries = entries.filter(([shard]) => !isHashBucketShard(shard));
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
  const scaleEntries = regularEntries.length ? regularEntries : entries;
  const maximum = Math.max(0, ...scaleEntries.map(([, count]) => count));
  const svg = svgElement("svg", {
    viewBox: `0 0 ${width} ${height}`,
    width,
    height,
    role: "img",
    "aria-label": "Executable name counts by index shard",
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
    const lengthDescription = isHashBucketShard(shard)
      ? null
      : lengthProfileDescription(profile?.shardStats[shard], profile);
    const cellLabel = `${shard}: ${formatNumber(count)} names${lengthDescription ? `; ${lengthDescription}` : ""}`;
    const rect = svgElement("rect", {
      x: offsetX + bandColumn * cell + 1,
      y: bandY + offsetY + row * cell + 1,
      width: cell - 3,
      height: cell - 3,
      rx: 3,
      class: "heat-cell",
      fill: shardFill(shard, count, maximum, profile?.shardStats[shard], profile),
      tabindex: 0,
      role: "button",
      "aria-label": cellLabel,
    });
    const title = svgElement("title");
    title.textContent = `${shard}: ${formatNumber(count)} names`;
    rect.append(title);
    const indicateImmediately = () => {
      clearHoverIntent();
      indicateShard(shard);
    };
    const select = () => {
      indicateImmediately();
      loadShard(shard);
    };
    if (profile) {
      rect.addEventListener("mouseenter", () => scheduleShardIndication(shard));
      rect.addEventListener("mouseleave", clearHoverIntent);
      rect.addEventListener("focus", indicateImmediately);
    }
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
  renderHeatmapDetails(regularEntries, maximum, profile);
}

function clearHoverIntent() {
  if (hoverIntentTimer !== null) window.clearTimeout(hoverIntentTimer);
  hoverIntentTimer = null;
}

function scheduleShardIndication(shard) {
  clearHoverIntent();
  hoverIntentTimer = window.setTimeout(() => {
    hoverIntentTimer = null;
    indicateShard(shard);
  }, HOVER_INTENT_MS);
}

function createCompressedLengthPanel() {
  const panel = document.createElement("section");
  panel.id = "compressed-length-panel";
  panel.className = "panel compressed-length-panel";
  panel.setAttribute("aria-labelledby", "compressed-length-heading");

  const heading = document.createElement("div");
  heading.className = "section-heading";
  const headingText = document.createElement("div");
  const kicker = document.createElement("p");
  kicker.className = "kicker";
  kicker.textContent = "LENGTH PROFILE BY SHARD";
  const title = document.createElement("h2");
  title.id = "compressed-length-heading";
  title.textContent = "Loading a shard…";
  headingText.append(kicker, title);
  heading.append(headingText);

  const chart = document.createElement("div");
  chart.id = "compressed-length-chart";
  chart.className = "compressed-length-chart";
  chart.setAttribute("aria-live", "polite");
  panel.append(heading, chart);
  byId("prefix-panel").after(panel);
  observeChartWidth(chart, (width) => {
    compressedChartWidth = width;
    if (compressedChartState) {
      renderCompressedLengthChart(
        compressedChartState.shard,
        compressedChartState.names,
        lengthProfile,
        width,
      );
    }
  });
}

function compressedChartElements(shard, width) {
  const offsetX = 42;
  const offsetY = 32;
  const trailingSpace = 8;
  const rowHeight = 8;
  const plotWidth = Math.max(1, width - offsetX - trailingSpace);
  const height = offsetY + 21 * rowHeight + 8;
  const svg = svgElement("svg", {
    viewBox: `0 0 ${width} ${height}`,
    width,
    height,
    role: "img",
  });
  svg.style.setProperty("--axis-font-size", "9px");

  const axisTitle = svgElement("text", {x: offsetX - 7, y: 17, class: "distribution-axis-title"});
  axisTitle.textContent = "length";
  const shardKey = svgElement("rect", {x: offsetX + 8, y: 9, width: 14, height: 8, class: "distribution-shard-key"});
  const shardKeyLabel = svgElement("text", {x: offsetX + 28, y: 17, class: "distribution-key-label"});
  shardKeyLabel.textContent = `shard ${shard}`;
  const globalKey = svgElement("rect", {x: offsetX + 100, y: 9, width: 14, height: 8, class: "distribution-global"});
  const globalKeyLabel = svgElement("text", {x: offsetX + 120, y: 17, class: "distribution-key-label"});
  globalKeyLabel.textContent = "global";
  svg.append(axisTitle, shardKey, shardKeyLabel, globalKey, globalKeyLabel);

  const outlines = [];
  const bars = [];
  const titles = [];
  for (let index = 0; index < 21; index += 1) {
    const y = offsetY + index * rowHeight;
    if ([0, 4, 9, 14, 20].includes(index)) {
      const label = svgElement("text", {
        x: offsetX - 7,
        y: y + (rowHeight - 2) / 2,
        class: "axis-label axis-row-label distribution-length-label",
      });
      label.textContent = index === 20 ? "21+" : String(index + 1);
      svg.append(label);
    }
    const outline = index === 20 ? null : svgElement("rect", {
      x: offsetX,
      y,
      width: 0,
      height: rowHeight - 2,
      class: "distribution-global compressed-distribution-bar",
    });
    const bar = svgElement("rect", {
      x: offsetX,
      y: y + 1,
      width: 0,
      height: rowHeight - 4,
      class: "distribution-shard compressed-distribution-bar",
    });
    const title = svgElement("title");
    bar.append(title);
    outlines.push(outline);
    bars.push(bar);
    titles.push(title);
    if (outline) svg.append(outline);
    svg.append(bar);
  }
  return {svg, width, plotWidth, shardKeyLabel, outlines, bars, titles};
}

function renderCompressedLengthChart(shard, shardNames, profile, width) {
  const stats = profile.shardStats[shard];
  const title = byId("compressed-length-heading");
  title.textContent = `Prefix “${shard}” · average length ${stats[1].toFixed(1)}`;

  const chart = byId("compressed-length-chart");
  if (!compressedChartState?.elements || compressedChartState.elements.width !== width) {
    const elements = compressedChartElements(shard, width);
    chart.replaceChildren(elements.svg);
    compressedChartState = {shard, names: shardNames, elements};
  }

  const {elements} = compressedChartState;
  const shardBuckets = bucketNameLengths(shardNames);
  const globalBuckets = normaliseBuckets(bucketLengths(profile.lengthCounts), shardNames.length);
  const maximum = lengthScaleMaximum(shardBuckets, globalBuckets);
  elements.svg.setAttribute(
    "aria-label",
    `Name length distribution for shard ${shard} compared with the global distribution`,
  );
  elements.shardKeyLabel.textContent = `shard ${shard}`;
  shardBuckets.forEach((count, index) => {
    const globalCount = globalBuckets[index];
    elements.outlines[index]?.setAttribute("width", elements.plotWidth * globalCount / maximum);
    elements.bars[index].setAttribute("width", elements.plotWidth * count / maximum);
    elements.titles[index].textContent = `${index === 20 ? "21+" : index + 1} characters: shard ${count}, global ${globalCount.toFixed(1)}`;
  });
  compressedChartState = {shard, names: shardNames, elements};
}

async function indicateShard(shard) {
  if (!lengthProfile || !byId("compressed-length-panel")) return;
  const stats = lengthProfile.shardStats[shard];
  if (!stats) return;
  const requestId = ++compressedShardRequestId;
  byId("compressed-length-heading").textContent = `Prefix “${shard}” · loading length profile…`;
  try {
    const shardNames = await fetchShardNames(shard);
    if (requestId !== compressedShardRequestId) return;
    renderCompressedLengthChart(shard, shardNames, lengthProfile, compressedChartWidth);
  } catch (error) {
    if (requestId !== compressedShardRequestId) return;
    byId("compressed-length-heading").textContent = `Prefix “${shard}” · length profile unavailable`;
  }
}

function renderLengthChart(lengthByEcosystem, availableWidth) {
  const ecosystems = Object.keys(lengthByEcosystem).sort();
  const rows = ecosystems.map((ecosystem) => bucketLengths(lengthByEcosystem[ecosystem]));
  const maximum = lengthScaleMaximum(...rows);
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

  lengthAxisTicks(cell).forEach((length) => {
    const index = length - 1;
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
        fill: count && column !== 20
          ? `rgba(112, 225, 206, ${shade(count, maximum)})`
          : "rgba(255, 255, 255, .025)",
      });
      const title = svgElement("title");
      title.textContent = `${ecosystem}, ${column === 20 ? "21+" : column + 1}: ${formatNumber(count)} names`;
      rect.append(title);
      svg.append(rect);
    });
  });
  byId("length-chart").replaceChildren(svg);
}

function removeShardLengthChart() {
  byId("shard-length-chart")?.remove();
}

function renderShardLengthChart(shard, shardNames, profile) {
  const chart = document.createElement("div");
  chart.id = "shard-length-chart";
  chart.className = "chart-scroll shard-length-chart";
  const names = byId("shard-names");
  names.before(chart);

  const shardBuckets = bucketNameLengths(shardNames);
  const globalBuckets = normaliseBuckets(bucketLengths(profile.lengthCounts), shardNames.length);
  const maximum = lengthScaleMaximum(shardBuckets, globalBuckets);
  const width = Math.max(460, chartContentWidth(chart));
  const offsetX = 58;
  const offsetY = 48;
  const trailingSpace = 18;
  const rowHeight = 15;
  const plotWidth = width - offsetX - trailingSpace;
  const height = offsetY + 21 * rowHeight + 24;
  const svg = svgElement("svg", {
    viewBox: `0 0 ${width} ${height}`,
    width,
    height,
    role: "img",
    "aria-label": `Name length distribution for shard ${shard} compared with the global distribution`,
  });
  svg.style.setProperty("--axis-font-size", "9px");

  const axisTitle = svgElement("text", {x: offsetX - 10, y: 19, class: "distribution-axis-title"});
  axisTitle.textContent = "name length";
  svg.append(axisTitle);

  const shardKey = svgElement("rect", {x: offsetX + 42, y: 10, width: 16, height: 9, class: "distribution-shard-key"});
  const shardKeyLabel = svgElement("text", {x: offsetX + 64, y: 18, class: "distribution-key-label"});
  shardKeyLabel.textContent = `shard ${shard}`;
  const globalKey = svgElement("rect", {x: offsetX + 150, y: 10, width: 16, height: 9, class: "distribution-global"});
  const globalKeyLabel = svgElement("text", {x: offsetX + 172, y: 18, class: "distribution-key-label"});
  globalKeyLabel.textContent = "global";
  svg.append(shardKey, shardKeyLabel, globalKey, globalKeyLabel);

  shardBuckets.forEach((count, index) => {
    const y = offsetY + index * rowHeight;
    const label = svgElement("text", {
      x: offsetX - 10,
      y: y + (rowHeight - 3) / 2,
      class: "axis-label axis-row-label distribution-length-label",
    });
    label.textContent = index === 20 ? "21+" : String(index + 1);
    const globalCount = globalBuckets[index];
    const bar = svgElement("rect", {
      x: offsetX,
      y: y + 2,
      width: plotWidth * count / maximum,
      height: rowHeight - 7,
      class: "distribution-shard",
    });
    const title = svgElement("title");
    title.textContent = `${index === 20 ? "21+" : index + 1} characters: shard ${count}, global ${globalCount.toFixed(1)}`;
    bar.append(title);
    svg.append(label);
    if (index !== 20) {
      const outline = svgElement("rect", {
        x: offsetX,
        y,
        width: plotWidth * globalCount / maximum,
        height: rowHeight - 3,
        class: "distribution-global",
      });
      svg.append(outline);
    }
    svg.append(bar);
  });
  chart.replaceChildren(svg);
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
  removeShardLengthChart();
  error.hidden = true;
  try {
    const shardNames = await fetchShardNames(shard);
    if (requestId !== shardRequestId) return;
    const stats = lengthProfile?.shardStats[shard];
    count.textContent = shardSummary(shardNames.length, stats);
    if (stats) renderShardLengthChart(shard, shardNames, lengthProfile);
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
    lengthProfile = lengthProfileFromAggregates(aggregates);
    if (lengthProfile) {
      createCompressedLengthPanel();
      const initialShard = Object.entries(aggregates.shard_counts)
        .filter(([shard]) => !isHashBucketShard(shard) && lengthProfile.shardStats[shard])
        .sort(([leftShard, leftCount], [rightShard, rightCount]) => (
          rightCount - leftCount || leftShard.localeCompare(rightShard)
        ))[0]?.[0];
      if (initialShard) indicateShard(initialShard);
    }
    observeChartWidth(byId("heatmap"), (width) => renderHeatmap(aggregates.shard_counts, width, lengthProfile));
    observeChartWidth(byId("length-chart"), (width) => renderLengthChart(aggregates.length_by_ecosystem, width));
  } catch (error) {
    warning.textContent = `The namespace map could not be loaded. ${error.message}`;
    warning.hidden = false;
  }
}

boot();
