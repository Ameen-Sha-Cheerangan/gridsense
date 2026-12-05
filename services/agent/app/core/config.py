from functools import lru_cache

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


@lru_cache
def get_settings() -> Settings:
    return Settings()
