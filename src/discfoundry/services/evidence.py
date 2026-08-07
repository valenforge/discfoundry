"""Shared evidence scoring for metadata and episode identification.

Scores are deliberately explainable.  A provider can suggest a candidate, but
no single provider is allowed to turn a weak suggestion into a high-confidence
identification.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from collections.abc import Mapping


DEFAULT_WEIGHTS: Mapping[str, float] = {
    "title_similarity": 0.35,
    "exact_title": 0.20,
    "provider_agreement": 0.20,
    "context_agreement": 0.20,
    "year_match": 0.10,
    "runtime_match": 0.10,
    "continuity": 0.05,
}


@dataclass(slots=True)
class EvidenceScore:
    """A normalized score and the individual signals that produced it."""

    score: float
    signals: dict[str, float] = field(default_factory=dict)


def score_evidence(
    signals: Mapping[str, float],
    *,
    weights: Mapping[str, float] = DEFAULT_WEIGHTS,
    normalize_missing: bool = True,
) -> EvidenceScore:
    """Return a weighted score using only signals that are actually present.

    Missing evidence must not count as negative evidence.  This is important
    for deployments without optional providers such as OMDb or Jellyfin.
    Values are clamped so provider adapters cannot accidentally dominate the
    result with an out-of-range value.
    """
    present = {
        name: max(0.0, min(1.0, float(value)))
        for name, value in signals.items()
        if name in weights
    }
    total_weight = sum(weights.values()) if not normalize_missing else sum(
        weights[name] for name in present
    )
    if not total_weight:
        return EvidenceScore(score=0.0, signals=present)
    weighted = sum(present[name] * weights[name] for name in present)
    return EvidenceScore(score=weighted / total_weight, signals=present)


def confidence_from_rank(score: float, runner_up: float | None = None) -> float:
    """Convert a candidate score into a conservative user-facing confidence.

    A close runner-up caps confidence even when the best candidate has a good
    individual signal.  This prevents identical-runtime episode windows from
    being reported as certain matches.
    """
    score = max(0.0, min(1.0, score))
    if runner_up is not None:
        margin = max(0.0, score - runner_up)
        score *= min(1.0, 0.65 + margin * 2.0)
    return max(0.0, min(0.99, score))
