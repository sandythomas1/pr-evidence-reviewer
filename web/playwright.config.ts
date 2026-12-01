import { defineConfig } from "@playwright/test";

/**
 * End-to-end specs. They drive the real runner (`uv run …` from the repo root) and read its log
 * output, so there is no shared webServer: a spec that needs `prev serve` starts it itself and
 * captures its stderr. The browser only renders captions and transcripts for PR demos.
 */
export default defineConfig({
  testDir: "e2e",
  fullyParallel: false,
  forbidOnly: Boolean(process.env.CI),
  retries: 0,
  timeout: 60_000,
  reporter: "list",
  use: { browserName: "chromium", trace: "retain-on-failure" },
});
