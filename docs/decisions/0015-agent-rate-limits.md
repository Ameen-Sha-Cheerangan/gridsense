# Decision record 0015: per-user rate limits on triage and approve

**Squad / author:** Operations Agent  
**Status:** accepted

## Context
The brief lists rate limits among the agent's guardrails (8.5). Two calls need one: `POST /api/v1/triage`, the
costly one (up to about 6 language-model calls, 5 tool calls and a few database writes per run), and
`POST /api/v1/runs/{id}/approve`, the only path to a side effect. The limit is per user: one user's burst (a stuck
client, a script, a held-down key) must not slow down the other operators.

## Options considered
1. **The nginx gateway (`limit_req`).** About ten lines of configuration and no Python. But the gateway does not
   verify tokens (decision record 0002), so it can only count by the raw `Authorization` header: each login gives a
   new token and a new count, and the user behind a token is invisible to it. That is a per-session limit, not a
   per-user one. It also returns its own error page unless one is written for 429.
2. **In the agent service, keyed by the verified user** (`sub` in the token). About 40 lines
   (`app/core/ratelimit.py`), the same error envelope as every other error, tested with the unit tests in CI.
   The counts are in the process's memory. **Chosen.**
3. **A shared store (Redis) for the counts.** Needed only with several agent processes; the stack runs one.

## Decision
- A sliding window of 60 seconds per user and per kind of call, checked after the role check (a 401 or 403 is not
  counted). A call over the limit gets **429** with the shared envelope (`code: rate_limited`) and a `Retry-After`
  header; it is not counted, so waiting is enough to be let in again.
- **Triage: 10 calls a minute per user.** An operator typing complaints in the console sends at most a few a minute;
  10 leaves room for a busy shift and for the demo, and stops a loop within seconds.
- **Approve: 30 calls a minute per user.** Approving is a click through a queue, so it is faster than triage, and a
  retried click is cheap (idempotent per run); 30 still stops a runaway retry loop.
- Both numbers are settings (`RATE_LIMIT_TRIAGE_PER_MIN`, `RATE_LIMIT_APPROVE_PER_MIN`), so they change without a
  code change.

## Consequences
- The limit does not protect the shared language-model key: a free-tier key takes about 12 calls a minute for the
  whole stack, which two triages can use up. That is handled by the model client: after a 429 from the provider, the
  rules take over and the run says so (decision record 0013).
- A restart of `agent-api` sets every count to zero. With more than one agent process, each would count on its own
  (a user could make N times the limit); move the counts to a shared store before scaling out.
- Other endpoints (`GET /runs`, the briefing) have no limit: they are reads and cost little.
- Checked by `services/agent/tests/test_rate_limits.py` and, on the running stack, by
  `tests/integration/test_rate_limits.py` (a burst from one user gets 429, another user is not affected).
