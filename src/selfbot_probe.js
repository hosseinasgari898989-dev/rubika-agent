// Read-only reachability probe for Rubika user-account servers. No account, no secret, no D1.
const DC_URL = "https://getdcmess.iranlms.ir/";
const TIMEOUT_MS = 10000;

export function safeApiUrl(value) {
  try {
    const url = new URL(value);
    const host = url.hostname;
    if (url.protocol !== "https:" || url.username || url.password) return null;
    return host.endsWith(".iranlms.ir") || host.endsWith(".rubika.ir") ? url.toString() : null;
  } catch {
    return null;
  }
}

export async function probeSelfbot(fetcher = fetch) {
  const result = { ok: false, dc: null, api: null };
  let apiUrl = null;
  try {
    const res = await fetcher(DC_URL, { redirect: "manual", signal: AbortSignal.timeout(TIMEOUT_MS) });
    result.dc = { status: res.status };
    const data = (await res.json())?.data || {};
    apiUrl = safeApiUrl(data.API?.[String(data.default_api)] || Object.values(data.API || {})[0]);
  } catch (error) {
    result.dc = { ...result.dc, error: String(error?.name || "error") };
    return result;
  }
  if (!apiUrl) {
    result.api = { error: "no_api_url" };
    return result;
  }
  try {
    const res = await fetcher(apiUrl, {
      method: "POST",
      redirect: "manual",
      headers: { "content-type": "application/json" },
      body: "{}",
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
    result.api = { host: new URL(apiUrl).hostname, status: res.status };
    result.ok = res.status >= 200 && res.status < 300;
  } catch (error) {
    result.api = { host: new URL(apiUrl).hostname, error: String(error?.name || "error") };
  }
  return result;
}
