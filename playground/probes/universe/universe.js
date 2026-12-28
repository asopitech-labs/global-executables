const byId = (id) => document.getElementById(id);
const canvas = byId("sky");
const ctx = canvas.getContext("2d");
const time = byId("time");
const halfLife = byId("half-life");
const galaxyMenu = byId("galaxy");
const packageMenu = byId("package");
const play = byId("play");
const day = 86400000;
const asDay = (value) => Date.parse(value) / day;
const color = (cluster, opacity) => `hsla(${(cluster * 137.508 + 184) % 360}, 84%, 70%, ${opacity})`;
let data, nodes = [], edges = [], labels = [], playing = false, selected = null;
let width, height, frame = 0, lastStep = 0, overview = true;

function resize() {
  const rect = canvas.getBoundingClientRect();
  width = rect.width;
  height = rect.height;
  const scale = Math.min(devicePixelRatio || 1, 2);
  canvas.width = width * scale;
  canvas.height = height * scale;
  ctx.setTransform(scale, 0, 0, scale, 0, 0);
  if (data) layout();
}

function layout() {
  nodes = [];
  edges = [];
  labels = [];
  overview = galaxyMenu.value === "all";
  const galaxies = overview ? data.galaxies.filter((galaxy) => galaxy.stars.length) : [data.galaxies[Number(galaxyMenu.value)]];
  const columns = overview ? (width < 620 ? 3 : 5) : 1;
  const rows = Math.ceil(galaxies.length / columns);
  const cellWidth = width / columns;
  const top = 48;
  const cellHeight = (height - top) / rows;
  galaxies.forEach((galaxy, g) => {
    const offset = nodes.length;
    const x = (g % columns + .5) * cellWidth;
    const y = (Math.floor(g / columns) + .5) * cellHeight + top;
    labels.push({text: galaxy.name, x, y: y + cellHeight / 2 - 9, width: cellWidth - 8});
    galaxy.stars.forEach(([name, registry, first, latest, version, cluster], i) => {
      const spread = overview ? Math.min(cellWidth, cellHeight - 25) * .36 : .46;
      const spreadX = overview ? spread : cellWidth * spread;
      const spreadY = overview ? spread : cellHeight * spread;
      const angle = cluster * 2.39996;
      const jitter = i * 2.39996;
      const ax = x + Math.cos(angle) * spreadX * ((cluster % 11) / 12);
      const ay = y + Math.sin(angle) * spreadY * ((cluster % 11) / 12);
      nodes.push({name, registry, first, latest, version, cluster, born: asDay(first),
        updated: latest ? asDay(latest) : null, ax, ay, x: ax + Math.cos(jitter) * spreadX * .17,
        y: ay + Math.sin(jitter) * spreadY * .17, top: top + Math.floor(g / columns) * cellHeight + 4,
        bottom: top + (Math.floor(g / columns) + 1) * cellHeight - (overview ? 25 : 4),
        light: 0, vx: 0, vy: 0});
    });
    for (const [a, b] of galaxy.edges) edges.push([nodes[offset + a], nodes[offset + b]]);
  });
  selected = null;
  packageMenu.replaceChildren(new Option("Choose a package", ""));
  packageMenu.disabled = !nodes.length;
  if (!packageMenu.disabled) {
    const options = nodes.map((node, i) => new Option(`${node.name} · ${node.registry}`, i));
    packageMenu.append(...options.sort((a, b) => a.text.localeCompare(b.text)));
  }
  showPackage(null);
  updateTime();
}

function updateTime() {
  const date = Number(time.value);
  let births = 0, light = 0;
  for (const node of nodes) {
    node.visible = node.born <= date;
    node.light = node.visible ? 2 ** (-Math.max(0, date - (node.updated ?? date)) / Number(halfLife.value)) : 0;
    births += Number(node.visible);
    light += node.light;
  }
  byId("date").value = new Date(date * day).toISOString().slice(0, 10);
  byId("duration").value = `${halfLife.value} days`;
  byId("births").value = births;
  byId("light").value = light.toFixed(1);
  if (selected && !selected.visible) showPackage(null);
}

function simulate(active) {
  const cells = new Map();
  const spacing = overview ? 4 : 12;
  for (const node of active) {
    node.vx += (node.ax - node.x) * .012 * node.light;
    node.vy += (node.ay - node.y) * .012 * node.light;
    const col = Math.floor(node.x / spacing), row = Math.floor(node.y / spacing);
    for (let x = col - 1; x <= col + 1; x++) {
      for (let y = row - 1; y <= row + 1; y++) {
        for (const other of cells.get(`${x},${y}`) ?? []) {
          const dx = node.x - other.x, dy = node.y - other.y;
          const distance = Math.hypot(dx, dy);
          if (distance >= spacing || distance < .001) continue;
          const force = (spacing - distance) * .06 * node.light * other.light / distance;
          node.vx += dx * force;
          node.vy += dy * force;
          other.vx -= dx * force;
          other.vy -= dy * force;
        }
      }
    }
    const key = `${col},${row}`;
    if (!cells.has(key)) cells.set(key, []);
    const cell = cells.get(key);
    if (cell.length < 24) cell.push(node);
  }
  for (const [a, b] of edges) {
    if (!a.visible || !b.visible || a.cluster !== b.cluster) continue;
    const force = .004 * a.light * b.light;
    const dx = (a.x - b.x) * force, dy = (a.y - b.y) * force;
    a.vx -= dx;
    a.vy -= dy;
    b.vx += dx;
    b.vy += dy;
  }
  for (const node of active) {
    node.vx *= .76;
    node.vy *= .76;
    node.x = Math.max(4, Math.min(width - 4, node.x + node.vx));
    node.y = Math.max(node.top, Math.min(node.bottom, node.y + node.vy));
  }
}

