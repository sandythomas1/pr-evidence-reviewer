/**
 * Local review history (#27), one test per acceptance criterion, against the real app.
 *
 * `beforeAll` builds the web UI into a folder made here with `fs.mkdtemp` (removed in `afterAll`), then
 * starts two runners with `e2e/fixtures/review_history_demo.py serve <dir> <port> <dist>`: `create_app`
 * + uvicorn serving that build, with a fake GitHub, a fake archive and a paced fake provider (the
 * seeded acme/shop #7 from the report-ui demo). Reviews are saved to `<dir>/data/history/history.sqlite3`.
 *
 * - `main` is the runner most tests use. AC1 stops and restarts it on the same data dir.
 * - `newer` has a history database whose `user_version` was set past this runner's (start, stop,
 *   `set-version 99`, start again, all before any test), so saved reviews are unavailable there.
 *
 * `<dir>/head.json` moves the pull request's head (`{"sha": …}`) or makes GitHub fail (`{"fail": true}`).
 * No real GitHub or model provider is called.
 */
import { execFile, spawn, type ChildProcess } from "node:child_process";
import { mkdir, mkdtemp, rm, stat, writeFile } from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import path from "node:path";
import { promisify } from "node:util";
import { expect, test, type Dialog, type Locator, type Page } from "@playwright/test";
import type { HistoryPage, ReviewJob } from "../src/types";
import { beat, caption, DEMO } from "./support/pr-demo";

const run = promisify(execFile);
const WEB_ROOT = path.resolve(import.meta.dirname, "..");
const REPO_ROOT = path.resolve(WEB_ROOT, "..");
const DRIVER = "web/e2e/fixtures/review_history_demo.py";
const VITE = path.join(WEB_ROOT, "node_modules", "vite", "bin", "vite.js");
const SCREENSHOTS = path.join(REPO_ROOT, "specs", "review-history", "screenshots");
const PR_URL = "https://github.com/acme/shop/pull/7";
const STORED_HEAD = "a".repeat(40);
const MOVED_HEAD = "b".repeat(40);
const ITEM_TITLE = "acme/shop #7: Make refunds idempotent";
const COUNTS = "Of 3 claims: 1 supported, 1 contradicted, 1 insufficient evidence";
// For example "Dec 7, 2026, 3:45 AM" (en-US, the browser's default locale here).
const DATE = String.raw`[A-Z][a-z]{2} \d{1,2}, \d{4}, \d{1,2}:\d{2}\s[AP]M`;
const NEW_COMMITS = "This pull request has new commits since this review.";
const NO_NEW_COMMITS = "No new commits since this review.";
const HEAD_FAILED = "Couldn't check GitHub for new commits. The saved review is still shown below.";
const TOO_NEW =
  "Saved reviews can't be shown because a newer version of the reviewer saved them. Update the reviewer to see them. You can still run new reviews, but they won't be saved until you update.";
const CONFIRM_DELETE = "Delete this saved review? This can't be undone.";
// Demo pacing (only used under PR_DEMO=1).
const CAPTION_MS = 500;

interface Runner {
  dir: string;
  url: string;
  port: number;
  process?: ChildProcess;
}

let root = "";
let dist = "";
const main: Runner = { dir: "", url: "", port: 0 };
const newer: Runner = { dir: "", url: "", port: 0 };

test.describe.configure({ mode: "serial" });

/** Makes GitHub report a different head for the seeded pull request, fail, or (null) the seeded head. */
async function githubHead(value: { sha: string } | { fail: true } | null): Promise<void> {
  const file = path.join(main.dir, "head.json");
  if (value === null) await rm(file, { force: true });
  else await writeFile(file, JSON.stringify(value), "utf8");
}

async function startRunner(runner: Runner): Promise<void> {
  runner.process = spawn(
    "uv",
    ["run", "python", DRIVER, "serve", runner.dir, String(runner.port), dist],
    {
      cwd: REPO_ROOT,
      env: { ...process.env, PYTHONPATH: REPO_ROOT, PYTHONUNBUFFERED: "1" },
      stdio: ["ignore", "ignore", "ignore"],
    },
  );
  await expect
    .poll(async () => (await fetch(`${runner.url}/api/health`).catch(() => null))?.status, {
      timeout: 30_000,
    })
    .toBe(200);
}

