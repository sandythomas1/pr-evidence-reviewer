# 0006 — Deep review explores a private working copy with Claude Code's read-only tools; Codex is refused

- **Status:** Proposed (until decisions D1 and D2 in `specs/deep-review/plan.md` are answered)
- **Date:** 2026-12-01
- **Deciders:** Sandy Thomas (owner)
- **Amends:** [ADR 0001](0001-local-first-runner-and-byo-llm.md), last consequence

## Context

ADR 0001 §4 promised a deep review: a signed-in CLI agent explores the repository with read-only tools,
may only add evidence, and every citation goes through the same validator. ADR 0003 deliberately kept
no working tree: the verified checkout lives in a content store, not as files at their repository
paths. An agent's file tools need real files in a folder.

Two things had to be settled from each CLI's own help output and local files (no prompt was sent):

- **Codex CLI 0.167.0 can't read a file without its shell.** `--sandbox` only limits the shell's
  commands; there's no file-read, list or grep tool for the model; the remaining tools (exec
  orchestrator, apply_patch, MCP resource listing, user input, clock, sleep, sub-agents) read nothing.
  A shell under `--sandbox read-only` can still run `./script` or `python x.py` from the repository,
  which breaks ADR 0001 §6.
- **Claude Code 2.1.333's `--tools` is an availability allowlist,** so `Read,Grep,Glob` are the only
  built-in tools that exist. But those tools accept absolute paths and read outside the working folder
  by default: credentials, SSH keys, or a UNC path that leaks the Windows NTLM hash. `--add-dir` only
  widens access. **`--restricted`** confines the file tools to the working folder, removes code-running
  tools and WebFetch, ignores user, project and local settings, and refuses permission bypass.
  `--allowedTools` is a permission *pre-approval*, not a restriction: `--allowedTools Read` would
  pre-approve reading any path.

## Decision

1. **Deep review replaces the model call, not the evidence.** The agent gets exactly the standard
   review's wrapped evidence packet, and its reply goes through the same citation checker. One rule is
   relaxed: a code citation may point at lines the packet didn't show, and then it must quote them
   (at least 8 characters after normalising). Lines are read from the verified store, never from the
   working copy, so an edit the agent makes proves nothing. A supported or contradicted verdict still
   needs a decisive citation that checks out.
2. **The agent explores a private working copy** written from the verified store for each review and
   removed on every exit path:
   - only text files, with the exact verified bytes; no binaries, links or exec bits;
   - owner-only from birth (0600/0700, or a protected one-ACE descriptor on Windows), each file created
     exclusively, with a taken name skipped as a collision and never reused;
   - names that a platform can't hold safely (reserved device names, case or Unicode collisions,
     over-long paths) are skipped and listed;
   - on Windows, nothing a bare-name lookup could run (the default `PATHEXT`) and no shell file that can
     reach a UNC path (`.url .lnk .scf .library-ms .searchConnector-ms`, theme files, `desktop.ini`);
   - agent settings (`.claude/`, `CLAUDE.md`, `CLAUDE.local.md`, `.mcp.json`) are never written;
   - a size cap, a free-disk reserve, and one deep review at a time; leftovers from a hard kill are
     swept at startup and before each deep review.
3. **Claude Code runs with this command line, asserted token for token in tests:**

   ```text
   claude --print --output-format json --tools Read,Grep,Glob --restricted --safe-mode
          --permission-prompts none --strict-mcp-config --setting-sources "" --disable-slash-commands --no-session-persistence
          --system-prompt <deep prompt> --json-schema <schema> [--model <m>]
   ```

   No other flag is ever passed (the adapter checks against a fixed set). The working folder is the
   copy. The environment is an allowlist, so API keys, GitHub tokens and other providers' keys never
   reach the agent and it uses the person's sign-in; relative `PATH` entries are removed, and on Windows
   `NoDefaultCurrentDirectoryInExePath=1` is set. A CLI too old to know `--restricted` fails
   closed with "run `claude update`".
4. **Codex is refused for deep review** with a 422 that says why, before GitHub is called. Other
   providers without read-only exploration are refused the same way. A deep review is never quietly
   run as a standard one.
5. **Every verdict carries its mode** (`standard` or `deep`), and the report labels it.

*Rejected:* running a standard review and then a deep one and merging per claim (twice the model calls,
and a conflict policy that is a product decision); giving Codex its own read-only MCP file server
(feature-sized, and the spec forbids MCP; see D1); allowing Codex's shell inside `--sandbox read-only`
(it can run the pull request's code).

## Consequences

- ADR 0001's last consequence is corrected: the read-only restriction is `claude --tools Read,Grep,Glob
  --restricted`, and Codex is refused for deep review rather than run with `--sandbox read-only`.
  `--allowedTools` and `--add-dir` are never passed.
- Confinement rests on `--restricted` as documented by its help text. D2 asks for one opt-in live check
  before merge.
- An injected agent can under-claim (insufficient evidence) but can't over-claim past verified lines.
- A deep review writes a temporary copy of the repository's text files to the cache folder for its
  duration. Deep review takes up to 15 minutes by default and doesn't queue: a second one gets a 429.
