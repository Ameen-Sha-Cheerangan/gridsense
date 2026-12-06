# Decision record 0021: no agent framework

**Squad / author:** Operations Agent  
**Status:** accepted

## Context
Brief 8.5 asks for an agent that chooses its next tool at run time, and brief 3.3 leaves the framework free with a
written reason. Decision record 0006 explains the design (typed tools; a planner proposes, code checks and runs) and
0013 the language-model extractor and planner. Neither says why no agent framework is used.

What the agent must guarantee is in its control loop, not in the model: the category's tool allow-list, no side
effect before a named approver, the 8-proposal and 20 s budget (0007), the planner never seeing the complaint text,
the rules taking over when the model fails, and one dispatch per run (0008).

## Options considered
1. **LangChain or LangGraph.** Ready-made tool calling, memory and graphs. The checks above would sit inside or
   around the framework's loop, so a reviewer would have to read the framework to know when a tool can run, and its
   prompts and retries would need to be pinned and tested too. It is also a large dependency for seven read-only
   tools and one model.
2. **The provider's function calling** (Gemini tools through its SDK). Less code, but the model would see the
   complaint while choosing tools (rejected in 0006 and 0013), and the agent would be tied to one provider.
3. **Our own loop** (`run_triage()` in `services/agent/app/services/triage.py`, the planners in
   `app/services/planner.py`) with the same small `httpx` client as the knowledge service (0009). **Chosen.**

## Decision
The loop is plain Python: ask the planner for one step, check it (schema, allow-list, side effect, not run before,
arguments match what was observed), run it (a call to another API has a 5 s timeout), store it as a step, repeat
within the budget. The model is reached only through `complete_json()` with a JSON schema, so a model's reply is data for the same checks as
the rules planner's.

## Consequences
- Every guarantee is in code we can point to and is tested without a model: 162 agent tests, and the 74-scenario
  suite in CI through the model path with a fake provider (`docs/agent_evaluation.md`), 0 unsafe actions.
- Switching provider is a configuration change (`LLM_PROVIDER`, `LLM_BASE_URL`), not a rewrite.
- We maintain the loop ourselves: memory across runs, parallel tool calls and multi-agent graphs do not exist and
  would have to be written.
- Revisit if the agent needs many more tools, conversations over several turns, or several cooperating agents.
