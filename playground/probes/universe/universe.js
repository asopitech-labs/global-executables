const byId = (id) => document.getElementById(id);
const canvas = byId("sky");
const ctx = canvas.getContext("2d");
const time = byId("time");
const halfLife = byId("half-life");
const galaxyMenu = byId("galaxy");
const packageMenu = byId("package");
const search = byId("package-search");
const play = byId("play");
const details = byId("details");
const day = 86400000;
const turn = 2 * Math.PI;
const asDay = (value) => Date.parse(value) / day;
const palette = [195, 222, 253, 31, 275];
const registryPages = {
  vcpkg: "https://vcpkg.io/en/package/",
  conan: "https://conan.io/center/recipes/",
  xmake: "https://xrepo.xmake.io/#/packages/",
  nuget: "https://www.nuget.org/packages/",
  pub: "https://pub.dev/packages/",
  hex: "https://hex.pm/packages/",
  go: "https://pkg.go.dev/",
  hackage: "https://hackage.haskell.org/package/",
  npm: "https://www.npmjs.com/package/",
  julia: "https://juliahub.com/ui/Packages/General/",
  cpan: "https://metacpan.org/dist/",
  packagist: "https://packagist.org/packages/",
  pypi: "https://pypi.org/project/",
  rubygems: "https://rubygems.org/gems/",
  crates: "https://crates.io/crates/",
  scoop: "https://scoop.sh/#/apps?q=",
  winget: "https://winget.run/pkg/",
};
let data, nodes = [], edges = [], centers = [], birthsByDate = [], selected = null;
let width, height, overview = true, playbackStart = null, playbackDate, framePending = false;
let detailTrigger = null, playbackFirst = 0;

function resize() {
  const rect = canvas.getBoundingClientRect();
  width = rect.width;
  height = rect.height;
  const scale = Math.min(devicePixelRatio || 1, 2);
  canvas.width = width * scale;
  canvas.height = height * scale;
  ctx.setTransform(scale, 0, 0, scale, 0, 0);
  layout();
}

function galaxyPosition(index, total) {
  const innerCount = Math.max(1, Math.round(total / 3));
  const inner = index < innerCount;
  const angle = inner ? index * turn / innerCount - .45 : (index - innerCount) * turn / (total - innerCount) - 1.4;
  return {
    x: width * (.5 + Math.cos(angle) * (inner ? .21 : .38)),
    y: height * (.48 + Math.sin(angle) * (inner ? .20 : .34)),
  };
}

function spiral(i, count, tilt) {
  const radius = (.09 + .91 * ((i + .5) / count) ** .78);
  const scatter = ((i * .618034) % 1 - .5) * (.65 + .3 * radius);
  const angle = (i % 3) * turn / 3 + 4.5 * radius + scatter;
  const depth = Math.sin(angle);
  const x = Math.cos(angle) * radius * 1.18;
  const y = depth * radius * .65 + scatter * .20;
  return {x: x * Math.cos(tilt) - y * Math.sin(tilt),
    y: x * Math.sin(tilt) + y * Math.cos(tilt), depth};
}

function layout() {
  const previous = selected;
  nodes = [];
  edges = [];
  centers = [];
  overview = galaxyMenu.value === "all";
  const galaxies = overview ? data.galaxies : [data.galaxies[Number(galaxyMenu.value)]];
  galaxies.forEach((galaxy, g) => {
    const offset = nodes.length;
    const center = overview ? galaxyPosition(g, galaxies.length) : {x: width / 2, y: height / 2};
    const points = galaxy.stars.map((_, i) => spiral(i, galaxy.stars.length, g * .39 - .32));
    const extentX = Math.max(...points.map(({x}) => x)) - Math.min(...points.map(({x}) => x));
    const extentY = Math.max(...points.map(({y}) => y)) - Math.min(...points.map(({y}) => y));
    const midX = Math.min(...points.map(({x}) => x)) + extentX / 2;
    const midY = Math.min(...points.map(({y}) => y)) + extentY / 2;
    const size = overview ? Math.min(width * .095, height * .115) :
      Math.min(width * .90 / Math.max(extentX, 1), height * .83 / Math.max(extentY, 1));
    const hue = palette[g % palette.length];
    centers.push({...center, hue, name: galaxy.name, size});
    galaxy.stars.forEach(([name, registry, first, latest, version, cluster], i) => {
      const point = points[i];
      nodes.push({name, registry, first, latest, version, cluster, born: asDay(first),
        updated: latest ? asDay(latest) : null, dependencies: galaxy.dependencies?.[i],
        x: center.x + (point.x - midX) * size, y: center.y + (point.y - midY) * size,
        hue: hue + (cluster % 4) * 6, depth: point.depth, links: 0});
    });
    for (const [a, b] of galaxy.edges) {
      const left = nodes[offset + a], right = nodes[offset + b];
      left.links++;
      right.links++;
      edges.push([left, right]);
    }
  });
  birthsByDate = nodes.map(({born}) => born).sort((a, b) => a - b);
  selected = previous ? nodes.find(({name, registry}) => name === previous.name && registry === previous.registry) : null;
  updateMatches();
  updateTime();
}

