"""One small client for a hosted language model, chosen by configuration only (decision record 0009).

    LLM_PROVIDER   gemini (Google AI Studio, default) or openai (any OpenAI-compatible /chat/completions endpoint)
    LLM_MODEL      e.g. gemini-3.1-flash-lite
    LLM_API_KEY    from .env, never in code or logs
    LLM_BASE_URL   optional: another endpoint for the provider (required for openai-compatible servers)
    LLM_THINKING   optional: Gemini thinking level (minimal, low, ...); empty leaves the model's default
    LLM_TIMEOUT_S  whole-call budget, default 4 s
    LLM_COOLDOWN_S how long to stay down after a 429, 5xx, network error or two timeouts in a row, default 15 s

complete_json(system, user, schema) returns the model's JSON object or raises ProviderDown. Everything that can go
wrong with a provider is ProviderDown, with a short reason that is safe to show: no key, a timeout, HTTP 429 or any
other HTTP error, the network, or a reply that is not the asked-for JSON. A caller therefore has one fallback branch.
After a 429, a 5xx, a network error or two timeouts in a row the client stays down for a cooldown (LLM_COOLDOWN_S,
or the provider's Retry-After) instead of making every request wait for the same failure. A single timeout only
makes that one answer fall back.

No SDK: httpx only, so the dependency is small and the same file can serve every service (the agent reuses it).
Tests use FakeLLM, or httpx.MockTransport through `transport=`; nothing here needs a key in CI.
"""
import json
import logging
import threading
import time
from collections.abc import Callable

import httpx

log = logging.getLogger("llm")
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta"
TIMEOUTS_BEFORE_COOLDOWN = 2         # consecutive timeouts that start a cooldown


