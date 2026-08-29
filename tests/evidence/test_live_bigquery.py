"""Opt-in live checks against seeded BigQuery (RUN_GCP_TESTS=1, phase 1 seeded)."""

from __future__ import annotations

import os

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_GCP_TESTS") != "1",
    reason="set RUN_GCP_TESTS=1 with GCP credentials and seeded datasets",
)


async def test_l3_night_shift_split_is_6_3_5():
    from evidence.docs_tools import get_sop_revisions
    from evidence.lms_tools import get_training_records, list_personnel

    people = await list_personnel("L3", "night")
    assert len(people) == 14

    revisions = await get_sop_revisions("SOP-117")
    rev_c = next(r for r in revisions if r["revision"] == "C")

    records = await get_training_records([p["person_id"] for p in people], "SOP-117")
    compliant = {
        r["person_id"]
        for r in records
        if r["sop_revision"] == "C" and r["completed_at"].date() > rev_c["effective_date"]
    }
    with_any = {r["person_id"] for r in records}
    stale = with_any - compliant
    missing = {p["person_id"] for p in people} - with_any
    assert (len(compliant), len(stale), len(missing)) == (6, 3, 5)


async def test_sop_revision_text_contains_torque_step():
    from evidence.docs_tools import get_sop_revision_text

    row = await get_sop_revision_text("SOP-117", "C")
    assert row is not None and "0.45" in row["body_text"]
    assert await get_sop_revision_text("SOP-117", "Z") is None
