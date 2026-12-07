/**
 * Evaluation harness (#29): a CLI transcript of the real `prev eval` command.
 *
 * `e2e/fixtures/eval_harness_demo.py` seeds synthetic case sets into a temp folder and runs
 * `cli.main(["eval", ...])` with the real GitHub client over a fake GitHub, a fake archive and a
 * scripted provider, so no real provider or GitHub is called. Every run happens in `beforeAll` (in
 * parallel, each in its own folder) so the recording stays short; each test asserts on that real
 * output and shows it under PR_DEMO=1.
 */
import { execFile } from "node:child_process";
import { randomBytes } from "node:crypto";
import { mkdtemp, readdir, readFile, rm, stat } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import { promisify } from "node:util";
import { expect, test } from "@playwright/test";
import { caption, showTranscript } from "./support/pr-demo";

const run = promisify(execFile);
const REPO_ROOT = path.resolve(import.meta.dirname, "..", "..");
const DRIVER = "web/e2e/fixtures/eval_harness_demo.py";
const STEP_MS = 1000;
// A fresh marker per run, planted in the private case's repository, title and quotes.
const SENTINEL = `zqx${randomBytes(4).toString("hex")}`;
const TUNING_IDS = ["py-uploader-11", "ts-web-12"];
const HELDOUT_IDS = ["go-api-13"];

interface Outcome {
  code: number;
  stdout: string;
  stderr: string;
}
interface Ratio {
  count: number;
  of: number;
}
interface ModeResult {
  overall: {
    agreement: Ratio;
    false_reassurance: Ratio;
    unsupported_caught: Ratio;
    review_seconds: { median: number; max: number; total: number; cases: number } | null;
  };
  claims: unknown[];
}
interface Report {
  split: string;
  case_set: string;
  modes: string[];
  case_ids: string[];
  results: Record<string, ModeResult>;
}

let base = "";
const runs = {} as Record<
  "valid" | "extraField" | "defaultRun" | "heldout" | "mismatch" | "both" | "private",
  Outcome
>;
const dirs = {} as Record<
  "valid" | "extraField" | "split" | "mismatch" | "both" | "private",
  string
>;

async function execute(file: string, args: string[], cwd = REPO_ROOT): Promise<Outcome> {
  try {
    const { stdout, stderr } = await run(file, args, {
      cwd,
      encoding: "utf8",
      env: { ...process.env, PYTHONPATH: REPO_ROOT, PYTHONUNBUFFERED: "1" },
      timeout: 90_000,
    });
    return { code: 0, stdout, stderr };
  } catch (error) {
    const failed = error as { code?: unknown; stdout?: string; stderr?: string };
    if (typeof failed.code !== "number") throw error;
    return { code: failed.code, stdout: failed.stdout ?? "", stderr: failed.stderr ?? "" };
  }
}

async function seeded(name: string, variant: string): Promise<string> {
  const dir = path.join(base, name);
  const seed = await execute("uv", ["run", "python", DRIVER, "seed", dir, variant, SENTINEL]);
  expect(seed.code, seed.stderr).toBe(0);
  return dir;
}

function prevEval(dir: string, ...args: string[]): Promise<Outcome> {
  return execute("uv", ["run", "python", DRIVER, "eval", dir, ...args]);
}

function lines(text: string): string[] {
  return text.split(/\r?\n/).filter((line) => line.trim() !== "");
}

/** The `index`-th non-blank line of `text`; fails the test if there isn't one. */
function lineOf(text: string, index: number): string {
  const value = lines(text)[index];
  if (value === undefined) throw new Error(`expected at least ${String(index + 1)} output lines`);
  return value;
}

function resultOf(json: Report, mode: string): ModeResult {
  const result = json.results[mode];
  if (result === undefined) throw new Error(`no ${mode} results in the report`);
  return result;
}

/** Readable paths in the transcript: the temp folder becomes `<tmp>`. */
function short(text: string): string {
  return text.split(base).join("<tmp>");
}

async function report(outcome: Outcome): Promise<Report> {
  const jsonPath = lineOf(outcome.stdout, 1);
  expect(jsonPath).toMatch(/\.json$/);
  return JSON.parse(await readFile(jsonPath, "utf-8")) as Report;
}

