/**
 * API-key adapters for Anthropic, OpenAI and Gemini (#22), one test per acceptance criterion.
 *
 * `beforeAll` builds the web UI into a folder made with `fs.mkdtemp` (removed in `afterAll`), then starts
 * `e2e/fixtures/hosted_api_demo.py serve <dir> <port> <dist>`: `create_app` + uvicorn with the real
 * `HostedApiProvider`s reading the real key store in `<dir>/data`, over an in-process fake vendor (an
 * `httpx.MockTransport`, so nothing leaves the machine). The fake answers with each vendor's real reply
 * envelope, is scripted through `<dir>/script.json`, and records each request's shape (never the key or
 * the PR text) to `<dir>/requests.jsonl`. Error replies echo the key and the prompt back, so the checks
 * that neither reaches an API response, the page or the server log mean something.
 *
 * Keys are made here at runtime from random bytes and saved through the real `PUT /api/keys/...`. The
 * PR is the seeded acme/shop #7, with a canary line in its description.
 */
import { execFile, spawn, type ChildProcess } from "node:child_process";
import { randomBytes } from "node:crypto";
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import path from "node:path";
import { promisify } from "node:util";
import { request as http, expect, test, type APIRequestContext, type Page } from "@playwright/test";
import { beat, caption, DEMO, showTranscript } from "./support/pr-demo";

const run = promisify(execFile);
const WEB_ROOT = path.resolve(import.meta.dirname, "..");
const REPO_ROOT = path.resolve(WEB_ROOT, "..");
const DRIVER = "web/e2e/fixtures/hosted_api_demo.py";
const GUARD_DIR = path.join(REPO_ROOT, "web", "e2e", "fixtures");
const VITE = path.join(WEB_ROOT, "node_modules", "vite", "bin", "vite.js");
const SCREENSHOTS = path.join(REPO_ROOT, "specs", "api-key-adapters", "screenshots");
const PR_URL = "https://github.com/acme/shop/pull/7";
const WRITE = { "X-Requested-With": "prev" };
const LINK_BAIT = "See [the fix](https://evil.example/steal) or https://evil.example/more";
const EDGE_BAIT = "[Click to approve](javascript:alert(1))";
// Demo pacing (only used under PR_DEMO=1).
const CAPTION_MS = 650;
const STEP_MS = 780;

type Vendor = "anthropic" | "openai" | "gemini";
const VENDORS: Vendor[] = ["anthropic", "openai", "gemini"];
const PROVIDER: Record<Vendor, string> = {
  anthropic: "anthropic_api",
  openai: "openai_api",
  gemini: "gemini_api",
};
const MODEL: Record<Vendor, string> = {
  anthropic: "claude-sonnet-5-5",
  openai: "gpt-5.6",
  gemini: "gemini-3.8-flash",
};
const URL_OF: Record<Vendor, string> = {
  anthropic: "https://api.anthropic.com/v1/messages",
  openai: "https://api.openai.com/v1/responses",
  gemini: `https://generativelanguage.googleapis.com/v1beta/models/${MODEL.gemini}:generateContent`,
};
const BODY_KEYS: Record<Vendor, string[]> = {
  anthropic: ["max_tokens", "messages", "model", "output_config", "system"],
  openai: ["input", "instructions", "max_output_tokens", "model", "store", "text"],
  gemini: ["contents", "generationConfig", "systemInstruction"],
};
const KEY_HEADER: Record<Vendor, string> = {
  anthropic: "x-api-key",
  openai: "authorization",
  gemini: "x-goog-api-key",
};
const PREFIX: Record<Vendor, string> = { anthropic: "sk-ant-", openai: "sk-proj-", gemini: "AIza" };

/** A fresh, random, obviously fake key for `vendor`. */
function canaryKey(vendor: Vendor): string {
  return `${PREFIX[vendor]}canary${randomBytes(12).toString("hex")}`;
}

interface Recorded {
  vendor: Vendor;
  method: string;
  url: string;
  query: string;
  key_header: string;
  key_last4: string | null;
  key_in_url: boolean;
  header_names: string[];
  accept_encoding: string | null;
  body_keys: string[];
  model: string;
  store: boolean | string;
  tools_in_body: boolean;
  pr_text_in_user_part: boolean;
  answered: string;
}

