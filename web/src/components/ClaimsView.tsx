import type { Claim, ClaimKind, ClaimSet, ReviewMode } from "../types";
import {
  AnalysisFailed,
  ClaimVerdictView,
  noneAssessed,
  withoutDroppedNote,
  type VerdictsState,
} from "./VerdictView";

const KIND_LABELS: Record<ClaimKind, string> = {
  behavior: "Behavior",
  test: "Tests",
  performance: "Performance",
  security: "Security",
  refactor: "Refactor",
  docs: "Docs",
  other: "Other",
};

const NOT_ASSESSED = "The model didn't return an assessment for this claim.";
const NOT_CHECKED = "This claim couldn't be checked, so it has no verdict.";
const NONE_ASSESSED = "None of the claims could be checked, so none of them has a verdict.";

export type ClaimsState =
  { kind: "loading" } | { kind: "error"; message: string } | { kind: "loaded"; claims: ClaimSet };

interface Props {
  state: ClaimsState;
  verdicts?: VerdictsState;
  /** The display name for the provider id in the claim set, when the runner listed it. */
  providerName?: string | null;
  /** The same, for the provider id in the verdict set. */
  verdictsProviderName?: string | null;
  /**
   * Set when the report summary is shown above, for a review run in this mode. The summary then
   * names the model and the mode, so the claims don't repeat them.
   */
  summaryMode?: ReviewMode | null;
}

/** For example "Claude Code, using claude-opus-5-5", or null when nothing is known. */
function who(providerName: string | null, provider: string | null, model: string | null) {
  if (providerName) return model ? `${providerName}, using ${model}` : providerName;
  return model ?? provider;
}

/** For example "Found by Claude Code, using claude-opus-5-5." */
function attribution(
  verb: "Found" | "Checked",
  providerName: string | null,
  provider: string | null,
  model: string | null,
) {
  const name = who(providerName, provider, model);
  return name ? `${verb} by ${name}.` : null;
}

function ClaimAssessment({
  claim,
  verdicts,
  reportMode,
}: {
  claim: Claim;
  verdicts: VerdictsState;
  reportMode: ReviewMode | null;
}) {
  if (verdicts.kind === "error") return <AnalysisFailed reason={NOT_CHECKED} />;
  if (verdicts.kind !== "loaded") return null;
  const { verdicts: set, repo } = verdicts;
  const verdict = set.verdicts.find((item) => item.claim_id === claim.id);
  if (!verdict) return <AnalysisFailed reason={NOT_ASSESSED} />;
  return (
    <ClaimVerdictView
      verdict={verdict}
      repo={repo}
      headSha={set.head_sha}
      reportMode={reportMode}
    />
  );
}

function VerdictsSummary({ claims, verdicts }: { claims: Claim[]; verdicts: VerdictsState }) {
  if (verdicts.kind === "idle") {
    return (
      <p className="hint">
        What the pull request says it does, in the author&apos;s words. None of these has been
        checked against the code yet.
      </p>
    );
  }
  if (verdicts.kind === "loading") {
    return (
      <p className="hint">
        Checking each claim against the diff, the repository&apos;s code and tests, and the CI
        checks. The first review of a commit can take a few minutes…
      </p>
    );
  }
  if (verdicts.kind === "error") {
    return (
      <div className="error" role="alert">
        Couldn&apos;t check the claims. {verdicts.message}
      </div>
    );
  }

  const { scope_limitations: notChecked, dropped_citations: dropped } = verdicts.verdicts;
  // The report summary states how many citations were left out, so the runner's note isn't repeated.
  const notes = withoutDroppedNote(verdicts.verdicts.notes, dropped);
  // With no verdict at all, the reason comes first and nothing describes verdicts.
  const failed = noneAssessed(claims, verdicts.verdicts);
  return (
    <>
      {failed ? (
        <div className="error" role="alert">
          {(notes.length > 0 ? notes : [NONE_ASSESSED]).map((note) => (
            <p key={note}>{note}</p>
          ))}
        </div>
      ) : (
        notes.map((note) => (
          <p key={note} className="note">
            {note}
          </p>
        ))
      )}
      {notChecked.length > 0 && (
        <section aria-labelledby="verdicts-gaps-title" className="gaps">
          <h4 id="verdicts-gaps-title">Not checked</h4>
          <ul>
            {notChecked.map((gap) => (
              <li key={gap}>{gap}</li>
            ))}
          </ul>
        </section>
      )}
    </>
  );
}

function Body({
  state,
  verdicts = { kind: "idle" },
  providerName = null,
  verdictsProviderName = null,
  summaryMode = null,
}: Props) {
  if (state.kind === "loading") {
    return <p className="hint">Reading the description and pulling out its claims…</p>;
  }
  if (state.kind === "error") {
    return (
      <div className="error" role="alert">
        Couldn&apos;t pull out the claims. {state.message}
      </div>
    );
  }

  const { claims, notes, scope_limitations: notRead, model, provider } = state.claims;
  const assessed = verdicts.kind === "loaded" && !noneAssessed(claims, verdicts.verdicts);
  const checkedSet = verdicts.kind === "loaded" ? verdicts.verdicts : null;
  const checker = checkedSet
    ? who(verdictsProviderName, checkedSet.provider, checkedSet.model)
    : null;
  let credits: string[];
  if (summaryMode === null) {
    const found = attribution("Found", providerName, provider, model);
    const checked = assessed && checker ? `Checked by ${checker}.` : null;
    credits = [found, checked].filter((line) => line !== null);
  } else {
    // The summary's Model row names who checked the claims. Only a different finder needs a line.
    const finder = who(providerName, provider, model);
    const differ = assessed && finder && checker && provider !== checkedSet?.provider;
    credits = differ ? [`Claims found by ${finder}; checked by ${checker}.`] : [];
  }
  return (
    <>
      {claims.length > 0 && <VerdictsSummary claims={claims} verdicts={verdicts} />}
      {notes.map((note) => (
        <p key={note} className="note">
          {note}
        </p>
      ))}
      {notRead.length > 0 && (
        <section aria-labelledby="claims-gaps-title" className="gaps">
          <h4 id="claims-gaps-title">Not read</h4>
          <ul>
            {notRead.map((gap) => (
              <li key={gap}>{gap}</li>
            ))}
          </ul>
        </section>
      )}
      {claims.length > 0 && (
        <ol className="claims">
          {claims.map((claim) => (
            <li key={claim.id} className="claim">
              <span className="badge neutral">{KIND_LABELS[claim.kind]}</span>
              <p className="statement">{claim.statement}</p>
              <blockquote>{claim.quote}</blockquote>
              <ClaimAssessment claim={claim} verdicts={verdicts} reportMode={summaryMode} />
            </li>
          ))}
        </ol>
      )}
      {credits.map((line) => (
        <p key={line} className="hint">
          {line}
        </p>
      ))}
    </>
  );
}

export function ClaimsView({
  state,
  verdicts = { kind: "idle" },
  providerName = null,
  verdictsProviderName = null,
  summaryMode = null,
}: Props) {
  const count = state.kind === "loaded" ? ` (${String(state.claims.claims.length)})` : "";
  return (
    <section
      className="claims-section"
      aria-labelledby="claims-title"
      aria-busy={state.kind === "loading" || verdicts.kind === "loading"}
    >
      <h3 id="claims-title">Claims{count}</h3>
      <Body
        state={state}
        verdicts={verdicts}
        providerName={providerName}
        verdictsProviderName={verdictsProviderName}
        summaryMode={summaryMode}
      />
    </section>
  );
}
