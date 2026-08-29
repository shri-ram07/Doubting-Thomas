from __future__ import annotations

from datetime import UTC, datetime

from domain.effectiveness import describe, evaluate
from domain.models import CheckState, EffectivenessRule, RateWindow

RULE = EffectivenessRule(min_improvement=0.3, min_units=1000)
T0 = datetime(2026, 1, 1, tzinfo=UTC)
T1 = datetime(2026, 2, 1, tzinfo=UTC)


def window(complaints: int, units: int) -> RateWindow:
    rate = complaints / units * 10_000 if units else 0.0
    return RateWindow(complaints=complaints, units=units, rate_per_10k=rate, start=T0, end=T1)


def test_pass_when_rate_improved_enough():
    # baseline 12/10k, threshold 8.4/10k; observed 8/10k -> PASS
    assert evaluate(window(120, 100_000), window(80, 100_000), RULE) is CheckState.PASS


def test_fail_when_rate_not_improved_enough():
    # observed 13/10k > threshold 8.4 -> FAIL
    assert evaluate(window(120, 100_000), window(130, 100_000), RULE) is CheckState.FAIL


def test_fail_exactly_at_threshold_boundary():
    # observed == baseline * (1 - min_improvement) -> FAIL (rule is >=)
    assert evaluate(window(100, 100_000), window(70, 100_000), RULE) is CheckState.FAIL


def test_pass_just_below_threshold_boundary():
    assert evaluate(window(100, 100_000), window(69, 100_000), RULE) is CheckState.PASS


def test_skipped_when_units_below_minimum():
    assert evaluate(window(120, 100_000), window(1, 999), RULE) is CheckState.SKIPPED


def test_not_skipped_exactly_at_min_units():
    assert evaluate(window(120, 100_000), window(0, 1000), RULE) is CheckState.PASS


def test_describe_mentions_numbers_and_state():
    text = describe(window(120, 100_000), window(80, 100_000), RULE, CheckState.PASS)
    assert "12.00/10k" in text and "8.00/10k" in text and "PASS" in text