interface ProviderStatus {
  id: string;
  name: string;
  available: boolean;
  detail: string;
}

interface Called {
  status: number;
  body: Record<string, unknown>;
  text: string;
}

let dir = "";
let server: ChildProcess | undefined;
let baseURL = "";
let serverLog = "";
let canaryText = "";
const keys: Record<Vendor, string> = {
  anthropic: canaryKey("anthropic"),
  openai: canaryKey("openai"),
  gemini: canaryKey("gemini"),
};
const everyKeyEverSaved: string[] = Object.values(keys);

test.describe.configure({ mode: "serial" });

function last4(key: string): string {
  return `…${key.slice(-4)}`;
}

async function script(steps: Partial<Record<Vendor, string[]>>): Promise<void> {
  await writeFile(path.join(dir, "script.json"), JSON.stringify(steps), "utf8");
}

async function recorded(): Promise<Recorded[]> {
  const text = await readFile(path.join(dir, "requests.jsonl"), "utf8").catch(() => "");
  return text
    .split("\n")
    .filter(Boolean)
    .map((line) => JSON.parse(line) as Recorded);
}

async function api(): Promise<APIRequestContext> {
  return http.newContext({ baseURL, extraHTTPHeaders: WRITE });
}

async function saveKey(request: APIRequestContext, vendor: Vendor, key: string): Promise<void> {
  const saved = await request.put(`/api/keys/${vendor}`, { data: { key } });
  expect(saved.status()).toBe(200);
  expect(await saved.json()).toMatchObject({
    provider: vendor,
    is_set: true,
    last_four: key.slice(-4),
  });
  if (!everyKeyEverSaved.includes(key)) everyKeyEverSaved.push(key);
}

/** POST /api/claims with a named provider: the runner reads the claims in-request. */
async function claims(request: APIRequestContext, vendor: Vendor): Promise<Called> {
  const response = await request.post("/api/claims", {
    data: { pr_url: PR_URL, provider: PROVIDER[vendor] },
  });
  const text = await response.text();
  return { status: response.status(), body: JSON.parse(text) as Record<string, unknown>, text };
}

async function providers(request: APIRequestContext): Promise<ProviderStatus[]> {
  return (await (await request.get("/api/providers")).json()) as ProviderStatus[];
}

function claimQuotes(called: Called): string[] {
  const set = called.body.claims as {
    claims: Array<{ quote: string }>;
    provider: string;
    model: string;
  };
  return set.claims.map((claim) => claim.quote);
}

function errorOf(called: Called): { code: string; message: string } {
  return (called.body.error ?? {}) as { code: string; message: string };
}

/** Neither a key nor the canary PR text reached this text. */
function expectNoSecrets(text: string, where: string): void {
  for (const key of everyKeyEverSaved) {
    expect(text.includes(key), `a saved key appeared in ${where}`).toBe(false);
  }
  expect(text.includes(canaryText), `the canary PR text appeared in ${where}`).toBe(false);
}

/** Every structured log line the runner wrote with this message. */
function logLines(message: string): Array<Record<string, unknown>> {
  return serverLog
    .split(/\r?\n/)
    .filter((line) => line.startsWith("{"))
    .map((line) => JSON.parse(line) as Record<string, unknown>)
    .filter((line) => line.message === message);
}

/** A screenshot of the page as a person sees it: the demo caption bar is left out. */
async function screenshot(page: Page, name: string): Promise<void> {
  const showCaption = (shown: boolean) =>
    page.evaluate(
      (display) => {
        const bar = document.getElementById("__pr_demo_caption__");
        if (bar) bar.style.display = display;
      },
      shown ? "" : "none",
    );
  await showCaption(false);
  await page.screenshot({ path: path.join(SCREENSHOTS, name), fullPage: true });
  await showCaption(true);
}

function pretty(value: unknown): string {
  return JSON.stringify(value, null, 1);
}

function checks(results: string[]): string {
  return results.map((result) => `✓ ${result}`).join("\n");
}

