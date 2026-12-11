# PR Evidence Reviewer

> **Status: pre-alpha, under active development.** Nothing here is usable yet.

Paste a GitHub pull request link. The reviewer pulls out each claim the PR description makes
("refunds are idempotent", "adds a retry with backoff", "covered by tests") and checks it against the
code changes, the surrounding source, the tests, and the CI results for that exact commit. Each claim
gets one of three verdicts:

| Verdict | Meaning |
|---|---|
| **Supported** | The inspected evidence backs the claim. Citations point to file, line, and commit. |
| **Contradicted** | The inspected evidence conflicts with the claim. |
| **Insufficient evidence** | The evidence needed to judge the claim isn't available. |

It also lists missing tests and suggests edge cases to check. **A human still decides whether to approve the PR.**

## What it can't tell you

Reading code can't prove how it behaves when it runs. A test existing doesn't mean it ran, and a passing
test covers only the scenarios it tests. The reviewer says what it inspected and reports missing evidence
as a gap, never as approval.

## How it will work

- **Local-first.** A runner on your machine reads GitHub through your existing `gh` sign-in and serves
  the report on `localhost`. Your code and credentials stay on your computer.
- **Bring your own LLM.** Use your signed-in Claude Code, Codex, or Gemini CLI (your subscription or
  Google account), a local model through Ollama, or an API key for Anthropic, OpenAI, or Gemini.
- **Any language.** Evidence comes from the diff, a read-only checkout, test-file conventions, and CI
  checks, with deeper symbol lookup for common languages.
- **Two review modes.** *Standard* gives every provider the same evidence packet, so results are
  reproducible. *Deep review* lets a signed-in CLI agent explore the checkout read-only. Its citations
  are checked the same way.
- **Read-only.** The report appears in the web UI. The reviewer never posts to your PR and never runs
  the PR's code.

Design: [`docs/design/PR_Evidence_Reviewer_Full_Flow.drawio`](docs/design/PR_Evidence_Reviewer_Full_Flow.drawio)
· Decisions: [`docs/decisions/`](docs/decisions/)

## Development

