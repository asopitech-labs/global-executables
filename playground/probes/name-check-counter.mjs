const results = new Set(["collision", "clear_in_index", "unknown", "error"]);

export const campaignBuckets = Object.freeze(["launch", "weekly", "other", "untagged"]);

export function countNameCheck(result) {
  if (!results.has(result)) return;
  const campaign = new URLSearchParams(globalThis.location?.search).get("utm_campaign");
  const bucket = campaign === "launch" || campaign === "weekly"
    ? campaign : campaign === null ? "untagged" : "other";
  void fetch("/api/name-check", {
    method: "POST",
    body: result + ":" + bucket,
    credentials: "omit",
    referrerPolicy: "no-referrer",
    keepalive: true,
  }).catch(() => {});
}
