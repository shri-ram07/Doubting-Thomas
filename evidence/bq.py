"""Shared BigQuery client and query runner. All evidence reads go through here.

Rules (blueprint §6.3): parameterized SQL only, row caps, ids validated,
every row carries record_id. Table paths come from trusted config, never
from model input.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

from google.cloud import bigquery

from app.config import get_settings

MAX_ROWS = 200
MAX_PERSON_IDS = 100

_ID_RE = re.compile(r"^[A-Z0-9-]{2,32}$")
_REVISION_RE = re.compile(r"^[A-Z0-9]{1,8}$")
_SHIFT_RE = re.compile(r"^[a-z_]{2,16}$")

_client: bigquery.Client | None = None


def client() -> bigquery.Client:
    global _client
    if _client is None:
        settings = get_settings()
        _client = bigquery.Client(project=settings.google_cloud_project or None)
    return _client


def validate_id(value: str, field: str) -> str:
    if not _ID_RE.match(value):
        raise ValueError(f"invalid {field}: {value!r} (expected {_ID_RE.pattern})")
    return value


def validate_revision(value: str, field: str = "revision") -> str:
    if not _REVISION_RE.match(value):
        raise ValueError(f"invalid {field}: {value!r} (expected {_REVISION_RE.pattern})")
    return value


def validate_shift(value: str) -> str:
    if not _SHIFT_RE.match(value):
        raise ValueError(f"invalid shift: {value!r} (expected {_SHIFT_RE.pattern})")
    return value


def dataset_path(dataset: str) -> str:
    settings = get_settings()
    project = settings.google_cloud_project
    return f"{project}.{dataset}" if project else dataset


def run_query_sync(
    sql: str, params: list[bigquery.ScalarQueryParameter | bigquery.ArrayQueryParameter]
) -> list[dict[str, Any]]:
    job = client().query(sql, job_config=bigquery.QueryJobConfig(query_parameters=params))
    return [dict(row) for _, row in zip(range(MAX_ROWS), job.result())]


async def run_query(
    sql: str, params: list[bigquery.ScalarQueryParameter | bigquery.ArrayQueryParameter]
) -> list[dict[str, Any]]:
    return await asyncio.to_thread(run_query_sync, sql, params)
