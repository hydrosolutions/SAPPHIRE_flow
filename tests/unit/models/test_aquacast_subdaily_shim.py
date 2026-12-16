"""Plan 805 A3 — the sub-daily shim (`CmalGlobalSubdailyPT`), exercised WITHOUT the
`aquacast` extra: per-step units, the member split, and the equal-weight pooling.

Same technique as `test_aquacast_shim_translation.py`: the shim is built with
`object.__new__` around a fake inner that reproduces the declared shape of the real
sub-daily checkpoint (3-hourly branch in `mm` per step, daily branch in `mm/day`, read
off the pinned aquacast). Construction against the REAL package, the packaged yaml and
the import flow live in `test_aquacast_shim.py` (they need the extra).
"""

from __future__ import annotations

import importlib.util
import sys
import tomllib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from random import Random
from typing import Any

import forecast_interface as fi
import numpy as np
import polars as pl
import pytest

from sapphire_flow.adapters.forecast_interface import _ensemble_from_variable_output
from sapphire_flow.exceptions import (
    ConfigurationError,
    ModelOutputError,
    UnsupportedModelRequirementError,
)
from sapphire_flow.models.aquacast import AquacastShim, CmalGlobalSubdailyPT
from sapphire_flow.models.aquacast._shim import (
    _DENSE_LEVELS,
    _POOLED_LEVELS,
    _discharge_scale,
)
from sapphire_flow.models.aquacast._units import (
    m3_per_s_to_mm_per_day,
    m3_per_s_to_mm_per_step,
    mm_per_day_to_m3_per_s,
    mm_per_step_to_m3_per_s,
)
from sapphire_flow.types.enums import AlertEligibility, ModelTier

_REPO = Path(__file__).resolve().parents[3]


