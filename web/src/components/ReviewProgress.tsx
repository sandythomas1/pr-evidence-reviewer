import type { RefObject } from "react";
import { isActive } from "../reviewPolling";
import type { ReviewJob, ReviewStep, StepName, StepStatus } from "../types";

const STEP_LABELS: Record<StepName, string> = {
  fetch_pr: "Fetch the pull request",
  extract_claims: "Find the claims",
  gather_evidence: "Gather the evidence",
  assess_claims: "Check each claim",
};

/** Text and an icon for every state, so a step's state never depends on colour alone. */
const STATE_DISPLAY: Record<StepStatus, { label: string; icon: string }> = {
  pending: { label: "Waiting", icon: "○" },
  running: { label: "In progress", icon: "…" },
  done: { label: "Done", icon: "✓" },
  failed: { label: "Failed", icon: "✗" },
  skipped: { label: "Skipped", icon: "–" },
};

/** A newer runner may send a step this page doesn't know; it's then named from its id. */
export function stepLabel(name: StepName): string {
  return Object.hasOwn(STEP_LABELS, name) ? STEP_LABELS[name] : name.replaceAll("_", " ");
}

function stateDisplay(status: StepStatus) {
  return Object.hasOwn(STATE_DISPLAY, status) ? STATE_DISPLAY[status] : STATE_DISPLAY.pending;
}

// A count only means something once the step has started: a skipped step's "0 of 3" would read as
// work that happened.
const COUNTED: ReadonlySet<StepStatus> = new Set(["running", "done", "failed"]);

/** For example "3 of 7 claims checked", when the step has started and reports counts. */
function stepCount({ name, status, done, total }: ReviewStep): string | null {
  if (!COUNTED.has(status) || done === null || total === null) return null;
  const unit = name === "assess_claims" ? "claims checked" : "done";
  return `${String(done)} of ${String(total)} ${unit}`;
}

interface Props {
  job: ReviewJob;
  /** False once the page has lost track of the review, for example when the runner went away. */
  canCancel: boolean;
  /** True while the page waits for the runner to answer a cancel. */
  cancelling: boolean;
  onCancel: () => void;
  /** The cancelled or failed outcome, so the page can move focus there when the review ends. */
  outcomeRef?: RefObject<HTMLDivElement | null>;
  /** Told whether focus is on the Cancel button, which goes away when the review ends. */
  onCancelFocus?: (focused: boolean) => void;
}

function Outcome({
  job,
  outcomeRef,
}: {
  job: ReviewJob;
  outcomeRef: RefObject<HTMLDivElement | null> | undefined;
}) {
  if (job.status === "cancelled") {
    return (
      <div className="outcome" tabIndex={-1} ref={outcomeRef}>
        Review cancelled.
      </div>
    );
  }
  if (job.status === "failed") {
    const where = job.error ? ` at “${stepLabel(job.error.step)}”` : "";
    const why = job.error?.message ?? "Try again.";
    return (
      <div className="error" role="alert" tabIndex={-1} ref={outcomeRef}>
        The review stopped{where}. {why}
      </div>
    );
  }
  if (isActive(job) && job.cancel_requested) {
    return <p className="hint">Stopping the review…</p>;
  }
  return null;
}

/** The four steps of a review in order, each with its state in words, and a way to stop it. */
export function ReviewProgress({
  job,
  canCancel,
  cancelling,
  onCancel,
  outcomeRef,
  onCancelFocus,
}: Props) {
  const { owner, repo, number } = job.pr;
  const active = isActive(job);
  const stopping = cancelling || job.cancel_requested;
  return (
    <section className="progress" aria-labelledby="progress-title" aria-busy={active}>
      <h2 id="progress-title">Review progress</h2>
      <p className="hint">
        {owner}/{repo} #{number}
      </p>
      <ol className="steps">
        {job.steps.map((step) => {
          const { label, icon } = stateDisplay(step.status);
          const count = stepCount(step);
          return (
            <li key={step.name} className={`step step-${step.status}`}>
              <span className="step-icon" aria-hidden="true">
                {icon}
              </span>{" "}
              <span className="step-name">{stepLabel(step.name)}</span>:{" "}
              <span className="step-state">{label}</span>
              {count && <span className="step-count"> ({count})</span>}
            </li>
          );
        })}
      </ol>
      <Outcome job={job} outcomeRef={outcomeRef} />
      {active && canCancel && (
        // aria-disabled rather than disabled while stopping, so the button keeps focus.
        <button
          type="button"
          className="secondary"
          aria-disabled={stopping || undefined}
          onFocus={() => {
            onCancelFocus?.(true);
          }}
          onBlur={(event) => {
            // A blur with nowhere to go is the button being removed; keep it counted as focused.
            if (event.relatedTarget !== null) onCancelFocus?.(false);
          }}
          onClick={() => {
            // Some browsers don't focus a clicked button, so a click counts as focus too.
            onCancelFocus?.(true);
            if (!stopping) onCancel();
          }}
        >
          {stopping ? "Cancelling…" : "Cancel review"}
        </button>
      )}
    </section>
  );
}
