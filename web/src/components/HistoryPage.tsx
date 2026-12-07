import { useEffect, useId, useRef, useState } from "react";
import {
  checkHead as checkSavedHead,
  deleteSavedReview as deleteSaved,
  errorMessage,
  fetchHistory,
  fetchSavedReview,
} from "../api";
import type {
  HeadCheck,
  HistoryItem,
  HistoryPage as HistoryPageData,
  ReviewReport,
  SavedReview,
} from "../types";
import type { ProvidersState } from "./ProviderSelect";
import { ReportView } from "./ReportView";
import { shortSha } from "./SnapshotView";
import { tallyCounts } from "./VerdictView";

const EMPTY = "No saved reviews yet. Finished reviews are saved here automatically.";
const CONFIRM_DELETE = "Delete this saved review? This can't be undone.";
const DELETED = "Saved review deleted.";
const BUSY_REASON = "A review is already running.";

type ListState =
  | { kind: "loading" }
  | { kind: "error"; message: string }
  | { kind: "loaded"; items: HistoryItem[]; nextBefore: number | null };

type OlderState = { kind: "idle" } | { kind: "loading" } | { kind: "error"; message: string };

type ReportState =
  | { kind: "loading" }
  | { kind: "error"; message: string }
  | { kind: "loaded"; report: ReviewReport };

type HeadState = "checking" | "moved" | "unmoved" | "failed";

const HEAD_TEXT: Record<HeadState, string> = {
  checking: "Checking for new commits…",
  moved: "This pull request has new commits since this review.",
  unmoved: "No new commits since this review.",
  failed: "Couldn't check GitHub for new commits. The saved review is still shown below.",
};

/** For example "Dec 7, 2026, 1:02 AM", in the reader's own locale and time zone. */
const savedDate = (iso: string) =>
  new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });

function itemCounts({ tally }: HistoryItem): string {
  if (tally.claims === 0) return "There were no claims to check";
  const noun = tally.claims === 1 ? "claim" : "claims";
  return `Of ${String(tally.claims)} ${noun}: ${tallyCounts(tally)}`;
}

const prLink = ({ pr }: HistoryItem) =>
  `https://github.com/${pr.owner}/${pr.repo}/pull/${String(pr.number)}`;

interface SavedProps {
  item: HistoryItem;
  providers: ProvidersState;
  busy: boolean;
  onBack: () => void;
  onReviewAgain: (prUrl: string) => void;
  onDeleted: (id: string) => void;
  loadSavedReview: (id: string) => Promise<SavedReview>;
  checkHead: (id: string) => Promise<HeadCheck>;
  deleteSavedReview: (id: string) => Promise<void>;
  confirm: (message: string) => boolean;
}

