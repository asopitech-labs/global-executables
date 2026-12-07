import {
  BASE_LIGHTNESS,
  BASE_SATURATION,
  bucketLengths,
  bucketNameLengths,
  compareHeatmapCharacters,
  deviationHue,
  ECOSYSTEM_LENGTH_TICKS,
  ecosystemLengthRows,
  ecosystemShareMaximum,
  legendGroundPalette,
  lengthAxisTicks,
  meaningfulLengthDeviation,
  lengthProfileDescription,
  lengthProfileFromAggregates,
  lengthProfileTicks,
  lengthScaleMaximum,
  lengthTableRows,
  formatPercentagePointDifference,
  formatShare,
  monotoneCubicSegments,
  normaliseBuckets,
  prefixFill,
  shade,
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
let legendShardRequestId = 0;
let hoverIntentTimer = null;
let lengthProfile = null;
let legendChartWidth = 0;
let legendChartState = null;
let selectedLegendState = null;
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
  const paddingLeft = parseFloat(style.paddingLeft) || 0;
  const paddingRight = parseFloat(style.paddingRight) || 0;
  const width = Math.floor(container.clientWidth - paddingLeft - paddingRight);
  return Number.isFinite(width) ? width : 0;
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

function createDeviationPlane(profile) {
  const section = document.createElement("div");
  section.className = "deviation-legend";

  const compass = document.createElement("div");
  compass.className = "deviation-compass";
  for (const [label, className] of [
    ["Wider", "deviation-wider"],
    ["Shorter", "deviation-shorter"],
    ["Longer", "deviation-longer"],
    ["Narrower", "deviation-narrower"],
  ]) {
    const anchor = document.createElement("span");
    anchor.className = `deviation-anchor ${className}`;
    anchor.textContent = label;
    compass.append(anchor);
  }
  const plot = document.createElement("div");
  plot.className = "deviation-plot";
  const marker = document.createElement("span");
  marker.id = "deviation-marker";
  marker.className = "deviation-marker";
  marker.hidden = true;
  marker.setAttribute("aria-hidden", "true");
  plot.append(marker);
  compass.append(plot);

  const status = document.createElement("p");
  status.id = "deviation-status";
  status.className = "legend-note deviation-status";
  status.textContent = "Hue position appears for a meaningful length deviation.";

  const reference = document.createElement("p");
  reference.className = "legend-note deviation-reference";
  reference.textContent = `Reference: global mean ${profile.mean.toFixed(1)}, sd ${profile.sd.toFixed(1)}.`;
  section.append(compass, status, reference);
  return section;
}

function createIntegratedLegend(profile, minimum, maximum) {
  const ground = document.createElement("div");
  ground.id = "dynamic-legend-ground";
  ground.className = "dynamic-legend-ground";
  applyLegendPalette(ground, legendGroundPalette(minimum, maximum));
  ground.setAttribute("aria-label", "Dynamic count, length-deviation, and length-profile legend");

  const heading = document.createElement("div");
  heading.className = "dynamic-legend-heading";
  const count = document.createElement("p");
  count.id = "dynamic-legend-count";
  count.className = "dynamic-legend-count";
  count.textContent = `Count lightness · ${formatNumber(minimum)}–${formatNumber(maximum)} names`;
  const title = document.createElement("h3");
  title.id = "dynamic-legend-heading";
  title.textContent = "Choose a prefix";
  heading.append(count, title);

  const body = document.createElement("div");
  body.className = "dynamic-legend-body";
  body.append(createDeviationPlane(profile));
  const profileWrap = document.createElement("div");
  profileWrap.className = "legend-length-profile";
  const chart = document.createElement("div");
  chart.id = "legend-length-chart";
  chart.className = "legend-length-chart";
  chart.setAttribute("aria-live", "polite");
  profileWrap.append(chart);
  body.append(profileWrap);

  const note = document.createElement("p");
  note.className = "legend-note dynamic-legend-note";
  note.textContent = `Ground lightness uses the count-only square-root scale (${formatNumber(minimum)}–${formatNumber(maximum)} names); hue appears only on the position marker.`;
  ground.append(heading, body, note);

  return ground;
}

function applyLegendPalette(ground, palette) {
  ground.style.setProperty("--legend-ground", palette.fill);
  ground.style.setProperty("--legend-ink", palette.ink);
  ground.style.setProperty("--legend-muted", palette.muted);
  ground.style.setProperty("--legend-line", palette.darkInk ? "rgba(0, 0, 0, .35)" : "rgba(255, 255, 255, .32)");
  ground.style.setProperty("--profile-shard", palette.shard);
  ground.style.setProperty("--profile-global", palette.global);
}

function observeIntegratedLegend(profile) {
  const chart = byId("legend-length-chart");
  legendChartState = null;
  observeChartWidth(chart, (width) => {
    legendChartWidth = width;
    if (selectedLegendState) {
      renderIntegratedLegend(
        selectedLegendState.shard,
        selectedLegendState.names,
        profile,
        width,
        selectedLegendState.count,
        selectedLegendState.maximum,
      );
    }
  });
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
  if (profile) {
    legend.append(createIntegratedLegend(profile, minimum, maximum));
    observeIntegratedLegend(profile);
  } else {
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
  }
  details.hidden = false;
}

function renderHeatmap(shardCounts, availableWidth, profile) {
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
    const lengthDescription = lengthProfileDescription(profile?.shardStats[shard], profile);
    const cellLabel = `${shard}: ${formatNumber(count)} names${lengthDescription ? `; ${lengthDescription}` : ""}`;
    const rect = svgElement("rect", {
      x: offsetX + bandColumn * cell + 1,
      y: bandY + offsetY + row * cell + 1,
      width: cell - 3,
      height: cell - 3,
      rx: 3,
      class: "heat-cell",
      fill: prefixFill(count, maximum, profile?.shardStats[shard], profile),
      tabindex: 0,
      role: "button",
      "aria-label": cellLabel,
    });
    const title = svgElement("title");
    title.textContent = `${shard}: ${formatNumber(count)} names`;
    rect.append(title);
    const indicateImmediately = () => {
      clearHoverIntent();
      indicateShard(shard, count, maximum);
    };
    const select = () => {
      indicateImmediately();
      loadShard(shard);
    };
    if (profile) {
      rect.addEventListener("mouseenter", () => scheduleShardIndication(shard, count, maximum));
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
  renderHeatmapDetails(entries, maximum, profile);
}

function clearHoverIntent() {
  if (hoverIntentTimer !== null) window.clearTimeout(hoverIntentTimer);
  hoverIntentTimer = null;
}

function scheduleShardIndication(shard, count, maximum) {
  clearHoverIntent();
  hoverIntentTimer = window.setTimeout(() => {
    hoverIntentTimer = null;
    indicateShard(shard, count, maximum);
  }, HOVER_INTENT_MS);
}

function legendChartElements(shard, width) {
  const plotLeft = 10;
  const plotTop = 28;
  const plotBottom = 112;
  const plotRight = width - 10;
  const height = 146;
  const svg = svgElement("svg", {
    viewBox: `0 0 ${width} ${height}`,
    width,
    height,
    role: "img",
  });
  svg.style.setProperty("--axis-font-size", "9px");

  const shardKey = svgElement("line", {x1: 10, y1: 13, x2: 28, y2: 13, class: "distribution-legend-swatch distribution-shard-line"});
  const shardKeyLabel = svgElement("text", {x: 34, y: 16, class: "distribution-key-label"});
  shardKeyLabel.textContent = `shard ${shard}`;
  const globalKeyX = Math.max(116, width / 2);
  const globalKey = svgElement("line", {x1: globalKeyX, y1: 13, x2: globalKeyX + 18, y2: 13, class: "distribution-legend-swatch distribution-global-line"});
  const globalKeyLabel = svgElement("text", {x: globalKeyX + 24, y: 16, class: "distribution-key-label"});
  globalKeyLabel.textContent = "global";
  svg.append(shardKey, shardKeyLabel, globalKey, globalKeyLabel);

  const xForIndex = (index) => plotLeft + index * (plotRight - plotLeft) / 19;
  lengthProfileTicks().forEach((length) => {
    const label = svgElement("text", {
      x: xForIndex(length - 1),
      y: 137,
      class: "axis-label distribution-x-label",
    });
    label.textContent = String(length);
    svg.append(label);
  });

  const shardLine = svgElement("path", {class: "distribution-line distribution-shard-line"});
  const globalLine = svgElement("path", {class: "distribution-line distribution-global-line"});
  const shardPoints = Array.from({length: 20}, () => (
    svgElement("circle", {r: 1.45, class: "distribution-point distribution-shard-point", "aria-hidden": "true"})
  ));
  const globalPoints = Array.from({length: 20}, () => (
    svgElement("circle", {r: 1.45, class: "distribution-point distribution-global-point", "aria-hidden": "true"})
  ));
  svg.append(shardLine, globalLine, ...shardPoints, ...globalPoints);
  return {
    svg,
    width,
    plotLeft,
    plotTop,
    plotBottom,
    plotRight,
    shardKeyLabel,
    shardLine,
    globalLine,
    shardPoints,
    globalPoints,
    geometry: null,
    animationFrame: null,
  };
}

function lengthProfileGeometry(elements, shardBuckets, globalBuckets, maximum) {
  const yForCount = (count) => {
    const clamped = Math.min(count, maximum);
    return elements.plotBottom
      - clamped / maximum * (elements.plotBottom - elements.plotTop);
  };
  const xForIndex = (index) => (
    elements.plotLeft + index * (elements.plotRight - elements.plotLeft) / 19
  );
  const series = (buckets) => buckets.map((count, index) => [xForIndex(index), yForCount(count)]);
  return {shard: series(shardBuckets), global: series(globalBuckets)};
}

function pathFromPoints(points) {
  const segments = monotoneCubicSegments(points);
  if (!segments.length) return "";
  const [firstX, firstY] = segments[0].start;
  return [
    `M${firstX.toFixed(2)},${firstY.toFixed(2)}`,
    ...segments.map(({control1, control2, end}) => (
      `C${control1[0].toFixed(2)},${control1[1].toFixed(2)} `
      + `${control2[0].toFixed(2)},${control2[1].toFixed(2)} `
      + `${end[0].toFixed(2)},${end[1].toFixed(2)}`
    )),
  ].join(" ");
}

function applyLengthProfileGeometry(elements, geometry) {
  for (const [name, line, markers] of [
    ["shard", elements.shardLine, elements.shardPoints],
    ["global", elements.globalLine, elements.globalPoints],
  ]) {
    const points = geometry[name];
    line.setAttribute("d", pathFromPoints(points));
    points.forEach(([x, y], index) => {
      markers[index].setAttribute("cx", x);
      markers[index].setAttribute("cy", y);
    });
  }
}

function interpolateGeometry(from, to, progress) {
  const point = (left, right) => [
    left[0] + (right[0] - left[0]) * progress,
    left[1] + (right[1] - left[1]) * progress,
  ];
  const series = (name) => from[name].map((value, index) => point(value, to[name][index]));
  return {shard: series("shard"), global: series("global")};
}

function updateLengthProfileGeometry(elements, geometry) {
  const reduceMotion = typeof window.matchMedia === "function"
    && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (
    !elements.geometry
    || reduceMotion
    || typeof window.requestAnimationFrame !== "function"
  ) {
    applyLengthProfileGeometry(elements, geometry);
    elements.geometry = geometry;
    return;
  }
  if (elements.animationFrame !== null && typeof window.cancelAnimationFrame === "function") {
    window.cancelAnimationFrame(elements.animationFrame);
  }
  const previous = elements.geometry;
  const startedAt = performance.now();
  const step = (now) => {
    const progress = Math.min(1, (now - startedAt) / 240);
    const current = interpolateGeometry(previous, geometry, progress);
    applyLengthProfileGeometry(elements, current);
    elements.geometry = current;
    if (progress < 1) {
      elements.animationFrame = window.requestAnimationFrame(step);
    } else {
      elements.animationFrame = null;
      elements.geometry = geometry;
    }
  };
  elements.animationFrame = window.requestAnimationFrame(step);
}

function renderIntegratedLegend(shard, shardNames, profile, width, count, maximumCount) {
  const stats = profile.shardStats[shard];
  const title = byId("dynamic-legend-heading");
  const ground = byId("dynamic-legend-ground");
  if (!stats || !title || !ground || width < 1) return;
  title.textContent = `Prefix “${shard}” · average length ${stats[1].toFixed(1)} ± ${stats[2].toFixed(1)}`;

  const countShade = shade(count, maximumCount);
  const palette = legendGroundPalette(count, maximumCount);
  applyLegendPalette(ground, palette);
  ground.dataset.shard = shard;
  ground.dataset.count = String(count);
  ground.dataset.countShade = countShade.toFixed(4);
  ground.dataset.groundLuminance = palette.groundLuminance.toFixed(4);
  ground.dataset.textContrast = palette.textContrast.toFixed(2);
  ground.dataset.groundSource = "count-only";
  ground.dataset.contrast = palette.darkInk ? "dark" : "light";
  byId("dynamic-legend-count").textContent = `Count lightness · ${formatNumber(count)} names`;

  const marker = byId("deviation-marker");
  const deviation = meaningfulLengthDeviation(stats, profile);
  marker.hidden = !deviation;
  const description = lengthProfileDescription(stats, profile);
  byId("deviation-status").textContent = description || "Length deviation unavailable";
  if (deviation) {
    const positionScale = Math.max(1, deviation.r);
    const markerX = 50 + 45 * deviation.x / positionScale;
    const markerY = 50 - 45 * deviation.y / positionScale;
    const hue = deviationHue(deviation);
    marker.style.setProperty("--marker-x", `${markerX.toFixed(2)}%`);
    marker.style.setProperty("--marker-y", `${markerY.toFixed(2)}%`);
    marker.style.setProperty("--marker-hue", `hsl(${hue.toFixed(2)}, ${BASE_SATURATION}%, ${BASE_LIGHTNESS}%)`);
    marker.dataset.shard = shard;
    marker.dataset.hue = hue.toFixed(2);
  }

  const chart = byId("legend-length-chart");
  if (!legendChartState?.elements || legendChartState.elements.width !== width) {
    const elements = legendChartElements(shard, width);
    chart.replaceChildren(elements.svg);
    legendChartState = {shard, names: shardNames, elements};
  }

  const {elements} = legendChartState;
  const shardBuckets = bucketNameLengths(shardNames).slice(0, 20);
  const shardExactTotal = shardBuckets.reduce((sum, value) => sum + value, 0);
  const globalBuckets = normaliseBuckets(
    bucketLengths(profile.lengthCounts).slice(0, 20),
    shardExactTotal,
  );
  const maximum = lengthScaleMaximum(shardBuckets, globalBuckets);
  elements.svg.setAttribute(
    "aria-label",
    `Exact name lengths 1 through 20 for shard ${shard} compared with the global profile`,
  );
  elements.svg.dataset.scaleMaximum = String(maximum);
  elements.svg.dataset.lengthRange = "1-20";
  elements.svg.dataset.shard = shard;
  elements.shardKeyLabel.textContent = `shard ${shard}`;
  updateLengthProfileGeometry(
    elements,
    lengthProfileGeometry(elements, shardBuckets, globalBuckets, maximum),
  );
  legendChartState = {shard, names: shardNames, elements};
  selectedLegendState = {shard, names: shardNames, count, maximum: maximumCount};
}

async function indicateShard(shard, count, maximum) {
  if (!lengthProfile || !byId("dynamic-legend-ground")) return;
  const stats = lengthProfile.shardStats[shard];
  if (!stats) return;
  const requestId = ++legendShardRequestId;
  byId("dynamic-legend-ground").setAttribute("aria-busy", "true");
  try {
    const shardNames = await fetchShardNames(shard);
    if (requestId !== legendShardRequestId) return;
    renderIntegratedLegend(shard, shardNames, lengthProfile, legendChartWidth, count, maximum);
    byId("dynamic-legend-ground").setAttribute("aria-busy", "false");
  } catch (error) {
    if (requestId !== legendShardRequestId) return;
    byId("dynamic-legend-heading").textContent = `Prefix “${shard}” · length profile unavailable`;
    byId("dynamic-legend-ground").setAttribute("aria-busy", "false");
  }
}

function renderLengthChart(lengthByEcosystem, availableWidth) {
  const rows = ecosystemLengthRows(lengthByEcosystem);
  const maximum = ecosystemShareMaximum(rows);
  const compact = availableWidth < 640;
  const width = availableWidth;
  const top = compact ? 58 : 42;
  const rowHeight = compact ? 92 : 62;
  const labelWidth = compact ? 8 : Math.min(150, Math.max(118, width * .16));
  const annotationWidth = compact ? 8 : Math.min(230, Math.max(190, width * .23));
  const plotStart = labelWidth;
  const plotEnd = width - annotationWidth;
  const plotWidth = Math.max(1, plotEnd - plotStart);
  const plotOffset = compact ? 35 : 9;
  const plotHeight = compact ? 42 : 40;
  const axisY = top + rows.length * rowHeight + 16;
  const height = axisY + 38;
  const svg = svgElement("svg", {
    viewBox: `0 0 ${width} ${height}`,
    width,
    height,
    role: "img",
    "aria-label": "Executable name-length distributions by ecosystem. Curves share one percentage scale set only by ecosystems with at least 1,000 names. Small-sample peaks above that scale are clipped at the plot top. Rows are ordered by the share at 15 characters and above, and each row states its sample size and tail shares.",
  });
  const maximumPercent = maximum * 100;
  const scale = svgElement("text", {x: plotStart, y: 18, class: "ecosystem-scale"});
  scale.textContent = compact
    ? `share · common 0–${maximumPercent.toFixed(1)}%`
    : `share within ecosystem · common 0–${maximumPercent.toFixed(1)}%`;
  const scaleRule = svgElement("text", {
    x: compact ? plotStart : plotEnd,
    y: compact ? 34 : 18,
    class: "ecosystem-scale",
    ...(compact ? {} : {"text-anchor": "end"}),
  });
  scaleRule.textContent = compact
    ? "small samples don't set scale · ↑ clipped"
    : "small samples do not set scale · top ticks = clipped";
  svg.append(scale, scaleRule);

  const pointX = (index) => plotStart + index * plotWidth / 29;
  rows.forEach((row, rowIndex) => {
    const rowTop = top + rowIndex * rowHeight;
    const plotTop = rowTop + plotOffset;
    const baselineY = plotTop + plotHeight;
    const name = svgElement("text", {
      x: compact ? plotStart : 0,
      y: rowTop + (compact ? 10 : 17),
      class: "ecosystem-name",
    });
    name.textContent = row.ecosystem;
    const sample = svgElement("text", {
      x: compact ? plotEnd : 0,
      y: rowTop + (compact ? 10 : 34),
      class: `ecosystem-sample${row.smallSample ? " ecosystem-small-sample" : ""}`,
      ...(compact ? {"text-anchor": "end"} : {}),
    });
    sample.textContent = `n=${formatNumber(row.denominator)}${row.smallSample ? " · small sample" : ""}`;
    const tail = svgElement("text", {
      x: compact ? plotStart : plotEnd + 14,
      y: rowTop + (compact ? 26 : 17),
      class: "ecosystem-tail",
    });
    tail.textContent = `15+ ${(row.tail15Share * 100).toFixed(1)}% · 21+ ${(row.tail21Share * 100).toFixed(1)}%`;
    const overflow = svgElement("text", {
      x: compact ? plotEnd : plotEnd + 14,
      y: rowTop + (compact ? 26 : 34),
      class: "ecosystem-overflow",
      ...(compact ? {"text-anchor": "end"} : {}),
    });
    overflow.textContent = `31+ ${(row.over30Share * 100).toFixed(1)}%`;

    const ceiling = svgElement("line", {
      x1: plotStart,
      x2: plotEnd,
      y1: plotTop,
      y2: plotTop,
      class: "ecosystem-grid",
    });
    const baseline = svgElement("line", {
      x1: plotStart,
      x2: plotEnd,
      y1: baselineY,
      y2: baselineY,
      class: "ecosystem-baseline",
    });
    const points = row.exactShares.map((share, index) => ({
      clipped: share > maximum,
      index,
      share,
      x: pointX(index),
      y: maximum > 0
        ? baselineY - Math.min(share, maximum) / maximum * plotHeight
        : share > 0 ? plotTop : baselineY,
    }));
    const curve = svgElement("path", {
      d: points.map(({x, y}, index) => `${index ? "L" : "M"}${x.toFixed(2)} ${y.toFixed(2)}`).join(" "),
      class: `ecosystem-curve${row.smallSample ? " ecosystem-curve-small" : ""}`,
    });
    const title = svgElement("title");
    title.textContent = `${row.ecosystem}: n=${formatNumber(row.denominator)}, 15+ ${(row.tail15Share * 100).toFixed(1)}%, 21+ ${(row.tail21Share * 100).toFixed(1)}%, 31+ ${(row.over30Share * 100).toFixed(1)}%`;
    curve.append(title);
    svg.append(name, sample, tail, overflow, ceiling, baseline, curve);
    points.forEach(({clipped, index, share, x, y}) => {
      svg.append(svgElement("circle", {
        cx: x,
        cy: y,
        r: compact ? 1.15 : 1.35,
        class: `ecosystem-point${row.smallSample ? " ecosystem-point-small" : ""}`,
        "aria-hidden": "true",
      }));
      if (!clipped) return;
      const clipMarker = svgElement("line", {
        x1: x,
        x2: x,
        y1: plotTop - 2,
        y2: plotTop + 6,
        class: "ecosystem-clip-marker",
        "data-length": index + 1,
        "data-share": `${(share * 100).toFixed(1)}%`,
      });
      const clipTitle = svgElement("title");
      clipTitle.textContent = `${row.ecosystem}, length ${index + 1}: ${(share * 100).toFixed(1)}%, clipped at the common ${maximumPercent.toFixed(1)}% maximum`;
      clipMarker.append(clipTitle);
      svg.append(clipMarker);
    });
  });

  ECOSYSTEM_LENGTH_TICKS.forEach((length) => {
    const x = pointX(length - 1);
    const label = svgElement("text", {x, y: axisY, class: "ecosystem-axis-label"});
    label.textContent = String(length);
    svg.append(label);
  });
  const axisTitle = svgElement("text", {
    x: plotStart + plotWidth / 2,
    y: axisY + 22,
    class: "ecosystem-axis-title",
  });
  axisTitle.textContent = compact
    ? "exact name length (characters)"
    : "exact executable name length (characters)";
  svg.append(axisTitle);
  byId("length-chart").replaceChildren(svg);
}

function removeShardLengthTable() {
  byId("shard-length-table-section")?.remove();
}

function tableCell(tagName, text, className = "") {
  const cell = document.createElement(tagName);
  cell.textContent = text;
  if (className) cell.className = className;
  return cell;
}

function renderShardLengthTable(shardNames, profile) {
  const section = document.createElement("section");
  section.id = "shard-length-table-section";
  section.className = "shard-length-table-section";

  const heading = document.createElement("h3");
  heading.id = "shard-length-table-heading";
  heading.className = "shard-subheading";
  heading.textContent = "Name lengths";

  const wrap = document.createElement("div");
  wrap.id = "shard-length-table-wrap";
  wrap.className = "shard-length-table-wrap";
  const table = document.createElement("table");
  table.id = "shard-length-table";
  table.className = "shard-length-table";
  table.setAttribute("aria-labelledby", heading.id);

  const head = document.createElement("thead");
  const headRow = document.createElement("tr");
  for (const label of ["Length", "Shard count", "Shard share", "Global share", "Difference (pp)"]) {
    const cell = tableCell("th", label);
    cell.setAttribute("scope", "col");
    headRow.append(cell);
  }
  head.append(headRow);

  const body = document.createElement("tbody");
  const rows = lengthTableRows(shardNames, profile.lengthCounts);
  const globalTotal = Object.values(profile.lengthCounts)
    .reduce((sum, value) => sum + value, 0);
  for (const row of rows) {
    const shardShare = shardNames.length ? row.shardCount / shardNames.length : 0;
    const globalShare = globalTotal ? row.globalCount / globalTotal : 0;
    const tableRow = document.createElement("tr");
    if (row.remainder) tableRow.className = "length-table-remainder";
    const length = tableCell("th", row.label);
    length.setAttribute("scope", "row");
    tableRow.append(
      length,
      tableCell("td", formatNumber(row.shardCount)),
      tableCell("td", formatShare(shardShare)),
      tableCell("td", formatShare(globalShare)),
      tableCell("td", formatPercentagePointDifference(shardShare - globalShare)),
    );
    body.append(tableRow);
  }
  table.append(head, body);
  wrap.append(table);
  section.append(heading, wrap);

  const names = byId("shard-names");
  const anchor = byId("shard-names-heading") || names;
  anchor.before(section);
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
  removeShardLengthTable();
  error.hidden = true;
  try {
    const shardNames = await fetchShardNames(shard);
    if (requestId !== shardRequestId) return;
    const stats = lengthProfile?.shardStats[shard];
    count.textContent = shardSummary(shardNames.length, stats);
    if (stats) renderShardLengthTable(shardNames, lengthProfile);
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
    observeChartWidth(byId("heatmap"), (width) => renderHeatmap(aggregates.shard_counts, width, lengthProfile));
    if (lengthProfile) {
      const visibleEntries = Object.entries(aggregates.shard_counts)
        .filter(([shard]) => !/^_[0-9a-f]{2}$/.test(shard));
      const [initialShard, initialCount] = visibleEntries
        .filter(([shard]) => !/^_[0-9a-f]{2}$/.test(shard) && lengthProfile.shardStats[shard])
        .sort(([leftShard, leftCount], [rightShard, rightCount]) => (
          rightCount - leftCount || leftShard.localeCompare(rightShard)
        ))[0] || [];
      const maximum = Math.max(0, ...visibleEntries.map(([, count]) => count));
      if (initialShard) indicateShard(initialShard, initialCount, maximum);
    }
    observeChartWidth(byId("length-chart"), (width) => renderLengthChart(aggregates.length_by_ecosystem, width));
  } catch (error) {
    warning.textContent = `The namespace map could not be loaded. ${error.message}`;
    warning.hidden = false;
  }
}

boot();
