"""Documents investigator tools: read-only reads of the plant_docs dataset."""

from __future__ import annotations

from google.cloud import bigquery

from app.config import get_settings
from evidence.bq import MAX_ROWS, dataset_path, run_query, validate_id, validate_revision

BODY_TEXT_CAP = 8000


def get_sop_revisions_query(sop_id: str) -> tuple[str, list]:
    validate_id(sop_id, "sop_id")
    sql = f"""
        SELECT record_id, sop_id, revision, effective_date, change_notes
        FROM `{dataset_path(get_settings().bq_dataset_docs)}.sop_revisions`
        WHERE sop_id = @sop_id
        ORDER BY effective_date
        LIMIT {MAX_ROWS}
    """
    params = [bigquery.ScalarQueryParameter("sop_id", "STRING", sop_id)]
    return sql, params


def get_sop_revision_text_query(sop_id: str, revision: str) -> tuple[str, list]:
    validate_id(sop_id, "sop_id")
    validate_revision(revision)
    sql = f"""
        SELECT record_id, sop_id, revision, effective_date, change_notes,
               SUBSTR(body_text, 1, {BODY_TEXT_CAP}) AS body_text
        FROM `{dataset_path(get_settings().bq_dataset_docs)}.sop_revisions`
        WHERE sop_id = @sop_id AND revision = @revision
        LIMIT 1
    """
    params = [
        bigquery.ScalarQueryParameter("sop_id", "STRING", sop_id),
        bigquery.ScalarQueryParameter("revision", "STRING", revision),
    ]
    return sql, params


async def get_sop_revisions(sop_id: str) -> list[dict]:
    """All revisions of one SOP: metadata only (no body text), oldest first."""
    sql, params = get_sop_revisions_query(sop_id)
    return await run_query(sql, params)


async def get_sop_revision_text(sop_id: str, revision: str) -> dict | None:
    """One revision's metadata plus its body text (capped at 8000 chars)."""
    sql, params = get_sop_revision_text_query(sop_id, revision)
    rows = await run_query(sql, params)
    return rows[0] if rows else None
