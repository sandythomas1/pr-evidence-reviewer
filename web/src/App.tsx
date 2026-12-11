import { useEffect, useRef, useState, type RefObject } from "react";
import {
  ApiError,
  cancelReview as cancelReviewJob,
  fetchProviders,
  fetchReview,
  newReviewId as makeReviewId,
  startReview as startReviewJob,
} from "./api";
import { ClaimsView } from "./components/ClaimsView";
import { PrLinkForm } from "./components/PrLinkForm";
import {
  defaultProvider,
  PICK_ONLY_HINT,
  ProviderSelect,
  type ProvidersState,
} from "./components/ProviderSelect";
import { ReportSummary } from "./components/ReportSummary";
import { ReviewProgress, stepLabel } from "./components/ReviewProgress";
import { SnapshotView } from "./components/SnapshotView";
import { verdictCounts } from "./components/VerdictView";
import { isActive, POLL_INTERVAL_MS, pollReview } from "./reviewPolling";
import type { ProviderStatus, ReviewJob, ReviewReport } from "./types";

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
}

const errorMessage = (error: unknown) =>
  error instanceof ApiError ? error.message : "Something went wrong. Try again.";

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

const CHOOSE_PROVIDER_FIRST = `Choose a model provider first. ${PICK_ONLY_HINT}`;

/** Nothing is chosen, though a provider is ready: one that uses an API key, which is never picked
 * for the person. Sending would only bring back the runner's refusal. */
function needsChoice(providers: ProvidersState, providerId: string | null): boolean {
  return (
    providerId === null &&
    providers.kind === "loaded" &&
    providers.providers.some((provider) => provider.available)
  );
}

function isModelFailure(job: ReviewJob): boolean {
  return job.error?.code.startsWith("llm_") ?? false;
}

function providerName(providers: ProvidersState, providerId: string | null): string | null {
  if (providers.kind !== "loaded" || providerId === null) return null;
  return providers.providers.find((provider) => provider.id === providerId)?.name ?? null;
}

function Report({
  job,
  report,
  providers,
  headingRef,
}: {
  job: ReviewJob;
  report: ReviewReport;
  providers: ProvidersState;
  headingRef: RefObject<HTMLHeadingElement | null>;
}) {
  const { snapshot, claims, verdicts } = report;
  const checkedBy = providerName(providers, verdicts.provider ?? claims.provider);
  return (
    <>
      <ReportSummary
        report={report}
        mode={job.mode}
        providerName={checkedBy}
        headingRef={headingRef}
      />
      <SnapshotView snapshot={snapshot} />
      {/* Every citation refers to the commit the verdicts were checked at: this snapshot's. */}
      <ClaimsView
        state={{ kind: "loaded", claims }}
        verdicts={{ kind: "loaded", verdicts, repo: snapshot.ref }}
        providerName={providerName(providers, claims.provider)}
        verdictsProviderName={providerName(providers, verdicts.provider)}
        summaryMode={job.mode}
      />
    </>
  );
}

export function App({
  startReview = startReviewJob,
  loadReview = fetchReview,
  cancelReview = cancelReviewJob,
  loadProviders = fetchProviders,
  newReviewId = makeReviewId,
  pollIntervalMs = POLL_INTERVAL_MS,
}: Props) {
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
  const providerRef = useRef<HTMLSelectElement>(null);
  const jobStatus = state.kind === "job" ? state.job.status : null;
  const modelFailure =
    state.kind === "job" && state.job.status === "failed" && isModelFailure(state.job)
      ? state.job.id
      : null;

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

  // A review that failed on the model provider may have changed its status (a rejected key, say).
  // Recheck, and clear the choice if that provider is no longer ready; never switch to another.
  useEffect(() => {
    if (modelFailure === null) return;
    let current = true;
    loadProviders().then(
      (found) => {
        if (!current) return;
        setProviders({ kind: "loaded", providers: found });
        setProviderId((chosen) =>
          found.some((provider) => provider.id === chosen && provider.available) ? chosen : null,
        );
      },
      () => undefined,
    );
    return () => {
      current = false;
    };
  }, [modelFailure, loadProviders]);

  useEffect(
    () => () => {
      session.current += 1;
      stopPolling.current?.();
      stopPolling.current = null;
    },
    [],
  );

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

  async function start(prUrl: string) {
    halt();
    session.current += 1;
    const run = session.current;
    if (needsChoice(providers, providerId)) {
      setState({ kind: "error", message: CHOOSE_PROVIDER_FIRST });
      providerRef.current?.focus();
      return;
    }
    // One review uses one provider: the choice when it started.
    const chosenProvider = providerId;
    setState({ kind: "starting" });
    let job: ReviewJob;
    try {
      // One review id ties the runner's log lines for this review together.
      job = await startReview(prUrl, chosenProvider, newReviewId());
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

  return (
    <main>
      <h1>PR Evidence Reviewer</h1>
      <p className="lede">
        Checks what a pull request says it does against its diff, tests, and CI. You make the
        approval decision.
      </p>
      <PrLinkForm
        busy={busy}
        onSubmit={(prUrl) => {
          if (!busy) void start(prUrl);
        }}
      />
      <ProviderSelect
        state={providers}
        selected={providerId}
        disabled={busy}
        selectRef={providerRef}
        onChange={(chosen) => {
          setProviderId(chosen);
          // An alert about starting (such as "Choose a model provider first") no longer applies.
          setState((current) => (current.kind === "error" ? { kind: "idle" } : current));
        }}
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
              <Report
                job={state.job}
                report={state.job.report}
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
    </main>
  );
}
