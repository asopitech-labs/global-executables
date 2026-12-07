import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import test from "node:test";

import {
  BASE_HUE,
  bucketLengths,
  bucketNameLengths,
  compareHeatmapCharacters,
  deviationHue,
  directionHue,
  ECOSYSTEM_LENGTH_TICKS,
  ecosystemLengthRow,
  ecosystemLengthRows,
  ecosystemShareMaximum,
  legendBandLightness,
  meanLegendBandLightness,
  lengthAxisTicks,
  lengthProfileDescription,
  lengthProfileFromAggregates,
  lengthProfileTicks,
  lengthScaleMaximum,
  lengthTableRows,
  formatPercentagePointDifference,
  formatShare,
  neutralFill,
  normaliseBuckets,
  monotoneCubicSegments,
  prefixFill,
  shade,
  shardSummary,
} from "../playground/probes/map/map-data.mjs";

const profile = {
  shardStats: {},
  lengthCounts: {"2": 1, "21": 1, "22": 2},
  mean: 10,
  sd: 2,
};

test("heatmap axes put letters before digits and keep the symbol order", () => {
  const rows = ["9", "z", "0", "a"].sort(compareHeatmapCharacters);
  const columns = ["_", "9", "z", ".", "0", "a", "-", "+"]
    .sort(compareHeatmapCharacters);

  assert.deepEqual(rows, ["a", "z", "0", "9"]);
  assert.deepEqual(columns, ["a", "z", "0", "9", "+", "-", ".", "_"]);
});

test("length chart thins column labels only when their pitch is narrow", () => {
  assert.deepEqual(lengthAxisTicks(12), [1, 5, 10, 15, 21]);
  assert.deepEqual(lengthAxisTicks(14), Array.from({length: 21}, (_, index) => index + 1));
});

test("shard profile uses sparse fixed labels while the ecosystem chart stays unchanged", () => {
  assert.deepEqual(lengthProfileTicks(), [1, 5, 10, 15, 20]);
  assert.deepEqual(lengthAxisTicks(14), Array.from({length: 21}, (_, index) => index + 1));
});

test("monotone profile interpolation passes through points without overshoot", () => {
  const points = [[0, 8], [1, 4], [2, 6], [3, 6], [4, 1]];
  const segments = monotoneCubicSegments(points);

  assert.equal(segments.length, points.length - 1);
  segments.forEach((segment, index) => {
    assert.deepEqual(segment.start, points[index]);
    assert.deepEqual(segment.end, points[index + 1]);
    const lower = Math.min(segment.start[1], segment.end[1]);
    const upper = Math.max(segment.start[1], segment.end[1]);
    for (let step = 0; step <= 100; step += 1) {
      const t = step / 100;
      const inverse = 1 - t;
      const y = inverse ** 3 * segment.start[1]
        + 3 * inverse ** 2 * t * segment.control1[1]
        + 3 * inverse * t ** 2 * segment.control2[1]
        + t ** 3 * segment.end[1];
      assert.ok(y >= lower - 1e-9 && y <= upper + 1e-9);
    }
  });
});

test("hue band lightness follows the selected count scale", () => {
  const low = legendBandLightness(0, 1000);
  const middle = legendBandLightness(186, 1000);
  const high = legendBandLightness(1000, 1000);

  assert.ok(low > 0);
  assert.ok(low < middle);
  assert.ok(middle < high);
  assert.equal(high, 69.411765);
});

test("default hue band lightness is the mean of displayed cell lightness values", () => {
  const counts = [0, 186, 1000];
  const expected = counts
    .map((count) => legendBandLightness(count, 1000))
    .reduce((sum, lightness) => sum + lightness, 0) / counts.length;

  assert.equal(meanLegendBandLightness(counts, 1000), expected);
});

test("ecosystem length rows normalise exact lengths and account for every tail", () => {
  const row = ecosystemLengthRow("small", {"7": 2, "15": 1, "21": 1, "31": 6});

  assert.equal(row.denominator, 10);
  assert.equal(row.exactShares.length, 30);
  assert.equal(row.exactShares[6], .2);
  assert.equal(row.exactShares[14], .1);
  assert.equal(row.exactShares[20], .1);
  assert.equal(row.exactShares.reduce((sum, share) => sum + share, 0), .4);
  assert.equal(row.tail15Share, .8);
  assert.equal(row.tail21Share, .7);
  assert.equal(row.over30Share, .6);
  assert.equal(row.smallSample, true);
  assert.deepEqual(ECOSYSTEM_LENGTH_TICKS, [1, 5, 10, 15, 20, 25, 30]);
});

