# census-concierge

Shared project rules for every coding-agent host, including Claude Code,
Cursor and Codex. The filename and `.claude/PLAN.md` path are retained for
compatibility. `AGENTS.md` is the host-neutral entry point; the playbooks in
`docs/playbooks/` are canonical. Host-specific skills and commands are adapters.

Helps people who work with Census data find tables **outside their specialty**
and pull them into a working dataset, conversationally.

Users are GIS professionals and non-profit researchers. They are expert in a
handful of tables and lost in the other thousand. The product is *discovery*.

## Definition of done

Done means a user got an answer: `make demo` (real questions, real API, pass rate and p95 latency).
E2E is owed by a change touching a path in `closure.E2E_PATHS`. A change touching none of them owes
neither the pre-PR E2E (`make eval` and `make demo`) nor the post-merge E2E. Those paths: `api/src`,
`evals/`, `web/`, the Makefile, the dependency pins, `data/`, the run-harness scripts; for any other
change done is a green `make check` and `scripts/closure.py check`. When owed, quote the scoreboard
in the PR; never Read the transcript. A pytest pass, new test file or closed ticket is not done.

**This pipeline is nondeterministic.** One run tells you nothing — compare rates
at the same `--repeat`. The latest run is `evidence/latest.json`; a ticket's
numbers are on the ticket.

## Budgets are enforced

`budgets.toml` caps lines, files, graph nodes, tools, models, dependencies and
latency. `make check` fails the build when one is exceeded.

**Never raise a budget.** If a change does not fit, say so and ask. Raising a
limit is a human commit with a written reason. This is the only mechanism
protecting the project from the failure it exists to avoid: a predecessor
reached 38,000 lines and 116 files without answering "population of New York
City" in under 75 seconds.

## The URL is the product

Every answer renders the full Census API URL — variables, geography, vintage —
including when the fetch fails or the agent is unsure. A user handed a URL that
returns the wrong table fixes it in ten seconds. A user handed prose cannot. The one
exception is a question too incomplete to search (next section).

Also non-negotiable in every answer that returns data:

- **Margins of error.** Fetch `M` alongside every `E`. ACS estimates without
  MOE are professionally useless to a researcher, and small-geography MOEs
  routinely swamp the differences people want to compare.
- **GEOID.** They join to TIGER shapefiles. Names do not.
- **Universe.** "Households" vs "families" vs "population" vs "housing units"
  is the most common silent wrong answer in Census work.
- **Alternatives.** Show related tables, not just the pick. That is the whole
  concierge value, and it teaches the ecosystem one answer at a time. Candidates exist
  because retrieval can be wrong: on the long tail the right table is often in the top 10
  but not ranked first. A complete question gets the best pick plus the candidate
  alternatives, so the user can switch tables from the plan strip; that is also why the URL
  matters, since a wrong table gets fixed in seconds. An incomplete question gets none (next
  section).

## Geography is level-complete

