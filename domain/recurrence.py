"""Recurrence candidate selection: cosine similarity over incident embeddings."""

from __future__ import annotations

import math


def cosine(a: list[float], b: list[float]) -> float:
    if len(a) != len(b) or not a:
        raise ValueError("embeddings must be non-empty and the same length")
    dot = sum(x * y for x, y in zip(a, b))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    if norm == 0.0:
        return 0.0
    return dot / norm


def candidates(
    new_embedding: list[float],
    incidents: list[tuple[str, list[float]]],
    threshold: float,
    top_k: int = 3,
) -> list[tuple[str, float]]:
    """Top-k (incident_id, similarity) at or above threshold, best first."""
    scored = [
        (incident_id, cosine(new_embedding, embedding))
        for incident_id, embedding in incidents
        if embedding
    ]
    hits = [(iid, s) for iid, s in scored if s >= threshold]
    hits.sort(key=lambda pair: pair[1], reverse=True)
    return hits[:top_k]