test("ecosystem length rows order by 15+ share with a deterministic tie-break", () => {
  const rows = ecosystemLengthRows({
    large: {"7": 800, "15": 100, "21": 100},
    "tie-b": {"7": 1, "15": 1},
    small: {"7": 2, "15": 1, "21": 1, "31": 6},
    "tie-a": {"7": 1, "15": 1},
  });

  assert.deepEqual(rows.map((row) => row.ecosystem), ["small", "tie-a", "tie-b", "large"]);
  assert.equal(ecosystemShareMaximum([rows[0]]), 0);
  assert.equal(ecosystemShareMaximum(rows), .8);
});

test("small-sample peaks cannot set the common ecosystem share maximum", () => {
  const rows = ecosystemLengthRows({
    large: {"7": 800, "15": 100, "21": 100},
    "small-peak": {"7": 9, "31": 1},
  });

  assert.equal(rows.find((row) => row.ecosystem === "small-peak").exactShares[6], .9);
  assert.equal(ecosystemShareMaximum(rows), .8);
});

test("older aggregate fixtures keep the existing map presentation", () => {
  const oldAggregates = {
    shard_counts: {go: 42},
    length_by_ecosystem: {go: {"2": 42}},
  };

  assert.equal(lengthProfileFromAggregates(oldAggregates), null);
  assert.equal(prefixFill(42, 100, undefined, null), neutralFill(42, 100));
  assert.equal(shardSummary(42), "42 names · showing the first 42");
});

test("noise-floor cells retain the exact neutral fill", () => {
  assert.equal(prefixFill(29, 100, [29, 12, 2], profile), neutralFill(29, 100));
  assert.equal(prefixFill(40, 100, [40, 10.298, 2], profile), neutralFill(40, 100));
  assert.equal(
    lengthProfileDescription([29, 12, 2], profile),
    "average length 12.0 ± 2.0; no length-deviation claim",
  );
});

test("direction anchors and the r=1 hue cap are stable", () => {
  assert.equal(directionHue(1, 0), 20);
  assert.equal(directionHue(0, 1), 290);
  assert.equal(directionHue(-1, 0), 200);
  assert.equal(directionHue(0, -1), 110);
  assert.equal(deviationHue({x: 1, y: 0, r: 1}), deviationHue({x: 2, y: 0, r: 2}));
});

test("hue stays continuous across its angular seam and radial boundaries", () => {
  const circularDistance = (left, right) => Math.abs((left - right + 540) % 360 - 180);
  const vector = (degrees, r) => ({
    x: r * Math.cos(degrees * Math.PI / 180),
    y: r * Math.sin(degrees * Math.PI / 180),
    r,
  });
  assert.ok(circularDistance(
    deviationHue(vector(119.22, .5)),
    deviationHue(vector(119.24, .5)),
  ) < .03);
  assert.ok(circularDistance(
    deviationHue(vector(0, .150001)),
    BASE_HUE,
  ) < .001);
  assert.ok(circularDistance(
    deviationHue(vector(32, .999999)),
    deviationHue(vector(32, 1.000001)),
  ) < .001);

  const fill = prefixFill(40, 100, [40, 12, 2], profile);
  assert.ok(fill.endsWith(`, ${shade(40, 100)})`));
});

test("shard detail reports stats and keeps the 21+ bucket out of the scale", () => {
  assert.equal(
    shardSummary(1200, [1200, 12.64, 5.27]),
    "1,200 names · average length 12.6 ± 5.3 · showing the first 100",
  );
  assert.deepEqual(bucketNameLengths(["go", "snowman", "x".repeat(21), "😀"]), [
    1, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1,
  ]);
  const global = bucketLengths(profile.lengthCounts);
  assert.deepEqual(global.slice(20), [3]);
  const normalised = normaliseBuckets(global, 12);
  assert.equal(normalised.reduce((sum, count) => sum + count, 0), 12);
  assert.equal(lengthScaleMaximum([0, 4, ...Array(18).fill(0), 400]), 4);
});