async function exists(target: string): Promise<boolean> {
  return stat(target).then(
    () => true,
    () => false,
  );
}

/** Every file and folder under `root`, skipping `skip`, whose name or bytes hold `needle`. */
async function mentioning(
  root: string,
  needle: string,
  skip: string,
): Promise<{ hits: string[]; scanned: number }> {
  const hits: string[] = [];
  let scanned = 0;
  const marker = Buffer.from(needle);
  async function walk(folder: string): Promise<void> {
    for (const entry of await readdir(folder, { withFileTypes: true })) {
      const full = path.join(folder, entry.name);
      if (path.resolve(full) === path.resolve(skip)) continue;
      if (entry.name.toLowerCase().includes(needle)) hits.push(full);
      if (entry.isDirectory()) await walk(full);
      else if (entry.isFile()) {
        scanned += 1;
        if ((await readFile(full)).includes(marker)) hits.push(full);
      }
    }
  }
  await walk(root);
  return { hits, scanned };
}

/** The JSON log lines on stderr, reduced to their messages: enough to show what was logged. */
function logSummary(stderr: string): string {
  const messages = lines(stderr).map((line) => (JSON.parse(line) as { message: string }).message);
  return `${String(messages.length)} JSON log lines: ${[...new Set(messages)].join(", ")}`;
}

test.describe.configure({ mode: "serial" });