function updateMatches() {
  const query = search.value.trim().toLowerCase();
  const matches = nodes.map((node, index) => ({index, label: `${node.name} · ${node.registry}`}))
    .filter(({label}) => label.toLowerCase().includes(query))
    .sort((a, b) => a.label.localeCompare(b.label));
  const limit = 30;
  packageMenu.replaceChildren(new Option(matches.length ? "Choose a package" : "No matches", ""));
  for (const {label, index} of matches.slice(0, limit)) packageMenu.add(new Option(label, index));
  packageMenu.disabled = matches.length === 0;
  const index = nodes.indexOf(selected);
  packageMenu.value = matches.slice(0, limit).some((match) => match.index === index) ? String(index) : "";
  byId("package-count").textContent = matches.length > limit
    ? `Showing ${limit} of ${matches.length.toLocaleString()} matches. Type to narrow the list.`
    : `${matches.length} matches`;
}

function updateTime() {
  const date = Number(time.value);
  const duration = Number(halfLife.value);
  let births = 0, light = 0;
  for (const node of nodes) {
    node.visible = node.born <= date;
    node.light = node.visible ? 2 ** (-Math.max(0, date - (node.updated ?? date)) / duration) : 0;
    births += Number(node.visible);
    light += node.light;
  }
  byId("date").value = new Date(date * day).toISOString().slice(0, 10);
  byId("duration").value = `${duration} days`;
  byId("births").value = births.toLocaleString();
  byId("light").value = light.toFixed(1);
  if (selected && !selected.visible) showPackage(null);
  scheduleFrame();
}

function glow(x, y, size, hue, strength) {
  const light = ctx.createRadialGradient(x, y, 0, x, y, size);
  light.addColorStop(0, `hsla(${hue}, 95%, 95%, ${strength})`);
  light.addColorStop(.12, `hsla(${hue}, 90%, 68%, ${strength * .48})`);
  light.addColorStop(.48, `hsla(${hue}, 88%, 50%, ${strength * .12})`);
  light.addColorStop(1, `hsla(${hue}, 88%, 50%, 0)`);
  ctx.fillStyle = light;
  ctx.fillRect(x - size, y - size, size * 2, size * 2);
}

