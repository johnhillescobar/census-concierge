# What a user can now do that they could not before

<!-- One sentence, in user terms. If you cannot write it, this is not a PR. -->

## Evidence

<!-- E2E is owed by a change touching a path in `closure.E2E_PATHS`. A change touching none
     of them owes neither the pre-PR E2E (`make eval` and `make demo`) nor the post-merge E2E.
     When owed, quote the printed DEMO/MISSES scoreboard and link the transcript path; do not
     paste the transcript. Otherwise replace both blocks with "E2E not owed" and the green
     `make check` and `scripts/closure.py check`. "Tests pass" is not evidence. -->

```
$ make eval
```

```
$ make demo
# quote the DEMO / MISSES block only
# transcript: evidence/slice-<N>/cc-N-e2e-pre.txt
```

## Checklist

- [ ] The sentence above is about a **user**, not about the codebase.
- [ ] `make check` passes and **no budget was raised**.
      (If a budget needed raising, that is a separate PR of your own.)
- [ ] Pre-flight done: every technical claim run against the thing it names.
- [ ] Every new test mutation-checked (revert the behaviour, confirm it fails).
- [ ] Gate 2 run (cold bug pass: `gate2-cold` in Claude Code, a fresh cold session elsewhere; then `review-pr`); findings stated below, "nothing" included.
- [ ] When E2E is owed: retrieval and answered rates did not regress on the `long_tail` tier.
- [ ] When E2E is owed: p95 latency did not regress.
- [ ] Every new response path still renders the API URL, MOE, GEOID and universe.
- [ ] No new blocking clarification prompt.
- [ ] `docs/ARCHITECTURE.md` updated if the shape of the system changed.

## Files touched

<!-- CI comments the count. Over ~15 is a redesign wearing a feature's clothes:
     say why here, or split it. -->
