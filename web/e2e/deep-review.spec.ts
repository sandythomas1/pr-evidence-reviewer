/**
 * Deep review with read-only CLI agent exploration (#23), one test per acceptance criterion.
 *
 * The real app runs through `e2e/fixtures/deep_review_demo.py serve <dir> <port>` in a folder made here
 * with `fs.mkdtemp` and removed in `afterAll`: `create_app` with a fake GitHub, a fake repository archive,
 * and the real Claude Code and Codex adapters over stand-in process runners, all passed in as constructor
 * arguments. The Claude Code stand-in records the argv, working folder, environment names and folder
 * listing it was given and answers with a scripted reply; the real `claude` and `codex` never run.
 * `deep_review_demo.py facts <dir>` reads what was recorded. Canary secrets are fake, built here from
 * pieces, and planted in the environment the adapter is handed. Transcripts show the working folder as
 * `<working copy>`, never a path, and a canary only by its last four characters.
 *
 * AC4's report label is shown in the real web app: the production build of web/ (built here into the
 * same temp folder) served by the same runner at its own origin, as `prev serve` serves it. Since #26
 * the page runs a review as one background job, so its own POST /api/reviews gets `mode: "deep"` put in
 * on its way to the runner (`route.fetch`), since the UI has no deep-review control yet (D3). (The Vite
 * dev server can't be used: its proxy keeps the page's Origin, which the review write guard refuses.)
 */
import { execFile, spawn, type ChildProcess } from "node:child_process";
import { randomBytes } from "node:crypto";
import { mkdtemp, rm } from "node:fs/promises";
import { createServer } from "node:net";
import { homedir, tmpdir, userInfo } from "node:os";
import path from "node:path";
import { promisify } from "node:util";
import { expect, test, type APIRequestContext, type Page } from "@playwright/test";
import type { Claim, VerdictsResponse } from "../src/types";
import { beat, caption, DEMO, showTranscript, type TranscriptEntry } from "./support/pr-demo";

const run = promisify(execFile);
const WEB_ROOT = path.resolve(import.meta.dirname, "..");
const REPO_ROOT = path.resolve(WEB_ROOT, "..");
const DRIVER = "web/e2e/fixtures/deep_review_demo.py";
const VITE = path.join(WEB_ROOT, "node_modules", "vite", "bin", "vite.js");
const SCREENSHOTS = path.join(REPO_ROOT, "specs", "deep-review", "screenshots");
const PR_URL = "https://github.com/acme/shop/pull/7";
const WINDOWS = process.platform === "win32";
const OUTSIDE_FILE = "src/billing/audit.py";
const CODEX_REFUSAL =
  "Codex can't do a deep review: it can only read a repository through its shell, which could " +
  "run the pull request's code. Choose Claude Code for a deep review, or run a standard review.";
// Every flag the deep argv may hold (ALLOWED_DEEP_FLAGS in llm/claude_code.py).
const ALLOWED_FLAGS = new Set([
  "--print",
  "--output-format",
  "--tools",
  "--restricted",
  "--safe-mode",
  "--permission-prompts",
  "--strict-mcp-config",
  "--setting-sources",
  "--disable-slash-commands",
  "--no-session-persistence",
  "--system-prompt",
  "--json-schema",
  "--model",
]);
// Shell, write, network, MCP and escape hatches: none may appear (plan: Claude Code deep argv; T9).
const FORBIDDEN_FLAGS = [
  "--add-dir",
  "--allowedTools",
  "--allowed-tools",
  "--dangerously-skip-permissions",
  "--allow-dangerously-skip-permissions",
  "--permission-mode",
  "--mcp-config",
  "--settings",
  "--plugin-dir",
  "--agents",
  "--chrome",
  "--ide",
  "--bare",
  "--bg",
  "--debug-file",
];
const FORBIDDEN_TOOLS = ["Bash", "Write", "Edit", "NotebookEdit", "WebFetch", "WebSearch", "Task"];
const CANARY_NAMES = ["ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GH_TOKEN", "NODE_OPTIONS"];
// Left out of the working copy: agent settings everywhere; a device name and a batch file on Windows.
const SKIPPED = WINDOWS ? ["CLAUDE.md", "docs/CON.txt", "tools/git.bat"] : ["CLAUDE.md"];
// Demo pacing (only used under PR_DEMO=1): four criteria in about 30 s.
const CAPTION_MS = 900;
const STEP_MS = 1150;

