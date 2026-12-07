export const BASE_HUE = 81.153846;
export const BASE_SATURATION = 100;
export const BASE_LIGHTNESS = 69.411765;
export const WARM_HUE = 20;
export const DEVIATION_THRESHOLD = 0.15;
export const MIN_DEVIATION_SAMPLE = 30;

function heatmapCharacterClass(character) {
  if (/^[a-z]$/.test(character)) return 0;
  if (/^[0-9]$/.test(character)) return 1;
  return 2;
}

export function compareHeatmapCharacters(left, right) {
  const classDifference = heatmapCharacterClass(left) - heatmapCharacterClass(right);
  if (classDifference) return classDifference;
  return left < right ? -1 : left > right ? 1 : 0;
}

export function shade(count, maximum) {
  return 0.12 + 0.88 * Math.sqrt(count / Math.max(maximum, 1));
}

export function neutralFill(count, maximum) {
  return `rgba(200, 255, 99, ${shade(count, maximum)})`;
}

function relativeLuminance(rgb) {
  const channels = rgb.map((value) => {
    const channel = value / 255;
    return channel <= 0.04045
      ? channel / 12.92
      : ((channel + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2];
}

function contrastRatio(left, right) {
  const brighter = Math.max(left, right);
  const darker = Math.min(left, right);
  return (brighter + 0.05) / (darker + 0.05);
}

export function legendGroundPalette(count, maximum) {
  const opacity = shade(count, maximum);
  const underlay = [15, 24, 22];
  const lime = [200, 255, 99];
  const ground = lime.map((channel, index) => (
    Math.round(channel * opacity + underlay[index] * (1 - opacity))
  ));
  const groundLuminance = relativeLuminance(ground);
  const blackLuminance = relativeLuminance([0, 0, 0]);
  const whiteLuminance = relativeLuminance([255, 255, 255]);
  const blackContrast = contrastRatio(groundLuminance, blackLuminance);
  const whiteContrast = contrastRatio(groundLuminance, whiteLuminance);
  const darkInk = blackContrast >= whiteContrast;
  const inkRgb = darkInk ? [0, 0, 0] : [255, 255, 255];
  const globalRgb = darkInk ? [0, 39, 102] : [168, 255, 243];
  return {
    fill: `rgb(${ground.join(", ")})`,
    ink: darkInk ? "#000000" : "#ffffff",
    muted: darkInk ? "#000000" : "#ffffff",
    shard: darkInk ? "#000000" : "#ffffff",
    global: darkInk ? "#002766" : "#a8fff3",
    groundLuminance,
    textContrast: Math.max(blackContrast, whiteContrast),
    shardContrast: contrastRatio(groundLuminance, relativeLuminance(inkRgb)),
    globalContrast: contrastRatio(groundLuminance, relativeLuminance(globalRgb)),
    darkInk,
  };
}

function finiteNonnegative(value) {
  return Number.isFinite(value) && value >= 0;
}

function validShardStats(stats) {
  return Array.isArray(stats)
    && stats.length === 3
    && Number.isInteger(stats[0])
    && stats[0] >= 0
    && finiteNonnegative(stats[1])
    && finiteNonnegative(stats[2]);
}

export function lengthProfileFromAggregates(aggregates) {
  if (
    !aggregates
    || typeof aggregates.shard_length_stats !== "object"
    || aggregates.shard_length_stats === null
    || typeof aggregates.length_counts !== "object"
    || aggregates.length_counts === null
    || !Number.isFinite(aggregates.length_mean)
    || !Number.isFinite(aggregates.length_sd)
    || aggregates.length_sd <= 0
  ) return null;

  const shardStats = Object.values(aggregates.shard_length_stats);
  const lengthCounts = Object.entries(aggregates.length_counts);
  if (
    !shardStats.every(validShardStats)
    || !lengthCounts.length
    || !lengthCounts.every(([length, count]) => (
      Number.isInteger(Number(length))
      && Number(length) >= 1
      && Number.isInteger(count)
      && count >= 0
    ))
  ) return null;

  return {
    shardStats: aggregates.shard_length_stats,
    lengthCounts: aggregates.length_counts,
    mean: aggregates.length_mean,
    sd: aggregates.length_sd,
  };
}

export function lengthDeviation(stats, profile) {
  if (!profile || !validShardStats(stats) || stats[2] <= 0) return null;
  const x = (stats[1] - profile.mean) / profile.sd;
  const y = Math.log(stats[2] / profile.sd);
  const r = Math.hypot(x, y);
  if (![x, y, r].every(Number.isFinite)) return null;
  return {x, y, r};
}

export function meaningfulLengthDeviation(stats, profile) {
  const deviation = lengthDeviation(stats, profile);
  return deviation
    && stats[0] >= MIN_DEVIATION_SAMPLE
    && deviation.r >= DEVIATION_THRESHOLD
    ? deviation
    : null;
}

function normaliseHue(hue) {
  return (hue % 360 + 360) % 360;
}

export function directionHue(x, y) {
  const angle = Math.atan2(y, x) * 180 / Math.PI;
  return normaliseHue(WARM_HUE - angle);
}

export function deviationHue(deviation) {
  // The r < 0.15 no-claim gate is intentionally discrete. Inside the classified
  // annulus, rotate the whole direction wheel radially so its angular seam stays
  // continuous and the fixed anchors settle at r = 1.
  const strength = Math.min(
    1,
    Math.max(0, deviation.r - DEVIATION_THRESHOLD) / (1 - DEVIATION_THRESHOLD),
  );
  const angle = Math.atan2(deviation.y, deviation.x) * 180 / Math.PI;
  const radialRotation = (WARM_HUE - BASE_HUE) * strength;
  return normaliseHue(BASE_HUE + radialRotation - angle);
}

export function prefixFill(count, maximum, stats, profile) {
  const neutral = neutralFill(count, maximum);
  const deviation = meaningfulLengthDeviation(stats, profile);
  if (!deviation) return neutral;

  return `hsla(${deviationHue(deviation).toFixed(2)}, ${BASE_SATURATION}%, ${BASE_LIGHTNESS}%, ${shade(count, maximum)})`;
}

export function bucketLengths(lengths) {
  const buckets = Array.from({length: 21}, () => 0);
  for (const [rawLength, count] of Object.entries(lengths)) {
    const length = Number(rawLength);
    if (!Number.isInteger(length) || length < 1 || !finiteNonnegative(count)) continue;
    buckets[Math.min(length, 21) - 1] += count;
  }
  return buckets;
}

export function lengthScaleMaximum(...bucketSets) {
  return Math.max(1, ...bucketSets.flatMap((buckets) => buckets.slice(0, 20)));
}

export function lengthAxisTicks(cellPitch) {
  if (cellPitch >= 14) return Array.from({length: 21}, (_, index) => index + 1);
  return [1, 5, 10, 15, 21];
}

export function lengthProfileTicks() {
  return [1, 5, 10, 15, 20];
}

export function monotoneCubicSegments(points) {
  if (!Array.isArray(points) || points.length < 2) return [];
  const coordinates = points.map(([x, y]) => [Number(x), Number(y)]);
  if (!coordinates.every(([x, y]) => Number.isFinite(x) && Number.isFinite(y))) return [];

  const intervals = coordinates.slice(0, -1).map(([x, y], index) => {
    const width = coordinates[index + 1][0] - x;
    if (width <= 0) return null;
    return {
      slope: (coordinates[index + 1][1] - y) / width,
      width,
    };
  });
  if (intervals.some((interval) => interval === null)) return [];

  const tangents = Array(coordinates.length).fill(0);
  tangents[0] = intervals[0].slope;
  tangents[tangents.length - 1] = intervals.at(-1).slope;
  for (let index = 1; index < coordinates.length - 1; index += 1) {
    const left = intervals[index - 1];
    const right = intervals[index];
    if (left.slope === 0 || right.slope === 0 || Math.sign(left.slope) !== Math.sign(right.slope)) {
      tangents[index] = 0;
      continue;
    }
    const leftWeight = 2 * right.width + left.width;
    const rightWeight = right.width + 2 * left.width;
    tangents[index] = (leftWeight + rightWeight)
      / (leftWeight / left.slope + rightWeight / right.slope);
  }

  intervals.forEach(({slope}, index) => {
    if (slope === 0) {
      tangents[index] = 0;
      tangents[index + 1] = 0;
      return;
    }
    const leftRatio = tangents[index] / slope;
    const rightRatio = tangents[index + 1] / slope;
    const magnitude = Math.hypot(leftRatio, rightRatio);
    if (magnitude <= 3) return;
    const scale = 3 / magnitude;
    tangents[index] = scale * leftRatio * slope;
    tangents[index + 1] = scale * rightRatio * slope;
  });

  return intervals.map(({width}, index) => {
    const start = coordinates[index];
    const end = coordinates[index + 1];
    return {
      start,
      control1: [start[0] + width / 3, start[1] + tangents[index] * width / 3],
      control2: [end[0] - width / 3, end[1] - tangents[index + 1] * width / 3],
      end,
    };
  });
}

function exactNameLengthCounts(names) {
  const counts = {};
  for (const name of names) {
    const length = [...name].length;
    counts[length] = (counts[length] || 0) + 1;
  }
  return counts;
}

export const ECOSYSTEM_LENGTH_TICKS = [1, 5, 10, 15, 20, 25, 30];
export const SMALL_ECOSYSTEM_SAMPLE = 1000;

function validLengthEntries(lengths) {
  if (!lengths || typeof lengths !== "object") return [];
  return Object.entries(lengths)
    .map(([rawLength, count]) => [Number(rawLength), count])
    .filter(([length, count]) => (
      Number.isInteger(length)
      && length >= 1
      && Number.isInteger(count)
      && count >= 0
    ));
}

export function ecosystemLengthRow(ecosystem, lengths) {
  const entries = validLengthEntries(lengths);
  const denominator = entries.reduce((sum, [, count]) => sum + count, 0);
  const countFrom = (minimum) => entries.reduce(
    (sum, [length, count]) => sum + (length >= minimum ? count : 0),
    0,
  );
  const exactCounts = Array.from({length: 30}, (_, index) => (
    entries.reduce(
      (sum, [length, count]) => sum + (length === index + 1 ? count : 0),
      0,
    )
  ));
  const share = (count) => denominator > 0 ? count / denominator : 0;
  const exactTotal = exactCounts.reduce((sum, count) => sum + count, 0);
  return {
    ecosystem,
    denominator,
    exactShares: exactCounts.map(share),
    tail15Share: share(countFrom(15)),
    tail21Share: share(countFrom(21)),
    over30Share: share(Math.max(0, denominator - exactTotal)),
    smallSample: denominator > 0 && denominator < SMALL_ECOSYSTEM_SAMPLE,
  };
}

export function ecosystemLengthRows(lengthByEcosystem) {
  if (!lengthByEcosystem || typeof lengthByEcosystem !== "object") return [];
  return Object.entries(lengthByEcosystem)
    .map(([ecosystem, lengths]) => ecosystemLengthRow(ecosystem, lengths))
    .sort((left, right) => (
      right.tail15Share - left.tail15Share
      || (left.ecosystem < right.ecosystem ? -1 : left.ecosystem > right.ecosystem ? 1 : 0)
    ));
}

export function ecosystemShareMaximum(rows) {
  return Math.max(
    0,
    ...rows
      .filter((row) => row.denominator >= SMALL_ECOSYSTEM_SAMPLE)
      .flatMap((row) => row.exactShares),
  );
}

export function bucketNameLengths(names) {
  return bucketLengths(exactNameLengthCounts(names));
}

export function lengthTableRows(names, globalLengthCounts) {
  const shardCounts = exactNameLengthCounts(names);
  const globalCounts = {};
  for (const [rawLength, count] of Object.entries(globalLengthCounts)) {
    const length = Number(rawLength);
    if (!Number.isInteger(length) || length < 1 || !finiteNonnegative(count)) continue;
    globalCounts[length] = (globalCounts[length] || 0) + count;
  }
  const longShardLengths = Object.keys(shardCounts)
    .map(Number)
    .filter((length) => length > 30)
    .sort((left, right) => left - right);
  const exactLengths = [
    ...Array.from({length: 30}, (_, index) => index + 1),
    ...longShardLengths,
  ];
  const exactSet = new Set(exactLengths);
  const rows = exactLengths.map((length) => ({
    label: String(length),
    length,
    shardCount: shardCounts[length] || 0,
    globalCount: globalCounts[length] || 0,
    remainder: false,
  }));
  rows.push({
    label: "Other lengths",
    length: null,
    shardCount: Object.entries(shardCounts).reduce((sum, [length, count]) => (
      exactSet.has(Number(length)) ? sum : sum + count
    ), 0),
    globalCount: Object.entries(globalCounts).reduce((sum, [length, count]) => (
      exactSet.has(Number(length)) ? sum : sum + count
    ), 0),
    remainder: true,
  });
  return rows;
}

export function formatShare(share) {
  return `${(share * 100).toFixed(1)}%`;
}

export function formatPercentagePointDifference(difference) {
  const rounded = Math.round(difference * 1000) / 10;
  const percentagePoints = Object.is(rounded, -0) ? 0 : rounded;
  const sign = percentagePoints > 0 ? "+" : "";
  return `${sign}${percentagePoints.toFixed(1)} pp`;
}

export function normaliseBuckets(buckets, total) {
  const sourceTotal = buckets.reduce((sum, count) => sum + count, 0);
  if (sourceTotal <= 0) return buckets.map(() => 0);
  return buckets.map((count) => count * total / sourceTotal);
}

export function shardSummary(total, stats) {
  const shown = Math.min(100, total);
  const lengthLabel = validShardStats(stats)
    ? ` · average length ${stats[1].toFixed(1)} ± ${stats[2].toFixed(1)}`
    : "";
  return `${new Intl.NumberFormat("en-US").format(total)} names${lengthLabel} · showing the first ${shown}`;
}

export function lengthProfileDescription(stats, profile) {
  const deviation = lengthDeviation(stats, profile);
  if (!deviation) return null;
  const measurement = `average length ${stats[1].toFixed(1)} ± ${stats[2].toFixed(1)}`;
  if (stats[0] < MIN_DEVIATION_SAMPLE) {
    return `${measurement}; no length-deviation claim`;
  }
  if (deviation.r < DEVIATION_THRESHOLD) {
    return `${measurement}; length profile matches the global shape`;
  }
  const shift = deviation.x > 0 ? "longer" : deviation.x < 0 ? "shorter" : "same average length";
  const spread = deviation.y > 0 ? "wider spread" : deviation.y < 0 ? "narrower spread" : "same spread";
  return `${measurement}; ${shift}, ${spread}`;
}
