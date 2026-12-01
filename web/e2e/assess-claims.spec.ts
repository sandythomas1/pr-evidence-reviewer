/**
 * Assess each claim against the evidence packet (#18).
 *
 * The UI tests run the real web app (Vite dev server) with every /api/* call answered by page.route.
 * The replies are not hand-written: `e2e/fixtures/assess_claims_fixtures.py` builds them from the
 * golden-test inputs and outputs in tests/review/ (snapshot, claims c1–c4, mixed.json,
 * provider_failure.json) through the runner's own response models. The provider is the fake one the
 * goldens were made with ("fake" / "Fake model").
 *
 * The first test runs the backend tests behind AC1, AC2 and AC5 and shows their real output.
 */
import { execFile, spawn, type ChildProcess } from "node:child_process";
import { createServer } from "node:net";
import path from "node:path";
import { promisify } from "node:util";
import { expect, test, type Locator, type Page, type Request } from "@playwright/test";
import type {
  ClaimsResponse,
  ProviderStatus,
  PullRequestSnapshot,
  VerdictsResponse,
} from "../src/types";
import { beat, caption, showTranscript } from "./support/pr-demo";

const run = promisify(execFile);
const WEB_ROOT = path.resolve(import.meta.dirname, "..");
const REPO_ROOT = path.resolve(WEB_ROOT, "..");
const DRIVER = "web/e2e/fixtures/assess_claims_fixtures.py";
const VITE = path.join(WEB_ROOT, "node_modules", "vite", "bin", "vite.js");
const CAPTION_MS = 1300;

interface Fixtures {
  providers: ProviderStatus[];
  snapshot: PullRequestSnapshot;
  claims: ClaimsResponse;
  verdicts: { mixed: VerdictsResponse; provider_failure: VerdictsResponse };
}

const PYTEST_ARGS = [
  "pytest",
  "tests/llm/test_assessment_schema.py",
  "tests/review/test_golden.py",
  "-q",
  "--color=no",
  "-p",
  "no:cacheprovider",
];

let fixtures: Fixtures;
let backendSuite = "";
let server: ChildProcess | undefined;
let baseURL = "";

test.beforeAll(async () => {
  const env = { ...process.env, PYTHONPATH: REPO_ROOT };
  const built = await run("uv", ["run", "python", DRIVER], {
    cwd: REPO_ROOT,
    env,
    timeout: 60_000,
  });
  fixtures = JSON.parse(built.stdout) as Fixtures;
  // Run before any page opens, so the recording doesn't show a blank screen while pytest works.
  backendSuite = await run("uv", ["run", ...PYTEST_ARGS], {
    cwd: REPO_ROOT,
    timeout: 120_000,
  }).then(
    (result) => result.stdout.trim(),
    // A failing run rejects; keep its output so the assertion shows what failed.
    (error: unknown) => (error as { stdout?: string }).stdout ?? String(error),
  );

  const port = await freePort();
  baseURL = `http://127.0.0.1:${String(port)}`;
  server = spawn(
    process.execPath,
    [VITE, "--host", "127.0.0.1", "--port", String(port), "--strictPort"],
    { cwd: WEB_ROOT, stdio: "ignore" },
  );
  await expect
    .poll(async () => (await fetch(baseURL).catch(() => null))?.status, { timeout: 30_000 })
    .toBe(200);
});

test.afterAll(async () => {
  await stopServer(server);
});

/** Answers every /api/* call from the fixtures and records the requests the page sent. */
async function mockRunner(page: Page, verdicts: VerdictsResponse): Promise<Request[]> {
  const sent: Request[] = [];
  const replies: Record<string, unknown> = {
    "GET /api/providers": fixtures.providers,
    "POST /api/snapshots": fixtures.snapshot,
    "POST /api/claims": fixtures.claims,
    "POST /api/verdicts": verdicts,
  };
  await page.route(
    (url) => url.pathname.startsWith("/api/"),
    async (route) => {
      const request = route.request();
      sent.push(request);
      const key = `${request.method()} ${new URL(request.url()).pathname}`;
      if (key in replies) {
        await route.fulfill({ json: replies[key] });
      } else {
        await route.fulfill({
          status: 404,
          json: { error: { code: "not_found", message: `No mock for ${key}` } },
        });
      }
    },
  );
  return sent;
}

