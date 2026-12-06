from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All configuration comes from the environment (.env via Compose). No secrets in code."""

    model_config = SettingsConfigDict(env_file=None, extra="ignore", protected_namespaces=())

    database_url: str = "postgresql://app_rw:app@localhost:5432/gridsense"
    jwt_secret: str = "dev-only-secret-override-with-JWT_SECRET-in-env"
    service_name: str = "template"
    service_version: str = "0.1.0"
    model_version: str = "stub-0"     # bump whenever the model, index or prompt changes (provenance rule)
    git_sha: str = "dev"
    # Other squads' APIs, called as tools over HTTP (Compose service names)
    forecast_url: str = "http://forecast-api:8000"
    anomaly_url: str = "http://anomaly-api:8000"
    knowledge_url: str = "http://knowledge-api:8000"
    # Language model for extraction and planning (app/core/llm.py, decision records 0009 and 0013). The same key and
    # settings as the knowledge service. No key: the rules extractor and planner, as before.
    llm_provider: str = "gemini"
    llm_model: str = "gemini-3.1-flash-lite"
    llm_api_key: str = ""
    llm_base_url: str = ""
    llm_thinking: str = "minimal"
    llm_timeout_s: float = 4.0        # per model call; a failure hands the rest of the run to the rules
    llm_cooldown_s: float = 15.0      # after a 429, 5xx, network error or 2 timeouts in a row: rules at once
    # Per-user rate limits, calls a minute (app/core/ratelimit.py, decision record 0015)
    rate_limit_triage_per_min: int = 10
    rate_limit_approve_per_min: int = 30

    @field_validator("llm_provider", "llm_model", mode="before")
    @classmethod
    def _empty_is_default(cls, v, info):
        """LLM_PROVIDER= or LLM_MODEL= left empty in .env (as in .env.example) means the default."""
        return v if (v or "").strip() else cls.model_fields[info.field_name].default


@lru_cache
def get_settings() -> Settings:
    return Settings()
