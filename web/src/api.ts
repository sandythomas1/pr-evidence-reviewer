import type {
  Claim,
  ClaimsResponse,
  HeadCheck,
  HistoryPage,
  ProviderStatus,
  PullRequestSnapshot,
  ReviewJob,
  SavedReview,
  VerdictsResponse,
} from "./types";

/** An API failure whose message is safe and useful to show the user. */
export class ApiError extends Error {
  readonly code: string;

  constructor(message: string, code: string) {
    super(message);
    this.name = "ApiError";
    this.code = code;
  }
}

/** A message safe to show the user: the runner's own words, never raw exception text. */
export const errorMessage = (error: unknown): string =>
  error instanceof ApiError ? error.message : "Something went wrong. Try again.";

const UNREACHABLE =
  "Couldn't reach the local runner. Check that `prev serve` is still running, then try again.";

function errorDetail(body: unknown): { code: string; message: string } | null {
  if (typeof body !== "object" || body === null || !("error" in body)) return null;
  const error = body.error;
  if (typeof error !== "object" || error === null) return null;
  const code = "code" in error && typeof error.code === "string" ? error.code : "error";
  const message = "message" in error && typeof error.message === "string" ? error.message : null;
  return message ? { code, message } : null;
}

const BAD_REPLY = "The runner sent back a reply that couldn't be read.";

interface Reply {
  response: Response;
  body: unknown;
}

async function send(path: string, init: RequestInit, fetchImpl: typeof fetch): Promise<Reply> {
  let response: Response;
  try {
    response = await fetchImpl(path, init);
  } catch {
    throw new ApiError(UNREACHABLE, "runner_unreachable");
  }
  const body: unknown = await response.json().catch(() => null);
  return { response, body };
}

/** The reply's body, or the runner's error as an ApiError. */
function readReply({ response, body }: Reply): unknown {
  if (!response.ok) {
    const detail = errorDetail(body);
    throw new ApiError(
      detail?.message ?? `The runner returned an error (${String(response.status)}). Try again.`,
      detail?.code ?? "error",
    );
  }
  if (body === null) {
    throw new ApiError(BAD_REPLY, "bad_reply");
  }
  return body;
}

async function requestJson<T>(
  path: string,
  init: RequestInit,
  fetchImpl: typeof fetch,
): Promise<T> {
  return readReply(await send(path, init, fetchImpl)) as T;
}

type ReviewIdSource = Pick<Crypto, "getRandomValues"> & { randomUUID?: () => string };

/**
 * A new id for one review. Every request that makes up the review sends it as X-Review-Id, so the
 * runner's log lines for that review can be found together. randomUUID only exists on secure pages,
 * so a runner opened over plain http on another address falls back to random hex.
 */
export function newReviewId(source: ReviewIdSource = crypto): string {
  if (source.randomUUID) return source.randomUUID();
  const bytes = source.getRandomValues(new Uint8Array(16));
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
}

function postJson<T>(
  path: string,
  payload: unknown,
  reviewId: string | null,
  fetchImpl: typeof fetch,
): Promise<T> {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (reviewId !== null) headers["X-Review-Id"] = reviewId;
  return requestJson<T>(
    path,
    { method: "POST", headers, body: JSON.stringify(payload) },
    fetchImpl,
  );
}

export function fetchSnapshot(
  prUrl: string,
  reviewId: string | null = null,
  fetchImpl: typeof fetch = fetch,
): Promise<PullRequestSnapshot> {
  return postJson<PullRequestSnapshot>("/api/snapshots", { pr_url: prUrl }, reviewId, fetchImpl);
}

/** The model providers this machine offers, in the runner's order, each saying whether it's ready. */
export function fetchProviders(fetchImpl: typeof fetch = fetch): Promise<ProviderStatus[]> {
  return requestJson<ProviderStatus[]>("/api/providers", { method: "GET" }, fetchImpl);
}

/**
 * Slower than fetchSnapshot: the runner asks the model to pull the claims out of the PR text.
 * Without a provider id the runner uses the first ready one.
 */
export function fetchClaims(
  prUrl: string,
  providerId: string | null = null,
  reviewId: string | null = null,
  fetchImpl: typeof fetch = fetch,
): Promise<ClaimsResponse> {
  const payload = providerId === null ? { pr_url: prUrl } : { pr_url: prUrl, provider: providerId };
  return postJson<ClaimsResponse>("/api/claims", payload, reviewId, fetchImpl);
}

/**
 * Slow too: the runner fetches the pull request again and asks the model to check each claim.
 * Pass the same provider id as fetchClaims so one model handles the whole review.
 */