/** Opens the app, chooses the fake provider, and loads the golden pull request. */
async function review(page: Page): Promise<Locator> {
  await page.goto(baseURL);
  await expect(page.getByLabel("Model provider")).toHaveValue("fake");
  await page.getByLabel("Pull request link").fill(fixtures.snapshot.html_url);
  await page.getByRole("button", { name: "Load pull request" }).click();
  const section = page.locator("section.claims-section");
  await expect(section.getByRole("heading", { name: "Claims (4)" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Load pull request" })).toBeEnabled();
  return section;
}

function claimItem(section: Locator, statement: string): Locator {
  return section.locator("li.claim").filter({ hasText: statement });
}

function statement(id: string): string {
  const claim = fixtures.claims.claims.claims.find((item) => item.id === id);
  if (!claim) throw new Error(`no claim ${id} in the fixtures`);
  return claim.statement;
}

test.describe("assess-claims", () => {
  test("AC1 · AC2 · AC5 · every provider rejects an off-schema reply; golden verdict sets and prompt are pinned", async ({
    page,
  }) => {
    await caption(
      page,
      "AC1 · AC2 · AC5 · Schema checked for every provider; goldens pin verdicts and prompt",
      CAPTION_MS,
    );
    const summary = backendSuite.split(/\r?\n/).at(-1) ?? "";

    expect(summary).toMatch(/^\d+ passed/);
    expect(summary).not.toMatch(/failed|error/);

    await showTranscript(
      page,
      "Assess claims · backend checks",
      [
        {
          note: "AC1: Claude Code, Codex and Gemini each raise ProviderInvalidOutputError on an off-schema reply",
          label: "tests/llm/test_assessment_schema.py",
          body: "parametrized across every registered provider, plus a guard that fails if one is left out",
        },
        {
          note: "AC2 · AC5: mixed, all-invalid-citations and provider-failure VerdictSets, plus the prompt, byte for byte",
          label: "tests/review/test_golden.py",
          body: "golden/mixed.json · golden/all_invalid_citations.json · golden/provider_failure.json · golden/mixed_prompt.txt",
        },
        { label: `$ uv run ${PYTEST_ARGS.join(" ")}`, body: summary },
      ],
      1300,
    );
  });

  test("AC3 · AC5 · the golden mixed reply shows each verdict with the citations that checked out", async ({
    page,
  }) => {
    const sent = await mockRunner(page, fixtures.verdicts.mixed);
    await page.goto(baseURL);
    await caption(
      page,
      "AC3 · AC5 · Golden mixed reply: verdicts with checked citations; a skipped claim fails",
      CAPTION_MS,
    );
    const section = await review(page);
    const { head_sha: headSha } = fixtures.verdicts.mixed.verdicts;

    const c1 = claimItem(section, statement("c1"));
    await expect(c1.locator(".verdict-badge")).toHaveText(/Supported/);
    const citation = c1.getByRole("link", { name: /src\/upload\.py, lines 2–3/ });
    await expect(citation).toHaveAttribute(
      "href",
      `https://github.com/acme/shop/blob/${headSha}/src/upload.py#L2-L3`,
    );
    // The invented second citation was dropped by the validator and is reported, not shown.
    await expect(c1).toContainText("1 citation was left out");

    const c2 = claimItem(section, statement("c2"));
    await expect(c2.locator(".verdict-badge")).toHaveText(/Contradicted/);
    await expect(c2.locator(".citations")).toContainText("CI check tests: failure");

    const c3 = claimItem(section, statement("c3"));
    await expect(c3.locator(".verdict-badge")).toHaveText(/Insufficient evidence/);
    await expect(c3.getByRole("heading", { name: "Evidence" })).toHaveCount(0);

    const c4 = claimItem(section, statement("c4"));
    await expect(c4.locator(".verdict-badge")).toHaveText(/Analysis failed/);
    await expect(c4).toContainText("The model didn't return an assessment for this claim.");

    await expect(section.getByRole("alert")).toHaveCount(0);
    await expect(section.getByText("Checked by Fake model, using fake-1.")).toBeVisible();

    const verdictsRequest = sent.find((request) => request.url().endsWith("/api/verdicts"));
    expect(verdictsRequest?.postDataJSON()).toEqual({
      pr_url: fixtures.snapshot.html_url,
      claims: fixtures.claims.claims.claims,
      provider: "fake",
    });

    await c1.scrollIntoViewIfNeeded();
    await beat(page, 2000);
    await c4.scrollIntoViewIfNeeded();
    await beat(page, 2000);
  });

  test("AC4 · a provider failure marks every claim Analysis failed and says why, with no verdict", async ({
    page,
  }) => {
    await mockRunner(page, fixtures.verdicts.provider_failure);
    await page.goto(baseURL);
    await caption(
      page,
      "AC4 · Provider failure: every claim is Analysis failed, the reason shown first",
      CAPTION_MS,
    );
    const section = await review(page);
    const [note] = fixtures.verdicts.provider_failure.verdicts.notes;

    const alert = section.getByRole("alert");
    await expect(alert).toHaveText(note ?? "missing note");
    // The app's error alert: red rule on the left (--fail), above everything else in the section.
    await expect(alert).toHaveClass("error");
    await expect(alert).toHaveCSS("border-left-color", "rgb(198, 40, 40)");
    const claims = section.locator("li.claim");
    await expect(claims).toHaveCount(4);
    const alertBox = await alert.boundingBox();
    const firstClaimBox = await claims.first().boundingBox();
    expect(alertBox && firstClaimBox && alertBox.y < firstClaimBox.y).toBe(true);

    for (const item of await claims.all()) {
      await expect(item.locator(".verdict-badge")).toHaveText(/Analysis failed/);
      await expect(item).toContainText(
        "The model provider failed before it assessed this claim, so it has no verdict.",
      );
      await expect(item.getByRole("link")).toHaveCount(0);
    }
    await expect(section.getByText(/Supported|Contradicted|Insufficient evidence/)).toHaveCount(0);
    await expect(section.getByRole("heading", { name: "Evidence" })).toHaveCount(0);
    await expect(section.getByText(/Each verdict covers/)).toHaveCount(0);
    await expect(section.getByText(/Checked by/)).toHaveCount(0);
    await expect(page.getByRole("status")).toContainText("They couldn't be checked.");

    await alert.scrollIntoViewIfNeeded();
    await beat(page, 2500);
    await claims.last().scrollIntoViewIfNeeded();
    await beat(page, 1500);
  });
});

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

async function stopServer(child: ChildProcess | undefined): Promise<void> {
  if (!child?.pid || child.exitCode !== null) return;
  if (process.platform === "win32") {
    // /T also stops esbuild, which Vite starts as a child process.
    await run("taskkill", ["/PID", String(child.pid), "/T", "/F"]).catch(() => undefined);
  } else {
    child.kill("SIGTERM");
  }
}
