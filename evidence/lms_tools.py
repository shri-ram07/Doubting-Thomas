"""Training investigator tools: read-only reads of the plant_lms dataset."""

from __future__ import annotations

from google.cloud import bigquery

from app.config import get_settings
from evidence.bq import (
    MAX_PERSON_IDS,
    MAX_ROWS,
    dataset_path,
    run_query,
    validate_id,
)


def list_personnel_query(line_id: str, shift: str) -> tuple[str, list]:
    from evidence.bq import validate_shift

    validate_id(line_id, "line_id")
    validate_shift(shift)
    sql = f"""
        SELECT record_id, person_id, name, line_id, shift, role, active
        FROM `{dataset_path(get_settings().bq_dataset_lms)}.personnel`
        WHERE line_id = @line_id AND shift = @shift
        ORDER BY person_id
        LIMIT {MAX_ROWS}
    """
    params = [
        bigquery.ScalarQueryParameter("line_id", "STRING", line_id),
        bigquery.ScalarQueryParameter("shift", "STRING", shift),
    ]
    return sql, params


def get_training_records_query(person_ids: list[str], sop_id: str) -> tuple[str, list]:
    if len(person_ids) > MAX_PERSON_IDS:
        raise ValueError(f"person_ids exceeds cap of {MAX_PERSON_IDS} ({len(person_ids)})")
    for pid in person_ids:
        validate_id(pid, "person_id")
    validate_id(sop_id, "sop_id")
    sql = f"""
        SELECT record_id, person_id, sop_id, sop_revision, completed_at, method
        FROM `{dataset_path(get_settings().bq_dataset_lms)}.training_records`
        WHERE person_id IN UNNEST(@person_ids) AND sop_id = @sop_id
        ORDER BY completed_at DESC
        LIMIT {MAX_ROWS}
    """
    params = [
        bigquery.ArrayQueryParameter("person_ids", "STRING", person_ids),
        bigquery.ScalarQueryParameter("sop_id", "STRING", sop_id),
    ]
    return sql, params


async def list_personnel(line_id: str, shift: str) -> list[dict]:
    """People assigned to a production line and shift, from the LMS roster."""
    sql, params = list_personnel_query(line_id, shift)
    return await run_query(sql, params)


async def get_training_records(person_ids: list[str], sop_id: str) -> list[dict]:
    """Training completion records for the given people on one SOP (max 100 people)."""
    sql, params = get_training_records_query(person_ids, sop_id)
    return await run_query(sql, params)
