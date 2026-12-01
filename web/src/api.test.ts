import {
  ApiError,
  fetchClaims,
  fetchProviders,
  fetchSnapshot,
  fetchVerdicts,
  newReviewId,
} from "./api";
import { makeClaimSet, makeProviders, makeSnapshot, makeVerdictSet } from "./test/fixtures";

const LINK = "https://github.com/octo-org/widgets/pull/42";

function respond(status: number, body: unknown): typeof fetch {
  return vi.fn(() => Promise.resolve(new Response(JSON.stringify(body), { status })));
}

describe("fetchSnapshot", () => {
  it("posts the link to the runner and returns the snapshot", async () => {
    const snapshot = makeSnapshot();
    const fetchImpl = respond(200, snapshot);

    await expect(fetchSnapshot(LINK, null, fetchImpl)).resolves.toEqual(snapshot);
    expect(fetchImpl).toHaveBeenCalledWith("/api/snapshots", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pr_url: LINK }),
    });
  });

  it("surfaces the runner's error message and code", async () => {
    const fetchImpl = respond(404, {
      error: { code: "github_not_found", message: "Couldn't find octo-org/widgets#42." },
    });

    const error: unknown = await fetchSnapshot(LINK, null, fetchImpl).catch((e: unknown) => e);

    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).message).toBe("Couldn't find octo-org/widgets#42.");
    expect((error as ApiError).code).toBe("github_not_found");
  });

  it("falls back to a generic message when the error body isn't the envelope", async () => {
    await expect(fetchSnapshot(LINK, null, respond(500, "<html>"))).rejects.toThrow(
      "The runner returned an error (500). Try again.",
    );
  });

  it("explains when the runner can't be reached", async () => {
    const fetchImpl: typeof fetch = () => Promise.reject(new TypeError("Failed to fetch"));

    await expect(fetchSnapshot(LINK, null, fetchImpl)).rejects.toThrow(/prev serve/);
  });

  it("rejects a success reply that isn't JSON", async () => {
    const fetchImpl: typeof fetch = () => Promise.resolve(new Response("not json"));

    await expect(fetchSnapshot(LINK, null, fetchImpl)).rejects.toThrow(/couldn't be read/);
  });
});

describe("fetchClaims", () => {
  it("posts the link to the claims endpoint and returns the snapshot with its claims", async () => {
    const reply = { snapshot: makeSnapshot(), claims: makeClaimSet() };
    const fetchImpl = respond(200, reply);

    await expect(fetchClaims(LINK, null, null, fetchImpl)).resolves.toEqual(reply);
    expect(fetchImpl).toHaveBeenCalledWith("/api/claims", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pr_url: LINK }),
    });
  });

  it("surfaces a model provider error from the envelope", async () => {
    const fetchImpl = respond(503, {
      error: { code: "llm_unavailable", message: "Claude Code isn't signed in." },
    });

    const error: unknown = await fetchClaims(LINK, "codex", null, fetchImpl).catch(
      (e: unknown) => e,
    );

    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).code).toBe("llm_unavailable");
  });
});

describe("fetchClaims with a chosen provider", () => {
  it("sends the provider id with the link", async () => {
    const fetchImpl = respond(200, { snapshot: makeSnapshot(), claims: makeClaimSet() });

    await fetchClaims(LINK, "gemini", null, fetchImpl);

    expect(fetchImpl).toHaveBeenCalledWith("/api/claims", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pr_url: LINK, provider: "gemini" }),
    });
  });
});

describe("fetchVerdicts with a chosen provider", () => {
  it("sends the provider id with the link and the claims", async () => {
    const fetchImpl = respond(200, { snapshot: makeSnapshot(), verdicts: makeVerdictSet() });
    const { claims } = makeClaimSet();

    await fetchVerdicts(LINK, claims, "codex", null, fetchImpl);

    expect(fetchImpl).toHaveBeenCalledWith("/api/verdicts", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pr_url: LINK, claims, provider: "codex" }),
    });
  });
});

describe("fetchProviders", () => {
  it("reads the provider list from the runner", async () => {
    const providers = makeProviders();
    const fetchImpl = respond(200, providers);

    await expect(fetchProviders(fetchImpl)).resolves.toEqual(providers);
    expect(fetchImpl).toHaveBeenCalledWith("/api/providers", { method: "GET" });
  });

  it("explains when the runner can't be reached", async () => {
    const fetchImpl: typeof fetch = () => Promise.reject(new TypeError("Failed to fetch"));

    await expect(fetchProviders(fetchImpl)).rejects.toThrow(/prev serve/);
  });
});

describe("fetchVerdicts", () => {
  it("posts the link and the claims to the verdicts endpoint", async () => {
    const reply = { snapshot: makeSnapshot(), verdicts: makeVerdictSet() };
    const fetchImpl = respond(200, reply);
    const { claims } = makeClaimSet();

    await expect(fetchVerdicts(LINK, claims, null, null, fetchImpl)).resolves.toEqual(reply);
    expect(fetchImpl).toHaveBeenCalledWith("/api/verdicts", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pr_url: LINK, claims }),
    });
  });

  it("surfaces stale claims from the envelope", async () => {
    const fetchImpl = respond(409, {
      error: { code: "claims_out_of_date", message: "Load the pull request again." },
    });

    const error: unknown = await fetchVerdicts(
      LINK,
      makeClaimSet().claims,
      null,
      null,
      fetchImpl,
    ).catch((e: unknown) => e);

    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).code).toBe("claims_out_of_date");
  });
});

describe("review id", () => {
  const REVIEW_ID = "3f1c2a9e-5b7d-4e1f-9a2b-8c7d6e5f4a3b";
  const withReviewId = {
    "Content-Type": "application/json",
    "X-Review-Id": REVIEW_ID,
  };

  it("is sent with the snapshot request", async () => {
    const fetchImpl = respond(200, makeSnapshot());

    await fetchSnapshot(LINK, REVIEW_ID, fetchImpl);

    expect(fetchImpl).toHaveBeenCalledWith("/api/snapshots", {
      method: "POST",
      headers: withReviewId,
      body: JSON.stringify({ pr_url: LINK }),
    });
  });

  it("is sent with the claims request", async () => {
    const fetchImpl = respond(200, { snapshot: makeSnapshot(), claims: makeClaimSet() });

    await fetchClaims(LINK, "codex", REVIEW_ID, fetchImpl);

    expect(fetchImpl).toHaveBeenCalledWith("/api/claims", {
      method: "POST",
      headers: withReviewId,
      body: JSON.stringify({ pr_url: LINK, provider: "codex" }),
    });
  });

  it("is sent with the verdicts request", async () => {
    const fetchImpl = respond(200, { snapshot: makeSnapshot(), verdicts: makeVerdictSet() });
    const { claims } = makeClaimSet();

    await fetchVerdicts(LINK, claims, null, REVIEW_ID, fetchImpl);

    expect(fetchImpl).toHaveBeenCalledWith("/api/verdicts", {
      method: "POST",
      headers: withReviewId,
      body: JSON.stringify({ pr_url: LINK, claims }),
    });
  });

  it("is a fresh UUID each time", () => {
    const first = newReviewId();

    expect(first).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/);
    expect(newReviewId()).not.toBe(first);
  });

  it("falls back to random hex where randomUUID isn't available", () => {
    const getRandomValues = <T extends ArrayBufferView | null>(array: T): T => {
      if (array instanceof Uint8Array) array.fill(171);
      return array;
    };

    expect(newReviewId({ getRandomValues })).toBe("ab".repeat(16));
  });
});