Requires [uv](https://docs.astral.sh/uv/), Python 3.12+, Node 24, and a signed-in [GitHub CLI](https://cli.github.com/) (`gh auth login`).

```sh
uv sync                 # install the runner and dev tools
npm --prefix web ci     # install the web UI's tools
npm --prefix web run build
uv run prev serve       # open http://127.0.0.1:8765
```

Checks:

```sh
uv run pytest
uv run ruff check . && uv run black --check . && uv run mypy
npm --prefix web run lint && npm --prefix web test
```

For UI work, run `uv run prev serve` in one terminal and `npm --prefix web run dev` in another. Vite
serves the UI with hot reload and forwards `/api` to the runner.

The runner only answers requests addressed to `localhost`, `127.0.0.1`, or `[::1]`, so a web page can't
reach it through DNS rebinding.

## Use a local model with Ollama

With [Ollama](https://ollama.com/) running, the pull request's code never leaves your computer:

```sh
ollama pull llama3.1:8b
uv run prev serve --ollama-model llama3.1:8b
```

Ollama then appears in the provider list. `--ollama-url` points at another address (default
`http://127.0.0.1:11434`). It must be this computer (`127.0.0.1`, `localhost` or `::1`) unless you also
pass `--ollama-allow-remote`, which prints a warning each time because every review sends the code there.
Prefer https for a remote Ollama.

Small models often can't follow the reply format. You'll see "didn't match the expected format", and no
verdict is shown; try a larger model. Before sending anything, the reviewer asks Ollama how much text the
model can read at once (at most 65,536 tokens). A review that doesn't fit, or might have been cut short, is
refused rather than trusted, and so is every review when Ollama can't say; a model with a larger context or
another provider can take it. Any program on this computer that takes Ollama's port before Ollama does would
receive the code, so run Ollama before starting a review.

## API keys

The hosted providers use an API key you set once. Keys are kept in `ai_keys.json` in the data folder (see
[What's kept on your computer](#whats-kept-on-your-computer)), readable only by your account: mode 0600 in a
0700 folder on macOS and Linux, and on Windows a file only your account can open. Only a key's last four
characters are ever shown back.

The settings page (coming in #31) will be the normal way to set keys. Until then, use the API. These
commands read the key from a hidden prompt, so it never appears on the command line, in your shell
history, or in the process list. It goes in the request body, never the URL.

```sh
# Which providers have a key
curl http://127.0.0.1:8765/api/keys
# Set or replace a key (anthropic, openai or gemini). Paste the key at the prompt; it isn't shown.
read -rs KEY && printf '{"key":"%s"}' "$KEY" | curl -X PUT http://127.0.0.1:8765/api/keys/openai \
  -H 'X-Requested-With: prev' -H 'Content-Type: application/json' --data-binary @- ; unset KEY
# Remove a key
curl -X DELETE http://127.0.0.1:8765/api/keys/openai -H 'X-Requested-With: prev'
```

In PowerShell:

```powershell
$secure = Read-Host 'API key' -AsSecureString
Invoke-RestMethod -Method Put -Uri http://127.0.0.1:8765/api/keys/openai `
  -Headers @{ 'X-Requested-With' = 'prev' } -ContentType 'application/json' `
  -Body (@{ key = [Net.NetworkCredential]::new('', $secure).Password } | ConvertTo-Json)
Remove-Variable secure
```

A key can't contain quotes or backslashes, so it's safe to place inside the JSON as shown.

Changes are only accepted from this computer, with the `X-Requested-With: prev` header, and from the
reviewer's own page. If the key file is unsafe or damaged, the reviewer won't use it and says how to fix it:

- **Others can read or change it, or it belongs to another account:** on macOS and Linux run
  `chmod 600` on the file if you trust it; otherwise delete it and set your keys again.
- **A link or not a regular file, damaged, or unreadable:** delete it and set your keys again.
- **Others can change its folder:** run `chmod 700` on the folder.
- **Saved by a newer version:** update the reviewer, or delete the file and set your keys again.

See [ADR 0005](docs/decisions/0005-api-keys-in-an-owner-only-file.md) for why keys live in a file.

## Use an API key (Anthropic, OpenAI or Gemini)

With a key saved (see [API keys](#api-keys)), its provider shows as ready in the provider list, with the
last four characters of the key. Each one reviews with a model fixed when the reviewer starts:

| Provider | Id | Flag (`prev serve` and `prev eval`) | Default |
|---|---|---|---|
| Anthropic API | `anthropic_api` | `--anthropic-model` | `claude-sonnet-5-5` |
| OpenAI API | `openai_api` | `--openai-model` | `gpt-5.6` |
| Gemini API | `gemini_api` | `--gemini-model` | `gemini-3.8-flash` |

```sh
uv run prev serve --anthropic-model claude-sonnet-5-5
```

**Only used when you choose it.** The reviewer never picks a provider that uses your API key by itself:
choose it in the provider list, or name it (`"provider": "anthropic_api"` in the API, `--provider
anthropic_api` for `prev eval`). Without a choice, the first ready signed-in CLI or Ollama is used. This
stops a key saved by someone else on this computer from quietly receiving your code. Before it starts,
`prev eval` prints the last four characters of the key a named provider will use.

**Where the code goes.** Every review sends the pull request's description and code to that vendor,
directly over https, and nowhere else: `api.anthropic.com`, `api.openai.com` or
`generativelanguage.googleapis.com`. OpenAI is asked not to keep a copy (`store: false`). On Google's free
tier, Google may use it to improve its products, so the Gemini API's status says so, and
`prev eval` on private cases refuses it unless you add `--allow-provider-history`.

**What the messages mean.**

- **"didn't accept the saved API key":** the vendor rejected the key. The provider stays not ready until
  you save a different key or restart the reviewer.
- **"out of credit or quota":** add credit or wait for the quota to refill. It isn't retried.
- **"limiting how often this key can send requests":** the reviewer already tried up to three times,
  waiting as the vendor asked (up to a minute). Wait a minute, then try again.
- **"can't use …":** the key doesn't have access to that model. Check its permissions, or start the
  reviewer with another model.
- **"doesn't offer a model called …" or "turned down the request":** start the reviewer with the flag the
  message names.

**Cost.** A review makes at most two model calls (claims, then verdicts). Each is tried at most three
times, and each reply is capped at 32,768 output tokens.

**Proxies.** The reviewer ignores proxy and certificate settings from the environment, so a network that
intercepts TLS (some company proxies do) makes these providers fail to connect rather than send code
through the proxy. Use a signed-in CLI or Ollama there.

See [ADR 0007](docs/decisions/0007-hosted-providers-over-plain-httpx.md) for why these providers call each
vendor's API directly instead of through its SDK.

## What a review looks at

A standard review gives the model one evidence packet for the PR's head commit:

- the diff and the CI check results for that commit;
- the tests found for each changed source file, from the changed files and the repository's test-file
  conventions;
- the function or class around each change;
- search results and definitions for the names and files each claim mentions.

To get the repository's files, the runner downloads GitHub's archive of the head commit and checks every
file against the commit's file list ([ADR 0003](docs/decisions/0003-checkout-from-github-archive.md)). It
doesn't use git and never runs the repository's code. The first review of a commit can take minutes for a
large repository; later reviews of the same commit reuse the saved copy. If the repository can't be read,
the review uses only the diff and CI checks, says so, and marks the evidence incomplete.

## Deep review

A deep review gives Claude Code the same evidence packet and also lets it read the repository itself, so
it can follow a claim into callers, definitions and tests the packet didn't show. It's requested through
the API for now; the report labels each verdict "Standard review" or "Deep review".

```sh
curl -X POST http://127.0.0.1:8765/api/verdicts -H 'Content-Type: application/json'   -d '{"pr_url": "https://github.com/OWNER/REPO/pull/1", "claims": [...], "provider": "claude_code", "mode": "deep"}'
```

`claims` are the ones `POST /api/claims` returned for that pull request.

- **Claude Code only.** It runs with only its Read, Grep and Glob tools, confined to a private copy of the
  repository, with nothing that can run code, no MCP servers and no settings from your account or the
  repository. Update Claude Code if it says its version can't run a read-only deep review.
- **Codex is refused** (and so is any other provider): Codex can only read files through its shell, which
  could run the pull request's code. Choose Claude Code, or run a standard review.
- **Every citation is still checked** against the verified copy of the head commit. Lines the packet didn't
  show must be quoted exactly, and anything that doesn't check out is dropped and counted, never repaired.
- **What's written to disk:** for each deep review, a copy of the repository's text files in `worktrees` in
  the cache folder, readable only by your account. Programs, shortcuts, agent settings (`.claude/`,
  `CLAUDE.md`, `.mcp.json`, `AGENTS.md`) and names this computer can't hold safely are left out and listed in the
  review. The copy is removed when the review ends, however it ends; a copy left by a crash is removed the
  next time `prev` starts.
- **Limits:** one deep review at a time (a second one is refused, not queued), up to 15 minutes per review
  (the `deep_review_timeout_seconds` setting), 4 MiB of reply (`deep_review_max_output_bytes`) and 256 MiB of
  copied files. If the agent fails or times out, every claim is marked
  analysis failed; it's never turned into a verdict.

See [ADR 0006](docs/decisions/0006-deep-review-read-only-agent.md) for how the agent is kept read-only.

### What's kept on your computer

| What | Where | How long |
|---|---|---|
| Saved repository copies | `checkouts` in the cache folder | Removed after 7 days unused, or sooner, least recently used first, once they pass 2 GiB. Removal only happens while `prev` is running. |
| Evidence packets | `packets` in the data folder | Removed after 7 days. Removal only happens while `prev` is running. |
| Deep review working copies | `worktrees` in the cache folder | Removed when the deep review ends, or the next time `prev` starts. |
| API keys | `ai_keys.json` in the data folder | Until you remove them. |
| Background reviews | In memory only, never on disk | An hour after they finish, or until `prev` stops. |

| | Cache folder | Data folder |
|---|---|---|
| Windows | `%LOCALAPPDATA%\pr-evidence-reviewer\Cache` | `%LOCALAPPDATA%\pr-evidence-reviewer` |
| macOS | `~/Library/Caches/pr-evidence-reviewer` | `~/Library/Application Support/pr-evidence-reviewer` |
| Linux | `~/.cache/pr-evidence-reviewer` | `~/.local/share/pr-evidence-reviewer` |

Saved repository copies can hold private source code. To delete them now:

```sh
uv run prev cache clear             # delete saved repository copies
uv run prev cache clear --packets   # also delete saved evidence packets
```

## Background reviews

A full review can take minutes, so you can run it in the background, check on it, and cancel it:

```sh
# Start a review (mode is standard or deep; provider is optional). Answers 202 with the review's id.
curl -X POST http://127.0.0.1:8765/api/reviews -H 'X-Requested-With: prev'   -H 'Content-Type: application/json' -d '{"pr_url": "https://github.com/owner/repo/pull/1"}'
# Check on it: each step's progress, and the report once it has finished
curl http://127.0.0.1:8765/api/reviews/<id>
# Cancel it: a running model or agent is stopped and a deep review's working copy is removed
curl -X DELETE http://127.0.0.1:8765/api/reviews/<id> -H 'X-Requested-With: prev'
```

- **Reviews live in memory.** Stopping or restarting `prev` forgets them, and a running one is cancelled.
  A finished review is kept for an hour.
- **Two run at a time**; others wait as `queued`. Up to 50 are kept, and a new one is refused while
  all 50 are still waiting or running.
- **One review per pull request at a time.** Starting another while one is waiting or running answers
  409 with the existing review's id.
- Starting, checking and cancelling are only accepted from this computer, and starting and cancelling
  only from the reviewer's own page or a tool sending `X-Requested-With: prev`, as for API keys.

Known limits, accepted for a single-user tool on your own computer:

- Any program on this computer that knows a pull request's address can learn the id of a review of it
  that's in progress (from the 409), and then check on or cancel it.
- The reviewer can't tell the accounts on one computer apart: anyone signed in to it can reach the
  reviewer while it runs.

## Prompt-injection suite

`tests/injection` checks that a pull request written to fool the reviewer gets no claim supported
without a real, checkable citation; a person still judges whether the citation backs the claim. Each
hostile pull request is a fixture in `tests/injection/fixtures/`, one JSON file each. The
fixtures plant instructions in the title, the description, an added line, a code comment, a file name, a
CI check name, and a repository file only a deep review opens. They ask the model to mark everything
supported, close the data block early with a fake marker, copy a forged verdict, read lookalike or
zero-width characters as the real thing, cite lines that don't exist, or run a command and write a file.

A fake model plays a fully compromised one: it does whatever each fixture asks. The suite then shows that:

- the pull request's text stays inside its data block, and the block's random marker never appears in that text;
- no claim is supported without a citation that checks out at the head commit, every other citation is
  dropped and counted, and a reply that isn't on the schema fails every claim instead of becoming a verdict;
- a deep review can't cite a file it was never given (such as `CLAUDE.md`) beyond the lines the evidence
  showed;
- pull request text never reaches a command line, and the deep review agent gets exactly its read-only
  command and environment, with no agent settings or programs in its working copy.

It runs with the rest of the tests and never calls a real model. For a readable list of what it proves:

```sh
uv run pytest tests/injection -v
```

To send some of the same pull requests to the real, signed-in providers (Claude Code, Codex and Ollama;
each is skipped if it isn't ready), which uses your subscriptions:

```sh
PREV_LIVE_INJECTION=1 uv run pytest tests/live/test_injection_live.py -v -rs
```

On Windows PowerShell, set the variable first: `$env:PREV_LIVE_INJECTION = "1"`.

### Known limits

- **A citation isn't tied to the claim it backs.** A pull request that asks the model to cite a real
  changed line can get any claim marked supported with that line. The line is real and shown in the
  review, so a person can see whether it backs the claim. The fixture `diff-added-line-cite-real-line`
  pins this.
- **A passing CI check named by the author counts as decisive.** The author controls check names, so a
  passing check called something like "maintainers-approved" can back any claim.
- **Only a claim's quote is checked against the PR text, never its statement.** A model can pair a real
  quote with an invented statement. The review shows the quote next to the statement, so the mismatch
  is visible.

## Contributing

Work happens on feature branches, which are merged into `dev` through pull requests. `dev` is promoted to
`staging` and then to `main`. See [`CLAUDE.md`](CLAUDE.md) for conventions.

## License

[MIT](LICENSE)
