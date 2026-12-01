import type {
  Claim,
  ClaimsResponse,
  ProviderStatus,
  PullRequestSnapshot,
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

async function requestJson<T>(
  path: string,
  init: RequestInit,
  fetchImpl: typeof fetch,
): Promise<T> {
  let response: Response;
  try {
    response = await fetchImpl(path, init);
  } catch {
    throw new ApiError(UNREACHABLE, "runner_unreachable");
  }

  const body: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = errorDetail(body);
    throw new ApiError(
      detail?.message ?? `The runner returned an error (${String(response.status)}). Try again.`,
      detail?.code ?? "error",
    );
  }
  if (body === null) {
    throw new ApiError("The runner sent back a reply that couldn't be read.", "bad_reply");
  }
  return body as T;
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
