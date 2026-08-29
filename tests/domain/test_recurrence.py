from __future__ import annotations

import pytest

from domain.recurrence import candidates, cosine


def test_cosine_identical_and_orthogonal():
    assert cosine([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0)
    assert cosine([1.0, 0.0], [0.0, 1.0]) == pytest.approx(0.0)


def test_cosine_rejects_mismatched_or_empty():
    with pytest.raises(ValueError):
        cosine([1.0], [1.0, 2.0])
    with pytest.raises(ValueError):
        cosine([], [])


def test_cosine_zero_vector_is_zero_similarity():
    assert cosine([0.0, 0.0], [1.0, 1.0]) == 0.0


def test_candidates_filters_sorts_and_caps():
    pool = [
        ("INC-A", [1.0, 0.0]),
        ("INC-B", [0.9, 0.1]),
        ("INC-C", [0.0, 1.0]),   # below threshold
        ("INC-D", [1.0, 0.05]),
        ("INC-E", [1.0, 0.01]),
        ("INC-F", []),           # no embedding -> ignored
    ]
    hits = candidates([1.0, 0.0], pool, threshold=0.8, top_k=3)
    assert [iid for iid, _ in hits] == ["INC-A", "INC-E", "INC-D"]
    assert all(score >= 0.8 for _, score in hits)


def test_candidates_empty_when_nothing_similar():
    assert candidates([1.0, 0.0], [("INC-C", [0.0, 1.0])], threshold=0.8) == []
