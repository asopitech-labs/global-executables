import {
  BASE_HUE,
  bucketLengths,
  bucketNameLengths,
  compareHeatmapCharacters,
  deviationHue,
  ECOSYSTEM_LENGTH_TICKS,
  ecosystemLengthRows,
  ecosystemShareMaximum,
  legendBandLightness,
  lengthAxisTicks,
  lengthDeviation,
  meaningfulLengthDeviation,
  lengthProfileDescription,
  lengthProfileFromAggregates,
  lengthProfileTicks,
  lengthScaleMaximum,
  lengthTableRows,
  formatPercentagePointDifference,
  formatShare,
  meanLegendBandLightness,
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
const LIGHT_BAND_THRESHOLD = 55;
let shardRequestId = 0;
let legendShardRequestId = 0;
let hoverIntentTimer = null;
let lengthProfile = null;
let legendChartWidth = 0;
let legendChartState = null;
let selectedLegendState = null;
let selectedHeatmapShard = "go";
let heatmapCells = new Map();
const shardNamesCache = new Map();

function trackMapCellSelect() {
  if (typeof window.va === "function") {
    window.va('event', { name: 'map_cell_select' });
  }
}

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

function popupLine(label, id) {
  const line = document.createElement("p");
  line.className = "hue-popup-line";
  const term = document.createElement("strong");
  term.textContent = `${label}: `;
  const value = document.createElement("span");
  value.id = id;
  line.append(term, value);
  return line;
}

function setLegendPopup(open) {
  const marker = byId("hue-position-marker");
  const popup = byId("hue-marker-popup");
  const band = byId("hue-profile-band");
  if (!marker || !popup || !band) return;
  marker.setAttribute("aria-expanded", String(open));
  popup.hidden = !open;
  band.dataset.popupOpen = String(open);
}

function createHueBand() {
  const band = document.createElement("div");
  band.id = "hue-profile-band";
  band.className = "hue-profile-band band-ticks-light";
  band.setAttribute("aria-label", "Name-length distribution and tendency band");
  band.setAttribute("aria-describedby", "hue-band-caption");

  const chart = document.createElement("div");
  chart.id = "legend-length-chart";
  chart.className = "legend-length-chart";
  chart.setAttribute("aria-live", "polite");

  const marker = document.createElement("button");
  marker.id = "hue-position-marker";
  marker.className = "hue-position-marker is-noise-floor";
  marker.type = "button";
  marker.hidden = true;
  marker.setAttribute("aria-controls", "hue-marker-popup");
  marker.setAttribute("aria-expanded", "false");
  marker.addEventListener("focus", () => setLegendPopup(true));
  marker.addEventListener("click", () => setLegendPopup(true));
  marker.addEventListener("pointerdown", () => setLegendPopup(true));
  marker.addEventListener("pointermove", (event) => {
    if (event.buttons) setLegendPopup(true);
  });
  marker.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      setLegendPopup(true);
    } else if (event.key === "Escape") {
      setLegendPopup(false);
    }
  });

  const popup = document.createElement("div");
  popup.id = "hue-marker-popup";
  popup.className = "hue-marker-popup";
  popup.hidden = true;
  popup.setAttribute("role", "status");
  popup.append(
    popupLine("Prefix", "hue-popup-prefix"),
    popupLine("Name count", "hue-popup-count"),
    popupLine("Average length", "hue-popup-average"),
    popupLine("Deviation", "hue-popup-deviation"),
    popupLine("Global reference", "hue-popup-global"),
  );
  band.append(chart, marker, popup);
  return band;
}

function hueBandKeyItem(label, swatchClass, labelId = "") {
  const item = document.createElement("span");
  item.className = "hue-band-key-item";
  const swatch = document.createElement("span");
  swatch.className = `hue-band-key-swatch ${swatchClass}`;
  swatch.setAttribute("aria-hidden", "true");
  const text = document.createElement("span");
  if (labelId) text.id = labelId;
  text.textContent = label;
  item.append(swatch, text);
  return item;
}

function createHueBandKey() {
  const key = document.createElement("div");
  key.id = "hue-band-key";
  key.className = "hue-band-key";
  key.setAttribute("aria-label", "Chart and tendency band key");
  key.append(
    hueBandKeyItem("selected shard", "hue-band-key-solid", "hue-band-key-shard"),
    hueBandKeyItem("global", "hue-band-key-dashed"),
    hueBandKeyItem("lightness · count", "hue-band-key-lightness"),
    hueBandKeyItem("selected tendency", "hue-band-key-marker", "hue-band-key-tendency"),
  );
  return key;
}

function createHueBandCaption() {
  const caption = document.createElement("p");
  caption.id = "hue-band-caption";
  caption.className = "chart-caption";
  caption.textContent = "Exact name lengths 1–20.";
  return caption;
}

