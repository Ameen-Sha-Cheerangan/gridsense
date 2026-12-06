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
    docs_dir: str = "/docs"           # PDFs to index (mounted read-only from data/raw/documents)
    # Language model for grounded answers (app/core/llm.py, decision record 0009). No key: answers quote passages.
    llm_provider: str = "gemini"
    llm_model: str = "gemini-3.1-flash-lite"
    llm_api_key: str = ""
    llm_base_url: str = ""
    llm_thinking: str = "minimal"
    llm_timeout_s: float = 4.0        # under the agent's 5 s tool timeout, so a slow model never times the agent out
    llm_cooldown_s: float = 15.0      # after a 429, 5xx, network error or 2 timeouts in a row: quote at once

    @field_validator("llm_provider", "llm_model", mode="before")
    @classmethod
    def _empty_is_default(cls, v, info):
        """LLM_PROVIDER= or LLM_MODEL= left empty in .env (as in .env.example) means the default."""
        return v if (v or "").strip() else cls.model_fields[info.field_name].default


@lru_cache
def get_settings() -> Settings:
    return Settings()
