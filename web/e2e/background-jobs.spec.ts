/**
 * Background review jobs (#25): an API transcript against the real `prev` app.
 *
 * `e2e/fixtures/background_jobs_demo.py` starts `create_app` + uvicorn on a free loopback port with a
 * fake GitHub, a fake archive and a slow fake provider, so no real provider or GitHub is called. Every
 * test makes real HTTP calls, asserts on them, and shows that same output under PR_DEMO=1.
 */
import { execFile, spawn, type ChildProcess } from "node:child_process";
import { mkdtemp, rm } from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import path from "node:path";
import { promisify } from "node:util";
import { expect, test, type APIRequestContext, type APIResponse } from "@playwright/test";
import { caption, showTranscript, type TranscriptEntry } from "./support/pr-demo";

const run = promisify(execFile);
const REPO_ROOT = path.resolve(import.meta.dirname, "..", "..");
const DRIVER = "web/e2e/fixtures/background_jobs_demo.py";
const PR_URL = "https://github.com/acme/shop/pull/7";
const WRITE = { "X-Requested-With": "prev" };
const TERMINAL = new Set(["succeeded", "failed", "cancelled"]);
const STEP_MS = 1100;

interface Step {
  name: string;
  status: string;
  done?: number | null;
  total?: number | null;
}
interface JobView {
  id: string;
  status: string;
  steps: Step[];
  error: unknown;
  report: unknown;
}

let dir = "";
let server: ChildProcess | undefined;
let api: APIRequestContext;
let baseURL = "";

function stepLine(view: JobView): string {
  return view.steps
    .map((step) => {
      const count = step.total ? ` ${String(step.done ?? 0)}/${String(step.total)}` : "";
      return `  ${step.name.padEnd(16)} ${step.status}${count}`;
    })
    .join("\n");
}

function summary(view: JobView): string {
  const report = view.report ? "present" : "null";
  return `{ id: ${view.id}, status: ${view.status}, report: ${report} }\n${stepLine(view)}`;
}

async function shown(response: APIResponse): Promise<string> {
  return `HTTP ${String(response.status())}\n${JSON.stringify(await response.json())}`;
}

function start(headers: Record<string, string> = WRITE): Promise<APIResponse> {
  return api.post("/api/reviews", { data: { pr_url: PR_URL }, headers });
}

async function view(id: string): Promise<JobView> {
  const response = await api.get(`/api/reviews/${id}`);
  expect(response.status()).toBe(200);
  return (await response.json()) as JobView;
}

test.describe.configure({ mode: "serial" });

test.describe("Background review jobs (#25)", () => {
  test.beforeAll(async ({ playwright }) => {
    dir = await mkdtemp(path.join(tmpdir(), "prev-background-jobs-"));
    const port = await freePort();
    baseURL = `http://127.0.0.1:${String(port)}`;
    server = spawn("uv", ["run", "python", DRIVER, "serve", dir, String(port)], {
      cwd: REPO_ROOT,
      env: { ...process.env, PYTHONPATH: REPO_ROOT, PYTHONUNBUFFERED: "1" },
      stdio: ["ignore", "ignore", "ignore"],
    });
    api = await playwright.request.newContext({ baseURL });
    await expect
      .poll(async () => (await api.get("/api/health").catch(() => null))?.status(), {
        timeout: 30_000,
      })
      .toBe(200);
  });

  test.afterAll(async () => {
    await api.dispose();
    await stopProcess(server);
    if (dir) await rm(dir, { recursive: true, force: true });
  });

  test("AC1 · POST starts a job (202 + id); GET shows each step advance to a report", async ({
    page,
  }) => {
    await caption(page, "AC1 · start a review in the background, then poll its progress");
    const started = await start();
    expect(started.status()).toBe(202);
    const first = (await started.json()) as JobView;
    expect(first.id).toMatch(/^[0-9a-f]{32}$/);
    expect(started.headers()["location"]).toBe(`/api/reviews/${first.id}`);
    const entries: TranscriptEntry[] = [
      {
        label: "POST /api/reviews  { pr_url: .../acme/shop/pull/7 }",
        body: `HTTP 202  Location: /api/reviews/${first.id}\n${summary(first)}`,
        note: "AC1 · 202 Accepted with the job id",
      },
    ];

    const seen = new Set<string>();
    let latest = first;
    const deadline = Date.now() + 20_000;
    while (!TERMINAL.has(latest.status) && Date.now() < deadline) {
      latest = await view(first.id);
      const key = latest.status + stepLine(latest);
      if (!seen.has(key)) {
        seen.add(key);
        entries.push({
          label: `GET /api/reviews/${first.id}`,
          body: `HTTP 200\n${summary(latest)}`,
        });
      }
      await new Promise((resolve) => setTimeout(resolve, 150));
    }
    expect(latest.status).toBe("succeeded");
    expect(latest.steps.map((step) => step.status)).toEqual(["done", "done", "done", "done"]);
    expect(latest.report).not.toBeNull();
    expect(seen.size).toBeGreaterThanOrEqual(3);
    const polled = entries[1];
    if (polled) polled.note = "AC1 · polling shows the steps advancing";
    await showTranscript(page, "Start and poll a background review", entries.slice(-5), STEP_MS);
  });

  test("AC2 · one job per PR head (409 + same id), and DELETE cancels it", async ({ page }) => {
    await caption(page, "AC2 · one job per pull request; cancel a running job");
    const started = await start();
    expect(started.status()).toBe(202);
    const id = ((await started.json()) as JobView).id;

    const again = await start();
    expect(again.status()).toBe(409);
    const conflict = (await again.json()) as { job_id: string; error: { code: string } };
    expect(conflict.job_id).toBe(id);
    expect(conflict.error.code).toBe("review_in_progress");

    const cancel = await api.delete(`/api/reviews/${id}`, { headers: WRITE });
    expect(cancel.status()).toBe(200);
    let final = (await cancel.json()) as JobView;
    const deadline = Date.now() + 10_000;
    while (final.status !== "cancelled" && Date.now() < deadline) final = await view(id);
    expect(final.status).toBe("cancelled");

    await showTranscript(
      page,
      "Dedupe and cancel",
      [
        {
          label: "POST /api/reviews  (same PR)",
          body: `HTTP 202\n{ id: ${id} }`,
          note: "AC2 · first start",
        },
        {
          label: "POST /api/reviews  (same PR again)",
          body: await shown(again),
          note: "AC2 · 409 with the same id",
        },
        {
          label: `DELETE /api/reviews/${id}`,
          body: `HTTP 200\n${summary(final)}`,
          note: "AC2 · cancelled",
        },
      ],
      STEP_MS,
    );
  });

  test("Guards · unknown id is 404; a foreign Origin is refused with 403", async ({ page }) => {
    await caption(page, "Guards · unknown id → 404, cross-site start → 403");
    const unknown = await api.get(`/api/reviews/${"0".repeat(32)}`);
    expect(unknown.status()).toBe(404);
    expect(unknown.headers()["cache-control"]).toContain("no-store");

    const foreign = await start({ ...WRITE, Origin: "https://evil.example" });
    expect(foreign.status()).toBe(403);

    await showTranscript(
      page,
      "Not found and cross-site refusal",
      [
        {
          label: `GET /api/reviews/${"0".repeat(32)}`,
          body: await shown(unknown),
          note: "404 · unknown id",
        },
        {
          label: "POST /api/reviews  Origin: https://evil.example",
          body: await shown(foreign),
          note: "403 · foreign Origin refused, nothing started",
        },
      ],
      STEP_MS,
    );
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