def _load_m3_core() -> Any:
    if "m3_core" in sys.modules:
        return sys.modules["m3_core"]
    spec = importlib.util.spec_from_file_location(
        "m3_core", _REPO / "scripts" / "m3_core.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["m3_core"] = module
    spec.loader.exec_module(module)
    return module


core = _load_m3_core()

_ISSUE = datetime(2026, 12, 1, 0, tzinfo=UTC)
_STEP = timedelta(hours=3)
_DAY = timedelta(days=1)
_AREA = 108.0  # km2: 1 mm per 3 h over 108 km2 is exactly 10 m3/s (area / 10.8)
_N_FUTURE = 24
_MEMBERS = tuple(range(21))
_BASIN = fi.SpatialRepresentation.BASIN_AVERAGE


# ---------------------------------------------------------------------------------
# Native requirement: the shape of the real checkpoint (pinned aquacast, 3h in `mm`).
# ---------------------------------------------------------------------------------


def _past(unit: fi.Unit, lookback: int) -> fi.PastKnownVariable:
    return fi.PastKnownVariable(
        lookback=lookback,
        max_nan=0,
        unit=unit,
        aggregation=fi.AggregationMethod.MEAN
        if unit is fi.Unit.DEG_C
        else fi.AggregationMethod.SUM,
    )


def _future(unit: fi.Unit, steps: int) -> fi.FutureKnownVariable:
    return fi.FutureKnownVariable(
        future_steps=steps,
        max_nan=0,
        unit=unit,
        aggregation=fi.AggregationMethod.MEAN
        if unit is fi.Unit.DEG_C
        else fi.AggregationMethod.SUM,
    )


def _branch(depth: fi.Unit, lookback: int, steps: int) -> fi.SpatialInputSpec:
    return fi.SpatialInputSpec(
        data={
            _BASIN: fi.DynamicInputSpec(
                past_known={
                    "aquacast": {
                        "discharge": _past(depth, lookback),
                        "precipitation": _past(depth, lookback),
                        "mean_temperature": _past(fi.Unit.DEG_C, lookback),
                    }
                },
                future_known={
                    "aquacast": {
                        "precipitation": _future(depth, steps),
                        "mean_temperature": _future(fi.Unit.DEG_C, steps),
                    }
                },
            )
        }
    )


def _native_requirement() -> fi.InputRequirement:
    return fi.InputRequirement(
        targets={
            "discharge": fi.TargetSpec(
                unit=fi.Unit.MM,
                representations=frozenset(
                    {
                        fi.OutputRepresentation.QUANTILES,
                        fi.OutputRepresentation.DETERMINISTIC,
                    }
                ),
            )
        },
        dynamic={
            _DAY: _branch(fi.Unit.MM_PER_DAY, 210, 4),
            _STEP: _branch(fi.Unit.MM, 56, _N_FUTURE),
        },
        static={"area"},
    )


# ---------------------------------------------------------------------------------
# A fake inner that COMPUTES its answer from what it was given, so a member that never
# reached it cannot be pooled by accident.
# ---------------------------------------------------------------------------------


def _utc(values: list[datetime]) -> pl.Series:
    return pl.Series(values, dtype=pl.Datetime("us", "UTC"))


def _mm_curve(seed: float, step: int, level: float) -> float:
    return seed + 0.1 * step + 10.0 * level


class _SubdailyInner:
    """mm per 3 h, dense levels: `seed + 0.1 * step + 10 * level`, where `seed` is the
    first 3-hourly future precipitation the pseudo-station was handed."""

    def __init__(
        self,
        *,
        drop: frozenset[str] = frozenset(),
        non_finite: frozenset[str] = frozenset(),
    ) -> None:
        self._non_finite = non_finite
        self.input_requirement = _native_requirement()
        self.artifact_scope = fi.ArtifactScope.GROUP
        self.calls: list[fi.ModelInputs] = []
        self._drop = drop

    def predict(
        self, artifact: object, *, inputs: fi.ModelInputs, issue_datetime: Any, rng: Any
    ) -> fi.ModelResult:
        self.calls.append(inputs)
        stamps = [_ISSUE + _STEP * k for k in range(1, _N_FUTURE + 1)]
        variables: dict[str, dict[str, fi.VariableOutput]] = {}
        for key, station in inputs.stations.items():
            if key in self._drop:
                continue
            future = station.dynamic[_STEP].data[_BASIN].future_known["aquacast"]
            seed = float(future["precipitation"].data["precipitation"][0])
            levels = list(_DENSE_LEVELS)
            frame = pl.DataFrame(
                {
                    "issue_datetime": _utc([_ISSUE] * _N_FUTURE),
                    "datetime": _utc(stamps),
                    **{
                        str(level): [
                            float("nan")
                            if key in self._non_finite and t == 3
                            else _mm_curve(seed, t, level)
                            for t in range(_N_FUTURE)
                        ]
                        for level in levels
                    },
                }
            )
            variables[key] = {
                "discharge": fi.VariableOutput(
                    metadata=fi.VariableMetadata(
                        unit=fi.Unit.MM,
                        timedelta=_STEP,
                        forecast_horizon=_N_FUTURE,
                        offset=0,
                    ),
                    quantiles=fi.QuantileData(quantile_levels=levels, data=frame),
                    status=fi.VariableStatus.SUCCESS,
                )
            }
        return fi.ModelSuccess(
            output=fi.ModelOutput(
                model_name="cmal_global_subdaily_pt",
                issue_datetime=_ISSUE,
                variables=variables,
            )
        )


class _StubSubdaily(CmalGlobalSubdailyPT):
    """Built via `object.__new__`: `AquacastShim.__init__` (the only `aquacast` import)
    never runs."""


def _shim(inner: _SubdailyInner | None = None) -> CmalGlobalSubdailyPT:
    shim = object.__new__(_StubSubdaily)
    shim._model_name = "cmal_global_subdaily_pt"  # noqa: SLF001
    shim._inner = inner or _SubdailyInner()  # noqa: SLF001
    return shim


# ---------------------------------------------------------------------------------
# Canonical inputs, as the adapter would deliver them.
# ---------------------------------------------------------------------------------


def _frame(
    start: datetime, step: timedelta, columns: dict[str, list[float]]
) -> pl.DataFrame:
    n = len(next(iter(columns.values())))
    return pl.DataFrame(
        {"datetime": _utc([start + step * k for k in range(n)]), **columns}
    )


def _series(
    unit: fi.Unit, start: datetime, step: timedelta, columns: dict[str, list[float]]
) -> fi.InputSeries:
    return fi.InputSeries(unit=unit, data=_frame(start, step, columns))


def _leg(
    step: timedelta,
    n_future: int,
    members: tuple[int, ...] | None,
    *,
    discharge_m3s: float = 20.0,
) -> fi.SpatialInputs:
    """One branch: 3 past steps, `n_future` future steps. `members` is None for bare
    (shared) future columns, else one `<name>_<k>` column per member whose first value
    is `k + 1` (so a pseudo-station's seed is its member number + 1)."""
    start = _ISSUE - step * 3

    def future(name: str, base: float) -> dict[str, list[float]]:
        if members is None:
            return {name: [base + 0.01 * i for i in range(n_future)]}
        return {
            f"{name}_{k}": [k + 1.0 + 0.01 * i for i in range(n_future)]
            for k in members
        }

    return fi.SpatialInputs(
        data={
            _BASIN: fi.DynamicInputs(
                past_known={
                    "aquacast": {
                        "discharge": _series(
                            fi.Unit.M3_PER_S,
                            start,
                            step,
                            {"discharge": [discharge_m3s] * 3},
                        ),
                        "precipitation": _series(
                            fi.Unit.MM, start, step, {"precipitation": [1.0] * 3}
                        ),
                        "temperature": _series(
                            fi.Unit.DEG_C, start, step, {"temperature": [5.0] * 3}
                        ),
                    }
                },
                future_known={
                    "aquacast": {
                        "precipitation": _series(
                            fi.Unit.MM, _ISSUE, step, future("precipitation", 1.0)
                        ),
                        "temperature": _series(
                            fi.Unit.DEG_C, _ISSUE, step, future("temperature", 5.0)
                        ),
                    }
                },
            )
        }
    )


def _station(
    *,
    members: tuple[int, ...] | None = _MEMBERS,
    daily_members: tuple[int, ...] | None = _MEMBERS,
    area: float | None = _AREA,
) -> fi.StationInputs:
    static: dict[str, int | float | str] = {} if area is None else {"area": area}
    return fi.StationInputs(
        static=static,
        dynamic={
            _STEP: _leg(_STEP, _N_FUTURE, members),
            _DAY: _leg(_DAY, 4, daily_members),
        },
    )


def _predict(
    shim: CmalGlobalSubdailyPT, stations: dict[str, fi.StationInputs]
) -> fi.ModelResult:
    return shim.predict(
        object(),
        inputs=fi.ModelInputs(stations=stations),
        issue_datetime=_ISSUE,
        rng=Random(0),
    )


def _discharge(result: fi.ModelResult, station: str) -> fi.VariableOutput:
    assert isinstance(result, fi.ModelSuccess)
    return result.output.variables[station]["discharge"]


# ---------------------------------------------------------------------------------
# Units
# ---------------------------------------------------------------------------------


class TestPerStepUnits:
    def test_three_hour_step_is_area_over_ten_point_eight(self) -> None:
        assert mm_per_step_to_m3_per_s(
            1.0, area_km2=_AREA, station="g", step=_STEP
        ) == pytest.approx(10.0)
        assert m3_per_s_to_mm_per_step(
            10.0, area_km2=_AREA, station="g", step=_STEP
        ) == pytest.approx(1.0)

    def test_daily_step_is_bit_identical_to_the_daily_conversion(self) -> None:
        assert mm_per_step_to_m3_per_s(
            2.5, area_km2=86.4, station="g", step=_DAY
        ) == mm_per_day_to_m3_per_s(2.5, area_km2=86.4, station="g")
        assert m3_per_s_to_mm_per_step(
            2.5, area_km2=86.4, station="g", step=_DAY
        ) == m3_per_s_to_mm_per_day(2.5, area_km2=86.4, station="g")

    @pytest.mark.parametrize("step", [_STEP, _DAY])
    def test_discharge_scale_round_trips_at_each_step(self, step: timedelta) -> None:
        there = _discharge_scale(
            area_km2=_AREA, station="g", to_aquacast=True, step=step
        )
        back = _discharge_scale(
            area_km2=_AREA, station="g", to_aquacast=False, step=step
        )
        assert there * back == pytest.approx(1.0)

    def test_declaration_reads_discharge_per_step_as_cubic_metres_per_second(
        self,
    ) -> None:
        requirement = _shim().input_requirement

        for step in (_STEP, _DAY):
            past = requirement.dynamic[step].data[_BASIN].past_known["aquacast"]
            assert past["discharge"].unit is fi.Unit.M3_PER_S
            assert past["discharge"].aggregation is fi.AggregationMethod.MEAN
            assert past["precipitation"].unit is fi.Unit.MM
        assert requirement.targets["discharge"].unit is fi.Unit.M3_PER_S

    def test_inbound_converts_every_dynamic_step_with_its_own_step(self) -> None:
        inner = _SubdailyInner()
        shim = _shim(inner)

        _predict(shim, {"g1": _station(members=(0,), daily_members=(0,))})

        [received] = inner.calls
        [native] = received.stations.values()
        three_hour = native.dynamic[_STEP].data[_BASIN].past_known["aquacast"]
        daily = native.dynamic[_DAY].data[_BASIN].past_known["aquacast"]
        # 20 m3/s over 108 km2: 20 * 10.8 / 108 = 2 mm per 3 h, and
        # 20 * 86.4 / 108 = 16 mm/day
        assert three_hour["discharge"].unit is fi.Unit.MM
        assert three_hour["discharge"].data["discharge"].to_list() == pytest.approx(
            [2.0] * 3
        )
        assert daily["discharge"].unit is fi.Unit.MM_PER_DAY
        assert daily["discharge"].data["discharge"].to_list() == pytest.approx(
            [16.0] * 3
        )
        # precipitation is already `mm` per step at 3 h and relabelled mm/day at 24 h
        assert three_hour["precipitation"].unit is fi.Unit.MM
        assert daily["precipitation"].unit is fi.Unit.MM_PER_DAY

    def test_a_daily_only_shim_still_refuses_a_three_hour_step(self) -> None:
        # `SUB_DAILY` is what lifts the Plan 181 D1 refusal, per class.
        shim = object.__new__(_DailyOnly)
        shim._model_name = "daily"  # noqa: SLF001
        shim._inner = _SubdailyInner()  # noqa: SLF001

        with pytest.raises(ConfigurationError, match="daily"):
            shim.predict(
                object(),
                inputs=fi.ModelInputs(
                    stations={"g1": _station(members=(0,), daily_members=(0,))}
                ),
                issue_datetime=_ISSUE,
                rng=Random(0),
            )

    def test_a_daily_only_shim_refuses_a_three_hour_discharge_alone(self) -> None:
        # Discharge-only station: the precipitation arm cannot be what refuses.
        # Removing the discharge refusal would silently apply a daily factor at 3 h.
        shim = object.__new__(_DailyOnly)
        shim._model_name = "daily"  # noqa: SLF001
        shim._inner = _SubdailyInner()  # noqa: SLF001
        leg = _leg(_STEP, _N_FUTURE, None)
        discharge_only = fi.StationInputs(
            static={"area": _AREA},
            dynamic={
                _STEP: fi.SpatialInputs(
                    data={
                        _BASIN: fi.DynamicInputs(
                            past_known={
                                "aquacast": {
                                    "discharge": leg.data[_BASIN].past_known[
                                        "aquacast"
                                    ]["discharge"]
                                }
                            }
                        )
                    }
                )
            },
        )

        with pytest.raises(ConfigurationError, match="daily"):
            shim.predict(
                object(),
                inputs=fi.ModelInputs(stations={"g1": discharge_only}),
                issue_datetime=_ISSUE,
                rng=Random(0),
            )


class _DailyOnly(AquacastShim):
    pass


# ---------------------------------------------------------------------------------
# Member split and pooling
# ---------------------------------------------------------------------------------


def _expected_pooled_m3s() -> np.ndarray:
    """What M3 / Track B compute for the same members: member curves to m3/s, then
    `m3_core.pool_member_quantiles` at the pooled levels."""
    steps = np.arange(_N_FUTURE)
    dense = np.asarray(_DENSE_LEVELS)
    members = np.stack(
        [
            core.mm_per_step_to_m3s(
                (k + 1.0) + 0.1 * steps[:, None] + 10.0 * dense[None, :], _AREA
            )
            for k in _MEMBERS
        ]
    )
    return core.pool_member_quantiles(members, np.asarray(_POOLED_LEVELS))


class TestMemberSplitAndPooling:
    def test_each_member_reaches_the_inner_as_its_own_pseudo_station(self) -> None:
        inner = _SubdailyInner()

        _predict(_shim(inner), {"g1": _station()})

        [received] = inner.calls
        assert sorted(received.stations) == sorted(f"g1|{k}" for k in _MEMBERS)
        for k in _MEMBERS:
            native = received.stations[f"g1|{k}"]
            three_hour = native.dynamic[_STEP].data[_BASIN].future_known["aquacast"]
            daily = native.dynamic[_DAY].data[_BASIN].future_known["aquacast"]
            # one bare, aquacast-named column each, holding THAT member's values
            assert three_hour["precipitation"].data["precipitation"][0] == k + 1.0
            assert three_hour["mean_temperature"].data.columns == [
                "datetime",
                "mean_temperature",
            ]
            assert daily["precipitation"].data["precipitation"][0] == k + 1.0

    def test_a_bare_daily_leg_is_shared_by_every_member(self) -> None:
        inner = _SubdailyInner()

        _predict(_shim(inner), {"g1": _station(daily_members=None)})

        [received] = inner.calls
        daily_first = {
            native.dynamic[_DAY]
            .data[_BASIN]
            .future_known["aquacast"]["precipitation"]
            .data["precipitation"][0]
            for native in received.stations.values()
        }
        assert daily_first == {1.0}
        assert len(received.stations) == len(_MEMBERS)

    def test_a_station_without_member_columns_runs_as_one_trajectory(self) -> None:
        inner = _SubdailyInner()

        result = _predict(
            _shim(inner), {"g1": _station(members=None, daily_members=None)}
        )

        assert list(inner.calls[0].stations) == ["g1|0"]
        assert _discharge(result, "g1").quantiles is not None

    def test_pooled_output_equals_the_m3_equal_weight_mixture(self) -> None:
        result = _predict(_shim(), {"g1": _station()})

        quantiles = _discharge(result, "g1").quantiles
        assert quantiles is not None
        got = quantiles.data.select([str(level) for level in _POOLED_LEVELS])
        np.testing.assert_allclose(got.to_numpy(), _expected_pooled_m3s(), rtol=1e-12)

    def test_pooled_output_matches_the_pinned_golden(self) -> None:
        # Values from the M3 computation (`m3_core.pool_member_quantiles` over 21
        # members, dense grid 0.01..0.99, 108 km2), steps 0 and 23.
        quantiles = _discharge(_predict(_shim(), {"g1": _station()}), "g1").quantiles
        assert quantiles is not None
        data = quantiles.data
        assert data.row(0, named=True)["0.05"] == pytest.approx(GOLDEN_STEP0["0.05"])
        assert data.row(0, named=True)["0.5"] == pytest.approx(GOLDEN_STEP0["0.5"])
        assert data.row(0, named=True)["0.95"] == pytest.approx(GOLDEN_STEP0["0.95"])
        assert data.row(23, named=True)["0.5"] == pytest.approx(GOLDEN_STEP23["0.5"])

    def test_output_is_seven_levels_by_twenty_four_steps_in_cubic_metres_per_second(
        self,
    ) -> None:
        variable = _discharge(_predict(_shim(), {"g1": _station()}), "g1")

        assert variable.metadata.unit is fi.Unit.M3_PER_S
        assert variable.deterministic is None
        assert variable.trajectories is None
        assert variable.quantiles is not None
        assert variable.quantiles.quantile_levels == [
            0.05,
            0.1,
            0.25,
            0.5,
            0.75,
            0.9,
            0.95,
        ]
        assert variable.quantiles.data.shape == (_N_FUTURE, 2 + 7)

    def test_sap3_accepts_seven_levels_and_refuses_five(self) -> None:
        # The adapter converts the shim's output into a `ForecastEnsemble`, which needs
        # >= 7 levels spanning 0.05 .. 0.95; M3's five levels cannot be stored.
        variable = _discharge(_predict(_shim(), {"g1": _station()}), "g1")
        ensemble = _ensemble_from_variable_output(
            station_id="g1",  # type: ignore[arg-type]
            parameter="discharge",
            issue_datetime=_ISSUE,
            var_output=variable,
        )
        assert ensemble.forecast_horizon_steps == _N_FUTURE

        quantiles = variable.quantiles
        assert quantiles is not None
        five = [0.05, 0.25, 0.5, 0.75, 0.95]
        short = variable.model_copy(
            update={
                "quantiles": fi.QuantileData(
                    quantile_levels=five,
                    data=quantiles.data.select(
                        "issue_datetime", "datetime", *[str(q) for q in five]
                    ),
                )
            }
        )
        with pytest.raises(ModelOutputError):
            _ensemble_from_variable_output(
                station_id="g1",  # type: ignore[arg-type]
                parameter="discharge",
                issue_datetime=_ISSUE,
                var_output=short,
            )


class TestTrainingIsRefused:
    def test_train_and_retrain_refuse_explicitly(self) -> None:
        shim = _shim()
        inputs = fi.ModelInputs(stations={"g1": _station()})

        with pytest.raises(UnsupportedModelRequirementError, match="Plan 806"):
            shim.train(inputs, config={}, rng=Random(0))
        with pytest.raises(UnsupportedModelRequirementError, match="Plan 806"):
            shim.retrain(object(), inputs, config={}, rng=Random(0))  # type: ignore[arg-type]


class TestAnticipatedFailuresAreReturned:
    """FI adherence: a gap in one station's inputs is returned, never raised."""

    def test_ragged_member_sets_fail_that_station_only(self) -> None:
        ragged = _station(members=_MEMBERS[:-1], daily_members=_MEMBERS)

        result = _predict(_shim(), {"bad": ragged, "good": _station()})

        assert isinstance(result, fi.ModelSuccess)
        assert _discharge(result, "good").status is fi.VariableStatus.SUCCESS
        failed = _discharge(result, "bad")
        assert failed.status is fi.VariableStatus.FAILURE
        assert fi.ForecastFlag.DATA_AVAILABILITY in failed.flags

    def test_every_station_ragged_is_a_model_failure(self) -> None:
        ragged = _station(members=_MEMBERS[:-1], daily_members=_MEMBERS)

        result = _predict(_shim(), {"bad": ragged})

        assert isinstance(result, fi.ModelFailure)
        assert result.cause is fi.FailureCause.INPUT_DATA

    def test_a_member_the_model_did_not_answer_fails_the_station(self) -> None:
        shim = _shim(_SubdailyInner(drop=frozenset({"short|3"})))

        result = _predict(shim, {"short": _station(), "full": _station()})

        assert _discharge(result, "short").status is fi.VariableStatus.FAILURE
        assert _discharge(result, "full").status is fi.VariableStatus.SUCCESS

    def test_a_non_finite_pooled_quantile_fails_the_station_never_rows(self) -> None:
        shim = _shim(_SubdailyInner(non_finite=frozenset({"nan|5"})))

        result = _predict(shim, {"nan": _station(), "ok": _station()})

        failed = _discharge(result, "nan")
        assert failed.status is fi.VariableStatus.FAILURE
        assert failed.quantiles is None
        assert _discharge(result, "ok").status is fi.VariableStatus.SUCCESS

    def test_a_missing_area_fails_the_station_not_the_batch(self) -> None:
        result = _predict(_shim(), {"noarea": _station(area=None), "ok": _station()})

        assert _discharge(result, "noarea").status is fi.VariableStatus.FAILURE
        assert _discharge(result, "ok").status is fi.VariableStatus.SUCCESS


# ---------------------------------------------------------------------------------
# Declaration
# ---------------------------------------------------------------------------------


class TestDeclaration:
    def test_is_classified_evaluation_only(self) -> None:
        assert (
            CmalGlobalSubdailyPT.alert_eligibility
            is AlertEligibility.NO_EVENT_INFORMATION
        )
        assert CmalGlobalSubdailyPT.model_tier is ModelTier.SKILL

    def test_declares_ensemble_forcing_in_every_branch_and_quantiles_only(self) -> None:
        requirement = _shim().input_requirement

        for step in (_STEP, _DAY):
            future = requirement.dynamic[step].data[_BASIN].future_known["aquacast"]
            assert {v.ensemble_mode for v in future.values()} == {
                fi.EnsembleMode.ENSEMBLE
            }
        assert requirement.targets["discharge"].representations == frozenset(
            {fi.OutputRepresentation.QUANTILES}
        )

    def test_the_inner_is_asked_for_the_dense_grid_and_seven_levels_are_a_subset(
        self,
    ) -> None:
        assert CmalGlobalSubdailyPT.INFERENCE_QUANTILE_LEVELS == _DENSE_LEVELS
        assert len(_DENSE_LEVELS) == 99
        dense = {round(float(x), 6) for x in core.dense_levels(99)}
        assert dense == set(_DENSE_LEVELS)
        assert dense >= set(_POOLED_LEVELS)

    def test_entry_point_is_registered_in_pyproject(self) -> None:
        project = tomllib.loads((_REPO / "pyproject.toml").read_text())
        entry_points = project["project"]["entry-points"]["sapphire_flow.models"]
        assert (
            entry_points["cmal_global_subdaily_pt"]
            == "sapphire_flow.models.aquacast:CmalGlobalSubdailyPT"
        )


GOLDEN_STEP0: dict[str, float] = {"0.05": 51.0, "0.5": 160.0, "0.95": 269.0}
GOLDEN_STEP23: dict[str, float] = {"0.5": 183.0}