test("exact length table shows 1–30, selected long lengths, and a reconciling remainder", () => {
  const names = [
    "a",
    "bb",
    "x".repeat(21),
    "x".repeat(31),
    "😀".repeat(35),
  ];
  const globalCounts = {
    "1": 5,
    "2": 5,
    "21": 2,
    "31": 3,
    "32": 7,
    "35": 1,
    "40": 4,
  };

  const rows = lengthTableRows(names, globalCounts);

  assert.deepEqual(rows.slice(0, 30).map((row) => row.label),
    Array.from({length: 30}, (_, index) => String(index + 1)));
  assert.deepEqual(rows.slice(30).map((row) => row.label), ["31", "35", "Other lengths"]);
  assert.deepEqual(
    rows.slice(30).map(({shardCount, globalCount, remainder}) => ({shardCount, globalCount, remainder})),
    [
      {shardCount: 1, globalCount: 3, remainder: false},
      {shardCount: 1, globalCount: 1, remainder: false},
      {shardCount: 0, globalCount: 11, remainder: true},
    ],
  );
  assert.equal(rows.reduce((sum, row) => sum + row.shardCount, 0), names.length);
  assert.equal(rows.reduce((sum, row) => sum + row.globalCount, 0), 27);
  assert.equal(formatShare(1 / 5), "20.0%");
  assert.equal(formatPercentagePointDifference(.2 - 3 / 27), "+8.9 pp");
  assert.equal(formatPercentagePointDifference(0), "0.0 pp");
});

class FakeElement {
  constructor(tagName, owner) {
    this.tagName = tagName;
    this.owner = owner;
    this.attributes = new Map();
    this.children = [];
    this.dataset = {};
    this.style = {setProperty() {}};
    this.listeners = {};
    this.hidden = false;
    this.textContent = "";
    this.clientWidth = owner.clientWidth;
    this.parentNode = null;
    owner.all.push(this);
  }

  setAttribute(name, value) {
    this.attributes.set(name, String(value));
  }

  getAttribute(name) {
    return this.attributes.get(name);
  }

  append(...children) {
    for (const child of children) {
      child.parentNode = this;
      this.children.push(child);
    }
  }

  replaceChildren(...children) {
    this.children = [];
    this.append(...children);
  }

  addEventListener(name, listener) {
    this.listeners[name] = listener;
  }

  before(element) {
    if (!this.parentNode) return;
    const index = this.parentNode.children.indexOf(this);
    element.parentNode = this.parentNode;
    this.parentNode.children.splice(index, 0, element);
  }

  after(element) {
    if (!this.parentNode) return;
    const index = this.parentNode.children.indexOf(this);
    element.parentNode = this.parentNode;
    this.parentNode.children.splice(index + 1, 0, element);
  }

  remove() {
    if (!this.parentNode) return;
    this.parentNode.children = this.parentNode.children.filter((child) => child !== this);
    this.parentNode = null;
  }
}

class FakeDocument {
  constructor(ids, clientWidth = 800) {
    this.clientWidth = clientWidth;
    this.all = [];
    this.initial = new Map(ids.map((id) => {
      const element = new FakeElement(id === "svg-namespace" ? "svg" : "div", this);
      element.id = id;
      return [id, element];
    }));
    this.initial.get("svg-namespace").namespaceURI = "http://www.w3.org/2000/svg";
  }

  getElementById(id) {
    return this.initial.get(id) || this.all.find((element) => element.id === id) || null;
  }

  createElement(name) {
    return new FakeElement(name, this);
  }

  createElementNS(namespaceURI, name) {
    const element = new FakeElement(name, this);
    element.namespaceURI = namespaceURI;
    return element;
  }
}

