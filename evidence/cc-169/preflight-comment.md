Pre-flight CC-169 at main a1f66d7. Facts and the commands that settled them: evidence/cc-169/preflight.txt. Closure manifest: evidence/closure/CC-169.toml (AC1, AC2 NOT RUN; approved_sha256 51147006…4027).

Claims checked
- census_get, census_http.py:79 `_first_response(done, [primary, backup], deadline)`, and test_the_first_response_back_wins exist as described. VERIFIED.
- With CC-166's event the original cannot answer first in that test (its getter is released only after census_get returns). VERIFIED by reading lines 69-87.
- The [backup] mutation passes the head test (1 passed), the pre-CC-166 test from 26a9b2d (1 passed) and the whole file (10 passed). VERIFIED by running it; census_http.py restored, sha256 unchanged, tree clean.
- Consequence: a scratch probe in which the original answers after the hedge is sent shows the mutation returning the backup's answer (2.56s vs 1.52s) or raising ConnectError when the backup fails, where main returns the original. VERIFIED.
- evidence/cc-166/gate2-cold.txt F3 says exactly this. VERIFIED. evidence/cc-166/gate1.txt does not contain F3 or the [backup] mutation (`grep -n -i "\[backup\]\|only_the_hedge\|F3" evidence/cc-166/gate1.txt`: no match). It shows only that Gate 1 never ran this mutation (gate2-cold A4). PARTLY TRUE: the citation supports that gap, not the finding.
- PR #177 = merge commit a1f66d7 (`gh pr view 177`, `git log -1 --format='%H %P' a1f66d7`). VERIFIED.
- Not already a ticket: the CC-124 children plus a JQL text search for hedge, census_http, first_response_back_wins and census_get find only CC-126, CC-158 and CC-166, all Done. VERIFIED.

Decisions
- [owner] The fix is test-only: one new test in api/tests/test_census_http.py, and no change to api/src. api/tests/ is not in closure.E2E_PATHS, so no pre-PR or post-merge E2E is owed. Done means green `make check` and `scripts/closure.py check`. If implement finds it must touch api/src/census_http.py, E2E becomes owed and the work comes back to the owner.
- [default] Ordering (owner: events, not sleeps): the backup's getter sets a "hedge sent" event that the original's getter waits on before it answers "original". The backup's getter blocks until census_get has returned, so it cannot answer first. Waits on events carry a timeout so a broken run ends. No `time.sleep` decides the order.
- [owner] The existing test_the_first_response_back_wins stays unchanged. The new test is added beside it with a behaviour name (no ticket number).
- [owner] AC2 is run with the same scratch mutation as pre-flight: an exact, unique replacement on line 79, with the file restored using git checkout and checked clean.
- [default] The cleanup join(timeout=1) (CC-166 Gate 2 F2) adds up to about 1s to each run of the new test. It is out of scope here.

Owner answers to the question batch (2026-12-05)
- [owner] Q1: yes. The new test asserts that both getters were called (calls == [URL, URL]), so the hedge was sent before the original answered.
- [owner] Q2: yes, structurally. The backup is released only after census_get returns, so code that waits for the backup cannot pass. There is no elapsed-time assertion.
- [owner] Q3: the "Approved:" comment of 2026-12-05 15:39 stands for AC1 and AC2 as written and for the owner decisions above. The description is not edited. evidence/cc-169/preflight.txt records the gate1.txt citation correction (it supports the gap, not finding F3).
