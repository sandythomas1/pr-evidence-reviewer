import { render, screen, within } from "@testing-library/react";
import { HEAD_SHA, makeCodeCitation, makeVerdictSet } from "../test/fixtures";
import type { ClaimVerdict, DiffCitation } from "../types";
import { ClaimVerdictView, StatusBadge, citationUrl, tallyCounts } from "./VerdictView";

const REPO = { owner: "octo-org", repo: "widgets", number: 42 };
const cite = (path: string, start: number, end = start): DiffCitation => ({
  kind: "diff",
  path,
  start_line: start,
  end_line: end,
});

function firstVerdict(overrides: Partial<ClaimVerdict> = {}): ClaimVerdict {
  const [first] = makeVerdictSet().verdicts;
  if (!first) throw new Error("expected a verdict");
  return { ...first, ...overrides };
}

describe("citationUrl", () => {
  it("links to the cited lines at the reviewed commit", () => {
    expect(citationUrl(REPO, HEAD_SHA, cite("src/upload.py", 10, 14))).toBe(
      `https://github.com/octo-org/widgets/blob/${HEAD_SHA}/src/upload.py#L10-L14`,
    );
  });

  it("encodes each path segment so a file name can't change the link", () => {
    expect(citationUrl(REPO, HEAD_SHA, cite("docs/a b/#x?.py", 1))).toBe(
      `https://github.com/octo-org/widgets/blob/${HEAD_SHA}/docs/a%20b/%23x%3F.py#L1-L1`,
    );
  });

  it("uses the plain view for files GitHub renders as documents", () => {
    expect(citationUrl(REPO, HEAD_SHA, cite("README.md", 3))).toMatch(
      /\/README\.md\?plain=1#L3-L3$/,
    );
  });

  it("refuses a commit id that isn't one", () => {
    expect(citationUrl(REPO, "main", cite("a.py", 1))).toBeNull();
    expect(citationUrl(REPO, `${HEAD_SHA}/../x`, cite("a.py", 1))).toBeNull();
  });
});

describe("StatusBadge", () => {
  it.each([
    ["supported", "✓", "Supported"],
    ["contradicted", "✗", "Contradicted"],
    ["insufficient_evidence", "?", "Insufficient evidence"],
    ["analysis_failed", "!", "Analysis failed"],
  ] as const)("shows %s as text with a decorative icon", (status, icon, label) => {
    render(<StatusBadge status={status} />);

    const badge = screen.getByText(label, { exact: false });
    expect(badge).toHaveTextContent(`${icon} ${label}`);
    expect(within(badge).getByText(icon)).toHaveAttribute("aria-hidden", "true");
  });
});

