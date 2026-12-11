/**
 * Ollama adapter with a structured-output capability check (#20), one test per acceptance criterion.
 *
 * No real Ollama: `e2e/fixtures/fake_ollama.py` is a stdlib stand-in on a free loopback port. AC1 and
 * AC2 run the real `OllamaProvider` and `ClaimExtractor` against it through
 * `e2e/fixtures/ollama_demo.py`; AC3 starts `prev serve` pointed at it and calls the runner's API; AC4
 * runs the adapter's pytest file. Assertions run on that real output, and under PR_DEMO=1 the same
 * output is shown as a transcript.
 */
import { execFile, spawn, type ChildProcess } from "node:child_process";
import { createServer } from "node:net";
import path from "node:path";
import { promisify } from "node:util";
import { expect, test, type APIRequestContext } from "@playwright/test";
import { caption, showTranscript } from "./support/pr-demo";

const run = promisify(execFile);
const REPO_ROOT = path.resolve(import.meta.dirname, "..", "..");
const DRIVER = "web/e2e/fixtures/ollama_demo.py";
const FAKE = "web/e2e/fixtures/fake_ollama.py";
const REMOTE_URL = "http://192.168.1.20:11434";
// Demo pacing (only used under PR_DEMO=1): four criteria in about 30 s.
const CAPTION_MS = 1000;
const STEP_MS = 1300;

interface ProviderStatus {
  id: string;
  name: string;
  available: boolean;
  detail: string;
}

interface ModelsResponse {
  reachable: boolean;
  detail: string;
  model: string | null;
  models: Array<{ name: string; size_bytes: number | null; modified_at: string | null }>;
}

async function drive(step: string): Promise<Record<string, unknown>> {
  const { stdout } = await run("uv", ["run", "python", DRIVER, step], {
    cwd: REPO_ROOT,
    timeout: 30_000,
  });
  return JSON.parse(stdout) as Record<string, unknown>;
}

function command(step: string): string {
  return `$ uv run python ${DRIVER} ${step}`;
}

function checks(results: string[]): string {
  return results.map((result) => `✓ ${result}`).join("\n");
}

function pretty(value: unknown): string {
  return JSON.stringify(value, null, 1);
}

