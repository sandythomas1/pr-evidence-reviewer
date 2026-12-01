/**
 * Structured logging with secret redaction (#9), one test per acceptance criterion.
 *
 * Every test drives the real runner: AC1–AC4 run the logging setup through
 * `e2e/fixtures/structured_logging_demo.py`, AC5 starts `prev serve` and sends it real requests. The
 * assertions run on the actual log output; under PR_DEMO=1 that same output is shown as a transcript.
 *
 * Fake secrets are built here at runtime from pieces, so no complete key shape sits in this file.
 */
import { execFile, spawn, type ChildProcess } from "node:child_process";
import { randomBytes } from "node:crypto";
import { createServer } from "node:net";
import path from "node:path";
import { promisify } from "node:util";
import { expect, test, type APIRequestContext } from "@playwright/test";
import { caption, showTranscript } from "./support/pr-demo";

const run = promisify(execFile);
const REPO_ROOT = path.resolve(import.meta.dirname, "..", "..");
const DRIVER = "web/e2e/fixtures/structured_logging_demo.py";
const REVIEW_ID_HEADER = "x-review-id";
// Demo pacing (only used under PR_DEMO=1): the five criteria have to fit in a 30 s GIF.
const CAPTION_MS = 1000;
const STEP_MS = 1300;

const FAKE_BODY = "FAKE0demo0".repeat(4);
const FAKE_SECRETS = {
  github_classic: ["gh", "p_"].join("") + FAKE_BODY,
  github_fine_grained: ["github", "_pat_"].join("") + "11FAKE0DEMO0_" + FAKE_BODY,
  anthropic: ["sk", "-ant-"].join("") + "api03-" + FAKE_BODY,
  openai: ["sk", "-proj-"].join("") + FAKE_BODY,
  google: ["AI", "za"].join("") + "Sy" + FAKE_BODY,
  bearer: "fake.jwt-" + FAKE_BODY,
  registered: "demo-opaque-" + randomBytes(10).toString("hex"),
};

type LogLine = Record<string, unknown> & {
  ts: string;
  level: string;
  logger: string;
  message: string;
  review_id: string | null;
};

interface DriverResult {
  lines: LogLine[];
  raw: string;
  facts: Record<string, unknown>;
}

async function drive(step: string): Promise<DriverResult> {
  const { stdout, stderr } = await run("uv", ["run", "python", DRIVER, step], {
    cwd: REPO_ROOT,
    env: { ...process.env, PREV_DEMO_SECRETS: JSON.stringify(FAKE_SECRETS) },
    timeout: 30_000,
  });
  const raw = stderr.trim();
  return {
    raw,
    lines: raw.split(/\r?\n/).map((line) => JSON.parse(line) as LogLine),
    facts: JSON.parse(stdout) as Record<string, unknown>,
  };
}

/** The real line, with a traceback cut to its last line so it fits on screen. */
function forDisplay(line: LogLine): string {
  if (typeof line.exc !== "string") return JSON.stringify(line);
  const last = line.exc.trim().split("\n").at(-1) ?? "";
  return JSON.stringify({ ...line, exc: `(traceback trimmed) ${last}` });
}

function command(step: string): string {
  return `$ uv run python ${DRIVER} ${step}`;
}

function checks(results: string[]): string {
  return results.map((result) => `✓ ${result}`).join("\n");
}

