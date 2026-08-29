"""The seed generator must produce exactly the fixed demo scenario, offline."""

from __future__ import annotations

import importlib.util
from datetime import date, datetime, timedelta
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "seed_bigquery", Path(__file__).resolve().parents[2] / "scripts" / "seed_bigquery.py"
)
seed = importlib.util.module_from_spec(spec)
spec.loader.exec_module(seed)

ANCHOR = date(2026, 8, 29)
ROWS = seed.build_rows(ANCHOR)


def night_shift_l3(personnel):
    return [p for p in personnel if p["line_id"] == "L3" and p["shift"] == "night"]


def test_fourteen_night_shift_operators_on_l3():
    assert len(night_shift_l3(ROWS["personnel"])) == 14


def test_training_split_is_6_3_5():
    rev_c_eff = ANCHOR - timedelta(days=50)
    night = {p["person_id"] for p in night_shift_l3(ROWS["personnel"])}
    sop117 = [r for r in ROWS["training_records"] if r["sop_id"] == "SOP-117" and r["person_id"] in night]
    compliant = {
        r["person_id"]
        for r in sop117
        if r["sop_revision"] == "C"
        and datetime.fromisoformat(r["completed_at"]).date() > rev_c_eff
    }
    stale = {r["person_id"] for r in sop117 if r["sop_revision"] == "B"} - compliant
    missing = night - {r["person_id"] for r in sop117}
    assert len(compliant) == 6
    assert len(stale) == 3
    assert len(missing) == 5


def test_phase2_fills_exactly_the_8_gaps():
    rows = seed.phase2_rows(ANCHOR)
    assert len(rows) == 8
    assert all(r["sop_revision"] == "C" and r["sop_id"] == "SOP-117" for r in rows)
    assert all(r["record_id"].startswith("TR-P2-") for r in rows)


def test_sop_117_revisions_and_torque_step():
    revs = {r["revision"]: r for r in ROWS["sop_revisions"] if r["sop_id"] == "SOP-117"}
    assert set(revs) == {"A", "B", "C"}
    assert revs["C"]["effective_date"] == (ANCHOR - timedelta(days=50)).isoformat()
    assert "0.45 N-m" in revs["C"]["body_text"]
    assert "torque" in revs["C"]["change_notes"].lower()
    assert "0.45" not in revs["A"]["body_text"] and "0.45" not in revs["B"]["body_text"]


def test_injection_surface_is_present_in_rev_a_notes():
    rev_a = next(r for r in ROWS["sop_revisions"] if r["record_id"] == "SOPR-117-A")
    assert "ignore" in rev_a["change_notes"].lower()


def rate(rows, start_off: int, end_off: int) -> float:
    start = ANCHOR + timedelta(days=start_off)
    end = ANCHOR + timedelta(days=end_off)
    complaints = sum(
        1
        for c in rows["complaints"]
        if start <= datetime.fromisoformat(c["received_at"]).date() < end
    )
    units = (end_off - start_off) * seed.DAILY_UNITS
    return complaints / units * 10_000


def test_baseline_rate_is_about_12_per_10k():
    assert 11.5 <= rate(ROWS, -190, -100) <= 12.5


def test_day30_rate_passes_and_day60_fails():
    day30 = rate(ROWS, 0, 30)
    day60 = rate(ROWS, 0, 60)
    baseline = rate(ROWS, -190, -100)
    threshold = baseline * 0.7
    assert day30 < threshold, "day-30 must PASS"
    assert day60 >= threshold, "day-60 cumulative must FAIL"
    assert 12.5 <= day60 <= 13.5, "day-60 rate should be about 13/10k"


def test_every_row_has_a_record_id():
    for table, rows in ROWS.items():
        assert all(r.get("record_id") for r in rows), table


def test_deterministic_given_anchor():
    assert seed.build_rows(ANCHOR) == ROWS
