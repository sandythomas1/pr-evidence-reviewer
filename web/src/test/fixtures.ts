import type {
  ClaimSet,
  CodeCitation,
  HistoryItem,
  ProviderStatus,
  PullRequestSnapshot,
  ReviewJob,
  ReviewStep,
  SavedReview,
  StepName,
  StepStatus,
  VerdictSet,
} from "../types";

export const HEAD_SHA = "a".repeat(40);
export const BASE_SHA = "b".repeat(40);

export function makeSnapshot(overrides: Partial<PullRequestSnapshot> = {}): PullRequestSnapshot {
  return {
    ref: { owner: "octo-org", repo: "widgets", number: 42 },
    title: "Add retry to the upload client",
    body: "Retries failed uploads three times.",
    author: "octocat",
    state: "open",
    draft: false,
    html_url: "https://github.com/octo-org/widgets/pull/42",
    base: { ref: "main", sha: BASE_SHA },
    head: { ref: "feature/retry", sha: HEAD_SHA },
    changed_files_count: 2,
    files: [
      {
        path: "src/upload.py",
        status: "modified",
        additions: 12,
        deletions: 3,
        previous_path: null,
        patch: "@@",
      },
      {
        path: "tests/test_upload.py",
        status: "renamed",
        additions: 20,
        deletions: 0,
        previous_path: "tests/test_client.py",
        patch: "@@",
      },
    ],
    checks: [
      { name: "lint", source: "check_run", status: "completed", conclusion: "success", url: null },
      { name: "tests", source: "check_run", status: "completed", conclusion: "failure", url: null },
      { name: "deploy-preview", source: "status", status: "pending", conclusion: null, url: null },
    ],
    scope_limitations: [],
    ...overrides,
  };
}

export function makeClaimSet(overrides: Partial<ClaimSet> = {}): ClaimSet {
  return {
    claims: [
      {
        id: "c1",
        quote: "Retries failed uploads three times.",
        statement: "A failed upload is retried up to three times.",
        kind: "behavior",
      },
      {
        id: "c2",
        quote: "Adds a unit test for the retry loop.",
        statement: "A unit test covers the retry loop.",
        kind: "test",
      },
    ],
    dropped_count: 0,
    notes: [],
    scope_limitations: [],
    provider: "claude_code",
    model: "claude-opus-5-5",
    ...overrides,
  };
}

export function makeProviders(): ProviderStatus[] {
  return [
    {
      id: "claude_code",
      name: "Claude Code",
      available: true,
      detail: "Found at /usr/local/bin/claude.",
    },
    {
      id: "codex",
      name: "Codex",
      available: false,
      detail: "Codex isn't installed. Install the Codex CLI, run `codex login`, then try again.",
    },
    {
      id: "gemini",
      name: "Gemini CLI",
      available: true,
      detail:
        "Found at /usr/local/bin/gemini. With a free Google account, Google may use what you " +
        "send to improve its products, so avoid it for private repositories.",
    },
  ];
}

export function makeVerdictSet(overrides: Partial<VerdictSet> = {}): VerdictSet {
  return {
    head_sha: HEAD_SHA,
    verdicts: [
      {
        claim_id: "c1",
        status: "supported",
        mode: "standard",
        explanation: "The upload loop now tries three times before giving up.",
        citations: [
          { kind: "diff", path: "src/upload.py", start_line: 10, end_line: 14 },
          {
            kind: "check",
            name: "lint",
            source: "check_run",
            status: "completed",
            conclusion: "success",
          },
        ],
        missing_tests: ["A test where every attempt fails."],
        edge_cases: ["A timeout on the last attempt."],
        dropped_citations: 0,
        notes: [],
      },
      {
        claim_id: "c2",
        status: "insufficient_evidence",
        mode: "standard",
        explanation: "The test file changed, but the tests check failed.",
        citations: [],
        missing_tests: [],
        edge_cases: [],
        dropped_citations: 1,
        notes: [
          "1 citation was left out because it couldn't be confirmed against the code or CI checks at this commit, so it isn't listed as evidence.",
        ],
      },
    ],
    dropped_citations: 1,
    notes: [
      "1 citation in all was left out because it couldn't be confirmed against the code or CI checks at this commit.",
    ],
    scope_limitations: [],
    provider: "claude_code",
    model: "claude-opus-5-5",
    packet_hash: null,
    ...overrides,
  };
}

