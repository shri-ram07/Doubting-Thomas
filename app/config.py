"""Single source of environment configuration (pydantic-settings)."""

from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # GCP
    google_cloud_project: str = ""
    google_cloud_location: str = "us-central1"
    # Vertex location used for genai model calls only (infra like Cloud Tasks always
    # uses google_cloud_location). Separate because a model id can require a
    # different Vertex location than the region holding the rest of the infra.
    google_cloud_model_location: str = "us-central1"
    google_genai_use_vertexai: bool = True
    service_url: str = "http://localhost:8080"

    # Models (verify exact ids in the project before the demo)
    model_planner: str = "gemini-3.5-flash"
    model_investigator: str = "gemini-3.5-flash"
    model_adjudicator: str = "gemini-3.5-flash"
    model_judge: str = "gemini-3.5-flash"
    model_embedding: str = "gemini-embedding-001"

    # BigQuery datasets (simulated enterprise systems)
    bq_dataset_lms: str = "plant_lms"
    bq_dataset_docs: str = "plant_docs"
    bq_dataset_ops: str = "plant_ops"

    # Jobs / Cloud Tasks
    sync_jobs: bool = False
    demo_mode: bool = False
    tasks_queue: str = "thomas-jobs"
    tasks_service_account: str = ""  # SA email used for OIDC tokens on tasks
    job_secret: str = ""  # X-Job-Secret fallback auth for job routes
    run_stale_after_s: int = 600

    # Agent runtime
    agent_timeout_s: int = 120

    # Effectiveness policy
    min_improvement: float = 0.3
    min_units: int = 1000
    baseline_days: int = 90

    # Recurrence
    similarity_threshold: float = 0.80

    # UI auth (enabled when both are set)
    ui_user: str = ""
    ui_password: str = ""

    # Notifications
    slack_webhook_url: str = ""

    # Observability
    enable_tracing: bool = False

    # Demo clock override (ISO-8601); empty = real time
    demo_now: str = ""


@lru_cache
def get_settings() -> Settings:
    return Settings()
