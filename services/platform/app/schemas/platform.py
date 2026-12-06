"""Request and response contracts, matching contracts/api/platform.yaml (fields beyond it are additive)."""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

Role = Literal["operator", "engineer", "planner", "admin"]


class Login(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


class User(BaseModel):
    username: str
    role: Role


class PipelineRun(BaseModel):
    run_id: str
    status: str
    started: datetime
    finished: datetime | None = None
    rows_in: int | None = None
    rows_quarantined: int | None = None
    quarantine_rate: float | None = Field(None, description="rows_quarantined / rows_in")


class PipelineStatus(BaseModel):
    runs: list[PipelineRun]
    quarantine_by_reason: dict[str, int] = {}
    freshness: dict[str, datetime | None] = Field(default_factory=dict, description="latest ts_start per table")


class DriftItem(BaseModel):
    model: str
    feature: str
    psi: float
    ks: float | None = Field(None, description="Kolmogorov-Smirnov statistic D = max |F_ref - F_cur|")
    status: Literal["stable", "moderate", "major", "no_data"]
    reference_period: str
    current_period: str


class DriftReport(BaseModel):
    items: list[DriftItem]


class ModelEntry(BaseModel):
    name: str
    champion: str | None = None
    challenger: str | None = None
    metric: float | None = Field(None, description="champion's value of its gate metric")
    metric_name: str | None = None
    gate: str | None = Field(None, description="promotion rule")
    champion_standin: bool | None = Field(None, description="the champion is a stand-in that needs no training")


class ModelList(BaseModel):
    models: list[ModelEntry]
    source: str = Field(description="'mlflow' or 'unavailable'")


class ServiceState(BaseModel):
    service: str
    status: Literal["up", "degraded", "down"]
    latency_ms: float | None = None
    version: str | None = None
    git_sha: str | None = None
    model: str | None = None
    error: str | None = None


class ServiceStatus(BaseModel):
    overall: Literal["healthy", "degraded", "down"]
    services: list[ServiceState]


class Release(BaseModel):
    model: str
    action: str
    from_version: str | None = None
    to_version: str | None = None
    decided_by: str
    reason: str | None = None
    detail: dict | None = None
    ts: datetime


class ReleaseList(BaseModel):
    items: list[Release]
