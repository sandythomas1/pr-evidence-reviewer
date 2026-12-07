/**
 * The dev server (`npm run dev`) proxies /api to the runner. The runner's write guard only accepts
 * an Origin that is the runner's own, and the dev page's origin (the Vite port) isn't. So when, and
 * only when, a request comes from the dev page itself, the proxy sends the runner's origin instead.
 * Any other Origin passes through unchanged and the runner still refuses it.
 */

const LOOPBACK_HOSTS = new Set(["localhost", "127.0.0.1", "[::1]"]);

/**
 * The Origin to send to the runner. `host` is the Host header the browser sent to the dev server,
 * before the proxy rewrites it. The Origin is the dev page's own when it names that same host and
 * port, by a loopback name: a DNS-rebinding page can match its own Host, but not with a loopback name.
 */
export function proxiedOrigin(
  origin: string | undefined,
  host: string | undefined,
  runnerUrl: string,
): string | undefined {
  if (origin === undefined || host === undefined) return origin;
  let page: URL;
  try {
    page = new URL(origin);
  } catch {
    return origin;
  }
  const own =
    (page.protocol === "http:" || page.protocol === "https:") &&
    page.host === host.toLowerCase() &&
    LOOPBACK_HOSTS.has(page.hostname);
  return own ? new URL(runnerUrl).origin : origin;
}
