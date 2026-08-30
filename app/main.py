"""FastAPI app factory: logging, tracing, auth deps, router wiring."""

from __future__ import annotations

import json
import logging

from fastapi import FastAPI

from app.config import get_settings


class JsonFormatter(logging.Formatter):
    """One JSON object per line; Cloud Logging parses it automatically."""

    _CONTEXT_KEYS = ("job", "incident_id", "action_id", "claim_id")

    def format(self, record: logging.LogRecord) -> str:
        entry: dict = {
            "severity": record.levelname,
            "message": record.getMessage(),
            "logger": record.name,
        }
        for key in self._CONTEXT_KEYS:
            value = getattr(record, key, None)
            if value is not None:
                entry[key] = value
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry)


def setup_logging() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(logging.INFO)


def create_app() -> FastAPI:
    setup_logging()
    settings = get_settings()
    if settings.enable_tracing:
        from infra.tracing import setup_tracing

        setup_tracing(settings.google_cloud_project)
    application = FastAPI(title="Doubting Thomas")

    from fastapi import Depends

    from app.demo import router as demo_router
    from app.jobs import router as jobs_router
    from app.ui import require_ui_auth, router as ui_router

    application.include_router(jobs_router)
    # Demo controls sit behind the same login as the UI; they 404 unless DEMO_MODE.
    application.include_router(demo_router, dependencies=[Depends(require_ui_auth)])
    application.include_router(ui_router)
    return application


app = create_app()
