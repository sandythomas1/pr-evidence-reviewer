import { act, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ApiError, startReview as startReviewJob } from "./api";
import { App } from "./App";
import {
  JOB_ID,
  OTHER_JOB_ID,
  PROVIDER_FAILURE_NOTE,
  makeClaimSet,
  makeFailedVerdictSet,
  makeJob,
  makeProviders,
  makeSnapshot,
  makeSteps,
  makeSucceededJob,
  makeVerdictSet,
} from "./test/fixtures";
import type { ProviderStatus, ReviewJob } from "./types";

const LINK = "https://github.com/octo-org/widgets/pull/42";
const UNREACHABLE =
  "Couldn't reach the local runner. Check that `prev serve` is still running, then try again.";
const providers = () => Promise.resolve(makeProviders());
const never = () => new Promise<ReviewJob>(() => undefined);

const running = (overrides: Partial<ReviewJob> = {}) =>
  makeJob({
    status: "running",
    steps: makeSteps(["running", "pending", "pending", "pending"]),
    ...overrides,
  });

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((res) => {
    resolve = res;
  });
  return { promise, resolve };
}

/** A loadReview that answers with each job in turn, then keeps answering with the last one. */
function replies(...jobs: ReviewJob[]) {
  const queue = [...jobs];
  return vi.fn((id: string) => {
    const next = queue.length > 1 ? queue.shift() : queue[0];
    if (!next) throw new Error("no reply");
    return Promise.resolve({ ...next, id });
  });
}

/** Run timers and let every resolved promise settle, inside act. */
async function advance(ms = 0) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

interface Overrides {
  startReview?: (prUrl: string, providerId: string | null, reviewId: string) => Promise<ReviewJob>;
  loadReview?: (jobId: string) => Promise<ReviewJob>;
  cancelReview?: (jobId: string) => Promise<ReviewJob>;
  loadProviders?: () => Promise<ProviderStatus[]>;
  newReviewId?: () => string;
}

async function renderApp(overrides: Overrides = {}) {
  const props = {
    loadProviders: providers,
    startReview: vi.fn(() => Promise.resolve(makeJob())),
    loadReview: vi.fn(never),
    cancelReview: vi.fn(never),
    ...overrides,
  };
  const view = render(<App {...props} />);
  await advance();
  return { ...view, props };
}

async function submit(link = LINK) {
  const input = screen.getByLabelText("Pull request link");
  fireEvent.change(input, { target: { value: link } });
  const form = input.closest("form");
  if (!form) throw new Error("expected a form");
  fireEvent.submit(form);
  await advance();
}

/** Codex not ready, and two ready providers that use an API key: nothing is chosen for the person. */
function hostedOnly(): ProviderStatus[] {
  return [
    ...makeProviders().map((p) => ({ ...p, available: false })),
    { id: "anthropic_api", name: "Anthropic API", available: true, detail: "Uses a saved key." },
    { id: "openai_api", name: "OpenAI API", available: true, detail: "Uses a saved key." },
  ];
}

function failedAt(code: string, message: string): ReviewJob {
  return makeJob({
    status: "failed",
    steps: makeSteps(["done", "failed", "skipped", "skipped"]),
    error: { step: "extract_claims", code, message },
  });
}

const status = () => screen.getByRole("status");
const progress = () => screen.getByRole("region", { name: "Review progress" });
const steps = () =>
  within(progress())
    .getAllByRole("listitem")
    .map((item) => item.textContent);

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
});

afterEach(() => {
  vi.useRealTimers();
});

