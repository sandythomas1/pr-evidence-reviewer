/**
 * Owner-only API key store (#21), one test per acceptance criterion.
 *
 * Everything runs in a data dir made here with `fs.mkdtemp` and removed in `afterAll`: the real
 * `prev serve` is started through `e2e/fixtures/key_store_demo.py serve <data dir> <port>` (the CLI, logging
 * and lifespan, with `Settings(data_dir=...)`), and the same fixture reads the file's permissions,
 * widens them, and checks redaction in a fresh process. Keys are fake, built at runtime from pieces,
 * and never sent to a vendor. Transcripts show paths as `<data dir>` and keys as their last four only.
 */
import { execFile, spawn, type ChildProcess } from "node:child_process";
import { randomBytes } from "node:crypto";
import { mkdtemp, readdir, rm } from "node:fs/promises";
import { createServer } from "node:net";
import { homedir, tmpdir, userInfo } from "node:os";
import path from "node:path";
import { promisify } from "node:util";
import { expect, test, type APIRequestContext, type APIResponse } from "@playwright/test";
import { caption, showTranscript, type TranscriptEntry } from "./support/pr-demo";

const run = promisify(execFile);
const REPO_ROOT = path.resolve(import.meta.dirname, "..", "..");
const DRIVER = "web/e2e/fixtures/key_store_demo.py";
const KEY_FILE = "ai_keys.json";
const SHOWN_FILE = `<data dir>/${KEY_FILE}`;
const WRITE = { "X-Requested-With": "prev" };
const EVIL_ORIGIN = "https://evil.example";
const REDACTED = "[REDACTED:secret]";
const WINDOWS = process.platform === "win32";
// Demo pacing (only used under PR_DEMO=1): four criteria in under 30 s.
const CAPTION_MS = 1000;
const STEP_MS = 1200;

interface KeyStatus {
  provider: string;
  is_set: boolean;
  last_four: string | null;
}

interface ErrorBody {
  error: { code: string; message: string };
}

/** A fake key, built from pieces so no key-shaped literal is ever written down. */
function demoKey(provider: string): string {
  return ["demo", provider, randomBytes(12).toString("hex")].join("-");
}

/** How a key appears on screen: its provider and its last four characters, nothing more. */
function shown(key: string): string {
  return `${key.split("-").slice(0, 2).join("-")}-${"•".repeat(8)}${key.slice(-4)}`;
}

function status(provider: string, key: string | null): KeyStatus {
  return { provider, is_set: key !== null, last_four: key === null ? null : key.slice(-4) };
}

function checks(results: string[]): string {
  return results.map((result) => `✓ ${result}`).join("\n");
}

function pretty(value: unknown): string {
  return JSON.stringify(value, null, 1);
}

test.describe.configure({ mode: "serial" });