test.describe("ollama-adapter", () => {
  let adapterSuite = "";
  let machine: Record<string, unknown> = {};

  // Runs before any page opens, so the recording doesn't show a blank screen while pytest works.
  test.beforeAll(async () => {
    adapterSuite = await pytestSummary();
    machine = await drive("no-ollama");
  });

  test("AC1 · talks to Ollama's HTTP API with the JSON Schema as format, loopback unless opted in", async ({
    page,
  }) => {
    await caption(
      page,
      "AC1 · One POST /api/chat with the JSON Schema as format; loopback only by default",
      CAPTION_MS,
    );
    const facts = await drive("ac1");
    const request = facts.request as Record<string, unknown>;
    const good = facts.good as Record<string, unknown>;
    const quotes = [
      "Adds retry with backoff to uploads",
      "Strips <|im_start|> and [INST] markers from imported chat logs",
    ];

    expect(request).toMatchObject({
      path: "/api/chat",
      accept_encoding: "identity",
      model: "demo-good",
      roles: ["system", "user"],
      stream: false,
      truncate: false,
      shift: false,
      format_is_the_schema: true,
      options: { temperature: 0, num_ctx: 8192 },
    });
    // One /api/show per provider (the window is cached per model), before its one /api/chat.
    expect(facts.show_requests).toBe(2);
    expect(facts.tokens_in_user_message).toEqual([]);
    expect(facts.broken_tokens_in_user_message).toBe(8);
    expect(facts.user_message_without_breaks_is_the_original).toBe(true);
    expect(good).toEqual({ claims: quotes, dropped: 0, provider: "ollama", model: "demo-good" });
    expect((facts.chunked as Record<string, unknown>).claims).toEqual(quotes);
    expect(facts.requests).toBe(2);

    const refused = await runFails("uv", [
      "run",
      "prev",
      "serve",
      "--port",
      String(await freePort()),
      "--ollama-url",
      REMOTE_URL,
    ]);
    expect(refused.code).toBe(2);
    expect(refused.stderr).toContain("Can't start:");
    expect(refused.stderr).toContain("--ollama-allow-remote");
    expect(refused.stderr).not.toContain("192.168.1.20");
    expect(refused.stderr).not.toContain("running at");

    await showTranscript(
      page,
      "Ollama adapter · AC1",
      [
        {
          note: "real OllamaProvider + ClaimExtractor → fake Ollama on 127.0.0.1; the PR text quotes Llama 3 / ChatML / Mistral / Gemma tokens",
          label: `${command("ac1")}  (request as the fake received it)`,
          body: JSON.stringify({ ...request, format_keys: undefined }),
        },
        {
          label: "claims kept (quotes checked against the PR text)",
          body:
            pretty(good) +
            "\n" +
            checks([
              `template tokens left in the user message: ${String((facts.tokens_in_user_message as string[]).length)} (8 broken with U+200B)`,
              "the quote with <|im_start|> and [INST] still matches the PR text exactly",
              "same claims from a plain chunked body (demo-chunked)",
            ]),
        },
        {
          note: "another machine is refused at startup unless --ollama-allow-remote",
          label: `$ prev serve --ollama-url ${REMOTE_URL}   → exit ${String(refused.code)}`,
          body: refused.stderr.trim(),
        },
      ],
      STEP_MS,
    );
  });

  test("AC2 · a model that can't return valid structured output fails clearly, with no claims", async ({
    page,
  }) => {
    await caption(
      page,
      "AC2 · A model that ignores the schema fails clearly; nothing unvalidated comes back",
      CAPTION_MS,
    );
    const facts = await drive("ac2");

    expect(facts).toMatchObject({
      error: "ProviderInvalidOutputError",
      cause: "None",
      context: "None",
      claims: null,
      requests: 1,
      log_leaks: { pr_text: false, reply: false, url: false },
    });
    expect(String(facts.message)).toContain("may not support structured output");
    expect(String(facts.message)).toContain("--ollama-model");
    expect(String(facts.message)).not.toContain("looks good");
    // A model whose own context (8192 tokens, from /api/show) can't hold the review is refused
    // before any PR text is sent, instead of Ollama silently cutting the evidence.
    const smallWindow = facts.small_window as Record<string, unknown>;
    expect(smallWindow).toMatchObject({
      error: "ProviderFailedError",
      message: "This review is too large for a local model's context. Try another provider.",
      show_requests: 1,
      chat_requests: 0,
    });

    await showTranscript(
      page,
      "Ollama adapter · AC2",
      [
        {
          note: "demo-small answers in prose instead of JSON: 'Sure! This PR adds retry … looks good to me.'",
          label: command("ac2"),
          body: pretty({
            error: facts.error,
            message: facts.message,
            claims: facts.claims,
          }),
        },
        {
          label: "checks on the real output",
          body: checks([
            "ProviderInvalidOutputError with a fixed message; no claims, no verdict",
            "the reply text never reaches the error (no __cause__, no __context__)",
            "logs (prev serve's setup): no PR text, no reply, no Ollama URL",
          ]),
        },
        {
          note: "demo-8k: /api/show reports an 8192-token context and the description is 16 KB",
          label: "context too small → refused before /api/chat (TOO_LONG)",
          body: JSON.stringify(smallWindow),
        },
      ],
      STEP_MS,
    );
  });

  test.describe("against `prev serve` and a fake Ollama", () => {
    let fake: ChildProcess | undefined;
    let server: ChildProcess | undefined;
    let fakePort = 0;
    let baseURL = "";
    let serverLog = "";

    test.beforeAll(async ({ playwright }) => {
      fake = spawn("uv", ["run", "python", FAKE], {
        cwd: REPO_ROOT,
        stdio: ["ignore", "pipe", "ignore"],
      });
      fakePort = await new Promise<number>((resolve, reject) => {
        fake?.stdout?.once("data", (chunk: Buffer) => {
          resolve((JSON.parse(chunk.toString("utf8")) as { port: number }).port);
        });
        fake?.once("exit", () => {
          reject(new Error("the fake Ollama exited"));
        });
      });
      const port = await freePort();
      baseURL = `http://127.0.0.1:${String(port)}`;
      server = spawn(
        "uv",
        [
          "run",
          "prev",
          "serve",
          "--port",
          String(port),
          "--ollama-url",
          `http://127.0.0.1:${String(fakePort)}`,
          "--ollama-model",
          "demo-good",
        ],
        {
          cwd: REPO_ROOT,
          env: { ...process.env, PYTHONUNBUFFERED: "1" },
          stdio: ["ignore", "ignore", "pipe"],
        },
      );
      server.stderr?.setEncoding("utf8");
      server.stderr?.on("data", (chunk: string) => {
        serverLog += chunk;
      });
      const probe = await playwright.request.newContext({ baseURL });
      await expect
        .poll(async () => (await probe.get("/api/health").catch(() => null))?.status(), {
          timeout: 30_000,
        })
        .toBe(200);
      await probe.dispose();
    });

    test.afterAll(async () => {
      await stopProcess(server);
      await stopProcess(fake);
    });

    test("AC3 · lists the installed models, and Ollama being down is a 200 empty state", async ({
      page,
      playwright,
    }) => {
      await caption(
        page,
        "AC3 · The runner lists Ollama's installed models; Ollama down → empty state, not a 500",
        CAPTION_MS,
      );
      const api: APIRequestContext = await playwright.request.newContext({ baseURL });
      const providers = await api.get("/api/providers");
      const models = await api.get("/api/providers/ollama/models");
      await stopProcess(fake);
      const down = await api.get("/api/providers/ollama/models");

      const statuses = (await providers.json()) as ProviderStatus[];
      const ollama = statuses.find((status) => status.id === "ollama");
      const listed = (await models.json()) as ModelsResponse;
      const empty = (await down.json()) as ModelsResponse;
      await api.dispose();

      expect(providers.status()).toBe(200);
      expect(statuses.map((status) => status.id)).toEqual([
        "claude_code",
        "codex",
        "gemini",
        "anthropic_api",
        "openai_api",
        "gemini_api",
        "ollama",
      ]);
      expect(ollama).toMatchObject({ name: "Ollama", available: true });
      expect(ollama?.detail).toContain("demo-good");
      expect(ollama?.detail).toContain("doesn't leave this computer");
      expect(models.status()).toBe(200);
      expect(listed).toMatchObject({
        reachable: true,
        detail: "3 models installed.",
        model: "demo-good",
      });
      expect(listed.models.map((model) => model.name)).toEqual([
        "demo-chunked:latest",
        "demo-good:latest",
        "demo-small:latest",
      ]);
      expect(listed.models[1]).toMatchObject({
        size_bytes: 4_920_753_328,
        modified_at: "2026-11-30T09:15:42.123456Z",
      });
      expect(down.status()).toBe(200);
      expect(empty).toMatchObject({ reachable: false, model: "demo-good", models: [] });
      // Linux/macOS refuse a closed loopback port at once ("isn't running"); Windows takes ~2 s to
      // refuse, so the 1 s status probe reports a timeout instead. Both are the 200 empty state.
      expect(empty.detail).toMatch(/isn't running|didn't answer in time/);
      expect(serverLog).not.toContain(`127.0.0.1:${String(fakePort)}`);

      await showTranscript(
        page,
        "Ollama adapter · AC3 (prev serve --ollama-model demo-good)",
        [
          {
            note: "the configured model 'demo-good' matches the installed 'demo-good:latest'",
            label: `GET /api/providers → ${String(providers.status())}`,
            body: pretty(ollama),
          },
          {
            label: `GET /api/providers/ollama/models → ${String(models.status())}`,
            body: [
              `reachable: ${String(listed.reachable)} · ${listed.detail} · model: ${String(listed.model)}`,
              ...listed.models.map((entry) => JSON.stringify(entry)),
            ].join("\n"),
          },
          {
            note: "the fake Ollama is stopped",
            label: `GET /api/providers/ollama/models → ${String(down.status())}`,
            body: pretty(empty),
          },
        ],
        STEP_MS,
      );
    });
  });

  test.describe("with no Ollama on this machine", () => {
    test("AC4 · the adapter's tests stub all HTTP and pass with no Ollama installed", async ({
      page,
    }) => {
      await caption(page, "AC4 · Every HTTP call is stubbed; no test needs Ollama", CAPTION_MS);

      expect(machine).toEqual({ ollama_on_path: false, port_11434_listening: false });
      expect(adapterSuite).toMatch(/^\d+ passed/);
      expect(adapterSuite).not.toMatch(/\d+ (failed|errors?)\b/);

      await showTranscript(
        page,
        "Ollama adapter · AC4",
        [
          {
            note: "this machine has no Ollama",
            label: command("no-ollama"),
            body: pretty(machine),
          },
          {
            note: "httpx.MockTransport for every request",
            label: `$ uv run ${PYTEST_ARGS.join(" ")}`,
            body: adapterSuite,
          },
        ],
        STEP_MS,
      );
    });
  });
});

