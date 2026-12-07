import type { ReviewJob } from "./types";

/** How long to wait after one status reply before asking again. */
export const POLL_INTERVAL_MS = 1000;

/** True while the review is waiting or running, so its status can still change. */
export function isActive(job: Pick<ReviewJob, "status">): boolean {
  return job.status === "queued" || job.status === "running";
}

interface PollOptions {
  load: (jobId: string) => Promise<ReviewJob>;
  onUpdate: (job: ReviewJob) => void;
  onError: (error: unknown) => void;
  intervalMs: number;
}

/**
 * Ask for the review's status every `intervalMs` until it finishes. The next request is only
 * scheduled once the last reply has arrived, so one request at most is ever in flight. Any failure
 * stops polling: there's no retry loop. Returns a function that stops it; a reply that arrives
 * after that is ignored.
 */
export function pollReview(
  job: ReviewJob,
  { load, onUpdate, onError, intervalMs }: PollOptions,
): () => void {
  let stopped = false;
  let timer: ReturnType<typeof setTimeout> | undefined;

  async function tick() {
    timer = undefined;
    let next: ReviewJob;
    try {
      next = await load(job.id);
    } catch (error) {
      if (!stopped) onError(error);
      return;
    }
    if (stopped) return;
    onUpdate(next);
    schedule(next);
  }

  function schedule(current: ReviewJob) {
    if (stopped || !isActive(current)) return;
    timer = setTimeout(() => {
      void tick();
    }, intervalMs);
  }

  schedule(job);
  return () => {
    stopped = true;
    if (timer !== undefined) clearTimeout(timer);
  };
}