function animate(now) {
  requestAnimationFrame(animate);
  if (now - frame < 32 || document.hidden) return;
  frame = now;
  if (playing && now - lastStep > 55) {
    lastStep = now;
    time.value = Math.min(Number(time.max), Number(time.value) + Math.max(1, Math.ceil((time.max - time.min) / 240)));
    updateTime();
    if (time.value === time.max) setPlaying(false);
  }
  const active = nodes.filter((node) => node.visible);
  if (!matchMedia("(prefers-reduced-motion: reduce)").matches) simulate(active);
  ctx.clearRect(0, 0, width, height);
  for (const [a, b] of edges) {
    if (!a.visible || !b.visible) continue;
    const opacity = Math.min(a.light, b.light) * (a.cluster === b.cluster ? .45 : .14);
    ctx.strokeStyle = color(a.cluster, opacity);
    ctx.beginPath();
    ctx.moveTo(a.x, a.y);
    ctx.lineTo(b.x, b.y);
    ctx.stroke();
  }
  if (overview) {
    ctx.fillStyle = "#c6d6ef";
    ctx.font = "11px system-ui";
    ctx.textAlign = "center";
    for (const label of labels) ctx.fillText(label.text, label.x, label.y, label.width);
  }
  for (const node of active) {
    ctx.fillStyle = color(node.cluster, .08 + .92 * node.light);
    ctx.beginPath();
    ctx.arc(node.x, node.y, node === selected ? 6 : 1 + 2 * Math.sqrt(node.light), 0, 2 * Math.PI);
    ctx.fill();
  }
}

function showPackage(node, timeMoved = false) {
  selected = node;
  packageMenu.value = node ? nodes.indexOf(node) : "";
  byId("details").textContent = node
    ? `${node.name} · ${node.registry} · First recorded date ${node.first} · Latest recorded date ${node.latest ?? "unavailable"}${node.version ? ` (${node.version})` : ""}`
    : "";
  if (timeMoved) byId("details").textContent += " · Time moved to the first recorded date.";
}

function setPlaying(value) {
  playing = value;
  play.textContent = playing ? "Pause growth" : "Play growth";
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
  showPackage(closest);
});
galaxyMenu.addEventListener("change", layout);
packageMenu.addEventListener("change", () => {
  const node = packageMenu.value === "" ? null : nodes[Number(packageMenu.value)];
  const timeMoved = Boolean(node && !node.visible);
  if (timeMoved) {
    setPlaying(false);
    time.value = node.born;
    updateTime();
  }
  showPackage(node, timeMoved);
});
time.addEventListener("input", () => { setPlaying(false); updateTime(); });
halfLife.addEventListener("input", updateTime);
play.addEventListener("click", () => {
  if (!playing && time.value === time.max) { time.value = time.min; updateTime(); }
  setPlaying(!playing);
});

try {
  const response = await fetch("./snapshot.json");
  if (!response.ok) throw new Error("Snapshot unavailable");
  data = await response.json();
  const stars = data.galaxies.flatMap((galaxy) => galaxy.stars);
  const edgeCount = data.galaxies.reduce((sum, galaxy) => sum + galaxy.edges.length, 0);
  byId("snapshot").textContent = `Dictionary snapshot ${data.snapshot} · ${data.galaxies.filter((galaxy) => galaxy.stars.length).length} sampled galaxies · ${stars.length.toLocaleString()} sampled packages · ${edgeCount.toLocaleString()} dependency edges`;
  galaxyMenu.add(new Option("All galaxies", "all"));
  data.galaxies.forEach((galaxy, index) => {
    if (galaxy.stars.length) galaxyMenu.add(new Option(`${galaxy.name} (${galaxy.stars.length})`, index));
    const row = byId("coverage").insertRow();
    for (const value of [galaxy.name, galaxy.stars.length, galaxy.edges.length, galaxy.stars.length ? (galaxy.source === "go-index" ? "Partial Go Index history" : "Sampled") : "Awaiting dated records"]) {
      row.insertCell().textContent = value;
    }
  });
  time.min = stars.reduce((earliest, star) => Math.min(earliest, asDay(star[2])), asDay(data.snapshot));
  time.max = asDay(data.snapshot);
  time.value = time.max;
  for (const control of [time, play, galaxyMenu]) control.disabled = false;
  new ResizeObserver(resize).observe(canvas);
  requestAnimationFrame(animate);
  if (location.hostname === "executables.asopi.tech") {
    fetch("/api/universe-view", {method: "POST", body: "view", keepalive: true, credentials: "omit", referrerPolicy: "no-referrer"}).catch(() => {});
  }
} catch {
  byId("snapshot").textContent = "The package snapshot could not be loaded. Try again later or explore the namespace map.";
}
