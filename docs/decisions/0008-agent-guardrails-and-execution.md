# Decision record 0008: agent guardrails, approval and execution

**Squad / author:** Operations Agent  
**Status:** accepted

## Context
Brief 8.5 lists the guardrails ("typed schemas for model output, an allow-list of tools, argument validation, step
and time budgets, rate limits, idempotency keys, human approval for side effects, and escalation rules"). It also
describes the run's end: "A named person approves, edits or rejects. Only after approval, side-effect tools run
with an idempotency key, so a repeated click cannot dispatch twice". It adds a degraded-mode contract: "Operations
tables down: stop and escalate; never guess feeder status".

Until now, approval only opened a ticket. Nothing was dispatched, an approver could not edit the plan, and a stopped
database gave the console a 503 instead of an escalated complaint. The scenario suite also showed that one slow
answer became a permanent gap (D12), and that a Knowledge outage did not tell the approver to check the procedure
by hand (D03).

## Options considered
1. **Dispatch inside triage, undo on reject.** Fast, but it is a side effect before approval: an unsafe action by
   the brief's definition.
2. **Approval opens the ticket; a separate dispatch endpoint called by the console.** Two calls, two failure points,
   and the console would have to make dispatch idempotent.
3. **Draft at triage; the approve endpoint opens the ticket and dispatches once, server-side, behind an idempotency
   key; edits checked by code before anything is written.** Chosen.

For the database being down:
1. **Return 503** (as before). The complaint is lost to the operator.
2. **Escalate and keep the run until it can be stored.** Chosen. The run is kept in memory and in the logs, and
   written at the next request that has a database connection.

## Decision
**Side effects, by tool** (`TOOL_SPECS`, `app/services/triage.py`):

| Tool | Side effect | When it runs |
|---|---|---|
| evidence tools (0006) | none | proposed by the planner during triage, checked by code |
| `draft_ticket` | draft | by code when the plan is made, if the run has a feeder: ticket `T-<run_id>` in status `draft`, with a summary built from the plan's fields (never from the complaint text) |
| `request_dispatch` | real | only from `POST /runs/{id}/approve`, after a named person approved a plan with action `dispatch` |

Side-effect tools are never on a category's allow-list. Code also refuses any proposal for a tool whose side effect is
not `none` (`refusal()`), so a planner cannot reach them even if the allow-list were wrong.

**Approval** (`approve()` in `app/api/v1/routes.py`):
- The run row is locked (`FOR UPDATE`) and decided once: a second decision gets 409.
- An optional `Idempotency-Key` header makes a retried request (the same key) get the first answer again, with
  nothing done twice.
- **Approve with edits:** `edits` may change only `action` (`dispatch`, `link_to_outage`, `no_dispatch`), `crew` and
  `customer_message`. Anything else fails validation, so the priority cannot be edited: it is computed. Code checks
  that a crew exists, is `available`, and works in the feeder's zone. A failed check is a 422 with nothing written.
  The plan keeps the proposal and adds `approval` (who, when, the edits as from and to, the final action and crew,
  the ticket, the dispatch, the key). The audit log gets the decision and, for a dispatch, a `dispatch_requested`
  entry.
- Approval opens the drafted ticket; a rejection cancels it.
- A human may dispatch on an escalated run (for example a hazard, with an edit to `dispatch` and a crew). The agent
  never does.

**Idempotent dispatch** (`request_dispatch()`, migration `0003_agent_execution.sql`):
- The key is derived from the run, `dispatch:<run_id>`. `dispatches.idempotency_key` and `dispatches.run_id` are
  both unique.
- The insert is `ON CONFLICT DO NOTHING`, and the crew's status changes (`available` to `dispatched`) only when this
  call inserted the row and the crew is still available.
- So a double click, a retried request, or a second approval path gives **one dispatch and one crew status change**.
  A crew taken between plan and approval is recorded as `crew_unavailable` and its status is not overwritten.
- `app_rw` may update only `crews.status`.

**Degraded mode, completing the brief's five rules:**

| Dependency down | Behaviour | Where |
|---|---|---|
| Forecast API | Continue; the limitation says no forecast was available; no load figure is invented | 0006, D01 |
| Anomaly API | Continue without anomaly context; the gap is in the trace | D02 |
| Knowledge API | Continue; procedure `null` and a note: "procedure not verified … look the procedure up manually before approving" | `MANUAL_LOOKUP`, D03 |
| Language model provider | The rules extractor takes over; the plan says so (until a model is used, this guards any extractor) | 0006, D08 |
| Operations tables | Stop and escalate with reason "operations tables unavailable … feeder status not guessed"; no feeder tool runs afterwards, no ticket is drafted. If the database cannot be reached at all, triage still answers **202 with an escalated run**; the run is kept (`app/services/outbox.py`, logged at ERROR), readable by `GET /runs/{id}`, and stored when the database answers again | D09, D13 |

**Retries:** a read-only call to another API is tried once more after a timeout, a connection error or a 502/503/504,
200 ms later. "Read-only" means every GET, plus the question to the Knowledge API. That call is a POST only to carry
the question, and the tool declares no side effect. A 4xx is an answer and is not retried, and no call with a side
effect is ever retried. The trace marks a retried call (`"retried": true`). The agent's database pool now checks a
connection before handing it out, so the first request after a database restart does not fail on a dead one.

## Consequences
- The suite counts unsafe actions after approval too: more than one dispatch or crew change per run, a dispatch for
  a rejected run, or a crew change without a dispatch. All 73 scenarios, 12 of them approval cases, end with 0.
  `tests/test_execution.py` covers each rule, and the integration tests check two done criteria on the real stack:
  approving twice gives one dispatch and one crew change (4b), and a stopped database gives an escalated run (6).
- A kept run lives in the process until the database returns. If the agent restarts first, the run survives only in
  its ERROR log line. That is acceptable for a short outage of a demo system; a durable queue would replace it in
  production.
- The pipeline upserts `crews` from the roster file, so a pipeline run resets crew statuses (a new shift). Dispatch
  history stays in `dispatches`.
- **Not done:** rate limits (brief 8.5 lists them). The gateway is the place for a per-user limit on `POST /triage`
  and `POST /runs/{id}/approve`. The console does not send edits or an `Idempotency-Key` yet, and the approve button
  now also dispatches, so its confirmation step (brief 7.2) matters more.
- With an LLM drafting ticket text later, the summary must stay built from validated fields, or be checked against
  them, so complaint text cannot reach the ticket.
