# PLAN — census-concierge

This file is the plan: slice order, each slice's scope, what is not in it and why, and the context
an agent needs to start. Finished work appears only as one line that links its Jira ticket, with
no numbers, closing dates or evidence paths. Jira alone says whether a ticket is open or finished,
and holds its details, numbers and evidence links. `check_invariants.py` enforces this file's rule.
What and why: `.claude/DESIGN.md`. What runs: `docs/ARCHITECTURE.md`. Board: `docs/slices.md`.

## Rules

1. **Slices ship in order.** Nothing in slice N+1 starts until N is demoed.
2. Each open slice has a **Not in this slice** list. That list is the point.
3. A budget raise is a human commit with a reason in `budgets.toml`.
4. **A spike is not a slice.** Timeboxed, throwaway branch, written decision.

Finished, do not re-open: slices 0–5 ([CC-8](https://johnhillescobar.atlassian.net/browse/CC-8), [CC-1](https://johnhillescobar.atlassian.net/browse/CC-1), [CC-5](https://johnhillescobar.atlassian.net/browse/CC-5), [CC-2](https://johnhillescobar.atlassian.net/browse/CC-2), [CC-11](https://johnhillescobar.atlassian.net/browse/CC-11), [CC-6](https://johnhillescobar.atlassian.net/browse/CC-6)), spike [CC-9](https://johnhillescobar.atlassian.net/browse/CC-9), harness [CC-4](https://johnhillescobar.atlassian.net/browse/CC-4), [CC-91](https://johnhillescobar.atlassian.net/browse/CC-91).

---

## Now

Slice 6 ([CC-3](https://johnhillescobar.atlassian.net/browse/CC-3)) is current. CC-77 is a phase 1 intermediary epic (its section below);
its breadth stories run alongside slice 6, while CC-120 belongs to CC-3 and measures their URL
breadth. Its crosswalk children are unscheduled.

Finished in slice 6: [CC-102](https://johnhillescobar.atlassian.net/browse/CC-102), [CC-103](https://johnhillescobar.atlassian.net/browse/CC-103), [CC-113](https://johnhillescobar.atlassian.net/browse/CC-113), [CC-114](https://johnhillescobar.atlassian.net/browse/CC-114), [CC-116](https://johnhillescobar.atlassian.net/browse/CC-116), [CC-117](https://johnhillescobar.atlassian.net/browse/CC-117), [CC-120](https://johnhillescobar.atlassian.net/browse/CC-120), [CC-121](https://johnhillescobar.atlassian.net/browse/CC-121), [CC-123](https://johnhillescobar.atlassian.net/browse/CC-123), [CC-125](https://johnhillescobar.atlassian.net/browse/CC-125), [CC-126](https://johnhillescobar.atlassian.net/browse/CC-126), [CC-133](https://johnhillescobar.atlassian.net/browse/CC-133), [CC-141](https://johnhillescobar.atlassian.net/browse/CC-141).

---

## Slice 6 — Grounded understanding, structured intent and follow-ups (CC-3)

Owner direction (2026-11-08): model-owned structured intent, no downstream prose heuristics or legacy fallbacks. DESIGN §5/§8 defines the target; Jira owns live scope/status. No new budgets.

| Story | Required owned outcome (in addition to inherited gates) | Prerequisites |
|---|---|---|
| CC-135, CC-154, CC-160–165 | 100% isolation; >=95% currently-supported geography intent | CC-114, CC-133 |
| CC-106 | >=95% new published level + entity selection | CC-154, CC-160–165 |
| CC-119 | >=95% exact parent chains across vintages | CC-106 |
| CC-105 | >=95% supported exact coverage; separate >=95% negative-control outcomes | CC-119 |
| CC-129 | >=95% joint product/period/year interpretation; exact execution-year fixtures | CC-154, CC-160–165 |
| CC-130 | >=95% required cell-set/universe selection; no total fallback | CC-154, CC-160–165 |
| CC-118 | 100% limit/count fixtures and required live boundary cases | CC-133 |
| CC-82 | >=95% supported complete-table outcomes; 100% chunk identity/completeness fixtures | CC-102, CC-118, CC-130 |
| CC-115 | 100% valid override journeys/round-trips; no lost scope or unexpected 422 | CC-119 |
| CC-131 | >=98% joint single-turn understanding, >=95% each category and coverage | CC-105, CC-119, CC-129, CC-130 |
| CC-122 | 100% numerical/MOE fixtures; >=95% operation/operand/row selection | CC-129, CC-130, CC-82 |
| CC-42 | 100% scorer tests, frozen multi-turn oracle and bridged re-anchor; no claimed product gain | CC-131, geography chain, CC-120 |
| CC-43 | 100% prior-state/override/no-history fixtures; t_llm p50 increase <=1s | CC-42, CC-82, CC-113 findings |
| CC-107 | >=95% swap cohort, plus >=5/6 cases and >=80% standalone equivalence | CC-43 |
| CC-108 | >=95% addition cohort, plus >=4/6 cases and >=80% equivalence | CC-43 |
| CC-39 | >=95% unresolved cohort, >=5/6 cases; retain false-positive caps and coverage | CC-107, CC-108 |
| CC-132 | Final >=98% overall/>=95% category understanding AND all earned floors/AC/TC | CC-133, CC-39, CC-122, CC-115 |

**Progression:** freeze each owned cohort before implementation (>=30 independent families for stochastic cohorts); meet targets in both repeat-3 case and trial rates. All deterministic AC/TC fixtures pass 100%. If baseline is below target, meet it with positive paired improvement (95% lower bound >0); if already above, preserve it. These are requirements, not predicted gains. Previously earned floors never reset.
**No regression:** compare candidate P against same-window main B, the post-rollback/pre-fix anchor A and latest accepted post-merge L on identical supported cohorts/hashes/settings. Protected: long_tail answers, retrieval@10, selector@1, response compliance, supported coverage and earned categories. The rule is `[rule]` in `evals/metric_protocol.toml`, ratified by the owner (CC-143) and run by `scripts/metric_compare.py`: pooled P runs are judged against pooled same-window B and the fixed anchor L; a noisy rate fails only past its tolerance there, and a named hard failure blocks whatever the rates did. A and A0 are reported, never blocking. Do not count prior workaround behavior as an earned correctness floor. Unknown or inconclusive means not cleared. Retain all runs, never rerun until green; a red post-merge row follows the three steps in run-slice.md. Scorer changes get an unchanged-code old/new bridge; CC-42 re-anchoring cannot erase A or earned floors. Post-merge main must pass the same gates before becoming L. No cherry-picked high watermark or shrinking denominators.
**Latency:** actual full-run demo.p95 <=20s, no observed worsening against comparable B/A/L, plus specific caps; report uncertainty/work/failures without censoring outages or rewarding faster failures. Existing over-ceiling baselines remain blockers absent explicit run-specific owner waivers. The 20s ceiling is judged on CC-127 and is not a current-slice prerequisite. Diagnose a failing baseline before feature work; any scheduling/budget decision remains explicit.
**Final gate:** DESIGN §8/CC-132 also require >=95% overall confidence lower bound, >=200 independent families per regression AND sealed suite, >=30/category, and supported determinate coverage >=95%/accuracy >=98%. Interpretation and semantic end-to-end answers are scored separately. No blanket refusal or unavailable-data invention. Targets are not present performance guarantees.
Retain leakage protection, frozen dev/regression/sealed rules, one permitted sealed close look and gap <=10 points. A story whose changes touch none of `closure.E2E_PATHS` owes no sealed-set run at story close. Never read sealed/E2E transcripts. Existing absolute quality floors and three-turn trial rate >=single-turn long_tail minus 10 points remain. The historical single-turn long_tail floor applies until CC-42 re-anchor, without weakening the new cumulative checks.
**Not in slice:** auth/PDF, new product families, general clipped crosswalk/allocation, saved derived datasets, regression/correlation. CC-122 is limited to bounded operations.

---

## CC-77 — Crosswalks and complete table extraction (phase 1, intermediary epic)
CC-11 foundations shipped. CC-118/82 run alongside slice 6 using the table above; CC-120's completed grid remains the URL baseline. Crosswalk children CC-78–81/83–86 remain unscheduled pending owner placement relative to slices 7/8. No budget raised.

---

## Slice 7 — PDF export (CC-10)

`POST /reports` → job id. Background worker. **Never a request handler.**
Write to object storage; signed URL. The container filesystem is ephemeral.
Every API URL in the document.

**Ships when:** you download a document you would attach to a grant report.

---

## Slice 8 — Auth and hosting (CC-7)

Clerk. One container (Render / Fly) serving API + static frontend + pinned
index asset. Spend cap and Langfuse in the complete/dispatch path (CC-48).
Stateless workers; the read-only index is the sanctioned module-state
exception.

**Ships when:** someone who is not you logs in and answers a real question.

---

## After

Do not plan this yet. Later, with usage data: clarification only where the
demo suite requires it, more datasets, GeoJSON export. (CC-77 is not here: it
is a phase 1 intermediary epic, above.) Phase 2, after slice 8, is a conversation over agent
state: cross-region calculations, regression and correlation. Its foundations are decided in
`.claude/DESIGN.md` §9 ("Phase 2 foundations"); build none of it before slice 8.

## Every PR

- One sentence on what a user can now do.
- `make check` green, **no budget raised**.
- When owed, the E2E shows long-tail retrieval, answered rate and p95 did not regress.
- URL, MOE, GEOID, universe still on every response path.
- No new blocking clarification prompt.
- Every in-scope AC/TC is cleared in the PR/Jira evidence matrix before shipping; the post-merge
  E2E, when owed, is recorded before the ticket closes. No unverified requirement is a pass.
- `docs/ARCHITECTURE.md` updated if the shape changed.
- Under ~15 files, or an explanation why not.
