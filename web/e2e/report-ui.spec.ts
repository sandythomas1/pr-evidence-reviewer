/**
 * Claim-by-claim report UI (#26), one test per acceptance criterion, against the real app.
 *
 * `beforeAll` builds the web UI into a folder made here with `fs.mkdtemp` (removed in `afterAll`), then
 * starts `e2e/fixtures/report_ui_demo.py serve <dir> <port> <dist>`: `create_app` + uvicorn serving that
 * build at the runner's own origin, as `prev serve` does, with a fake GitHub, a fake archive and a fake
 * provider passed in as constructor arguments. The page talks to the real /api/reviews job API: start,
 * poll, cancel. All data is seeded (acme/shop #7); no real GitHub or model provider is called.
 *
 * The seeded review gives a mixed result (supported, contradicted, insufficient evidence), citations to
 * the diff and a CI check, one citation the validator drops, and a gap at every level. The fake provider
 * waits before answering; `pace()` slows a review down when a test needs to watch or stop it.
 */
import { execFile, spawn, type ChildProcess } from "node:child_process";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import path from "node:path";
import { promisify } from "node:util";
import { expect, test, type Locator, type Page } from "@playwright/test";
import type { ReviewJob } from "../src/types";
import { beat, caption, DEMO } from "./support/pr-demo";

const run = promisify(execFile);
const WEB_ROOT = path.resolve(import.meta.dirname, "..");
const REPO_ROOT = path.resolve(WEB_ROOT, "..");
const DRIVER = "web/e2e/fixtures/report_ui_demo.py";
const VITE = path.join(WEB_ROOT, "node_modules", "vite", "bin", "vite.js");
const SCREENSHOTS = path.join(REPO_ROOT, "specs", "report-ui", "screenshots");
const PR_URL = "https://github.com/acme/shop/pull/7";
const COMMIT = /^[0-9a-f]{40}$/;
const NEW_TAB = " (opens GitHub in a new tab)";
const DROPPED =
  "1 citation was left out because it couldn't be confirmed against the code or CI checks at this commit.";
const STEPS = [
  "Fetch the pull request",
  "Find the claims",
  "Gather the evidence",
  "Check each claim",
];
const CLAIMS = {
  idempotent: {
    statement: "Repeating a refund doesn't refund the order twice.",
    quote: "Adds refund_once so refunds are idempotent.",
  },
  email: {
    statement: "A repeated refund doesn't send a second refund email.",
    quote: "The refund email is sent only once.",
  },
  tests: { statement: "Tests cover the repeated refund.", quote: "Covered by tests." },
};
// Demo pacing (only used under PR_DEMO=1): five criteria in about 30 s.
const CAPTION_MS = 500;

let dir = "";
let server: ChildProcess | undefined;
let baseURL = "";

test.describe.configure({ mode: "serial" });

/** How long the fake provider waits before each answer, in seconds. */
async function pace(seconds: { claims: number; assess: number } | null): Promise<void> {
  const file = path.join(dir, "pace.json");
  if (seconds === null) await rm(file, { force: true });
  else await writeFile(file, JSON.stringify(seconds), "utf8");
}

/** A screenshot of the page as a person sees it: the demo caption bar is left out. */
async function screenshot(page: Page, name: string): Promise<void> {
  if (!DEMO) return;
  // The page's CSP refuses an injected stylesheet (screenshot `style`), so the bar is hidden directly.
  const showCaption = (shown: boolean) =>
    page.evaluate(
      (display) => {
        const bar = document.getElementById("__pr_demo_caption__");
        if (bar) bar.style.display = display;
      },
      shown ? "" : "none",
    );
  await showCaption(false);
  await page.screenshot({ path: path.join(SCREENSHOTS, name) });
  await showCaption(true);
}

/** Opens the page, chooses the fake provider, and submits the seeded pull request with the mouse. */
async function startReview(page: Page): Promise<void> {
  await page.goto(baseURL);
  await expect(page.getByLabel("Model provider")).toHaveValue("fake");
  await page.getByLabel("Pull request link").fill(PR_URL);
  await page.getByRole("button", { name: "Review pull request" }).click();
}

/** Waits for the finished report and returns the job the page last read, with the reviewed commit. */
async function finishedReport(page: Page): Promise<{ job: ReviewJob; claims: Locator }> {
  const finished = page.waitForResponse(async (response) => {
    if (!/\/api\/reviews\/[0-9a-f]{32}$/.test(response.url())) return false;
    return ((await response.json()) as ReviewJob).status === "succeeded";
  });
  const job = (await (await finished).json()) as ReviewJob;
  const claims = page.getByRole("region", { name: "Claims (3)" });
  await expect(claims).toBeVisible();
  await expect(page.getByRole("button", { name: "Review pull request" })).toBeEnabled();
  return { job, claims };
}