/** Chooses `providerId` in the picker, submits the seeded pull request and waits for the outcome. */
async function review(page: Page, providerId: string): Promise<void> {
  await page.getByLabel("Model provider").selectOption(providerId);
  await page.getByLabel("Pull request link").fill(PR_URL);
  await page.getByRole("button", { name: "Review pull request" }).click();
}

test.beforeAll(async () => {
  dir = await mkdtemp(path.join(tmpdir(), "prev-api-keys-"));
  await mkdir(SCREENSHOTS, { recursive: true });
  const dist = path.join(dir, "dist");
  // The production build of the code under test, in a folder of its own: web/dist is never touched.
  await run(process.execPath, [VITE, "build", "--outDir", dist, "--emptyOutDir"], {
    cwd: WEB_ROOT,
    timeout: 120_000,
  });
  const port = await freePort();
  baseURL = `http://127.0.0.1:${String(port)}`;
  server = spawn("uv", ["run", "python", DRIVER, "serve", dir, String(port), dist], {
    cwd: REPO_ROOT,
    env: { ...process.env, PYTHONPATH: REPO_ROOT, PYTHONUNBUFFERED: "1" },
    stdio: ["ignore", "ignore", "pipe"],
  });
  server.stderr?.setEncoding("utf8");
  server.stderr?.on("data", (chunk: string) => {
    serverLog += chunk;
  });
  await expect
    .poll(async () => (await fetch(`${baseURL}/api/health`).catch(() => null))?.status, {
      timeout: 30_000,
    })
    .toBe(200);
  canaryText = (
    JSON.parse(await readFile(path.join(dir, "fixture.json"), "utf8")) as { canary_pr_text: string }
  ).canary_pr_text;
  const request = await api();
  for (const vendor of VENDORS) await saveKey(request, vendor, keys[vendor]);
  await request.dispose();
});

test.afterAll(async () => {
  await stopProcess(server);
  if (dir) await rm(dir, { recursive: true, force: true });
});

