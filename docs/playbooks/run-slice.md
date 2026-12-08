# Playbook: running a slice

Canonical for every host. `.claude/skills/run-slice/SKILL.md`,
`.cursor/commands/run-slice.md` and `.agents/skills/run-slice/SKILL.md`
are thin pointers - edit shared procedure here. Worked examples and the adversarial
matrix are in `docs/process-evidence.md`, read at audit time, not every turn.

A slice (`.claude/PLAN.md`) ships as one or more PRs, each through this pipeline. A
PR that owes E2E (section 6) and has not been demonstrated is not finished, however good the
diff looks. Each phase starts from its brief, `uv run python scripts/brief.py <phase> CC-N`. Run
the steps it prescribes (gates, E2E when owed) without asking; ask only the owner's decisions.

## The pipeline

```
0  trust        the host's workspace trust setup (Cursor CLI: `agent --trust`, `agent status`)
1  pre-flight   run every technical claim before writing code (table below)
2  implement    a fresh agent, on a branch `<type>/cc-N-<slug>` (a conventional
                type and the ticket key, which CI reads). Ends at one commit.
3  Gate 1       tests for the adversarial matrix; every new test mutation-checked
4  Gate 2       cold bug review of the diff, then review-pr.md
5  fix          each fix is new code: tests + mutation check. Re-run Gate 2 once
                if the fixes were non-trivial, then stop.
6  E2E pre-PR   when owed (section 6): run the real thing, scoreboard in the PR, transcript on disk
7  PR           body states what each gate found, including "nothing"; a draft until
                every row is PASS. Title: `type(scope): what (CC-N)`, as merged PRs are
8  merge        the repo owner merges
9  E2E post     when owed: re-run step 6 against merged `main`
```

## 1. Pre-flight: check the claims

Both gates read the diff; neither checks the notes it was built from. Run every
claim against the thing it names, before code depends on it. Every criterion names the command that proves it; `scripts/closure.py check` rejects a row without one (an amended row is exempt).

| Claim | Settled by |
| --- | --- |
| a field, function, class or module name | `grep` - it exists, spelled that way |
| a library's behaviour | running it; the output goes in the PR or the notes |
| a git or PR citation | running the command, pinned to a commit range |
| a file path | it exists |
| a table ID, universe or geography | `scripts/verify_golden.py` against real metadata |
| the work is not already a ticket | Jira search `parent = <epic>` and the topic; map findings to existing tickets |

A claim that fails is corrected in the PR notes, with the command that settled it,
before implementation starts. Fixing it silently in code leaves the notes wrong for
the next reader. Owner approval is an `[[approval]]` row (date, owner, criteria_sha256), added
once the owner approves, plus a Jira comment starting `Approved:` from the owner's account after
the last description edit. Without both the implement brief exits non-zero; any brief stops if
another account last edited the description. A blocked agent posts one Jira comment, exits non-zero.

## AC/TC clearance — required for every story
Before implementation assign stable IDs/expected outcomes to every in-scope AC and TC. The PR/Jira matrix records ID, command/test, expected/observed result, PASS/FAIL/NOT RUN/UNKNOWN, evidence, tested head, relevant hashes/repeats, mutation result for new tests and reviewer verification.
Every item must be verified PASS before merge readiness; missing/failed/unrun items block. Gate 2 verifies substance. Only a dated explicit owner amendment removes scope (reason/destination recorded), never silent N/A/PASS. Existing applicable evidence may be reused with rationale; rerun affected checks after changes. Owner-only merge remains.
Refresh the matrix with the post-merge E2E on merged main, when owed (section 6), before Done. No sealed/E2E transcript reads; use authorized aggregates. `scripts/closure.py check evidence/closure/<KEY>.toml` enforces the matrix (`jira_transition.py` runs it on every move to Done; `make check` checks form). `scripts/metric_compare.py` judges pooled P runs against pooled same-window B and the anchor L under `evals/metric_protocol.toml`; never rerun until green. Reviewers still verify substance.

