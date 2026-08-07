from __future__ import annotations

from types import SimpleNamespace

from discfoundry.coordinator import (
    _classify_special_feature,
    _find_episode_compilation,
    _infer_episode_assignments,
    _extract_clock_ranges,
    _map_subtitle_hints,
    _map_subtitle_text_hints,
    _map_ocr_title_hints,
    _ocr_sample_times,
    _subtitle_windows,
    _dedupe_subtitle_text,
    _release_assignment_keys,
    _structurally_duplicate,
    _title_order_key,
    _parse_disc_hint,
    _parse_track_index,
    _parse_season_hint,
    _episode_auto_accept_threshold,
    _episode_candidate_limit,
    _llm_recommendation_threshold,
    _metadata_auto_accept_threshold,
    _episode_runtime_tolerance,
    _identification_aggressiveness,
)
from discfoundry.database import TitleRow


def _titles(durations: list[int]) -> list[TitleRow]:
    return [
        TitleRow(id=index + 1, source_title_id=100 - index, duration_seconds=duration)
        for index, duration in enumerate(durations)
    ]


def test_subtitle_windows_cover_start_middle_and_end() -> None:
    windows = _subtitle_windows(3600)

    assert windows == [(0, 180), (1710, 180), (3420, 180)]


def test_ocr_samples_span_full_title() -> None:
    samples = _ocr_sample_times(3600)

    assert len(samples) == 6
    assert samples[0] < 400
    assert samples[-1] > 3000


def test_subtitle_chunks_are_deduplicated() -> None:
    result = _dedupe_subtitle_text(["Hello\nWorld", "Hello  World", "Different"])

    assert result == "Hello\nWorld\nDifferent"


def test_compilation_matches_sum_of_episode_length_titles() -> None:
    titles = _titles([
        3 * 3600 + 35 * 60 + 21,
        64 * 60 + 40,
        64 * 60 + 40,
        42 * 60 + 59,
        42 * 60 + 59,
    ])

    compilation = _find_episode_compilation(titles)

    assert compilation is titles[0]


def test_compilation_matches_episode_subset_when_extra_title_is_present() -> None:
    titles = _titles([128 * 60 + 32, 42 * 60 + 57, 42 * 60 + 30, 43 * 60 + 17, 23 * 60 + 11])

    assert _find_episode_compilation(titles) is titles[0]


def test_special_feature_keyword_is_classified_with_evidence() -> None:
    title = TitleRow(id=1, name="Behind the Scenes Interview", duration_seconds=18 * 60)

    classification = _classify_special_feature(title, [42 * 60, 43 * 60, 44 * 60, 45 * 60])

    assert classification is not None
    confidence, evidence = classification
    assert confidence == 0.98
    assert evidence["keyword"] == "interview"


def test_short_duration_outlier_is_classified_as_special() -> None:
    title = TitleRow(id=1, name="Title 5", duration_seconds=8 * 60)

    classification = _classify_special_feature(title, [42 * 60, 43 * 60, 44 * 60, 45 * 60])

    assert classification is not None
    assert classification[0] == 0.86
    assert classification[1]["source"] == "short_duration_outlier"


def test_ambiguous_title_is_not_automatically_classified() -> None:
    title = TitleRow(id=1, name="Title 5", duration_seconds=24 * 60)

    assert _classify_special_feature(title, [42 * 60, 43 * 60, 44 * 60, 45 * 60]) is None


def test_distinct_makemkv_tracks_are_not_structural_duplicates() -> None:
    first = TitleRow(
        id=1,
        name="B5_t00",
        duration_seconds=42 * 60,
        playlist="B5",
        size_bytes=1_000_000,
    )
    second = TitleRow(
        id=2,
        name="B5_t02",
        duration_seconds=42 * 60,
        playlist="B5",
        size_bytes=1_000_000,
    )

    assert not _structurally_duplicate(first, second)


def test_season_hint_parses_ordinal_disc_label() -> None:
    assert _parse_season_hint([
        "The Walking Dead: The Complete Sixth Season Disc 1",
    ]) == 6


def test_season_hint_parses_compact_underscore_disc_label() -> None:
    assert _parse_season_hint(["24_SEASON5_D1"]) == 5


def test_disc_hint_parses_compact_disc_label() -> None:
    assert _parse_disc_hint(["24_SEASON5_D1"]) == 1


def test_track_index_parses_makemkv_title_labels() -> None:
    assert [_parse_track_index(value) for value in ("B5_t00", "B5_t01", "A1_02", "C2_03")] == [0, 1, 2, 3]


def test_title_order_uses_makemkv_track_index() -> None:
    titles = [
        TitleRow(id=1, name="B5_t03", source_title_id=3),
        TitleRow(id=2, name="B5_t00", source_title_id=0),
    ]

    assert [title.name for title in sorted(titles, key=_title_order_key)] == ["B5_t00", "B5_t03"]


