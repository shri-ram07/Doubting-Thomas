"""Operations data reads (plant_ops). Called by workflows (W4) only — never by an agent."""

from __future__ import annotations

from datetime import date

from google.cloud import bigquery

from app.config import get_settings
from evidence.bq import dataset_path, run_query, validate_id

COMPLAINT_IDS_CAP = 50


def complaints_query(product_id: str, start: date, end: date) -> tuple[str, list]:
    validate_id(product_id, "product_id")
    sql = f"""
        SELECT COUNT(*) AS complaints,
               ARRAY_AGG(record_id ORDER BY record_id LIMIT {COMPLAINT_IDS_CAP}) AS record_ids
        FROM `{dataset_path(get_settings().bq_dataset_ops)}.complaints`
        WHERE product_id = @product_id
          AND DATE(received_at) >= @start_date AND DATE(received_at) < @end_date
    """
    params = [
        bigquery.ScalarQueryParameter("product_id", "STRING", product_id),
        bigquery.ScalarQueryParameter("start_date", "DATE", start),
        bigquery.ScalarQueryParameter("end_date", "DATE", end),
    ]
    return sql, params


def units_query(product_id: str, start: date, end: date) -> tuple[str, list]:
    """Units shipped in [start, end), prorating monthly rows by day overlap."""
    validate_id(product_id, "product_id")
    sql = f"""
        SELECT COALESCE(SUM(
            units_shipped
            * DATE_DIFF(LEAST(DATE_ADD(month, INTERVAL 1 MONTH), @end_date),
                        GREATEST(month, @start_date), DAY)
            / DATE_DIFF(DATE_ADD(month, INTERVAL 1 MONTH), month, DAY)
        ), 0) AS units
        FROM `{dataset_path(get_settings().bq_dataset_ops)}.production_units`
        WHERE product_id = @product_id
          AND month < @end_date
          AND DATE_ADD(month, INTERVAL 1 MONTH) > @start_date
    """
    params = [
        bigquery.ScalarQueryParameter("product_id", "STRING", product_id),
        bigquery.ScalarQueryParameter("start_date", "DATE", start),
        bigquery.ScalarQueryParameter("end_date", "DATE", end),
    ]
    return sql, params


async def complaint_rate(product_id: str, start: date, end: date) -> dict:
    """Complaint rate per 10k shipped units over [start, end)."""
    complaints_sql, complaints_params = complaints_query(product_id, start, end)
    units_sql, units_params = units_query(product_id, start, end)
    complaint_rows = await run_query(complaints_sql, complaints_params)
    unit_rows = await run_query(units_sql, units_params)
    complaints = int(complaint_rows[0]["complaints"])
    record_ids = list(complaint_rows[0]["record_ids"] or [])
    units = int(round(float(unit_rows[0]["units"])))
    rate = complaints / units * 10_000 if units else 0.0
    return {
        "complaints": complaints,
        "units": units,
        "rate_per_10k": rate,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "complaint_record_ids": record_ids[:COMPLAINT_IDS_CAP],
    }