function applyBandLightness(band, lightness, source) {
  const tickTone = lightness >= LIGHT_BAND_THRESHOLD ? "dark" : "light";
  band.style.setProperty("--band-lightness", `${lightness.toFixed(2)}%`);
  band.className = `hue-profile-band band-ticks-${tickTone}`;
  band.dataset.bandLightness = lightness.toFixed(2);
  band.dataset.lightnessSource = source;
  band.dataset.tickTone = tickTone;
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
        selectedLegendState.updateBandLightness,
      );
    }
  });
}

function renderHeatmapDetails(entries, maximum, profile) {
  const details = byId("heatmap-details");
  const legend = byId("heatmap-legend");
  details.hidden = true;
  legend.replaceChildren();

  const nonzeroEntries = entries.filter(([, count]) => count > 0);
  if (!nonzeroEntries.length) return;

  const minimum = Math.min(...nonzeroEntries.map(([, count]) => count));
  if (profile) {
    const band = createHueBand();
    const meanLightness = meanLegendBandLightness(
      entries.map(([, count]) => count),
      maximum,
    );
    applyBandLightness(band, meanLightness, "displayed-cell-mean");
    band.dataset.lightnessCellCount = String(entries.length);
    legend.append(createHueBandCaption(), createHueBandKey(), band);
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

function selectHeatmapCell(shard) {
  selectedHeatmapShard = shard;
  for (const [cellShard, cell] of heatmapCells) {
    const selected = cellShard === shard;
    cell.setAttribute("class", `heat-cell${selected ? " is-selected" : ""}`);
    cell.setAttribute("aria-pressed", String(selected));
  }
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
  heatmapCells = new Map();
  if (!entries.some(([shard]) => shard === selectedHeatmapShard)) {
    selectedHeatmapShard = entries[0]?.[0] || null;
  }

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
      class: `heat-cell${shard === selectedHeatmapShard ? " is-selected" : ""}`,
      fill: prefixFill(count, maximum, profile?.shardStats[shard], profile),
      tabindex: 0,
      role: "button",
      "aria-pressed": shard === selectedHeatmapShard,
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
      trackMapCellSelect();
      selectHeatmapCell(shard);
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
    heatmapCells.set(shard, rect);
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
  const plotLeft = 38;
  const plotTop = 34;
  const plotBottom = 118;
  const plotRight = width - 58;
  const height = 164;
  const svg = svgElement("svg", {
    viewBox: `0 0 ${width} ${height}`,
    width,
    height,
    role: "img",
  });
  svg.style.setProperty("--axis-font-size", "9px");

  const hueZones = [
    {label: "Longer", x: 1, y: 0},
    {label: "Narrower", x: 0, y: -1},
    {label: "Shorter", x: -1, y: 0},
    {label: "Wider", x: 0, y: 1},
  ].map((zone) => ({
    ...zone,
    hue: deviationHue({x: zone.x, y: zone.y, r: 1}),
  }));
  for (const zone of hueZones) {
    const label = svgElement("text", {
      x: width * zone.hue / 360,
      y: 16,
      class: "axis-label hue-zone-label",
      "data-hue": zone.hue.toFixed(2),
      "data-deviation-x": zone.x,
      "data-deviation-y": zone.y,
      "text-anchor": zone.hue < 45 ? "start" : "middle",
    });
    label.textContent = zone.label;
    svg.append(label);
  }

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
  const xAxisTitle = svgElement("text", {
    x: (plotLeft + plotRight) / 2,
    y: 157,
    class: "axis-label distribution-axis-title",
  });
  xAxisTitle.textContent = "name length";
  const yAxisTitle = svgElement("text", {
    x: 10,
    y: (plotTop + plotBottom) / 2,
    class: "axis-label distribution-axis-title",
    transform: `rotate(-90 10 ${(plotTop + plotBottom) / 2})`,
  });
  yAxisTitle.textContent = "share";
  const yTopLabel = svgElement("text", {
    x: plotLeft - 7,
    y: plotTop + 3,
    class: "axis-label distribution-y-label",
    "text-anchor": "end",
  });
  const yBottomLabel = svgElement("text", {
    x: plotLeft - 7,
    y: plotBottom + 3,
    class: "axis-label distribution-y-label",
    "text-anchor": "end",
  });
  yBottomLabel.textContent = "0%";
  svg.append(xAxisTitle, yAxisTitle, yTopLabel, yBottomLabel);

  const shardArea = svgElement("path", {class: "distribution-shard-area", "aria-hidden": "true"});
  const shardHalo = svgElement("path", {class: "distribution-halo distribution-shard-halo", "aria-hidden": "true"});
  const shardLine = svgElement("path", {class: "distribution-line distribution-shard-line"});
  const globalHalo = svgElement("path", {class: "distribution-halo distribution-global-halo", "aria-hidden": "true"});
  const globalLine = svgElement("path", {class: "distribution-line distribution-global-line"});
  const shardLabel = svgElement("text", {
    class: "distribution-series-label distribution-shard-label",
    "text-anchor": "start",
  });
  shardLabel.textContent = shard;
  const globalLabel = svgElement("text", {
    class: "distribution-series-label distribution-global-label",
    "text-anchor": "start",
  });
  globalLabel.textContent = "global";
  svg.append(
    shardArea,
    globalHalo,
    shardHalo,
    globalLine,
    shardLine,
    shardLabel,
    globalLabel,
  );
  return {
    svg,
    width,
    plotLeft,
    plotTop,
    plotBottom,
    plotRight,
    shardArea,
    shardHalo,
    shardLine,
    globalHalo,
    globalLine,
    shardLabel,
    globalLabel,
    yTopLabel,
    yBottomLabel,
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

function areaPathFromPoints(points, baseline) {
  const curve = pathFromPoints(points);
  if (!curve) return "";
  const [firstX] = points[0];
  const [lastX] = points.at(-1);
  return [
    `M${firstX.toFixed(2)},${baseline.toFixed(2)}`,
    `L${curve.slice(1)}`,
    `L${lastX.toFixed(2)},${baseline.toFixed(2)}`,
    "Z",
  ].join(" ");
}

function applySeriesLabels(elements, geometry) {
  const labelGap = 14;
  const minimumY = elements.plotTop + 10;
  const maximumY = elements.plotBottom - 4;
  const clampY = (value) => Math.min(maximumY, Math.max(minimumY, value));
  const shardEnd = geometry.shard.at(-1);
  const globalEnd = geometry.global.at(-1);
  let shardY = clampY(shardEnd[1] - 7);
  let globalY = clampY(globalEnd[1] + 10);

  if (Math.abs(globalY - shardY) < labelGap) {
    const midpoint = (shardEnd[1] + globalEnd[1]) / 2;
    if (midpoint > (minimumY + maximumY) / 2) {
      globalY = maximumY;
      shardY = maximumY - labelGap;
    } else {
      shardY = minimumY;
      globalY = minimumY + labelGap;
    }
  }

  elements.shardLabel.setAttribute("x", shardEnd[0] + 8);
  elements.shardLabel.setAttribute("y", shardY);
  elements.globalLabel.setAttribute("x", globalEnd[0] + 8);
  elements.globalLabel.setAttribute("y", globalY);
}

function applyLengthProfileGeometry(elements, geometry) {
  elements.shardArea.setAttribute(
    "d",
    areaPathFromPoints(geometry.shard, elements.plotBottom),
  );
  for (const [name, line, halo] of [
    ["shard", elements.shardLine, elements.shardHalo],
    ["global", elements.globalLine, elements.globalHalo],
  ]) {
    const points = geometry[name];
    const path = pathFromPoints(points);
    line.setAttribute("d", path);
    halo.setAttribute("d", path);
  }
  applySeriesLabels(elements, geometry);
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

function renderIntegratedLegend(
  shard,
  shardNames,
  profile,
  width,
  count,
  maximumCount,
  updateBandLightness = true,
) {
  const stats = profile.shardStats[shard];
  const band = byId("hue-profile-band");
  if (!stats || !band) return;
  selectedLegendState = {
    shard,
    names: shardNames,
    count,
    maximum: maximumCount,
    updateBandLightness,
  };

  const countShade = shade(count, maximumCount);
  band.dataset.shard = shard;
  band.dataset.count = String(count);
  band.dataset.countShade = countShade.toFixed(4);
  byId("hue-band-key-shard").textContent = shard;
  byId("hue-band-key-tendency").textContent = `${shard} tendency`;
  if (updateBandLightness) {
    const lightness = legendBandLightness(count, maximumCount);
    applyBandLightness(band, lightness, "selected-count");
  }

  const marker = byId("hue-position-marker");
  const rawDeviation = lengthDeviation(stats, profile);
  const meaningfulDeviation = meaningfulLengthDeviation(stats, profile);
  const hue = rawDeviation ? deviationHue(rawDeviation) : BASE_HUE;
  const markerX = hue / 360 * 100;
  band.style.setProperty("--marker-x", `${markerX.toFixed(2)}%`);
  marker.hidden = false;
  marker.className = `hue-position-marker${meaningfulDeviation ? "" : " is-noise-floor"}`;
  marker.style.setProperty("--marker-x", `${markerX.toFixed(2)}%`);
  marker.dataset.shard = shard;
  marker.dataset.hue = hue.toFixed(2);
  marker.dataset.noiseFloor = String(!meaningfulDeviation);
  marker.setAttribute(
    "aria-label",
    `Details for prefix ${shard} length-distribution tendency; ${meaningfulDeviation ? "meaningful length deviation" : "no length-deviation claim"}`,
  );

  const popup = byId("hue-marker-popup");
  const popupWidth = Math.min(280, Math.max(0, band.clientWidth - 16));
  const markerPosition = band.clientWidth * markerX / 100;
  const edgeInset = popupWidth / 2 + 8;
  popup.className = markerPosition < edgeInset
    ? "hue-marker-popup hue-popup-start"
    : markerPosition > band.clientWidth - edgeInset
      ? "hue-marker-popup hue-popup-end"
      : "hue-marker-popup";
  byId("hue-popup-prefix").textContent = `“${shard}”`;
  byId("hue-popup-count").textContent = `${formatNumber(count)} names`;
  byId("hue-popup-average").textContent = `${stats[1].toFixed(1)} ± ${stats[2].toFixed(1)} characters`;
  const description = lengthProfileDescription(stats, profile);
  byId("hue-popup-deviation").textContent = description?.split("; ").slice(1).join("; ")
    || "unavailable";
  byId("hue-popup-global").textContent = `${profile.mean.toFixed(1)} ± ${profile.sd.toFixed(1)} characters`;

  if (width < 1) return;
  const chart = byId("legend-length-chart");
  if (!legendChartState?.elements || legendChartState.elements.width !== width) {
    const elements = legendChartElements(shard, width);
    chart.replaceChildren(elements.svg);
    legendChartState = {shard, names: shardNames, elements};
  }

  const {elements} = legendChartState;
  elements.shardLabel.textContent = shard;
  const shardBuckets = bucketNameLengths(shardNames).slice(0, 20);
  const shardExactTotal = shardBuckets.reduce((sum, value) => sum + value, 0);
  const globalBuckets = normaliseBuckets(
    bucketLengths(profile.lengthCounts).slice(0, 20),
    shardExactTotal,
  );
  const maximum = lengthScaleMaximum(shardBuckets, globalBuckets);
  const maximumShare = shardExactTotal ? maximum / shardExactTotal : 0;
  elements.yTopLabel.textContent = formatShare(maximumShare);
  elements.svg.setAttribute(
    "aria-label",
    `Exact name lengths 1 through 20. Selected shard ${shard} is the solid lime curve with a dark filled area; global is the dashed reference curve. The band marks longer, narrower, shorter, and wider distribution tendencies.`,
  );
  elements.svg.dataset.scaleMaximum = String(maximum);
  elements.svg.dataset.shareMaximum = maximumShare.toFixed(4);
  elements.svg.dataset.lengthRange = "1-20";
  elements.svg.dataset.shard = shard;
  updateLengthProfileGeometry(
    elements,
    lengthProfileGeometry(elements, shardBuckets, globalBuckets, maximum),
  );
  legendChartState = {shard, names: shardNames, elements};
}

async function indicateShard(shard, count, maximum, updateBandLightness = true) {
  if (!lengthProfile || !byId("hue-profile-band")) return;
  const stats = lengthProfile.shardStats[shard];
  if (!stats) return;
  const requestId = ++legendShardRequestId;
  byId("hue-profile-band").setAttribute("aria-busy", "true");
  try {
    const shardNames = await fetchShardNames(shard);
    if (requestId !== legendShardRequestId) return;
    renderIntegratedLegend(
      shard,
      shardNames,
      lengthProfile,
      legendChartWidth,
      count,
      maximum,
      updateBandLightness,
    );
    byId("hue-profile-band").setAttribute("aria-busy", "false");
  } catch (error) {
    if (requestId !== legendShardRequestId) return;
    byId("hue-profile-band").setAttribute("aria-busy", "false");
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
      const initialEntry = visibleEntries.find(([shard]) => (
        shard === "go" && lengthProfile.shardStats[shard]
      )) || visibleEntries
        .filter(([shard]) => !/^_[0-9a-f]{2}$/.test(shard) && lengthProfile.shardStats[shard])
        .sort(([leftShard, leftCount], [rightShard, rightCount]) => (
          rightCount - leftCount || leftShard.localeCompare(rightShard)
        ))[0];
      const [initialShard, initialCount] = initialEntry || [];
      const maximum = Math.max(0, ...visibleEntries.map(([, count]) => count));
      if (initialShard) indicateShard(initialShard, initialCount, maximum, false);
    }
    observeChartWidth(byId("length-chart"), (width) => renderLengthChart(aggregates.length_by_ecosystem, width));
  } catch (error) {
    warning.textContent = `The namespace map could not be loaded. ${error.message}`;
    warning.hidden = false;
  }
}

byId("feedback-link")?.addEventListener("click", () => {
  window.va("event", { name: "feedback_click", data: { surface: "map" } });
});

boot();
