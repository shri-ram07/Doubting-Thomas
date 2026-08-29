from __future__ import annotations

from datetime import date

import pytest

from evidence.docs_tools import get_sop_revision_text_query, get_sop_revisions_query
from evidence.lms_tools import get_training_records_query, list_personnel_query
from evidence.ops_tools import complaints_query, units_query


def params_by_name(params) -> dict:
    return {p.name: p for p in params}


def test_list_personnel_query_shape():
    sql, params = list_personnel_query("L3", "night")
    assert "WHERE line_id = @line_id AND shift = @shift" in sql
    assert "LIMIT 200" in sql
    assert "record_id" in sql
    by_name = params_by_name(params)
    assert by_name["line_id"].value == "L3"
    assert by_name["shift"].value == "night"


def test_list_personnel_rejects_bad_ids():
    with pytest.raises(ValueError):
        list_personnel_query("L3; DROP TABLE", "night")
    with pytest.raises(ValueError):
        list_personnel_query("L3", "night' OR 1=1")


def test_training_records_query_shape():
    sql, params = get_training_records_query(["OP-301", "OP-302"], "SOP-117")
    assert "person_id IN UNNEST(@person_ids)" in sql
    assert "sop_id = @sop_id" in sql
    by_name = params_by_name(params)
    assert by_name["person_ids"].values == ["OP-301", "OP-302"]
    assert by_name["sop_id"].value == "SOP-117"


def test_training_records_caps_person_ids():
    ids = [f"OP-{i:03d}" for i in range(101)]
    with pytest.raises(ValueError, match="cap"):
        get_training_records_query(ids, "SOP-117")


def test_training_records_validates_each_person_id():
    with pytest.raises(ValueError):
        get_training_records_query(["OP-301", "bad id"], "SOP-117")


def test_sop_revisions_query_excludes_body_text():
    sql, params = get_sop_revisions_query("SOP-117")
    assert "body_text" not in sql
    assert "ORDER BY effective_date" in sql
    assert params_by_name(params)["sop_id"].value == "SOP-117"


def test_sop_revision_text_query_caps_body():
    sql, params = get_sop_revision_text_query("SOP-117", "C")
    assert "SUBSTR(body_text, 1, 8000)" in sql
    by_name = params_by_name(params)
    assert by_name["revision"].value == "C"


def test_single_char_revision_is_valid_but_junk_is_not():
    get_sop_revision_text_query("SOP-117", "C")
    with pytest.raises(ValueError):
        get_sop_revision_text_query("SOP-117", "C'; --")


def test_complaints_and_units_queries():
    start, end = date(2026, 5, 1), date(2026, 5, 31)
    sql, params = complaints_query("P-2201", start, end)
    assert "COUNT(*)" in sql and "ARRAY_AGG(record_id" in sql
    by_name = params_by_name(params)
    assert by_name["start_date"].value == start
    assert by_name["end_date"].value == end

    sql, params = units_query("P-2201", start, end)
    assert "DATE_DIFF" in sql and "@product_id" in sql
    with pytest.raises(ValueError):
        units_query("p2201 lower", start, end)