class ProviderDown(Exception):
    """The model gave no usable answer. `reason` is short and contains no secret."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class LLMClient:
    def __init__(self, provider: str, model: str, api_key: str = "", base_url: str = "", thinking: str = "",
                 timeout_s: float = 4.0, cooldown_s: float = 15.0, max_output_tokens: int = 1024,
                 transport: httpx.BaseTransport | None = None):
        self.provider, self.model, self.thinking = provider.lower().strip(), model.strip(), thinking.strip()
        self._key = api_key.strip()
        self.base_url = (base_url or (GEMINI_URL if self.provider == "gemini" else "")).rstrip("/")
        self.timeout_s, self.cooldown_s, self.max_output_tokens = timeout_s, cooldown_s, max_output_tokens
        self._http = httpx.Client(timeout=httpx.Timeout(timeout_s, connect=min(timeout_s, 3.0)), transport=transport)
        self._down_until, self._down_reason, self._timeouts = 0.0, "", 0
        self._lock = threading.Lock()

    @property
    def name(self) -> str:
        return f"{self.provider}:{self.model}"

    @property
    def configured(self) -> bool:
        return bool(self._key and self.model and self.provider in ("gemini", "openai") and self.base_url)

    def status(self) -> dict:
        """For /model-info: what is configured and whether the client is in a cooldown (never the key)."""
        cooling = max(0.0, self._down_until - time.monotonic())
        return {"provider": self.provider, "model": self.model, "configured": self.configured,
                "timeout_s": self.timeout_s, "cooling_down_s": round(cooling), "last_failure": self._down_reason or None}

    def complete_json(self, system: str, user: str, schema: dict) -> dict:
        if not self.configured:
            raise ProviderDown("no API key" if not self._key else f"provider '{self.provider}' not configured")
        if time.monotonic() < self._down_until:
            raise ProviderDown(f"{self._down_reason}; waiting before the next try")
        try:
            if self.provider == "gemini":
                text = self._gemini(system, user, schema)
            else:
                text = self._openai(system, user, schema)
            self._timeouts = 0
        except httpx.TimeoutException:
            # One slow reply is common on a shared free tier: only that answer is quoted. Two in a row look like an
            # outage, so the cooldown starts.
            self._timeouts += 1
            if self._timeouts < TIMEOUTS_BEFORE_COOLDOWN:
                log.warning("language model %s timed out after %.1f s", self.name, self.timeout_s)
                raise ProviderDown("timeout")
            self._timeouts = 0
            self._cool("timeout")
        except httpx.HTTPStatusError as e:
            code = e.response.status_code
            self._cool("rate limited (HTTP 429)" if code == 429 else f"HTTP {code}", e.response.headers.get("retry-after"))
        except httpx.TransportError as e:
            self._cool(f"unreachable ({type(e).__name__})")
        except (ValueError, KeyError, AttributeError, TypeError):
            raise ProviderDown("invalid output (unreadable reply)")
        try:
            out = json.loads(text)
        except (TypeError, ValueError):
            raise ProviderDown("invalid output (not JSON)")
        if not isinstance(out, dict):
            raise ProviderDown("invalid output (not a JSON object)")
        return out

    def _cool(self, reason: str, retry_after: str | None = None):
        wait = self.cooldown_s
        if retry_after and retry_after.isdigit():
            wait = min(max(wait, float(retry_after)), 300.0)
        with self._lock:
            self._down_until, self._down_reason = time.monotonic() + wait, reason
        log.warning("language model %s down: %s (cooldown %.0f s)", self.name, reason, wait)
        raise ProviderDown(reason)

    def _gemini(self, system: str, user: str, schema: dict) -> str | None:
        config = {"temperature": 0, "responseMimeType": "application/json", "responseJsonSchema": schema,
                  "maxOutputTokens": self.max_output_tokens}
        if self.thinking:
            config["thinkingConfig"] = {"thinkingLevel": self.thinking}
        r = self._http.post(f"{self.base_url}/models/{self.model}:generateContent",
                            headers={"x-goog-api-key": self._key},          # a header, so the key is never in a URL
                            json={"systemInstruction": {"parts": [{"text": system}]},
                                  "contents": [{"role": "user", "parts": [{"text": user}]}],
                                  "generationConfig": config})
        r.raise_for_status()
        body = r.json()
        cands = body.get("candidates") or []
        if not cands or cands[0].get("finishReason") not in (None, "STOP"):
            why = cands[0].get("finishReason") if cands else (body.get("promptFeedback") or {}).get("blockReason")
            raise ProviderDown(f"invalid output (finish reason {why or 'none'})")
        return "".join(p.get("text", "") for p in cands[0].get("content", {}).get("parts", []) if not p.get("thought"))

    def _openai(self, system: str, user: str, schema: dict) -> str | None:
        r = self._http.post(f"{self.base_url}/chat/completions", headers={"Authorization": f"Bearer {self._key}"},
                            json={"model": self.model, "temperature": 0, "max_tokens": self.max_output_tokens,
                                  "response_format": {"type": "json_object"},
                                  "messages": [{"role": "system", "content": system + "\nReply with one JSON object "
                                                "matching this JSON schema: " + json.dumps(schema)},
                                               {"role": "user", "content": user}]})
        r.raise_for_status()
        choices = r.json().get("choices") or []
        if not choices or choices[0].get("finish_reason") not in (None, "stop"):
            raise ProviderDown("invalid output (no complete choice)")
        return choices[0].get("message", {}).get("content")


class FakeLLM:
    """Stands in for LLMClient in tests and CI: `reply` is a dict, a function of (system, user), or an exception."""

    def __init__(self, reply: dict | Callable[[str, str], dict] | Exception, model: str = "fake"):
        self.reply, self.provider, self.model, self.calls = reply, "fake", model, []

    name = property(lambda self: f"fake:{self.model}")
    configured = True

    def status(self) -> dict:
        return {"provider": "fake", "model": self.model, "configured": True}

    def complete_json(self, system: str, user: str, schema: dict) -> dict:
        self.calls.append((system, user))
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply(system, user) if callable(self.reply) else self.reply


def from_settings(s) -> LLMClient:
    return LLMClient(s.llm_provider, s.llm_model, s.llm_api_key, s.llm_base_url, s.llm_thinking, s.llm_timeout_s,
                     s.llm_cooldown_s)
