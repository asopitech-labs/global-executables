import { campaignBuckets } from "../name-check-counter.mjs";

const results = new Set(["collision", "clear_in_index", "unknown", "error"]);

export default async function handler(request, response) {
  response.setHeader("Cache-Control", "no-store");
  if (request.method !== "POST") {
    response.setHeader("Allow", "POST");
    return response.status(405).end();
  }
  if (request.headers.host !== "executables.asopi.tech" ||
      request.headers["sec-fetch-site"] !== "same-origin") {
    return response.status(403).end();
  }
  if (request.headers["content-type"]?.split(";")[0] !== "text/plain") {
    return response.status(415).end();
  }
  const [result, bucket, extra] = typeof request.body === "string" && request.body.length <= 32
    ? request.body.split(":") : [];
  if (!results.has(result) || !campaignBuckets.includes(bucket) || extra !== undefined ||
      request.url.includes("?")) {
    return response.status(400).end();
  }

  const { USAGE_D1_ACCOUNT_ID, USAGE_D1_DATABASE_ID, USAGE_D1_TOKEN } = process.env;
  if (!USAGE_D1_ACCOUNT_ID || !USAGE_D1_DATABASE_ID || !USAGE_D1_TOKEN) {
    return response.status(503).end();
  }
  const url = "https://api.cloudflare.com/client/v4/accounts/" +
    encodeURIComponent(USAGE_D1_ACCOUNT_ID) + "/d1/database/" +
    encodeURIComponent(USAGE_D1_DATABASE_ID) + "/query";
  try {
    const write = await fetch(url, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${USAGE_D1_TOKEN}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        sql: "INSERT INTO name_check_daily(day, result, campaign, count) VALUES(date('now'), ?, ?, 1) " +
          "ON CONFLICT(day, result, campaign) DO UPDATE SET count = count + 1",
        params: [result, bucket],
      }),
      signal: AbortSignal.timeout(5000),
    });
    const document = await write.json();
    if (write.ok && document.success && document.result?.[0]?.success) {
      return response.status(204).end();
    }
  } catch {
    // Counting is best effort. Never log request data.
  }
  return response.status(503).end();
}