test.describe("structured-logging", () => {
  let observabilitySuite = "";

  // Runs before any page opens, so the recording doesn't show a blank screen while pytest works.
  test.beforeAll(async () => {
    observabilitySuite = await pytestSummary();
  });

  test("AC1 · logging is configured once and every line is JSON with level, logger, message and review id", async ({
    page,
  }) => {
    await caption(
      page,
      "AC1 · Logging is set up once; every line is JSON with a review id",
      CAPTION_MS,
    );
    const { lines, raw, facts } = await drive("ac1");

    expect(facts.root_handlers).toBe(1);
    expect(lines).toHaveLength(2);
    for (const line of lines) {
      expect(Object.keys(line)).toEqual(
        expect.arrayContaining(["ts", "level", "logger", "message", "review_id"]),
      );
      expect(line.ts).toMatch(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$/);
      expect(line.logger).toBe("prev.demo");
    }
    expect(lines[0]).toMatchObject({ level: "INFO", message: "Runner started", review_id: null });
    expect(lines[1]).toMatchObject({ review_id: "demo-review-0001", files_changed: 12 });

    await showTranscript(
      page,
      "Structured logging · AC1",
      [
        {
          note: "configure_logging() called twice, then two records",
          label: command("ac1"),
          body: raw,
        },
        {
          label: "checks on the real output",
          body: checks([
            `root handlers after two calls: ${String(facts.root_handlers)}`,
            "every line parses as JSON with ts (UTC), level, logger, message, review_id",
            "the line inside the review carries review_id demo-review-0001",
          ]),
        },
      ],
      STEP_MS,
    );
  });

  test("AC2 · token and key shapes and Authorization headers are masked, including in exception text", async ({
    page,
  }) => {
    await caption(
      page,
      "AC2 · Token, key and Authorization values are masked, even in tracebacks",
      CAPTION_MS,
    );
    const { lines, raw } = await drive("ac2");

    for (const secret of Object.values(FAKE_SECRETS)) {
      if (secret !== FAKE_SECRETS.registered) expect(raw).not.toContain(secret);
    }
    expect(raw).not.toContain("FAKE0demo0");
    expect(lines[0]?.message).toBe("gh request failed for token [REDACTED:github_token]");
    expect(lines[1]).toMatchObject({
      anthropic: "[REDACTED:anthropic_key]",
      openai: "[REDACTED:openai_key]",
      gemini: "[REDACTED:google_key]",
    });
    expect(lines[2]?.headers).toEqual({ Authorization: "Bearer [REDACTED:authorization]" });
    const exc = String(lines[3]?.exc);
    expect(exc).toContain("Traceback");
    expect(exc).toContain(
      "RuntimeError: 401 Unauthorized for [REDACTED:github_token]; " +
        "Authorization: token [REDACTED:authorization]",
    );

    await showTranscript(
      page,
      "Structured logging · AC2",
      [
        {
          note: "logged: gh classic + fine-grained tokens, Anthropic/OpenAI/Gemini keys, a Bearer header",
          label: command("ac2"),
          body: lines.map(forDisplay).join("\n"),
        },
        {
          label: "checks on the real output",
          body: checks([
            "none of the 6 fake secrets, nor their shared FAKE0demo0 body, appears on stderr",
            "masked in the message, the extra fields and the logger.exception traceback",
            "raw Authorization values read Bearer/token [REDACTED:authorization] (this overlay re-masks them as [redacted])",
          ]),
        },
      ],
      STEP_MS,
    );
  });

  test("AC3 · a secret registered at runtime is masked by value", async ({ page }) => {
    await caption(page, "AC3 · A secret registered at runtime is masked by its value", CAPTION_MS);
    const { lines, raw, facts } = await drive("ac3");

    expect(raw).not.toContain(FAKE_SECRETS.registered);
    expect(lines.map((line) => line.message)).toEqual([
      "Loaded API key [REDACTED:secret] from the key store",
    ]);
    expect(String(facts.short_value_refused)).toMatch(/too short to register/);

    await showTranscript(
      page,
      "Structured logging · AC3",
      [
        {
          note: "register_secret(<random opaque value>), then log it; register_secret('abc')",
          label: command("ac3"),
          body: raw,
        },
        {
          label: "checks on the real output",
          body: checks([
            "the registered value never reaches stderr",
            `a 3-character value is refused: ${String(facts.short_value_refused)}`,
          ]),
        },
      ],
      STEP_MS,
    );
  });

  test("AC4 · tests prove every pattern is masked and normal text is untouched", async ({
    page,
  }) => {
    await caption(
      page,
      "AC4 · Each pattern is tested; ordinary text passes through unchanged",
      CAPTION_MS,
    );
    const { lines, facts } = await drive("ac4");
    const summary = observabilitySuite;

    expect(lines.map((line) => line.message)).toEqual(facts.ordinary);
    expect(summary).toMatch(/^\d+ passed/);
    expect(summary).not.toMatch(/failed|error/);

    await showTranscript(
      page,
      "Structured logging · AC4",
      [
        {
          note: "PR URLs, SHAs, paths and words like task-/risk-/sky- are logged exactly as written",
          label: command("ac4"),
          body: lines.map((line) => line.message).join("\n"),
        },
        { label: `$ uv run ${PYTEST_ARGS.join(" ")}`, body: summary },
      ],
      STEP_MS,
    );
  });

  test.describe("against a running `prev serve`", () => {
    let server: ChildProcess | undefined;
    let baseURL = "";
    let serverLog = "";

    test.beforeAll(async ({ playwright }) => {
      const port = await freePort();
      baseURL = `http://127.0.0.1:${String(port)}`;
      server = spawn("uv", ["run", "prev", "serve", "--port", String(port)], {
        cwd: REPO_ROOT,
        env: { ...process.env, PYTHONUNBUFFERED: "1" },
        stdio: ["ignore", "ignore", "pipe"],
      });
      server.stderr?.setEncoding("utf8");
      server.stderr?.on("data", (chunk: string) => {
        serverLog += chunk;
      });
      const probe = await playwright.request.newContext({ baseURL });
      await expect
        .poll(async () => (await probe.get("/api/health").catch(() => null))?.status(), {
          timeout: 30_000,
        })
        .toBe(200);
      await probe.dispose();
    });

    test.afterAll(async () => {
      await stopServer(server);
    });

    test("AC5 · every log line for a request carries its review id, and X-Review-Id returns it", async ({
      page,
      playwright,
    }) => {
      await caption(
        page,
        "AC5 · Each request's log lines carry its review id, echoed in X-Review-Id",
      );
      const api: APIRequestContext = await playwright.request.newContext({ baseURL });
      const reviewId = "demo-review-0005";
      const kept = await api.get("/api/health", { headers: { "X-Review-Id": reviewId } });
      const invalid = "not a valid id!";
      const replaced = await api.get("/api/health", { headers: { "X-Review-Id": invalid } });
      await api.dispose();

      expect(kept.status()).toBe(200);
      expect(kept.headers()[REVIEW_ID_HEADER]).toBe(reviewId);
      const freshId = replaced.headers()[REVIEW_ID_HEADER] ?? "";
      expect(freshId).toMatch(/^[A-Za-z0-9-]{8,64}$/);
      expect(freshId).not.toBe(invalid);

      const accessLine = (id: string) => (): LogLine | undefined =>
        jsonLines(serverLog).find(
          (line) => line.logger === "uvicorn.access" && line.review_id === id,
        );
      await expect.poll(accessLine(reviewId)).toBeTruthy();
      await expect.poll(accessLine(freshId)).toBeTruthy();
      expect(serverLog).not.toContain(invalid);
      expect(jsonLines(serverLog).some((line) => line.logger === "uvicorn.error")).toBe(true);

      const requestLines = [accessLine(reviewId)(), accessLine(freshId)()];
      await showTranscript(
        page,
        "Structured logging · AC5 (prev serve)",
        [
          {
            note: `GET /api/health with X-Review-Id: ${reviewId}`,
            label: "response",
            body: `${String(kept.status())} ${kept.statusText()}\nx-review-id: ${String(kept.headers()[REVIEW_ID_HEADER])}`,
          },
          {
            note: "GET /api/health with an invalid X-Review-Id: a fresh id, the bad value never logged",
            label: "response",
            body: `${String(replaced.status())} ${replaced.statusText()}\nx-review-id: ${freshId}`,
          },
          {
            note: "uvicorn's access log, through the same JSON + redaction path",
            label: "prev serve stderr",
            body: requestLines.map((line) => JSON.stringify(line)).join("\n"),
          },
        ],
        STEP_MS,
      );
    });
  });
});