test("the page boot path preserves the old aggregate fixture presentation", async () => {
  const document = new FakeDocument([
    "svg-namespace", "warning", "snapshot", "total", "map-intro", "heatmap",
    "length-chart", "heatmap-details", "heatmap-legend",
    "shard-heading", "shard-count", "shard-names", "shard-error",
  ]);
  document.getElementById("warning").hidden = true;
  document.getElementById("shard-error").hidden = true;
  const oldAggregates = {
    snapshot: "old-fixture",
    unique_executables: 42,
    ecosystem_counts: {go: 42, pypi: 0},
    commands_by_provider_count: {"1": 42, "3+": 0},
    shard_counts: {go: 42},
    length_by_ecosystem: {go: {"2": 42}},
  };
  const metadata = {snapshot: "old-fixture", unique_executables: 42};
  const shardNames = Array.from({length: 42}, (_, index) => `go-${index}`);

  globalThis.document = document;
  globalThis.window = {addEventListener() {}};
  globalThis.getComputedStyle = () => ({paddingLeft: "8", paddingRight: "8"});
  globalThis.fetch = async (url) => ({
    ok: true,
    json: async () => JSON.parse(JSON.stringify(
      url.endsWith("aggregates.json") ? oldAggregates
        : url.endsWith("metadata.json") ? metadata
          : shardNames,
    )),
  });

  try {
    await import("../playground/probes/map/map.js?old-aggregate-fixture");
    await new Promise((resolve) => setImmediate(resolve));
    const heatCell = document.all.find((element) => element.getAttribute("class")?.startsWith("heat-cell"));
    assert.equal(heatCell.getAttribute("fill"), neutralFill(42, 42));
    assert.equal(document.getElementById("warning").hidden, true);
    assert.equal(
      document.all.some((element) => element.textContent.includes("Length profile")),
      false,
    );

    heatCell.listeners.click();
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(
      document.getElementById("shard-count").textContent,
      "42 names · showing the first 42",
    );
    assert.equal(document.getElementById("shard-length-chart"), null);
    assert.equal(document.getElementById("compressed-length-panel"), null);
    assert.equal(document.getElementById("shard-error").hidden, true);
  } finally {
    delete globalThis.document;
    delete globalThis.window;
    delete globalThis.getComputedStyle;
    delete globalThis.fetch;
  }
});

