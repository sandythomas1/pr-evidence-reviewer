import { useEffect, useRef, useState } from "react";
import {
  cancelReview as cancelReviewJob,
  checkHead as checkSavedHead,
  deleteSavedReview as deleteSaved,
  errorMessage,
  fetchHistory,
  fetchProviders,
  fetchReview,
  fetchSavedReview,
  newReviewId as makeReviewId,
  startReview as startReviewJob,
} from "./api";
import { HistoryPage } from "./components/HistoryPage";
import { PrLinkForm } from "./components/PrLinkForm";
import { defaultProvider, ProviderSelect, type ProvidersState } from "./components/ProviderSelect";
import { ReportView } from "./components/ReportView";
import { ReviewProgress, stepLabel } from "./components/ReviewProgress";
import { verdictCounts } from "./components/VerdictView";
import { isActive, POLL_INTERVAL_MS, pollReview } from "./reviewPolling";
import type {
  HeadCheck,
  HistoryPage as HistoryPageData,
  ProviderStatus,
  ReviewJob,
  ReviewReport,
  SavedReview,
} from "./types";

/** The page is either starting and following a review, or looking through saved ones. */
type Page = "review" | "history";

type State =
  | { kind: "idle" }
  | { kind: "starting" }
  | { kind: "error"; message: string }
  | {
      kind: "job";
      job: ReviewJob;
      /** True while the runner is asked to cancel. */
      cancelling: boolean;
      /** Why the page lost track of the review; polling has stopped. */
      problem: string | null;
    };

interface Props {
  startReview?: (prUrl: string, providerId: string | null, reviewId: string) => Promise<ReviewJob>;
  loadReview?: (jobId: string) => Promise<ReviewJob>;
  cancelReview?: (jobId: string) => Promise<ReviewJob>;
  loadProviders?: () => Promise<ProviderStatus[]>;
  newReviewId?: () => string;
  pollIntervalMs?: number;
  loadHistory?: (before: number | null) => Promise<HistoryPageData>;
  loadSavedReview?: (id: string) => Promise<SavedReview>;
  checkHead?: (id: string) => Promise<HeadCheck>;
  deleteSavedReview?: (id: string) => Promise<void>;
  confirm?: (message: string) => boolean;
}

const NO_REPORT = "The review finished, but its report couldn't be read. Try again.";

function reportAnnouncement({ snapshot, claims, verdicts }: ReviewReport): string {
  const { owner, repo, number } = snapshot.ref;
  const finished = `Review of ${owner}/${repo} #${String(number)} finished.`;
  const count = claims.claims.length;
  if (count === 0) return `${finished} There were no claims to check.`;
  const noun = count === 1 ? "claim" : "claims";
  return `${finished} Of ${String(count)} ${noun}: ${verdictCounts(claims.claims, verdicts)}.`;
}

/** Changes only when a step starts or the review ends, so a poll with no news says nothing. */
function jobAnnouncement(job: ReviewJob): string {
  switch (job.status) {
    case "queued":
    case "running": {
      if (job.cancel_requested) return "Stopping the review…";
      const running = job.steps.find((step) => step.status === "running");
      if (running) return `In progress: ${stepLabel(running.name)}.`;
      return job.status === "queued" ? "The review is waiting to start." : "";
    }
    case "succeeded":
      return job.report ? reportAnnouncement(job.report) : "";
    case "failed":
      return "The review couldn't finish.";
    case "cancelled":
      return "Review cancelled.";
    default:
      return "";
  }
}

function announcement(state: State): string {
  if (state.kind === "starting") return "Starting the review…";
  if (state.kind === "job" && state.problem === null) return jobAnnouncement(state.job);
  return "";
}

