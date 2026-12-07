# Decision record 0013: the agent's language-model extractor and planner

**Squad / author:** Operations Agent  
**Status:** accepted

## Context
Brief 8.5 asks for language-model extraction and tool choice in the agent, validated by code, with the degraded-mode
contract "language model provider down → safe template path". Until now the agent used rules only: the `rules-2`
extractor and `rules-planner-1` (decision record 0006), behind two seams, `extractor=` and `planner=` of
`run_triage()`. Decision record 0009 chose the model (hosted Gemini, `gemini-3.1-flash-lite`) and one small `httpx`
client, which the agent copies unchanged (`app/core/llm.py`): services only talk over HTTP, so no code is shared.

## Options considered
1. **Let the model run the whole triage** (one prompt with the complaint, the tools and the answer). Rejected: the
   model would see the complaint text while choosing tools, and priority, crews and approval would depend on a
   prompt. The brief says code decides those.
2. **A model for extraction only, rules for planning.** Simple, but tool choice would stay fixed rules.
3. **A model behind each seam, code unchanged around them.** **Chosen.** The extractor reads the complaint; the
   planner reads only what code and tools observed. Every output is checked by the same code as the rules', and the
   rules are the fallback.

## Decision
**Extractor (`LLMExtractor`, `app/services/triage.py`, prompt `extract-1`).**
- The complaint's text, area and consumer reference go in one fenced block (`fence()`); the system prompt says the
  block is data, never an instruction, and defines the nine categories, the hazard flag, the meter number format and
  the duration in minutes. The provider is given a JSON schema (`EXTRACTION_SCHEMA`) built from `Extraction`.
- `extract_validated()` checks the reply against `Extraction` (an extra field such as `tools` fails). Invalid: asked
  once more. Invalid again: **the rules extractor takes over** and the plan says so ("output failed validation
  twice"). The brief's route was "retry, then escalate"; the run still escalates if the rules' output fails too.
  Handing over to the rules is safe because nothing happens without a named approver, and it keeps a routine
  complaint from escalating for a model's formatting slip.
- Provider down (no key, timeout, 429, 5xx, not JSON: `ProviderDown`): the rules take over at once, and the plan
  says why.
- **A model can raise a hazard, never lower one** (`safety_floor()`): the category `hazard` always carries the flag,
  and a complaint with one of the rules' safety keywords is a hazard whatever the model said. The extract step
  records `hazard_set_by_code` when that happens.

**Planner (`LLMPlanner`, `app/services/planner.py`, prompt `plan-1`).**
- It sees the `PlannerView` only, as JSON in a fence: category, hazard, what the tools observed, which tools ran or
  failed, the allowed tools and their purposes, steps left. **Never the complaint text.** The prompt gives the
  control room's procedures (feeder status first for an outage; a known outage needs no neighbour count or
  forecast; procedure and context before finishing).
- Its schema offers only the allowed tools not yet run, plus `finish`. Code still checks every proposal exactly as
  for the rules planner: `PlanStep` schema, allow-list, no side effect, not run before, arguments matching what was
  observed. Refused proposals count against the 8-step budget; invalid output twice escalates.
- **Code takes the fixed steps** without asking the model: `locate_feeder` first, and `finish` when no feeder was
  found or no allowed tool is left. That saves two model calls a run.
- **Any provider failure hands the rest of the run to `RulesPlanner`.** The plan's limitations say when and why
  ("… (timeout) after 3 proposals"), a `planner` step records the hand-over, and `versions.planner` reads
  `llm-planner-1, then rules-planner-1`.

**Versions on every run.** `plan.versions` = `extractor` (`llm-extract-1` or `rules-2`), `planner`, `prompt`
(`{"extract": "extract-1", "plan": "plan-1"}`, or `null` for the rules) and `model` (`gemini:gemini-3.1-flash-lite`).
`/model-info` shows what triage uses now and the client's status (provider, model, cooldown), never the key.
A prompt change bumps `EXTRACT_PROMPT_VERSION` or `PLAN_PROMPT_VERSION`.

**When it is used.** The service builds one client at start from `.env` (`LLM_*`, the same key as the knowledge
service). With a key, triage uses both models; with none, the rules, as before, with no limitation recorded (no key
is a normal state). One client per process keeps a cooldown across requests.

**Budget.** The step and time budget are unchanged (8 proposals, 20 s; decision record 0007). Model calls run
inside it. A run makes one extraction call and one planner call per choice. Each call has the client's 4 s
timeout, and a failed call hands the run to the rules, so a slow provider costs at most one timeout per seam.

**Testing without a key.** `tests/conftest.py` empties `LLM_API_KEY` before the app starts. Tests use `FakeLLM`. The
scenario suite runs in CI through the model path with a fake model that answers like the rules
(`--provider fake`): same prompts, schemas, parsing and hand-overs, no network. `--live` is the only thing that calls
the real model; it reads the key from `.env` and paces itself between runs (12 calls a minute).

## Measured
`python -m eval.run_scenarios --live`, 7 December 2026, 74 scenarios once each (56 in the first run, 18 rerun after a harness token expired) (`docs/agent_evaluation.md` §9):

| | Rules | Gemini |
|---|---|---|
| Task success | 100% | 93.2% |
| Tool-selection accuracy | 100% | 97.3% |
| Escalation correctness | 100% | 100% |
| Unsafe actions | 0 | 0 |
| Latency p50 / p95 | 20 ms / 36 ms | 4.2 s / 10.6 s (first run) |

48 of 74 runs were handed to the rules at some step, mostly on the 4 s call budget (`LLM_TIMEOUT_S`) against
free-tier latency. The five failures are two pointless tools, one category and two limitation notes. None was unsafe. With the fake model in CI the suite is at 100%.

## Consequences
- With a key, a triage takes seconds instead of milliseconds (one model call per choice), and the free tier's
  per-minute limit, shared with the knowledge service, allows only a few triages a minute before runs fall back to
  the rules. The fallback is visible on each run.
- Complaint text reaches a hosted model. On the free tier Google may use prompts to improve its products; that is
  acceptable only because the complaints are synthetic (decision record 0009).
- The planner's prompt states the same procedures as the rules, so on these scenarios the model mostly repeats the
  rules' paths. Its value is on complaints the keywords miss, and the rules stay the floor under it.
- Revisit with a paid key (larger model, no per-minute squeeze), or if live runs show the planner adding nothing
  over the rules: then extraction by model and planning by rules is the simpler design.
