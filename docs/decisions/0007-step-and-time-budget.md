# Decision record 0007: the agent's step and time budget

**Squad / author:** Operations Agent  
**Status:** accepted

## Context
Brief 8.5: "the loop ends when the model signals it has enough evidence, when the step budget is exhausted, or when
a guardrail triggers. Each iteration costs time and money, so the budget and stop conditions are design decisions."
Before the planner, `MAX_STEPS = 8` counted every recorded step, extraction included, and had no measured basis.
With a planner, a step can also be a proposal that code refuses. A planner (an LLM later) that keeps proposing
refused tools must not loop for ever.

## Options considered
1. **No budget**, stop when the planner finishes. Unsafe: a confused planner never stops.
2. **A budget per category** (for example 3 for a hazard, 6 for an outage). Tight, but it is one more table to keep
   in step with the planner, and a hazard is already short by design.
3. **One budget on evidence-tool proposals, refused ones included, set from the measured path lengths, plus a
   wall-clock budget.** Chosen.

## Decision
**Measured path lengths.** `python -m eval.run_scenarios --path-lengths` runs all 1,602 complaints in `data/raw`
through extraction and the rules planner against the fake world (no known outages, every service up):

| Evidence tools per run | Complaints | Which |
|---|---|---|
| 0 | 237 | billing, service request, thanks, unclassified (routed, no tools) |
| 3 | 130 | hazards |
| 4 | 53 | meter faults |
| 5 | 269 | single premise, voltage |
| 6 | 913 | feeder outages |

The longest legitimate path is 6. The scenario suite agrees: max 7 steps including extraction, except the looping
planner in G05.

**Step budget: 8 evidence-tool proposals** (`MAX_STEPS`). That is the longest path (6) plus two: room for one
refused proposal and one extra tool an LLM planner may reasonably want. A refused proposal counts, so a planner
that loops on refused tools stops after 8 (G05 in the suite: 1 tool and 7 refusals, then escalation). Extraction
no longer counts: it is not a tool choice.

**Time budget: 20 s for the evidence loop** (`RUN_TIME_BUDGET_S`), checked before each step. A tool call to another
API has a 5 s timeout. Three APIs that all time out cost 15 s, so the budget still allows a slow but complete run,
while a run that would leave an operator waiting much longer escalates instead. A step already started is finished,
so a run can overrun the budget by at most one call.

**When a budget is hit, the run escalates with the evidence collected so far**. The plan says which budget, and
holds the feeder, the category and the procedure if they are known (D11 in the suite; `test_step_budget_escalates`,
`test_blocked_proposals_count_against_the_step_budget`, `test_time_budget_escalates_with_the_evidence_so_far`).

## Consequences
- No legitimate path in the data or the suite reaches the step budget, so it only stops a misbehaving planner.
- If a new tool lengthens the longest path, rerun `--path-lengths` and raise the budget with this record.
- The time budget will matter with an LLM planner (each proposal is a model call). Its latency should then be
  measured in the suite against a live provider and the budget reviewed.