async function stopRunner(runner: Runner): Promise<void> {
  await stopProcess(runner.process);
  runner.process = undefined;
}

async function setVersion(runner: Runner, version: string): Promise<void> {
  await run("uv", ["run", "python", DRIVER, "set-version", runner.dir, version], {
    cwd: REPO_ROOT,
    env: { ...process.env, PYTHONPATH: REPO_ROOT },
    timeout: 60_000,
  });
}

async function makeRunner(runner: Runner, name: string): Promise<void> {
  runner.dir = path.join(root, name);
  await mkdir(runner.dir);
  runner.port = await freePort();
  runner.url = `http://127.0.0.1:${String(runner.port)}`;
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

/** Waits for the review the page is following to succeed, and returns that job. */
function reviewFinished(page: Page): Promise<ReviewJob> {
  return page
    .waitForResponse(async (response) => {
      if (!/\/api\/reviews\/[0-9a-f]{32}$/.test(response.url())) return false;
      return ((await response.json()) as ReviewJob).status === "succeeded";
    })
    .then(async (response) => (await response.json()) as ReviewJob);
}

/** Submits the seeded pull request on the New review page and waits for its report. */
async function review(page: Page): Promise<ReviewJob> {
  await expect(page.getByLabel("Model provider")).toHaveValue("fake");
  await page.getByLabel("Pull request link").fill(PR_URL);
  const finished = reviewFinished(page);
  await page.getByRole("button", { name: "Review pull request" }).click();
  const job = await finished;
  await expect(page.getByRole("region", { name: "Claims (3)" })).toBeVisible();
  return job;
}

function nav(page: Page, name: "New review" | "Saved reviews"): Locator {
  return page.getByRole("navigation", { name: "Pages" }).getByRole("button", { name });
}

function savedList(page: Page): Locator {
  return page.getByRole("list", { name: "Saved reviews" }).getByRole("listitem");
}

async function savedIds(runner: Runner): Promise<string[]> {
  const response = await fetch(`${runner.url}/api/history`);
  expect(response.status).toBe(200);
  return ((await response.json()) as HistoryPage).items.map((item) => item.id);
}

/** Opens the newest saved review and returns its id, read from the page's own request. */
async function openNewest(page: Page): Promise<string> {
  const opened = page.waitForResponse((response) =>
    /\/api\/history\/[0-9a-f]{32}$/.test(response.url()),
  );
  await savedList(page).first().getByRole("button").click();
  const id = (await opened).url().split("/").pop() ?? "";
  await expect(page.getByRole("region", { name: "Claims (3)" })).toBeVisible();
  return id;
}

function savedLabel(page: Page, sha: string): Locator {
  return page.getByRole("heading", {
    level: 2,
    name: new RegExp(`^Saved review of acme/shop #7 from ${DATE}, at commit ${sha.slice(0, 7)}$`),
  });
}

test.beforeAll(async () => {
  test.setTimeout(240_000);
  root = await mkdtemp(path.join(tmpdir(), "prev-review-history-"));
  dist = path.join(root, "dist");
  // The production build of the code under test, in a folder of its own: web/dist is never touched.
  await run(process.execPath, [VITE, "build", "--outDir", dist, "--emptyOutDir"], {
    cwd: WEB_ROOT,
    timeout: 120_000,
  });
  await makeRunner(main, "main");
  await makeRunner(newer, "newer");
  // The newer runner creates its database, then it is marked as written by a newer reviewer.
  await Promise.all([startRunner(main), startRunner(newer)]);
  await stopRunner(newer);
  await setVersion(newer, "99");
  await startRunner(newer);
});

test.afterAll(async () => {
  await stopRunner(main);
  await stopRunner(newer);
  if (root) await rm(root, { recursive: true, force: true });
});

test.beforeEach(async () => {
  await githubHead(null);
});

test.describe("review-history", () => {
  test("AC1 · finished reviews are saved in SQLite in the data dir and survive a restart; a newer database leaves new reviews working", async ({
    page,
  }) => {
    await page.goto(main.url);
    await caption(page, "AC1 · Every finished review is saved on this machine", CAPTION_MS);
    const job = await review(page);
    const database = path.join(main.dir, "data", "history", "history.sqlite3");
    expect((await stat(database)).isFile()).toBe(true);
    expect(await savedIds(main)).toContain(job.id);

    // A restart on the same data dir keeps it.
    await caption(page, "AC1 · Restart the runner: the saved review is still there", 200);
    await stopRunner(main);
    await startRunner(main);
    await page.goto(main.url);
    await nav(page, "Saved reviews").click();
    await expect(savedList(page)).toHaveCount(1);
    await expect(savedList(page).first()).toContainText(ITEM_TITLE);
    expect(await savedIds(main)).toEqual([job.id]);
    await beat(page, 600);

    // A database from a newer reviewer is left alone: saved reviews are unavailable, reviews still run.
    await page.goto(newer.url);
    await caption(
      page,
      "AC1 · Database from a newer version: history off, reviews still work",
      200,
    );
    await nav(page, "Saved reviews").click();
    await expect(page.getByRole("alert")).toHaveText(TOO_NEW);
    expect((await fetch(`${newer.url}/api/history`)).status).toBe(503);
    await beat(page, 700);
    await screenshot(page, "ac1-newer-database.png");
    await nav(page, "New review").click();
    const unsaved = await review(page);
    expect(unsaved.status).toBe("succeeded");
    await beat(page, 400);
  });

  test("AC2 · Saved reviews lists past reviews with PR, title, date and counts, and opens a stored report", async ({
    page,
  }) => {
    await page.goto(main.url);
    await caption(page, "AC2 · Saved reviews: list past reviews and open one", CAPTION_MS);
    const job = await review(page);
    await nav(page, "Saved reviews").click();
    await expect(page.getByRole("heading", { name: "Saved reviews", level: 2 })).toBeVisible();

    // Newest first: the review just finished, then the one from AC1.
    const items = savedList(page);
    await expect(items).toHaveCount(2);
    await expect(items.first()).toHaveText(
      new RegExp(`^${ITEM_TITLE}, ${DATE}, at commit ${STORED_HEAD.slice(0, 7)}\\. ${COUNTS}$`),
    );
    expect((await savedIds(main))[0]).toBe(job.id);
    await beat(page, 600);
    await screenshot(page, "ac2-saved-list.png");

    const id = await openNewest(page);
    expect(id).toBe(job.id);
    await expect(savedLabel(page, STORED_HEAD)).toBeVisible();
    await expect(savedLabel(page, STORED_HEAD).locator("code")).toHaveAttribute(
      "title",
      STORED_HEAD,
    );
    const claims = page.getByRole("region", { name: "Claims (3)" });
    for (const statement of [
      "Repeating a refund doesn't refund the order twice.",
      "A repeated refund doesn't send a second refund email.",
      "Tests cover the repeated refund.",
    ]) {
      await expect(claims.getByRole("listitem").filter({ hasText: statement })).toHaveCount(1);
    }
    await expect(page.getByRole("region", { name: "Review summary" })).toContainText(
      "Of 3 claims: 1 supported, 1 contradicted, 1 insufficient evidence.",
    );
    await beat(page, 800);
    await screenshot(page, "ac2-opened-saved-review.png");

    // The Saved reviews button leads back to the list from an open saved review.
    await nav(page, "Saved reviews").click();
    await expect(savedLabel(page, STORED_HEAD)).toHaveCount(0);
    await expect(items).toHaveCount(2);
  });

  test("AC3 · the page says whether the PR has new commits, and 'Review again' starts a new review", async ({
    page,
  }) => {
    await page.goto(main.url);
    await caption(page, "AC3 · Has the pull request moved since this review?", CAPTION_MS);
    await nav(page, "Saved reviews").click();
    await openNewest(page);
    await expect(page.getByText(NO_NEW_COMMITS)).toBeVisible();
    await expect(page.getByText(NO_NEW_COMMITS)).toHaveAttribute("aria-live", "polite");
    await beat(page, 500);

    // New commits on GitHub: reopening the saved review says so.
    await githubHead({ sha: MOVED_HEAD });
    await page.getByRole("button", { name: "Back to saved reviews" }).click();
    // Back lands on the saved review just left.
    await expect(savedList(page).first().getByRole("button")).toBeFocused();
    await openNewest(page);
    await expect(page.getByText(NEW_COMMITS)).toBeVisible();
    await expect(savedLabel(page, STORED_HEAD)).toBeVisible();
    await beat(page, 700);
    await screenshot(page, "ac3-new-commits.png");

    // Review again: a new review of the same pull request, at its new head, with live progress.
    await caption(page, "AC3 · Review again reviews the new commits", 200);
    const finished = reviewFinished(page);
    await page.getByRole("button", { name: "Review again" }).click();
    await expect(page.getByRole("region", { name: "Review progress" })).toBeVisible();
    // The link field shows the pull request being reviewed again, and has focus.
    await expect(page.getByLabel("Pull request link")).toHaveValue(PR_URL);
    await expect(page.getByLabel("Pull request link")).toBeFocused();
    await expect(page.getByRole("region", { name: "Review progress" })).toContainText(
      "acme/shop #7",
    );
    const job = await finished;
    expect(job.report?.verdicts.head_sha).toBe(MOVED_HEAD);
    await expect(page.getByRole("region", { name: "Claims (3)" })).toBeVisible();
    await expect(page.getByRole("region", { name: "Review summary" })).toContainText(
      MOVED_HEAD.slice(0, 7),
    );
    expect((await savedIds(main))[0]).toBe(job.id);
    await beat(page, 600);

    // GitHub failing doesn't block opening a saved report.
    await githubHead({ fail: true });
    await nav(page, "Saved reviews").click();
    await openNewest(page);
    await expect(page.getByText(HEAD_FAILED)).toBeVisible();
    await expect(savedLabel(page, MOVED_HEAD)).toBeVisible();
    await expect(page.getByRole("region", { name: "Claims (3)" })).toBeVisible();
    await beat(page, 500);
  });

  test("AC4 · a saved review can be deleted after a confirm, and stays gone", async ({ page }) => {
    let answer: "dismiss" | "accept" = "dismiss";
    const asked: string[] = [];
    page.on("dialog", (dialog: Dialog) => {
      asked.push(dialog.message());
      void (answer === "accept" ? dialog.accept() : dialog.dismiss());
    });
    await page.goto(main.url);
    await caption(page, "AC4 · Delete a saved review", CAPTION_MS);
    await nav(page, "Saved reviews").click();
    const before = await savedIds(main);
    await expect(savedList(page)).toHaveCount(before.length);
    const id = await openNewest(page);
    expect(id).toBe(before[0]);
    await screenshot(page, "ac4-before-delete.png");

    // Saying no to the confirm keeps it.
    const remove = page.getByRole("button", { name: "Delete this saved review" });
    await remove.click();
    expect(asked).toEqual([CONFIRM_DELETE]);
    await expect(remove).toBeVisible();
    expect(await savedIds(main)).toEqual(before);

    answer = "accept";
    await remove.click();
    expect(asked).toEqual([CONFIRM_DELETE, CONFIRM_DELETE]);
    await expect(page.getByText("Saved review deleted.")).toBeVisible();
    await expect(page.getByRole("heading", { name: "Saved reviews", level: 2 })).toBeFocused();
    await expect(savedList(page)).toHaveCount(before.length - 1);
    await beat(page, 700);
    await screenshot(page, "ac4-after-delete.png");

    // Gone for good: after a reload, and from the API.
    await page.reload();
    await nav(page, "Saved reviews").click();
    await expect(savedList(page)).toHaveCount(before.length - 1);
    expect(await savedIds(main)).toEqual(before.slice(1));
    expect((await fetch(`${main.url}/api/history/${id}`)).status).toBe(404);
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