## 2. The coordinator, and implement

The session the owner starts only coordinates: briefs out, verdicts back, owner decisions,
and in the background a run too long for a subagent (an idle one dies after 600s). Each
phase, implementation included, runs in a fresh agent through the host's delegation tool
(else a fresh session) with normal approvals and sandbox. Never use headless implementation
or permission bypasses such as `agent --force` / `--yolo`; a host changes adapters, not rules.

## 3. Gate 1 - tests and the mutation check

Tests covering the adversarial matrix in `docs/process-evidence.md`. **For every
new test: revert the behaviour it covers, run only that test, confirm it fails,
restore.** A test that passes against the broken implementation is not a check.
Revert one behaviour at a time; name the mutation for what it reverts. Commit before
mutating: a restore by `git checkout` drops uncommitted work. Transcript to
`evidence/cc-N/gate1.txt` with `GOOD` / `BAD` above the real failure counts.

## 4. Gate 2 - cold-context review

Read the code with no knowledge of intent. Not a duplicate of Gate 1: a test from
the same mental model as the implementation cannot falsify that model. Two passes:

- **generic bugs**: the `gate2-cold` agent (Claude Code); in Codex and other hosts a
  fresh cold session (Codex: gpt-6.2-astra, reasoning high, fast mode) — code only, no
  implementation intent. Do not read the slice plan, implementation notes or the caller's
  explanation until this pass has recorded its findings. Shared project rules still apply.
- **project invariants**: `docs/playbooks/review-pr.md`. Run the machines first; a
  non-zero exit ends the review.

Gate 1 and Gate 2's invariants pass also read the catalog for the touched paths (CLAUDE.md).
Transcript to `evidence/cc-N/gate2.txt`; findings into the PR body, "nothing" too.

## 5. Fixes are new code

Tests plus a mutation check for every fix, for every finding. Gate 2 read the pre-fix
diff, so re-run it once on the fix commit when the fixes were non-trivial - a new
function, a changed error path, new prose making a factual claim, changed CI. A rename or
a one-line correction does not. Stop after one re-run; still fix what it finds.
`closure.py` fails past 4 Gate 2 transcripts (the names `closure.is_gate2_name` counts, less
those git added before the cap landed) unless an owner `[[amendment]]` sets `gate2_cap`.
A new requirement or reversal during a ticket becomes a new ticket. A red final run gets
one fix cycle, then goes to the owner as a "blocked" comment (after the merge: section 6).

## 6. E2E, before the PR and after the merge

