"""Effectiveness threshold rule (blueprint W4). Pure computation."""

from __future__ import annotations

from domain.models import CheckState, EffectivenessRule, RateWindow


def evaluate(baseline: RateWindow, observed: RateWindow, rule: EffectivenessRule) -> CheckState:
    """PASS/FAIL/SKIPPED for one window.

    SKIPPED when too few units shipped to judge; FAIL when the observed rate
    did not improve by at least rule.min_improvement over baseline.
    """
    if observed.units < rule.min_units:
        return CheckState.SKIPPED
    if observed.rate_per_10k >= baseline.rate_per_10k * (1 - rule.min_improvement):
        return CheckState.FAIL
    return CheckState.PASS


def describe(baseline: RateWindow, observed: RateWindow, rule: EffectivenessRule, state: CheckState) -> str:
    threshold = baseline.rate_per_10k * (1 - rule.min_improvement)
    return (
        f"baseline {baseline.rate_per_10k:.2f}/10k ({baseline.complaints} complaints / {baseline.units} units), "
        f"observed {observed.rate_per_10k:.2f}/10k ({observed.complaints} complaints / {observed.units} units), "
        f"threshold {threshold:.2f}/10k (min improvement {rule.min_improvement:.0%}, min units {rule.min_units}) "
        f"-> {state}"
    )