/** One saved review: its label, whether the pull request has moved on, and its stored report. */
function SavedReviewView({
  item,
  providers,
  busy,
  onBack,
  onReviewAgain,
  onDeleted,
  loadSavedReview,
  checkHead,
  deleteSavedReview,
  confirm,
}: SavedProps) {
  const labelId = useId();
  const reasonId = useId();
  const labelRef = useRef<HTMLHeadingElement>(null);
  const [report, setReport] = useState<ReportState>({ kind: "loading" });
  const [head, setHead] = useState<HeadState>("checking");
  const [deleting, setDeleting] = useState(false);
  const [deleteProblem, setDeleteProblem] = useState<string | null>(null);
  const { id } = item;

  useEffect(() => {
    labelRef.current?.focus();
  }, []);

  // A reply for a saved review the user has since left is ignored.
  useEffect(() => {
    let current = true;
    loadSavedReview(id).then(
      (saved) => {
        if (current) setReport({ kind: "loaded", report: saved.report });
      },
      (error: unknown) => {
        if (current) setReport({ kind: "error", message: errorMessage(error) });
      },
    );
    // The report shows whatever this answer is: a failed check never blocks it.
    checkHead(id).then(
      (check) => {
        if (current) setHead(check.moved ? "moved" : "unmoved");
      },
      () => {
        if (current) setHead("failed");
      },
    );
    return () => {
      current = false;
    };
  }, [id, loadSavedReview, checkHead]);

  async function remove() {
    if (deleting || !confirm(CONFIRM_DELETE)) return;
    setDeleting(true);
    setDeleteProblem(null);
    try {
      await deleteSavedReview(id);
    } catch (error) {
      setDeleting(false);
      setDeleteProblem(errorMessage(error));
      return;
    }
    onDeleted(id);
  }

  return (
    <section className="saved-review" aria-labelledby={labelId}>
      <button type="button" className="secondary" onClick={onBack}>
        Back to saved reviews
      </button>
      <h2 id={labelId} tabIndex={-1} ref={labelRef}>
        Saved review of {item.pr.owner}/{item.pr.repo} #{item.pr.number} from{" "}
        {savedDate(item.finished_at)}, at commit{" "}
        <code title={item.head_sha}>{shortSha(item.head_sha)}</code>
      </h2>
      <p className="head-status" role="status" aria-live="polite">
        {HEAD_TEXT[head]}
      </p>
      <div className="saved-actions">
        <button
          type="button"
          disabled={busy}
          aria-describedby={busy ? reasonId : undefined}
          onClick={() => {
            onReviewAgain(prLink(item));
          }}
        >
          Review again
        </button>
        {busy && (
          <span id={reasonId} className="hint">
            {BUSY_REASON}
          </span>
        )}
        <button
          type="button"
          className="secondary"
          disabled={deleting}
          onClick={() => {
            void remove();
          }}
        >
          Delete this saved review
        </button>
      </div>
      {deleteProblem !== null && (
        <div className="error" role="alert">
          {deleteProblem}
        </div>
      )}
      {report.kind === "loading" && <p className="hint">Opening the saved review…</p>}
      {report.kind === "error" && (
        <div className="error" role="alert">
          {report.message}
        </div>
      )}
      {report.kind === "loaded" && (
        <ReportView report={report.report} mode={item.mode} providers={providers} />
      )}
    </section>
  );
}

interface Props {
  providers: ProvidersState;
  /** True while a review is starting or running: there can only be one at a time. */
  busy: boolean;
  /** Starts a new review of the pull request, the same way the review page does. */
  onReviewAgain: (prUrl: string) => void;
  loadHistory?: (before: number | null) => Promise<HistoryPageData>;
  loadSavedReview?: (id: string) => Promise<SavedReview>;
  checkHead?: (id: string) => Promise<HeadCheck>;
  deleteSavedReview?: (id: string) => Promise<void>;
  /** Asks the user a yes-or-no question; the browser's own dialog unless a test replaces it. */
  confirm?: (message: string) => boolean;
}

const browserConfirm = (message: string) => window.confirm(message);

