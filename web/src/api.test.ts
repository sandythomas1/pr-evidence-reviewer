import {
  ApiError,
  cancelReview,
  checkHead,
  deleteSavedReview,
  errorMessage,
  fetchClaims,
  fetchHistory,
  fetchProviders,
  fetchReview,
  fetchSavedReview,
  fetchSnapshot,
  fetchVerdicts,
  newReviewId,
  startReview,
} from "./api";
import {
  HEAD_SHA,
  JOB_ID,
  OTHER_HEAD_SHA,
  makeClaimSet,
  makeHistoryItem,
  makeJob,
  makeProviders,
  makeSavedReview,
  makeSnapshot,
  makeVerdictSet,
} from "./test/fixtures";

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

describe("startReview", () => {
  const REVIEW_ID = "3f1c2a9e-5b7d-4e1f-9a2b-8c7d6e5f4a3b";

  it("starts a standard review with the write header and the review id", async () => {
    const job = makeJob();
    const fetchImpl = respond(202, job);

    await expect(startReview(LINK, "codex", REVIEW_ID, fetchImpl)).resolves.toEqual(job);
    expect(fetchImpl).toHaveBeenCalledWith("/api/reviews", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Requested-With": "prev",
        "X-Review-Id": REVIEW_ID,
      },
      body: JSON.stringify({ pr_url: LINK, provider: "codex", mode: "standard" }),
    });
  });

  it("lets the runner choose the provider when none is given", async () => {
    const fetchImpl = respond(202, makeJob());

    await startReview(LINK, null, null, fetchImpl);

    expect(fetchImpl).toHaveBeenCalledWith("/api/reviews", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Requested-With": "prev" },
      body: JSON.stringify({ pr_url: LINK, mode: "standard" }),
    });
  });

  it("follows the review already running for the pull request", async () => {
    const running = makeJob({ status: "running" });
    const fetchImpl = vi.fn((path: string) =>
      Promise.resolve(
        path === "/api/reviews"
          ? new Response(
              JSON.stringify({
                error: { code: "review_in_progress", message: "Already being reviewed." },
                job_id: JOB_ID,
              }),
              { status: 409 },
            )
          : new Response(JSON.stringify(running), { status: 200 }),
      ),
    );

    await expect(startReview(LINK, null, null, fetchImpl as typeof fetch)).resolves.toEqual(
      running,
    );
    expect(fetchImpl).toHaveBeenLastCalledWith(`/api/reviews/${JOB_ID}`, { method: "GET" });
  });

  it("surfaces a 409 without a review id as the runner's message", async () => {
    const fetchImpl = respond(409, {
      error: { code: "review_in_progress", message: "Already being reviewed." },
    });

    await expect(startReview(LINK, null, null, fetchImpl)).rejects.toThrow(
      "Already being reviewed.",
    );
    expect(fetchImpl).toHaveBeenCalledTimes(1);
  });

  it("never puts a malformed review id from a 409 into a path", async () => {
    const fetchImpl = respond(409, {
      error: { code: "review_in_progress", message: "Already being reviewed." },
      job_id: "../keys",
    });

    const error: unknown = await startReview(LINK, null, null, fetchImpl).catch((e: unknown) => e);

    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).code).toBe("bad_reply");
    expect(fetchImpl).toHaveBeenCalledTimes(1);
  });

  it("surfaces the runner's refusal", async () => {
    const fetchImpl = respond(403, {
      error: { code: "cross_site_request", message: "Open the reviewer at its address." },
    });

    await expect(startReview(LINK, null, null, fetchImpl)).rejects.toThrow(
      "Open the reviewer at its address.",
    );
  });

  it("explains when the runner can't be reached", async () => {
    const fetchImpl: typeof fetch = () => Promise.reject(new TypeError("Failed to fetch"));

    await expect(startReview(LINK, null, null, fetchImpl)).rejects.toThrow(/prev serve/);
  });
});

describe("fetchReview", () => {
  it("reads the review by its id", async () => {
    const job = makeJob({ status: "running" });
    const fetchImpl = respond(200, job);

    await expect(fetchReview(JOB_ID, fetchImpl)).resolves.toEqual(job);
    expect(fetchImpl).toHaveBeenCalledWith(`/api/reviews/${JOB_ID}`, { method: "GET" });
  });

  it.each(["", "ABCDEF0123456789ABCDEF0123456789", `${JOB_ID}/../x`, "0".repeat(31), "x"])(
    "refuses the id %j without calling the runner",
    async (jobId) => {
      const fetchImpl = vi.fn();

      await expect(fetchReview(jobId, fetchImpl)).rejects.toBeInstanceOf(ApiError);
      expect(fetchImpl).not.toHaveBeenCalled();
    },
  );

  it("explains when the runner can't be reached", async () => {
    const fetchImpl: typeof fetch = () => Promise.reject(new TypeError("Failed to fetch"));

    const error: unknown = await fetchReview(JOB_ID, fetchImpl).catch((e: unknown) => e);

    expect((error as ApiError).code).toBe("runner_unreachable");
  });
});

