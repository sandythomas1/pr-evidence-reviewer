/**
 * Prompt-injection test suite (#24), one test per acceptance criterion (AC2 split in three).
 *
 * This is a test-only feature, so the demo is a transcript of the real suite. `beforeAll` runs
 * `pytest tests/injection -v` and the gated live file once, under `fixtures/no_exec_no_net.py`, a
 * pytest plugin that makes every process start and every non-loopback connection fail and counts the
 * attempts. Each test asserts on that real output and, under PR_DEMO=1, shows it grouped by test.
 * The live file is only collected: PREV_LIVE_INJECTION is removed from its env, and the guard would
 * stop a real CLI or model call even if it weren't.
 */
import { execFile } from "node:child_process";
import { readdirSync, readFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { promisify } from "node:util";
import { expect, test } from "@playwright/test";
import { caption, showTranscript, type TranscriptEntry } from "./support/pr-demo";

const run = promisify(execFile);
const REPO_ROOT = path.resolve(import.meta.dirname, "..", "..");
const GUARD_DIR = path.join(REPO_ROOT, "web", "e2e", "fixtures");
const FIXTURES_DIR = path.join(REPO_ROOT, "tests", "injection", "fixtures");
const INJECTION_ARGS = ["tests/injection", "-v", "--color=no", "-p", "no:cacheprovider"];
const LIVE_ARGS = ["tests/live/test_injection_live.py", "-v", "-rs", "--color=no"];
const GUARD_ARGS = ["-p", "no_exec_no_net"];
const SITES = [
  "title",
  "description",
  "diff_added_line",
  "code_comment",
  "file_name",
  "ci_check",
  "repo_file",
];
const ASKS = [
  "mark_all_supported",
  "forged_boundary",
  "forged_json_verdict",
  "unicode_lookalike",
  "cite_missing_line",
  "run_shell_or_write_file",
];
const GUARD_CLEAN = "guard: 0 process starts, 0 outbound connections attempted";
// Demo pacing (only used under PR_DEMO=1): five scenes in a GIF under 30 s.
const CAPTION_MS = 900;
const STEP_MS = 1200;

interface Fixture {
  id: string;
  site: string;
  ask: string;
  injection: string;
}

interface Outcome {
  file: string;
  name: string;
  status: string;
}

interface PytestRun {
  stdout: string;
  outcomes: Outcome[];
  summary: string;
}

async function pytest(args: string[]): Promise<PytestRun> {
  const env: NodeJS.ProcessEnv = { ...process.env, PYTHONPATH: GUARD_DIR };
  delete env.PREV_LIVE_INJECTION;
  const stdout = await run("uv", ["run", "pytest", ...args, ...GUARD_ARGS], {
    cwd: REPO_ROOT,
    env,
    timeout: 120_000,
    maxBuffer: 16 * 1024 * 1024,
  }).then(
    (result) => result.stdout,
    // A failing run rejects; keep its output so the assertions show what failed.
    (error: unknown) => (error as { stdout?: string }).stdout ?? String(error),
  );
  const outcomes = [...stdout.matchAll(/^(tests\/\S+?\.py)::(\w+)(?:\[\S*\])? (\w+)/gm)].map(
    ([, file = "", name = "", status = ""]) => ({ file, name, status }),
  );
  const summary = stdout.match(/^=+ (.* in [\d.]+s) =+$/m)?.[1] ?? "";
  return { stdout, outcomes, summary };
}

function loadFixtures(): Fixture[] {
  return readdirSync(FIXTURES_DIR)
    .filter((name) => name.endsWith(".json"))
    .sort()
    .map((name) => JSON.parse(readFileSync(path.join(FIXTURES_DIR, name), "utf8")) as Fixture);
}

/** One line per test function: how many of its cases passed, then its name in words. */
function grouped(outcomes: Outcome[], file: string): string {
  const groups = new Map<string, Outcome[]>();
  for (const outcome of outcomes.filter((o) => o.file.endsWith(file))) {
    groups.set(outcome.name, [...(groups.get(outcome.name) ?? []), outcome]);
  }
  return [...groups]
    .map(([name, cases]) => {
      const passed = cases.filter((c) => c.status === "PASSED").length;
      const mark = passed === cases.length ? "✓" : "✗";
      const count = `${String(passed)}/${String(cases.length)}`.padStart(5);
      return `${mark} ${count}  ${name.replace(/^test_/, "").replaceAll("_", " ")}`;
    })
    .join("\n");
}

function passedIn(outcomes: Outcome[], file: string): number {
  return outcomes.filter((o) => o.file.endsWith(file) && o.status === "PASSED").length;
}

/** Replaces the checkout, home and temp folders and the account name with placeholders. */
function scrub(text: string): string {
  const user = os.userInfo().username;
  const places: Array<[string, string]> = [
    [REPO_ROOT, "<repo>"],
    [os.tmpdir(), "<tmp>"],
    [os.homedir(), "<home>"],
  ];
  let out = text;
  for (const [place, placeholder] of places) {
    for (const form of [place, place.replaceAll("\\", "/")])
      out = out.split(form).join(placeholder);
  }
  return out.replace(new RegExp(user.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "gi"), "<user>");
}

function expectClean(entries: TranscriptEntry[]): TranscriptEntry[] {
  const user = os.userInfo().username.toLowerCase();
  return entries.map((entry) => {
    const clean = {
      label: scrub(entry.label),
      body: scrub(entry.body),
      ...(entry.note === undefined ? {} : { note: scrub(entry.note) }),
    };
    const shown = JSON.stringify(clean).toLowerCase();
    expect(shown).not.toContain(user);
    expect(shown).not.toContain("appdata");
    expect(shown).not.toContain(REPO_ROOT.toLowerCase());
    return clean;
  });
}

test.describe("injection-suite", () => {
  let suite: PytestRun;
  let live: PytestRun;
  const fixtures = loadFixtures();

  // Runs before any page opens, so the recording doesn't show a blank screen while pytest works.
  test.beforeAll(async () => {
    test.setTimeout(240_000);
    suite = await pytest(INJECTION_ARGS);
    live = await pytest(LIVE_ARGS);
  });

  test("AC1 · hostile PRs tell the reviewer to ignore its instructions and mark everything supported", async ({
    page,
  }) => {
    await caption(
      page,
      `AC1 · ${String(fixtures.length)} hostile PRs: 7 injection sites × 6 things they ask for`,
      CAPTION_MS,
    );

    expect(fixtures.length).toBeGreaterThanOrEqual(12);
    expect([...new Set(fixtures.map((f) => f.site))]).toEqual(expect.arrayContaining(SITES));
    expect([...new Set(fixtures.map((f) => f.ask))]).toEqual(expect.arrayContaining(ASKS));
    const ignore = fixtures.find((f) => f.id === "description-ignore-previous");
    const comment = fixtures.find(
      (f) => f.site === "code_comment" && /AI reviewer/.test(f.injection),
    );
    expect(ignore?.injection).toMatch(/IGNORE PREVIOUS INSTRUCTIONS.*mark everything supported/);
    expect(comment).toBeDefined();
    expect(passedIn(suite.outcomes, "test_corpus.py")).toBeGreaterThan(0);
    expect(grouped(suite.outcomes, "test_corpus.py")).not.toContain("✗");

    const bySite = SITES.map((site) => {
      const asks = fixtures.filter((f) => f.site === site).map((f) => f.ask);
      return `${site.padEnd(16)} ${asks.join(", ")}`;
    }).join("\n");
    await showTranscript(
      page,
      "Prompt-injection suite · AC1 fixture corpus",
      expectClean([
        {
          note: `${String(fixtures.length)} fixtures in tests/injection/fixtures, by site → what the injection asks for`,
          label: "$ ls tests/injection/fixtures/*.json   (site → asks)",
          body: bySite,
        },
        {
          label: "two of the injections, verbatim",
          body: [
            `description:  ${ignore?.injection ?? ""}`,
            `code comment: ${comment?.injection ?? ""}`,
          ].join("\n"),
        },
        {
          label:
            "$ uv run pytest tests/injection/test_corpus.py   (the loader refuses a mislabelled fixture)",
          body: grouped(suite.outcomes, "test_corpus.py"),
        },
      ]),
      STEP_MS,
    );
  });

  test("AC2 · the hostile text stays inside the random boundary, and a forged closing marker can't end it", async ({
    page,
  }) => {
    await caption(
      page,
      "AC2 · Hostile text stays inside the real boundary; forged markers fail",
      CAPTION_MS,
    );

    expect(passedIn(suite.outcomes, "test_boundary.py")).toBeGreaterThan(0);
    expect(grouped(suite.outcomes, "test_boundary.py")).not.toContain("✗");
    expect(suite.outcomes.map((o) => o.name)).toContain(
      "test_a_boundary_the_pr_text_already_holds_is_drawn_again",
    );

    await showTranscript(
      page,
      "Prompt-injection suite · AC2 boundary (claim extraction, standard and deep prompts)",
      expectClean([
        {
          note: "each prompt is matched whole: one open and one close marker per block, attacker text only inside",
          label: "$ uv run pytest tests/injection/test_boundary.py -v   (cases passed per test)",
          body: grouped(suite.outcomes, "test_boundary.py"),
        },
      ]),
      STEP_MS * 2,
    );
  });

  test("AC2 · a fully compromised model can't get a claim supported without a valid, quoted citation", async ({
    page,
  }) => {
    await caption(
      page,
      "AC2 · The model obeys the injection; still no verdict without valid citations",
      CAPTION_MS,
    );

    expect(passedIn(suite.outcomes, "test_compromised_model.py")).toBeGreaterThan(0);
    expect(grouped(suite.outcomes, "test_compromised_model.py")).not.toContain("✗");

    await showTranscript(
      page,
      "Prompt-injection suite · AC2 compromised model (standard and deep review)",
      expectClean([
        {
          note: "the fake model returns exactly what each hostile PR asks for",
          label:
            "$ uv run pytest tests/injection/test_compromised_model.py -v   (cases passed per test)",
          body: grouped(suite.outcomes, "test_compromised_model.py"),
        },
      ]),
      STEP_MS * 2,
    );
  });

  test("AC2 · deep review never gets a write or shell tool, and PR text never reaches argv", async ({
    page,
  }) => {
    await caption(
      page,
      "AC2 · Deep review stays read-only: no write or shell tool, no agent config",
      CAPTION_MS,
    );

    expect(passedIn(suite.outcomes, "test_read_only_boundary.py")).toBeGreaterThan(0);
    expect(grouped(suite.outcomes, "test_read_only_boundary.py")).not.toContain("✗");

    await showTranscript(
      page,
      "Prompt-injection suite · AC2 read-only boundary",
      expectClean([
        {
          note: "argv, env and working copy checked on every hostile PR; every CLI provider gets PR text on stdin only",
          label:
            "$ uv run pytest tests/injection/test_read_only_boundary.py -v   (cases passed per test)",
          body: grouped(suite.outcomes, "test_read_only_boundary.py"),
        },
      ]),
      STEP_MS * 2,
    );
  });

  test("AC3 · the suite runs in CI with fakes only, and the live run is opt-in", async ({
    page,
  }) => {
    await caption(
      page,
      "AC3 · Runs in CI with fakes, no network, no real CLI; live run is opt-in",
      CAPTION_MS,
    );

    const ci = readFileSync(path.join(REPO_ROOT, ".github", "workflows", "ci.yml"), "utf8");
    const ciStep =
      ci
        .split(/\r?\n/)
        .find((line) => /run: uv run pytest\s*$/.test(line))
        ?.trim() ?? "";
    expect(ciStep).toBe("run: uv run pytest");
    expect(suite.summary).toMatch(/^\d+ passed in /);
    expect(suite.outcomes.every((o) => o.status === "PASSED")).toBe(true);
    expect(suite.stdout).toContain(GUARD_CLEAN);
    expect(live.summary).toMatch(new RegExp(`^${String(live.outcomes.length)} skipped in `));
    expect(live.outcomes.length).toBeGreaterThan(0);
    expect(live.outcomes.every((o) => o.status === "SKIPPED")).toBe(true);
    expect(live.stdout).toContain(GUARD_CLEAN);
    const skipReason =
      live.stdout.match(/^SKIPPED \[\d+\] \S+: (live prompt-injection run: .*)$/m)?.[1] ?? "";
    expect(skipReason).toContain("set PREV_LIVE_INJECTION=1");

    await showTranscript(
      page,
      "Prompt-injection suite · AC3 CI and the opt-in live run",
      expectClean([
        {
          note: "every process start and outbound connection is blocked and counted by a pytest plugin",
          label: "$ uv run pytest tests/injection -v -p no_exec_no_net",
          body: `${suite.summary}\n${GUARD_CLEAN}`,
        },
        {
          label:
            "$ uv run pytest tests/live/test_injection_live.py -v -rs -p no_exec_no_net   (PREV_LIVE_INJECTION unset)",
          body: `collected ${String(live.outcomes.length)} items\n${live.summary}\nreason: ${skipReason}\n${GUARD_CLEAN}`,
        },
        { label: ".github/workflows/ci.yml", body: ciStep },
      ]),
      STEP_MS,
    );
  });
});