test("the shard line chart and exact table share cached names without mobile overflow", async () => {
  const document = new FakeDocument([
    "svg-namespace", "warning", "snapshot", "total", "map-intro", "prefix-panel",
    "heatmap", "length-chart", "heatmap-details", "heatmap-legend",
    "shard-heading", "shard-count", "shard-names", "shard-error",
  ], 300);
  document.getElementById("warning").hidden = true;
  document.getElementById("shard-error").hidden = true;
  const aggregates = {
    snapshot: "current-fixture",
    unique_executables: 6,
    ecosystem_counts: {go: 3, pypi: 3},
    commands_by_provider_count: {"1": 6, "3+": 0},
    shard_counts: {_00: 40, aa: 1, go: 40, py: 2},
    shard_length_stats: {
      _00: [40, 12, 2],
      aa: [1, 2, 0],
      go: [40, 6, 1.7],
      py: [2, 5.5, 0.5],
    },
    length_counts: {
      "2": 1, "3": 1, "4": 1, "5": 1, "6": 2, "21": 100,
      "31": 3, "32": 7, "35": 1, "40": 4,
    },
    length_mean: 4.3,
    length_sd: 1.5,
    length_by_ecosystem: {
      go: {"2": 1, "4": 2, "21": 100},
      pypi: {"5": 800, "6": 200},
    },
  };
  const metadata = {snapshot: "current-fixture", unique_executables: 6};
  const shardNames = {
    aa: ["aa"],
    go: ["go", ...Array.from({length: 8}, (_, index) => `${"x".repeat(21)}${index}`), "x".repeat(31), "😀".repeat(35)],
    py: ["pydoc", "pydeps"],
  };
  const prefixFetches = new Map();

  globalThis.document = document;
  globalThis.window = {
    addEventListener() {},
    setTimeout,
    clearTimeout,
  };
  globalThis.getComputedStyle = () => ({paddingLeft: "", paddingRight: ""});
  globalThis.fetch = async (url) => {
    let value;
    if (url.endsWith("aggregates.json")) value = aggregates;
    else if (url.endsWith("metadata.json")) value = metadata;
    else {
      const shard = decodeURIComponent(url.match(/prefix\/([^/]+)\.json$/)[1]);
      prefixFetches.set(shard, (prefixFetches.get(shard) || 0) + 1);
      value = shardNames[shard];
    }
    return {ok: true, json: async () => JSON.parse(JSON.stringify(value))};
  };

  try {
    await import("../playground/probes/map/map.js?dynamic-integrated-legend");
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(document.getElementById("compressed-length-panel"), null);
    assert.ok(document.getElementById("hue-profile-band"));
    assert.equal(
      document.getElementById("legend-length-chart").children[0].getAttribute("width"),
      "300",
    );
    assert.equal(prefixFetches.get("go"), 1);
    const hueBand = document.getElementById("hue-profile-band");
    const hueBandCaption = document.getElementById("hue-band-caption");
    assert.equal(
      hueBandCaption.textContent,
      "Exact name lengths 1–20.",
    );
    assert.equal(hueBandCaption.className, "chart-caption");
    assert.equal(hueBandCaption.parentNode, hueBand.parentNode);
    assert.notEqual(hueBandCaption.parentNode, hueBand);
    assert.equal(hueBand.getAttribute("aria-describedby"), "hue-band-caption");
    const hueBandKey = document.getElementById("hue-band-key");
    assert.deepEqual(
      hueBandKey.children.map((item) => item.children[1].textContent),
      [
        "go",
        "global",
        "lightness · count",
        "go tendency",
      ],
    );
    assert.equal(hueBand.dataset.shard, "go");
    assert.equal(hueBand.dataset.count, "40");
    assert.equal(hueBand.dataset.lightnessSource, "displayed-cell-mean");
    assert.equal(hueBand.dataset.tickTone, "light");
    assert.equal(hueBand.className, "hue-profile-band band-ticks-light");
    assert.equal(hueBand.dataset.lightnessCellCount, "3");
    assert.equal(hueBand.dataset.bandLightness, "36.46");
    const marker = document.getElementById("hue-position-marker");
    assert.equal(marker.hidden, false);
    assert.equal(marker.dataset.shard, "go");
    assert.equal(marker.dataset.noiseFloor, "false");
    assert.equal(marker.className, "hue-position-marker");
    assert.match(marker.getAttribute("aria-label"), /^Details for prefix go length-distribution tendency; meaningful length deviation$/);
    assert.equal(document.getElementById("hue-marker-popup").hidden, true);
    const integratedSvg = document.getElementById("legend-length-chart").children[0];
    assert.equal(integratedSvg.getAttribute("aria-label"),
      "Exact name lengths 1 through 20. Selected shard go is the solid lime curve with a dark filled area; global is the dashed reference curve. The band marks longer, narrower, shorter, and wider distribution tendencies.");
    const zoneLabels = integratedSvg.children
      .filter((element) => element.getAttribute("class") === "axis-label hue-zone-label");
    assert.deepEqual(zoneLabels.map((element) => element.textContent), [
      "Longer", "Narrower", "Shorter", "Wider",
    ]);
    assert.deepEqual(zoneLabels.map((element) => element.getAttribute("data-hue")), [
      "20.00", "110.00", "200.00", "290.00",
    ]);
    assert.deepEqual(zoneLabels.map((element) => [
      element.getAttribute("data-deviation-x"),
      element.getAttribute("data-deviation-y"),
    ]), [
      ["1", "0"], ["0", "-1"], ["-1", "0"], ["0", "1"],
    ]);
    assert.deepEqual(zoneLabels.map((element) => element.getAttribute("x")), [
      "16.666666666666668", "91.66666666666667", "166.66666666666666", "241.66666666666666",
    ]);
    assert.ok(zoneLabels.every((element) => Number(element.getAttribute("y")) < 34));
    assert.deepEqual(
      integratedSvg.children
        .filter((element) => element.getAttribute("class") === "axis-label distribution-x-label")
        .map((element) => element.textContent),
      ["1", "5", "10", "15", "20"],
    );
    assert.deepEqual(
      integratedSvg.children
        .filter((element) => element.getAttribute("class") === "axis-label distribution-axis-title")
        .map((element) => element.textContent),
      ["name length", "share"],
    );
    assert.deepEqual(
      integratedSvg.children
        .filter((element) => element.getAttribute("class") === "axis-label distribution-y-label")
        .map((element) => element.textContent),
      ["100.0%", "0%"],
    );
    assert.equal(
      integratedSvg.children.some((element) => (
        element.getAttribute("class") === "distribution-line distribution-shard-line"
      )),
      true,
    );
    assert.equal(
      integratedSvg.children.some((element) => (
        element.getAttribute("class") === "distribution-line distribution-global-line"
      )),
      true,
    );
    const shardArea = integratedSvg.children.find((element) => (
      element.getAttribute("class") === "distribution-shard-area"
    ));
    const initialShardAreaPath = shardArea.getAttribute("d");
    assert.ok(shardArea.getAttribute("d").includes("C"));
    assert.ok(shardArea.getAttribute("d").startsWith("M38.00,118.00 L38.00,"));
    assert.ok(shardArea.getAttribute("d").endsWith("L242.00,118.00 Z"));
    assert.ok(shardArea.getAttribute("d").endsWith("Z"));
    const seriesLabels = integratedSvg.children
      .filter((element) => element.getAttribute("class")?.includes("distribution-series-label"));
    assert.deepEqual(seriesLabels.map((element) => element.textContent), ["go", "global"]);
    assert.deepEqual(
      seriesLabels.map((element) => element.getAttribute("text-anchor")),
      ["start", "start"],
    );
    assert.ok(seriesLabels.every((element) => Number(element.getAttribute("x")) > 242));
    assert.ok(Math.abs(
      Number(seriesLabels[0].getAttribute("y")) - Number(seriesLabels[1].getAttribute("y")),
    ) >= 14);
    assert.ok(
      integratedSvg.children.indexOf(shardArea)
      < integratedSvg.children.findIndex((element) => (
        element.getAttribute("class") === "distribution-line distribution-global-line"
      )),
    );
    const shardCasing = integratedSvg.children.find((element) => (
      element.getAttribute("class") === "distribution-halo distribution-shard-halo"
    ));
    const globalCasing = integratedSvg.children.find((element) => (
      element.getAttribute("class") === "distribution-halo distribution-global-halo"
    ));
    const shardCore = integratedSvg.children.find((element) => (
      element.getAttribute("class") === "distribution-line distribution-shard-line"
    ));
    const globalCore = integratedSvg.children.find((element) => (
      element.getAttribute("class") === "distribution-line distribution-global-line"
    ));
    assert.ok(integratedSvg.children.indexOf(shardCasing) < integratedSvg.children.indexOf(globalCore));
    assert.ok(integratedSvg.children.indexOf(globalCasing) < integratedSvg.children.indexOf(globalCore));
    assert.ok(integratedSvg.children.indexOf(globalCore) < integratedSvg.children.indexOf(shardCore));
    assert.equal(integratedSvg.dataset.scaleMaximum, "1");
    assert.equal(integratedSvg.dataset.lengthRange, "1-20");
    assert.equal(integratedSvg.children.some((element) => (
      element.getAttribute("class")?.includes("tail")
    )), false);
    assert.equal(integratedSvg.children.some((element) => element.textContent === "21+"), false);
    assert.ok(integratedSvg.children
      .find((element) => element.getAttribute("class") === "distribution-line distribution-shard-line")
      .getAttribute("d").includes("C"));

    const cells = new Map(document.all
      .filter((element) => element.getAttribute("class")?.startsWith("heat-cell"))
      .map((element) => [element.getAttribute("aria-label").split(":", 1)[0], element]));
    assert.equal(cells.has("_00"), false);
    assert.notEqual(cells.get("go").getAttribute("fill"), neutralFill(40, 40));
    assert.equal(cells.get("go").getAttribute("class"), "heat-cell is-selected");
    assert.equal(cells.get("go").getAttribute("aria-pressed"), "true");
    assert.equal(cells.get("py").getAttribute("class"), "heat-cell");
    assert.equal(cells.get("py").getAttribute("aria-pressed"), "false");
    const ecosystemSvg = document.getElementById("length-chart").children[0];
    assert.match(ecosystemSvg.getAttribute("aria-label"), /Curves share one percentage scale/);
    assert.equal(
      ecosystemSvg.children.some((element) => element.tagName === "rect"),
      false,
    );
    const ecosystemCurves = ecosystemSvg.children.filter((element) => (
      element.tagName === "path"
      && element.getAttribute("class").includes("ecosystem-curve")
    ));
    assert.equal(ecosystemCurves.length, 2);
    assert.match(ecosystemCurves[0].children[0].textContent, /^go: n=103, 15\+ 97\.1%, 21\+ 97\.1%, 31\+ 0\.0%$/);
    const ecosystemLabels = ecosystemSvg.children.map((element) => element.textContent);
    assert.ok(ecosystemLabels.includes("n=103 · small sample"));
    assert.ok(ecosystemLabels.includes("15+ 97.1% · 21+ 97.1%"));
    assert.ok(ecosystemLabels.includes("31+ 0.0%"));
    assert.ok(ecosystemLabels.includes("share · common 0–80.0%"));
    assert.ok(ecosystemLabels.includes("small samples don't set scale · ↑ clipped"));
    const clippedPeaks = ecosystemSvg.children.filter((element) => (
      element.getAttribute("class") === "ecosystem-clip-marker"
    ));
    assert.equal(clippedPeaks.length, 1);
    assert.equal(clippedPeaks[0].getAttribute("data-length"), "21");
    assert.equal(clippedPeaks[0].getAttribute("data-share"), "97.1%");
    assert.match(clippedPeaks[0].children[0].textContent, /clipped at the common 80\.0% maximum/);
    assert.ok(ecosystemLabels.includes("exact name length (characters)"));
    cells.get("aa").listeners.mouseenter();
    cells.get("go").listeners.focus();
    await new Promise((resolve) => setTimeout(resolve, 150));
    assert.equal(prefixFetches.has("aa"), false);
    assert.equal(hueBand.dataset.shard, "go");
    assert.equal(hueBand.dataset.lightnessSource, "selected-count");
    assert.equal(hueBand.dataset.bandLightness, "69.41");
    assert.equal(hueBand.dataset.tickTone, "dark");
    assert.equal(hueBand.className, "hue-profile-band band-ticks-dark");

    cells.get("aa").listeners.mouseenter();
    cells.get("aa").listeners.mouseleave();
    cells.get("py").listeners.mouseenter();
    await new Promise((resolve) => setTimeout(resolve, 150));
    assert.equal(prefixFetches.has("aa"), false);
    assert.equal(prefixFetches.get("py"), 1);
    assert.equal(hueBand.dataset.shard, "py");
    assert.equal(document.getElementById("hue-band-key-shard").textContent, "py");
    assert.equal(document.getElementById("hue-band-key-tendency").textContent, "py tendency");
    assert.notEqual(shardArea.getAttribute("d"), initialShardAreaPath);
    assert.deepEqual(
      integratedSvg.children
        .filter((element) => element.getAttribute("class")?.includes("distribution-series-label"))
        .map((element) => element.textContent),
      ["py", "global"],
    );
    assert.ok(Number(hueBand.dataset.bandLightness) < 69.41);
    assert.equal(marker.hidden, false);
    assert.equal(marker.dataset.shard, "py");
    assert.equal(marker.dataset.noiseFloor, "true");
    assert.ok(marker.className.includes("is-noise-floor"));
    assert.match(marker.getAttribute("aria-label"), /no length-deviation claim$/);
    assert.equal(cells.get("go").getAttribute("class"), "heat-cell is-selected");
    assert.equal(cells.get("py").getAttribute("aria-pressed"), "false");
    cells.get("py").listeners.mouseleave();

    marker.listeners.pointerdown({buttons: 1});
    assert.equal(document.getElementById("hue-marker-popup").hidden, false);
    assert.equal(marker.getAttribute("aria-expanded"), "true");
    assert.equal(document.getElementById("hue-popup-prefix").textContent, "“py”");
    assert.equal(document.getElementById("hue-popup-count").textContent, "2 names");
    assert.equal(document.getElementById("hue-popup-average").textContent, "5.5 ± 0.5 characters");
    assert.equal(document.getElementById("hue-popup-deviation").textContent, "no length-deviation claim");
    assert.equal(document.getElementById("hue-popup-global").textContent, "4.3 ± 1.5 characters");
    let markerKeyboardDefaultPrevented = false;
    marker.listeners.keydown({
      key: " ",
      preventDefault() { markerKeyboardDefaultPrevented = true; },
    });
    assert.equal(markerKeyboardDefaultPrevented, true);

    cells.get("py").listeners.click();
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(cells.get("py").getAttribute("class"), "heat-cell is-selected");
    assert.equal(cells.get("py").getAttribute("aria-pressed"), "true");
    assert.equal(cells.get("go").getAttribute("class"), "heat-cell");
    assert.equal(cells.get("go").getAttribute("aria-pressed"), "false");

    cells.get("go").listeners.focus();
    await new Promise((resolve) => setImmediate(resolve));
    cells.get("go").listeners.click();
    await new Promise((resolve) => setImmediate(resolve));
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(prefixFetches.get("go"), 1);
    let keyboardDefaultPrevented = false;
    cells.get("go").listeners.keydown({
      key: " ",
      preventDefault() { keyboardDefaultPrevented = true; },
    });
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(keyboardDefaultPrevented, true);
    assert.equal(hueBand.dataset.shard, "go");
    assert.equal(prefixFetches.get("go"), 1);
    assert.equal(document.getElementById("shard-length-chart"), null);
    const table = document.all.filter((element) => element.id === "shard-length-table").at(-1);
    assert.ok(table);
    const body = table.children.find((element) => element.tagName === "tbody");
    assert.equal(body.children.length, 33);
    assert.deepEqual(
      body.children.slice(30).map((row) => row.children[0].textContent),
      ["31", "35", "Other lengths"],
    );
    assert.ok(body.children.at(-1).className.includes("length-table-remainder"));
    assert.equal(document.getElementById("shard-length-table-wrap").clientWidth, 300);

    const script = readFileSync(new URL("../playground/probes/map/map.js", import.meta.url), "utf8");
    const styles = readFileSync(new URL("../playground/probes/map/map.css", import.meta.url), "utf8");
    assert.equal(script.includes("Math.max(460"), false);
    assert.equal(script.includes("(prefers-reduced-motion: reduce)"), true);
    assert.equal(script.includes("requestAnimationFrame"), true);
    assert.equal(script.includes("hue · length deviation"), false);
    assert.equal(script.includes("marker · selected hue"), false);
    assert.equal(script.includes("COUNT LIGHTNESS"), false);
    assert.equal(styles.includes("min-width: 460px"), false);
    assert.equal(styles.includes("max-width: calc(100% - 16px)"), true);
    assert.equal(styles.includes("--band-saturation: 38%"), true);
    assert.equal(styles.includes("hsl(0 var(--band-saturation) var(--band-lightness))"), true);
    assert.equal(styles.includes(".hue-position-marker::before, .hue-position-marker::after"), true);
    assert.equal(styles.includes("top: 0; bottom: 0; width: 24px"), true);
    assert.equal(styles.includes(".hue-position-marker.is-noise-floor::before"), true);
    assert.equal(styles.includes(".distribution-shard-area { fill: rgba(6, 26, 16, .12)"), true);
    assert.equal(styles.includes(".distribution-shard-halo { stroke: rgba(4, 14, 9, .8); stroke-width: 7px; }"), true);
    assert.equal(styles.includes(".distribution-shard-line { stroke: #c8ff63; stroke-width: 2.5px; }"), true);
    assert.equal(styles.includes(".distribution-global-halo { stroke: rgba(4, 14, 9, .8); stroke-width: 6px; stroke-dasharray: 7 5; stroke-dashoffset: 0; }"), true);
    assert.equal(styles.includes(".distribution-global-line { stroke: #f0f8ee; stroke-width: 2px; stroke-dasharray: 7 5; stroke-dashoffset: 0; }"), true);
    assert.equal(styles.includes(".distribution-series-label"), true);
    assert.equal(styles.includes("font: 700 11px/1 ui-monospace"), true);
    assert.equal(styles.includes(".distribution-shard-label { fill: var(--lime); }"), true);
    assert.equal(styles.includes(".distribution-global-label { fill: rgba(240, 248, 238, .72); }"), true);
    assert.equal(styles.includes(".distribution-series-label { stroke: rgba(4, 14, 9, .9); stroke-width: 3px; paint-order: stroke;"), true);
    assert.equal(styles.includes("repeating-linear-gradient(to bottom"), false);
    assert.equal(styles.includes("top center / 14px 3px no-repeat"), true);
    assert.equal(styles.includes("bottom center / 14px 3px no-repeat"), true);
    assert.equal(styles.includes(".hue-position-marker::after { width: 7px; background: rgba(4, 14, 9, .86); }"), true);
    assert.equal(styles.includes(".hue-position-marker::before { z-index: 1; width: 2px; background: #fff; }"), true);
    assert.equal(styles.includes(".hue-position-marker.is-noise-floor { opacity: .62; }"), true);
    assert.equal(styles.includes(".hue-position-marker.is-noise-floor::after { width: 5px; }"), true);
    assert.equal(styles.includes(".hue-position-marker.is-noise-floor::before { width: 1px; }"), true);
    assert.equal(styles.includes(".hue-profile-band.band-ticks-dark .axis-label { fill: #041009; stroke: rgba(240, 248, 238, .92); }"), true);
    assert.equal(styles.includes("border-radius: 50%"), false);
    assert.equal(styles.includes(".heatmap-legend { width: 100%; min-width: 0; }"), true);
    assert.equal(styles.includes(".heatmap-annotations"), false);
    assert.equal(styles.includes("filter: drop-shadow(0 0 3px var(--lime))"), true);
    const page = readFileSync(new URL("../playground/probes/map/index.html", import.meta.url), "utf8");
    assert.equal(page.includes("heatmap-annotations"), false);
    assert.equal(page.includes("Most names start with"), false);
  } finally {
    delete globalThis.document;
    delete globalThis.window;
    delete globalThis.getComputedStyle;
    delete globalThis.fetch;
  }
});
