import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ApiError } from "../api";
import {
  HEAD_SHA,
  JOB_ID,
  OTHER_HEAD_SHA,
  OTHER_JOB_ID,
  makeHistoryItem,
  makeProviders,
  makeSavedReview,
} from "../test/fixtures";
import type { HeadCheck, HistoryItem, HistoryPage as HistoryPageData, SavedReview } from "../types";
import { HistoryPage } from "./HistoryPage";
import type { ProvidersState } from "./ProviderSelect";

const LINK = "https://github.com/octo-org/widgets/pull/42";
const FINISHED = "2026-12-07T01:02:00Z";
const when = (iso: string) =>
  new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
const ITEM_NAME = `octo-org/widgets #42: Add retry to the upload client, ${when(FINISHED)}, at commit aaaaaaa. Of 2 claims: 1 supported, 1 insufficient evidence`;
const LABEL = `Saved review of octo-org/widgets #42 from ${when(FINISHED)}, at commit aaaaaaa`;
const HEAD_FAILED = "Couldn't check GitHub for new commits. The saved review is still shown below.";
const CONFIRM = "Delete this saved review? This can't be undone.";
const NOT_FOUND = "That saved review wasn't found. It may have been deleted.";

const OLDER = makeHistoryItem({
  id: OTHER_JOB_ID,
  pr: { owner: "acme", repo: "shop", number: 7 },
  title: "Make refunds idempotent",
  head_sha: OTHER_HEAD_SHA,
  finished_at: "2026-12-06T09:30:00Z",
  tally: { claims: 3, supported: 1, contradicted: 1, insufficient_evidence: 1, analysis_failed: 0 },
});

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

const page = (items: HistoryItem[], nextBefore: number | null = null): HistoryPageData => ({
  items,
  next_before: nextBefore,
});
const unmoved: HeadCheck = { stored_head: HEAD_SHA, current_head: HEAD_SHA, moved: false };

interface Overrides {
  busy?: boolean;
  loadHistory?: (before: number | null) => Promise<HistoryPageData>;
  loadSavedReview?: (id: string) => Promise<SavedReview>;
  checkHead?: (id: string) => Promise<HeadCheck>;
  deleteSavedReview?: (id: string) => Promise<void>;
  confirm?: (message: string) => boolean;
}

function renderPage(overrides: Overrides = {}) {
  const providers: ProvidersState = { kind: "loaded", providers: makeProviders() };
  const props = {
    providers,
    busy: false,
    onReviewAgain: vi.fn(),
    loadHistory: vi.fn(() => Promise.resolve(page([makeHistoryItem(), OLDER]))),
    loadSavedReview: vi.fn((id: string) =>
      Promise.resolve(makeSavedReview(makeHistoryItem({ id }))),
    ),
    checkHead: vi.fn(() => Promise.resolve(unmoved)),
    deleteSavedReview: vi.fn(() => Promise.resolve()),
    confirm: vi.fn(() => true),
    ...overrides,
  };
  render(<HistoryPage {...props} />);
  return props;
}

const listHeading = () => screen.getByRole("heading", { level: 2, name: "Saved reviews" });
const itemButtons = () =>
  within(screen.getByRole("list", { name: "Saved reviews" }))
    .getAllByRole("button")
    .map((button) => button.textContent);

async function openFirst() {
  fireEvent.click(await screen.findByRole("button", { name: ITEM_NAME }));
  return screen.findByRole("region", { name: "Review summary" });
}