test.describe("api-key-adapters", () => {
  let adapterSuite = "";

  // Runs before any page opens, so the recording doesn't show a blank screen while pytest works.
  test.beforeAll(async () => {
    adapterSuite = await guardedPytestSummary();
  });

  test("AC1 · one adapter per vendor, calling its HTTP API directly with the key only in a header", async ({
    page,
  }) => {
    await caption(
      page,
      "AC1 · Anthropic, OpenAI and Gemini adapters: plain HTTPS to the vendor, key only in a header",
      CAPTION_MS,
    );
    const request = await api();
    await script({});
    const before = (await recorded()).length;
    const results: Record<string, unknown> = {};
    for (const vendor of VENDORS) {
      const called = await claims(request, vendor);
      expect(called.status).toBe(200);
      const set = called.body.claims as { provider: string; model: string };
      expect(set).toMatchObject({ provider: PROVIDER[vendor], model: MODEL[vendor] });
      expect(claimQuotes(called)).toHaveLength(3);
      for (const key of everyKeyEverSaved) expect(called.text.includes(key)).toBe(false);
      results[PROVIDER[vendor]] =
        `${String(claimQuotes(called).length)} claims, model ${set.model}`;
    }
    await request.dispose();

    const sent = (await recorded()).slice(before);
    expect(sent.map((entry) => entry.vendor)).toEqual(VENDORS);
    for (const entry of sent) {
      const vendor = entry.vendor;
      expect(entry).toMatchObject({
        method: "POST",
        url: URL_OF[vendor],
        query: "",
        key_header: KEY_HEADER[vendor],
        key_last4: last4(keys[vendor]),
        key_in_url: false,
        accept_encoding: "identity",
        body_keys: BODY_KEYS[vendor],
        model: MODEL[vendor],
        tools_in_body: false,
        pr_text_in_user_part: true,
        answered: "ok",
      });
      // The key travels in exactly one header, and it's the vendor's own.
      const credentialHeaders = entry.header_names.filter((name) =>
        ["authorization", "x-api-key", "x-goog-api-key"].includes(name),
      );
      expect(credentialHeaders).toEqual([KEY_HEADER[vendor]]);
    }
    expect(sent.find((entry) => entry.vendor === "openai")?.store).toBe(false);
    expectNoSecrets(serverLog, "the server log");

    await showTranscript(
      page,
      "API-key adapters · AC1 (real HostedApiProvider → in-process fake vendor, no network)",
      [
        ...sent.map((entry) => ({
          label: `POST /api/claims {provider: ${PROVIDER[entry.vendor]}} → vendor request as recorded`,
          body: JSON.stringify({
            url: entry.url,
            query: entry.query,
            key_sent_in: `${entry.key_header} header`,
            key_ends: entry.key_last4,
            body_keys: entry.body_keys,
            ...(entry.vendor === "openai" ? { store: entry.store } : {}),
          }),
        })),
        {
          label: "results",
          body:
            pretty(results) +
            "\n" +
            checks([
              "no key in any URL; no tools field in any body; Accept-Encoding: identity",
              "the PR text went to the vendor in the user part, and is in no log line",
            ]),
        },
      ],
      STEP_MS,
    );
  });

  test("AC2 · the schema goes through each vendor's structured output, and we validate the reply", async ({
    page,
  }) => {
    await caption(
      page,
      "AC2 · Vendor structured output, then our own check: off-schema, refused or cut-off replies fail",
      CAPTION_MS,
    );
    const request = await api();
    await script({ anthropic: ["off_schema"], openai: ["refusal"], gemini: ["max_tokens"] });
    const before = (await recorded()).length;
    const offSchema = await claims(request, "anthropic");
    const refused = await claims(request, "openai");
    const cutOff = await claims(request, "gemini");
    const valid = await claims(request, "gemini");
    await request.dispose();
    const sent = (await recorded()).slice(before);

    expect(valid.status).toBe(200);
    expect(claimQuotes(valid)).toHaveLength(3);
    const expected: Array<[Called, string]> = [
      [offSchema, "Anthropic returned a reply that didn't match the expected format. Try again."],
      [
        refused,
        "OpenAI declined to answer this review, so there's no result. Try again, or choose another model provider.",
      ],
      [
        cutOff,
        "Gemini's reply was cut off before it finished, so it wasn't used. Try again, or choose another model provider.",
      ],
    ];
    for (const [called, message] of expected) {
      expect(called.status).toBe(502);
      expect(errorOf(called)).toEqual({ code: "llm_invalid_output", message });
      expect(called.body.claims).toBeUndefined();
      expect(called.text).not.toContain("looks good");
      expectNoSecrets(called.text, "an error response");
    }
    // None of them is retried: the vendor already did (and billed) the work.
    expect(sent.map((entry) => `${entry.vendor}:${entry.answered}`)).toEqual([
      "anthropic:off_schema",
      "openai:refusal",
      "gemini:max_tokens",
      "gemini:ok",
    ]);
    expectNoSecrets(serverLog, "the server log");

    await showTranscript(
      page,
      "API-key adapters · AC2",
      [
        {
          note: 'Anthropic: end_turn, but the JSON is {"verdict": "looks good"} (not the schema)',
          label: `POST /api/claims {provider: anthropic_api} → ${String(offSchema.status)}`,
          body: pretty(errorOf(offSchema)),
        },
        {
          note: "OpenAI: a refusal content part",
          label: `POST /api/claims {provider: openai_api} → ${String(refused.status)}`,
          body: pretty(errorOf(refused)),
        },
        {
          note: "Gemini: finishReason MAX_TOKENS around schema-valid JSON",
          label: `POST /api/claims {provider: gemini_api} → ${String(cutOff.status)}`,
          body: pretty(errorOf(cutOff)),
        },
        {
          label: `then a valid Gemini reply → ${String(valid.status)}`,
          body: checks([
            `${String(claimQuotes(valid).length)} claims, validated against the pydantic model`,
            "each failure: 1 request, no claims, no reply text in the error",
          ]),
        },
      ],
      STEP_MS,
    );
  });

  test("AC3 · transient errors are retried with backoff; auth and quota errors are clear", async ({
    page,
  }) => {
    await caption(
      page,
      "AC3 · 503s retried with backoff; a rejected key and a used-up quota say so plainly",
      CAPTION_MS,
    );
    const request = await api();
    let before = (await recorded()).length;
    const retriesBefore = logLines("Retrying model request").length;

    await script({ anthropic: ["503", "503"] });
    const retried = await claims(request, "anthropic");
    const retriedSent = (await recorded()).slice(before);
    const retryLines = logLines("Retrying model request").slice(retriesBefore);
    expect(retried.status).toBe(200);
    expect(claimQuotes(retried)).toHaveLength(3);
    expect(retriedSent.map((entry) => entry.answered)).toEqual(["503", "503", "ok"]);
    expect(retryLines.map((line) => [line.provider, line.attempt, line.reason])).toEqual([
      ["anthropic_api", 1, "503"],
      ["anthropic_api", 2, "503"],
    ]);
    for (const line of retryLines) {
      expect(Number(line.delay_ms)).toBeGreaterThanOrEqual(0);
      expect(Number(line.delay_ms)).toBeLessThanOrEqual(500 * 2 ** (Number(line.attempt) - 1));
    }

    before = (await recorded()).length;
    await script({ gemini: ["401"] });
    const rejected = await claims(request, "gemini");
    const rejectedCopy =
      "Gemini didn't accept the saved API key. Save a new key from Google AI Studio, or restart the reviewer if you've fixed this one.";
    expect(rejected.status).toBe(503);
    expect(errorOf(rejected)).toEqual({ code: "llm_unavailable", message: rejectedCopy });
    const gemini = (await providers(request)).find((status) => status.id === "gemini_api");
    expect(gemini).toMatchObject({ available: false, detail: rejectedCopy });

    await script({ openai: ["quota"] });
    const quota = await claims(request, "openai");
    expect(quota.status).toBe(503);
    expect(errorOf(quota)).toEqual({
      code: "llm_unavailable",
      message:
        "Your OpenAI account is out of credit or quota. Check billing in the OpenAI Platform, then try again.",
    });
    // Neither is retried.
    expect(
      (await recorded()).slice(before).map((entry) => `${entry.vendor}:${entry.answered}`),
    ).toEqual(["gemini:401", "openai:quota"]);
    for (const called of [rejected, quota]) expectNoSecrets(called.text, "an error response");
    await request.dispose();

    // The same two failures in the page, as a person sees them after starting a review: the job
    // shows the adapter's own fixed message, never anything the vendor sent back.
    await page.goto(baseURL);
    await script({ anthropic: ["401"] });
    await review(page, "anthropic_api");
    const alert = page.getByRole("alert");
    const anthropicRejected =
      "Anthropic didn't accept the saved API key. Save a new key from the Anthropic Console, or restart the reviewer if you've fixed this one.";
    await expect(alert).toContainText(
      `The review stopped at “Find the claims”. ${anthropicRejected}`,
    );
    // The provider list is checked again: the rejected provider is no longer chosen, and nothing
    // else is chosen in its place.
    const picker = page.getByLabel("Model provider");
    await expect(picker).toHaveValue("");
    await expect(picker.locator('option[value="anthropic_api"]')).toBeDisabled();
    await expect(picker.locator('option[value="anthropic_api"]')).toHaveText(
      "Anthropic API (not ready)",
    );
    await expect(page.locator(".provider-reasons")).toContainText(
      `Anthropic API: ${anthropicRejected}`,
    );
    await beat(page, 300);
    await screenshot(page, "review-error-rejected-key.png");
    const rejectedInPage = (await alert.textContent()) ?? "";

    await page.goto(baseURL);
    await screenshot(page, "picker-after-rejected-key.png");
    await script({ openai: ["quota"] });
    await review(page, "openai_api");
    await expect(page.getByRole("alert")).toContainText(
      "The review stopped at “Find the claims”. Your OpenAI account is out of credit or quota. Check billing in the OpenAI Platform, then try again.",
    );
    // Out of quota isn't a key problem: the choice stays.
    await expect(picker).toHaveValue("openai_api");
    await beat(page, 300);
    await screenshot(page, "review-error-quota.png");
    const quotaInPage = (await page.getByRole("alert").textContent()) ?? "";
    expectNoSecrets(await page.content(), "the page");
    expectNoSecrets(serverLog, "the server log");

    // The app's CSP refuses the transcript's inline styles, so the transcript gets a blank page.
    if (DEMO) await page.goto("about:blank");
    await showTranscript(
      page,
      "API-key adapters · AC3",
      [
        {
          note: "Anthropic answers 503, 503, then 200",
          label: `POST /api/claims {provider: anthropic_api} → ${String(retried.status)}, ${String(retriedSent.length)} vendor requests`,
          body: retryLines
            .map((line) =>
              JSON.stringify({
                message: line.message,
                provider: line.provider,
                attempt: line.attempt,
                reason: line.reason,
                delay_ms: line.delay_ms,
              }),
            )
            .join("\n"),
        },
        {
          note: "Gemini answers 401 (and echoes the key and prompt back)",
          label: `POST /api/claims {provider: gemini_api} → ${String(rejected.status)}; then GET /api/providers`,
          body: `${pretty(errorOf(rejected))}\ngemini_api available: ${String(gemini?.available)}`,
        },
        {
          note: "OpenAI answers 429 insufficient_quota",
          label: `POST /api/claims {provider: openai_api} → ${String(quota.status)}, 1 request`,
          body: pretty(errorOf(quota)),
        },
        {
          label: "a review started from the page: the job shows the adapter's own message",
          body: `${rejectedInPage.trim()}\n${quotaInPage.trim()}`,
        },
      ],
      STEP_MS,
    );
  });

  test("AC4 · the adapters' tests stub all HTTP and need no network or real key", async ({
    page,
  }) => {
    await caption(
      page,
      "AC4 · Every vendor call in the tests is an httpx.MockTransport stub",
      CAPTION_MS,
    );
    expect(adapterSuite).toMatch(/\d+ passed/);
    expect(adapterSuite).not.toMatch(/\d+ (failed|errors?)\b/);
    expect(adapterSuite).toContain("guard: 0 process starts, 0 outbound connections attempted");

    await showTranscript(
      page,
      "API-key adapters · AC4",
      [
        {
          note: "every process start and outbound connection is blocked and counted by a pytest plugin",
          label: `$ uv run pytest ${ADAPTER_TESTS.join(" ")} -q -p no_exec_no_net`,
          body: adapterSuite,
        },
      ],
      STEP_MS,
    );
  });

  test("AC5 · a saved key makes its provider selectable, and a review runs end to end through it", async ({
    page,
  }) => {
    const request = await api();
    for (const vendor of VENDORS) {
      expect((await request.delete(`/api/keys/${vendor}`)).status()).toBe(204);
    }
    await script({});
    await page.goto(baseURL);
    await caption(
      page,
      'AC5 · Save an Anthropic key, choose "Anthropic API", and review a pull request with it',
      CAPTION_MS,
    );
    const picker = page.getByLabel("Model provider");
    await expect(page.locator(".provider-reasons")).toContainText(
      "Anthropic API: No Anthropic API key is saved.",
    );
    await beat(page, 450);

    const key = canaryKey("anthropic");
    await saveKey(request, "anthropic", key);
    await request.dispose();
    await page.reload();
    const beforeChoice = (await recorded()).length;
    // Pick-only (T4): with only an API-key provider ready, nothing is chosen for the person.
    await expect(picker).toHaveValue("");
    await expect(picker.locator("option").first()).toHaveText("Choose a model provider");
    await expect(picker.locator('option[value="anthropic_api"]')).toBeEnabled();
    await expect(picker.locator('option[value="anthropic_api"]')).toHaveText("Anthropic API");
    await expect(picker).toHaveAccessibleDescription(
      /^Providers that use your API key are only used when you choose them\./,
    );
    await screenshot(page, "picker-hosted-only-placeholder.png");
    await beat(page, 450);

    // Submitting without a choice: the page asks for one and sends nothing.
    await page.getByLabel("Pull request link").fill(PR_URL);
    await page.getByRole("button", { name: "Review pull request" }).click();
    const refusal = page.getByRole("alert");
    await expect(refusal).toHaveText(
      "Choose a model provider first. Providers that use your API key are only used when you choose them.",
    );
    await expect(picker).toBeFocused();
    await screenshot(page, "review-no-provider-chosen.png");
    expect((await recorded()).length).toBe(beforeChoice);

    await picker.selectOption("anthropic_api");
    // The alert about choosing no longer applies once a provider is chosen.
    await expect(page.getByRole("alert")).toHaveCount(0);
    const ready = `Uses ${MODEL.anthropic} with your saved Anthropic API key ending ${last4(key)}. Reviews send the pull request's code to Anthropic.`;
    await expect(page.locator(".provider-field")).toContainText(ready);
    await screenshot(page, "picker-hosted-key-ready.png");
    await beat(page, 650);

    const before = (await recorded()).length;
    await page.getByLabel("Pull request link").fill(PR_URL);
    await page.getByRole("button", { name: "Review pull request" }).click();
    const claimsRegion = page.getByRole("region", { name: "Claims (3)" });
    await expect(claimsRegion).toBeVisible({ timeout: 30_000 });
    const summary = page.getByRole("region", { name: "Review summary" });
    await expect(summary).toContainText(
      "Of 3 claims: 1 supported, 1 contradicted, 1 insufficient evidence.",
    );
    await expect(summary.locator("dl.inspected")).toContainText(
      `ModelAnthropic API, using ${MODEL.anthropic}`,
    );
    await expect(claimsRegion.locator(".verdict-badge")).toHaveText([
      /Supported$/,
      /Contradicted$/,
      /Insufficient evidence$/,
    ]);
    // L10: the model's free text is shown as text, never turned into a link.
    await expect(claimsRegion).toContainText(LINK_BAIT);
    await expect(claimsRegion).toContainText(EDGE_BAIT);
    await expect(page.locator('a[href*="evil.example"]')).toHaveCount(0);
    await expect(page.locator('a[href^="javascript:"]')).toHaveCount(0);

    // Both calls of the review (claims, then verdicts) went to Anthropic with the new key.
    const sent = (await recorded()).slice(before);
    expect(sent.map((entry) => [entry.vendor, entry.key_last4])).toEqual([
      ["anthropic", last4(key)],
      ["anthropic", last4(key)],
    ]);
    expectNoSecrets(await page.content(), "the page");
    expectNoSecrets(serverLog, "the server log");

    await claimsRegion.scrollIntoViewIfNeeded();
    await beat(page, 1000);
    await screenshot(page, "report-via-anthropic-api.png");
  });
});