describe("App: starting a review", () => {
  it("uses one review id per review, with the chosen provider, and a new id for the next", async () => {
    const ids = ["review-first-0001", "review-second-0002"];
    const startReview = vi.fn(() => Promise.resolve(makeSucceededJob()));
    await renderApp({
      startReview,
      newReviewId: () => ids.shift() ?? "review-extra-0003",
    });

    await submit();
    await submit();

    expect(startReview.mock.calls).toEqual([
      [LINK, "claude_code", "review-first-0001"],
      [LINK, "claude_code", "review-second-0002"],
    ]);
  });

  it("starts a review using only the keyboard", async () => {
    // user-event waits on real timers between keystrokes.
    vi.useRealTimers();
    const user = userEvent.setup();
    const startReview = vi.fn(() => Promise.resolve(makeJob()));
    render(<App loadProviders={providers} startReview={startReview} loadReview={never} />);
    await screen.findByLabelText("Model provider");

    await user.tab();
    expect(screen.getByLabelText("Pull request link")).toHaveFocus();
    await user.keyboard(`${LINK}{Enter}`);

    expect(await screen.findByRole("region", { name: "Review progress" })).toBeInTheDocument();
    expect(startReview).toHaveBeenCalledWith(LINK, "claude_code", expect.any(String));
  });

  it("checks the link shape before calling the runner", async () => {
    const { props } = await renderApp();

    await submit("https://github.com/octo-org");

    const input = screen.getByLabelText("Pull request link");
    expect(input).toHaveAttribute("aria-invalid", "true");
    expect(input).toHaveAccessibleDescription(/doesn't look like a GitHub pull request link/);
    expect(props.startReview).not.toHaveBeenCalled();
  });

  it("announces the start and disables the form while waiting for the runner", async () => {
    const started = deferred<ReviewJob>();
    await renderApp({ startReview: () => started.promise });

    await submit();

    expect(status()).toHaveTextContent("Starting the review…");
    expect(screen.getByRole("button", { name: "Reviewing…" })).toBeDisabled();
    expect(screen.getByLabelText("Model provider")).toBeDisabled();
  });

  it("shows the runner's plain-language error as an alert", async () => {
    await renderApp({
      startReview: () =>
        Promise.reject(new ApiError("That model provider isn't ready.", "llm_unavailable")),
    });

    await submit();

    expect(screen.getByRole("alert")).toHaveTextContent("That model provider isn't ready.");
    expect(screen.getByRole("button", { name: "Review pull request" })).toBeEnabled();
  });

  it("never shows raw exception text", async () => {
    await renderApp({
      startReview: () => Promise.reject(new Error("TypeError at line 12: secret internals")),
    });

    await submit();

    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent("Something went wrong. Try again.");
    expect(alert).not.toHaveTextContent("secret internals");
  });

  it("follows the review already running for the same pull request", async () => {
    const fetchImpl = vi.fn((path: string) =>
      Promise.resolve(
        path === "/api/reviews"
          ? new Response(
              JSON.stringify({
                error: { code: "review_in_progress", message: "Already being reviewed." },
                job_id: OTHER_JOB_ID,
              }),
              { status: 409 },
            )
          : new Response(JSON.stringify(running({ id: OTHER_JOB_ID })), { status: 200 }),
      ),
    );
    const loadReview = replies(running());
    await renderApp({
      startReview: (url, provider, id) =>
        startReviewJob(url, provider, id, fetchImpl as typeof fetch),
      loadReview,
    });

    await submit();

    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(steps()[0]).toContain("Fetch the pull request: In progress");
    await advance(1000);
    expect(loadReview).toHaveBeenCalledWith(OTHER_JOB_ID);
  });
});

describe("App: progress", () => {
  it("shows the four steps in order, in words, with counts", async () => {
    await renderApp({
      startReview: () =>
        Promise.resolve(
          running({
            steps: makeSteps(["done", "done", "done", "running"], { done: 3, total: 7 }),
          }),
        ),
    });

    await submit();

    expect(steps()).toEqual([
      "✓ Fetch the pull request: Done",
      "✓ Find the claims: Done",
      "✓ Gather the evidence: Done",
      "… Check each claim: In progress (3 of 7 claims checked)",
    ]);
  });

  it("asks for the status about once a second and updates the steps", async () => {
    const loadReview = replies(
      running({ steps: makeSteps(["done", "running", "pending", "pending"]) }),
      running({
        steps: makeSteps(["done", "done", "done", "running"], { done: 1, total: 2 }),
      }),
    );
    await renderApp({ loadReview, startReview: () => Promise.resolve(running()) });

    await submit();
    expect(status()).toHaveTextContent("In progress: Fetch the pull request.");
    await advance(999);
    expect(loadReview).not.toHaveBeenCalled();

    await advance(1);
    expect(loadReview).toHaveBeenCalledTimes(1);
    expect(loadReview).toHaveBeenCalledWith(JOB_ID);
    expect(steps()[1]).toContain("Find the claims: In progress");
    expect(status()).toHaveTextContent("In progress: Find the claims.");

    await advance(1000);
    expect(loadReview).toHaveBeenCalledTimes(2);
    expect(steps()[3]).toContain("Check each claim: In progress (1 of 2 claims checked)");
    expect(status()).toHaveTextContent("In progress: Check each claim.");
  });

  it("has only one status request in flight at a time", async () => {
    const reply = deferred<ReviewJob>();
    const loadReview = vi.fn(() => reply.promise);
    await renderApp({ loadReview, startReview: () => Promise.resolve(running()) });

    await submit();
    await advance(5000);

    expect(loadReview).toHaveBeenCalledTimes(1);
    reply.resolve(running());
    await advance(1000);
    expect(loadReview).toHaveBeenCalledTimes(2);
  });

  it("doesn't announce again when a poll brings no change", async () => {
    const counting = (done: number) =>
      running({ steps: makeSteps(["done", "done", "done", "running"], { done, total: 3 }) });
    const loadReview = replies(counting(1), counting(2));
    await renderApp({ loadReview, startReview: () => Promise.resolve(counting(0)) });

    await submit();
    const region = status();
    const before = region.firstChild;

    await advance(1000);
    await advance(1000);

    expect(steps()[3]).toContain("2 of 3 claims checked");
    expect(region).toHaveTextContent("In progress: Check each claim.");
    expect(region.firstChild).toBe(before);
  });

  it("stops asking once the review has finished and shows the report", async () => {
    const loadReview = replies(makeSucceededJob());
    await renderApp({ loadReview, startReview: () => Promise.resolve(running()) });

    await submit();
    await advance(1000);
    await advance(10_000);

    expect(loadReview).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("region", { name: "Review progress" })).not.toBeInTheDocument();
    expect(
      screen.getByRole("heading", { name: "Add retry to the upload client" }),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Review pull request" })).toBeEnabled();
  });

  it("keeps the form and provider choice disabled while the review runs", async () => {
    await renderApp({ startReview: () => Promise.resolve(running()) });

    await submit();

    expect(screen.getByRole("button", { name: "Reviewing…" })).toBeDisabled();
    expect(screen.getByLabelText("Model provider")).toBeDisabled();
  });

  it("stops asking when the page goes away", async () => {
    const loadReview = replies(running());
    const { unmount } = await renderApp({
      loadReview,
      startReview: () => Promise.resolve(running()),
    });

    await submit();
    unmount();
    await advance(5000);

    expect(loadReview).not.toHaveBeenCalled();
  });

  it("stops asking when the runner can't be reached, and says so", async () => {
    const loadReview = vi.fn(() => Promise.reject(new ApiError(UNREACHABLE, "runner_unreachable")));
    await renderApp({ loadReview, startReview: () => Promise.resolve(running()) });

    await submit();
    await advance(1000);
    await advance(10_000);

    expect(loadReview).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("alert")).toHaveTextContent(UNREACHABLE);
    expect(screen.queryByRole("button", { name: "Cancel review" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Review pull request" })).toBeEnabled();
  });

  it("shows why the review failed and at which step", async () => {
    const failed = makeJob({
      status: "failed",
      steps: makeSteps(["done", "failed", "skipped", "skipped"]),
      error: {
        step: "extract_claims",
        code: "llm_timeout",
        message: "The model took too long to answer. Try again.",
      },
    });
    const loadReview = replies(failed);
    await renderApp({ loadReview, startReview: () => Promise.resolve(running()) });

    await submit();
    await advance(1000);

    expect(screen.getByRole("alert")).toHaveTextContent(
      "The review stopped at “Find the claims”. The model took too long to answer. Try again.",
    );
    expect(steps()).toEqual([
      "✓ Fetch the pull request: Done",
      "✗ Find the claims: Failed",
      "– Gather the evidence: Skipped",
      "– Check each claim: Skipped",
    ]);
    expect(status()).toHaveTextContent("The review couldn't finish.");
    expect(screen.getByRole("button", { name: "Review pull request" })).toBeEnabled();
    await advance(5000);
    expect(loadReview).toHaveBeenCalledTimes(1);
  });
});

describe("App: cancelling", () => {
  const cancelled = makeJob({
    status: "cancelled",
    steps: makeSteps(["done", "skipped", "skipped", "skipped"]),
  });

  it("cancels the review, says so, and re-enables the form", async () => {
    const loadReview = replies(running());
    const cancelReview = vi.fn(() => Promise.resolve(cancelled));
    await renderApp({ loadReview, cancelReview, startReview: () => Promise.resolve(running()) });

    await submit();
    const button = screen.getByRole("button", { name: "Cancel review" });
    button.focus();
    fireEvent.click(button);
    await advance();

    expect(cancelReview).toHaveBeenCalledWith(JOB_ID);
    expect(within(progress()).getByText("Review cancelled.")).toHaveFocus();
    expect(status()).toHaveTextContent("Review cancelled.");
    expect(screen.queryByRole("button", { name: "Cancel review" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Review pull request" })).toBeEnabled();
    expect(screen.getByLabelText("Model provider")).toBeEnabled();
    await advance(5000);
    expect(loadReview).not.toHaveBeenCalled();
  });

  it("ignores a status reply that arrives while the cancel is being sent", async () => {
    const late = deferred<ReviewJob>();
    const loadReview = vi.fn(() => late.promise);
    const cancelReview = vi.fn(() => Promise.resolve(cancelled));
    await renderApp({ loadReview, cancelReview, startReview: () => Promise.resolve(running()) });

    await submit();
    await advance(1000);
    fireEvent.click(screen.getByRole("button", { name: "Cancel review" }));
    await advance();
    late.resolve(running());
    await advance();

    expect(within(progress()).getByText("Review cancelled.")).toBeVisible();
  });

  it("keeps following a review that's still stopping until it ends", async () => {
    const stopping = running({ cancel_requested: true });
    const loadReview = replies(cancelled);
    const cancelReview = vi.fn(() => Promise.resolve(stopping));
    await renderApp({ loadReview, cancelReview, startReview: () => Promise.resolve(running()) });

    await submit();
    fireEvent.click(screen.getByRole("button", { name: "Cancel review" }));
    await advance();

    expect(within(progress()).getByText("Stopping the review…")).toBeVisible();
    expect(screen.getByRole("button", { name: "Cancelling…" })).toHaveAttribute(
      "aria-disabled",
      "true",
    );
    expect(screen.getByRole("button", { name: "Reviewing…" })).toBeDisabled();

    await advance(1000);
    expect(within(progress()).getByText("Review cancelled.")).toBeVisible();
    expect(screen.getByRole("button", { name: "Review pull request" })).toBeEnabled();
  });

  it("shows the runner's message when the cancel fails", async () => {
    const cancelReview = vi.fn(() =>
      Promise.reject(new ApiError(UNREACHABLE, "runner_unreachable")),
    );
    await renderApp({ cancelReview, startReview: () => Promise.resolve(running()) });

    await submit();
    fireEvent.click(screen.getByRole("button", { name: "Cancel review" }));
    await advance();

    expect(screen.getByRole("alert")).toHaveTextContent(UNREACHABLE);
    expect(screen.getByRole("button", { name: "Review pull request" })).toBeEnabled();
  });
});

describe("App: focus when a review ends", () => {
  const failed = makeJob({
    status: "failed",
    steps: makeSteps(["failed", "skipped", "skipped", "skipped"]),
    error: { step: "fetch_pr", code: "github_unavailable", message: "GitHub couldn't be reached." },
  });

  async function endWhileOnCancel(end: ReviewJob) {
    await renderApp({ loadReview: replies(end), startReview: () => Promise.resolve(running()) });
    await submit();
    screen.getByRole("button", { name: "Cancel review" }).focus();
    await advance(1000);
  }

  it("moves focus from Cancel to the summary when the review succeeds", async () => {
    await endWhileOnCancel(makeSucceededJob());

    expect(screen.getByRole("heading", { name: "Review summary" })).toHaveFocus();
  });

  it("moves focus from Cancel to the reason when the review fails", async () => {
    await endWhileOnCancel(failed);

    expect(screen.getByRole("alert")).toHaveFocus();
  });

  it("leaves focus alone when it wasn't on Cancel", async () => {
    await renderApp({
      loadReview: replies(makeSucceededJob()),
      startReview: () => Promise.resolve(running()),
    });
    await submit();
    const input = screen.getByLabelText("Pull request link");
    input.focus();
    await advance(1000);

    expect(input).toHaveFocus();
  });

  it("doesn't move focus while the review is still running", async () => {
    await renderApp({
      loadReview: replies(running()),
      startReview: () => Promise.resolve(running()),
    });
    await submit();
    const button = screen.getByRole("button", { name: "Cancel review" });
    button.focus();
    await advance(1000);
    await advance(1000);

    expect(button).toHaveFocus();
  });
});

describe("App: providers", () => {
  it("offers each model provider, defaulting to the first ready one", async () => {
    await renderApp();

    const select = screen.getByLabelText("Model provider");
    expect(select).toHaveValue("claude_code");
    expect(select).toHaveAccessibleDescription(/Found at \/usr\/local\/bin\/claude\./);
    expect(select).toHaveAccessibleDescription(/Codex: Codex isn't installed/);
    expect(screen.getByRole("option", { name: "Codex (not ready)" })).toBeDisabled();
    expect(screen.getByRole("option", { name: "Gemini CLI" })).toBeEnabled();
  });

  it("reviews with the chosen provider and names it in the report", async () => {
    const report = {
      snapshot: makeSnapshot(),
      claims: makeClaimSet({ provider: "gemini", model: "gemini-2.5-pro" }),
      verdicts: makeVerdictSet({ provider: "gemini", model: "gemini-2.5-pro" }),
    };
    const startReview = vi.fn(() => Promise.resolve(makeSucceededJob({ report })));
    await renderApp({ startReview });

    fireEvent.change(screen.getByLabelText("Model provider"), { target: { value: "gemini" } });
    await submit();

    expect(startReview).toHaveBeenCalledWith(LINK, "gemini", expect.any(String));
    const summary = screen.getByRole("region", { name: "Review summary" });
    expect(summary).toHaveTextContent("ModelGemini CLI, using gemini-2.5-pro");
    // The summary names the model once; the claims don't repeat it.
    expect(screen.queryByText(/(Found|Checked) by/)).not.toBeInTheDocument();
  });

  it("asks for a choice, without starting a review, when only API-key providers are ready", async () => {
    const { props } = await renderApp({ loadProviders: () => Promise.resolve(hostedOnly()) });

    await submit();

    expect(props.startReview).not.toHaveBeenCalled();
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Choose a model provider first. Providers that use your API key are only used when you " +
        "choose them.",
    );
    expect(screen.getByLabelText("Model provider")).toHaveFocus();
  });

  it("clears a start-up error once a provider is chosen", async () => {
    await renderApp({ loadProviders: () => Promise.resolve(hostedOnly()) });
    await submit();
    expect(screen.getByRole("alert")).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Model provider"), {
      target: { value: "anthropic_api" },
    });

    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("clears the choice when a model failure leaves that provider not ready", async () => {
    const rejected = "Anthropic didn't accept the saved API key.";
    const loadProviders = vi
      .fn<() => Promise<ProviderStatus[]>>()
      .mockResolvedValueOnce(hostedOnly())
      .mockResolvedValueOnce(
        hostedOnly().map((p) =>
          p.id === "anthropic_api" ? { ...p, available: false, detail: rejected } : p,
        ),
      );
    const loadReview = replies(failedAt("llm_unavailable", rejected));
    await renderApp({ loadProviders, loadReview, startReview: () => Promise.resolve(running()) });
    fireEvent.change(screen.getByLabelText("Model provider"), {
      target: { value: "anthropic_api" },
    });

    await submit();
    await advance(1000);

    expect(loadProviders).toHaveBeenCalledTimes(2);
    const select = screen.getByLabelText("Model provider");
    // Cleared, not switched to the other ready provider.
    expect(select).toHaveValue("");
    expect(screen.getByRole("option", { name: "Anthropic API (not ready)" })).toBeDisabled();
    expect(select).toHaveAccessibleDescription(new RegExp(`Anthropic API: ${rejected}`));
    expect(progress()).toHaveTextContent(rejected);
  });

  it("keeps the choice when the provider is still ready after a model failure", async () => {
    const loadProviders = vi.fn(providers);
    const loadReview = replies(failedAt("llm_timeout", "Gemini didn't finish in time."));
    await renderApp({ loadProviders, loadReview, startReview: () => Promise.resolve(running()) });
    fireEvent.change(screen.getByLabelText("Model provider"), { target: { value: "gemini" } });

    await submit();
    await advance(1000);

    expect(loadProviders).toHaveBeenCalledTimes(2);
    expect(screen.getByLabelText("Model provider")).toHaveValue("gemini");
  });

  it("doesn't recheck the providers when a review fails for another reason", async () => {
    const loadProviders = vi.fn(providers);
    const loadReview = replies(failedAt("github_not_found", "Couldn't find that pull request."));
    await renderApp({ loadProviders, loadReview, startReview: () => Promise.resolve(running()) });

    await submit();
    await advance(1000);

    expect(loadProviders).toHaveBeenCalledTimes(1);
  });

  it("lets the runner choose when the provider list can't be loaded", async () => {
    const { props } = await renderApp({ loadProviders: () => Promise.reject(new Error("x")) });

    expect(screen.getByText(/first ready one will be used/)).toBeInTheDocument();
    await submit();

    expect(props.startReview).toHaveBeenCalledWith(LINK, null, expect.any(String));
  });
});

describe("App: the report", () => {
  it("shows the summary, then the snapshot, then each claim with its verdict", async () => {
    await renderApp({ startReview: () => Promise.resolve(makeSucceededJob()) });

    await submit();

    const summary = screen.getByRole("region", { name: "Review summary" });
    const snapshot = screen.getByRole("article");
    const claims = screen.getByRole("region", { name: "Claims (2)" });
    const follows = (a: Node, b: Node) =>
      Boolean(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
    expect(follows(summary, snapshot)).toBe(true);
    expect(follows(snapshot, claims)).toBe(true);
    expect(screen.getByRole("heading", { level: 2, name: "Review summary" })).toBeInTheDocument();
    // The report's mode is in the summary, so a standard verdict carries no label of its own.
    expect(within(claims).queryByText("Standard review")).not.toBeInTheDocument();
    expect(summary).toHaveTextContent("Of 2 claims: 1 supported, 1 insufficient evidence.");
    expect(within(claims).getByText("Supported")).toBeInTheDocument();
    expect(within(claims).getAllByRole("link")[0]).toHaveAttribute(
      "href",
      expect.stringContaining("/octo-org/widgets/blob/") as string,
    );
    expect(status()).toHaveTextContent(
      "Review of octo-org/widgets #42 finished. Of 2 claims: 1 supported, 1 insufficient evidence.",
    );
  });

  it("says the claims couldn't be checked when the model provider failed on every claim", async () => {
    const report = {
      snapshot: makeSnapshot(),
      claims: makeClaimSet(),
      verdicts: makeFailedVerdictSet(),
    };
    await renderApp({ startReview: () => Promise.resolve(makeSucceededJob({ report })) });

    await submit();

    expect(screen.getByRole("alert")).toHaveTextContent(PROVIDER_FAILURE_NOTE);
    expect(screen.getAllByText("Analysis failed")).toHaveLength(2);
    expect(status()).toHaveTextContent(
      "Review of octo-org/widgets #42 finished. Of 2 claims: 2 analysis failed.",
    );
  });

  it("reports a pull request with no claims", async () => {
    const report = {
      snapshot: makeSnapshot(),
      claims: makeClaimSet({ claims: [] }),
      verdicts: makeVerdictSet({ verdicts: [], dropped_citations: 0, notes: [] }),
    };
    await renderApp({ startReview: () => Promise.resolve(makeSucceededJob({ report })) });

    await submit();

    expect(screen.getByRole("heading", { name: "Claims (0)" })).toBeInTheDocument();
    expect(screen.getByText("There were no claims to check.")).toBeInTheDocument();
    expect(status()).toHaveTextContent(
      "Review of octo-org/widgets #42 finished. There were no claims to check.",
    );
  });

  it("says so when a finished review has no report", async () => {
    await renderApp({
      startReview: () => Promise.resolve(makeSucceededJob({ report: null })),
    });

    await submit();

    expect(screen.getByRole("alert")).toHaveTextContent("its report couldn't be read");
  });
});
