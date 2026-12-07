import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { makeJob, makeSteps } from "../test/fixtures";
import type { ReviewJob, StepName, StepStatus } from "../types";
import { ReviewProgress } from "./ReviewProgress";

function renderProgress(job: ReviewJob, props: { canCancel?: boolean; cancelling?: boolean } = {}) {
  const onCancel = vi.fn();
  render(
    <ReviewProgress
      job={job}
      canCancel={props.canCancel ?? true}
      cancelling={props.cancelling ?? false}
      onCancel={onCancel}
    />,
  );
  return onCancel;
}

const items = () => within(screen.getByRole("list")).getAllByRole("listitem");

describe("ReviewProgress", () => {
  it("lists the four steps in order as an ordered list, in plain words", () => {
    renderProgress(makeJob());

    expect(screen.getByRole("heading", { name: "Review progress" })).toBeInTheDocument();
    expect(screen.getByRole("list").tagName).toBe("OL");
    expect(items().map((item) => item.textContent)).toEqual([
      "○ Fetch the pull request: Waiting",
      "○ Find the claims: Waiting",
      "○ Gather the evidence: Waiting",
      "○ Check each claim: Waiting",
    ]);
    expect(screen.getByText("octo-org/widgets #42")).toBeInTheDocument();
  });

  it.each([
    ["pending", "○", "Waiting"],
    ["running", "…", "In progress"],
    ["done", "✓", "Done"],
    ["failed", "✗", "Failed"],
    ["skipped", "–", "Skipped"],
  ] as const)("shows a %s step as text, with a decorative icon", (status, icon, label) => {
    renderProgress(makeJob({ steps: makeSteps([status, "pending", "pending", "pending"]) }));

    const [first] = items();
    if (!first) throw new Error("expected a step");
    expect(first).toHaveTextContent(`Fetch the pull request: ${label}`);
    expect(within(first).getByText(icon)).toHaveAttribute("aria-hidden", "true");
  });

  it("counts the claims checked so far", () => {
    const steps = makeSteps(["done", "done", "done", "running"], { done: 3, total: 7 });
    renderProgress(makeJob({ status: "running", steps }));

    expect(items()[3]).toHaveTextContent("Check each claim: In progress (3 of 7 claims checked)");
  });

  it.each(["skipped", "pending"] as const)(
    "shows no count on a %s step, only its state",
    (status) => {
      const steps = makeSteps(["done", "done", "done", status], { done: 0, total: 3 });
      renderProgress(makeJob({ status: "cancelled", steps }));

      expect(items()[3]?.textContent).toBe(
        status === "skipped" ? "– Check each claim: Skipped" : "○ Check each claim: Waiting",
      );
    },
  );

  it.each(["done", "failed"] as const)("keeps the count on a %s step", (status) => {
    const steps = makeSteps(["done", "done", "done", status], { done: 2, total: 3 });
    renderProgress(makeJob({ status: "failed", steps }));

    expect(items()[3]).toHaveTextContent("(2 of 3 claims checked)");
  });

  it("names a step or state a newer runner sends without failing", () => {
    const steps = [
      {
        name: "read_tea_leaves" as StepName,
        status: "pondering" as StepStatus,
        done: null,
        total: null,
      },
    ];
    renderProgress(makeJob({ status: "running", steps }));

    expect(items()[0]).toHaveTextContent("read tea leaves: Waiting");
  });

  it("offers a real Cancel button while the review is waiting or running", async () => {
    const user = userEvent.setup();
    const onCancel = renderProgress(makeJob({ status: "running" }));

    const button = screen.getByRole("button", { name: "Cancel review" });
    expect(button).toHaveAttribute("type", "button");
    await user.click(button);

    expect(onCancel).toHaveBeenCalledTimes(1);
  });

  it("doesn't cancel twice while the first cancel is being sent", async () => {
    const user = userEvent.setup();
    const onCancel = renderProgress(makeJob({ status: "running" }), { cancelling: true });

    const button = screen.getByRole("button", { name: "Cancelling…" });
    expect(button).toHaveAttribute("aria-disabled", "true");
    await user.click(button);

    expect(onCancel).not.toHaveBeenCalled();
  });

  it("says the review is stopping when the runner is still ending it", () => {
    renderProgress(makeJob({ status: "running", cancel_requested: true }));

    expect(screen.getByText("Stopping the review…")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Cancelling…" })).toBeInTheDocument();
  });

  it.each(["succeeded", "failed", "cancelled"] as const)(
    "offers no Cancel button once the review has %s",
    (status) => {
      renderProgress(makeJob({ status }));

      expect(screen.queryByRole("button")).not.toBeInTheDocument();
    },
  );

  it("offers no Cancel button when the page has lost track of the review", () => {
    renderProgress(makeJob({ status: "running" }), { canCancel: false });

    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("says when the review was cancelled", () => {
    renderProgress(makeJob({ status: "cancelled" }));

    expect(screen.getByText("Review cancelled.")).toBeInTheDocument();
  });

  it("says which step failed and why, as an alert", () => {
    renderProgress(
      makeJob({
        status: "failed",
        steps: makeSteps(["done", "done", "failed", "skipped"]),
        error: {
          step: "gather_evidence",
          code: "checkout_unavailable",
          message: "The repository at this commit couldn't be read. Try again in a moment.",
        },
      }),
    );

    expect(screen.getByRole("alert")).toHaveTextContent(
      "The review stopped at “Gather the evidence”. The repository at this commit couldn't be " +
        "read. Try again in a moment.",
    );
    expect(items()[2]).toHaveTextContent("Gather the evidence: Failed");
  });

  it("marks the section busy only while the review is active", () => {
    renderProgress(makeJob({ status: "running" }));

    expect(screen.getByRole("region", { name: "Review progress" })).toHaveAttribute(
      "aria-busy",
      "true",
    );
  });
});
