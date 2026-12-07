import type { RefObject } from "react";
import type { ReviewMode, ReviewReport } from "../types";
import { ClaimsView } from "./ClaimsView";
import type { ProvidersState } from "./ProviderSelect";
import { ReportSummary } from "./ReportSummary";
import { SnapshotView } from "./SnapshotView";

function providerName(providers: ProvidersState, providerId: string | null): string | null {
  if (providers.kind !== "loaded" || providerId === null) return null;
  return providers.providers.find((provider) => provider.id === providerId)?.name ?? null;
}

interface Props {
  report: ReviewReport;
  /** The mode the whole review ran in. */
  mode: ReviewMode;
  providers: ProvidersState;
  /** Lets the page move focus to the summary. */
  headingRef?: RefObject<HTMLHeadingElement | null>;
}

/** A finished review's report: the summary, the pull request, then each claim with its verdict. */
export function ReportView({ report, mode, providers, headingRef }: Props) {
  const { snapshot, claims, verdicts } = report;
  const checkedBy = providerName(providers, verdicts.provider ?? claims.provider);
  return (
    <>
      <ReportSummary report={report} mode={mode} providerName={checkedBy} headingRef={headingRef} />
      <SnapshotView snapshot={snapshot} />
      {/* Every citation refers to the commit the verdicts were checked at: this snapshot's. */}
      <ClaimsView
        state={{ kind: "loaded", claims }}
        verdicts={{ kind: "loaded", verdicts, repo: snapshot.ref }}
        providerName={providerName(providers, claims.provider)}
        verdictsProviderName={providerName(providers, verdicts.provider)}
        summaryMode={mode}
      />
    </>
  );
}
