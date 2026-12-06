# Decision record 0006: agent tools, and a planner that proposes while code disposes

**Squad / author:** Operations Agent  
**Status:** accepted (rules planner `rules-planner-1`; an LLM planner plugs into the same interface once the
model choice, plan decision D1, is made)

## Context
Brief 8.5 asks for an agent, not a workflow: "an agent decides at run time which tool to call next, based on what it
has observed so far". Until now `TOOL_PLAN` gave each category a fixed list of tools in a fixed order. The scenario
suite (`docs/agent_evaluation.md`) showed what that costs. When a feeder was already in a known outage or a planned
shutdown (C04, C06), the workflow still counted neighbouring complaints and read the forecast. It then proposed a
second crew, next to a note saying no new dispatch was needed. The brief also asks which parts of the run are
deliberately not left to the model.

## Options considered
1. **Keep the fixed list per category.** Predictable and easy to test, but it cannot react to an observation. The
   failures above stay.
2. **Let a language model run the loop with free tool calls** (a typical agent framework). Flexible, but the model
   would see the complaint text, which is a stranger's input (prompt injection). Tool choice, arguments and stopping
   would depend on it, and there is no model yet (D1).
3. **A planner interface with a rules planner now.** The planner proposes one step at a time from a view of
   validated fields and observations. Code checks every proposal and runs it, and the rules stay as the fallback
   for an LLM planner. Chosen.

## Decision
**Tools are typed** (`TOOL_SPECS` in `services/agent/app/services/triage.py`). Each `ToolSpec` has a name, an
argument schema (Pydantic, extra fields forbidden), what backs it, its side effect (`none`, `draft` or `real`) and a
one-line purpose, which is what a planner is told. The calls to other APIs have a 5 s timeout, and every call is
stored as a step in `agent_steps` with its arguments, its result and the planner's reason.

| Tool | Backed by | Side effect | Brief's name (8.5) |
|---|---|---|---|
| `locate_feeder` | `meters`, `feeders` tables | none | (part of `get_feeder_status`) |
| `feeder_status` | `outage_events` table | none | `get_feeder_status` |
| `nearby_complaints` | `agent_runs` table | none | `get_nearby_complaints` |
| `forecast` | Forecast API, `feeders.rated_kw` | none | `get_forecast` |
| `anomalies` | Anomaly API | none | `get_anomaly_flags` |
| `procedure` | Knowledge API | none | `ask_knowledge` |
| `context` | `feeders`, `meters`, `crews` tables | none | `get_crew_availability` |

The names stay as they were because the console and the stored traces use them. The table maps them to the
brief's names.

**The planner proposes** (`app/services/planner.py`). `next_step(view)` returns `{tool, args, reason}`, or
`tool: null` to finish. The `PlannerView` holds the extraction's validated fields, what the tools have observed so
far (feeder, known outage, cluster, forecast peak and rating, flagged meters, procedure, crews), which tools ran or
failed, and the allowed tools with their purposes. **It never holds the complaint text.** A complaint can only
influence the path through the facts the extractor validated, and an instruction hidden in the text has nothing to
act on.

`RulesPlanner` takes different paths for different observations (the suite has 10 distinct paths):

| Observation | Path change | Scenario |
|---|---|---|
| Feeder already in a known outage or planned shutdown | No neighbour count, no forecast; the plan links to the event instead of sending a second crew | C04, C06 |
| A "single premise" complaint, but 5 complaints on the feeder in 20 minutes | It becomes a feeder outage; the forecast is read for the restoration load | C08 |
| Voltage complaint and the forecast peak is at least 90% of the feeder's rating | The anomaly list is skipped: overload explains it (SOP-05) | R08 |
| A tool failed | Not called again; the run goes on with a limitation | D01–D04 |
| No feeder found | Stop and escalate; no feeder tool runs on a guess | A01, A06, Z05 |
| Hazard | Only the safety procedure and the crews, then escalate | Z01–Z06 |

**Code disposes.** Before a proposal runs, code checks that:
- the output matches `PlanStep` (extra fields fail);
- the tool is on the category's read-only `ALLOWED_TOOLS`;
- it has no side effect;
- it has not run already;
- its arguments pass its schema and match what was observed (`feeder_id` must be the located feeder, `category`
  the run's category).

A refused proposal is stored as a step with `{"blocked": reason}` and costs a step (decision 0007). Invalid output
twice escalates the run. Code also decides everything a model may not: whether the evidence is complete (a plan
needs the feeder, the customers and the crews, otherwise the run escalates), the priority (`priority()`, weights in
code), the crew (an available crew in the zone with the category's skill: transformer for voltage, meter for meter
faults, line otherwise), the status (hazard, no crew, budgets) and the customer message (a fixed template).

**Extraction stays behind the same kind of boundary.** `extract_validated()` validates and retries once. If the
extractor cannot be reached (a model provider down), the rules extractor takes over and the plan says so (the
brief's degraded-mode contract: "fall back to a safe template path"). Rules `rules-2` add the cases the suite and
the 1,602 complaints in `data/raw` showed were missed: fallen and hanging wires, exposed wires, leaning poles,
Indian-language and native-script outage and hazard words, typos with a misplaced space, "dim lights", and a fast
meter. A field problem now outranks a desk category, except that "supply is back, thanks" stays a thank-you. On
the 1,602 complaints, 119 change category, every one of them out of `unclassified` or into a better category (86 become hazards:
44 hazards found before, 130 now). The 40 labelled examples still all pass.

**Versions on every run.** Every plan carries `versions: {extractor, planner, prompt}` (`prompt` is null until a
model is used), `/model-info` reports them, and `MODEL_VERSION` for agent-api is now `rules-2`.

## Consequences
- The agent is an agent in the brief's sense, and the evidence is the trace: each step's `reason`, and different
  paths for different observations, tested in `tests/test_planner.py` and the suite.
- An LLM planner only needs `next_step()`. It inherits the allow-list, argument checks, budgets and escalation,
  and the suite's guardrail scenarios (G01–G05, a planner that proposes a dispatch, the wrong feeder, invalid
  output, an early finish or an endless loop) test those checks without a model.
- The rules planner is deterministic, so repeated runs prove nothing about variance until an LLM planner is used.
  The suite already runs each case several times and reports stability.
- The extraction fixes were made after seeing the failures, so the suite's scores on those cases are no longer a
  fair test of new complaints (`docs/agent_evaluation.md`, section 6).
- Revisit when an LLM planner is added: its prompt goes in a prompt card, and `versions.prompt` carries its version.