export function App({
  startReview = startReviewJob,
  loadReview = fetchReview,
  cancelReview = cancelReviewJob,
  loadProviders = fetchProviders,
  newReviewId = makeReviewId,
  pollIntervalMs = POLL_INTERVAL_MS,
  loadHistory = fetchHistory,
  loadSavedReview = fetchSavedReview,
  checkHead = checkSavedHead,
  deleteSavedReview = deleteSaved,
  confirm,
}: Props) {
  const [page, setPage] = useState<Page>("review");
  // Bumped by every press of "Saved reviews", which always opens the list, even from a saved review.
  const [historyVisit, setHistoryVisit] = useState(0);
  const [prUrl, setPrUrl] = useState("");
  const [state, setState] = useState<State>({ kind: "idle" });
  const [providers, setProviders] = useState<ProvidersState>({ kind: "loading" });
  const [providerId, setProviderId] = useState<string | null>(null);
  // Bumped by every new review and on unmount, so a reply for an older one is ignored.
  const session = useRef(0);
  const stopPolling = useRef<(() => void) | null>(null);
  // Focus handling for the end of a review: the Cancel button goes away with it.
  const cancelFocused = useRef(false);
  const wasActive = useRef(false);
  const outcomeRef = useRef<HTMLDivElement>(null);
  const summaryHeadingRef = useRef<HTMLHeadingElement>(null);
  const prLinkRef = useRef<HTMLInputElement>(null);
  // Set by "Review again", whose button goes away with the saved review it was on.
  const focusPrLink = useRef(false);
  const jobStatus = state.kind === "job" ? state.job.status : null;

  useEffect(() => {
    let current = true;
    loadProviders().then(
      (found) => {
        if (!current) return;
        setProviders({ kind: "loaded", providers: found });
        setProviderId(defaultProvider(found));
      },
      () => {
        if (current) setProviders({ kind: "error" });
      },
    );
    return () => {
      current = false;
    };
  }, [loadProviders]);

  useEffect(
    () => () => {
      session.current += 1;
      stopPolling.current?.();
      stopPolling.current = null;
    },
    [],
  );

  useEffect(() => {
    if (page !== "review" || !focusPrLink.current) return;
    focusPrLink.current = false;
    prLinkRef.current?.focus();
  }, [page]);

  function halt() {
    stopPolling.current?.();
    stopPolling.current = null;
  }

  // When a review ends while focus was on Cancel, focus would drop to the page. Move it to what
  // replaced the button: the summary, or the cancelled or failed outcome. Only then: polling
  // never moves focus.
  useEffect(() => {
    const active = jobStatus === "queued" || jobStatus === "running";
    const ended = wasActive.current && !active && jobStatus !== null;
    wasActive.current = active;
    if (!ended || !cancelFocused.current) return;
    cancelFocused.current = false;
    const focused = document.activeElement;
    if (focused !== null && focused !== document.body && focused.isConnected) return;
    const target = jobStatus === "succeeded" ? summaryHeadingRef.current : outcomeRef.current;
    target?.focus();
  }, [jobStatus]);

  /** Show the review and keep asking for its status until it ends. */
  function follow(job: ReviewJob, run: number) {
    halt();
    setState({ kind: "job", job, cancelling: false, problem: null });
    stopPolling.current = pollReview(job, {
      load: loadReview,
      intervalMs: pollIntervalMs,
      onUpdate: (next) => {
        if (run !== session.current) return;
        setState((current) => (current.kind === "job" ? { ...current, job: next } : current));
      },
      onError: (error) => {
        if (run !== session.current) return;
        setState((current) =>
          current.kind === "job" ? { ...current, problem: errorMessage(error) } : current,
        );
      },
    });
  }

  async function start(link: string) {
    halt();
    session.current += 1;
    const run = session.current;
    // One review uses one provider: the choice when it started.
    const chosenProvider = providerId;
    setState({ kind: "starting" });
    let job: ReviewJob;
    try {
      // One review id ties the runner's log lines for this review together.
      job = await startReview(link, chosenProvider, newReviewId());
    } catch (error) {
      if (run === session.current) setState({ kind: "error", message: errorMessage(error) });
      return;
    }
    if (run === session.current) follow(job, run);
  }

  async function cancel(jobId: string) {
    const run = session.current;
    // Stop asking while the runner cancels, so an older status can't overwrite its answer.
    halt();
    setState((current) => (current.kind === "job" ? { ...current, cancelling: true } : current));
    let after: ReviewJob;
    try {
      after = await cancelReview(jobId);
    } catch (error) {
      if (run !== session.current) return;
      setState((current) =>
        current.kind === "job"
          ? { ...current, cancelling: false, problem: errorMessage(error) }
          : current,
      );
      return;
    }
    // Usually cancelled now. If it's still stopping, keep following it until it ends.
    if (run === session.current) follow(after, run);
  }

  const busy =
    state.kind === "starting" ||
    (state.kind === "job" && isActive(state.job) && state.problem === null);

  function reviewAgain(url: string) {
    if (busy) return;
    setPrUrl(url);
    focusPrLink.current = true;
    setPage("review");
    void start(url);
  }

  return (
    <main>
      <h1>PR Evidence Reviewer</h1>
      <p className="lede">
        Checks what a pull request says it does against its diff, tests, and CI. You make the
        approval decision.
      </p>
      <nav className="page-nav" aria-label="Pages">
        <button
          type="button"
          aria-current={page === "review" ? "page" : undefined}
          onClick={() => {
            setPage("review");
          }}
        >
          New review
        </button>
        <button
          type="button"
          aria-current={page === "history" ? "page" : undefined}
          onClick={() => {
            setPage("history");
            setHistoryVisit((visit) => visit + 1);
          }}
        >
          Saved reviews
        </button>
      </nav>
      {page === "history" && (
        <HistoryPage
          key={historyVisit}
          providers={providers}
          busy={busy}
          onReviewAgain={reviewAgain}
          loadHistory={loadHistory}
          loadSavedReview={loadSavedReview}
          checkHead={checkHead}
          deleteSavedReview={deleteSavedReview}
          confirm={confirm}
        />
      )}
      {/* Hidden rather than removed, so a review keeps running and being followed meanwhile. */}
      <div hidden={page !== "review"}>
        <PrLinkForm
          busy={busy}
          value={prUrl}
          onChange={setPrUrl}
          inputRef={prLinkRef}
          onSubmit={(prUrl) => {
            if (!busy) void start(prUrl);
          }}
        />
        <ProviderSelect
          state={providers}
          selected={providerId}
          disabled={busy}
          onChange={setProviderId}
        />
        <p className="visually-hidden" role="status" aria-live="polite">
          {announcement(state)}
        </p>
        {state.kind === "error" && (
          <div className="error" role="alert">
            {state.message}
          </div>
        )}
        {state.kind === "job" && (
          <>
            {state.job.status !== "succeeded" && (
              <ReviewProgress
                job={state.job}
                canCancel={state.problem === null}
                cancelling={state.cancelling}
                onCancel={() => {
                  void cancel(state.job.id);
                }}
                outcomeRef={outcomeRef}
                onCancelFocus={(focused) => {
                  cancelFocused.current = focused;
                }}
              />
            )}
            {state.problem !== null && (
              <div className="error" role="alert">
                {state.problem}
              </div>
            )}
            {state.job.status === "succeeded" &&
              (state.job.report ? (
                <ReportView
                  report={state.job.report}
                  mode={state.job.mode}
                  providers={providers}
                  headingRef={summaryHeadingRef}
                />
              ) : (
                <div className="error" role="alert">
                  {NO_REPORT}
                </div>
              ))}
          </>
        )}
      </div>
    </main>
  );
}
