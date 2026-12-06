# Decision record 0009: the language model (hosted Gemini, behind one small client)

**Squad / author:** Knowledge Assistant (the operations agent will reuse the same client)  
**Status:** accepted

## Context
Brief 8.4 asks for answers generated from retrieved passages with every claim cited. Brief 8.5 asks for language-model
extraction and planning in the agent, and gives the degraded-mode contract: "language model provider down → safe
template path". Until now the knowledge service quoted the best passage and the agent used rules only. `LLM_API_KEY`
was in `.env.example`, unused.

The stack must keep running with no key at all (CI, a fresh clone, an outage), and the free tier of any provider
comes with rate limits and slow moments.

## Options considered
1. **A local model** (for example a small open model run on CPU next to the services). No data leaves the machine
   and nothing is rate limited, but on the team's CPU-only machines it was too slow for an interactive answer, and a
   model large enough to follow a grounding prompt makes the image several GB. Rejected for speed.
2. **A hosted model through its vendor SDK.** Quick to start, but each SDK is a large dependency with its own retry
   and error types, and changing provider means changing code.
3. **A hosted model through one small `httpx` client** (`services/knowledge/app/core/llm.py`). Provider, model and key
   come from configuration (`LLM_PROVIDER`, `LLM_MODEL`, `LLM_API_KEY`, plus `LLM_BASE_URL`, `LLM_THINKING`,
   `LLM_TIMEOUT_S`, `LLM_COOLDOWN_S`). Two request formats: Gemini's `generateContent` and the OpenAI-compatible
   `/chat/completions` used by most other providers and by local servers. **Chosen.**

**Which provider and model.** Google AI Studio's Gemini API: a free key, JSON output constrained by a JSON schema
(`responseJsonSchema`), and a "Flash" family meant for low latency. Models the key could reach were probed on
6 December 2026 with the real prompt (one dev question, a few calls each):

| Model | Result |
|---|---|
| `gemini-2.5-flash` | 404: no longer available to new keys |
| `gemini-3.8-flash`, `gemini-3.5-flash` | no answer within 30 s on the free tier ("minimal" thinking not supported by 3.8) |
| `gemini-flash-lite-latest`, `gemini-3.5-flash-lite` | 503 "high demand" at first, about 2 s later |
| `gemini-3-flash-preview` | about 2.4 s; a preview model |
| **`gemini-3.1-flash-lite`**, thinking `minimal` | **about 1.5 s warm, 4.5 s cold; valid JSON every time** |

**`gemini-3.1-flash-lite`** is the default: a stable (not preview) Flash model, the fastest that answered reliably.
Another model is a change to `LLM_MODEL` in `.env`.

## Decision
- **One client, every failure the same.** `complete_json(system, user, schema)` returns a JSON object or raises
  `ProviderDown` with a short reason that contains no secret: `no API key`, `timeout`, `rate limited (HTTP 429)`,
  `HTTP 503` (or any other status), `unreachable`, or `invalid output` (not JSON, wrong schema, a safety stop). The
  caller has one fallback branch. In the knowledge service that branch quotes the best verified passage and says
  so: `generation.mode` is `quote`, `generation.fallback` holds the reason, and `reason` reads "Language model
  unavailable (timeout): this answer quotes the best matching passage."
- **Budget.** `LLM_TIMEOUT_S` is 4 s for the whole call. The agent asks the knowledge service with a 5 s tool
  timeout (decision record 0007), so a slow model makes the answer a quote, never an agent timeout. Measured: model
  answers p50 1.0 s, p95 2.1 s.
- **Cooldown.** After a 429, a 5xx, a network error or **two timeouts in a row**, the client stays down for
  `LLM_COOLDOWN_S` (15 s, or the provider's `Retry-After`, at most 5 minutes) and answers quote at once meanwhile.
  A single timeout only affects its own answer. The first version cooled down for 30 s after any timeout. On the
  dev questions, one slow reply then turned the next six answers into quotes. The rule was changed on that evidence.
- **The key** lives only in `.env` (passed to the container by Compose), goes in a request header (`x-goog-api-key`,
  never the URL, so it is not in access logs), and is never logged or returned. `/model-info` shows the provider,
  model, whether a key is configured, the timeout and any cooldown, never the key (tested).
- **No key is a normal state.** CI and every test use `FakeLLM` or `httpx.MockTransport`. `tests/conftest.py`
  empties `LLM_API_KEY` before the app starts, so no test can reach a provider. The integration stack in CI has no
  key and answers by quoting. `python -m eval.run_eval --live` is the only thing that calls the real model; it reads
  the key from `.env` itself.

**Privacy of the free tier.** On the unpaid tier, the Gemini API terms allow Google to use prompts and responses to
improve its products, and human reviewers may read them. That is acceptable here only because everything sent is
synthetic: the procedures are fictional training documents and the questions are written by the team
(`data/DATA_CARD.md`). The prompt carries the question and at most five passages, never meter data, customer
details or tokens. A real utility would need the paid tier or Vertex AI (no training on prompts), or the local
option once hardware allows. That is a configuration change plus a new key.

**Limits observed** (free tier, 6 December 2026): occasional 503 "high demand" and timeouts. In two full evaluation
runs, 6 and 8 of about 70 model calls fell back to quoting (timeouts in one run, mostly 503s in the other). The
evaluation paces itself to 12 calls a minute to stay under the free tier's per-minute limit. Daily limits make the
free tier unfit for a real control room's volume. It is enough for this project and its demo.

## Consequences
- Answers improve with a key (decision record 0012 has the measured comparison) and degrade, visibly, to the
  quoting service that existed before. A reviewer can switch the model off by emptying `LLM_API_KEY`.
- Some answers in any session will be quotes because the free tier was slow. `generation.fallback` says which,
  and `/model-info` shows a cooldown in progress.
- Each answer that uses the model takes about a second longer, and the agent's procedure lookup with it, within the
  agent's budget. The agent only reads the citation, so it could ask for a quote-only answer later; that is the
  agent bundle's choice.
- The agent's language-model path (plan item A7) copies `app/core/llm.py` unchanged. Only the prompt, the schema and
  what counts as a safe fallback (the rules extractor and planner) are its own.
- Revisit if the free tier's limits or terms change, if a paid key becomes available (then a larger Flash model may
  be worth its latency), or if local inference becomes fast enough.