test.describe("Evaluation harness (#29)", () => {
  test.beforeAll(async () => {
    test.setTimeout(240_000);
    base = await mkdtemp(path.join(tmpdir(), "prev-eval-harness-"));
    [dirs.valid, dirs.extraField, dirs.split, dirs.mismatch, dirs.both, dirs.private] =
      await Promise.all([
        seeded("valid", "valid"),
        seeded("extra-field", "extra-field"),
        seeded("split", "valid"),
        seeded("mismatch", "split-mismatch"),
        seeded("both", "valid"),
        seeded("private", "valid"),
      ]);
    [
      runs.valid,
      runs.extraField,
      runs.defaultRun,
      runs.heldout,
      runs.mismatch,
      runs.both,
      runs.private,
    ] = await Promise.all([
      prevEval(dirs.valid),
      prevEval(dirs.extraField),
      prevEval(dirs.split),
      prevEval(dirs.split, "--split", "heldout"),
      prevEval(dirs.mismatch),
      prevEval(dirs.both, "--mode", "both"),
      prevEval(dirs.private, "--cases", "private", "--mode", "both"),
    ]);
  });

  test.afterAll(async () => {
    if (base) await rm(base, { recursive: true, force: true });
  });

  test("AC1 · case format: a valid set runs, an unknown field exits 2, evals/private/ is gitignored", async ({
    page,
  }) => {
    await caption(
      page,
      "AC1 · strict case format under evals/public/ and a gitignored evals/private/",
    );
    const valid = runs.valid;
    expect(valid.code, valid.stderr).toBe(0);
    const markdown = lineOf(valid.stdout, 0);
    const json = lineOf(valid.stdout, 1);
    expect(markdown).toMatch(/-claude_code-standard-tuning\.md$/);
    expect(json).toMatch(/-claude_code-standard-tuning\.json$/);
    expect(path.dirname(json)).toBe(path.join(dirs.valid, "evals", "public", "results"));
    expect(await exists(markdown)).toBe(true);

    const extra = runs.extraField;
    expect(extra.code).toBe(2);
    expect(extra.stdout).toBe("");
    expect(extra.stderr).toContain("py-uploader-11.json: reviewer_mood (extra_forbidden)");
    expect(await exists(path.join(dirs.extraField, "evals", "public", "results"))).toBe(false);

    const ignored = await execute("git", [
      "check-ignore",
      "--no-index",
      "evals/private/cases/x.json",
    ]);
    expect(ignored.code).toBe(0);
    expect(ignored.stdout.trim()).toBe("evals/private/cases/x.json");
    const committed = await execute("git", [
      "check-ignore",
      "--no-index",
      "evals/public/cases/x.json",
    ]);
    expect(committed.code).toBe(1);

    await showTranscript(
      page,
      "Case format and the gitignored private folder",
      [
        {
          label: "$ prev eval",
          body: short(valid.stdout),
          note: "AC1 · a valid public set runs (exit 0)",
        },
        {
          label: "$ prev eval   # a case with a field the schema doesn't know",
          body: `exit ${String(extra.code)}\n${extra.stderr}`,
          note: "AC1 · strict schema: unknown field refused, nothing written",
        },
        {
          label: "$ git check-ignore --no-index <path>   # once for each path",
          body: `${ignored.stdout.trim()}   (ignored, exit ${String(ignored.code)})\nevals/public/cases/x.json   (not ignored, exit ${String(committed.code)})`,
          note: "AC1 · private cases can't be committed; public ones can",
        },
      ],
      STEP_MS,
    );
  });

  test("AC2 · tuning by default, --split heldout explicit, and a split.json mismatch exits 2", async ({
    page,
  }) => {
    await caption(page, "AC2 · tuning and held-out cases never mix");
    expect(runs.defaultRun.code, runs.defaultRun.stderr).toBe(0);
    const tuning = await report(runs.defaultRun);
    expect(tuning.split).toBe("tuning");
    expect(tuning.case_ids).toEqual(TUNING_IDS);

    expect(runs.heldout.code, runs.heldout.stderr).toBe(0);
    const heldout = await report(runs.heldout);
    expect(heldout.split).toBe("heldout");
    expect(heldout.case_ids).toEqual(HELDOUT_IDS);
    expect(lineOf(runs.heldout.stdout, 1)).toMatch(/-standard-heldout\.json$/);

    const mismatch = runs.mismatch;
    expect(mismatch.code).toBe(2);
    expect(mismatch.stdout).toBe("");
    expect(mismatch.stderr).toMatch(/split/i);
    expect(await exists(path.join(dirs.mismatch, "evals", "public", "results"))).toBe(false);

    await showTranscript(
      page,
      "Split discipline",
      [
        {
          label: "$ prev eval",
          body: `${short(lineOf(runs.defaultRun.stdout, 1))}\ncase_ids: ${JSON.stringify(tuning.case_ids)}  split: ${tuning.split}`,
          note: "AC2 · the default run scores tuning cases only",
        },
        {
          label: "$ prev eval --split heldout",
          body: `${short(lineOf(runs.heldout.stdout, 1))}\ncase_ids: ${JSON.stringify(heldout.case_ids)}  split: ${heldout.split}`,
          note: "AC2 · held-out cases run only when asked for",
        },
        {
          label: "$ prev eval   # a case's split disagrees with split.json",
          body: `exit ${String(mismatch.code)}\n${mismatch.stderr}`,
          note: "AC2 · a mismatch is an error, not a silent pick",
        },
      ],
      STEP_MS,
    );
  });

  test("AC3 · --mode both writes md + json with agreement, false reassurance, caught, time, side by side", async ({
    page,
  }) => {
    await caption(page, "AC3 · prev eval --mode both: metrics per provider and mode, side by side");
    const both = runs.both;
    expect(both.code, both.stderr).toBe(0);
    const out = lines(both.stdout);
    const markdownPath = lineOf(both.stdout, 0);
    expect(out).toHaveLength(4);
    expect(markdownPath).toMatch(/-claude_code-both-tuning\.md$/);
    expect(out[2]).toMatch(
      /^standard: agreement 75\.0% \(3\/4\); false reassurance 33\.3% \(1\/3\); unsupported caught 66\.7% \(2\/3\); review time median 0\.\d s/,
    );
    expect(out[3]).toMatch(
      /^deep: agreement 100\.0% \(4\/4\); false reassurance 0\.0% \(0\/3\); unsupported caught 100\.0% \(3\/3\); review time median 0\.\d s/,
    );

    const markdown = await readFile(markdownPath, "utf-8");
    const expectedRows = [
      "| Metric | standard | deep |",
      "| Agreement | 75.0% (3/4) | 100.0% (4/4) |",
      "| False reassurance (lower is better) | 33.3% (1/3) | 0.0% (0/3) |",
      "| Unsupported claims caught | 66.7% (2/3) | 100.0% (3/3) |",
      "| Cases scored | 2 | 2 |",
      "| Claims scored | 4 | 4 |",
    ];
    for (const row of expectedRows) expect(markdown).toContain(row);
    expect(markdown).toMatch(/\| Review time, median \| \d+\.\d s \| \d+\.\d s \|/);

    const json = await report(both);
    expect(json.modes).toEqual(["standard", "deep"]);
    const expected = {
      standard: { agreement: [3, 4], false_reassurance: [1, 3], unsupported_caught: [2, 3] },
      deep: { agreement: [4, 4], false_reassurance: [0, 3], unsupported_caught: [3, 3] },
    };
    for (const [mode, metrics] of Object.entries(expected)) {
      const overall = resultOf(json, mode).overall;
      for (const [name, [count, of]] of Object.entries(metrics)) {
        expect(overall[name as keyof typeof metrics], `${mode} ${name}`).toEqual(
          expect.objectContaining({ count, of }),
        );
      }
      // The fake provider pauses 0.2 s per call, so every case's review time is at least that.
      expect(overall.review_seconds?.cases).toBe(2);
      expect(overall.review_seconds?.median).toBeGreaterThanOrEqual(0.2);
      expect(resultOf(json, mode).claims).toHaveLength(4);
    }

    const headline = markdown.slice(
      markdown.indexOf("## Headline"),
      markdown.indexOf("| Cases skipped"),
    );
    await showTranscript(
      page,
      "Metrics report, standard vs deep",
      [
        {
          label: "$ prev eval --mode both",
          body: short(both.stdout),
          note: "AC3 · stdout: report paths and headline numbers",
        },
        {
          label: `$ cat ${path.basename(markdownPath)}`,
          body: headline.trim(),
          note: "AC3 · the Markdown report puts the two modes side by side",
        },
      ],
      STEP_MS * 2,
    );
  });

  test("AC4 · a private run leaves no private content outside evals/private/", async ({ page }) => {
    await caption(page, "AC4 · private case content never leaves evals/private/");
    const privateRun = runs.private;
    expect(privateRun.code, privateRun.stderr).toBe(0);
    const privateDir = path.join(dirs.private, "evals", "private");
    expect(path.dirname(lineOf(privateRun.stdout, 0))).toBe(path.join(privateDir, "results"));
    expect(path.dirname(lineOf(privateRun.stdout, 1))).toBe(path.join(privateDir, "results"));
    expect((privateRun.stdout + privateRun.stderr).toLowerCase()).not.toContain(SENTINEL);
    expect(privateRun.stderr).toContain("Eval case finished");

    // Positive control: the marker really is in the private case and its report, so the scan can find it.
    const inside = await mentioning(privateDir, SENTINEL, path.join(privateDir, "nothing-skipped"));
    expect(inside.hits.length).toBeGreaterThan(0);
    expect((await report(privateRun)).case_ids).toEqual([`py-${SENTINEL}repo-7`]);

    const outside = await mentioning(dirs.private, SENTINEL, privateDir);
    expect(outside.hits).toEqual([]);
    expect(outside.scanned).toBeGreaterThan(0);
    const publicResults = path.join(dirs.private, "evals", "public", "results");
    expect(await exists(publicResults)).toBe(false);

    // The marker itself is never put on screen.
    await showTranscript(
      page,
      "Private run: nothing leaves evals/private/",
      [
        {
          label: "$ prev eval --cases private --mode both",
          body: short(privateRun.stdout),
          note: "AC4 · stdout: only the private report paths and aggregate numbers",
        },
        {
          label: "stderr",
          body: `${logSummary(privateRun.stderr)}\nprivate marker in stdout or stderr: no`,
          note: "AC4 · logs carry counts only, no case ids or PR text",
        },
        {
          label: "scan of every file outside evals/private/",
          body:
            `files scanned: ${String(outside.scanned)}; holding the private marker: ${String(outside.hits.length)}\n` +
            `files inside evals/private/ holding it (control): ${String(inside.hits.length)}\n` +
            `evals/public/results/: ${(await exists(publicResults)) ? "present" : "absent"}`,
          note: "AC4 · nothing outside evals/private/, and no public results",
        },
      ],
      STEP_MS,
    );
  });
});