function draw() {
  ctx.clearRect(0, 0, width, height);
  // Decorative background points stay separate from the sampled package stars.
  for (let i = 1; i <= 340; i++) {
    ctx.fillStyle = i % 6 ? "#9ebbf34d" : "#dadfff99";
    ctx.fillRect((i * .754877666 % 1) * width, (i * .569840296 % 1) * height, i % 6 ? 1 : 1.5, 1);
  }
  for (const center of centers) glow(center.x, center.y, center.size * .8, center.hue, .55);
  if (overview) {
    const x = width / 2, y = height * .48;
    glow(x, y, Math.min(width, height) * .16, 39, 1);
    ctx.fillStyle = "#ffe6aa";
    ctx.fillRect(x - 12, y, 24, 1);
    ctx.fillRect(x, y - 7, 1, 14);
    ctx.font = "600 11px system-ui";
    ctx.textAlign = "center";
    ctx.fillText("CLI quasar", x, y + 23);
  }
  for (const [a, b] of edges) {
    if (!a.visible || !b.visible) continue;
    const highlighted = a === selected || b === selected;
    const opacity = highlighted ? .62 :
      (.015 + .055 * Math.min(a.light, b.light)) * (a.cluster === b.cluster ? 1 : .35);
    ctx.strokeStyle = highlighted ? "#ffdea699" : `hsla(${a.hue}, 80%, 72%, ${opacity})`;
    ctx.beginPath();
    ctx.moveTo(a.x, a.y);
    ctx.lineTo(b.x, b.y);
    ctx.stroke();
  }
  for (const node of nodes) {
    if (!node.visible) continue;
    const radius = (overview ? .7 : 1) + Math.sqrt(node.light) * (1 + .4 * node.depth);
    ctx.fillStyle = `hsla(${node.hue}, 85%, ${75 + node.depth * 10}%, ${.2 + .8 * node.light})`;
    ctx.beginPath();
    ctx.arc(node.x, node.y, radius, 0, turn);
    ctx.fill();
  }
  if (overview) {
    ctx.font = "500 11px system-ui";
    ctx.textAlign = "center";
    ctx.lineWidth = 3;
    ctx.strokeStyle = "#050816";
    ctx.fillStyle = "#e4ebff";
    for (const center of centers) {
      const labelY = center.y + center.size * .55 + 12;
      const labelWidth = Math.max(80, width * .20);
      const lines = [""];
      for (const word of center.name.split(" ")) {
        const last = lines.length - 1;
        const line = lines[last] ? `${lines[last]} ${word}` : word;
        if (lines[last] && ctx.measureText(line).width > labelWidth) lines.push(word);
        else lines[last] = line;
      }
      const x = Math.min(width - labelWidth / 2, Math.max(labelWidth / 2, center.x));
      lines.forEach((line, i) => {
        ctx.strokeText(line, x, labelY + i * 12, labelWidth);
        ctx.fillText(line, x, labelY + i * 12, labelWidth);
      });
    }
    ctx.lineWidth = 1;
  }
  if (selected?.visible) {
    ctx.strokeStyle = "#fff1be";
    ctx.beginPath();
    ctx.arc(selected.x, selected.y, 6, 0, turn);
    ctx.stroke();
  }
}

function scheduleFrame() {
  if (framePending) return;
  framePending = true;
  requestAnimationFrame((now) => {
    if (playbackStart !== null) {
      const progress = Math.min(1, (now - playbackStart) / 12000);
      const date = Math.round(playbackDate + (Number(time.max) - playbackDate) * progress);
      const index = Math.min(birthsByDate.length - 1, Math.floor(playbackFirst + progress * (birthsByDate.length - playbackFirst)));
      time.value = Math.max(date, birthsByDate[index]);
      if (progress === 1) stopPlaying();
      updateTime();
    }
    framePending = false;
    draw();
    if (playbackStart !== null) scheduleFrame();
  });
}

function stopPlaying() {
  playbackStart = null;
  play.textContent = "Play growth";
}

function showPackage(node, timeMoved = false, trigger = null) {
  selected = node;
  packageMenu.value = node ? String(nodes.indexOf(node)) : "";
  details.hidden = !node;
  scheduleFrame();
  if (!node) return;
  detailTrigger = trigger;
  byId("package-name").textContent = `${node.name} · ${node.registry}`;
  byId("package-dates").textContent = `First recorded ${node.first} · Latest recorded ${node.latest ?? "unavailable"}${node.version ? ` (${node.version})` : ""}`;
  const [version, counts] = node.dependencies ?? [];
  const breakdown = counts ? Object.entries(counts).map(([kind, count]) => `${count} ${kind}`).join(", ") : "";
  byId("package-dependencies").textContent = `${node.links} links in this sample. ${counts
    ? `Recorded dependency entries${version ? ` for ${version}` : ""}: ${breakdown || "0"}.`
    : "Dependency details unavailable."}`;
  const link = byId("package-link");
  const base = registryPages[node.registry];
  link.hidden = !base;
  if (base) {
    const path = node.registry === "winget" ? node.name.replace(".", "/") : node.name;
    link.href = base + path.split("/").map(encodeURIComponent).join("/");
  }
  byId("package-time").textContent = timeMoved ? "Time moved to the first recorded date." : "";
}

