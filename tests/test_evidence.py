from __future__ import annotations

from discfoundry.services.evidence import confidence_from_rank, score_evidence


def test_missing_optional_evidence_is_not_negative() -> None:
    score = score_evidence({"title_similarity": 1.0})

    assert score.score == 1.0
    assert score.signals == {"title_similarity": 1.0}


def test_evidence_values_are_clamped() -> None:
    score = score_evidence({"title_similarity": 2.0, "exact_title": -1.0})

    assert score.signals == {"title_similarity": 1.0, "exact_title": 0.0}
    assert 0.0 <= score.score <= 1.0


def test_close_runner_up_reduces_confidence() -> None:
    clear = confidence_from_rank(0.9, 0.2)
    ambiguous = confidence_from_rank(0.9, 0.86)

    assert clear > ambiguous
    assert ambiguous < 0.9


def test_conservative_scoring_does_not_turn_one_signal_into_certainty() -> None:
    score = score_evidence(
        {"title_similarity": 1.0},
        normalize_missing=False,
    )

    assert score.score == 0.35 / 1.20
