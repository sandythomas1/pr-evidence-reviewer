import type {
  CheckCitation,
  Claim,
  ClaimStatus,
  ClaimVerdict,
  CodeCitation,
  DiffCitation,
  PullRequestRef,
  ReviewMode,
  VerdictSet,
  VerdictTally,
} from "../types";
import { checkOutcome } from "./SnapshotView";

export type VerdictsState =
  | { kind: "idle" }
  | { kind: "loading" }
  | { kind: "error"; message: string }
  | { kind: "loaded"; verdicts: VerdictSet; repo: PullRequestRef };

/** Text and an icon for every status, so the verdict never depends on colour alone. */
const STATUS_DISPLAY: Record<ClaimStatus, { label: string; icon: string; tone: string }> = {
  supported: { label: "Supported", icon: "✓", tone: "pass" },
  contradicted: { label: "Contradicted", icon: "✗", tone: "fail" },
  insufficient_evidence: { label: "Insufficient evidence", icon: "?", tone: "pending" },
  analysis_failed: { label: "Analysis failed", icon: "!", tone: "neutral" },
};

/** Which review produced the verdict, as words rather than a colour. */
const MODE_LABELS: Record<ReviewMode, string> = {
  standard: "Standard review",
  deep: "Deep review",
};

/** The mode as words, or null for a mode a newer runner sent that this page doesn't know. */
export function modeLabel(mode: ReviewMode): string | null {
  return Object.hasOwn(MODE_LABELS, mode) ? MODE_LABELS[mode] : null;
}

/** A newer runner may send a mode this page doesn't know; it then shows no label at all. */
function ModeLabel({ mode }: { mode: ReviewMode }) {
  const label = modeLabel(mode);
  if (label === null) return null;
  return (
    <>
      <span className="visually-hidden">, </span>
      <span className="mode-label">{label}</span>
    </>
  );
}

export const STATUS_ORDER: ClaimStatus[] = [
  "supported",
  "contradicted",
  "insufficient_evidence",
  "analysis_failed",
];

/** The runner may be newer than this page; a status it doesn't know shows as analysis failed. */
const knownStatus = (status: ClaimStatus): ClaimStatus =>
  Object.hasOwn(STATUS_DISPLAY, status) ? status : "analysis_failed";

function statusDisplay(status: ClaimStatus) {
  return STATUS_DISPLAY[knownStatus(status)];
}

export const statusLabel = (status: ClaimStatus) => statusDisplay(status).label;

/** True when no claim got a verdict, for example because the model provider failed. */
export function noneAssessed(claims: Claim[], set: VerdictSet): boolean {
  return claims.every((claim) => {
    const verdict = set.verdicts.find((item) => item.claim_id === claim.id);
    return !verdict || statusDisplay(verdict.status) === STATUS_DISPLAY.analysis_failed;
  });
}

/** For example "1 supported, 1 insufficient evidence": each status some claim has, in order. */
export function tallyCounts(tally: VerdictTally): string {
  return STATUS_ORDER.map((status) => {
    const count = tally[status];
    return count ? `${String(count)} ${statusLabel(status).toLowerCase()}` : null;
  })
    .filter((part) => part !== null)
    .join(", ");
}

/**
 * Verdict counts over the claims, for example "1 supported, 1 insufficient evidence". A claim the
 * model returned no verdict for counts as analysis failed, as it's shown.
 */
export function verdictCounts(claims: Claim[], set: VerdictSet): string {
  const tally: VerdictTally = {
    claims: claims.length,
    supported: 0,
    contradicted: 0,
    insufficient_evidence: 0,
    analysis_failed: 0,
  };
  for (const claim of claims) {
    const verdict = set.verdicts.find((item) => item.claim_id === claim.id);
    tally[knownStatus(verdict ? verdict.status : "analysis_failed")] += 1;
  }
  return tallyCounts(tally);
}

/** For example "1 citation was left out because it couldn't be confirmed against …". */
export function droppedCitationsText(count: number): string {
  return count === 1
    ? "1 citation was left out because it couldn't be confirmed against the code or CI checks at this commit."
    : `${String(count)} citations were left out because they couldn't be confirmed against the code or CI checks at this commit.`;
}

// The runner also writes each dropped-citation count as a note. The page states the count itself,
// so it leaves that note out instead of saying it twice. If the runner's wording changes, the note
// shows again: it's only ever a repeat, never lost information.
const DROPPED_CITATIONS_NOTE = /^\d+ citations? (?:in all )?(?:was|were) left out because/;

/** The notes, minus the runner's own dropped-citations note when the page shows the count. */
export function withoutDroppedNote(notes: string[], dropped: number): string[] {
  return dropped > 0 ? notes.filter((note) => !DROPPED_CITATIONS_NOTE.test(note)) : notes;
}

