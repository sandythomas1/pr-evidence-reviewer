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

### What's kept on your computer

| What | Where | How long |
|---|---|---|
| Saved repository copies | `checkouts` in the cache folder | Removed after 7 days unused, or sooner, least recently used first, once they pass 2 GiB. Removal only happens while `prev` is running. |
| Evidence packets | `packets` in the data folder | Removed after 7 days. Removal only happens while `prev` is running. |
| API keys | `ai_keys.json` in the data folder | Until you remove them. |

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

## Contributing

Work happens on feature branches, which are merged into `dev` through pull requests. `dev` is promoted to
`staging` and then to `main`. See [`CLAUDE.md`](CLAUDE.md) for conventions.

## License

[MIT](LICENSE)