A question must carry what Census requires for the geography **level** it asks about, at the minimum
for that kind of question: every tract or block group in a state needs the state; one county or
place by its number needs the state; one tract by number needs state and county; one block group by
number needs state, county and tract. A code such as a tract number identifies nothing without its
parents. A place name several states share with no state the user wrote (Springfield, Cook County; a
state the model adds is not the user's), or a question whose level is unclear, carries less too; a
unique place (Chicago, Washington DC) does not. A question that carries less cannot be answered: say
immediately that it is incomplete and cannot be searched, name what is missing and ask for it, and
return **no URL**, no candidates and no fetch; a refusal returns no rows, so the four fields above
do not apply to it. A question asking which table holds something is not a search by geography:
answer it. The model reports the level, what the question names and what it asks for; code compares
that with `_NEEDS` in `finish.py`. Never detect it by scanning the question's words.

## Do not

- Ask a blocking clarification question. Users who do not know the ecosystem
  **cannot answer one.** A complete question gets its pick plus candidates as results with
  an editable plan strip (Alternatives, above); an incomplete one is the geography section's
  case. Clarification machinery ate a third of the predecessor's codebase.
- Add a graph node for branching. Nodes are durable checkpoints only.
- Create a module named `*_manager`, `*_orchestrator`, `*_factory`, `*_policy`,
  `*_strategy`, or `*_service`.
- Add a validator that validates another validator's output. The predecessor
  shipped eight validation modules; nobody decided that.
- Introduce an abstraction before a second caller exists. Inline it.
- Name a test after a ticket. `test_census_43_turn1_table_selection.py` tests a
  fix nobody can later interpret or delete.
- Assert on prompt wording or LLM prose. Those tests break on edits and survive
  regressions.
- Let the LLM emit chart code or SVG. It emits a `ChartSpec`; the frontend renders.
- Compare overlapping ACS 5-year vintages (2015-2019 vs 2018-2022). Warn instead.
- Never interpret question wording with regex, keyword, substring or equivalent semantic heuristics, including legacy fallbacks. Once the model supplies structured intent, deterministic downstream code validates and executes that intent without reinterpreting the question wording. Missing or invalid intent returns bounded model repair; it never activates a prose parser. Exact identifier parsing, authoritative metadata lookup, grounded NAME matching after the model identifies an entity, URL encoding and arithmetic remain valid. They must not infer scope, parents or time from question wording. Keep requested meaning distinct from execution. Migration and metric gates: PLAN, CC-135, CC-154, CC-160–165, CC-129–133.
  - Regex is a last resort everywhere, not only on the question: also on the model's own output (no word lists over answer prose) and in "validation" that text-matches the model's quotes against the question.
  - "Exhausted" means up to 100 solve-and-measure rounds and up to 3 subagents, cheapest first; only then propose a regex, with those attempts in the PR. Latency is not a reason: measure p95.
  - A new `re.*` call in `api/src` needs the PR to show why plain code (parsing, set lookups, `geography.json`) plus the model cannot do it; `check_invariants.py` prints the delta.

## Jira — status source of truth

Project **`CC`** at `johnhillescobar.atlassian.net`. Ticket status lives in Jira, not
chat. Close with `uv run python scripts/jira_transition.py CC-N --done --comment "…"`
(needs the agent account's `ATLASSIAN_AGENT_EMAIL` + `ATLASSIAN_AGENT_API_TOKEN` in `.env`).
Use the script, not IDE MCP — same path in Claude Code and Cursor.

What `.claude/PLAN.md` may hold: the rule at its top. Board: `docs/slices.md`. Every branch is
`<conventional type>/...` naming one `CC-N`, whose closure file CI checks; name it in PRs (a
housekeeping commit on that branch needs none). Jira comments link to the PR or `evidence/`.
Recommend an epic and ask before filing a ticket into one.

## Slice workflow

One pipeline per slice: **pre-flight** (run every technical claim before coding) -> implement ->
**Gate 1** (matrix tests, every new test mutation-checked) -> **Gate 2** (cold review: the
`gate2-cold` agent then `docs/playbooks/review-pr.md`) -> fix -> **E2E** when owed (Definition of
done; `make eval` / `make demo`, scoreboard in the PR) -> merge -> **E2E again** when owed, on
merged `main`. Every phase persists to git / the PR / **Jira** before the next; transcripts
go to `evidence/cc-N/`; a fresh context rebuilds from the two status commands that
each phase brief (`scripts/brief.py`) opens with, never from chat history. Full procedure:
`docs/playbooks/run-slice.md` or the `run-slice` skill; matrix and worked examples:
`docs/process-evidence.md`. **Before shipping, every in-scope AC/TC must be verified PASS with
linked commit-specific evidence.** Missing/failed/unrun items block readiness/Done; only explicit
dated owner amendments remove scope. Gate 2 checks the matrix; post-merge E2E, when owed, precedes
closure. Canonical detail: `docs/playbooks/run-slice.md`.

## Traps

- A retrieval fake that returns the same table for any input tests nothing.
  The predecessor had one and it hid a broken retriever for months.
- `success` on an API response describes the HTTP call, not whether the question
  was answered. Keep those two concepts in separate fields, always.
- Census URLs carry `&key=`, and they reach logs, telemetry, PDFs and git.
  Redaction is a type, not a step: `CensusURL` (`api/src/census_url.py`) is
  redacted in every string form; the key is reattached only at the httpx call
  via `.with_key()`. Never build a raw URL string around it.
- `core` questions in the golden set prove nothing. `long_tail` is the metric.
- Tuning to the instrument. Never read the sealed eval set (owner-held, outside
  the repo, hook-blocked) or tune against its misses. No eval phrasing or
  place goes into prompts, tool descriptions or `api/src` literals. Report the
  regression-minus-sealed gap at story close (CC-3 AC6–12). A story whose changes
  touch none of `closure.E2E_PATHS` owes no sealed-set run at story close.
- `evidence/latest.json` keeps an over-ceiling p95 out of its top-level key.
  Quote `demo.p95_latency_seconds`, which is also what `check_budgets` reads.

## Architecture

One tool-calling loop. Four to six tools. LangGraph only where durable
checkpointing and multi-user resumption genuinely require it — not for routing.

Postgres via direct psycopg, not a LangGraph checkpointer. Never SQLite. No
module-level mutable state; pass context as arguments. PDF generation is a
background job, never a request handler.

`docs/ARCHITECTURE.md` describes the system as it *is*. If you change the
shape, update it in the same commit. Read the catalog that matches the work:
`docs/requirements.md` (contract), `docs/ask-path.md` (`/ask`),
`docs/retrieval.md` (index), `docs/slices.md` (board).

## Environment

**uv** manages the environment; **ruff** lints and formats. Python is pinned to
**3.12** and CI runs the same version — on this machine, Windows Smart App
Control blocks unsigned native extensions in the uv-managed 3.13 build, which
breaks `_sqlite3` and `uuid_utils`. That cost real time once already. In Git
Bash heredocs here, `\\n` becomes a newline: write patch scripts with a file tool.

```
make check     # lint + types + tests + invariants + web tests + client drift + budgets, under 60s
make eval      # retrieval scoreboard; needs OPENAI_API_KEY and GEMINI_API_KEY
make demo      # end-to-end against live APIs; needs OPENAI_API_KEY, CENSUS_API_KEY
make hooks     # one-time: install pre-commit
```

Targets wrap `uv run …` commands; `make demo` and `make check` also run
`npm --prefix web …`. Without `make`, run the recipe lines from the Makefile.

Two gates, and neither is advisory:

- `scripts/check_budgets.py` counts things against `budgets.toml`.
- `scripts/check_invariants.py` checks that specific mistakes were not made.
  With `--base origin/main` it also fails when a budget was **weakened** —
  a raised ceiling or a lowered floor. That is the check this repo exists for.

Reviewing a change: `docs/playbooks/review-pr.md`, or the `review-pr` skill.