/** The reviews this runner has kept: a list, newest first, and one saved review at a time. */
export function HistoryPage({
  providers,
  busy,
  onReviewAgain,
  loadHistory = fetchHistory,
  loadSavedReview = fetchSavedReview,
  checkHead = checkSavedHead,
  deleteSavedReview = deleteSaved,
  confirm = browserConfirm,
}: Props) {
  const headingId = useId();
  const listHeadingRef = useRef<HTMLHeadingElement>(null);
  const [list, setList] = useState<ListState>({ kind: "loading" });
  const [older, setOlder] = useState<OlderState>({ kind: "idle" });
  const [opened, setOpened] = useState<HistoryItem | null>(null);
  const [announcement, setAnnouncement] = useState("");
  // Where focus lands when the user leaves a saved review: the review's own button after Back, the
  // list heading after a delete (the review's button is gone). Null when nothing should move it.
  const focusOnReturn = useRef<{ kind: "item"; id: string } | { kind: "heading" } | null>(null);
  const itemButtons = useRef(new Map<string, HTMLButtonElement>());
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;
    let current = true;
    loadHistory(null).then(
      (found) => {
        if (current) setList({ kind: "loaded", items: found.items, nextBefore: found.next_before });
      },
      (error: unknown) => {
        if (current) setList({ kind: "error", message: errorMessage(error) });
      },
    );
    return () => {
      current = false;
      mounted.current = false;
    };
  }, [loadHistory]);

  useEffect(() => {
    const target = focusOnReturn.current;
    if (opened !== null || target === null) return;
    focusOnReturn.current = null;
    const button = target.kind === "item" ? itemButtons.current.get(target.id) : undefined;
    (button ?? listHeadingRef.current)?.focus();
  }, [opened]);

  async function showOlder(before: number) {
    setOlder({ kind: "loading" });
    let found: HistoryPageData;
    try {
      found = await loadHistory(before);
    } catch (error) {
      if (mounted.current) setOlder({ kind: "error", message: errorMessage(error) });
      return;
    }
    if (!mounted.current) return;
    setOlder({ kind: "idle" });
    setList((current) =>
      current.kind === "loaded"
        ? {
            kind: "loaded",
            items: [...current.items, ...found.items],
            nextBefore: found.next_before,
          }
        : current,
    );
  }

  function open(item: HistoryItem) {
    setAnnouncement("");
    setOpened(item);
  }

  function back() {
    if (opened !== null) focusOnReturn.current = { kind: "item", id: opened.id };
    setOpened(null);
  }

  function deleted(id: string) {
    setList((current) =>
      current.kind === "loaded"
        ? { ...current, items: current.items.filter((item) => item.id !== id) }
        : current,
    );
    setAnnouncement(DELETED);
    focusOnReturn.current = { kind: "heading" };
    setOpened(null);
  }

  return (
    <div className="history">
      <p className="history-announcement" role="status" aria-live="polite">
        {announcement}
      </p>
      {opened !== null ? (
        <SavedReviewView
          key={opened.id}
          item={opened}
          providers={providers}
          busy={busy}
          onBack={back}
          onReviewAgain={onReviewAgain}
          onDeleted={deleted}
          loadSavedReview={loadSavedReview}
          checkHead={checkHead}
          deleteSavedReview={deleteSavedReview}
          confirm={confirm}
        />
      ) : (
        <section aria-labelledby={headingId}>
          <h2 id={headingId} tabIndex={-1} ref={listHeadingRef}>
            Saved reviews
          </h2>
          {list.kind === "loading" && <p className="hint">Loading saved reviews…</p>}
          {list.kind === "error" && (
            <div className="error" role="alert">
              {list.message}
            </div>
          )}
          {list.kind === "loaded" && list.items.length === 0 && <p>{EMPTY}</p>}
          {list.kind === "loaded" && list.items.length > 0 && (
            <ul className="history-list" aria-labelledby={headingId}>
              {list.items.map((item) => (
                <li key={item.id}>
                  <button
                    type="button"
                    className="history-item"
                    ref={(button) => {
                      if (button) itemButtons.current.set(item.id, button);
                      else itemButtons.current.delete(item.id);
                    }}
                    onClick={() => {
                      open(item);
                    }}
                  >
                    <span className="history-item-title">
                      {item.pr.owner}/{item.pr.repo} #{item.pr.number}: {item.title}
                    </span>
                    , {savedDate(item.finished_at)}, at commit{" "}
                    <code>{shortSha(item.head_sha)}</code>. {itemCounts(item)}
                  </button>
                </li>
              ))}
            </ul>
          )}
          {older.kind === "error" && (
            <div className="error" role="alert">
              {older.message}
            </div>
          )}
          {list.kind === "loaded" && list.nextBefore !== null && (
            <button
              type="button"
              className="secondary"
              disabled={older.kind === "loading"}
              onClick={() => {
                if (list.nextBefore !== null) void showOlder(list.nextBefore);
              }}
            >
              Show older reviews
            </button>
          )}
        </section>
      )}
    </div>
  );
}
