import assert from "node:assert/strict";
import test from "node:test";

import {
  BASE_HUE,
  bucketLengths,
  bucketNameLengths,
  compareHeatmapCharacters,
  deviationHue,
  directionHue,
  isHashBucketShard,
  lengthAxisTicks,
  lengthProfileDescription,
  lengthProfileFromAggregates,
  lengthScaleMaximum,
  neutralFill,
  normaliseBuckets,
  prefixFill,
  shade,
  shardFill,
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

test("catch-all shards keep count brightness without deviation hue", () => {
  assert.equal(isHashBucketShard("_00"), true);
  assert.equal(isHashBucketShard("_ff"), true);
  assert.equal(isHashBucketShard("go"), false);
  assert.equal(
    shardFill("_00", 40, 100, [40, 12, 2], profile),
    neutralFill(40, 100),
  );
  assert.notEqual(
    shardFill("go", 40, 100, [40, 12, 2], profile),
    neutralFill(40, 100),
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

test("shard detail reports stats and compares matching 21+ buckets", () => {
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
    "length-chart", "heatmap-details", "heatmap-annotations", "heatmap-legend",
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
    const heatCell = document.all.find((element) => element.getAttribute("class") === "heat-cell");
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

test("the compressed shard chart uses hover intent and shares cached names with details", async () => {
  const document = new FakeDocument([
    "svg-namespace", "warning", "snapshot", "total", "map-intro", "prefix-panel",
    "heatmap", "length-chart", "heatmap-details", "heatmap-annotations", "heatmap-legend",
    "shard-heading", "shard-count", "shard-names", "shard-error",
  ], 300);
  document.getElementById("warning").hidden = true;
  document.getElementById("shard-error").hidden = true;
  const aggregates = {
    snapshot: "current-fixture",
    unique_executables: 6,
    ecosystem_counts: {go: 3, pypi: 3},
    commands_by_provider_count: {"1": 6, "3+": 0},
    shard_counts: {_00: 40, aa: 1, go: 3, py: 2},
    shard_length_stats: {
      _00: [40, 12, 2],
      aa: [1, 2, 0],
      go: [3, 4.3, 1.7],
      py: [2, 5.5, 0.5],
    },
    length_counts: {"2": 1, "3": 1, "4": 1, "5": 1, "6": 2, "21": 100},
    length_mean: 4.3,
    length_sd: 1.5,
    length_by_ecosystem: {
      go: {"2": 1, "4": 2, "21": 100},
      pypi: {"5": 1, "6": 2},
    },
  };
  const metadata = {snapshot: "current-fixture", unique_executables: 6};
  const shardNames = {
    aa: ["aa"],
    go: ["go", ...Array.from({length: 10}, (_, index) => `${"x".repeat(21)}${index}`)],
    py: ["pydoc", "pydeps"],
  };
  const prefixFetches = new Map();

  globalThis.document = document;
  globalThis.window = {
    addEventListener() {},
    setTimeout,
    clearTimeout,
  };
  globalThis.getComputedStyle = () => ({paddingLeft: "8", paddingRight: "8"});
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
    await import("../playground/probes/map/map.js?compressed-shard-chart");
    await new Promise((resolve) => setImmediate(resolve));
    assert.ok(document.getElementById("compressed-length-panel"));
    assert.equal(
      document.getElementById("compressed-length-chart").children[0].getAttribute("width"),
      "284",
    );
    assert.match(
      document.getElementById("compressed-length-heading").textContent,
      /Prefix “go” · average length 4\.3/,
    );
    assert.equal(prefixFetches.get("go"), 1);
    const compressedSvg = document.getElementById("compressed-length-chart").children[0];
    const compressedExactBar = compressedSvg.children.find((element) => (
      element.getAttribute("class") === "distribution-shard compressed-distribution-bar"
      && element.getAttribute("y") === "41"
    ));
    assert.equal(compressedExactBar.getAttribute("width"), "234");
    assert.equal(
      compressedSvg.children.some((element) => (
        element.getAttribute("class") === "distribution-global compressed-distribution-bar"
        && element.getAttribute("y") === "192"
      )),
      false,
    );
    assert.equal(
      compressedSvg.children.some((element) => (
        element.getAttribute("class") === "distribution-shard compressed-distribution-bar"
        && element.getAttribute("y") === "193"
      )),
      true,
    );

    const cells = new Map(document.all
      .filter((element) => element.getAttribute("class") === "heat-cell")
      .map((element) => [element.getAttribute("aria-label").split(":", 1)[0], element]));
    assert.equal(cells.get("_00").getAttribute("fill"), neutralFill(3, 3));
    assert.equal(cells.get("_00").getAttribute("aria-label"), "_00: 40 names");
    assert.equal(cells.get("go").getAttribute("fill"), neutralFill(3, 3));
    assert.equal(
      document.getElementById("heatmap-annotations").children.some((element) => (
        element.textContent.includes("'_00'")
      )),
      false,
    );
    const ecosystemTailTitle = document.all.find((element) => (
      element.tagName === "title" && element.textContent === "go, 21+: 100 names"
    ));
    const ecosystemExactTitle = document.all.find((element) => (
      element.tagName === "title" && element.textContent === "go, 4: 2 names"
    ));
    assert.equal(
      ecosystemTailTitle.parentNode.getAttribute("fill"),
      "rgba(255, 255, 255, .025)",
    );
    assert.equal(
      ecosystemExactTitle.parentNode.getAttribute("fill"),
      "rgba(112, 225, 206, 1)",
    );
    cells.get("aa").listeners.mouseenter();
    cells.get("go").listeners.focus();
    await new Promise((resolve) => setTimeout(resolve, 150));
    assert.equal(prefixFetches.has("aa"), false);
    assert.match(
      document.getElementById("compressed-length-heading").textContent,
      /Prefix “go” · average length 4\.3/,
    );

    cells.get("aa").listeners.mouseenter();
    cells.get("aa").listeners.mouseleave();
    cells.get("py").listeners.mouseenter();
    await new Promise((resolve) => setTimeout(resolve, 150));
    assert.equal(prefixFetches.has("aa"), false);
    assert.equal(prefixFetches.get("py"), 1);
    assert.match(
      document.getElementById("compressed-length-heading").textContent,
      /Prefix “py” · average length 5\.5/,
    );
    cells.get("py").listeners.mouseleave();
    assert.match(
      document.getElementById("compressed-length-heading").textContent,
      /Prefix “py” · average length 5\.5/,
    );

    cells.get("go").listeners.focus();
    await new Promise((resolve) => setImmediate(resolve));
    cells.get("go").listeners.click();
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(prefixFetches.get("go"), 1);
    const shardLengthChart = document.getElementById("shard-length-chart");
    assert.ok(shardLengthChart);
    const shardLengthSvg = shardLengthChart.children[0];
    const fullExactBar = shardLengthSvg.children.find((element) => (
      element.getAttribute("class") === "distribution-shard"
      && element.getAttribute("y") === "65"
    ));
    assert.equal(fullExactBar.getAttribute("width"), "384");
    assert.equal(
      shardLengthSvg.children.some((element) => (
        element.getAttribute("class") === "distribution-global"
        && element.getAttribute("y") === "348"
      )),
      false,
    );
    assert.equal(
      shardLengthSvg.children.some((element) => (
        element.getAttribute("class") === "distribution-shard"
        && element.getAttribute("y") === "350"
      )),
      true,
    );
  } finally {
    delete globalThis.document;
    delete globalThis.window;
    delete globalThis.getComputedStyle;
    delete globalThis.fetch;
  }
});
