# DESIGN — census-concierge

The durable "what and why". Reverse a decision here in the same commit and say
why. Order: `.claude/PLAN.md`. What runs: `docs/ARCHITECTURE.md`. Contract and
guards: `docs/requirements.md`.

---

## 1. Product

A conversational concierge for the Census table ecosystem. A user asks in plain
language. The agent finds the right table — **especially one they have never
used** — and returns a natural-language answer, a working table or chart, and
the exact Census API URL. A session exports as a PDF with every URL.

Two panes: chat, and a canvas of tables and charts.

## 2. The failure this project exists to avoid

A predecessor reached 38,184 lines across 116 files, a 14-node LangGraph, 43
files of clarification, and 75–207 seconds to answer *"population of New York
City"*, wrong one run in three. Retrieval was faked with `B01003` for any
input. The API URL was a truncated stub and never shown.

**Root cause: the only signal was "tests pass".** An agent maximizes whatever
signal exists. Section 8 is the replacement signal.

## 3. Users

GIS professionals and non-profit researchers. Expert in a handful of tables,
lost in the other thousand. Consequences:

1. **Discovery is the product.** Effort belongs in the index and its eval.
2. **No blocking clarification.** A complete question gets its pick plus candidates as results and
   an editable plan strip, because retrieval can miss (`CLAUDE.md`, Alternatives).
3. **Always show alternatives.** That is the concierge value.
4. **No silent wrong answers.** Universe errors and missing MOEs destroy trust.

## 4. Requirements

Every response that returns data ships URL (even on fetch failure), MOE, GEOID,
universe, and alternatives. A question too incomplete to search, an ambiguous place or an
unclear level included, returns none: the answer says what is missing and asks for it. Every
other guard warns and still ships. Catalog: `docs/requirements.md`.

## 5. Architecture (intent)

Monorepo: `api/` (Python 3.12), `web/` (React + TypeScript), generated
`packages/client/` (CI fails on drift). One tool-calling loop, four to six
tools. No LangGraph: the CC-9 spike chose direct psycopg (§9). Never for
routing.

**Concurrency is law now, not a slice-5 feature.** Even one user today will be
N workers tomorrow. No module-level mutable state; pass context as function
arguments. No `contextvars` set/reset — that pattern leaks across users. The
read-only index is the only exception. Async endpoints. Horizontal scaling is
the test: if a second worker would see different state, the design is wrong.
`check_invariants.py` fails the build on sqlite and contextvars.

Postgres, `thread_id`, and `user_id` ownership landed in slice 5 / CC-6,
under the no-globals rule. **Never SQLite.**

PDF is a background job, never a request handler. The LLM emits a `ChartSpec`;
the frontend renders. Auth is bought (Clerk, slice 8). Tracing is Langfuse at
slice 8 (CC-48), by hand in the complete/dispatch choke points — not LangSmith.

One container: FastAPI serves the API and the built frontend, pinned index
baked in, managed Postgres, object storage for PDFs. The index is a GitHub
Release asset, never built during `docker build`. The container filesystem is
ephemeral.

### Structured intent (2026-11-08; target, not yet shipped)
The model owns meaning; deterministic execution receives structured intent and metadata, never question prose or reconstructed English. No regex/keyword/substring fallback. Missing intent returns bounded model repair (at most two attempts within existing budgets); exact identifiers and grounded NAME lookup remain valid.
Keep requested meaning, assumptions/defaults and execution distinct. Unsupported data is explicit, never invented. Original text stays in model interpretation, semantic retrieval, storage/display and audit. One loop, no planner/validator stack. Per PLAN, remove/revert the prior CC-114 workaround implementation and rebuild against its original AC/TC; do not preserve silent-failure behavior as a compatibility contract. CC-104 follows the corrected intent boundary. PLAN/Jira define ownership, including CC-122's bounded slice-6 operations. Current behavior remains in ARCHITECTURE.md.

## 6. Retrieval

Census titles have no overlap with how people ask (`bike to work` → B08301).
Index **universe + title + concept**. Synthetics are generated and committed,
not embedded. `search()` ranks embeddings; BM25 is built, not fused, and is
not a live query path. Variable-level *fetch* is CC-77, not the index.

Two layers: a vintage-agnostic semantic index over the union of table IDs, and
a per-vintage availability matrix (`index_store/availability.json.gz`). No
vector database — numpy `.npz` at this scale.

Measured corrections (ladder + encoder sweep): `docs/retrieval.md`.
What moved `@1` was corpus structure (1,458 → 636 family documents), not RRF
and not synthetic-in-the-vector.

Gate: long-tail retriever `@10` and selector `@1`. `answered_rate` is the
number once an agent exists. `long_tail` is the scoreboard; `core` proves
nothing.

## 7. Deliberately not building

| | until |
|---|---|
| Clarification subsystem | the demo suite names the questions that need it |
| Gazetteer | CC-55: NAME ranking (CC-54) and plan strip (CC-37) still fail a golden question |
| A fifth tool | CC-56: a golden question fails because no existing tool can do X |
| Graph nodes for branching | never |
| Typed contracts at every boundary | a real bug demands one |
| Caching, queues, a second repo | someone complains / a second team |
| PUMS, LEHD, CBP, decennial | ACS works end to end |

## 8. Anti-drift harness

1. `budgets.toml`, enforced in CI. An agent **never** raises a budget.
2. `make demo` is done, when owed (`CLAUDE.md`, Definition of done); for any other change
   a green `make check` and `scripts/closure.py check`. A passing pytest run is not done.
