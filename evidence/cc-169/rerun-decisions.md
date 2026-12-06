Gate 2 re-run decisions CC-169 at fix head 2fb6baa. Cold re-run: evidence/cc-169/gate2-cold-r2.txt (1 medium, 3 low; four earlier survivors now killed).

Owner decisions (2026-12-05)
- [owner] R1 (medium): primary.cancel() after the hedge starts (census_http.py:78) survives because the fake checks client.is_closed once, before that cancel. Fix: after hedge_sent the original waits on a "client closed" event with a bounded timeout (0.5s), then answers through the closed-client check. Answer order stays event-driven; the timeout only gives a late cancel time to land. AC3's evidence gains this placement.
- [owner] R2 (low): roles taken from httpx.Client construction order (a recording Client subclass), not call arrival order; the "one window remains" comment, shown wrong, goes.
- [owner] R4 (low): correct the comment that a read on a closed client fails as on a real socket; on Linux an in-flight read is not interrupted. The fake stays the strict model.
- [owner] R3 (low): a census_get waiting for the hedge is detected only past the 10s wait (join(9) passes). Recorded as a known limitation: catching it needs an elapsed-time assertion, which the owner ruled out at pre-flight Q2.
- [owner] Gate 2 cap raised to 5 ([[amendment]] gate2-cap-5): gate2-decisions.md matches the transcript name pattern; the fifth file is the re-run's invariants pass, gate2-r2.txt. No further Gate 2 round; re-run findings are fixed with tests and mutation checks (fix-2.txt).
- Outside the diff, product unchanged (leads for the owner, no ticket yet): on Linux the 1s loser join is paid on real sockets because client.close() does not interrupt a read; the deadline is taken before the primary's httpx.Client is built.