def test_identification_thresholds_read_settings(monkeypatch) -> None:
    monkeypatch.setattr(
        "discfoundry.coordinator.get_settings",
        lambda: SimpleNamespace(
            metadata_auto_accept_threshold=0.95,
            episode_auto_accept_threshold=0.97,
            llm_recommendation_threshold=0.75,
        ),
    )

    assert _metadata_auto_accept_threshold() == 0.95
    assert _episode_auto_accept_threshold() == 0.97
    assert _llm_recommendation_threshold() == 0.75


def test_identification_aggressiveness_changes_episode_search(monkeypatch) -> None:
    monkeypatch.setattr(
        "discfoundry.coordinator.get_settings",
        lambda: SimpleNamespace(identification_aggressiveness="aggressive"),
    )

    assert _identification_aggressiveness() == "aggressive"
    assert _episode_candidate_limit() == 20
    assert _episode_runtime_tolerance(1_000, False) == 300
    assert _episode_runtime_tolerance(1_000, True) == 450


def test_subtitle_clock_range_matches_tmdb_episode_name() -> None:
    assert _extract_clock_ranges(
        "The following takes place between 8:00 A.M. and 9:00 A.M."
    ) == {("08:00", "09:00")}
    assert _map_subtitle_hints(
        {7: {("08:00", "09:00")}},
        [{
            "season_number": 5,
            "episodes": [
                {"episode_number": 2, "name": "Day 5: 8:00 A.M.-9:00 A.M."},
            ],
        }],
    ) == {7: (5, 2)}


def test_subtitle_episode_hint_overrides_title_order() -> None:
    titles = _titles([45 * 60, 45 * 60])
    result = _infer_episode_assignments(
        titles,
        [{
            "season_number": 5,
            "episodes": [
                {"episode_number": 1, "runtime": 45},
                {"episode_number": 2, "runtime": 45},
            ],
        }],
        season_hint=5,
        episode_hints={titles[0].id: (5, 2), titles[1].id: (5, 1)},
    )

    assert result is not None
    assert [item["episode"] for item in result] == [2, 1]


def test_subtitle_title_card_matches_episode_name() -> None:
    assert _map_subtitle_text_hints(
        {7: ("1\n00:00:01,000 --> 00:00:03,000\nDay 5: 8:00 A.M.-9:00 A.M.", set())},
        [{
            "season_number": 5,
            "episodes": [{"episode_number": 2, "name": "Day 5: 8:00 A.M.-9:00 A.M."}],
        }],
    ) == {7: (5, 2)}


def test_ocr_title_card_uses_same_episode_matching() -> None:
    assert _map_ocr_title_hints(
        {7: "Episode title: Day 5: 8:00 A.M.-9:00 A.M."},
        [{
            "season_number": 5,
            "episodes": [{"episode_number": 2, "name": "Day 5: 8:00 A.M.-9:00 A.M."}],
        }],
    ) == {7: (5, 2)}


def test_make_mkv_structure_detects_tolerant_duplicate_title() -> None:
    first, second = _titles([45 * 60, 45 * 60])
    first.segment_count = second.segment_count = 12
    first.segments = second.segments = "1+2+3+4"
    first.size_bytes = 1_000_000_000
    second.size_bytes = 1_010_000_000

    assert _structurally_duplicate(first, second)


def test_release_assignments_expand_multi_episode_ranges() -> None:
    assert _release_assignment_keys(
        '[{"season": 5, "episode": 3, "episode_end": 4}]'
    ) == {(5, 3), (5, 4)}


def test_runtime_matching_finds_contiguous_episode_window() -> None:
    runtimes = [20, 21, 22, 23, 24, 25, 26, 27, 28, 29]
    result = _infer_episode_assignments(
        _titles([minutes * 60 for minutes in runtimes[:3]]),
        [{
            "season_number": 1,
            "episodes": [
                {"episode_number": index + 1, "runtime": minutes}
                for index, minutes in enumerate(runtimes)
            ],
        }],
    )

    assert result is not None
    assert [item["episode"] for item in result] == [1, 2, 3]


def test_runtime_matching_skips_prior_disc_assignments() -> None:
    runtimes = [20, 21, 22, 23, 24]
    result = _infer_episode_assignments(
        _titles([23 * 60, 24 * 60]),
        [{
            "season_number": 1,
            "episodes": [
                {"episode_number": index + 1, "runtime": minutes}
                for index, minutes in enumerate(runtimes)
            ],
        }],
        used_episodes={(1, 1), (1, 2), (1, 3)},
    )

    assert result is not None
    assert [item["episode"] for item in result] == [4, 5]


def test_runtime_matching_rejects_ambiguous_windows() -> None:
    result = _infer_episode_assignments(
        _titles([25 * 60, 25 * 60]),
        [{
            "season_number": 1,
            "episodes": [
                {"episode_number": index, "runtime": 25}
                for index in range(1, 5)
            ],
        }],
    )

    assert result is None


