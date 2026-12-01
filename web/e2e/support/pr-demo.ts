/**
 * PR demo helpers (agent-os pr-demo skill). Copy to e2e/support/pr-demo.ts.
 *
 * Every helper is a no-op unless PR_DEMO=1, so the same spec runs as a normal e2e test in the suite and
 * as a captioned recording when the demo config runs it. Overlay text is set with textContent, never
 * innerHTML, so recorded data can't inject markup.
 */
import type { Page } from "@playwright/test";

export const DEMO = process.env.PR_DEMO === "1";

const CAPTION_ID = "__pr_demo_caption__";

/** The caption each page is showing, so it can be redrawn after a navigation replaces the document. */
const currentCaption = new WeakMap<Page, string>();

/** Shows a caption bar (e.g. "AC2 · Saving keeps your draft") and holds it long enough to read. */
export async function caption(page: Page, text: string, holdMs = 1500): Promise<void> {
  if (!DEMO) return;
  if (!currentCaption.has(page)) {
    page.on("load", () => {
      const current = currentCaption.get(page);
      if (current !== undefined) drawCaption(page, current).catch(() => undefined); // page may be closing
    });
  }
  currentCaption.set(page, text);
  await drawCaption(page, text);
  await page.waitForTimeout(holdMs);
}

async function drawCaption(page: Page, text: string): Promise<void> {
  await page.evaluate(
    ({ id, text }) => {
      let bar = document.getElementById(id);
      if (!bar) {
        bar = document.createElement("div");
        bar.id = id;
        bar.setAttribute("aria-hidden", "true");
        Object.assign(bar.style, {
          position: "fixed",
          left: "0",
          right: "0",
          bottom: "0",
          zIndex: "2147483647",
          padding: "12px 20px",
          font: "600 20px/1.3 system-ui, sans-serif",
          color: "#fff",
          background: "rgba(17, 24, 39, 0.88)",
          pointerEvents: "none",
        });
        document.documentElement.appendChild(bar);
      }
      bar.textContent = text;
    },
    { id: CAPTION_ID, text },
  );
}

/** Pause so a state change is visible in the recording. */
export async function beat(page: Page, ms = 800): Promise<void> {
  if (DEMO) await page.waitForTimeout(ms);
}

const SECRET_PATTERNS: Array<[RegExp, string]> = [
  [/(authorization|cookie|set-cookie|x-api-key)(["']?\s*[:=]\s*["']?)[^"'\n]+/gi, "$1$2[redacted]"],
  [/\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]+/gi, "$1 [redacted]"],
  [
    /("?(?:password|passwd|secret|token|api[_-]?key|private[_-]?key)"?\s*[:=]\s*)"[^"]*"/gi,
    '$1"[redacted]"',
  ],
  [/\b(?:sk|pk|rk|ghp|gho|ghs|xox[abp])[-_][A-Za-z0-9_-]{8,}\b/g, "[redacted]"],
  [/\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b/g, "[redacted-jwt]"],
];

/** Masks credentials before anything reaches a recording that lives on GitHub. */
export function redact(text: string): string {
  return SECRET_PATTERNS.reduce(
    (out, [pattern, replacement]) => out.replace(pattern, replacement),
    text,
  );
}

export interface TranscriptEntry {
  /** e.g. "POST /api/drafts" or "$ resimax export --since 7d" */
  label: string;
  /** Real request/response or CLI output captured by the test; redacted before display. */
  body: string;
  /** Optional caption for the step, e.g. "AC1 · Creates a draft". */
  note?: string;
}

/**
 * Non-UI PRs: renders real API or CLI exchanges as an animated transcript page so the change still
 * gets a GIF. Feed it output the test actually produced (request fixture, child_process), never
 * hand-written samples.
 */
export async function showTranscript(
  page: Page,
  title: string,
  entries: TranscriptEntry[],
  stepMs = 1400,
): Promise<void> {
  if (!DEMO) return;
  await page.setContent(
    '<!doctype html><meta charset="utf-8"><body style="margin:0;background:#0d1117;color:#e6edf3;' +
      'font:15px/1.45 ui-monospace,Consolas,monospace"><h1 id="t" style="font:600 22px system-ui;' +
      'margin:0;padding:20px 24px;border-bottom:1px solid #30363d"></h1><main id="m" style="padding:8px 24px"></main></body>',
  );
  await page.evaluate((t) => {
    const heading = document.getElementById("t");
    if (heading) heading.textContent = t;
  }, title);
  for (const entry of entries) {
    await page.evaluate(
      ({ label, body, note }) => {
        const section = document.createElement("section");
        section.style.margin = "16px 0";
        if (note) {
          const n = document.createElement("div");
          n.style.cssText = "color:#7ee787;font:600 15px system-ui;margin-bottom:6px";
          n.textContent = note;
          section.appendChild(n);
        }
        const l = document.createElement("div");
        l.style.cssText = "color:#79c0ff;font-weight:600";
        l.textContent = label;
        const pre = document.createElement("pre");
        pre.style.cssText =
          "margin:6px 0 0;padding:12px;background:#161b22;border-radius:6px;white-space:pre-wrap;max-height:360px;overflow:hidden";
        pre.textContent = body;
        section.append(l, pre);
        document.getElementById("m")?.appendChild(section);
        section.scrollIntoView({ block: "end" });
      },
      { label: redact(entry.label), body: redact(entry.body), note: entry.note },
    );
    await page.waitForTimeout(stepMs);
  }
}
