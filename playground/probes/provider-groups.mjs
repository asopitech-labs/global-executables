function displayValue(value, fallback) {
  const text = value == null ? "" : String(value).trim();
  return text || fallback;
}

function routePartsFromSource(source) {
  const value = displayValue(source, "");
  const macos = value.match(/^macos@([^-]+)-.+-([^-]+)$/);
  if (macos) return {release: macos[1], component: null, architecture: macos[2]};

  let url;
  try {
    url = new URL(value);
  } catch {
    return {};
  }
  const parts = url.pathname.split("/").filter(Boolean).map(decodeURIComponent);
  const dists = parts.indexOf("dists");
  if (dists >= 0) {
    const release = parts[dists + 1] || null;
    const contents = parts.findIndex((part, index) => (
      index > dists + 1 && part.startsWith("Contents-")
    ));
    if (contents >= 0) {
      const architecture = parts[contents].slice("Contents-".length).split(".")[0] || null;
      const component = contents > dists + 2 ? parts[dists + 2] : null;
      return {release, component, architecture};
    }
  }

  const filename = parts.at(-1) || "";
  if (filename.endsWith(".files")) {
    const architecture = parts.at(-2) || null;
    const os = parts.at(-3) === "os";
    const component = os ? parts.at(-4) : parts.at(-3);
    return {release: null, component: component || null, architecture};
  }
  return {};
}

function linkTarget(value) {
  const text = displayValue(value, "");
  const candidate = text.startsWith("git+https://") ? text.slice(4) : text;
  try {
    const url = new URL(candidate);
    return ["https:", "http:"].includes(url.protocol) ? url.href : null;
  } catch {
    return null;
  }
}

function appendFact(list, label, value, document) {
  const row = document.createElement("div");
  const term = document.createElement("dt");
  term.textContent = label;
  const detail = document.createElement("dd");
  const target = linkTarget(value);
  if (target) {
    const link = document.createElement("a");
    link.href = target;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.textContent = displayValue(value, "—");
    detail.append(link);
  } else {
    detail.textContent = displayValue(value, "—");
  }
  row.append(term, detail);
  list.append(row);
}

export function groupProviders(providers = []) {
  const groups = new Map();
  for (const provider of providers || []) {
    const ecosystem = displayValue(provider?.ecosystem, "unknown ecosystem");
    const packageName = displayValue(provider?.package, "unknown package");
    const key = JSON.stringify([ecosystem, packageName]);
    if (!groups.has(key)) {
      groups.set(key, {ecosystem, package: packageName, observations: []});
    }
    groups.get(key).observations.push(provider);
  }
  return [...groups.values()];
}

export function providerRouteLabel(provider, index = 0, total = 1) {
  const fallback = routePartsFromSource(provider?.source);
  const values = [
    provider?.distribution_release || fallback.release,
    provider?.component || provider?.distribution_component || fallback.component,
    provider?.architecture || fallback.architecture,
  ].filter((value) => displayValue(value, ""));
  if (values.length) return values.join(" / ");
  return total > 1 ? `Observation ${index + 1}` : "Observation";
}

function routeValues(provider) {
  const fallback = routePartsFromSource(provider?.source);
  return {
    release: displayValue(provider?.distribution_release || fallback.release, ""),
    component: displayValue(
      provider?.component || provider?.distribution_component || fallback.component,
      "",
    ),
    architecture: displayValue(provider?.architecture || fallback.architecture, ""),
  };
}

function commonValue(values, field) {
  const candidates = values.map((value) => value[field]);
  return candidates[0] && candidates.every((value) => value === candidates[0])
    ? candidates[0]
    : "";
}

function channelRank(channel) {
  const order = new Map([["stable", 0], ["testing", 1], ["sid", 2]]);
  return order.get(channel) ?? 3;
}

export function providerRouteSummary(providers = []) {
  const routes = (providers || []).map(routeValues);
  if (!routes.length) return {channels: [], common: []};

  const commonComponent = commonValue(routes, "component");
  const commonArchitecture = commonValue(routes, "architecture");
  const canFoldDistributionChannels = routes.every((route) => route.release);
  const common = canFoldDistributionChannels
    ? [commonComponent, commonArchitecture].filter(Boolean)
    : [];
  const channels = routes.map((route, index) => {
    if (!canFoldDistributionChannels) {
      return providerRouteLabel(providers[index], index, providers.length);
    }
    return [
      route.release,
      route.component !== commonComponent ? route.component : "",
      route.architecture !== commonArchitecture ? route.architecture : "",
    ].filter(Boolean).join(" / ");
  });
  return {
    channels: [...new Set(channels)].sort((left, right) => (
      channelRank(left) - channelRank(right) || left.localeCompare(right)
    )),
    common,
  };
}