const COMMIT_SHA = /^[0-9a-f]{40}$/;
// GitHub renders these as documents, where line anchors only work in the plain view.
const RENDERED_DOCS = /\.(md|markdown|mdx|rst|adoc|org)$/i;

type LineCitation = DiffCitation | CodeCitation;

/** A link to the cited lines at the reviewed commit, or null if the commit id isn't one. */
export function citationUrl(
  repo: PullRequestRef,
  headSha: string,
  citation: LineCitation,
): string | null {
  if (!COMMIT_SHA.test(headSha)) return null;
  const path = citation.path.split("/").map(encodeURIComponent).join("/");
  const plain = RENDERED_DOCS.test(citation.path) ? "?plain=1" : "";
  const lines = `L${String(citation.start_line)}-L${String(citation.end_line)}`;
  const owner = encodeURIComponent(repo.owner);
  const name = encodeURIComponent(repo.repo);
  return `https://github.com/${owner}/${name}/blob/${headSha}/${path}${plain}#${lines}`;
}

function lineRange({ start_line: start, end_line: end }: LineCitation) {
  return start === end ? `line ${String(start)}` : `lines ${String(start)}–${String(end)}`;
}

export function StatusBadge({ status }: { status: ClaimStatus }) {
  const { label, icon, tone } = statusDisplay(status);
  return (
    <span className={`badge verdict-badge ${tone}`}>
      <span aria-hidden="true">{icon}</span> {label}
    </span>
  );
}

function DiffCitationItem({
  citation,
  repo,
  headSha,
}: {
  citation: LineCitation;
  repo: PullRequestRef;
  headSha: string;
}) {
  const url = citationUrl(repo, headSha, citation);
  const label = (
    <>
      <code>{citation.path}</code>, {lineRange(citation)}
      {citation.kind === "code" && " (repository code)"}
    </>
  );
  if (!url) return <li>{label}</li>;
  return (
    <li>
      <a href={url} target="_blank" rel="noreferrer">
        {label}
        <span className="visually-hidden"> (opens GitHub in a new tab)</span>
      </a>
    </li>
  );
}

function CheckCitationItem({ citation }: { citation: CheckCitation }) {
  return (
    <li>
      CI check <code>{citation.name}</code>: {checkOutcome(citation).label}
    </li>
  );
}

function TextList({ title, items }: { title: string; items: string[] }) {
  if (items.length === 0) return null;
  return (
    <>
      <h4>{title}</h4>
      <ul>
        {items.map((item, index) => (
          <li key={String(index)}>{item}</li>
        ))}
      </ul>
    </>
  );
}

export function ClaimVerdictView({
  verdict,
  repo,
  headSha,
  reportMode = null,
}: {
  verdict: ClaimVerdict;
  repo: PullRequestRef;
  headSha: string;
  /** The mode the whole report was run in. A verdict in that mode needs no label of its own. */
  reportMode?: ReviewMode | null;
}) {
  const { citations } = verdict;
  return (
    <div className="verdict">
      <p className="verdict-status">
        <StatusBadge status={verdict.status} />
        {verdict.mode !== reportMode && <ModeLabel mode={verdict.mode} />}
      </p>
      {verdict.explanation && <p>{verdict.explanation}</p>}
      {withoutDroppedNote(verdict.notes, verdict.dropped_citations).map((note) => (
        <p key={note} className="note">
          {note}
        </p>
      ))}
      {verdict.dropped_citations > 0 && (
        <p className="note dropped-citations">{droppedCitationsText(verdict.dropped_citations)}</p>
      )}
      {citations.length > 0 && (
        <>
          <h4>Evidence</h4>
          <ul className="citations">
            {citations.map((citation, index) =>
              citation.kind === "diff" || citation.kind === "code" ? (
                <DiffCitationItem
                  key={String(index)}
                  citation={citation}
                  repo={repo}
                  headSha={headSha}
                />
              ) : (
                <CheckCitationItem key={String(index)} citation={citation} />
              ),
            )}
          </ul>
        </>
      )}
      <TextList title="Missing tests" items={verdict.missing_tests} />
      <TextList title="Edge cases to check" items={verdict.edge_cases} />
    </div>
  );
}

/** Shown for a claim when no verdict exists: the model skipped it or the check failed. */
export function AnalysisFailed({ reason }: { reason: string }) {
  return (
    <div className="verdict">
      <p className="verdict-status">
        <StatusBadge status="analysis_failed" />
      </p>
      <p className="note">{reason}</p>
    </div>
  );
}