canvas.addEventListener("click", (event) => {
  let closest = null, distance = 14;
  for (const node of nodes) {
    if (!node.visible) continue;
    const delta = Math.hypot(node.x - event.offsetX, node.y - event.offsetY);
    if (delta < distance) {
      closest = node;
      distance = delta;
    }
  }
  if (closest) {
    showPackage(closest);
    details.scrollIntoView({block: "nearest"});
  } else {
    showPackage(null);
  }
});
byId("close-details").addEventListener("click", () => {
  showPackage(null);
  (detailTrigger ?? galaxyMenu).focus();
});
galaxyMenu.addEventListener("change", () => {
  stopPlaying();
  search.value = "";
  showPackage(null);
  layout();
});
search.addEventListener("input", updateMatches);
packageMenu.addEventListener("change", () => {
  const node = packageMenu.value === "" ? null : nodes[Number(packageMenu.value)];
  const timeMoved = Boolean(node && !node.visible);
  if (timeMoved) {
    stopPlaying();
    time.value = node.born;
    updateTime();
  }
  showPackage(node, timeMoved, packageMenu);
});
time.addEventListener("input", () => { stopPlaying(); updateTime(); });
halfLife.addEventListener("input", updateTime);
play.addEventListener("click", () => {
  if (playbackStart !== null) {
    stopPlaying();
    return;
  }
  if (time.value === time.max) time.value = time.min;
  playbackDate = Number(time.value);
  playbackFirst = birthsByDate.findIndex((birth) => birth >= playbackDate);
  if (playbackFirst < 0) playbackFirst = birthsByDate.length - 1;
  playbackStart = performance.now();
  play.textContent = "Pause growth";
  updateTime();
});

function coverageStatus(galaxy) {
  if (galaxy.source === "go-index") return "Go Index observations only";
  if (!galaxy.dependencies) return "Dependency breakdown unavailable";
  const withEntries = galaxy.dependencies.filter((entry) => entry && Object.keys(entry[1]).length).length;
  const unknown = galaxy.dependencies.filter((entry) => entry === null).length;
  const empty = galaxy.stars.length - withEntries - unknown;
  return `${withEntries.toLocaleString()} with entries · ${empty.toLocaleString()} empty · ${unknown.toLocaleString()} unavailable`;
}

try {
  const response = await fetch("./snapshot.json");
  if (!response.ok) throw new Error("Snapshot unavailable");
  const snapshot = await response.json();
  data = {...snapshot, galaxies: snapshot.galaxies.filter((galaxy) => galaxy.stars.length > 0)};
  const stars = data.galaxies.flatMap((galaxy) => galaxy.stars);
  const edgeCount = data.galaxies.reduce((sum, galaxy) => sum + galaxy.edges.length, 0);
  byId("snapshot").textContent = `Dictionary snapshot ${data.snapshot} · ${data.galaxies.length} sampled galaxies · ${stars.length.toLocaleString()} sampled packages · ${edgeCount.toLocaleString()} dependency edges`;
  galaxyMenu.add(new Option("All galaxies", "all"));
  data.galaxies.forEach((galaxy, index) => {
    galaxyMenu.add(new Option(`${galaxy.name} (${galaxy.stars.length})`, index));
    const row = byId("coverage").insertRow();
    for (const value of [galaxy.name, galaxy.stars.length, galaxy.edges.length, coverageStatus(galaxy)]) {
      row.insertCell().textContent = value;
    }
  });
  time.min = stars.reduce((earliest, star) => Math.min(earliest, asDay(star[2])), asDay(data.snapshot));
  time.max = asDay(data.snapshot);
  time.value = time.max;
  for (const control of [time, play, galaxyMenu, search]) control.disabled = false;
  new ResizeObserver(resize).observe(canvas);
  if (location.hostname === "executables.asopi.tech") {
    fetch("/api/universe-view", {method: "POST", body: "view", keepalive: true, credentials: "omit", referrerPolicy: "no-referrer"}).catch(() => {});
  }
} catch {
  byId("snapshot").textContent = "The package snapshot could not be loaded. Try again later or explore the namespace map.";
}