const PYTEST_ARGS = ["pytest", "tests/observability", "-q", "--color=no", "-p", "no:cacheprovider"];

/** The last line of a pytest run over the observability tests, e.g. "276 passed in 0.5s". */
async function pytestSummary(): Promise<string> {
  const stdout = await run("uv", ["run", ...PYTEST_ARGS], { cwd: REPO_ROOT, timeout: 60_000 }).then(
    (result) => result.stdout,
    // A failing run rejects; keep its output so the assertion shows what failed.
    (error: unknown) => (error as { stdout?: string }).stdout ?? String(error),
  );
  return stdout.trim().split(/\r?\n/).at(-1) ?? "";
}

/** Every stderr line except the plain-text startup banner must be a JSON log record. */
function jsonLines(log: string): LogLine[] {
  return log
    .split(/\r?\n/)
    .filter((line) => line.trim() !== "" && !line.startsWith("PR Evidence Reviewer running at"))
    .map((line) => JSON.parse(line) as LogLine);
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

async function stopServer(server: ChildProcess | undefined): Promise<void> {
  if (!server?.pid || server.exitCode !== null) return;
  if (process.platform === "win32") {
    // uv starts Python as a child process; /T stops the whole tree.
    await run("taskkill", ["/PID", String(server.pid), "/T", "/F"]).catch(() => undefined);
  } else {
    server.kill("SIGTERM");
  }
}