function claim(claims: Locator, statement: string): Locator {
  return claims.getByRole("listitem").filter({ hasText: statement });
}

function commitOf(job: ReviewJob): string {
  const sha = job.report?.verdicts.head_sha ?? "";
  expect(sha).toMatch(COMMIT);
  return sha;
}

test.beforeAll(async () => {
  dir = await mkdtemp(path.join(tmpdir(), "prev-report-ui-"));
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
    stdio: ["ignore", "ignore", "ignore"],
  });
  await expect
    .poll(async () => (await fetch(`${baseURL}/api/health`).catch(() => null))?.status, {
      timeout: 30_000,
    })
    .toBe(200);
});

test.afterAll(async () => {
  await stopProcess(server);
  if (dir) await rm(dir, { recursive: true, force: true });
});

test.beforeEach(async () => {
  await pace(null);
});

test.describe("report-ui", () => {
  test("AC1 · each claim shows its quote, a verdict badge in words, the explanation and citations to GitHub at the reviewed commit", async ({
    page,
  }) => {
    await page.goto(baseURL);
    await caption(
      page,
      "AC1 · Each claim: quote, verdict in words, explanation, linked citations",
      CAPTION_MS,
    );
    await startReview(page);
    const { job, claims } = await finishedReport(page);
    const sha = commitOf(job);
    const blob = `https://github.com/acme/shop/blob/${sha}`;

    await expect(page.getByRole("region", { name: "Review summary" })).toContainText(
      "Of 3 claims: 1 supported, 1 contradicted, 1 insufficient evidence.",
    );

    const idempotent = claim(claims, CLAIMS.idempotent.statement);
    await expect(idempotent.getByRole("blockquote")).toHaveText(CLAIMS.idempotent.quote);
    await expect(idempotent.locator(".verdict-badge")).toHaveText("✓ Supported");
    await expect(idempotent).toContainText(
      "refund_once returns early when the order is already refunded",
    );
    const lines = idempotent.getByRole("link", { name: `src/refunds.py, lines 4–8${NEW_TAB}` });
    await expect(lines).toHaveAttribute("href", `${blob}/src/refunds.py#L4-L8`);
    await expect(lines).toHaveAttribute("target", "_blank");
    await expect(lines).toHaveAttribute("rel", "noreferrer");
    await expect(idempotent.getByRole("listitem").filter({ hasText: "CI check" })).toHaveText(
      "CI check test: passed",
    );

    const email = claim(claims, CLAIMS.email.statement);
    await expect(email.getByRole("blockquote")).toHaveText(CLAIMS.email.quote);
    await expect(email.locator(".verdict-badge")).toHaveText("✗ Contradicted");
    await expect(email).toContainText("send_refund_email runs before the already-refunded check");
    await expect(
      email.getByRole("link", { name: `src/refunds.py, lines 5–6${NEW_TAB}` }),
    ).toHaveAttribute("href", `${blob}/src/refunds.py#L5-L6`);

    const tests = claim(claims, CLAIMS.tests.statement);
    await expect(tests.getByRole("blockquote")).toHaveText(CLAIMS.tests.quote);
    await expect(tests.locator(".verdict-badge")).toHaveText("? Insufficient evidence");
    await expect(tests).toContainText("it doesn't check that the second call changes nothing");
    await expect(
      tests.getByRole("link", { name: `tests/test_refunds.py, lines 1–2${NEW_TAB}` }),
    ).toHaveAttribute("href", `${blob}/tests/test_refunds.py#L1-L2`);
    await expect(tests.getByRole("heading", { name: "Missing tests" })).toBeVisible();

    await idempotent.scrollIntoViewIfNeeded();
    await beat(page, 900);
    await tests.scrollIntoViewIfNeeded();
    await beat(page, 300);
  });

  test("AC2 · evidence gaps, scope limitations and dropped citations are visible", async ({
    page,
  }) => {
    await page.goto(baseURL);
    await caption(
      page,
      "AC2 · What wasn't read or checked, and the citation that was dropped",
      CAPTION_MS,
    );
    await startReview(page);
    const { job, claims } = await finishedReport(page);
    const summary = page.getByRole("region", { name: "Review summary" });

    // Snapshot, claims and verdicts each list what they couldn't use.
    await expect(page.getByRole("region", { name: "Not inspected" })).toContainText(
      "GitHub listed 3 of 4 changed files; the rest weren't inspected.",
    );
    await expect(claims.getByRole("region", { name: "Not read" })).toContainText(
      /The description is [\d,]+ characters long\. Only the first 20,000 were read for claims\./,
    );
    await expect(claims.getByRole("region", { name: "Not checked" })).toContainText(
      "This pull request changes its own CI setup, so its CI checks may not be independent evidence.",
    );

    // The dropped citation: counted per claim and in the summary, never linked.
    const email = claim(claims, CLAIMS.email.statement);
    await expect(email.locator(".dropped-citations")).toHaveText(DROPPED);
    await expect(email.getByRole("link")).toHaveCount(1);
    await expect(claims.locator('a[href*="#L40"]')).toHaveCount(0);
    await expect(summary).toContainText(`Across all claims, ${DROPPED}`);
    for (const other of [CLAIMS.idempotent, CLAIMS.tests]) {
      await expect(claim(claims, other.statement).locator(".dropped-citations")).toHaveCount(0);
    }
    expect(job.report?.verdicts.dropped_citations).toBe(1);

    // What was inspected, so anything not listed reads as not used.
    const sha = commitOf(job);
    const inspected = summary.locator("dl.inspected");
    await expect(inspected).toContainText(`acme/shop #7 at ${sha.slice(0, 7)}`);
    await expect(inspected).toContainText("Changed files4");
    await expect(inspected).toContainText("Review typeStandard review");
    await expect(inspected).toContainText("ModelFake model, using fake-1");
    await expect(inspected).toContainText(
      `Evidence ID${job.report?.verdicts.packet_hash?.slice(0, 12) ?? "missing"}`,
    );

    await page.getByRole("region", { name: "Not inspected" }).scrollIntoViewIfNeeded();
    await beat(page, 500);
    await email.scrollIntoViewIfNeeded();
    await beat(page, 900);
    await screenshot(page, "claim-citations-dropped.png");
  });

  test("AC3 · every report shows 'You decide' and 'What this can't tell you'", async ({ page }) => {
    await page.goto(baseURL);
    await caption(
      page,
      "AC3 · Every report: a human decides, and what this can't tell you",
      CAPTION_MS,
    );
    await startReview(page);
    await finishedReport(page);
    const summary = page.getByRole("region", { name: "Review summary" });

    await expect(summary.getByRole("heading", { name: "You decide", level: 3 })).toBeVisible();
    await expect(summary).toContainText(
      "This report doesn't approve or reject the pull request. You make that decision.",
    );
    const limits = summary.getByRole("heading", { name: "What this can't tell you", level: 3 });
    await expect(limits).toBeVisible();
    await expect(summary.getByRole("listitem")).toHaveText([
      "Reading code can't prove how it runs.",
      "A test isn't proof that it ran.",
      "This tool never runs the pull request's code.",
      "Only the evidence described under “What was inspected” was used. Anything under “Not inspected”, “Not read” or “Not checked” wasn't.",
    ]);
    // The boundary is part of the report itself, not only the page's opening line.
    await expect(page.locator(".lede")).toContainText("You make the approval decision.");

    await summary.scrollIntoViewIfNeeded();
    await beat(page, 800);
    await screenshot(page, "report-summary.png");
  });

  test("AC4 · while a review runs, each step shows its state and counts; Cancel stops it", async ({
    page,
  }) => {
    await pace({ claims: 1.8, assess: 8 });
    await page.goto(baseURL);
    await caption(page, "AC4 · Live progress, step by step, and Cancel review", CAPTION_MS);
    await startReview(page);
    const progress = page.getByRole("region", { name: "Review progress" });
    const steps = progress.getByRole("listitem");
    await expect(progress.locator("ol")).toHaveCount(1);
    await expect(steps).toHaveCount(4);
    // The four steps, in order, in domain language.
    await expect(steps.locator(".step-name")).toHaveText(STEPS);

    await expect(steps).toHaveText([
      /Fetch the pull request: Done$/,
      /Find the claims: In progress$/,
      /Gather the evidence: Waiting$/,
      /Check each claim: Waiting$/,
    ]);
    // The form stays disabled while the review runs.
    await expect(page.getByRole("button", { name: "Reviewing…" })).toBeDisabled();
    await expect(page.getByLabel("Model provider")).toBeDisabled();
    await beat(page, 400);

    await expect(steps).toHaveText([
      /Fetch the pull request: Done$/,
      /Find the claims: Done$/,
      /Gather the evidence: Done$/,
      /Check each claim: In progress \(0 of 3 claims checked\)$/,
    ]);
    await beat(page, 500);
    await screenshot(page, "progress-mid-review.png");

    await progress.getByRole("button", { name: "Cancel review" }).click();
    await expect(progress).toContainText("Review cancelled.");
    await expect(page.getByRole("status")).toHaveText("Review cancelled.");
    await expect(steps.last()).toHaveText(/Check each claim: Skipped/);
    await expect(progress.getByRole("button", { name: "Cancel review" })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Review pull request" })).toBeEnabled();
    await expect(page.getByLabel("Model provider")).toBeEnabled();
    await expect(page.getByRole("region", { name: /^Claims/ })).toHaveCount(0);
    await beat(page, 600);
    await screenshot(page, "cancelled.png");
  });

  test("AC5 · accessible: keyboard use, polite live updates, text states and a sensible heading outline", async ({
    page,
  }) => {
    await pace({ claims: 1.2, assess: 1.8 });
    await page.goto(baseURL);
    await caption(page, "AC5 · Keyboard only, screen-reader updates, states in words", CAPTION_MS);
    await expect(page.getByLabel("Model provider")).toHaveValue("fake");

    // Keyboard only: the two page buttons come first, then the link field; Enter submits.
    const pages = page.getByRole("navigation", { name: "Pages" });
    await page.keyboard.press("Tab");
    await expect(pages.getByRole("button", { name: "New review" })).toBeFocused();
    await page.keyboard.press("Tab");
    await expect(pages.getByRole("button", { name: "Saved reviews" })).toBeFocused();
    await page.keyboard.press("Tab");
    await expect(page.getByLabel("Pull request link")).toBeFocused();
    await page.keyboard.type(PR_URL);
    await page.keyboard.press("Enter");

    const status = page.getByRole("status");
    await expect(status).toHaveAttribute("aria-live", "polite");
    await expect(status).toHaveText("In progress: Find the claims.");
    const progress = page.getByRole("region", { name: "Review progress" });
    await expect(progress).toMatchAriaSnapshot(`
      - heading "Review progress" [level=2]
      - paragraph: "acme/shop #7"
      - list:
        - listitem: "Fetch the pull request: Done"
        - listitem: "Find the claims: In progress"
        - listitem: "Gather the evidence: Waiting"
        - listitem: "Check each claim: Waiting"
      - button "Cancel review"
    `);

    // Cancel is a real button, the next stop after the link field (the busy controls are skipped).
    await page.keyboard.press("Tab");
    const cancel = progress.getByRole("button", { name: "Cancel review" });
    await expect(cancel).toBeFocused();
    // A poll that changes the step is announced once, and doesn't take focus away.
    await expect(status).toHaveText("In progress: Check each claim.");
    await expect(cancel).toBeFocused();
    await beat(page, 400);

    await expect(status).toHaveText(
      "Review of acme/shop #7 finished. Of 3 claims: 1 supported, 1 contradicted, 1 insufficient evidence.",
    );
    // Cancel had focus and went away with the finished review: focus lands on the summary.
    await expect(page.getByRole("heading", { name: "Review summary", level: 2 })).toBeFocused();
    const claims = page.getByRole("region", { name: "Claims (3)" });
    await expect(claims).toBeVisible();

    // Heading levels never skip one going down (h1 → h2 → h3 → h4).
    const levels = await page
      .getByRole("heading")
      .evaluateAll((headings) => headings.map((heading) => Number(heading.tagName.slice(1))));
    expect(levels[0]).toBe(1);
    levels.forEach((level, index) => {
      if (index > 0) expect(level - (levels[index - 1] ?? level)).toBeLessThanOrEqual(1);
    });

    // Verdicts and citations are words, not colour: every badge names its verdict, every link
    // names its file, lines and that it opens GitHub.
    await expect(claims.locator(".verdict-badge")).toHaveText([
      /Supported$/,
      /Contradicted$/,
      /Insufficient evidence$/,
    ]);
    const links = claims.getByRole("link");
    await expect(links).toHaveCount(3);
    for (const link of await links.all()) {
      await expect(link).toHaveAccessibleName(/^\S+, lines? [\d–]+ \(opens GitHub in a new tab\)$/);
    }
    await claims.getByRole("heading", { name: "Claims (3)" }).scrollIntoViewIfNeeded();
    await beat(page, 500);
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
