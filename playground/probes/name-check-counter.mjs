const results = new Set(["collision", "clear_in_index", "unknown", "error"]);

export function countNameCheck(result) {
  if (!results.has(result)) return;
  void fetch("/api/name-check", {
    method: "POST",
    body: result,
    credentials: "omit",
    referrerPolicy: "no-referrer",
    keepalive: true,
  }).catch(() => {});
}