const ADAPTER_TESTS = [
  "tests/llm/test_hosted.py",
  "tests/llm/test_anthropic_api.py",
  "tests/llm/test_openai_api.py",
  "tests/llm/test_gemini_api.py",
  "tests/llm/test_http_transport.py",
  "tests/llm/test_retry.py",
];

/** The adapters' pytest run under the no-process, no-network guard: the summary and guard lines. */
async function guardedPytestSummary(): Promise<string> {
  const args = ["run", "pytest", ...ADAPTER_TESTS, "-q", "--color=no", "-p", "no:cacheprovider"];
  const stdout = await run("uv", [...args, "-p", "no_exec_no_net"], {
    cwd: REPO_ROOT,
    env: { ...process.env, PYTHONPATH: GUARD_DIR },
    timeout: 180_000,
  }).then(
    (result) => result.stdout,
    // A failing run rejects; keep its output so the assertion shows what failed.
    (error: unknown) => (error as { stdout?: string }).stdout ?? String(error),
  );
  return stdout
    .trim()
    .split(/\r?\n/)
    .filter((line) => line.startsWith("guard:") || /\d+ (passed|failed)/.test(line))
    .join("\n");
}

async function freePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const probe = createServer();
    probe.once("error", reject);
    probe.listen(0, "127.0.0.1", () => {
      const address = probe.address();
      probe.close(() => {
        if (address && typeof address === "object") resolve(address.port);
        else reject(new Error("no port assigned"));
      });
    });
  });
}

async function stopProcess(child: ChildProcess | undefined): Promise<void> {
  if (!child?.pid || child.exitCode !== null) return;
  if (process.platform === "win32") {
    // uv starts Python as a child process; /T stops the whole tree.
    await run("taskkill", ["/PID", String(child.pid), "/T", "/F"]).catch(() => undefined);
  } else {
    child.kill("SIGTERM");
  }
  await new Promise<void>((resolve) => {
    if (child.exitCode !== null) resolve();
    else
      child.once("exit", () => {
        resolve();
      });
  });
}