export const PROVIDER_FAILED_NOTE =
  "The model provider failed before it assessed this claim, so it has no verdict.";
export const PROVIDER_FAILURE_NOTE =
  "Claude Code couldn't assess the claims, so every claim is marked as analysis failed. Claude " +
  "Code didn't finish within 300 seconds. Try again. If it keeps failing, choose another model " +
  "provider.";

/** What the runner returns when the model provider fails: every claim analysis failed, one note. */
export function makeFailedVerdictSet(): VerdictSet {
  return makeVerdictSet({
    verdicts: ["c1", "c2"].map((claimId) => ({
      claim_id: claimId,
      status: "analysis_failed",
      mode: "standard",
      explanation: "",
      citations: [],
      missing_tests: [],
      edge_cases: [],
      dropped_citations: 0,
      notes: [PROVIDER_FAILED_NOTE],
    })),
    dropped_citations: 0,
    notes: [PROVIDER_FAILURE_NOTE],
    model: null,
  });
}

export function makeCodeCitation(overrides: Partial<CodeCitation> = {}): CodeCitation {
  return {
    kind: "code",
    path: "src/retry.py",
    start_line: 3,
    end_line: 8,
    commit: HEAD_SHA,
    ...overrides,
  };
}

export const JOB_ID = "0123456789abcdef0123456789abcdef";
export const OTHER_JOB_ID = "fedcba9876543210fedcba9876543210";

const STEP_NAMES: StepName[] = ["fetch_pr", "extract_claims", "gather_evidence", "assess_claims"];

/** The four steps in order, with the given statuses; counts go on the last step when given. */
export function makeSteps(
  statuses: [StepStatus, StepStatus, StepStatus, StepStatus],
  counts: { done: number; total: number } | null = null,
): ReviewStep[] {
  return STEP_NAMES.map((name, index) => ({
    name,
    status: statuses[index] ?? "pending",
    done: name === "assess_claims" && counts ? counts.done : null,
    total: name === "assess_claims" && counts ? counts.total : null,
  }));
}

/** A job the runner has just accepted: queued, nothing started. */
export function makeJob(overrides: Partial<ReviewJob> = {}): ReviewJob {
  return {
    id: JOB_ID,
    status: "queued",
    mode: "standard",
    provider: "claude_code",
    pr: { owner: "octo-org", repo: "widgets", number: 42 },
    head_sha: null,
    steps: makeSteps(["pending", "pending", "pending", "pending"]),
    cancel_requested: false,
    error: null,
    report: null,
    created_at: "2026-12-07T01:00:00Z",
    started_at: null,
    finished_at: null,
    expires_at: null,
    ...overrides,
  };
}

/** A finished job whose report holds the usual snapshot, claims and verdicts. */
export function makeSucceededJob(overrides: Partial<ReviewJob> = {}): ReviewJob {
  return makeJob({
    status: "succeeded",
    head_sha: HEAD_SHA,
    steps: makeSteps(["done", "done", "done", "done"], { done: 2, total: 2 }),
    report: { snapshot: makeSnapshot(), claims: makeClaimSet(), verdicts: makeVerdictSet() },
    started_at: "2026-12-07T01:00:01Z",
    finished_at: "2026-12-07T01:02:00Z",
    expires_at: "2026-12-07T02:02:00Z",
    ...overrides,
  });
}

export const OTHER_HEAD_SHA = "c".repeat(40);

/** One saved review in the list: the usual pull request, checked at HEAD_SHA. */
export function makeHistoryItem(overrides: Partial<HistoryItem> = {}): HistoryItem {
  return {
    id: JOB_ID,
    pr: { owner: "octo-org", repo: "widgets", number: 42 },
    title: "Add retry to the upload client",
    head_sha: HEAD_SHA,
    mode: "standard",
    provider: "claude_code",
    model: "claude-opus-5-5",
    started_at: "2026-12-07T01:00:01Z",
    finished_at: "2026-12-07T01:02:00Z",
    tally: {
      claims: 2,
      supported: 1,
      contradicted: 0,
      insufficient_evidence: 1,
      analysis_failed: 0,
    },
    ...overrides,
  };
}

/** A saved review with the usual report, matching makeHistoryItem's tally. */
export function makeSavedReview(item: HistoryItem = makeHistoryItem()): SavedReview {
  return {
    item,
    report: { snapshot: makeSnapshot(), claims: makeClaimSet(), verdicts: makeVerdictSet() },
  };
}
