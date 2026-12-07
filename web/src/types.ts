/** Mirrors the runner's pydantic models in pr_evidence_reviewer.domain.pull_request. */

export interface PullRequestRef {
  owner: string;
  repo: string;
  number: number;
}

export interface CommitRef {
  ref: string;
  sha: string;
}

export interface ChangedFile {
  path: string;
  status: string;
  additions: number;
  deletions: number;
  previous_path: string | null;
  patch: string | null;
}

export interface CheckResult {
  name: string;
  source: "check_run" | "status";
  status: string;
  conclusion: string | null;
  url: string | null;
}

export interface PullRequestSnapshot {
  ref: PullRequestRef;
  title: string;
  body: string;
  author: string | null;
  state: string;
  draft: boolean;
  html_url: string;
  base: CommitRef;
  head: CommitRef;
  changed_files_count: number;
  files: ChangedFile[];
  checks: CheckResult[];
  scope_limitations: string[];
}

/** Mirrors pr_evidence_reviewer.domain.claims. */
export type ClaimKind =
  "behavior" | "test" | "performance" | "security" | "refactor" | "docs" | "other";

export interface Claim {
  id: string;
  quote: string;
  statement: string;
  kind: ClaimKind;
}

export interface ClaimSet {
  claims: Claim[];
  dropped_count: number;
  notes: string[];
  scope_limitations: string[];
  provider: string | null;
  model: string | null;
}

export interface ClaimsResponse {
  snapshot: PullRequestSnapshot;
  claims: ClaimSet;
}

/** Mirrors pr_evidence_reviewer.llm.base.ProviderStatus. */
export interface ProviderStatus {
  id: string;
  name: string;
  available: boolean;
  detail: string;
}

/** Mirrors pr_evidence_reviewer.domain.verdicts. */
export type ClaimStatus =
  "supported" | "contradicted" | "insufficient_evidence" | "analysis_failed";

export interface DiffCitation {
  kind: "diff";
  path: string;
  start_line: number;
  end_line: number;
}

/** Lines of a file at the head commit, which the pull request may not have changed. */
export interface CodeCitation {
  kind: "code";
  path: string;
  start_line: number;
  end_line: number;
  commit: string;
}

export interface CheckCitation {
  kind: "check";
  name: string;
  source: "check_run" | "status";
  status: string;
  conclusion: string | null;
}

export type Citation = DiffCitation | CodeCitation | CheckCitation;

/** Which review produced a verdict. Mirrors pr_evidence_reviewer.domain.verdicts.ReviewMode. */
export type ReviewMode = "standard" | "deep";

export interface ClaimVerdict {
  claim_id: string;
  status: ClaimStatus;
  mode: ReviewMode;
  explanation: string;
  citations: Citation[];
  missing_tests: string[];
  edge_cases: string[];
  dropped_citations: number;
  notes: string[];
}

export interface VerdictSet {
  head_sha: string;
  verdicts: ClaimVerdict[];
  dropped_citations: number;
  notes: string[];
  scope_limitations: string[];
  provider: string | null;
  model: string | null;
  packet_hash: string | null;
}

export interface VerdictsResponse {
  snapshot: PullRequestSnapshot;
  verdicts: VerdictSet;
}

/** Mirrors pr_evidence_reviewer.review.jobs: one background review and its progress. */
export type JobStatus = "queued" | "running" | "succeeded" | "failed" | "cancelled";
export type StepName = "fetch_pr" | "extract_claims" | "gather_evidence" | "assess_claims";
export type StepStatus = "pending" | "running" | "done" | "failed" | "skipped";

export interface ReviewStep {
  name: StepName;
  status: StepStatus;
  done: number | null;
  total: number | null;
}

/** Why a job failed. The message is one of the runner's fixed, user-safe reasons. */
export interface ReviewJobError {
  step: StepName;
  code: string;
  message: string;
}

/** What /api/claims and /api/verdicts return, together, once a job has succeeded. */
export interface ReviewReport {
  snapshot: PullRequestSnapshot;
  claims: ClaimSet;
  verdicts: VerdictSet;
}

export interface ReviewJob {
  id: string;
  status: JobStatus;
  mode: ReviewMode;
  provider: string;
  pr: PullRequestRef;
  head_sha: string | null;
  steps: ReviewStep[];
  cancel_requested: boolean;
  error: ReviewJobError | null;
  report: ReviewReport | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  expires_at: string | null;
}

/** Mirrors pr_evidence_reviewer.history.models: how many claims got each verdict. */
export interface VerdictTally {
  claims: number;
  supported: number;
  contradicted: number;
  insufficient_evidence: number;
  analysis_failed: number;
}

/** One saved review in the list. head_sha is the full commit id; the page shortens it. */
export interface HistoryItem {
  id: string;
  pr: PullRequestRef;
  title: string;
  head_sha: string;
  mode: ReviewMode;
  provider: string;
  model: string | null;
  started_at: string | null;
  finished_at: string;
  tally: VerdictTally;
}

/** A page of saved reviews, newest first. next_before asks for the older ones, when there are any. */
export interface HistoryPage {
  items: HistoryItem[];
  next_before: number | null;
}

export interface SavedReview {
  item: HistoryItem;
  report: ReviewReport;
}

/** Whether the pull request's head commit has moved since the saved review. */
export interface HeadCheck {
  stored_head: string;
  current_head: string;
  moved: boolean;
}