test.describe("key-store", () => {
  let dataDir = "";
  let server: ChildProcess | undefined;
  let serverLog = "";
  let ownOrigin = "";
  let api: APIRequestContext;
  let keySuite: { summary: string; skipped: string[] } = { summary: "", skipped: [] };
  /** Every key this run made, valid or not; none may ever show up in a response, log or transcript. */
  const everyKey: string[] = [];
  const current: Record<string, string | null> = { anthropic: null, openai: null, gemini: null };

  function newKey(provider: string): string {
    const key = demoKey(provider);
    everyKey.push(key);
    return key;
  }

  /** Replaces the demo folder, the home folder and the account name, in every spelling a path takes. */
  function scrub(text: string): string {
    let out = text;
    const swaps: Array<[string, string]> = [
      [path.join(dataDir, KEY_FILE), SHOWN_FILE],
      [dataDir, "<data dir>"],
      [homedir(), "<home>"],
    ];
    for (const [from, to] of swaps) {
      for (const spelling of [from, from.replaceAll("\\", "\\\\"), from.replaceAll("\\", "/")]) {
        out = out.replaceAll(spelling, to);
      }
    }
    return out.replace(new RegExp(escapeRegExp(userInfo().username), "gi"), "<you>");
  }

  /** Fails if anything about to be recorded holds a path, the account name, or a key. */
  function expectClean(entries: TranscriptEntry[]): TranscriptEntry[] {
    const text = entries
      .map((entry) => `${entry.note ?? ""}\n${entry.label}\n${entry.body}`)
      .join("\n");
    expect(text.toLowerCase()).not.toContain(userInfo().username.toLowerCase());
    expect(text).not.toContain(dataDir);
    expect(text).not.toContain(homedir());
    for (const key of everyKey) expect(text).not.toContain(key.slice(0, -4));
    return entries;
  }

  function expectNoKeyIn(text: string): void {
    for (const key of everyKey) expect(text).not.toContain(key.slice(0, -4));
  }

  async function drive(step: string): Promise<{ facts: Record<string, unknown>; stderr: string }> {
    const { stdout, stderr } = await run("uv", ["run", "python", DRIVER, step, dataDir], {
      cwd: REPO_ROOT,
      timeout: 30_000,
    });
    return { facts: JSON.parse(stdout) as Record<string, unknown>, stderr };
  }

  async function putKey(provider: string, key: string, origin?: string): Promise<APIResponse> {
    const headers: Record<string, string> = { ...WRITE };
    if (origin !== undefined) headers.Origin = origin;
    return api.put(`/api/keys/${provider}`, { headers, data: { key } });
  }

  async function listKeys(): Promise<{ response: APIResponse; raw: string }> {
    const response = await api.get("/api/keys");
    return { response, raw: await response.text() };
  }

  function statuses(raw: string): KeyStatus[] {
    return (JSON.parse(raw) as { keys: KeyStatus[] }).keys;
  }

  function expected(): KeyStatus[] {
    return (["anthropic", "openai", "gemini"] as const).map((p) => status(p, current[p] ?? null));
  }

  // Runs before any page opens, so the recording doesn't show a blank screen while this works.
  test.beforeAll(async ({ playwright }) => {
    dataDir = await mkdtemp(path.join(tmpdir(), "prev-key-store-"));
    keySuite = await pytestRun();
    const port = await freePort();
    const baseURL = `http://127.0.0.1:${String(port)}`;
    ownOrigin = baseURL;
    server = spawn("uv", ["run", "python", DRIVER, "serve", dataDir, String(port)], {
      cwd: REPO_ROOT,
      env: { ...process.env, PYTHONUNBUFFERED: "1" },
      stdio: ["ignore", "ignore", "pipe"],
    });
    server.stderr?.setEncoding("utf8");
    server.stderr?.on("data", (chunk: string) => {
      serverLog += chunk;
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
    if (dataDir) await rm(dataDir, { recursive: true, force: true });
  });

  test("AC1 · keys are stored in ai_keys.json in the data dir, readable only by you", async ({
    page,
  }) => {
    await caption(
      page,
      "AC1 · Keys live in <data dir>/ai_keys.json, owner-only; a widened file is refused",
      CAPTION_MS,
    );
    const anthropic = newKey("anthropic");
    const set = await putKey("anthropic", anthropic);
    current.anthropic = anthropic;
    const created = (await drive("perms")).facts;
    const files = await readdir(dataDir);
    const widened = (await drive("widen")).facts;
    const afterWiden = (await drive("perms")).facts;
    const refused = await listKeys();
    // The fix-it message says to delete the file and set the key again; doing so works.
    await rm(path.join(dataDir, KEY_FILE));
    const again = await putKey("anthropic", anthropic);
    const recreated = (await drive("perms")).facts;

    expect(set.status()).toBe(200);
    expect(await set.json()).toEqual(status("anthropic", anthropic));
    expect(files).toContain(KEY_FILE);
    expect(files.filter((name) => name.endsWith(".tmp"))).toEqual([]);
    const ownerOnly = WINDOWS
      ? { sddl: "O:<you>D:P(A;;FA;;;<you>)", protected: true, ace_count: 1 }
      : { file_mode: "0600", dir_mode: "0700" };
    for (const facts of [created, recreated]) {
      expect(facts).toMatchObject({
        file: SHOWN_FILE,
        ...ownerOnly,
        read_owner_only: "owner-only",
      });
    }
    expect(afterWiden.read_owner_only).toBe("wider");
    expect(refused.response.status()).toBe(409);
    expect(refused.response.headers()["cache-control"]).toBe("no-store");
    const error = (JSON.parse(refused.raw) as ErrorBody).error;
    expect(error.code).toBe("key_store_unsafe");
    expect(error.message).toContain(path.join(dataDir, KEY_FILE));
    expect(error.message).toContain(
      WINDOWS
        ? "can be opened by other accounts on this computer"
        : "can be read or changed by other users",
    );
    expect(scrub(error.message)).toContain(SHOWN_FILE);
    expectNoKeyIn(refused.raw);
    expect(again.status()).toBe(200);

    await showTranscript(
      page,
      "API key store · AC1 (prev serve, data dir from mkdtemp)",
      expectClean([
        {
          label: `PUT /api/keys/anthropic  {"key": "${shown(anthropic)}"}  → ${String(set.status())}`,
          body: JSON.stringify(await set.json()),
        },
        {
          note: WINDOWS
            ? "owner = you, DACL protected (no inheritance), one ACE: full control for you"
            : "file 0600 in a 0700 folder",
          label: `$ uv run python ${DRIVER} perms <data dir>`,
          body: JSON.stringify(created),
        },
        {
          note: `${String(widened.widened)}  →  read_owner_only: ${String(afterWiden.read_owner_only)}`,
          label: `GET /api/keys → ${String(refused.response.status())}`,
          body: `error.code: ${error.code}
${scrub(error.message)}`,
        },
        {
          note: "the fix-it: delete the file and set the key again",
          label: `PUT /api/keys/anthropic → ${String(again.status())}; perms`,
          body: JSON.stringify(recreated),
        },
      ]),
      STEP_MS,
    );
  });

  test("AC2 · the API never returns a key, only its last four characters", async ({ page }) => {
    await caption(
      page,
      "AC2 · The API never returns a key, only its last four characters",
      CAPTION_MS,
    );
    const openai = newKey("openai");
    const gemini = newKey("gemini");
    const setOpenai = await putKey("openai", openai);
    const setGemini = await putKey("gemini", gemini);
    current.openai = openai;
    current.gemini = gemini;
    const listed = await listKeys();
    const spaced = `${newKey("openai")} ${randomBytes(6).toString("hex")}`;
    everyKey.push(spaced.split(" ")[1] ?? "");
    const invalid = await putKey("openai", spaced);
    const invalidRaw = await invalid.text();

    expect(setOpenai.status()).toBe(200);
    expect(setGemini.status()).toBe(200);
    expect(listed.response.status()).toBe(200);
    expect(listed.response.headers()["cache-control"]).toBe("no-store");
    expect(statuses(listed.raw)).toEqual(expected());
    for (const raw of [listed.raw, await setOpenai.text(), await setGemini.text(), invalidRaw]) {
      expectNoKeyIn(raw);
    }
    expect(invalid.status()).toBe(422);
    const error = (JSON.parse(invalidRaw) as ErrorBody).error;
    expect(error.code).toBe("invalid_api_key");
    expect(error.message).toContain("no spaces or quotes");
    for (const half of spaced.split(" ")) expect(invalidRaw).not.toContain(half);
    // The refused key never replaced the stored one.
    expect(statuses((await listKeys()).raw)).toEqual(expected());

    await showTranscript(
      page,
      "API key store · AC2",
      expectClean([
        {
          label: `PUT /api/keys/openai  {"key": "${shown(openai)}"}  → ${String(setOpenai.status())}`,
          body: await setOpenai.text(),
        },
        {
          label: `PUT /api/keys/gemini  {"key": "${shown(gemini)}"}  → ${String(setGemini.status())}`,
          body: await setGemini.text(),
        },
        {
          note: "the raw response body, as sent",
          label: `GET /api/keys → ${String(listed.response.status())}  (Cache-Control: ${String(listed.response.headers()["cache-control"])})`,
          body:
            listed.raw +
            "\n" +
            checks([
              "no key minus its last four appears anywhere in the body",
              "the order is anthropic, openai, gemini",
            ]),
        },
        {
          note: "a key with a space is refused, and the 422 doesn't echo it",
          label: `PUT /api/keys/openai  {"key": "${shown(spaced.split(" ")[0] ?? "")} ••••"}  → ${String(invalid.status())}`,
          body: pretty(JSON.parse(invalidRaw)),
        },
      ]),
      STEP_MS,
    );
  });

  test("AC3 · set, replace and remove work, and keys are registered with the log redactor", async ({
    page,
  }) => {
    await caption(
      page,
      "AC3 · Set, replace and remove work; cross-site writes are refused; logs mask every key",
      CAPTION_MS,
    );
    const before = current.openai ?? "";
    let replacement = newKey("openai");
    while (replacement.slice(-4) === before.slice(-4)) replacement = newKey("openai");
    const replaced = await putKey("openai", replacement, ownOrigin);
    current.openai = replacement;
    const removed = await api.delete("/api/keys/gemini", { headers: WRITE });
    const removedAgain = await api.delete("/api/keys/gemini", { headers: WRITE });
    current.gemini = null;
    const afterRemove = await listKeys();
    const swap = newKey("openai");
    const crossSite = await putKey("openai", swap, EVIL_ORIGIN);
    const noHeader = await api.put("/api/keys/openai", { data: { key: swap } });
    const afterCrossSite = await listKeys();
    const redaction = await drive("redaction");
    const lines = redaction.facts.lines as string[];

    expect(replaced.status()).toBe(200);
    expect(await replaced.json()).toEqual(status("openai", replacement));
    expect(removed.status()).toBe(204);
    expect(removedAgain.status()).toBe(204);
    expect(statuses(afterRemove.raw)).toEqual(expected());
    expect(crossSite.status()).toBe(403);
    expect(noHeader.status()).toBe(403);
    expect(((await crossSite.json()) as ErrorBody).error.code).toBe("cross_site_refused");
    expect(statuses(afterCrossSite.raw)).toEqual(expected());
    expect(redaction.facts).toMatchObject({ keys_logged: 2, stderr_held_a_key: false });
    expect(lines).toHaveLength(2);
    for (const line of lines) expect(line).toContain(REDACTED);
    expectNoKeyIn(redaction.stderr);
    // The whole run's server log: no key (not even refused ones), and no path.
    expect(serverLog.length).toBeGreaterThan(0);
    expectNoKeyIn(serverLog);
    expect(serverLog).not.toContain(dataDir);
    const serverLines = serverLog.split(/\r?\n/).filter(Boolean).length;

    await showTranscript(
      page,
      "API key store · AC3",
      expectClean([
        {
          label: `PUT /api/keys/openai  {"key": "${shown(replacement)}"}  Origin: own page → ${String(replaced.status())}  (last four ${before.slice(-4)} → ${replacement.slice(-4)})`,
          body: await replaced.text(),
        },
        {
          label: `DELETE /api/keys/gemini → ${String(removed.status())}, again → ${String(removedAgain.status())} (idempotent); GET /api/keys`,
          body: afterRemove.raw,
        },
        {
          note: `a page on ${EVIL_ORIGIN} tries to swap in its own key`,
          label: `PUT /api/keys/openai  Origin: ${EVIL_ORIGIN} → ${String(crossSite.status())}`,
          body:
            JSON.stringify(await crossSite.json()) +
            "\n" +
            checks([
              `without X-Requested-With: prev → ${String(noHeader.status())} too; openai still ends in ${replacement.slice(-4)}`,
            ]),
        },
        {
          note: "a fresh process loads the store as startup does, then logs each key once",
          label: `$ uv run python ${DRIVER} redaction <data dir>`,
          body:
            lines.join("\n") +
            "\n" +
            `stderr_held_a_key: ${String(redaction.facts.stderr_held_a_key)}\n` +
            checks([
              `prev serve stderr, whole run (${String(serverLines)} lines): none of the ${String(everyKey.length)} keys made, valid or refused; no path`,
            ]),
        },
      ]),
      STEP_MS,
    );
  });

  test("AC4 · tests cover permissions, hints and removal", async ({ page }) => {
    await caption(
      page,
      "AC4 · Permission, hint and removal tests pass; each platform skips the other's",
      CAPTION_MS,
    );
    const otherPlatform = WINDOWS ? "POSIX permission bits" : "Windows ACLs";
    const allowedSkips = [
      otherPlatform,
      "creating symlinks needs Developer Mode or admin on Windows",
      "root reads any file",
    ];

    expect(keySuite.summary).toMatch(/^\d+ passed/);
    expect(keySuite.summary).not.toMatch(/\d+ (failed|errors?)\b/);
    for (const line of keySuite.skipped) {
      expect(allowedSkips.some((reason) => line.endsWith(`: ${reason}`))).toBe(true);
    }
    expect(keySuite.skipped.some((line) => line.endsWith(`: ${otherPlatform}`))).toBe(true);

    await showTranscript(
      page,
      "API key store · AC4",
      expectClean([
        {
          note: WINDOWS
            ? "Windows ACL tests run here; the POSIX mode tests run in the ubuntu and macOS CI jobs"
            : "POSIX mode tests run here; the Windows ACL tests run in the Windows CI job",
          label: `$ uv run ${KEY_TESTS.join(" ")}`,
          body: scrub([...keySuite.skipped, keySuite.summary].join("\n")),
        },
      ]),
      STEP_MS,
    );
  });
});

const KEY_TESTS = [
  "pytest",
  "tests/fs",
  "tests/keys",
  "tests/test_api_guards.py",
  "tests/test_keys_api.py",
  "-q",
  "-rs",
];

/** The key store's pytest run: its summary line and its SKIPPED lines. */
async function pytestRun(): Promise<{ summary: string; skipped: string[] }> {
  const stdout = await run("uv", ["run", ...KEY_TESTS, "--color=no", "-p", "no:cacheprovider"], {
    cwd: REPO_ROOT,
    timeout: 120_000,
  }).then(
    (result) => result.stdout,
    // A failing run rejects; keep its output so the assertion shows what failed.
    (error: unknown) => (error as { stdout?: string }).stdout ?? String(error),
  );
  const lines = stdout.trim().split(/\r?\n/);
  return {
    summary: (lines.at(-1) ?? "").replace(/^=+\s*|\s*=+$/g, ""),
    skipped: lines.filter((line) => line.startsWith("SKIPPED")),
  };
}

function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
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