def test_runtime_matching_uses_tighter_default_tolerance() -> None:
    result = _infer_episode_assignments(
        _titles([30 * 60]),
        [{
            "season_number": 1,
            "episodes": [{"episode_number": 1, "runtime": 24}],
        }],
    )

    assert result is None


def test_explicit_episode_hint_allows_release_runtime_variance() -> None:
    title = _titles([30 * 60])[0]
    title.name = "S01E01.mkv"
    result = _infer_episode_assignments(
        [title],
        [{
            "season_number": 1,
            "episodes": [{"episode_number": 1, "runtime": 24}],
        }],
    )

    assert result is not None
    assert result[0]["episode"] == 1


def test_explicit_episode_hint_can_come_from_ripped_filename() -> None:
    title = _titles([30 * 60])[0]
    title.name = "Title 1"
    title.filename = "/media/Show - S01E02.mkv"
    result = _infer_episode_assignments(
        [title],
        [{
            "season_number": 1,
            "episodes": [
                {"episode_number": 1, "runtime": 24},
                {"episode_number": 2, "runtime": 24},
            ],
        }],
    )

    assert result is not None
    assert result[0]["episode"] == 2


def test_episode_runtime_tolerance_is_wider_for_explicit_evidence() -> None:
    assert _episode_runtime_tolerance(3600) == 720
    assert _episode_runtime_tolerance(3600, explicit_hint=True) == 1260


def test_season_hint_resolves_identical_runtime_windows() -> None:
    titles = _titles([22 * 60, 23 * 60])
    seasons = [
        {
            "season_number": 1,
            "episodes": [
                {"episode_number": 1, "runtime": 22},
                {"episode_number": 2, "runtime": 23},
            ],
        },
        {
            "season_number": 2,
            "episodes": [
                {"episode_number": 1, "runtime": 22},
                {"episode_number": 2, "runtime": 23},
            ],
        },
    ]

    result = _infer_episode_assignments(titles, seasons, season_hint=2)

    assert result is not None
    assert {item["season"] for item in result} == {2}


def test_disc_start_hint_resolves_identical_runtime_windows() -> None:
    result = _infer_episode_assignments(
        _titles([45 * 60, 45 * 60]),
        [{
            "season_number": 5,
            "episodes": [
                {"episode_number": index, "runtime": 45}
                for index in range(1, 7)
            ],
        }],
        season_hint=5,
        preferred_episode=1,
    )

    assert result is not None
    assert [item["episode"] for item in result] == [1, 2]


def test_required_episode_start_rejects_runtime_match_from_earlier_window() -> None:
    result = _infer_episode_assignments(
        _titles([45 * 60, 45 * 60, 45 * 60, 45 * 60]),
        [{
            "season_number": 5,
            "episodes": [
                {"episode_number": number, "runtime": 45}
                for number in range(1, 9)
            ],
        }],
        season_hint=5,
        preferred_episode=5,
        required_episode=5,
    )

    assert result is not None
    assert [item["episode"] for item in result] == [5, 6, 7, 8]
    assert result[0]["evidence"]["runtime"] == 1.0
    assert result[0]["evidence"]["title_order"] == 1.0


def test_episode_name_hint_breaks_runtime_tie() -> None:
    titles = _titles([24 * 60])
    titles[0].name = "S01E02.mkv"
    seasons = [{
        "season_number": 1,
        "episodes": [
            {"episode_number": 1, "name": "Pilot", "runtime": 24},
            {"episode_number": 2, "name": "Pilot", "runtime": 24},
        ],
    }]

    result = _infer_episode_assignments(titles, seasons)

    assert result is not None
    assert result[0]["episode"] == 2


def test_continuity_hint_prefers_next_multi_disc_episode_window() -> None:
    titles = _titles([22 * 60, 23 * 60])
    seasons = [{
        "season_number": 1,
        "episodes": [
            {"episode_number": 1, "runtime": 22},
            {"episode_number": 2, "runtime": 23},
            {"episode_number": 3, "runtime": 22},
            {"episode_number": 4, "runtime": 23},
            {"episode_number": 5, "runtime": 22},
            {"episode_number": 6, "runtime": 23},
        ],
    }]

    result = _infer_episode_assignments(
        titles,
        seasons,
        used_episodes={(1, 1), (1, 2)},
        season_hint=1,
        preferred_episode=3,
    )

    assert result is not None
    assert [item["episode"] for item in result] == [3, 4]


def test_matching_supports_two_contiguous_episodes_in_one_file() -> None:
    title = _titles([45 * 60])[0]
    seasons = [{
        "season_number": 1,
        "episodes": [
            {"episode_number": 1, "runtime": 22},
            {"episode_number": 2, "runtime": 23},
            {"episode_number": 3, "runtime": 30},
        ],
    }]

    result = _infer_episode_assignments([title], seasons)

    assert result is not None
    assert result[0]["episode"] == 1
    assert result[0]["episode_end"] == 2
    assert result[0]["episodes"] == [1, 2]
