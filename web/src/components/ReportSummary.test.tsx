import { render, screen, within } from "@testing-library/react";
import {
  HEAD_SHA,
  makeClaimSet,
  makeFailedVerdictSet,
  makeSnapshot,
  makeVerdictSet,
} from "../test/fixtures";
import type { ReviewReport } from "../types";
import { ReportSummary } from "./ReportSummary";

const PACKET = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08";

function makeReport(overrides: Partial<ReviewReport> = {}): ReviewReport {
  return {
    snapshot: makeSnapshot(),
    claims: makeClaimSet(),
    verdicts: makeVerdictSet(),
    ...overrides,
  };
}

function renderSummary(report = makeReport(), providerName: string | null = "Claude Code") {
  render(<ReportSummary report={report} mode="standard" providerName={providerName} />);
  return screen.getByRole("region", { name: "Review summary" });
}

/** The value next to a label in "What was inspected". */
function inspected(label: string) {
  const term = screen.getByText(label, { selector: "dt" });
  return term.nextElementSibling;
}

describe("ReportSummary", () => {
  it("counts the verdicts in words, a claim with no verdict as analysis failed", () => {
    const base = makeVerdictSet();
    const [first] = base.verdicts;
    if (!first) throw new Error("expected a verdict");
    const verdicts = {
      ...base,
      verdicts: [...base.verdicts, { ...first, claim_id: "c3", status: "contradicted" as const }],
    };
    const claims = makeClaimSet();
    claims.claims = [
      ...claims.claims,
      { id: "c3", quote: "Faster.", statement: "Uploads are faster.", kind: "performance" },
      { id: "c4", quote: "Safe.", statement: "Nothing else changed.", kind: "other" },
    ];

    renderSummary(makeReport({ claims, verdicts }));

    expect(
      screen.getByText(
        "Of 4 claims: 1 supported, 1 contradicted, 1 insufficient evidence, 1 analysis failed.",
      ),
    ).toBeInTheDocument();
  });

  it("says when there were no claims to check", () => {
    renderSummary(makeReport({ claims: makeClaimSet({ claims: [] }) }));

    expect(screen.getByText("There were no claims to check.")).toBeInTheDocument();
  });

  it("lists what was inspected", () => {
    renderSummary(makeReport({ verdicts: makeVerdictSet({ packet_hash: PACKET }) }));

    expect(inspected("Pull request")).toHaveTextContent("octo-org/widgets #42 at aaaaaaa");
    expect(within(inspected("Pull request") as HTMLElement).getByText("aaaaaaa")).toHaveAttribute(
      "title",
      HEAD_SHA,
    );
    expect(inspected("Changed files")).toHaveTextContent("2");
    expect(inspected("CI checks")).toHaveTextContent("3");
    expect(inspected("Review type")).toHaveTextContent("Standard review");
    expect(inspected("Model")).toHaveTextContent("Claude Code, using claude-opus-5-5");
    expect(inspected("Evidence ID")).toHaveTextContent(PACKET.slice(0, 12));
    expect(
      within(inspected("Evidence ID") as HTMLElement).getByText(PACKET.slice(0, 12)),
    ).toHaveAttribute("title", PACKET);
    expect(inspected("Evidence ID")).not.toHaveTextContent(PACKET);
  });

  it("says when no CI checks were reported, and leaves out a missing evidence packet", () => {
    renderSummary(makeReport({ snapshot: makeSnapshot({ checks: [] }) }));

    expect(inspected("CI checks")).toHaveTextContent("None reported");
    expect(screen.queryByText("Evidence ID")).not.toBeInTheDocument();
  });

  it("names the model alone when the provider isn't listed", () => {
    renderSummary(makeReport(), null);

    expect(inspected("Model")).toHaveTextContent(/^claude-opus-5-5$/);
  });

  it("names just the provider when the model isn't known", () => {
    const report = makeReport({
      claims: makeClaimSet({ model: null }),
      verdicts: makeVerdictSet({ model: null }),
    });
    renderSummary(report, "Codex");

    expect(inspected("Model")).toHaveTextContent(/^Codex$/);
  });

  it("states how many citations were left out in all", () => {
    renderSummary(makeReport({ verdicts: makeVerdictSet({ dropped_citations: 3 }) }));

    expect(
      screen.getByText(
        "Across all claims, 3 citations were left out because they couldn't be confirmed against the code or CI checks at this commit.",
      ),
    ).toBeInTheDocument();
  });

  it("says nothing about left-out citations when there were none", () => {
    renderSummary(makeReport({ verdicts: makeVerdictSet({ dropped_citations: 0 }) }));

    expect(screen.queryByText(/left out/)).not.toBeInTheDocument();
  });

  it("always says the person decides, and what the review can't tell them", () => {
    const summary = renderSummary(makeReport({ verdicts: makeFailedVerdictSet() }));

    expect(within(summary).getByRole("heading", { name: "You decide" })).toBeInTheDocument();
    expect(summary).toHaveTextContent(
      "This report doesn't approve or reject the pull request. You make that decision.",
    );
    expect(
      within(summary).getByRole("heading", { name: "What this can't tell you" }),
    ).toBeInTheDocument();
    for (const limit of [
      "Reading code can't prove how it runs.",
      "A test isn't proof that it ran.",
      "This tool never runs the pull request's code.",
      "Only the evidence described under “What was inspected” was used. Anything under “Not inspected”, “Not read” or “Not checked” wasn't.",
    ]) {
      expect(within(summary).getByText(limit)).toBeInTheDocument();
    }
  });

  it("says nothing about what verdicts cover when no claim got a verdict", () => {
    const summary = renderSummary(makeReport({ verdicts: makeFailedVerdictSet() }));

    expect(within(summary).queryByText(/Each verdict covers/)).not.toBeInTheDocument();
    expect(
      within(summary).getByRole("heading", { name: "What was inspected" }),
    ).toBeInTheDocument();
    expect(within(summary).getByRole("heading", { name: "You decide" })).toBeInTheDocument();
    expect(
      within(summary).getByRole("heading", { name: "What this can't tell you" }),
    ).toBeInTheDocument();
  });

  it("says what verdicts cover when some claims got one", () => {
    const summary = renderSummary();

    expect(
      within(summary).getByText(/Each verdict covers only the evidence this tool could read/),
    ).toBeInTheDocument();
  });

  it("keeps a sensible heading outline", () => {
    const summary = renderSummary();

    expect(within(summary).getByRole("heading", { level: 2 })).toHaveTextContent("Review summary");
    expect(within(summary).queryByRole("heading", { level: 4 })).not.toBeInTheDocument();
    expect(
      within(summary)
        .getAllByRole("heading", { level: 3 })
        .map((heading) => heading.textContent),
    ).toEqual(["You decide", "What was inspected", "What this can't tell you"]);
  });

  it("shows repository and model text as text, never as markup", () => {
    const { container } = render(
      <ReportSummary
        report={makeReport({
          verdicts: makeVerdictSet({ model: "<img src=x onerror=alert(1)>" }),
        })}
        mode="standard"
        providerName={null}
      />,
    );

    expect(container.querySelector("img")).toBeNull();
  });
});