`make eval` and `make demo` (`--repeat 3` is in the recipe) in an isolated worktree provisioned by
`uv run python scripts/e2e_setup.py provision` (main checkout's `.e2e-reference/`, L's hash), HEAD
recorded at start and end. Real system, real keys. From slice 6, also one sealed-set run at story
close, reporting the regression-minus-sealed gap (DESIGN §8.6); aggregates only. A story whose
changes touch none of `closure.E2E_PATHS` owes no sealed-set run at story close. Redirect stdout to
`evidence/cc-N/e2e-pre.txt`, the brief's path, the first command with `>` and each later one with
`>>` (no tee); a re-run adds `-r2`, the next `-r3`, and so on. Link it in the PR. `make e2e`
(`scripts/e2e_capture.py`) is a separate capture into `evidence/slice-<N>/` that skips `run_grid.py`
and `verify_golden_places.py`, so it is not this transcript.
Never Read the transcript. Quote gated keys plus `demo.misses` from `evidence/latest.json` — never
`demo.trials`. A failing criterion keeps the PR open with that scoreboard; a red result is a correct
report. After the merge, re-run against merged `main` into `evidence/cc-N/e2e-post.txt` the same way
(the closure check's output stays out of it: closure pins it) and comment the numbers on the ticket
and epic. Pin a committed transcript with `git show HEAD:<path> | sha256sum`, the form closure
hashes. E2E is owed by a change touching a path in `closure.E2E_PATHS`. A change touching none of
them owes neither the pre-PR E2E (`make eval` and `make demo`) nor the post-merge E2E.

**A red post-merge row** (`metric_compare.py compare <run> --record`, judged against L):
1. A row under the owner's `[[exception]]` or one-run `[waiver]` in `budgets.toml` does not count;
   either lands on `main` as the owner's own commit before the evidence PR.
2. Any other red row gets one confirmation run, judged the same way.
3. Red twice goes to the owner as a "blocked" comment; L does not move while a row is red.

The close comment of a story that owed E2E carries the **close card**, all at the same `--repeat`:
long_tail `demo.answered_rate`, grid visible / held-out, retriever@10 / selector@1,
`demo.p95_latency_seconds` with the slowest trial, api LOC before / after, and the `re.*` call-site
delta. `check_budgets.py` prints the p95, slowest trial and LOC, and
`check_invariants.py --base origin/main` the regex delta. A story that owed none carries, instead,
the result of `make check` and `scripts/closure.py check`.

## The handoff rule

Every phase **persists its output before the next begins** - to git, the PR body,
`evidence/`, **Jira** (project `CC`), or `docs/process-evidence.md`. A phase that has
not persisted has not finished. A fresh context in any host **reconstructs state from
the brief's two status commands, never from conversation history**. Where status
lives, and what `.claude/PLAN.md` may hold: the rule at its top.

## Session rules for long reviews and multi-write sessions

1. **Phase gate.** Open with the yardstick for the slice in hand. Through slice 8 the
   product is a sound, flexible, robust URL with nothing from model memory (the model may
   read fetched figures, never emit recalled values); the analytical agent is phase 2,
   direction only. Re-read `CLAUDE.md` and this playbook whole first.
2. **The ticket is the plan.** List every outward write (Jira, repo) in a ticket comment
   or the question batch before it happens; batch them, one "yes" per batch.
3. **Never write from a fragment.** A truncated or quoted-looking message is read-only
   input; Jira and repo writes wait for a full sentence.
4. **Tag decisions** `owner` (the owner said it) or `default` (revertible). A default is
   never recorded in Jira as an owner decision.
5. **One question batch per phase**, each question with a default. Otherwise proceed.
6. **After a drift complaint**, nothing outward until the ticket comment is reconciled.

## Delegating the phases

| | Claude Code | Cursor | Codex / other hosts |
| --- | --- | --- | --- |
| every phase (pre-flight, implement, gates) | fresh `general-purpose` subagent, **not** `fork`; Gate 2's bug pass: the `gate2-cold` agent | fresh Task subagent or New Chat | fresh subagent without caller history; Codex `fork_context: false` when supported, otherwise a fresh session |
| isolated checkout | subagent `isolation: worktree` | worktree when needed | explicit worktree when needed; do not assume subagents isolate files |
| owner prompts | none seen by a delegated agent (CC-146, `ac7-hosts.txt`) | unverified: `agent -p` stopped at Workspace Trust Required | Codex: not recorded; the owner started and steered each session |
| compaction | off (`autoCompactEnabled: false`); none seen in a delegated run | unverified | Codex: one session says none; otherwise not recorded |
| memory setting | off (`autoMemoryEnabled: false`); a session started from an older checkout still loads memory | unverified: no setting found from the CLI | Codex: off (`codex features list`: memories = false) |
| Jira connector (the scripts sign in as the agent account: `jira_fetch.py whoami`) | Atlassian Rovo and the `atlassian` plugin sign in as the agent account (owner, 2026-11-29); `.claude/settings.json` denies their and GitKraken's Jira write tools | Atlassian plugin disabled in Cursor settings (disconnected, 2026-11-29); `whoami` prints the agent account | Codex: GitKraken's Jira not signed in; `whoami` prints the agent account (owner, 2026-11-29) |
| browser tools (decisions: owner, 2026-12-06; this row and its test: default) | claude-in-chrome, in the owner's Chrome: not denied, never opens `atlassian.net` or `atlassian.com` (default, unenforced); Playwright MCP: not denied, its own profile never signed in to Atlassian (the owner cleared its profiles, 2026-12-06); `.claude/settings.json` names neither in a rule and sets no `defaultMode`; so the session's permission mode decides each use: `auto` on this machine (`~/.claude/settings.json` `defaultMode`, observed 2026-12-06), where the auto-mode classifier decides with no owner prompt; the desktop app's browser pane and computer use: unverified | Playwright MCP from `.cursor/mcp.json`: not denied, its own profile never signed in to Atlassian (the owner cleared its profiles, 2026-12-06); approval mode `unrestricted` on this machine (`~/.cursor/cli-config.json` `approvalMode`, observed 2026-12-06), so no owner prompt; Cursor's own browser: unverified | Codex: `chrome@openai-bundled`, `browser@openai-bundled`, `computer-use@openai-bundled` and `unified-computer-use@openai-bundled`: not denied, never open `atlassian.net` or `atlassian.com` (default, unenforced); approval prompts: not recorded |

`scripts/brief.py` prints the same brief for every host and launches no agent. The cold
review is required in every host; never replace it with self-review.

Pass only the repo path, phase, slice, exact review base/head and evidence path, never
caller history or intent; record branch, HEAD and scoped uncommitted changes in the evidence.
Preserve unrelated changes; run mutations one at a time, in an isolated worktree if needed,
and never two gate phases on shared files or one evidence output. Keep earlier evidence and
link both runs. The subagent writes `evidence/cc-N/<phase>.txt`; a long run the
coordinator starts writes its own E2E transcript, read only through aggregates. The caller
edits neither afterward; `closure.py` hashes each in the form git commits it (`.gitattributes`).

Without `make`, run and capture every command of the `eval` and `demo` recipes in order,
`run_demo.py --repeat 3` and `run_grid.py --repeat 3` included (section 6). A missing runtime,
database, credential, network permission or fresh-context capability is a reported blocker, never a
skipped check. Live E2E needs keys and credit.

### Commands a delegated agent needs

`.claude/settings.json` allows these, for Bash and PowerShell; Jira is written through the
scripts. Anything else, `git add` and `git commit` included, the session's permission mode decides:
`auto` on this machine (the browser tools row); whether a git write asks the owner is not recorded.

Allowed: `uv sync --frozen`, `uv run pytest *`, `uv run ruff *`, `uv run mypy *`,
`uv run python scripts/brief.py *`, `uv run python scripts/jira_fetch.py *`,
`uv run python scripts/closure.py *`, `uv run python scripts/check_budgets.py *`,
`uv run python scripts/check_invariants.py *`, `uv run python scripts/generate_client.py --check`,
`uv run python scripts/verify_golden.py *`, `uv run python scripts/eval_retrieval.py *`,
`uv run python scripts/score_synthetic.py`, `uv run python scripts/verify_golden_places.py *`,
`uv run python scripts/run_demo.py --repeat 3`, `uv run python scripts/run_grid.py --repeat 3`,
`uv run python scripts/metric_compare.py compare *`, `uv run python scripts/e2e_setup.py check *`,
`npm --prefix web ci`, `npm --prefix web test`, `npm --prefix web run typecheck`,
`npm --prefix web run build`, `git status *`, `git diff origin/main...HEAD`,
`git diff --stat origin/main...HEAD`, `git log --oneline origin/main..HEAD`, `git show --stat HEAD`,
`git rev-parse *`, `git ls-files *`, `git merge-base *`.

Covered: no entry pushes, stages, commits, discards or writes a file through git, or has git
read a path outside the repository. Not covered: a `*` entry takes any argument its program
accepts (`uv run ruff *` may rewrite files); how the host matches a compound, redirected or
abbreviated command is the host's and is not tested here.
