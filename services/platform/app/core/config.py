from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All configuration comes from the environment (.env via Compose). No secrets in code."""

    model_config = SettingsConfigDict(env_file=None, extra="ignore")

    database_url: str = "postgresql://app_rw:app@localhost:5432/gridsense"
    jwt_secret: str = "dev-only-secret-override-with-JWT_SECRET-in-env"
    jwt_ttl_minutes: int = 480
    # username:role pairs; every demo user shares DEMO_PASSWORD. Replace with a users table later.
    demo_users: str = "operator:operator,engineer:engineer,planner:planner,admin:admin"
    demo_password: str = "gridsense"
    mlflow_tracking_uri: str | None = None
    # Internal addresses of the other services (status checks, model reload after a release).
    platform_url: str = "http://localhost:8000"
    anomaly_url: str = "http://anomaly-api:8000"
    forecast_url: str = "http://forecast-api:8000"
    knowledge_url: str = "http://knowledge-api:8000"
    agent_url: str = "http://agent-api:8000"

    def service_urls(self) -> dict[str, str]:
        return {"platform": self.platform_url, "anomaly": self.anomaly_url, "forecast": self.forecast_url,
                "knowledge": self.knowledge_url, "agent": self.agent_url}
    service_name: str = "platform"
    service_version: str = "0.1.0"
    git_sha: str = "dev"

    def users(self) -> dict[str, str]:
        pairs = (p.split(":", 1) for p in self.demo_users.split(",") if ":" in p)
        return {u.strip(): r.strip() for u, r in pairs}


@lru_cache
def get_settings() -> Settings:
    return Settings()