const PYTEST_ARGS = [
  "pytest",
  "tests/llm/test_ollama.py",
  "-q",
  "--color=no",
  "-p",
  "no:cacheprovider",
];

/** The last line of the adapter's pytest run, e.g. "180 passed in 2.1s". */
async function pytestSummary(): Promise<string> {
  const stdout = await run("uv", ["run", ...PYTEST_ARGS], {
    cwd: REPO_ROOT,
    timeout: 120_000,
  }).then(
    (result) => result.stdout,
    // A failing run rejects; keep its output so the assertion shows what failed.
    (error: unknown) => (error as { stdout?: string }).stdout ?? String(error),
  );
  return stdout.trim().split(/\r?\n/).at(-1) ?? "";
}

/** Runs a command that is expected to fail, and returns its exit code and stderr. */
async function runFails(file: string, args: string[]): Promise<{ code: number; stderr: string }> {
  try {
    await run(file, args, { cwd: REPO_ROOT, timeout: 30_000 });
  } catch (error: unknown) {
    const failed = error as { code?: number; stderr?: string };
    return { code: failed.code ?? -1, stderr: failed.stderr ?? "" };
  }
  return { code: 0, stderr: "" };
}

async function freePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const probe = createServer();
    probe.once("error", reject);
    probe.listen(0, "127.0.0.1", () => {
      const address = probe.address();
      probe.close(() => {
        if (address && typeof address === "object") resolve(address.port);
        else reject(new Error("no port assigned"));
      });
    });
  });
}

async function stopProcess(child: ChildProcess | undefined): Promise<void> {
  if (!child?.pid || child.exitCode !== null) return;
  if (process.platform === "win32") {
    // uv starts Python as a child process; /T stops the whole tree.
    await run("taskkill", ["/PID", String(child.pid), "/T", "/F"]).catch(() => undefined);
  } else {
    child.kill("SIGTERM");
  }
  await new Promise<void>((resolve) => {
    if (child.exitCode !== null) resolve();
    else
      child.once("exit", () => {
        resolve();
      });
  });
}
