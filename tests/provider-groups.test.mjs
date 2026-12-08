import assert from "node:assert/strict";
import test from "node:test";

import {
  createProviderCard,
  groupProviders,
  providerRouteLabel,
  providerRouteSummary,
  providerSections,
} from "../playground/probes/provider-groups.mjs";

class FakeElement {
  constructor(tagName) {
    this.tagName = tagName;
    this.children = [];
    this.textContent = "";
  }

  append(...children) {
    this.children.push(...children);
  }

  setAttribute(name, value) {
    this[name] = String(value);
  }
}

const fakeDocument = {
  createElement(tagName) {
    return new FakeElement(tagName);
  },
};

function elementText(element) {
  return [element.textContent, ...element.children.map(elementText)].join("\n");
}

function elementsByTag(element, tagName) {
  return [
    ...(element.tagName === tagName ? [element] : []),
    ...element.children.flatMap((child) => elementsByTag(child, tagName)),
  ];
}

function elementsByClass(element, className) {
  return [
    ...(String(element.className || "").split(/\s+/).includes(className) ? [element] : []),
    ...element.children.flatMap((child) => elementsByClass(child, className)),
  ];
}

const debianProviders = [
  {
    ecosystem: "debian",
    package: "git",
    version: null,
    repository: null,
    source: "https://deb.debian.org/debian/dists/sid/main/Contents-amd64.gz",
    confidence: "filesystem",
  },
  {
    ecosystem: "debian",
    package: "git",
    version: null,
    repository: null,
    source: "https://deb.debian.org/debian/dists/stable/main/Contents-amd64.gz",
    confidence: "filesystem",
  },
];

test("providers group only by ecosystem and package without dropping observations", () => {
  const providers = [
    ...debianProviders,
    {ecosystem: "npm", package: "git", source: "https://registry.npmjs.org/git/latest"},
  ];

  const groups = groupProviders(providers);

  assert.equal(groups.length, 2);
  assert.deepEqual(groups[0].observations, debianProviders);
  assert.equal(groups[1].observations.length, 1);
});

test("Debian route labels fall back to release, component, and architecture in source URLs", () => {
  assert.equal(providerRouteLabel(debianProviders[0], 0, 2), "sid / main / amd64");
  assert.equal(providerRouteLabel(debianProviders[1], 1, 2), "stable / main / amd64");
});

test("Debian distribution channels fold into one summary without repeating common route parts", () => {
  assert.deepEqual(providerRouteSummary(debianProviders), {
    channels: ["stable", "sid"],
    common: ["main", "amd64"],
  });

  const [group] = groupProviders(debianProviders);
  const card = createProviderCard(group, fakeDocument);
  const rendered = elementText(card);

  assert.match(rendered, /debian \/ git/);
  assert.match(rendered, /2 sources/);
  assert.match(rendered, /Channels:/);
  assert.match(rendered, /Source details \(2\)/);
  assert.doesNotMatch(rendered, /observation|route/i);
  assert.equal(elementsByClass(card, "provider-card").length, 1);
  assert.equal(elementsByClass(card, "provider-observation").length, 0);
  assert.deepEqual(
    elementsByClass(card, "provider-channel-tag").map((element) => element.textContent),
    ["stable", "sid"],
  );
  assert.equal(elementsByClass(card, "provider-route-common")[0].textContent, "main / amd64");

  const details = elementsByTag(card, "details");
  assert.equal(details.length, 1);
  assert.equal(details[0].open, undefined);
  assert.equal(elementsByTag(details[0], "a").length, 2);
  assert.match(rendered, /dists\/stable\/main\/Contents-amd64/);
  assert.match(rendered, /dists\/sid\/main\/Contents-amd64/);
});

test("structured route fields take precedence over source URL values", () => {
  const provider = {
    ...debianProviders[0],
    distribution_release: "bookworm",
    component: "contrib",
    architecture: "arm64",
  };

  assert.equal(providerRouteLabel(provider, 0, 1), "bookworm / contrib / arm64");
});

test("same-package npm observations keep distinguishing repositories", () => {
  const providers = [
    {
      ecosystem: "npm",
      package: "example-cli",
      version: "1.0.0",
      repository: "https://github.com/example/one",
      source: "https://registry.npmjs.org/example-cli/latest",
    },
    {
      ecosystem: "npm",
      package: "example-cli",
      version: "1.0.0",
      repository: "https://github.com/example/two",
      source: "https://registry.npmjs.org/example-cli/latest",
    },
  ];

  const [group] = groupProviders(providers);

  assert.equal(group.observations.length, 2);
  assert.deepEqual(
    group.observations.map((provider) => provider.repository),
    ["https://github.com/example/one", "https://github.com/example/two"],
  );

  const card = createProviderCard(group, fakeDocument);
  const rendered = elementText(card);
  assert.doesNotMatch(rendered, /observation|route/i);
  assert.doesNotMatch(rendered, /Channels?:/);
  assert.match(rendered, /Source 1/);
  assert.match(rendered, /Source 2/);
  assert.match(rendered, /https:\/\/github\.com\/example\/one/);
  assert.match(rendered, /https:\/\/github\.com\/example\/two/);
  assert.equal(rendered.match(/Repository/g)?.length, 2);
  assert.equal(rendered.match(/https:\/\/registry\.npmjs\.org\/example-cli\/latest/g)?.length, 2);
});

test("playground result shapes expose provider sections without rewriting raw results", () => {
  const single = {name: "git", providers: debianProviders};
  const record = {record: {command: "git", providers: debianProviders}};
  const batch = {results: [single, {name: "clear", found: false}]};

  assert.deepEqual(providerSections(single), [{name: "git", providers: debianProviders}]);
  assert.deepEqual(providerSections(record), [{name: "git", providers: debianProviders}]);
  assert.deepEqual(providerSections(batch), [{name: "git", providers: debianProviders}]);
  assert.equal(single.providers.length, 2);
});
