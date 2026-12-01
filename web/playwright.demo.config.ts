/**
 * PR demo recording config (agent-os pr-demo skill). Copy to the repo root next to playwright.config.ts.
 *
 * Reuses the project's own config (webServer, baseURL, auth setup projects), and only switches on
 * video, a fixed 1280x720 viewport, a little slowMo so actions are readable, and one worker so videos
 * come out in spec order. Run with:
 *   PR_DEMO=1 npx playwright test e2e/<slug>.spec.ts --config playwright.demo.config.ts
 */
import { defineConfig } from "@playwright/test";
import base from "./playwright.config";

const size = { width: 1280, height: 720 };

export default defineConfig({
  ...base,
  outputDir: "test-results/pr-demo",
  workers: 1,
  fullyParallel: false,
  retries: 0,
  reporter: [["list"], ["json", { outputFile: "test-results/pr-demo/report.json" }]],
  use: {
    ...base.use,
    viewport: size,
    video: { mode: "on", size },
    screenshot: "off",
    trace: "off",
    launchOptions: { ...base.use?.launchOptions, slowMo: 150 },
  },
});