export function providerSections(result) {
  if (!result || typeof result !== "object") return [];
  const direct = result.providers;
  if (Array.isArray(direct) && direct.length) {
    return [{name: result.name || null, providers: direct}];
  }
  const record = result.record;
  if (Array.isArray(record?.providers) && record.providers.length) {
    return [{name: record.command || result.name || null, providers: record.providers}];
  }
  if (!Array.isArray(result.results)) return [];
  return result.results.flatMap((item) => providerSections(item));
}

export function createProviderCard(group, document = globalThis.document) {
  const card = document.createElement("article");
  card.className = "provider-card";
  card.setAttribute("aria-label", `${group.ecosystem} package ${group.package}`);

  const heading = document.createElement("div");
  heading.className = "provider-heading";
  const ecosystem = document.createElement("strong");
  ecosystem.textContent = `${group.ecosystem} / ${group.package}`;
  const count = document.createElement("span");
  count.textContent = `${group.observations.length} observation${group.observations.length === 1 ? "" : "s"}`;
  heading.append(ecosystem, count);
  card.append(heading);

  const routeSummary = providerRouteSummary(group.observations);
  if (routeSummary.channels.length) {
    const routes = document.createElement("div");
    routes.className = "provider-route-summary";
    const routeLabel = document.createElement("span");
    routeLabel.className = "provider-route-label";
    routeLabel.textContent = routeSummary.channels.length === 1 ? "Channel" : "Channels";
    const channelList = document.createElement("div");
    channelList.className = "provider-channel-list";
    for (const channel of routeSummary.channels) {
      const tag = document.createElement("span");
      tag.className = "provider-channel-tag";
      tag.textContent = channel;
      channelList.append(tag);
    }
    if (routeSummary.common.length) {
      const common = document.createElement("span");
      common.className = "provider-route-common";
      common.textContent = routeSummary.common.join(" / ");
      channelList.append(common);
    }
    routes.append(routeLabel, channelList);
    card.append(routes);
  }

  const details = document.createElement("details");
  details.className = "provider-details";
  const detailsLabel = document.createElement("summary");
  detailsLabel.textContent = `Observation details (${group.observations.length})`;
  details.append(detailsLabel);
  const observations = document.createElement("div");
  observations.className = "provider-detail-list";
  group.observations.forEach((provider, index) => {
    const observation = document.createElement("section");
    observation.className = "provider-detail-row";
    const label = document.createElement("strong");
    const route = routeValues(provider);
    const compactRoute = [
      route.release,
      routeSummary.common.includes(route.component) ? "" : route.component,
      routeSummary.common.includes(route.architecture) ? "" : route.architecture,
    ].filter(Boolean).join(" / ");
    label.textContent = compactRoute || providerRouteLabel(provider, index, group.observations.length);
    observation.append(label);

    const facts = document.createElement("dl");
    appendFact(facts, "Version", provider?.version ?? provider?.latest_version, document);
    appendFact(facts, "Repository", provider?.repository, document);
    appendFact(facts, "Confidence", provider?.confidence, document);
    appendFact(facts, "Source", provider?.source, document);
    observation.append(facts);
    observations.append(observation);
  });
  details.append(observations);
  card.append(details);
  return card;
}

export function renderProviderGroups(container, providers, document = globalThis.document) {
  const groups = groupProviders(providers);
  container.replaceChildren(...groups.map((group) => createProviderCard(group, document)));
  container.hidden = groups.length === 0;
  return groups;
}

export function renderProviderResult(container, result, document = globalThis.document) {
  const sections = providerSections(result);
  const nodes = [];
  for (const section of sections) {
    const wrapper = document.createElement("section");
    wrapper.className = "provider-section";
    if (sections.length > 1 && section.name) {
      const heading = document.createElement("h3");
      heading.className = "provider-section-heading";
      heading.textContent = section.name;
      wrapper.append(heading);
    }
    const cards = document.createElement("div");
    cards.className = "providers";
    renderProviderGroups(cards, section.providers, document);
    wrapper.append(cards);
    nodes.push(wrapper);
  }
  container.replaceChildren(...nodes);
  container.hidden = nodes.length === 0;
  return sections.reduce((count, section) => count + groupProviders(section.providers).length, 0);
}