describe("cancelReview", () => {
  it("deletes the review with the write header", async () => {
    const job = makeJob({ status: "cancelled" });
    const fetchImpl = respond(200, job);

    await expect(cancelReview(JOB_ID, fetchImpl)).resolves.toEqual(job);
    expect(fetchImpl).toHaveBeenCalledWith(`/api/reviews/${JOB_ID}`, {
      method: "DELETE",
      headers: { "X-Requested-With": "prev" },
    });
  });

  it("refuses a malformed id without calling the runner", async () => {
    const fetchImpl = vi.fn();

    await expect(cancelReview("not-an-id", fetchImpl)).rejects.toBeInstanceOf(ApiError);
    expect(fetchImpl).not.toHaveBeenCalled();
  });
});

describe("errorMessage", () => {
  it("shows the runner's message, and never raw exception text", () => {
    expect(errorMessage(new ApiError("Saved reviews can't be shown right now.", "x"))).toBe(
      "Saved reviews can't be shown right now.",
    );
    expect(errorMessage(new Error("TypeError: secret internals"))).toBe(
      "Something went wrong. Try again.",
    );
  });
});

const BAD_IDS = ["", "ABCDEF0123456789ABCDEF0123456789", `${JOB_ID}/../x`, "0".repeat(31), "x"];

describe("fetchHistory", () => {
  it("reads the newest saved reviews", async () => {
    const page = { items: [makeHistoryItem()], next_before: 7 };
    const fetchImpl = respond(200, page);

    await expect(fetchHistory(null, fetchImpl)).resolves.toEqual(page);
    expect(fetchImpl).toHaveBeenCalledWith("/api/history", { method: "GET" });
  });

  it("asks for the reviews older than the cursor", async () => {
    const fetchImpl = respond(200, { items: [], next_before: null });

    await fetchHistory(7, fetchImpl);

    expect(fetchImpl).toHaveBeenCalledWith("/api/history?before=7", { method: "GET" });
  });

  it.each([0, -1, 1.5, Number.NaN])(
    "refuses the cursor %j without calling the runner",
    async (before) => {
      const fetchImpl = vi.fn();

      await expect(fetchHistory(before, fetchImpl)).rejects.toBeInstanceOf(ApiError);
      expect(fetchImpl).not.toHaveBeenCalled();
    },
  );

  it("surfaces the runner's message when saved reviews aren't available", async () => {
    const message =
      "Saved reviews can't be shown: they were saved by a newer version of the reviewer. Update the reviewer to see them.";
    const fetchImpl = respond(503, { error: { code: "history_unavailable", message } });

    const error: unknown = await fetchHistory(null, fetchImpl).catch((e: unknown) => e);

    expect((error as ApiError).message).toBe(message);
    expect((error as ApiError).code).toBe("history_unavailable");
  });
});

describe("fetchSavedReview", () => {
  it("reads the saved review by its id", async () => {
    const saved = makeSavedReview();
    const fetchImpl = respond(200, saved);

    await expect(fetchSavedReview(JOB_ID, fetchImpl)).resolves.toEqual(saved);
    expect(fetchImpl).toHaveBeenCalledWith(`/api/history/${JOB_ID}`, { method: "GET" });
  });

  it.each(BAD_IDS)("refuses the id %j without calling the runner", async (id) => {
    const fetchImpl = vi.fn();

    await expect(fetchSavedReview(id, fetchImpl)).rejects.toBeInstanceOf(ApiError);
    expect(fetchImpl).not.toHaveBeenCalled();
  });

  it("surfaces the not-found message", async () => {
    const message = "That saved review wasn't found. It may have been deleted.";
    const fetchImpl = respond(404, { error: { code: "saved_review_not_found", message } });

    await expect(fetchSavedReview(JOB_ID, fetchImpl)).rejects.toThrow(message);
  });
});

describe("checkHead", () => {
  it("asks whether the pull request has moved since the saved review", async () => {
    const check = { stored_head: HEAD_SHA, current_head: OTHER_HEAD_SHA, moved: true };
    const fetchImpl = respond(200, check);

    await expect(checkHead(JOB_ID, fetchImpl)).resolves.toEqual(check);
    expect(fetchImpl).toHaveBeenCalledWith(`/api/history/${JOB_ID}/head`, { method: "GET" });
  });

  it.each(BAD_IDS)("refuses the id %j without calling the runner", async (id) => {
    const fetchImpl = vi.fn();

    await expect(checkHead(id, fetchImpl)).rejects.toBeInstanceOf(ApiError);
    expect(fetchImpl).not.toHaveBeenCalled();
  });
});

describe("deleteSavedReview", () => {
  it("deletes the saved review with the write header and accepts an empty reply", async () => {
    const fetchImpl = vi.fn(() => Promise.resolve(new Response(null, { status: 204 })));

    await expect(deleteSavedReview(JOB_ID, fetchImpl)).resolves.toBeUndefined();
    expect(fetchImpl).toHaveBeenCalledWith(`/api/history/${JOB_ID}`, {
      method: "DELETE",
      headers: { "X-Requested-With": "prev" },
    });
  });

  it("surfaces the runner's refusal", async () => {
    const message = "That saved review wasn't found. It may have been deleted.";
    const fetchImpl = respond(404, { error: { code: "saved_review_not_found", message } });

    await expect(deleteSavedReview(JOB_ID, fetchImpl)).rejects.toThrow(message);
  });

  it.each(BAD_IDS)("refuses the id %j without calling the runner", async (id) => {
    const fetchImpl = vi.fn();

    await expect(deleteSavedReview(id, fetchImpl)).rejects.toBeInstanceOf(ApiError);
    expect(fetchImpl).not.toHaveBeenCalled();
  });
});
