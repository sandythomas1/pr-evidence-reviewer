import react from "@vitejs/plugin-react";
import { configDefaults, defineConfig } from "vitest/config";
import { proxiedOrigin } from "./devProxy";

const RUNNER_URL = process.env.PREV_RUNNER_URL ?? "http://127.0.0.1:8765";

export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      "/api": {
        target: RUNNER_URL,
        // The runner rejects unknown Host headers, so rewrite Host to the runner's own.
        changeOrigin: true,
        // changeOrigin leaves Origin alone, so the runner's write guard would refuse the dev
        // page's starts and cancels. Swap in the runner's origin for the dev page only; any other
        // Origin passes through and is still refused (see devProxy.ts).
        configure: (proxy) => {
          proxy.on("proxyReq", (proxyReq, req) => {
            const sent = req.headers.origin;
            const origin = proxiedOrigin(sent, req.headers.host, RUNNER_URL);
            if (origin !== undefined && origin !== sent) proxyReq.setHeader("origin", origin);
          });
        },
      },
    },
  },
  build: { outDir: "dist", emptyOutDir: true },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test/setup.ts"],
    // e2e/ holds Playwright specs; they run under `npx playwright test`, not vitest.
    exclude: [...configDefaults.exclude, "e2e/**"],
  },
});
