# On Windows without `make`, run the underlying commands directly —
# every target here is one line on purpose.
#
# uv manages the environment. `uv run` syncs it first, so there is no venv to
# activate and no "works on my machine" gap with CI, which runs the same lines.

.PHONY: check eval demo url-grid e2e latency-chart brief lint types test fmt invariants hooks metadata index serve web-test client

## Fast gate. Must stay under 60 seconds or it stops getting run.
check: lint types test invariants web-test
	uv run python scripts/generate_client.py --check && uv run python scripts/check_budgets.py

## Retrieval scoreboard. No agent, no server, no Census key. Needs
## OPENAI_API_KEY and GEMINI_API_KEY: embed the query, then score retriever
## (@10) and selector (@1 with rerank.py). First stops if index_store/ is missing (e2e_setup.py).
eval:
	uv run python scripts/e2e_setup.py check --for eval
	uv run python scripts/eval_retrieval.py --verbose
	uv run python scripts/eval_retrieval.py --tier long_tail --rerank
	uv run python scripts/score_synthetic.py

## Cache ACS metadata, then check every golden fixture against it. No keys.
metadata:
	uv run python scripts/fetch_metadata.py
	uv run python scripts/verify_golden.py

## Rebuild index_store/ from cached metadata. Needs OPENAI_API_KEY.
index:
	uv run python scripts/build_index.py

## End-to-end against live APIs. Needs OPENAI_API_KEY and CENSUS_API_KEY.
## Installs web deps, then builds web/dist so GET / is the UI on the same
## process that scores POST /ask. First it proves no golden or grid cell names a shared place
## without its state (live Census listings): such a question measures the refusal, not the product.
## Before all of it, e2e_setup.py stops the run if index_store/ or data/raw/ is missing.
demo:
	uv run python scripts/e2e_setup.py check --for demo
	uv run python scripts/verify_golden_places.py
	npm --prefix web ci
	npm --prefix web run build
	uv run python scripts/run_demo.py --repeat 3
	uv run python scripts/run_grid.py --repeat 3

## URL breadth grid (CC-120): variables x level x depth x time, scored on the URL. Separate
## from `make demo`; about 320 live /ask calls at --repeat 3. Writes evidence/url-grid-latest.json.
url-grid:
	uv run python scripts/url_grid.py run --repeat 3

## Capture eval + demo into evidence/slice-<N>/<ticket>-e2e-<pre|post>.txt
## Usage: make e2e SLICE=3 TICKET=CC-71 PHASE=pre
e2e:
	uv run python scripts/e2e_capture.py --slice $(SLICE) --ticket $(TICKET) --phase $(PHASE)

## Histogram + ECDF of demo trial seconds for two latest.json snapshots.
## Usage: make latency-chart PRE=36e2248 POST=origin/main
## Optional: OUT=.claude/cc-98-e2e-latency-distribution.svg
OUT ?= .claude/e2e-latency-distribution.svg
latency-chart:
	uv run python scripts/plot_e2e_latency.py --pre $(PRE) --post $(POST) --out $(OUT)

## Local API. Swagger at http://127.0.0.1:8000/docs
## After `npm --prefix web run build`, GET / is the chat UI (same origin as /ask).
## Chat UI during development (another terminal): npm --prefix web install && npm --prefix web run dev
serve:
	uv run uvicorn src.main:app --reload

web-test:
	npm --prefix web ci && npm --prefix web test && npm --prefix web run typecheck

## Regenerate packages/client from the live OpenAPI schema. --check is in `make check`.
client:
	uv run python scripts/generate_client.py

## Print one phase's brief for a ticket; it opens with the two status commands.
## Usage: make brief PHASE=gate2 TICKET=CC-145. Prints a host-neutral prompt, not an agent launch.
brief:
	uv run python scripts/brief.py $(PHASE) $(TICKET)

## Mechanically checkable project rules. --base adds the budget-diff check.
invariants:
	uv run python scripts/check_invariants.py --base origin/main

lint:
	uv run ruff check .
	uv run ruff format --check .

fmt:
	uv run ruff check --fix .
	uv run ruff format .

types:
	uv run mypy api/src

test:
	uv run pytest -q -m "not integration"

## One-time setup.
hooks:
	uv run pre-commit install