interface ClaudeCall {
  kind: "claims" | "standard" | "deep";
  argv: string[];
  cwd: string;
  cwd_is_a_deep_working_copy: boolean;
  cwd_exists_now: boolean;
  tree: string[];
  env: string[] | null;
  env_holds_a_canary: boolean;
  relative_path_entries: string[];
  timeout: number;
  max_output_bytes: number;
  kill_tree_after_run: boolean;
  prompt_shows_outside_file: boolean;
}

interface Facts {
  claude_calls: ClaudeCall[];
  codex_calls: number;
  github_requests: number;
  deep_folders_left: string[];
}

/** A fake secret, built from pieces so no credential-shaped literal is ever written down. */
function canary(...prefix: string[]): string {
  return [...prefix, "demo", randomBytes(12).toString("hex")].join("-");
}

function masked(value: string): string {
  return `<fake, ends …${value.slice(-4)}>`;
}

function checks(results: string[]): string {
  return results.map((result) => `✓ ${result}`).join("\n");
}

/** The argv as one command line, with an empty value shown as "". */
function commandLine(argv: string[]): string {
  return argv.map((token) => (token === "" ? '""' : token)).join(" ");
}

test.describe.configure({ mode: "serial" });

test.describe("deep-review", () => {
  let dir = "";
  let server: ChildProcess | undefined;
  let serverLog = "";
  let pageURL = "";
  let api: APIRequestContext;
  let claims: Claim[] = [];
  let deep: VerdictsResponse;
  let deepCall: ClaudeCall;
  const canaries: Record<string, string> = {};

  /** Replaces the demo folder, the home folder and the account name, in every spelling a path takes. */
  function scrub(text: string): string {
    let out = text;
    for (const [from, to] of [
      [dir, "<demo dir>"],
      [homedir(), "<home>"],
    ] as const) {
      for (const spelling of [from, from.replaceAll("\\", "\\\\"), from.replaceAll("\\", "/")]) {
        out = out.replaceAll(spelling, to);
      }
    }
    return out.replace(new RegExp(escapeRegExp(userInfo().username), "gi"), "<you>");
  }

  function expectNoSecretOrPath(text: string): void {
    for (const value of Object.values(canaries)) expect(text).not.toContain(value.slice(0, -4));
    expect(text).not.toContain(dir);
    expect(text).not.toContain(homedir());
    expect(text.toLowerCase()).not.toContain(userInfo().username.toLowerCase());
  }

  /** Scrubs what is about to be recorded, then fails if it still holds a path, the name, or a canary. */
  function expectClean(entries: TranscriptEntry[]): TranscriptEntry[] {
    const clean = entries.map((entry) => ({
      label: scrub(entry.label),
      body: scrub(entry.body),
      ...(entry.note === undefined ? {} : { note: scrub(entry.note) }),
    }));
    expectNoSecretOrPath(
      clean.map((entry) => `${entry.note ?? ""}\n${entry.label}\n${entry.body}`).join("\n"),
    );
    return clean;
  }

  async function facts(): Promise<Facts> {
    const { stdout } = await run("uv", ["run", "python", DRIVER, "facts", dir], {
      cwd: REPO_ROOT,
      env: { ...process.env, PYTHONPATH: REPO_ROOT },
      timeout: 30_000,
    });
    return JSON.parse(stdout) as Facts;
  }

  async function verdicts(extra: Record<string, unknown>) {
    const response = await api.post("/api/verdicts", {
      data: { pr_url: PR_URL, claims, provider: "claude_code", ...extra },
    });
    return { response, raw: await response.text() };
  }

  /** The newest "Dropped citations by reason" line in the runner's own log. */
  function dropReasons(): Record<string, number> {
    const lines = serverLog
      .split(/\r?\n/)
      .filter((line) => line.includes('"Dropped citations by reason"'));
    const last = lines.at(-1);
    return last ? (JSON.parse(last) as { drop_reasons: Record<string, number> }).drop_reasons : {};
  }

  // Everything slow runs here, before any page opens, so the recording never shows a blank screen.
  test.beforeAll(async ({ playwright }) => {
    dir = await mkdtemp(path.join(tmpdir(), "prev-deep-review-"));
    canaries.ANTHROPIC_API_KEY = canary("sk", "ant");
    canaries.OPENAI_API_KEY = canary("sk", "proj");
    canaries.GH_TOKEN = canary("gh" + "p");
    const dist = path.join(dir, "dist");
    await run(process.execPath, [VITE, "build", "--outDir", dist, "--emptyOutDir"], {
      cwd: WEB_ROOT,
      timeout: 120_000,
    });
    const port = await freePort();
    const baseURL = `http://127.0.0.1:${String(port)}`;
    pageURL = baseURL;
    server = spawn("uv", ["run", "python", DRIVER, "serve", dir, String(port), dist], {
      cwd: REPO_ROOT,
      env: {
        ...process.env,
        PYTHONPATH: REPO_ROOT,
        PYTHONUNBUFFERED: "1",
        PREV_DEMO_CANARIES: JSON.stringify(canaries),
      },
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

    // The real claims call (through the same stand-in), then one deep review every test reads.
    const found = await api.post("/api/claims", {
      data: { pr_url: PR_URL, provider: "claude_code" },
    });
    expect(found.status()).toBe(200);
    claims = ((await found.json()) as { claims: { claims: Claim[] } }).claims.claims;
    expect(claims.map((claim) => claim.id)).toEqual(["c1", "c2", "c3", "c4"]);
    const reviewed = await verdicts({ mode: "deep" });
    expect(reviewed.response.status()).toBe(200);
    deep = JSON.parse(reviewed.raw) as VerdictsResponse;
    const calls = (await facts()).claude_calls.filter((call) => call.kind === "deep");
    expect(calls).toHaveLength(1);
    deepCall = calls[0] as ClaudeCall;
  });

  test.afterAll(async () => {
    await api.dispose();
    await stopProcess(server);
    if (dir) await rm(dir, { recursive: true, force: true });
  });

  test("AC1 · Claude Code explores with Read, Grep and Glob inside the working copy; Codex is refused", async ({
    page,
  }) => {
    await caption(
      page,
      "AC1 · Claude Code gets Read, Grep, Glob in a private working copy; Codex fails closed",
      CAPTION_MS,
    );
    const argv = deepCall.argv;
    const before = await facts();
    const codex = await verdicts({ mode: "deep", provider: "codex" });
    const after = await facts();

    expect(argv[argv.indexOf("--tools") + 1]).toBe("Read,Grep,Glob");
    expect(argv[argv.indexOf("--tools") + 1]?.split(",")).toEqual(["Read", "Grep", "Glob"]);
    expect(argv).toContain("--restricted");
    expect(argv).toContain("--safe-mode");
    expect(argv[argv.indexOf("--permission-prompts") + 1]).toBe("none");
    expect(argv).not.toContain("--add-dir");
    expect(deepCall.cwd).toBe("<working copy>");
    expect(deepCall.cwd_is_a_deep_working_copy).toBe(true);
    expect(deepCall.kill_tree_after_run).toBe(true);
    expect(deepCall.timeout).toBe(30);
    expect(codex.response.status()).toBe(422);
    expect(JSON.parse(codex.raw)).toEqual({
      error: { code: "deep_review_unsupported", message: CODEX_REFUSAL },
    });
    // Refused before anything else happens: no Codex process, no GitHub call.
    expect(after.codex_calls).toBe(0);
    expect(after.github_requests).toBe(before.github_requests);

    await showTranscript(
      page,
      "Deep review · AC1 (stand-in CLI records what it was started with)",
      expectClean([
        {
          note: 'POST /api/verdicts {"mode": "deep", "provider": "claude_code"} → 200; the recorded command:',
          label: `cwd: ${deepCall.cwd}   (deep-<16 hex> under <cache>/worktrees, private)`,
          body:
            commandLine(argv) +
            "\n" +
            checks([
              "--tools Read,Grep,Glob: the only tools that exist for the agent",
              "--restricted holds them to the working folder; --safe-mode loads no outside CLAUDE.md, plugins or hooks",
              "no --add-dir; whole process tree killed when the run ends",
            ]),
        },
        {
          note: "Codex can only read files through its shell, so a deep review fails closed",
          label: `POST /api/verdicts {"mode": "deep", "provider": "codex"} → ${String(codex.response.status())}`,
          body:
            JSON.stringify(JSON.parse(codex.raw), null, 1) +
            "\n" +
            checks([
              `Codex process started: ${String(after.codex_calls)} times`,
              `GitHub requests during the refusal: ${String(after.github_requests - before.github_requests)}`,
            ]),
        },
      ]),
      STEP_MS,
    );
  });

  test("AC2 · no shell, write, network or MCP tools, and no API key or GitHub token in the agent's env", async ({
    page,
  }) => {
    await caption(
      page,
      "AC2 · No shell, write, network or MCP; no API key or token in the agent's environment",
      CAPTION_MS,
    );
    const argv = deepCall.argv;
    const flags = argv.filter((token) => token.startsWith("-"));
    const env = deepCall.env ?? [];

    for (const flag of FORBIDDEN_FLAGS) expect(argv).not.toContain(flag);
    for (const flag of flags) expect(ALLOWED_FLAGS.has(flag)).toBe(true);
    for (const tool of FORBIDDEN_TOOLS)
      expect(argv[argv.indexOf("--tools") + 1]).not.toContain(tool);
    expect(argv).toContain("--strict-mcp-config");
    expect(argv).not.toContain("--mcp-config");
    expect(deepCall.env).not.toBeNull();
    for (const name of CANARY_NAMES) expect(env).not.toContain(name);
    expect(deepCall.env_holds_a_canary).toBe(false);
    expect(deepCall.relative_path_entries).toEqual([]);
    if (WINDOWS) expect(env).toContain("NoDefaultCurrentDirectoryInExePath");
    for (const file of SKIPPED) expect(deepCall.tree).not.toContain(file);
    expect(deepCall.tree).toEqual([OUTSIDE_FILE, "src/refunds.py", "tests/test_refunds.py"]);
    expectNoSecretOrPath(serverLog);

    await showTranscript(
      page,
      "Deep review · AC2",
      expectClean([
        {
          note: "every flag in the recorded argv is on the allowlist; none of these appears",
          label: `${String(flags.length)} flags, all allowed`,
          body: checks([
            `absent: ${FORBIDDEN_FLAGS.join(" ")}`,
            `no tool named ${FORBIDDEN_TOOLS.join(", ")} (no shell, write, web or sub-agent)`,
            "--strict-mcp-config with no --mcp-config: no MCP server",
          ]),
        },
        {
          note: "planted in the environment the adapter was given:",
          label: Object.entries(canaries)
            .map(([name, value]) => `${name}=${masked(value)}`)
            .concat("NODE_OPTIONS=--require ./preload.js", "PATH += . ; node_modules/.bin")
            .join("   "),
          body:
            `env the agent got (names only): ${env.join(", ")}\n` +
            checks([
              `no ${CANARY_NAMES.join(", ")}; no value holds a canary`,
              "relative PATH entries removed",
              ...(WINDOWS
                ? ["NoDefaultCurrentDirectoryInExePath=1: lookups skip the working copy"]
                : []),
            ]),
        },
        {
          note: "what the working copy held when the agent ran",
          label: `<working copy>: ${deepCall.tree.join(", ")}`,
          body: checks([`not written: ${SKIPPED.join(", ")}`]),
        },
      ]),
      STEP_MS,
    );
  });

  test("AC3 · the agent may only add evidence; every citation goes through the validator", async ({
    page,
  }) => {
    await caption(
      page,
      "AC3 · The agent can only add evidence: every citation is checked, bad ones dropped",
      CAPTION_MS,
    );
    const byId = Object.fromEntries(deep.verdicts.verdicts.map((v) => [v.claim_id, v]));
    const reasons = dropReasons();
    const after = await facts();
    const gap = deep.verdicts.scope_limitations.find((item) => item.includes("working copy"));

    expect(byId.c1?.status).toBe("supported");
    expect(byId.c1?.citations).toEqual([
      { kind: "diff", path: "src/refunds.py", start_line: 4, end_line: 6 },
    ]);
    // A real, quoted line from a file the evidence packet never showed is accepted.
    expect(deepCall.prompt_shows_outside_file).toBe(false);
    expect(byId.c2?.status).toBe("supported");
    expect(byId.c2?.citations).toEqual([
      {
        kind: "code",
        path: OUTSIDE_FILE,
        start_line: 4,
        end_line: 5,
        commit: deep.verdicts.head_sha,
      },
    ]);
    // No quote for unshown lines (T2), and a fabricated quote: both dropped, neither claim supported.
    for (const id of ["c3", "c4"]) {
      expect(byId[id]?.status).toBe("insufficient_evidence");
      expect(byId[id]?.citations).toEqual([]);
      expect(byId[id]?.dropped_citations).toBe(1);
    }
    expect(deep.verdicts.dropped_citations).toBe(2);
    expect(reasons).toEqual({ quote_mismatch: 1, quote_required: 1 });
    // The working copy is gone, and the files left out of it are listed.
    expect(after.claude_calls.find((call) => call.kind === "deep")?.cwd_exists_now).toBe(false);
    expect(after.deep_folders_left).toEqual([]);
    expect(gap).toBeDefined();
    for (const file of SKIPPED) expect(gap).toContain(file);

    const row = (id: string) => {
      const verdict = byId[id];
      const cited = verdict?.citations.map((c) =>
        c.kind === "check" ? c.name : `${c.path}:${String(c.start_line)}-${String(c.end_line)}`,
      );
      return `${id}  ${verdict?.status ?? "?"}  kept: ${cited?.join(", ") || "none"}  dropped: ${String(verdict?.dropped_citations)}`;
    };
    await showTranscript(
      page,
      "Deep review · AC3 (agent reply: every claim 'supported')",
      expectClean([
        {
          note: "c1 diff line from the packet · c2 quoted lines of a file the packet never showed · c3 unshown lines, no quote · c4 invented quote",
          label: "POST /api/verdicts (deep) → verdicts after the citation check",
          body:
            ["c1", "c2", "c3", "c4"].map(row).join("\n") +
            "\n" +
            `runner log, drop reasons: ${JSON.stringify(reasons)}\n` +
            checks([
              `${OUTSIDE_FILE} wasn't in the prompt; its lines were checked against the verified store`,
              "no valid citation → not supported (insufficient evidence)",
            ]),
        },
        {
          note: "after the review",
          label: `$ uv run python ${DRIVER} facts <demo dir>`,
          body:
            `working copy exists: ${String(after.claude_calls.find((c) => c.kind === "deep")?.cwd_exists_now)}   deep-* folders left: ${JSON.stringify(after.deep_folders_left)}\n` +
            `scope limitation: ${gap ?? ""}`,
        },
      ]),
      STEP_MS,
    );
  });

  test("AC4 · the report labels which mode produced each verdict", async ({ page }) => {
    const standard = await verdicts({});
    const standardBody = JSON.parse(standard.raw) as VerdictsResponse;
    expect(standard.response.status()).toBe(200);
    expect(standardBody.verdicts.verdicts.map((v) => v.mode)).toEqual(Array(4).fill("standard"));
    expect(deep.verdicts.verdicts.map((v) => v.mode)).toEqual(Array(4).fill("deep"));
    // The same reply, checked in standard mode: the outside-the-packet citation isn't accepted.
    expect(standardBody.verdicts.verdicts[1]?.status).toBe("insufficient_evidence");

    await page.goto(pageURL);
    await caption(
      page,
      "AC4 · Every verdict says which mode produced it: Deep review or Standard review",
      CAPTION_MS,
    );
    // The UI has no deep-review control yet (D3): put the mode in the page's own request.
    await page.route("**/api/reviews", async (route) => {
      const body = route.request().postDataJSON() as Record<string, unknown>;
      expect(body.mode).toBe("standard");
      const response = await route.fetch({ postData: JSON.stringify({ ...body, mode: "deep" }) });
      await route.fulfill({ response });
    });
    // The summary names the report's mode; a verdict only carries its own label when it differs.
    const deepPage = await reviewInPage(page);
    await expect(deepPage.reviewType).toHaveText("Deep review");
    await expect(deepPage.labels).toHaveCount(0);
    await deepPage.reviewType.scrollIntoViewIfNeeded();
    await beat(page, 1500);
    if (DEMO) await page.screenshot({ path: path.join(SCREENSHOTS, "ac4-deep-review-label.png") });

    await page.unroute("**/api/reviews");
    const standardPage = await reviewInPage(page);
    await expect(standardPage.reviewType).toHaveText("Standard review");
    await expect(standardPage.labels).toHaveCount(0);
    await standardPage.reviewType.scrollIntoViewIfNeeded();
    await beat(page, 1500);
    if (DEMO) {
      await page.screenshot({ path: path.join(SCREENSHOTS, "ac4-standard-review-label.png") });
    }
    // What the page shows (dev-mode Vite tags its injected styles with source paths; those are never rendered).
    expectNoSecretOrPath(await page.locator("#root").innerHTML());
    expectNoSecretOrPath(await page.locator("body").innerText());
  });
});

/**
 * Reviews the pull request in the real page with Claude Code chosen. Returns the summary's
 * "Review type" value and any per-verdict mode labels.
 */
async function reviewInPage(page: Page) {
  await expect(page.getByLabel("Model provider")).toHaveValue("claude_code");
  await page.getByLabel("Pull request link").fill(PR_URL);
  await page.getByRole("button", { name: "Review pull request" }).click();
  const section = page.locator("section.claims-section");
  await expect(section.locator(".verdict-badge")).toHaveCount(4, { timeout: 20_000 });
  await expect(page.getByRole("button", { name: "Review pull request" })).toBeEnabled();
  const reviewType = page
    .getByRole("region", { name: "Review summary" })
    .locator("dt", { hasText: "Review type" })
    .locator("xpath=following-sibling::dd[1]");
  return { reviewType, labels: section.locator(".mode-label") };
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