describe("HistoryPage: the list", () => {
  it("lists saved reviews newest first, each a button naming the PR, title, date, commit and counts", async () => {
    const props = renderPage();

    expect(await screen.findByRole("button", { name: ITEM_NAME })).toBeInTheDocument();
    expect(listHeading()).toBeInTheDocument();
    expect(itemButtons()).toEqual([
      ITEM_NAME,
      `acme/shop #7: Make refunds idempotent, ${when("2026-12-06T09:30:00Z")}, at commit ccccccc. Of 3 claims: 1 supported, 1 contradicted, 1 insufficient evidence`,
    ]);
    expect(props.loadHistory).toHaveBeenCalledWith(null);
    const commit = within(screen.getByRole("button", { name: ITEM_NAME })).getByText("aaaaaaa");
    expect(commit.tagName).toBe("CODE");
  });

  it("counts one claim in the singular, and says when there were none", async () => {
    renderPage({
      loadHistory: () =>
        Promise.resolve(
          page([
            makeHistoryItem({
              tally: {
                claims: 1,
                supported: 0,
                contradicted: 1,
                insufficient_evidence: 0,
                analysis_failed: 0,
              },
            }),
            makeHistoryItem({
              id: OTHER_JOB_ID,
              tally: {
                claims: 0,
                supported: 0,
                contradicted: 0,
                insufficient_evidence: 0,
                analysis_failed: 0,
              },
            }),
          ]),
        ),
    });

    await screen.findByRole("list", { name: "Saved reviews" });
    const [one, none] = itemButtons();
    expect(one).toMatch(/, at commit aaaaaaa\. Of 1 claim: 1 contradicted$/);
    expect(none).toMatch(/, at commit aaaaaaa\. There were no claims to check$/);
  });

  it("shows older reviews on request, and stops offering when there are none left", async () => {
    const loadHistory = vi.fn((before: number | null) =>
      Promise.resolve(before === null ? page([makeHistoryItem()], 5) : page([OLDER])),
    );
    renderPage({ loadHistory });

    fireEvent.click(await screen.findByRole("button", { name: "Show older reviews" }));

    await screen.findByRole("button", { name: /^acme\/shop #7/ });
    expect(loadHistory).toHaveBeenLastCalledWith(5);
    expect(itemButtons()).toHaveLength(2);
    expect(screen.queryByRole("button", { name: "Show older reviews" })).not.toBeInTheDocument();
  });

  it("keeps the list when older reviews can't be loaded, and says why", async () => {
    const loadHistory = vi.fn((before: number | null) =>
      before === null
        ? Promise.resolve(page([makeHistoryItem()], 5))
        : Promise.reject(new ApiError("Couldn't reach the local runner.", "runner_unreachable")),
    );
    renderPage({ loadHistory });

    fireEvent.click(await screen.findByRole("button", { name: "Show older reviews" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Couldn't reach the local runner.");
    expect(itemButtons()).toEqual([ITEM_NAME]);
    expect(screen.getByRole("button", { name: "Show older reviews" })).toBeEnabled();
  });

  it("explains that finished reviews are saved here when there are none yet", async () => {
    renderPage({ loadHistory: () => Promise.resolve(page([])) });

    expect(
      await screen.findByText(
        "No saved reviews yet. Finished reviews are saved here automatically.",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "Saved reviews" })).not.toBeInTheDocument();
  });

  it("shows the runner's message when saved reviews aren't available", async () => {
    const message =
      "Saved reviews can't be shown because a newer version of the reviewer saved them. Update the reviewer to see them. You can still run new reviews, but they won't be saved until you update.";
    renderPage({
      loadHistory: () => Promise.reject(new ApiError(message, "history_unavailable")),
    });

    expect(await screen.findByRole("alert")).toHaveTextContent(message);
    expect(listHeading()).toBeInTheDocument();
  });

  it("never shows raw exception text", async () => {
    renderPage({ loadHistory: () => Promise.reject(new Error("sqlite3 internals")) });

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Something went wrong. Try again.");
    expect(alert).not.toHaveTextContent("sqlite3");
  });

  it("can be used with the keyboard alone", async () => {
    const user = userEvent.setup();
    renderPage();
    await screen.findByRole("button", { name: ITEM_NAME });

    await user.tab();
    expect(screen.getByRole("button", { name: ITEM_NAME })).toHaveFocus();
    await user.keyboard("{Enter}");

    expect(await screen.findByRole("heading", { name: LABEL })).toHaveFocus();
  });
});

describe("HistoryPage: a saved review", () => {
  it("opens the stored report under its saved-review label, and moves focus to the label", async () => {
    const props = renderPage();

    const summary = await openFirst();

    expect(props.loadSavedReview).toHaveBeenCalledWith(JOB_ID);
    const label = screen.getByRole("heading", { level: 2, name: LABEL });
    expect(label).toHaveFocus();
    expect(within(label).getByText("aaaaaaa")).toHaveAttribute("title", HEAD_SHA);
    expect(summary).toHaveTextContent("Of 2 claims: 1 supported, 1 insufficient evidence.");
    expect(summary).toHaveTextContent("ModelClaude Code, using claude-opus-5-5");
    expect(screen.getByRole("region", { name: "Claims (2)" })).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "Saved reviews" })).not.toBeInTheDocument();
  });

  it("says it's checking for new commits, then that there are none", async () => {
    const check = deferred<HeadCheck>();
    const props = renderPage({ checkHead: () => check.promise });

    await openFirst();
    expect(screen.getByText("Checking for new commits…")).toHaveAttribute("role", "status");

    check.resolve(unmoved);
    expect(await screen.findByText("No new commits since this review.")).toHaveAttribute(
      "role",
      "status",
    );
    expect(props.onReviewAgain).not.toHaveBeenCalled();
  });

  it("says when the pull request has new commits since the review", async () => {
    const props = renderPage({
      checkHead: (id) => {
        expect(id).toBe(JOB_ID);
        return Promise.resolve({ ...unmoved, current_head: OTHER_HEAD_SHA, moved: true });
      },
    });

    await openFirst();

    expect(
      await screen.findByText("This pull request has new commits since this review."),
    ).toHaveAttribute("role", "status");
    expect(props.loadSavedReview).toHaveBeenCalledTimes(1);
  });

  it("still shows the report when the check for new commits fails", async () => {
    renderPage({
      checkHead: () => Promise.reject(new ApiError("GitHub couldn't be reached.", "github")),
    });

    const summary = await openFirst();

    expect(await screen.findByText(HEAD_FAILED)).toHaveAttribute("role", "status");
    expect(summary).toBeVisible();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("says so when the saved review can't be opened", async () => {
    renderPage({
      loadSavedReview: () => Promise.reject(new ApiError(NOT_FOUND, "saved_review_not_found")),
    });

    fireEvent.click(await screen.findByRole("button", { name: ITEM_NAME }));

    expect(await screen.findByRole("alert")).toHaveTextContent(NOT_FOUND);
    expect(screen.queryByRole("region", { name: "Review summary" })).not.toBeInTheDocument();
  });

  it("goes back to the list without loading it again, focusing the review just left", async () => {
    const props = renderPage();
    fireEvent.click(await screen.findByRole("button", { name: /^acme\/shop #7/ }));
    await screen.findByRole("region", { name: "Review summary" });

    fireEvent.click(screen.getByRole("button", { name: "Back to saved reviews" }));

    expect(screen.getByRole("button", { name: /^acme\/shop #7/ })).toHaveFocus();
    expect(itemButtons()).toHaveLength(2);
    expect(props.loadHistory).toHaveBeenCalledTimes(1);
  });

  it("ignores a reply for a saved review the user has already left", async () => {
    const first = deferred<SavedReview>();
    const loadSavedReview = vi.fn((id: string) =>
      id === JOB_ID ? first.promise : Promise.resolve(makeSavedReview(OLDER)),
    );
    renderPage({ loadSavedReview });

    fireEvent.click(await screen.findByRole("button", { name: ITEM_NAME }));
    fireEvent.click(screen.getByRole("button", { name: "Back to saved reviews" }));
    fireEvent.click(screen.getByRole("button", { name: /^acme\/shop #7/ }));
    await screen.findByRole("region", { name: "Review summary" });
    first.resolve(makeSavedReview());

    await waitFor(() => {
      expect(
        screen.getByRole("heading", {
          name: /^Saved review of acme\/shop #7 from .*, at commit ccccccc$/,
        }),
      ).toBeInTheDocument();
    });
    expect(screen.queryByRole("heading", { name: LABEL })).not.toBeInTheDocument();
  });
});

describe("HistoryPage: review again", () => {
  it("starts a new review of the same pull request", async () => {
    const props = renderPage();
    await openFirst();

    fireEvent.click(screen.getByRole("button", { name: "Review again" }));

    expect(props.onReviewAgain).toHaveBeenCalledWith(LINK);
  });

  it("waits while another review is running, and says why", async () => {
    const props = renderPage({ busy: true });
    await openFirst();

    const button = screen.getByRole("button", { name: "Review again" });
    expect(button).toBeDisabled();
    expect(button).toHaveAccessibleDescription("A review is already running.");
    expect(screen.getByText("A review is already running.")).toBeVisible();
    fireEvent.click(button);
    expect(props.onReviewAgain).not.toHaveBeenCalled();
  });
});

describe("HistoryPage: deleting", () => {
  it("asks first, deletes, returns to the list without it, and says so", async () => {
    const props = renderPage();
    await openFirst();

    fireEvent.click(screen.getByRole("button", { name: "Delete this saved review" }));

    expect(props.confirm).toHaveBeenCalledWith(CONFIRM);
    expect(props.deleteSavedReview).toHaveBeenCalledWith(JOB_ID);
    expect(await screen.findByText("Saved review deleted.")).toHaveAttribute("role", "status");
    expect(listHeading()).toHaveFocus();
    expect(itemButtons()).toEqual([expect.stringMatching(/^acme\/shop #7/) as string]);
  });

  it("shows the empty state when the last saved review is deleted", async () => {
    renderPage({ loadHistory: () => Promise.resolve(page([makeHistoryItem()])) });
    await openFirst();

    fireEvent.click(screen.getByRole("button", { name: "Delete this saved review" }));

    expect(
      await screen.findByText(
        "No saved reviews yet. Finished reviews are saved here automatically.",
      ),
    ).toBeInTheDocument();
  });

  it("does nothing when the user says no", async () => {
    const props = renderPage({ confirm: vi.fn(() => false) });
    await openFirst();

    fireEvent.click(screen.getByRole("button", { name: "Delete this saved review" }));

    expect(props.deleteSavedReview).not.toHaveBeenCalled();
    expect(screen.getByRole("heading", { name: LABEL })).toBeInTheDocument();
  });

  it("stays on the saved review and says why when the delete fails", async () => {
    renderPage({
      deleteSavedReview: () => Promise.reject(new ApiError(NOT_FOUND, "saved_review_not_found")),
    });
    await openFirst();

    fireEvent.click(screen.getByRole("button", { name: "Delete this saved review" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(NOT_FOUND);
    expect(screen.getByRole("heading", { name: LABEL })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Delete this saved review" })).toBeEnabled();
  });

  it("can't be sent twice while the first delete is on its way", async () => {
    const pending = deferred<undefined>();
    const deleteSavedReview = vi.fn(() => pending.promise);
    renderPage({ deleteSavedReview });
    await openFirst();
    const button = screen.getByRole("button", { name: "Delete this saved review" });

    fireEvent.click(button);
    fireEvent.click(button);

    expect(button).toBeDisabled();
    expect(deleteSavedReview).toHaveBeenCalledTimes(1);
    pending.resolve(undefined);
    await screen.findByText("Saved review deleted.");
  });
});
