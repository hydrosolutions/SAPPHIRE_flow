"""Stage 2 M4a: the advisory suggestion rule, its bucket order and thresholds."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from sapphire_flow.services import level_correction_diagnosis as core
from sapphire_flow.services import level_correction_suggestion as rule
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.ids import StationId

START = ensure_utc(datetime(2025, 1, 1, tzinfo=UTC))
END = ensure_utc(START + timedelta(days=40))
STATION = StationId(uuid4())


def make_pairs(
    per_window: list[list[float]], stages: list[float] | None = None
) -> list[core.StagePair]:
    """One pair per difference, placed inside its sub-window (10 days each)."""
    pairs: list[core.StagePair] = []
    for window, diffs in enumerate(per_window):
        for index, diff in enumerate(diffs):
            stage = stages[index % len(stages)] if stages else 1.0
            when = START + timedelta(days=10 * window, hours=index + 1)
            pairs.append(
                core.StagePair(
                    timestamp=ensure_utc(when),
                    manual_m=stage + diff,
                    automatic_m=stage,
                )
            )
    return pairs


def suggest(pairs: list[core.StagePair]) -> rule.Suggestion:
    return rule.suggest(
        pairs, [], station_id=STATION, start=START, end=END, created_at=START
    )


def noisy(centre: float, count: int = 12, spread: float = 0.01) -> list[float]:
    step = 2 * spread / max(count - 1, 1)
    return [centre - spread + step * i for i in range(count)]


class TestBuckets:
    def test_a_stable_offset_is_constant_and_proposes_that_value(self) -> None:
        result = suggest(make_pairs([noisy(0.10)] * 4))
        assert result.bucket == "constant"
        assert result.proposal is not None
        assert result.proposal.method == "constant"
        assert result.proposal.offset_m == pytest.approx(0.10)
        assert result.pairs_missing is None

    def test_same_sign_but_varying_size_is_unstable_and_proposes_nothing(self) -> None:
        result = suggest(
            make_pairs([noisy(0.10), noisy(0.10), noisy(0.10), noisy(0.40)])
        )
        assert result.bucket == "consistent_sign_unstable_size"
        assert result.proposal is None

    def test_opposite_signs_beyond_the_band_propose_nothing(self) -> None:
        result = suggest(
            make_pairs([noisy(0.30), noisy(0.30), noisy(0.31), noisy(-0.20)])
        )
        assert result.bucket == "inconsistent_sign"
        assert result.proposal is None

    def test_an_offset_within_noise_is_not_justified(self) -> None:
        result = suggest(make_pairs([noisy(0.0, spread=0.05)] * 4))
        assert result.bucket == "no_correction_justified"
        assert result.proposal is None

    def test_more_pairs_shrink_the_noise_band(self) -> None:
        def band(count: int) -> float:
            diffs = [0.05 if i % 2 else -0.05 for i in range(count)]
            return rule.estimate(diffs).standard_error_m or 0.0

        assert band(400) < band(40)

    def test_no_correction_wins_over_a_wide_window_spread(self) -> None:
        wide = [noisy(0.30, spread=0.0), noisy(0.30, spread=0.0)]
        wide += [noisy(-0.30, spread=0.0), noisy(-0.30, spread=0.0)]
        result = suggest(make_pairs(wide))
        assert result.bucket == "no_correction_justified"

    def test_linear_only_when_constant_holds_and_the_slope_wins(self) -> None:
        stages = [0.5 + 0.1 * i for i in range(12)]
        diffs = [[0.1 + 0.2 * (s - 1.0) for s in stages]] * 4
        result = suggest(make_pairs(diffs, stages))
        assert result.bucket == "linear"
        assert result.proposal is not None
        assert result.proposal.method == "linear"
        assert result.proposal.slope == pytest.approx(0.2)

    def test_a_constant_that_is_not_storable_is_constant_without_a_record(self) -> None:
        result = suggest(make_pairs([noisy(1.5)] * 4))
        assert result.bucket == "constant"
        assert result.proposal is None


class TestInsufficientData:
    def test_fewer_than_two_full_windows_is_insufficient_with_the_shortfall(
        self,
    ) -> None:
        result = suggest(make_pairs([noisy(0.1, 12), noisy(0.1, 4), [], []]))
        assert result.bucket == "insufficient_data"
        assert result.pairs_missing == 10 - 4

    def test_no_pairs_needs_two_full_windows(self) -> None:
        result = suggest([])
        assert result.bucket == "insufficient_data"
        assert result.pairs_missing == 2 * rule.MIN_PAIRS_PER_WINDOW
        assert result.pooled.offset_m is None

    def test_a_sparse_window_is_excluded_not_zero_filled(self) -> None:
        result = suggest(make_pairs([noisy(0.1), noisy(0.1), noisy(0.1), [0.5] * 3]))
        assert [w.insufficient for w in result.windows] == [False, False, False, True]
        assert result.bucket == "constant"

    @pytest.mark.parametrize(
        ("count", "bucket"), [(9, "insufficient_data"), (10, "constant")]
    )
    def test_the_window_minimum_is_ten_pairs(self, count: int, bucket: str) -> None:
        result = suggest(make_pairs([noisy(0.1, 12), noisy(0.1, count), [], []]))
        assert result.bucket == bucket


class TestThresholds:
    def test_the_noise_test_is_not_above_inclusive(self) -> None:
        at_limit = rule.OffsetEstimate(
            offset_m=0.01, standard_error_m=0.005, pair_count=50
        )
        above = rule.OffsetEstimate(
            offset_m=0.0100001, standard_error_m=0.005, pair_count=50
        )
        below = rule.OffsetEstimate(
            offset_m=0.0099999, standard_error_m=0.005, pair_count=50
        )
        assert rule._within_noise(at_limit)
        assert rule._within_noise(below)
        assert not rule._within_noise(above)

    def test_a_zero_standard_error_uses_the_minimum_offset_floor(self) -> None:
        def pooled(offset: float) -> rule.OffsetEstimate:
            return rule.OffsetEstimate(
                offset_m=offset, standard_error_m=0.0, pair_count=50
            )

        assert rule._within_noise(pooled(rule.MIN_OFFSET_M))
        assert rule._within_noise(pooled(rule.MIN_OFFSET_M - 1e-6))
        assert not rule._within_noise(pooled(rule.MIN_OFFSET_M + 1e-6))

    def test_identical_differences_do_not_divide_by_zero(self) -> None:
        above = suggest(make_pairs([[0.05] * 12] * 4))
        assert above.pooled.standard_error_m == 0.0
        assert above.bucket == "constant"
        floor = suggest(make_pairs([[rule.MIN_OFFSET_M] * 12] * 4))
        assert floor.bucket == "no_correction_justified"

    def test_the_standard_error_is_scaled_mad_over_root_n(self) -> None:
        spread = rule.estimate([0.0, 1.0, 2.0, 3.0, 4.0])
        assert spread.offset_m == 2.0
        assert spread.standard_error_m == pytest.approx(1.4826 * 1.0 / 5**0.5)

    def _spread_case(self) -> list[core.StagePair]:
        return make_pairs([noisy(0.10), noisy(0.10), noisy(0.10), noisy(0.14)])

    def _ratio(self) -> float:
        result = suggest(self._spread_case())
        pooled, windows = result.pooled, result.windows
        assert pooled.offset_m is not None and pooled.standard_error_m is not None
        deviation = max(
            abs((w.estimate.offset_m or 0.0) - pooled.offset_m) for w in windows
        )
        return deviation / pooled.standard_error_m

    def test_the_agreement_band_flips_the_bucket_at_its_edge(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        ratio = self._ratio()
        monkeypatch.setattr(rule, "AGREEMENT_SE_FACTOR", ratio + 1e-6)
        assert suggest(self._spread_case()).bucket == "constant"
        monkeypatch.setattr(rule, "AGREEMENT_SE_FACTOR", ratio - 1e-6)
        assert suggest(self._spread_case()).bucket == "consistent_sign_unstable_size"

    def test_the_noise_factor_moves_the_bucket(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        pairs = make_pairs([noisy(0.10, spread=0.05)] * 4)
        assert suggest(pairs).bucket == "constant"
        monkeypatch.setattr(rule, "NOISE_SE_FACTOR", 1e6)
        assert suggest(pairs).bucket == "no_correction_justified"

    def test_the_window_count_constant_changes_the_windows(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(rule, "SUBWINDOW_COUNT", 2)
        assert len(suggest(make_pairs([noisy(0.1)] * 2)).windows) == 2


class TestSubWindows:
    def test_windows_are_equal_time_across_the_requested_period(self) -> None:
        windows = suggest(make_pairs([noisy(0.1)] * 4)).windows
        assert windows[0].period_start == START
        assert windows[-1].period_end == END
        assert {w.period_end - w.period_start for w in windows} == {timedelta(days=10)}

    def test_a_pair_belongs_to_the_window_of_its_manual_timestamp(self) -> None:
        windows = suggest(make_pairs([noisy(0.1, 12), [], [], noisy(0.1, 11)])).windows
        assert [w.estimate.pair_count for w in windows] == [12, 0, 0, 11]


class TestMixedDatumsAndTinyWindow:
    def test_mixed_datums_propose_nothing_and_say_so(self) -> None:
        pairs = make_pairs([noisy(0.10)] * 4)
        result = rule.suggest(
            pairs,
            [],
            station_id=STATION,
            start=START,
            end=END,
            created_at=START,
            mixed_datums=True,
        )
        assert result.bucket == "constant"
        assert result.proposal is None
        assert "mixed manual datums" in result.reason

    def test_a_period_too_short_for_the_windows_is_refused(self) -> None:
        with pytest.raises(core.DiagnosisLimitError, match="too short"):
            rule.suggest(
                [],
                [],
                station_id=STATION,
                start=START,
                end=ensure_utc(START + timedelta(seconds=3)),
                created_at=START,
            )
