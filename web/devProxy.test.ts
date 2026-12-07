import { proxiedOrigin } from "./devProxy";

const RUNNER = "http://127.0.0.1:8765";

describe("proxiedOrigin", () => {
  it.each([
    ["http://127.0.0.1:5173", "127.0.0.1:5173"],
    ["http://localhost:5173", "localhost:5173"],
    ["http://LOCALHOST:5173", "localhost:5173"],
    ["http://[::1]:5173", "[::1]:5173"],
  ])("sends the runner's origin for the dev page's own origin %s", (origin, host) => {
    expect(proxiedOrigin(origin, host, RUNNER)).toBe(RUNNER);
  });

  it("uses only the runner's origin, never its path", () => {
    expect(proxiedOrigin("http://localhost:5173", "localhost:5173", `${RUNNER}/x/`)).toBe(RUNNER);
  });

  it.each([
    ["a page on another site", "https://evil.example", "127.0.0.1:5173"],
    ["another port on this computer", "http://127.0.0.1:3000", "127.0.0.1:5173"],
    ["another loopback name", "http://localhost:5173", "127.0.0.1:5173"],
    ["a sandboxed page", "null", "127.0.0.1:5173"],
    ["a malformed origin", "not a url", "127.0.0.1:5173"],
    // DNS rebinding: the Host matches the Origin, but neither is this computer by name.
    ["a rebinding name", "http://evil.example:5173", "evil.example:5173"],
  ])("passes the Origin of %s through unchanged, so the runner refuses it", (_, origin, host) => {
    expect(proxiedOrigin(origin, host, RUNNER)).toBe(origin);
  });

  it("leaves a request without an Origin alone", () => {
    expect(proxiedOrigin(undefined, "127.0.0.1:5173", RUNNER)).toBeUndefined();
  });

  it("passes the Origin through when the request has no Host", () => {
    expect(proxiedOrigin("http://127.0.0.1:5173", undefined, RUNNER)).toBe("http://127.0.0.1:5173");
  });
});