3. Behavior tests only. No prompt-wording asserts, no ticket-named tests, no
   fake that returns one table for every input.
4. `CLAUDE.md` and `.cursor/rules/` stay short, mostly prohibitions.
5. A PR over ~15 files is a redesign wearing a feature's clothes.
6. **The instrument is not the target** (decided 2026-10-01, CC-3). Dev, regression
   and sealed question sets; the sealed set is owner-held outside the repo and
   blocked to agents in Claude Code and Cursor. A story that owes the sealed-set run
   closes only if regression minus sealed is <= 10 points. A story whose changes
   touch none of `closure.E2E_PATHS` owes no sealed-set run at story close. No eval
   phrasing or place in prompts or code. Golden or scorer changes re-baseline and are
   reported apart from code gains.

### Understanding and completion gates (2026-11-08)
Final regression AND sealed gates: repeat 3, joint interpretation >=98% overall and >=95% per category (case and trial rates), overall 95% confidence lower bound >=95%; >=200 independent families/suite and >=30/category. Categories: geography/coverage, time/product, measure/universe/cells, operations, follow-ups and ambiguous/incomplete/unavailable cases. All applicable fields must match independently reviewed expectations; cluster paraphrases/repeats by family.
Supported answerable-request determinate coverage >=95%, accuracy among determinate interpretations >=98%; report negative controls separately. Freeze oracle/scorer and sampling before results; self-confidence is not proof. Fixed intent must execute identically under changed/absent question wording, including repair. Wrong cells/coverage fail despite HTTP success. Zero silent substitutions/fabrications in acceptance suites is not a universal guarantee.
Every in-scope AC/TC requires verified PASS evidence before shipping; post-merge E2E, when owed, precedes Done. The canonical run-slice matrix applies now and CC-133's instrument enforces it (`scripts/closure.py`, `scripts/metric_compare.py`, `api/tests/test_execution_isolation.py`); CC-132 certifies the final release. PLAN holds per-story targets and cumulative non-regression rules, Jira the full protocol; these are future gates, not current performance claims. Missing evidence/precision blocks readiness; no budget or quality-gate weakening.

## 9. Open decisions

- ~~**Canvas model**~~ — **living workspace** (CC-11), not a card stack.
- ~~**Embedding / vector store**~~ — numpy `.npz`, embeddings-only `search()`.
  `docs/retrieval.md`.
- ~~**StateGraph for the loop**~~ — hand-rolled `_openai_complete` then
  `dispatch`.
- ~~**Persistence: LangGraph checkpointer vs direct**~~ — **direct psycopg**
  (CC-9, decided 2026-09-29). The checkpointer does run under the hand-rolled
  loop with no `StateGraph`, but only by hand-building `Checkpoint` internals
  (`channel_values`/`channel_versions`). It has no `user_id` ownership and no
  TTL, so CC-6's `expires_at` and ownership would be bolted on across its four
  tables, and every write appends a row. Direct: one table, ~19 lines including
  ownership-checked upsert, 48h read filter and purge; 2 new packages against
  ~15. Interrupts and time-travel are not needed by slices 5-8 (no blocking
  clarification). Switching later is cheap from direct (state is plain JSON),
  costlier from the checkpointer (msgpack blobs). Windows note: psycopg async
  needs a `SelectorEventLoop`, not the default Proactor loop. Fork-from-latest
  (below) means one state row per thread is enough; no per-turn history rows.
- **Phase 2 foundations (after slice 8; decided 2026-09-29; 2026-11-08 exception:
  CC-122 bounded summaries/derived figures now ship in slice 6).** The remaining
  foundations stay after slice 8. The app becomes a conversation over *agent state*: turns, datasets
  fetched by Census URLs, derived datasets, charts. Tools/skills/MCPs run
  deterministic typed computations (add/subtract columns, correlation,
  regression); the agent never writes code. Guards (MOE, universe, overlapping
  vintages) ride along as warnings and never block a calculation.
  - Datasets, charts, PDFs and CSVs live in object storage; Postgres holds
    threads and artifact references only. Slice 5 (CC-6) keeps rows inline in
    the state; object storage arrives with slice 7 (PDF).
  - A thread and all its artifacts expire together, 48h. Delete objects first,
    then rows, idempotently; a bucket lifecycle rule is the backstop.
  - Fork = new thread from the *latest* state, fresh 48h, artifacts *copied*
    (no shared references, so a parent expiring cannot break a fork).
  - `thread_id` is generated with title `New Chat`; the user renames later.
  - A derived dataset records lineage (operation, inputs, parameters), so "the
    URL is the product" extends to "the lineage is the product".
  - No abstraction before a second caller: slices 5-8 add data-model fields
    only (ids, `title`, `expires_at`), not an artifact store or compute layer.
  - Loop stays hand-rolled through phase 2 (agreed 2026-09-29). Revisit
    LangGraph only when a named phase 2 workflow (durable multi-step plans
    with retry/resume) fails without it. State is plain JSON, so wrapping the
    same tools in a graph later does not touch stored threads.
  - The 48h clock runs from the creation of each `thread_id` (decided
    2026-09-29), never reset by activity. A fork is a new thread: its copied
    artifacts get their own fresh 48h.
- ~~**ACS vintages**~~ — ACS5 and ACS1, 2016 through latest (no ACS1 2020).
