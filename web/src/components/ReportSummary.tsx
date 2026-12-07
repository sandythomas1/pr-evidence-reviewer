import type { RefObject } from "react";
import type { ReviewMode, ReviewReport } from "../types";
import { shortSha } from "./SnapshotView";
import { droppedCitationsText, modeLabel, noneAssessed, verdictCounts } from "./VerdictView";

// An evidence packet id is a long content hash; this many characters tell two apart in practice.
const SHORT_HASH = 12;

interface Props {
  report: ReviewReport;
  mode: ReviewMode;
  /** The display name of the provider that checked the claims, when the runner listed it. */
  providerName: string | null;
  /** Lets the page move focus to the summary when a review it was following finishes. */
  headingRef?: RefObject<HTMLHeadingElement | null>;
}

/**
 * For example "Claude Code, using claude-opus-5-5". Without a listed provider name it falls back to
 * the model alone, as the claims do, rather than showing the runner's internal provider id beside it.
 */
function modelUsed(providerName: string | null, report: ReviewReport): string | null {
  const { verdicts, claims } = report;
  const model = verdicts.model ?? claims.model;
  if (providerName) return model ? `${providerName}, using ${model}` : providerName;
  return model ?? verdicts.provider ?? claims.provider;
}

function Counts({ report }: { report: ReviewReport }) {
  const { claims } = report.claims;
  if (claims.length === 0) return <p>There were no claims to check.</p>;
  const noun = claims.length === 1 ? "claim" : "claims";
  return (
    <p className="verdict-counts">
      Of {claims.length} {noun}: {verdictCounts(claims, report.verdicts)}.
    </p>
  );
}

function Inspected({ report, mode, providerName }: Omit<Props, "headingRef">) {
  const { snapshot, verdicts } = report;
  const { ref, head } = snapshot;
  const review = modeLabel(mode);
  const model = modelUsed(providerName, report);
  const packet = verdicts.packet_hash;
  // With no verdict at all, nothing on the page should read as describing verdicts.
  const anyVerdict = !noneAssessed(report.claims.claims, verdicts);
  return (
    <>
      <h3>What was inspected</h3>
      {anyVerdict && (
        <p>
          Each verdict covers only the evidence this tool could read at this commit: the diff and
          the CI checks, plus, when the repository could be read, a search of its code, its tests,
          and the functions and classes around each change.
        </p>
      )}
      <dl className="inspected">
        <dt>Pull request</dt>
        <dd>
          {ref.owner}/{ref.repo} #{ref.number} at <code title={head.sha}>{shortSha(head.sha)}</code>
        </dd>
        <dt>Changed files</dt>
        <dd>{snapshot.changed_files_count}</dd>
        <dt>CI checks</dt>
        <dd>{snapshot.checks.length === 0 ? "None reported" : snapshot.checks.length}</dd>
        {review && (
          <>
            <dt>Review type</dt>
            <dd>{review}</dd>
          </>
        )}
        {model && (
          <>
            <dt>Model</dt>
            <dd>{model}</dd>
          </>
        )}
        {packet && (
          <>
            <dt>Evidence ID</dt>
            <dd>
              <code title={packet}>{packet.slice(0, SHORT_HASH)}</code>
            </dd>
          </>
        )}
      </dl>
    </>
  );
}

/**
 * The top of a finished report: the verdicts in numbers, what the review read, and the limits of
 * what it can say. The "You decide" boundary and the limits show on every report.
 */
export function ReportSummary({ report, mode, providerName, headingRef }: Props) {
  const dropped = report.verdicts.dropped_citations;
  return (
    <section className="report-summary" aria-labelledby="report-summary-title">
      <h2 id="report-summary-title" tabIndex={-1} ref={headingRef}>
        Review summary
      </h2>
      <Counts report={report} />
      {dropped > 0 && <p className="note">Across all claims, {droppedCitationsText(dropped)}</p>}
      <div className="you-decide">
        <h3>You decide</h3>
        <p>This report doesn&apos;t approve or reject the pull request. You make that decision.</p>
      </div>
      <Inspected report={report} mode={mode} providerName={providerName} />
      <h3>What this can&apos;t tell you</h3>
      <ul>
        <li>Reading code can&apos;t prove how it runs.</li>
        <li>A test isn&apos;t proof that it ran.</li>
        <li>This tool never runs the pull request&apos;s code.</li>
        <li>
          Only the evidence described under “What was inspected” was used. Anything under “Not
          inspected”, “Not read” or “Not checked” wasn&apos;t.
        </li>
      </ul>
    </section>
  );
}
