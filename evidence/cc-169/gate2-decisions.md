Gate 2 decisions CC-169 at reviewed head bd44b6e. Evidence: evidence/cc-169/gate1.txt (e44c341), evidence/cc-169/gate2-cold.txt and evidence/cc-169/gate2.txt (1277c8b). Gate 2 verdict: ship with follow-ups; every machine exit 0; nothing high.

Correction to pre-flight
- The pre-flight Q2 premise ("code that waits for the backup cannot pass") was false at bd44b6e. The backup's answered.wait(10) result is unchecked, so a census_get that waits for the backup then returns the original passes in about 10.4-11.6s (gate1.txt D1, gate2-cold.txt F2, gate2.txt G1). Likewise "ordering uses events, not sleeps" holds for the order of answers, not for which thread plays which role (gate2.txt G5).

Owner decisions (2026-12-05)
- [owner] G1 (= F2, D1): fix in CC-169. The test asserts that the backup's wait ended because census_get returned, not by timeout.
- [owner] G2 (= F1): census_get cancelling the original once the hedge is sent passes the test, because the fake ignores the client it is handed. Added as AC3 (description edited and approved by the owner, 2026-12-05 20:59); recorded as an [[amendment]] with criteria_sha256 f2d9452b…2d9d in evidence/closure/CC-169.toml.
- [owner] G3 (= F3, D2): harden in CC-169. Assign roles atomically (under a lock) and document the remaining scheduling window in the test.
- [default] G4 (fixed 1s cleanup join per run) stays out of scope, as at pre-flight.

Next: fix phase in a fresh agent; each fix mutation-checked (wait-for-backup, cancel-original, [backup]); Gate 2 re-run once on the fix commit. Still test-only: no E2E owed.