describe("ClaimVerdictView", () => {
  it("shows the verdict, explanation, linked evidence, missing tests, and edge cases", () => {
    render(<ClaimVerdictView verdict={firstVerdict()} repo={REPO} headSha={HEAD_SHA} />);

    expect(screen.getByText("Supported")).toBeInTheDocument();
    expect(
      screen.getByText("The upload loop now tries three times before giving up."),
    ).toBeInTheDocument();
    const link = screen.getByRole("link", { name: /src\/upload\.py, lines 10–14/ });
    expect(link).toHaveAttribute(
      "href",
      `https://github.com/octo-org/widgets/blob/${HEAD_SHA}/src/upload.py#L10-L14`,
    );
    expect(link).toHaveAttribute("rel", "noreferrer");
    expect(link).toHaveAccessibleName(/opens GitHub in a new tab/);
    expect(screen.getByText(/CI check/)).toHaveTextContent("CI check lint: passed");
    expect(screen.getByRole("heading", { name: "Missing tests" })).toBeInTheDocument();
    expect(screen.getByText("A test where every attempt fails.")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Edge cases to check" })).toBeInTheDocument();
  });

  it("shows code from the repository as repository code, linked at the commit", () => {
    const verdict = firstVerdict({ citations: [makeCodeCitation()] });
    render(<ClaimVerdictView verdict={verdict} repo={REPO} headSha={HEAD_SHA} />);

    const link = screen.getByRole("link", {
      name: /src\/retry\.py, lines 3–8 \(repository code\)/,
    });
    expect(link).toHaveAttribute(
      "href",
      `https://github.com/octo-org/widgets/blob/${HEAD_SHA}/src/retry.py#L3-L8`,
    );
    expect(link).toHaveAccessibleName(/opens GitHub in a new tab/);
  });

  it("names a single cited line of repository code", () => {
    const verdict = firstVerdict({ citations: [makeCodeCitation({ start_line: 5, end_line: 5 })] });
    render(<ClaimVerdictView verdict={verdict} repo={REPO} headSha={HEAD_SHA} />);

    expect(
      screen.getByRole("link", { name: /src\/retry\.py, line 5 \(repository code\)/ }),
    ).toBeInTheDocument();
  });

  it("shows repository code without a link when the commit id isn't valid", () => {
    const verdict = firstVerdict({ citations: [makeCodeCitation()] });
    render(<ClaimVerdictView verdict={verdict} repo={REPO} headSha="not-a-sha" />);

    expect(screen.queryByRole("link")).not.toBeInTheDocument();
    expect(screen.getByText(/repository code/)).toHaveTextContent(
      "src/retry.py, lines 3–8 (repository code)",
    );
  });

  it("names a single cited line", () => {
    const verdict = firstVerdict({ citations: [cite("src/upload.py", 7)] });
    render(<ClaimVerdictView verdict={verdict} repo={REPO} headSha={HEAD_SHA} />);

    expect(screen.getByRole("link", { name: /src\/upload\.py, line 7/ })).toBeInTheDocument();
  });

  it("shows a citation without a link when the commit id isn't valid", () => {
    render(<ClaimVerdictView verdict={firstVerdict()} repo={REPO} headSha="not-a-sha" />);

    expect(screen.queryByRole("link")).not.toBeInTheDocument();
    expect(screen.getByText("src/upload.py")).toBeInTheDocument();
  });

  it("leaves out empty sections and shows the notes", () => {
    const [, second] = makeVerdictSet().verdicts;
    if (!second) throw new Error("expected a verdict");
    const verdict = { ...second, notes: ["The tests check failed at this commit."] };
    render(<ClaimVerdictView verdict={verdict} repo={REPO} headSha={HEAD_SHA} />);

    expect(screen.getByText("Insufficient evidence")).toBeInTheDocument();
    expect(screen.getByText("The tests check failed at this commit.")).toBeInTheDocument();
    expect(screen.queryByRole("heading")).not.toBeInTheDocument();
  });

  it("says how many citations were left out, once, in place of the runner's note", () => {
    const [, second] = makeVerdictSet().verdicts;
    if (!second) throw new Error("expected a verdict");
    render(<ClaimVerdictView verdict={second} repo={REPO} headSha={HEAD_SHA} />);

    expect(
      screen.getByText(
        "1 citation was left out because it couldn't be confirmed against the code or CI checks at this commit.",
      ),
    ).toBeInTheDocument();
    // The runner's own note ("…, so it isn't listed as evidence.") isn't repeated.
    expect(screen.queryByText(/isn't listed as evidence/)).not.toBeInTheDocument();
    expect(screen.getAllByText(/left out/)).toHaveLength(1);
  });

  it("counts several left-out citations in the plural", () => {
    const verdict = firstVerdict({ dropped_citations: 2, notes: [] });
    render(<ClaimVerdictView verdict={verdict} repo={REPO} headSha={HEAD_SHA} />);

    expect(
      screen.getByText(
        "2 citations were left out because they couldn't be confirmed against the code or CI checks at this commit.",
      ),
    ).toBeInTheDocument();
  });

  it("says nothing about left-out citations when there were none, and keeps every note", () => {
    const note = "3 citations were left out because they were stale.";
    render(
      <ClaimVerdictView verdict={firstVerdict({ notes: [note] })} repo={REPO} headSha={HEAD_SHA} />,
    );

    expect(screen.getByText(note)).toBeInTheDocument();
    expect(screen.queryByText(/couldn't be confirmed/)).not.toBeInTheDocument();
  });

  it("shows a status it doesn't know as analysis failed instead of crashing", () => {
    const verdict = firstVerdict({ status: "approved" as ClaimVerdict["status"] });
    render(<ClaimVerdictView verdict={verdict} repo={REPO} headSha={HEAD_SHA} />);

    expect(screen.getByText("Analysis failed")).toBeInTheDocument();
  });

  it("shows model text as text, never as markup", () => {
    const verdict = firstVerdict({ explanation: "<img src=x onerror=alert(1)>" });
    const { container } = render(
      <ClaimVerdictView verdict={verdict} repo={REPO} headSha={HEAD_SHA} />,
    );

    expect(screen.getByText("<img src=x onerror=alert(1)>")).toBeInTheDocument();
    expect(container.querySelector("img")).toBeNull();
  });
});

describe("review mode label", () => {
  it.each([
    ["standard", "Standard review"],
    ["deep", "Deep review"],
  ] as const)("labels a %s verdict as text after the status badge", (mode, label) => {
    const { container } = render(
      <ClaimVerdictView verdict={firstVerdict({ mode })} repo={REPO} headSha={HEAD_SHA} />,
    );

    const modeLabel = screen.getByText(label);
    expect(modeLabel).toHaveClass("mode-label");
    const status = container.querySelector(".verdict-status");
    expect(status).toContainElement(modeLabel);
    const badge = screen.getByText("Supported", { exact: false });
    expect(badge).toHaveTextContent("✓ Supported");
    expect(badge).not.toContainElement(modeLabel);
    expect(
      badge.compareDocumentPosition(modeLabel) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  });

  it("leaves out the label when the verdict is in the report's own mode", () => {
    const { container } = render(
      <ClaimVerdictView
        verdict={firstVerdict({ mode: "standard" })}
        repo={REPO}
        headSha={HEAD_SHA}
        reportMode="standard"
      />,
    );

    expect(container.querySelector(".mode-label")).toBeNull();
  });

  it("labels a verdict whose mode differs from the report's", () => {
    render(
      <ClaimVerdictView
        verdict={firstVerdict({ mode: "deep" })}
        repo={REPO}
        headSha={HEAD_SHA}
        reportMode="standard"
      />,
    );

    expect(screen.getByText("Deep review")).toHaveClass("mode-label");
  });

  it("shows only one of the two labels", () => {
    render(
      <ClaimVerdictView verdict={firstVerdict({ mode: "deep" })} repo={REPO} headSha={HEAD_SHA} />,
    );

    expect(screen.queryByText("Standard review")).not.toBeInTheDocument();
  });

  it("shows no label for a mode it doesn't know, and still shows the verdict", () => {
    const verdict = firstVerdict({ mode: "turbo" as ClaimVerdict["mode"] });
    const { container } = render(
      <ClaimVerdictView verdict={verdict} repo={REPO} headSha={HEAD_SHA} />,
    );

    expect(container.querySelector(".mode-label")).toBeNull();
    expect(screen.queryByText(/turbo/)).not.toBeInTheDocument();
    expect(screen.getByText("Supported", { exact: false })).toHaveTextContent("✓ Supported");
  });
});

describe("tallyCounts", () => {
  it("names each count in the same words and order as the report", () => {
    expect(
      tallyCounts({
        claims: 4,
        supported: 1,
        contradicted: 1,
        insufficient_evidence: 1,
        analysis_failed: 1,
      }),
    ).toBe("1 supported, 1 contradicted, 1 insufficient evidence, 1 analysis failed");
  });

  it("leaves out the statuses no claim has", () => {
    expect(
      tallyCounts({
        claims: 3,
        supported: 0,
        contradicted: 2,
        insufficient_evidence: 0,
        analysis_failed: 1,
      }),
    ).toBe("2 contradicted, 1 analysis failed");
  });
});