export function fetchVerdicts(
  prUrl: string,
  claims: Claim[],
  providerId: string | null = null,
  reviewId: string | null = null,
  fetchImpl: typeof fetch = fetch,
): Promise<VerdictsResponse> {
  const payload =
    providerId === null
      ? { pr_url: prUrl, claims }
      : { pr_url: prUrl, claims, provider: providerId };
  return postJson<VerdictsResponse>("/api/verdicts", payload, reviewId, fetchImpl);
}

const REVIEWS_PATH = "/api/reviews";
// Starting and cancelling a review are writes: the runner refuses them without this header, which a
// page on another site can't add without a preflight the runner never answers.
const WRITE_HEADERS = { "X-Requested-With": "prev" };
// The shape of every review id the runner hands out. Anything else never goes into a URL path.
const JOB_ID = /^[0-9a-f]{32}$/;

function reviewPath(jobId: string): string {
  if (!JOB_ID.test(jobId)) throw new ApiError(BAD_REPLY, "bad_reply");
  return `${REVIEWS_PATH}/${jobId}`;
}

/** The id of the review already running for this pull request, from a 409 reply. */
function runningJobId(body: unknown): string | null {
  if (typeof body !== "object" || body === null || !("job_id" in body)) return null;
  return typeof body.job_id === "string" ? body.job_id : null;
}

/**
 * Start a standard review of the pull request in the background. If one is already running for
 * it, the runner answers 409 with that review's id, and this returns that review instead.
 * Without a provider id the runner uses the first ready one.
 */
export async function startReview(
  prUrl: string,
  providerId: string | null = null,
  reviewId: string | null = null,
  fetchImpl: typeof fetch = fetch,
): Promise<ReviewJob> {
  const payload =
    providerId === null
      ? { pr_url: prUrl, mode: "standard" }
      : { pr_url: prUrl, provider: providerId, mode: "standard" };
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...WRITE_HEADERS,
  };
  if (reviewId !== null) headers["X-Review-Id"] = reviewId;
  const reply = await send(
    REVIEWS_PATH,
    { method: "POST", headers, body: JSON.stringify(payload) },
    fetchImpl,
  );
  const running = reply.response.status === 409 ? runningJobId(reply.body) : null;
  if (running !== null) return fetchReview(running, fetchImpl);
  return readReply(reply) as ReviewJob;
}

/** The review's status, each step's progress, and the report once it has succeeded. */
export async function fetchReview(
  jobId: string,
  fetchImpl: typeof fetch = fetch,
): Promise<ReviewJob> {
  return await requestJson<ReviewJob>(reviewPath(jobId), { method: "GET" }, fetchImpl);
}

/**
 * Ask the runner to stop the review. It waits a moment for the review to end, so the reply is
 * usually cancelled, but can still be running (stopping) or already finished.
 */
export async function cancelReview(
  jobId: string,
  fetchImpl: typeof fetch = fetch,
): Promise<ReviewJob> {
  const init = { method: "DELETE", headers: WRITE_HEADERS };
  return await requestJson<ReviewJob>(reviewPath(jobId), init, fetchImpl);
}

const HISTORY_PATH = "/api/history";

/** A saved review's id is the id of the review that produced it, so it has the same shape. */
function savedReviewPath(id: string, suffix = ""): string {
  if (!JOB_ID.test(id)) throw new ApiError(BAD_REPLY, "bad_reply");
  return `${HISTORY_PATH}/${id}${suffix}`;
}

/**
 * A page of saved reviews, newest first. Pass the last page's next_before to get the ones older
 * than it.
 */
export async function fetchHistory(
  before: number | null = null,
  fetchImpl: typeof fetch = fetch,
): Promise<HistoryPage> {
  if (before !== null && !(Number.isSafeInteger(before) && before >= 1)) {
    throw new ApiError(BAD_REPLY, "bad_reply");
  }
  const path = before === null ? HISTORY_PATH : `${HISTORY_PATH}?before=${String(before)}`;
  return await requestJson<HistoryPage>(path, { method: "GET" }, fetchImpl);
}

/** One saved review: its place in the list and its full report. */
export async function fetchSavedReview(
  id: string,
  fetchImpl: typeof fetch = fetch,
): Promise<SavedReview> {
  return await requestJson<SavedReview>(savedReviewPath(id), { method: "GET" }, fetchImpl);
}

/** Whether the pull request has new commits since the saved review. The runner asks GitHub once. */
export async function checkHead(id: string, fetchImpl: typeof fetch = fetch): Promise<HeadCheck> {
  return await requestJson<HeadCheck>(savedReviewPath(id, "/head"), { method: "GET" }, fetchImpl);
}

/** Delete one saved review for good. The runner answers with no body. */
export async function deleteSavedReview(
  id: string,
  fetchImpl: typeof fetch = fetch,
): Promise<void> {
  const reply = await send(
    savedReviewPath(id),
    { method: "DELETE", headers: WRITE_HEADERS },
    fetchImpl,
  );
  if (!reply.response.ok) readReply(reply);
}
