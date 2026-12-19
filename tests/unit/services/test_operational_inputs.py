from __future__ import annotations

import random
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from structlog.testing import capture_logs

from sapphire_flow.exceptions import ConfigurationError
from sapphire_flow.services.caravan_statics import CARAVAN_PREFIX
from sapphire_flow.services.operational_inputs import (
    _aggregate_nwp_records_to_time_step,
    _AggregatedNwpPoint,
    _broadcast_deterministic_features_to_members,
    _filter_and_cap_daily_records,
    _pivot_nwp_records,
    assemble_station_operational_inputs,
    build_superset_requirements,
    load_warm_up_state,
    station_cycle_past_target_gaps,
)
from sapphire_flow.types.basin import Basin
from sapphire_flow.types.datetime import UtcDatetime, ensure_utc
from sapphire_flow.types.enums import (
    EnsembleMode,
    PastTargetGaps,
    SpatialRepresentation,
    StaticNaming,
    WarmUpSource,
    WeatherSourceRole,
    WeatherSourceStatus,
)
from sapphire_flow.types.ids import BasinId, ModelId, StationId
from sapphire_flow.types.model import ModelDataRequirements
from sapphire_flow.types.weather import WeatherForecastRecord
from tests.conftest import (
    make_observation,
    make_observations,
    make_raw_historical_forcing,
    make_station_config,
)
from tests.fakes.fake_adapters import FakeWeatherReanalysisSource
from tests.fakes.fake_models import FakeStationForecastModel
from tests.fakes.fake_stores import (
    FakeBasinStore,
    FakeModelStateStore,
    FakeObservationStore,
    FakeStationStore,
    FakeWeatherForecastStore,
)

_STEP = timedelta(hours=24)
_ISSUE = ensure_utc(datetime(2026, 1, 10, tzinfo=UTC))
_CYCLE = ensure_utc(datetime(2026, 1, 9, 18, tzinfo=UTC))  # 6h before issue
_NOW = ensure_utc(datetime(2026, 1, 10, 1, tzinfo=UTC))  # 1h after issue
_NWP_SOURCE = "icon_ch2_eps"
_MODEL_ID = ModelId("fake_station_model")
_LOOKBACK = 5  # days worth for test (model has 720 steps default but we patch)


def _utc(year: int, month: int, day: int, hour: int = 0) -> UtcDatetime:
    return ensure_utc(datetime(year, month, day, hour, tzinfo=UTC))


def _clock() -> UtcDatetime:
    return _NOW


def _make_nwp_records(
    station_id: StationId,
    cycle_time: UtcDatetime,
    start: UtcDatetime,
    n_steps: int,
    parameters: list[str] | None = None,
    n_members: int = 3,
) -> list[WeatherForecastRecord]:
    params = parameters or ["precipitation", "temperature"]
    records = []
    for step in range(n_steps):
        vt = ensure_utc(
            datetime.fromtimestamp(start.timestamp() + (step + 1) * 3600, tz=UTC)
        )
        for param in params:
            for m in range(n_members):
                records.append(
                    WeatherForecastRecord(
                        id=uuid4(),
                        station_id=station_id,
                        nwp_source=_NWP_SOURCE,
                        cycle_time=cycle_time,
                        valid_time=vt,
                        parameter=param,
                        spatial_type=SpatialRepresentation.BASIN_AVERAGE,
                        band_id=None,
                        member_id=m,
                        value=float(step + m),
                        created_at=_NOW,
                    )
                )
    return records


def _seed_forcing(
    source: FakeWeatherReanalysisSource,
    station_id: StationId,
    start: UtcDatetime,
    n_days: int,
    parameters: list[str] | None = None,
) -> None:
    params = parameters or ["precipitation", "temperature"]
    records = []
    for i in range(n_days * 24):
        ts = ensure_utc(datetime.fromtimestamp(start.timestamp() + i * 3600, tz=UTC))
        for param in params:
            records.append(
                make_raw_historical_forcing(
                    station_id=station_id,
                    parameter=param,
                    valid_time=ts,
                    value=float(i % 10),
                )
            )
    source.set_records(records)


class _SmallModelRequirements:
    """Minimal wrapper to override lookback_steps for faster tests."""

    from sapphire_flow.types.enums import ArtifactScope
    from sapphire_flow.types.model import ModelDataRequirements

    artifact_scope = ArtifactScope.STATION

    data_requirements = FakeStationForecastModel.data_requirements.__class__(
        target_parameters=frozenset({"discharge"}),
        past_dynamic_features=frozenset({"precipitation", "temperature"}),
        future_dynamic_features=frozenset({"precipitation", "temperature"}),
        static_features=frozenset(),
        supported_time_steps=frozenset({timedelta(hours=1)}),
        lookback_steps=10,
        forecast_horizon_steps=5,
        spatial_input_type=SpatialRepresentation.POINT,
    )

    def train(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        return b""

    def predict(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        return ({}, None)

    def serialize_artifact(self, artifact):  # type: ignore[no-untyped-def]
        return b""

    def deserialize_artifact(self, raw):  # type: ignore[no-untyped-def]
        return raw


def _make_model() -> _SmallModelRequirements:
    return _SmallModelRequirements()


def _make_stores_and_sources(
    station_id: StationId,
    with_nwp: bool = True,
    with_obs: bool = True,
    with_state: bool = True,
    state_age_hours: float = 1.0,
    n_obs: int = 20,
    n_nwp_steps: int = 120,
) -> tuple:
    station_store = FakeStationStore()
    basin_store = FakeBasinStore()
    obs_store = FakeObservationStore()
    nwp_store = FakeWeatherForecastStore()
    state_store = FakeModelStateStore()
    reanalysis = FakeWeatherReanalysisSource()

    station_cfg = make_station_config(station_id=station_id)
    station_store.store_station(station_cfg)
    from sapphire_flow.types.station import StationWeatherSource

    station_store.store_weather_source(
        StationWeatherSource(
            station_id=station_id,
            nwp_source=_NWP_SOURCE,
            extraction_type=SpatialRepresentation.BASIN_AVERAGE,
            status=WeatherSourceStatus.ACTIVE,
            role=WeatherSourceRole.FORECAST,
        )
    )

    if with_obs:
        obs_start = ensure_utc(_ISSUE - n_obs * timedelta(hours=1))

        obs = make_observations(
            n=n_obs,
            station_id=station_id,
            parameter="discharge",
            start=obs_start,
            interval=timedelta(hours=1),
        )
        obs_store.store_observations(obs)
        # Seed reanalysis for past_dynamic
        _seed_forcing(reanalysis, station_id, obs_start, n_days=2)

    if with_nwp:
        nwp_records = _make_nwp_records(
            station_id=station_id,
            cycle_time=_CYCLE,
            start=_ISSUE,
            n_steps=n_nwp_steps,
        )
        nwp_store.store_weather_forecasts(nwp_records)

    if with_state:
        state_time = ensure_utc(
            datetime.fromtimestamp(_NOW.timestamp() - state_age_hours * 3600, tz=UTC)
        )
        state_store.store_state(station_id, _MODEL_ID, state_time, b"state_bytes")

    return station_store, basin_store, obs_store, nwp_store, state_store, reanalysis


class TestPastForcingTailReachesTheWindowThroughTheAssembler:
    """Plan 261 T1, independent review 2026-09-09 (major): the fill's own unit
    tests call the helper directly, so removing the call from the assembler --
    or passing it an empty parameter list -- left them all green. These exercise
    the PRODUCTION route.
    """

    @staticmethod
    def _short_reanalysis(
        reanalysis: FakeWeatherReanalysisSource, sid: StationId, *, missing_tail: int
    ) -> None:
        """Hourly reanalysis over the aligned window, stopping `missing_tail`
        buckets short of its end -- the real MeteoSwiss publication lag."""
        window_start = ensure_utc(
            _ISSUE
            - _SmallModelRequirements.data_requirements.lookback_steps
            * timedelta(hours=1)
        )
        records = []
        step = 0
        while True:
            ts = ensure_utc(window_start + step * timedelta(hours=1))
            if ts >= ensure_utc(_ISSUE - missing_tail * timedelta(hours=1)):
                break
            for param in ("precipitation", "temperature"):
                records.append(
                    make_raw_historical_forcing(
                        station_id=sid, parameter=param, valid_time=ts, value=1.0
                    )
                )
            step += 1
        reanalysis.set_records(records)

    @staticmethod
    def _tail_forecasts(
        sid: StationId, *, missing_tail: int
    ) -> list[WeatherForecastRecord]:
        records = []
        for back in range(1, missing_tail + 1):
            vt = ensure_utc(_ISSUE - back * timedelta(hours=1))
            for param in ("precipitation", "temperature"):
                records.append(
                    WeatherForecastRecord(
                        id=uuid4(),
                        station_id=sid,
                        nwp_source=_NWP_SOURCE,
                        cycle_time=_CYCLE,
                        valid_time=vt,
                        parameter=param,
                        spatial_type=SpatialRepresentation.BASIN_AVERAGE,
                        band_id=None,
                        member_id=0,
                        value=7.0,
                        created_at=_NOW,
                    )
                )
        return records

    def _assemble(
        self,
        sid: StationId,
        *,
        seed_tail: bool,
        missing_tail: int = 2,
        issue_time: UtcDatetime | None = None,
        extra_records: list[WeatherForecastRecord] | None = None,
    ):
        (station_store, basin_store, obs_store, nwp_store, state_store, reanalysis) = (
            _make_stores_and_sources(sid)
        )
        # The shared fixture registers only a FORECAST-role source, and
        # `fetch_reanalysis_bindings` returns REANALYSIS-role ones — so
        # `past_dynamic` is empty in every test built on it alone. This route
        # needs a real reanalysis binding.
        from sapphire_flow.types.station import StationWeatherSource

        station_store.store_weather_source(
            StationWeatherSource(
                station_id=sid,
                # A DIFFERENT source name: one nwp_source serves exactly one
                # role per station. The fill reads the FORECAST source; this
                # binding is what makes the reanalysis leg non-empty at all.
                nwp_source="meteoswiss_rprelimd",
                extraction_type=SpatialRepresentation.BASIN_AVERAGE,
                status=WeatherSourceStatus.ACTIVE,
                role=WeatherSourceRole.REANALYSIS,
            )
        )
        self._short_reanalysis(reanalysis, sid, missing_tail=missing_tail)
        if seed_tail:
            nwp_store.store_weather_forecasts(
                self._tail_forecasts(sid, missing_tail=missing_tail)
            )
        if extra_records:
            nwp_store.store_weather_forecasts(extra_records)
        return assemble_station_operational_inputs(
            station_id=sid,
            model=_make_model(),
            model_id=_MODEL_ID,
            issue_time=issue_time or _ISSUE,
            cycle_time=_CYCLE,
            nwp_source=_NWP_SOURCE,
            forcing_source=reanalysis,
            weather_forecast_store=nwp_store,
            obs_store=obs_store,
            station_store=station_store,
            basin_store=basin_store,
            model_state_store=state_store,
            clock=_clock,
            forecast_horizon_steps=5,
            time_step=timedelta(hours=1),
        )

    def test_past_forcing_reaches_the_window_end_when_forecasts_cover_the_lag(
        self,
    ) -> None:
        sid = StationId(uuid4())

        result = self._assemble(sid, seed_tail=True)

        assert result is not None
        past_dynamic = result[0].data.past_dynamic
        last = ensure_utc(max(past_dynamic.get_column("timestamp").to_list()))
        assert last == ensure_utc(_ISSUE - timedelta(hours=1))
        assert past_dynamic.height == result[0].data.past_targets.height

    def test_the_fill_stops_at_the_aligned_bound_not_the_issue_time(self) -> None:
        """Independent review 2026-09-10 (major). Both assembler tests used a
        bucket-ALIGNED issue time, so `past_targets_end == issue_time` and
        mutating either call site to `window_end=issue_time` left the suite
        green — reinstating the very defect review round 2 fixed.

        An hourly model issued at 00:30 makes them differ: the aligned bound is
        00:00, and a stored forecast AT 00:00 is the bait. Filling to the issue
        time would append that in-progress bucket and leave `past_dynamic` one
        row taller than `past_targets`.
        """
        sid = StationId(uuid4())
        bait = [
            WeatherForecastRecord(
                id=uuid4(),
                station_id=sid,
                nwp_source=_NWP_SOURCE,
                cycle_time=ensure_utc(_ISSUE - timedelta(hours=6)),
                valid_time=_ISSUE,  # exactly the aligned bound
                parameter=param,
                spatial_type=SpatialRepresentation.BASIN_AVERAGE,
                band_id=None,
                member_id=0,
                value=9.0,
                created_at=_NOW,
            )
            for param in ("precipitation", "temperature")
        ]

        result = self._assemble(
            sid,
            seed_tail=True,
            issue_time=ensure_utc(_ISSUE + timedelta(minutes=30)),
            extra_records=bait,
        )

        assert result is not None
        past_dynamic = result[0].data.past_dynamic
        timestamps = [
            ensure_utc(ts) for ts in past_dynamic.get_column("timestamp").to_list()
        ]
        assert _ISSUE not in timestamps, "the in-progress bucket must never be appended"
        assert max(timestamps) == ensure_utc(_ISSUE - timedelta(hours=1))
        assert past_dynamic.height == result[0].data.past_targets.height

    def test_past_forcing_stays_short_when_no_forecast_covers_the_lag(self) -> None:
        """The discriminating half: same assembler, same lag, no stored
        forecasts. Without this the test above would pass on an assembler that
        never calls the fill at all."""
        sid = StationId(uuid4())

        result = self._assemble(sid, seed_tail=False)

        assert result is not None
        past_dynamic = result[0].data.past_dynamic
        last = ensure_utc(max(past_dynamic.get_column("timestamp").to_list()))
        assert last == ensure_utc(_ISSUE - timedelta(hours=3))


class TestAssembleStationOperationalInputs:
    def test_happy_path_returns_inputs_and_fresh_metadata(self) -> None:
        sid = StationId(uuid4())
        model = _make_model()
        station_store, basin_store, obs_store, nwp_store, state_store, reanalysis = (
            _make_stores_and_sources(sid, state_age_hours=1.0)
        )

        result = assemble_station_operational_inputs(
            station_id=sid,
            model=model,
            model_id=_MODEL_ID,
            issue_time=_ISSUE,
            cycle_time=_CYCLE,
            nwp_source=_NWP_SOURCE,
            forcing_source=reanalysis,
            weather_forecast_store=nwp_store,
            obs_store=obs_store,
            station_store=station_store,
            basin_store=basin_store,
            model_state_store=state_store,
            clock=_clock,
            forecast_horizon_steps=120,
            time_step=timedelta(hours=1),
        )

        assert result is not None
        inputs, metadata = result
        assert inputs.station_id == sid
        assert inputs.issue_time == _ISSUE
        assert inputs.forecast_horizon_steps == 120
        assert not inputs.data.past_targets.is_empty()
        assert not inputs.data.future_dynamic.is_empty()
        assert metadata.warm_up_source == WarmUpSource.FRESH
        assert metadata.warm_up_state_age_hours is not None
        assert metadata.warm_up_state_age_hours < 24.0
        # Plan 148 D2: the state BYTES are no longer carried on
        # ``OperationalInputMetadata`` — only source/age provenance (still
        # needed by the GROUP path) survive the assembler. ``prior_state``
        # travels only via each assignment's own ``ModelRunContext``.
        assert not hasattr(metadata, "prior_state")
        assert metadata.nwp_age_hours > 0

    def test_missing_nwp_returns_inputs_with_empty_future_dynamic_not_none(
        self,
    ) -> None:
        """Plan 145 D3.2d: the assembly ``return None`` trap is relaxed. An empty
        future-NWP read no longer aborts the WHOLE assembly (which used to skip
        the station's non-NWP models too, Problem §3.4) — it advances with an
        EMPTY ``future_dynamic`` frame so the per-model ``assess_future_coverage``
        gate (not this guard) is what suppresses the NWP-fed model. This is a
        general fix (not snow-specific) that also repairs the identical
        IFS-absent station skip."""
        sid = StationId(uuid4())
        model = _make_model()
        station_store, basin_store, obs_store, nwp_store, state_store, reanalysis = (
            _make_stores_and_sources(sid, with_nwp=False)
        )

        with capture_logs() as logs:
            result = assemble_station_operational_inputs(
                station_id=sid,
                model=model,
                model_id=_MODEL_ID,
                issue_time=_ISSUE,
                cycle_time=_CYCLE,
                nwp_source=_NWP_SOURCE,
                forcing_source=reanalysis,
                weather_forecast_store=nwp_store,
                obs_store=obs_store,
                station_store=station_store,
                basin_store=basin_store,
                model_state_store=state_store,
                clock=_clock,
                forecast_horizon_steps=120,
                time_step=timedelta(hours=1),
            )

        assert result is not None
        inputs, _ = result
        assert inputs.data.future_dynamic.is_empty()
        # Still logs the gap (unchanged observability) — just no longer aborts.
        assert any(e.get("event") == "operational_inputs.no_nwp" for e in logs)

    def test_missing_observations_returns_inputs_with_none_staleness(self) -> None:
        sid = StationId(uuid4())
        model = _make_model()
        station_store, basin_store, obs_store, nwp_store, state_store, reanalysis = (
            _make_stores_and_sources(sid, with_obs=False)
        )

        result = assemble_station_operational_inputs(
            station_id=sid,
            model=model,
            model_id=_MODEL_ID,
            issue_time=_ISSUE,
            cycle_time=_CYCLE,
            nwp_source=_NWP_SOURCE,
            forcing_source=reanalysis,
            weather_forecast_store=nwp_store,
            obs_store=obs_store,
            station_store=station_store,
            basin_store=basin_store,
            model_state_store=state_store,
            clock=_clock,
            forecast_horizon_steps=120,
            time_step=timedelta(hours=1),
        )

        assert result is not None
        _, metadata = result
        assert metadata.observation_staleness_hours is None

    def test_stale_warm_up_state_returns_snapshot(self) -> None:
        sid = StationId(uuid4())
        model = _make_model()
        station_store, basin_store, obs_store, nwp_store, state_store, reanalysis = (
            _make_stores_and_sources(sid, state_age_hours=30.0)
        )

        result = assemble_station_operational_inputs(
            station_id=sid,
            model=model,
            model_id=_MODEL_ID,
            issue_time=_ISSUE,
            cycle_time=_CYCLE,
            nwp_source=_NWP_SOURCE,
            forcing_source=reanalysis,
            weather_forecast_store=nwp_store,
            obs_store=obs_store,
            station_store=station_store,
            basin_store=basin_store,
            model_state_store=state_store,
            clock=_clock,
            forecast_horizon_steps=120,
            time_step=timedelta(hours=1),
        )

        assert result is not None
        _, metadata = result
        assert metadata.warm_up_source == WarmUpSource.SNAPSHOT
        assert metadata.warm_up_state_age_hours is not None
        assert metadata.warm_up_state_age_hours >= 24.0

    def test_no_warm_up_state_returns_cold_start(self) -> None:
        sid = StationId(uuid4())
        model = _make_model()
        station_store, basin_store, obs_store, nwp_store, state_store, reanalysis = (
            _make_stores_and_sources(sid, with_state=False)
        )

        result = assemble_station_operational_inputs(
            station_id=sid,
            model=model,
            model_id=_MODEL_ID,
            issue_time=_ISSUE,
            cycle_time=_CYCLE,
            nwp_source=_NWP_SOURCE,
            forcing_source=reanalysis,
            weather_forecast_store=nwp_store,
            obs_store=obs_store,
            station_store=station_store,
            basin_store=basin_store,
            model_state_store=state_store,
            clock=_clock,
            forecast_horizon_steps=120,
            time_step=timedelta(hours=1),
        )

        assert result is not None
        _, metadata = result
        assert metadata.warm_up_source == WarmUpSource.COLD_START
        assert metadata.warm_up_state_age_hours is None
        assert not hasattr(metadata, "prior_state")

    def test_empty_past_dynamic_features_skips_reanalysis(self) -> None:
        from sapphire_flow.types.enums import ArtifactScope
        from sapphire_flow.types.model import ModelDataRequirements

        class _NoPastDynamicModel:
            artifact_scope = ArtifactScope.STATION
            data_requirements = ModelDataRequirements(
                target_parameters=frozenset({"discharge"}),
                past_dynamic_features=frozenset(),
                future_dynamic_features=frozenset({"precipitation"}),
                static_features=frozenset(),
                supported_time_steps=frozenset({timedelta(hours=1)}),
                lookback_steps=10,
                forecast_horizon_steps=5,
                spatial_input_type=SpatialRepresentation.POINT,
            )

            def train(self, *a, **kw):  # type: ignore[no-untyped-def]
                return b""

            def predict(self, *a, **kw):  # type: ignore[no-untyped-def]
                return ({}, None)

            def serialize_artifact(self, a):  # type: ignore[no-untyped-def]
                return b""

            def deserialize_artifact(self, r):  # type: ignore[no-untyped-def]
                return r

        sid = StationId(uuid4())
        station_store, basin_store, obs_store, nwp_store, state_store, _ = (
            _make_stores_and_sources(sid)
        )
        # Use a reanalysis that would fail if called — pass empty one
        empty_reanalysis = FakeWeatherReanalysisSource(records=[])

        # Seed NWP with only "precipitation"
        nwp_store2 = FakeWeatherForecastStore()
        nwp_records = _make_nwp_records(
            station_id=sid,
            cycle_time=_CYCLE,
            start=_ISSUE,
            n_steps=10,
            parameters=["precipitation"],
            n_members=1,
        )
        nwp_store2.store_weather_forecasts(nwp_records)

        result = assemble_station_operational_inputs(
            station_id=sid,
            model=_NoPastDynamicModel(),  # type: ignore[arg-type]
            model_id=_MODEL_ID,
            issue_time=_ISSUE,
            cycle_time=_CYCLE,
            nwp_source=_NWP_SOURCE,
            forcing_source=empty_reanalysis,
            weather_forecast_store=nwp_store2,
            obs_store=obs_store,
            station_store=station_store,
            basin_store=basin_store,
            model_state_store=state_store,
            clock=_clock,
            forecast_horizon_steps=10,
            time_step=timedelta(hours=1),
        )

        assert result is not None
        inputs, _ = result
        assert inputs.data.past_dynamic.is_empty()


class TestOperationalInputsPastTargetsAreCompleteUtcCalendarBuckets:
    """Plan 228 D4 (Non-goals RETRACTED — this was live, not a non-goal): at
    a non-midnight NWP cycle (06/12/18Z), the most recent ``past_targets``
    bucket must never be a partial day presented as a full one — measured
    live on the mac-mini: 37 rows where a full day is 144."""

    def test_partial_trailing_day_is_excluded_not_averaged_in(self) -> None:
        sid = StationId(uuid4())
        model = _make_model()
        station_store, basin_store, obs_store, nwp_store, state_store, reanalysis = (
            _make_stores_and_sources(sid, with_obs=False, with_nwp=False)
        )

        time_step = timedelta(days=1)
        lookback_steps = model.data_requirements.lookback_steps
        issue_time = _utc(2026, 1, 20, hour=6)
        day_midnight = _utc(2026, 1, 20)

        data_start = ensure_utc(issue_time - (lookback_steps + 2) * time_step)
        background = make_observations(
            n=(lookback_steps + 2) * 24 * 6,
            station_id=sid,
            parameter="discharge",
            start=data_start,
            interval=timedelta(minutes=10),
        )
        # Day-of-cycle's own partial window [00:00, 06:00) — a sentinel value
        # that must never surface in past_targets. Buggy (pre-D4) code
        # fetched observations up to `issue_time` unaligned, forming a
        # spurious "full day" bucket from only these 6 hours.
        partial_day = [
            make_observation(
                station_id=sid,
                parameter="discharge",
                timestamp=ensure_utc(day_midnight + timedelta(hours=h)),
                value=999.0,
                rng=random.Random(2000 + h),
            )
            for h in range(6)
        ]
        obs_store.store_observations(background + partial_day)

        result = assemble_station_operational_inputs(
            station_id=sid,
            model=model,
            model_id=_MODEL_ID,
            issue_time=issue_time,
            cycle_time=issue_time,
            nwp_source=_NWP_SOURCE,
            forcing_source=reanalysis,
            weather_forecast_store=nwp_store,
            obs_store=obs_store,
            station_store=station_store,
            basin_store=basin_store,
            model_state_store=state_store,
            clock=lambda: issue_time,
            forecast_horizon_steps=5,
            time_step=time_step,
        )

        assert result is not None
        inputs, _ = result
        past_targets = inputs.data.past_targets.sort("timestamp")

        assert 999.0 not in past_targets["discharge"].to_list(), (
            "past_targets contains a value built from the partial "
            "[00:00, 06:00) day-of-cycle window"
        )
        for ts in past_targets["timestamp"]:
            assert ts.hour == 0 and ts.minute == 0 and ts.second == 0
            assert ts < issue_time
        assert past_targets.height == lookback_steps

    def test_freshness_reflects_the_partial_bucket_not_the_aligned_window(
        self,
    ) -> None:
        """Review fixer round (major): D4 aligns/truncates `past_targets`
        to exclude the current, still-forming UTC-calendar bucket — correct
        for the MODEL data, but `observation_staleness_hours` was computed
        from that same truncated collection. At a 06Z cycle with a fresh
        reading minutes old, staleness was measured from ~yesterday
        midnight instead — ~6.2h stale, crossing the default warning
        threshold for no real reason. Freshness must reflect the latest
        RAW observation, independent of the aligned model window.
        """
        sid = StationId(uuid4())
        model = _make_model()
        station_store, basin_store, obs_store, nwp_store, state_store, reanalysis = (
            _make_stores_and_sources(sid, with_obs=False, with_nwp=False)
        )

        time_step = timedelta(days=1)
        lookback_steps = model.data_requirements.lookback_steps
        issue_time = _utc(2026, 1, 20, hour=6)

        data_start = ensure_utc(issue_time - (lookback_steps + 2) * time_step)
        background = make_observations(
            n=(lookback_steps + 2) * 24 * 6,
            station_id=sid,
            parameter="discharge",
            start=data_start,
            interval=timedelta(minutes=10),
        )
        # A fresh reading 10 minutes before issue_time — inside the
        # partial, not-yet-complete UTC-calendar bucket that `past_targets`
        # correctly excludes.
        fresh_obs = make_observation(
            station_id=sid,
            parameter="discharge",
            timestamp=ensure_utc(issue_time - timedelta(minutes=10)),
            value=42.0,
        )
        obs_store.store_observations(background + [fresh_obs])

        result = assemble_station_operational_inputs(
            station_id=sid,
            model=model,
            model_id=_MODEL_ID,
            issue_time=issue_time,
            cycle_time=issue_time,
            nwp_source=_NWP_SOURCE,
            forcing_source=reanalysis,
            weather_forecast_store=nwp_store,
            obs_store=obs_store,
            station_store=station_store,
            basin_store=basin_store,
            model_state_store=state_store,
            clock=lambda: issue_time,
            forecast_horizon_steps=5,
            time_step=time_step,
        )

        assert result is not None
        _, metadata = result
        assert metadata.observation_staleness_hours is not None
        assert metadata.observation_staleness_hours < 1.0, (
            "expected freshness to reflect the 10-minute-old raw reading, "
            f"got {metadata.observation_staleness_hours}h — freshness was "
            "computed from the aligned/truncated past_targets window "
            "instead of the latest raw observation"
        )


class TestOperationalInputsCadenceMismatchSkipsGracefully:
    """Plan 228 review fixer round (major): a real BAFU/SwissMetNet lookback
    window can legitimately contain an isolated missing bucket (a
    sensor/comms gap) — hindcast already treats that as insufficient data
    for one step, never a bug. The live operational cycle must get the
    SAME treatment: ``assemble_station_operational_inputs`` returns
    ``None`` (a clean per-cycle skip — the caller's ``inputs_result is
    None`` branch, not its generic ``except Exception`` that counts a
    station as FAILED) rather than letting ``validate_time_step_cadence``'s
    ``ConfigurationError`` propagate undifferentiated."""

    def test_isolated_missing_daily_bucket_returns_none_not_raises(self) -> None:
        sid = StationId(uuid4())
        model = _make_model()
        station_store, basin_store, obs_store, nwp_store, state_store, reanalysis = (
            _make_stores_and_sources(sid, with_obs=False, with_nwp=False)
        )

        issue_time = _utc(2026, 1, 20)
        data_start = ensure_utc(issue_time - timedelta(days=10))
        days = [1, 2, 3, 5, 6, 7, 8, 9, 10]  # day 4 missing — isolated gap
        obs = [
            make_observation(
                station_id=sid,
                parameter="discharge",
                timestamp=ensure_utc(data_start + timedelta(days=d - 1)),
                rng=random.Random(d),
            )
            for d in days
        ]
        obs_store.store_observations(obs)

        with capture_logs() as logs:
            result = assemble_station_operational_inputs(
                station_id=sid,
                model=model,
                model_id=_MODEL_ID,
                issue_time=issue_time,
                cycle_time=issue_time,
                nwp_source=_NWP_SOURCE,
                forcing_source=reanalysis,
                weather_forecast_store=nwp_store,
                obs_store=obs_store,
                station_store=station_store,
                basin_store=basin_store,
                model_state_store=state_store,
                clock=lambda: issue_time,
                forecast_horizon_steps=5,
                time_step=timedelta(days=1),
            )

        assert result is None
        skip_events = [
            e
            for e in logs
            if e.get("event") == "operational_inputs.cadence_mismatch_skip"
        ]
        assert skip_events


class TestAssembleStationOperationalInputsResolvesCaravanStatics:
    """Plan 155 round-2 review MAJOR ("test surface"): no Caravan test
    reached the real `assemble_station_operational_inputs` boundary --
    locked directly here, including the fallback-chain `static_naming_models`
    per-model scoping (`services/caravan_statics.py::resolve_shared_static_frame`)
    the fixer round added."""

    def _caravan_model(self) -> object:
        class _CaravanModel(_SmallModelRequirements):
            static_naming = StaticNaming.CARAVAN
            data_requirements = _SmallModelRequirements.data_requirements.__class__(
                target_parameters=frozenset({"discharge"}),
                past_dynamic_features=frozenset({"precipitation", "temperature"}),
                future_dynamic_features=frozenset({"precipitation", "temperature"}),
                static_features=frozenset({"area"}),
                supported_time_steps=frozenset({timedelta(hours=1)}),
                lookback_steps=10,
                forecast_horizon_steps=5,
                spatial_input_type=SpatialRepresentation.POINT,
            )

        return _CaravanModel()

    def _native_model_declaring_area(self) -> object:
        class _NativeModel(_SmallModelRequirements):
            # No `static_naming` declared -- defaults to StaticNaming.NATIVE.
            data_requirements = _SmallModelRequirements.data_requirements.__class__(
                target_parameters=frozenset({"discharge"}),
                past_dynamic_features=frozenset({"precipitation", "temperature"}),
                future_dynamic_features=frozenset({"precipitation", "temperature"}),
                static_features=frozenset({"area"}),
                supported_time_steps=frozenset({timedelta(hours=1)}),
                lookback_steps=10,
                forecast_horizon_steps=5,
                spatial_input_type=SpatialRepresentation.POINT,
            )

        return _NativeModel()

    def test_caravan_declaring_model_resolves_caravans_value(self) -> None:
        sid = StationId(uuid4())
        basin_id = BasinId(uuid4())
        model = self._caravan_model()
        station_store, basin_store, obs_store, nwp_store, state_store, reanalysis = (
            _make_stores_and_sources(sid, state_age_hours=1.0)
        )
        station_store.store_station(
            make_station_config(station_id=sid, basin_id=basin_id)
        )
        basin_store.store_basin(
            Basin(
                id=basin_id,
                code="B-001",
                name="Basin B-001",
                geometry=None,
                area_km2=100.0,
                attributes={
                    "area": 100.0,  # CAMELS-CH's own bare "area" (must not win)
                    f"{CARAVAN_PREFIX}area": 250.0,
                },
                band_geometries=None,
                created_at=_ISSUE,
                network="bafu",
            )
        )

        result = assemble_station_operational_inputs(
            station_id=sid,
            model=model,
            model_id=_MODEL_ID,
            issue_time=_ISSUE,
            cycle_time=_CYCLE,
            nwp_source=_NWP_SOURCE,
            forcing_source=reanalysis,
            weather_forecast_store=nwp_store,
            obs_store=obs_store,
            station_store=station_store,
            basin_store=basin_store,
            model_state_store=state_store,
            clock=_clock,
            forecast_horizon_steps=120,
            time_step=timedelta(hours=1),
        )

        assert result is not None
        inputs, _ = result
        assert inputs.data.static is not None
        assert inputs.data.static["area"][0] == 250.0

    def _native_model_declaring_other_statics(self) -> object:
        """A NATIVE co-assignment declaring a DIFFERENT static, so it cannot
        trip the differing-regimes guard on `area` -- it exists only to make
        `static_naming_models` non-empty while omitting the invoked model."""

        class _OtherNative(_SmallModelRequirements):
            data_requirements = _SmallModelRequirements.data_requirements.__class__(
                target_parameters=frozenset({"discharge"}),
                past_dynamic_features=frozenset({"precipitation", "temperature"}),
                future_dynamic_features=frozenset({"precipitation", "temperature"}),
                static_features=frozenset({"slope"}),
                supported_time_steps=frozenset({timedelta(hours=1)}),
                lookback_steps=10,
                forecast_horizon_steps=5,
                spatial_input_type=SpatialRepresentation.POINT,
            )

        return _OtherNative()

    def test_a_static_naming_models_list_omitting_the_model_still_resolves(
        self,
    ) -> None:
        sid = StationId(uuid4())
        basin_id = BasinId(uuid4())
        model = self._caravan_model()
        station_store, basin_store, obs_store, nwp_store, state_store, reanalysis = (
            _make_stores_and_sources(sid, state_age_hours=1.0)
        )
        station_store.store_station(
            make_station_config(station_id=sid, basin_id=basin_id)
        )
        basin_store.store_basin(
            Basin(
                id=basin_id,
                code="B-001",
                name="Basin B-001",
                geometry=None,
                area_km2=100.0,
                attributes={
                    "area": 100.0,  # CAMELS-CH's own bare "area" (must not win)
                    f"{CARAVAN_PREFIX}area": 250.0,
                },
                band_geometries=None,
                created_at=_ISSUE,
                network="bafu",
            )
        )

        result = assemble_station_operational_inputs(
            station_id=sid,
            model=model,
            model_id=_MODEL_ID,
            issue_time=_ISSUE,
            cycle_time=_CYCLE,
            nwp_source=_NWP_SOURCE,
            forcing_source=reanalysis,
            weather_forecast_store=nwp_store,
            obs_store=obs_store,
            station_store=station_store,
            basin_store=basin_store,
            model_state_store=state_store,
            clock=_clock,
            forecast_horizon_steps=120,
            time_step=timedelta(hours=1),
            # Round-3 review (MAJOR): a list that OMITS the invoked model used to
            # make the resolver see no CARAVAN declaration and hand this model
            # the raw bare `area` (100.0 -- CAMELS-CH's, which rescales every
            # discharge). The invoked model is now always part of the
            # resolution set, so the leak is structurally impossible.
            static_naming_models=[],
        )

        assert result is not None
        inputs, _ = result
        assert inputs.data.static is not None
        assert inputs.data.static["area"][0] == 250.0

    def test_a_non_empty_list_of_foreign_models_still_resolves(
        self,
    ) -> None:
        sid = StationId(uuid4())
        basin_id = BasinId(uuid4())
        model = self._caravan_model()
        station_store, basin_store, obs_store, nwp_store, state_store, reanalysis = (
            _make_stores_and_sources(sid, state_age_hours=1.0)
        )
        station_store.store_station(
            make_station_config(station_id=sid, basin_id=basin_id)
        )
        basin_store.store_basin(
            Basin(
                id=basin_id,
                code="B-001",
                name="Basin B-001",
                geometry=None,
                area_km2=100.0,
                attributes={
                    "area": 100.0,  # CAMELS-CH's own bare "area" (must not win)
                    f"{CARAVAN_PREFIX}area": 250.0,
                },
                band_geometries=None,
                created_at=_ISSUE,
                network="bafu",
            )
        )

        result = assemble_station_operational_inputs(
            station_id=sid,
            model=model,
            model_id=_MODEL_ID,
            issue_time=_ISSUE,
            cycle_time=_CYCLE,
            nwp_source=_NWP_SOURCE,
            forcing_source=reanalysis,
            weather_forecast_store=nwp_store,
            obs_store=obs_store,
            station_store=station_store,
            basin_store=basin_store,
            model_state_store=state_store,
            clock=_clock,
            forecast_horizon_steps=120,
            time_step=timedelta(hours=1),
            # Round-3 review (MAJOR): a list that OMITS the invoked model used to
            # make the resolver see no CARAVAN declaration and hand this model
            # the raw bare `area` (100.0 -- CAMELS-CH's, which rescales every
            # discharge). The invoked model is now always part of the
            # resolution set, so the leak is structurally impossible.
            # Review MINOR: the empty-list case alone would also pass a
            # weaker `static_naming_models or [model]` implementation.
            # A NON-EMPTY list that omits the invoked model discriminates:
            # `or` keeps the foreign list and drops the CARAVAN model.
            static_naming_models=[self._native_model_declaring_other_statics()],
        )

        assert result is not None
        inputs, _ = result
        assert inputs.data.static is not None
        assert inputs.data.static["area"][0] == 250.0

    def test_co_assigned_models_under_differing_regimes_raise(self) -> None:
        """The fallback-chain gap the fixer round found: a shared frame
        must not resolve one co-assigned model's declared name under
        another's `static_naming` regime -- there is no single correct
        shared value for `area` here."""
        sid = StationId(uuid4())
        basin_id = BasinId(uuid4())
        caravan_model = self._caravan_model()
        native_model = self._native_model_declaring_area()
        station_store, basin_store, obs_store, nwp_store, state_store, reanalysis = (
            _make_stores_and_sources(sid, state_age_hours=1.0)
        )
        station_store.store_station(
            make_station_config(station_id=sid, basin_id=basin_id)
        )
        basin_store.store_basin(
            Basin(
                id=basin_id,
                code="B-001",
                name="Basin B-001",
                geometry=None,
                area_km2=100.0,
                attributes={"area": 100.0, f"{CARAVAN_PREFIX}area": 250.0},
                band_geometries=None,
                created_at=_ISSUE,
                network="bafu",
            )
        )
        # Both co-assigned models declare "area" -- the NATIVE one wants
        # the bare CAMELS-CH value, the CARAVAN one wants Caravan's.
        requirements_override = build_superset_requirements(
            [caravan_model.data_requirements, native_model.data_requirements]  # type: ignore[attr-defined]
        )

        with pytest.raises(ConfigurationError, match="area"):
            assemble_station_operational_inputs(
                station_id=sid,
                model=caravan_model,
                model_id=_MODEL_ID,
                issue_time=_ISSUE,
                cycle_time=_CYCLE,
                nwp_source=_NWP_SOURCE,
                forcing_source=reanalysis,
                weather_forecast_store=nwp_store,
                obs_store=obs_store,
                station_store=station_store,
                basin_store=basin_store,
                model_state_store=state_store,
                clock=_clock,
                forecast_horizon_steps=120,
                time_step=timedelta(hours=1),
                requirements_override=requirements_override,
                static_naming_models=[caravan_model, native_model],
            )


class TestLoadWarmUpState:
    """Plan 148 T1 — extraction-parity tests for ``load_warm_up_state``.

    Proves the extracted helper reproduces the old inline assembly logic
    (cold-start / fresh / snapshot classification) and that the ``clock``
    callable is consulted ONLY when a state is present (D2/D4: an empty
    store never calls ``clock()``).
    """

    def test_no_state_returns_cold_start_without_calling_clock(self) -> None:
        sid = StationId(uuid4())
        state_store = FakeModelStateStore()
        clock_calls: list[None] = []

        def spy_clock() -> UtcDatetime:
            clock_calls.append(None)
            return _NOW

        warm_up = load_warm_up_state(state_store, sid, _MODEL_ID, spy_clock)

        assert warm_up.warm_up_source == WarmUpSource.COLD_START
        assert warm_up.warm_up_state_age_hours is None
        assert warm_up.prior_state is None
        assert clock_calls == []

    def test_fresh_state_under_24h_classified_fresh(self) -> None:
        sid = StationId(uuid4())
        state_store = FakeModelStateStore()
        state_time = ensure_utc(_NOW - timedelta(hours=1))
        state_store.store_state(sid, _MODEL_ID, state_time, b"state_bytes")

        warm_up = load_warm_up_state(state_store, sid, _MODEL_ID, _clock)

        assert warm_up.warm_up_source == WarmUpSource.FRESH
        assert warm_up.warm_up_state_age_hours is not None
        assert warm_up.warm_up_state_age_hours < 24.0
        assert warm_up.prior_state == b"state_bytes"

    def test_stale_state_at_or_over_24h_classified_snapshot(self) -> None:
        sid = StationId(uuid4())
        state_store = FakeModelStateStore()
        state_time = ensure_utc(_NOW - timedelta(hours=30))
        state_store.store_state(sid, _MODEL_ID, state_time, b"old_state")

        warm_up = load_warm_up_state(state_store, sid, _MODEL_ID, _clock)

        assert warm_up.warm_up_source == WarmUpSource.SNAPSHOT
        assert warm_up.warm_up_state_age_hours is not None
        assert warm_up.warm_up_state_age_hours >= 24.0
        assert warm_up.prior_state == b"old_state"

    def test_assemble_station_operational_inputs_delegates_to_load_warm_up_state(
        self,
    ) -> None:
        """The assembler's representative-model warm-up on ``metadata`` matches
        exactly what ``load_warm_up_state`` would independently compute for
        the same store/clock — proving the extraction is behaviour-preserving."""
        sid = StationId(uuid4())
        model = _make_model()
        station_store, basin_store, obs_store, nwp_store, state_store, reanalysis = (
            _make_stores_and_sources(sid, state_age_hours=5.0)
        )

        expected = load_warm_up_state(state_store, sid, _MODEL_ID, _clock)

        result = assemble_station_operational_inputs(
            station_id=sid,
            model=model,
            model_id=_MODEL_ID,
            issue_time=_ISSUE,
            cycle_time=_CYCLE,
            nwp_source=_NWP_SOURCE,
            forcing_source=reanalysis,
            weather_forecast_store=nwp_store,
            obs_store=obs_store,
            station_store=station_store,
            basin_store=basin_store,
            model_state_store=state_store,
            clock=_clock,
            forecast_horizon_steps=120,
            time_step=timedelta(hours=1),
        )

        assert result is not None
        _, metadata = result
        assert metadata.warm_up_source == expected.warm_up_source
        assert metadata.warm_up_state_age_hours == expected.warm_up_state_age_hours


class _SourceSpyingForcingStore:
    """Wraps ``FakeHistoricalForcingStore``, recording every ``source`` value
    a caller queries ``fetch_forcing`` with. Used to prove the FORECAST
    binding's ``nwp_source`` is never dereferenced against the forcing store
    — regardless of which layer (call site or adapter) would otherwise be
    responsible for the guard."""

    def __init__(self) -> None:
        from tests.fakes.fake_stores import FakeHistoricalForcingStore

        self._inner = FakeHistoricalForcingStore()
        self.queried_sources: list[str] = []

    def store_forcing(self, records: object) -> None:
        self._inner.store_forcing(records)  # type: ignore[arg-type]

    def fetch_forcing(self, *, station_id: object, source: str, **kwargs: object):  # type: ignore[no-untyped-def]
        self.queried_sources.append(source)
        return self._inner.fetch_forcing(
            station_id=station_id,
            source=source,
            **kwargs,  # type: ignore[arg-type]
        )


class TestReanalysisPathExcludesForecastBinding:
    def test_forecast_bindings_nwp_source_never_queried_against_forcing_store(
        self,
    ) -> None:
        # A station carries TWO BASIN_AVERAGE bindings: FORECAST (icon_ch2_eps)
        # and REANALYSIS (camels-ch). Routed through the real production chain
        # — assemble_station_operational_inputs -> select_reanalysis_source
        # (mode="single") -> StoreBackedReanalysisSource — the FORECAST
        # binding's nwp_source must NEVER reach the forcing store's
        # fetch_forcing. Soundness: fails against an implementation that
        # passes the unfiltered fetch_weather_sources() list through to
        # forcing_source.fetch_reanalysis, since the spy would then observe a
        # fetch_forcing(source="icon_ch2_eps") call.
        from sapphire_flow.adapters.hybrid_reanalysis_factories import (
            select_reanalysis_source,
        )
        from sapphire_flow.types.station import StationWeatherSource

        sid = StationId(uuid4())
        model = _make_model()
        station_store, basin_store, obs_store, nwp_store, state_store, _ = (
            _make_stores_and_sources(sid)
        )
        # _make_stores_and_sources already registered a FORECAST binding
        # (icon_ch2_eps); add a REANALYSIS binding for the same station.
        station_store.store_weather_source(
            StationWeatherSource(
                station_id=sid,
                nwp_source="camels-ch",
                extraction_type=SpatialRepresentation.BASIN_AVERAGE,
                status=WeatherSourceStatus.ACTIVE,
                role=WeatherSourceRole.REANALYSIS,
            )
        )

        spy_store = _SourceSpyingForcingStore()
        obs_start = ensure_utc(_ISSUE - 20 * timedelta(hours=1))
        spy_store.store_forcing(
            [
                make_raw_historical_forcing(
                    station_id=sid,
                    source="camels-ch",
                    parameter=param,
                    valid_time=ensure_utc(
                        datetime.fromtimestamp(obs_start.timestamp() + i * 3600, tz=UTC)
                    ),
                    value=float(i % 10),
                )
                for i in range(48)
                for param in ("precipitation", "temperature")
            ]
        )
        forcing_source = select_reanalysis_source(
            forcing_store=spy_store,  # type: ignore[arg-type]
            mode="single",
        )

        result = assemble_station_operational_inputs(
            station_id=sid,
            model=model,
            model_id=_MODEL_ID,
            issue_time=_ISSUE,
            cycle_time=_CYCLE,
            nwp_source=_NWP_SOURCE,
            forcing_source=forcing_source,
            weather_forecast_store=nwp_store,
            obs_store=obs_store,
            station_store=station_store,
            basin_store=basin_store,
            model_state_store=state_store,
            clock=_clock,
            forecast_horizon_steps=120,
            time_step=timedelta(hours=1),
        )

        assert result is not None
        assert "icon_ch2_eps" not in spy_store.queried_sources
        assert spy_store.queried_sources == ["camels-ch"]


# --------------------------------------------------------------------------- #
# M3: hourly per-member ICON forcing -> DAILY aggregation before the pivot.
#
# Precip aggregates by SUM, temperature by MEAN, keyed on (parameter, member_id,
# UTC-calendar-day). All 21 members are preserved; buckets sit on UTC midnight.
# RED until assemble_station_operational_inputs aggregates the hourly future block
# to the model's daily time_step.
# --------------------------------------------------------------------------- #

_AGG_CYCLE = ensure_utc(datetime(2026, 1, 9, 20, tzinfo=UTC))
_AGG_MEMBERS = 21  # ICON-CH2-EPS member_id 0..20
# Two UTC days plus a partial first day (22:00, 23:00) and a partial last day.
_AGG_HOURS: list[datetime] = (
    [datetime(2026, 1, 9, h, tzinfo=UTC) for h in (22, 23)]
    + [datetime(2026, 1, 10, h, tzinfo=UTC) for h in range(24)]
    + [datetime(2026, 1, 11, h, tzinfo=UTC) for h in (0, 1, 2)]
)


def _agg_precip(member: int, hour: int) -> float:
    # Distinct per member AND per hour so SUM is not confusable with count/mean.
    return float(member) * 100.0 + float(hour) + 1.0


def _agg_temp(member: int, hour: int) -> float:
    return float(member) * 10.0 + float(hour) * 0.5


def _hourly_ensemble_records(station_id: StationId) -> list[WeatherForecastRecord]:
    records: list[WeatherForecastRecord] = []
    for ts in _AGG_HOURS:
        vt = ensure_utc(ts)
        for m in range(_AGG_MEMBERS):
            records.append(
                WeatherForecastRecord(
                    id=uuid4(),
                    station_id=station_id,
                    nwp_source=_NWP_SOURCE,
                    cycle_time=_AGG_CYCLE,
                    valid_time=vt,
                    parameter="precipitation",
                    spatial_type=SpatialRepresentation.BASIN_AVERAGE,
                    band_id=None,
                    member_id=m,
                    value=_agg_precip(m, ts.hour),
                    created_at=_NOW,
                )
            )
            records.append(
                WeatherForecastRecord(
                    id=uuid4(),
                    station_id=station_id,
                    nwp_source=_NWP_SOURCE,
                    cycle_time=_AGG_CYCLE,
                    valid_time=vt,
                    parameter="temperature",
                    spatial_type=SpatialRepresentation.BASIN_AVERAGE,
                    band_id=None,
                    member_id=m,
                    value=_agg_temp(m, ts.hour),
                    created_at=_NOW,
                )
            )
    return records


def _expected_daily() -> tuple[
    dict[tuple[date, int], float], dict[tuple[date, int], float]
]:
    """Independent oracle: plain-Python per-(day, member) precip SUM + temp MEAN."""
    precip_sum: dict[tuple[date, int], float] = defaultdict(float)
    temp_vals: dict[tuple[date, int], list[float]] = defaultdict(list)
    for ts in _AGG_HOURS:
        day = date(ts.year, ts.month, ts.day)
        for m in range(_AGG_MEMBERS):
            precip_sum[(day, m)] += _agg_precip(m, ts.hour)
            temp_vals[(day, m)].append(_agg_temp(m, ts.hour))
    temp_mean = {key: sum(vals) / len(vals) for key, vals in temp_vals.items()}
    return dict(precip_sum), temp_mean


class TestHourlyToDailyNwpAggregation:
    def test_hourly_members_aggregate_to_daily_sum_and_mean(self) -> None:
        # Exercise the raw aggregation directly (unfiltered) so the SUM/MEAN math
        # is asserted without entangling the separate future-filter/cap step
        # (which is covered by TestFutureFilterAndCap). All three UTC-calendar-day
        # buckets are present here (partial first + full + partial last).
        sid = StationId(uuid4())
        points = _aggregate_nwp_records_to_time_step(
            _hourly_ensemble_records(sid), timedelta(days=1)
        )

        # Three daily buckets on UTC midnight, all 21 members, both parameters.
        buckets = sorted({p.valid_time for p in points})
        assert buckets == [
            ensure_utc(datetime(2026, 1, 9, tzinfo=UTC)),
            ensure_utc(datetime(2026, 1, 10, tzinfo=UTC)),
            ensure_utc(datetime(2026, 1, 11, tzinfo=UTC)),
        ]
        assert {p.member_id for p in points} == set(range(_AGG_MEMBERS))
        assert {p.parameter for p in points} == {"precipitation", "temperature"}

        # Known-answer: precip = per-day SUM, temperature = per-day MEAN, per member.
        precip_sum, temp_mean = _expected_daily()
        by_key: dict[tuple[date, int | None, str], float] = {}
        for p in points:
            vt = p.valid_time
            key = (date(vt.year, vt.month, vt.day), p.member_id, p.parameter)
            by_key[key] = p.value

        for (day, m), expected in precip_sum.items():
            assert by_key[(day, m, "precipitation")] == pytest.approx(expected)
        for (day, m), expected in temp_mean.items():
            assert by_key[(day, m, "temperature")] == pytest.approx(expected)


class TestFutureFilterAndCap:
    """Fix 2: a non-midnight cycle backdates the UTC-midnight issue-day bucket to
    ``< issue_time``; ``_filter_and_cap_daily_records`` drops those and caps to
    ``forecast_horizon_steps``, applied identically across every member. Plan 129:
    a midnight-exact ``issue_time`` instead labels the (fully future) issue-day
    bucket AT ``issue_time`` itself and it is KEPT (``>=``, not ``>``)."""

    def _daily_points(self) -> list[_AggregatedNwpPoint]:
        sid = StationId(uuid4())
        return _aggregate_nwp_records_to_time_step(
            _hourly_ensemble_records(sid), timedelta(days=1)
        )

    def test_drops_backdated_buckets_and_caps_to_horizon(self) -> None:
        # Non-midnight cycle: issue_time inside the 2026-01-10 UTC day. The
        # backdated 01-09 and 01-10 midnight buckets are <= issue_time and drop;
        # only future buckets survive. Horizon of 1 keeps exactly one.
        issue_time = ensure_utc(datetime(2026, 1, 10, 6, tzinfo=UTC))
        kept = _filter_and_cap_daily_records(
            self._daily_points(), issue_time=issue_time, forecast_horizon_steps=1
        )

        kept_times = sorted({p.valid_time for p in kept})
        assert kept_times == [ensure_utc(datetime(2026, 1, 11, tzinfo=UTC))]
        # No bucket at or before issue_time survives.
        assert all(p.valid_time > issue_time for p in kept)
        # The SAME bucket set is retained for every ensemble member.
        assert {p.member_id for p in kept} == set(range(_AGG_MEMBERS))

    def test_keeps_the_issue_day_bucket_when_issue_time_is_exact_midnight(
        self,
    ) -> None:
        # A daily cycle issued at UTC 00:00 has ZERO elapsed hours in that
        # calendar day yet, so the issue-day bucket is entirely future —
        # unlike the mixed/backdated bucket for a non-midnight cycle (tested
        # above). Dropping it via a strict `>` comparison would open a
        # spurious one-day gap between it and the past array's last day
        # (Plan 129's "no gap before NWP future precip" seam-continuity
        # claim).
        issue_time = ensure_utc(datetime(2026, 1, 10, tzinfo=UTC))
        kept = _filter_and_cap_daily_records(
            self._daily_points(), issue_time=issue_time, forecast_horizon_steps=2
        )

        kept_times = sorted({p.valid_time for p in kept})
        assert kept_times == [
            ensure_utc(datetime(2026, 1, 10, tzinfo=UTC)),
            ensure_utc(datetime(2026, 1, 11, tzinfo=UTC)),
        ]
        assert {p.member_id for p in kept} == set(range(_AGG_MEMBERS))

    def test_cap_keeps_earliest_n_future_buckets_all_members(self) -> None:
        # issue_time before all buckets => every bucket is "future"; horizon caps
        # to the earliest N. Two future buckets requested -> the first two days.
        issue_time = ensure_utc(datetime(2026, 1, 8, 12, tzinfo=UTC))
        kept = _filter_and_cap_daily_records(
            self._daily_points(), issue_time=issue_time, forecast_horizon_steps=2
        )

        kept_times = sorted({p.valid_time for p in kept})
        assert kept_times == [
            ensure_utc(datetime(2026, 1, 9, tzinfo=UTC)),
            ensure_utc(datetime(2026, 1, 10, tzinfo=UTC)),
        ]
        assert {p.member_id for p in kept} == set(range(_AGG_MEMBERS))


def _assemble_short(
    sid: StationId,
    stores: tuple,
    requirements_override: ModelDataRequirements | None = None,
):
    """Invoke assemble_station_operational_inputs with the shared fixture stores."""
    station_store, basin_store, obs_store, nwp_store, state_store, reanalysis = stores
    return assemble_station_operational_inputs(
        station_id=sid,
        model=_make_model(),
        model_id=_MODEL_ID,
        issue_time=_ISSUE,
        cycle_time=_CYCLE,
        nwp_source=_NWP_SOURCE,
        forcing_source=reanalysis,
        weather_forecast_store=nwp_store,
        obs_store=obs_store,
        station_store=station_store,
        basin_store=basin_store,
        model_state_store=state_store,
        clock=_clock,
        forecast_horizon_steps=5,
        time_step=timedelta(hours=1),
        requirements_override=requirements_override,
    )


def _reqs(targets: set[str], lookback: int = 10) -> ModelDataRequirements:
    """A minimal requirements override with NO dynamic features (isolates the
    short-lookback path from NWP / reanalysis handling)."""
    return ModelDataRequirements(
        target_parameters=frozenset(targets),
        past_dynamic_features=frozenset(),
        future_dynamic_features=frozenset(),
        static_features=frozenset(),
        supported_time_steps=frozenset({timedelta(hours=1)}),
        lookback_steps=lookback,
        forecast_horizon_steps=5,
        spatial_input_type=SpatialRepresentation.POINT,
    )


def _short_events(logs: list[dict]) -> list[dict]:
    return [e for e in logs if e.get("event") == "operational_inputs.short_lookback"]


class TestShortLookbackWarning:
    """Plan 097: warn at input-assembly when the delivered per-target lookback is
    shorter than the model's declared ``lookback_steps``."""

    def test_short_lookback_warns_with_per_target_counts(self) -> None:
        sid = StationId(uuid4())
        stores = _make_stores_and_sources(sid, with_obs=False, with_nwp=False)
        obs_store = stores[2]
        # 5 discharge obs, all inside the 10h lookback window [_ISSUE-10h, _ISSUE).
        obs_store.store_observations(
            make_observations(
                n=5,
                station_id=sid,
                parameter="discharge",
                start=ensure_utc(_ISSUE - timedelta(hours=5)),
                interval=timedelta(hours=1),
            )
        )
        with capture_logs() as logs:
            _assemble_short(sid, stores, requirements_override=_reqs({"discharge"}))

        events = _short_events(logs)
        assert len(events) == 1
        ev = events[0]
        assert ev["log_level"] == "warning"
        assert ev["per_target_counts"] == {"discharge": 5}
        assert ev["lookback_needed"] == 10
        assert ev["lookback_got"] == 5
        assert ev["representative_model_id"] == str(_MODEL_ID)

    def test_wholly_absent_target_counts_zero_and_warns(self) -> None:
        sid = StationId(uuid4())
        stores = _make_stores_and_sources(sid, with_obs=False, with_nwp=False)
        obs_store = stores[2]
        # discharge is healthy (10 in-window); water_level is wholly absent (no
        # column) -> its count must be 0 (column-presence guard, no crash).
        obs_store.store_observations(
            make_observations(
                n=10,
                station_id=sid,
                parameter="discharge",
                start=ensure_utc(_ISSUE - timedelta(hours=10)),
                interval=timedelta(hours=1),
            )
        )
        with capture_logs() as logs:
            _assemble_short(
                sid, stores, requirements_override=_reqs({"discharge", "water_level"})
            )

        events = _short_events(logs)
        assert len(events) == 1
        ev = events[0]
        assert ev["per_target_counts"]["discharge"] == 10
        assert ev["per_target_counts"]["water_level"] == 0
        assert ev["lookback_got"] == 0

    def test_healthy_default_fixture_emits_no_warning(self) -> None:
        # Locks the required _make_stores_and_sources fixture fix: with the fix,
        # the default fixture supplies >= lookback_steps in-window obs, so a
        # healthy station must NOT emit short_lookback.
        sid = StationId(uuid4())
        stores = _make_stores_and_sources(sid)
        with capture_logs() as logs:
            _assemble_short(sid, stores)
        assert _short_events(logs) == []

    def test_no_observations_does_not_double_warn(self) -> None:
        sid = StationId(uuid4())
        stores = _make_stores_and_sources(sid, with_obs=False)
        with capture_logs() as logs:
            _assemble_short(sid, stores)
        # wholly-absent obs is owned by no_observations; short_lookback stays silent.
        assert _short_events(logs) == []
        assert any(e.get("event") == "operational_inputs.no_observations" for e in logs)

    def test_sparse_present_target_uses_non_null_count(self) -> None:
        # A PRESENT target with null rows after resample: discharge is healthy
        # (10 non-null); water_level's column EXISTS but has only 5 non-null rows
        # over the same 10-timestamp union window. lookback_got must be the
        # non-null count (5), not the raw column height (10) — locks .drop_nulls().
        sid = StationId(uuid4())
        stores = _make_stores_and_sources(sid, with_obs=False, with_nwp=False)
        obs_store = stores[2]
        # Distinct RNGs so the two batches get distinct observation ids (a shared
        # default seed would collide ids and the fake store would overwrite rows).
        obs_store.store_observations(
            make_observations(
                n=10,
                station_id=sid,
                parameter="discharge",
                start=ensure_utc(_ISSUE - timedelta(hours=10)),
                interval=timedelta(hours=1),
                rng=random.Random(1),
            )
        )
        obs_store.store_observations(
            make_observations(
                n=5,
                station_id=sid,
                parameter="water_level",
                start=ensure_utc(_ISSUE - timedelta(hours=10)),
                interval=timedelta(hours=1),
                rng=random.Random(2),
            )
        )
        with capture_logs() as logs:
            _assemble_short(
                sid, stores, requirements_override=_reqs({"discharge", "water_level"})
            )

        events = _short_events(logs)
        assert len(events) == 1
        ev = events[0]
        assert ev["per_target_counts"]["discharge"] == 10
        assert ev["per_target_counts"]["water_level"] == 5
        assert ev["lookback_got"] == 5

    def test_empty_target_parameters_emits_no_warning(self) -> None:
        sid = StationId(uuid4())
        stores = _make_stores_and_sources(sid, with_obs=False, with_nwp=False)
        with capture_logs() as logs:
            _assemble_short(sid, stores, requirements_override=_reqs(set()))
        # Empty target_parameters fetches NO observations, so latest_obs_ts is None
        # and short_lookback stays silent; the reqs.target_parameters guard also
        # defensively prevents a min()-of-empty crash on that path.
        assert _short_events(logs) == []


class TestRecapTemporalFeatureJoin:
    """Plan 082 Task 2H-snow item 2: daily-snow -> sub-daily 51-member IFS
    broadcast, performed in the model-input service, never inside the
    adapter (which stays a pure per-station fetch)."""

    def test_deterministic_point_broadcast_across_every_present_member(self) -> None:
        vt = ensure_utc(datetime(2026, 1, 10, tzinfo=UTC))
        records = [
            _AggregatedNwpPoint(
                valid_time=vt, parameter="precipitation", member_id=0, value=1.0
            ),
            _AggregatedNwpPoint(
                valid_time=vt, parameter="precipitation", member_id=1, value=2.0
            ),
            _AggregatedNwpPoint(
                valid_time=vt, parameter="snow_depth", member_id=None, value=5.0
            ),
        ]

        broadcast = _broadcast_deterministic_features_to_members(records)

        snow_points = [p for p in broadcast if p.parameter == "snow_depth"]
        assert {p.member_id for p in snow_points} == {0, 1}
        assert all(p.value == 5.0 for p in snow_points)
        # Real-member records pass through unchanged (not duplicated).
        precip_points = [p for p in broadcast if p.parameter == "precipitation"]
        assert len(precip_points) == 2

    def test_no_real_members_present_leaves_records_unchanged(self) -> None:
        """A wholly deterministic model (no IFS ensemble) must NOT be
        rewritten — nothing to broadcast against."""
        vt = ensure_utc(datetime(2026, 1, 10, tzinfo=UTC))
        records = [
            _AggregatedNwpPoint(
                valid_time=vt, parameter="snow_depth", member_id=None, value=5.0
            ),
        ]

        broadcast = _broadcast_deterministic_features_to_members(records)

        assert broadcast == records

    def test_broadcast_value_is_not_resampled_or_recomputed(self) -> None:
        """No aggregation/resample happens at broadcast time — every member's
        copy carries the EXACT same pre-aggregated value."""
        vt1 = ensure_utc(datetime(2026, 1, 10, tzinfo=UTC))
        vt2 = ensure_utc(datetime(2026, 1, 11, tzinfo=UTC))
        records = [
            _AggregatedNwpPoint(
                valid_time=vt1, parameter="swe", member_id=None, value=12.5
            ),
            _AggregatedNwpPoint(
                valid_time=vt2, parameter="swe", member_id=None, value=13.5
            ),
            _AggregatedNwpPoint(
                valid_time=vt1, parameter="temperature", member_id=3, value=9.0
            ),
        ]

        broadcast = _broadcast_deterministic_features_to_members(records)

        by_vt = {(p.valid_time, p.member_id): p.value for p in broadcast}
        assert by_vt[(vt1, 3)] == pytest.approx(9.0)  # untouched real-member record
        swe_at_vt1 = [
            p for p in broadcast if p.parameter == "swe" and p.valid_time == vt1
        ]
        assert len(swe_at_vt1) == 1
        assert swe_at_vt1[0].member_id == 3
        assert swe_at_vt1[0].value == 12.5

    def test_full_pipeline_produces_member_suffixed_snow_columns(self) -> None:
        """End-to-end through aggregation + broadcast + pivot: a mixed batch
        of hourly IFS members and a daily deterministic snow record ends up
        with per-member snow columns, not one bare unsuffixed column."""
        sid = StationId(uuid4())
        cycle = ensure_utc(datetime(2026, 1, 9, 0, tzinfo=UTC))
        records = [
            WeatherForecastRecord(
                id=uuid4(),
                station_id=sid,
                nwp_source="ifs_ecmwf",
                cycle_time=cycle,
                valid_time=ensure_utc(datetime(2026, 1, 10, h, tzinfo=UTC)),
                parameter="precipitation",
                spatial_type=SpatialRepresentation.BASIN_AVERAGE,
                band_id=None,
                member_id=m,
                value=1.0,
                created_at=cycle,
            )
            for h in range(24)
            for m in (0, 1)
        ] + [
            WeatherForecastRecord(
                id=uuid4(),
                station_id=sid,
                nwp_source="ifs_ecmwf",
                cycle_time=cycle,
                valid_time=ensure_utc(datetime(2026, 1, 10, tzinfo=UTC)),
                parameter="snow_depth",
                spatial_type=SpatialRepresentation.BASIN_AVERAGE,
                band_id=None,
                member_id=None,
                value=42.0,
                created_at=cycle,
            )
        ]

        daily = _aggregate_nwp_records_to_time_step(records, timedelta(days=1))
        broadcast = _broadcast_deterministic_features_to_members(daily)
        wide = _pivot_nwp_records(
            broadcast,
            frozenset({"precipitation", "snow_depth"}),
            EnsembleMode.ENSEMBLE,
        )

        assert "snow_depth_0" in wide.columns
        assert "snow_depth_1" in wide.columns
        assert "snow_depth" not in wide.columns
        assert wide["snow_depth_0"][0] == 42.0
        assert wide["snow_depth_1"][0] == 42.0


# --------------------------------------------------------------------------- #
# Plan 127 Fix 2: column naming keys on the MODEL's ensemble_mode, not on which
# members are present. A SINGLE (control-only / FI `SINGLE`) model must get BARE
# columns (`precipitation`) it can read — selecting the control rows
# (member_id in {None, 0}) and dropping any pf members — EVEN on a
# complete-ensemble cycle. ENSEMBLE stays member-suffixed (unchanged).
# --------------------------------------------------------------------------- #

_VT = ensure_utc(datetime(2026, 1, 10, tzinfo=UTC))


def _agg_point(member_id: int | None, value: float) -> _AggregatedNwpPoint:
    return _AggregatedNwpPoint(
        valid_time=_VT, parameter="precipitation", member_id=member_id, value=value
    )


class TestPivotEnsembleModeColumnNaming:
    def test_single_fc_only_yields_bare_precipitation(self) -> None:
        # fc-only records (member_id=0). A SINGLE model needs the BARE column.
        # RED against pre-fix: any member present -> suffixed `precipitation_0`.
        points = [_agg_point(0, 5.0)]
        wide = _pivot_nwp_records(
            points, frozenset({"precipitation"}), EnsembleMode.SINGLE
        )
        assert "precipitation" in wide.columns
        assert "precipitation_0" not in wide.columns
        assert wide["precipitation"][0] == 5.0

    def test_single_fc_plus_pf_takes_control_and_drops_pf(self) -> None:
        # fc + pf members (member_id 0..3). The bare column is the CONTROL
        # member (member_id=0); pf (>=1) are dropped. RED against pre-fix:
        # members present -> every member suffixed, no bare `precipitation`.
        points = [
            _agg_point(0, 5.0),  # control
            _agg_point(1, 11.0),
            _agg_point(2, 12.0),
            _agg_point(3, 13.0),
        ]
        wide = _pivot_nwp_records(
            points, frozenset({"precipitation"}), EnsembleMode.SINGLE
        )
        assert "precipitation" in wide.columns
        assert wide["precipitation"][0] == 5.0  # control member value, not pf
        assert not any(c.startswith("precipitation_") for c in wide.columns)

    def test_single_snow_none_member_yields_bare(self) -> None:
        # Deterministic snow control rows carry member_id=None; SINGLE keeps them
        # as the bare column too.
        points = [
            _AggregatedNwpPoint(
                valid_time=_VT, parameter="snow_depth", member_id=None, value=7.0
            )
        ]
        wide = _pivot_nwp_records(
            points, frozenset({"snow_depth"}), EnsembleMode.SINGLE
        )
        assert "snow_depth" in wide.columns
        assert wide["snow_depth"][0] == 7.0

    def test_ensemble_keeps_member_suffixed_columns(self) -> None:
        # No-regression: ENSEMBLE still fans out to member-suffixed columns.
        points = [_agg_point(0, 5.0), _agg_point(1, 6.0), _agg_point(2, 7.0)]
        wide = _pivot_nwp_records(
            points, frozenset({"precipitation"}), EnsembleMode.ENSEMBLE
        )
        assert "precipitation_0" in wide.columns
        assert "precipitation_1" in wide.columns
        assert "precipitation_2" in wide.columns
        assert "precipitation" not in wide.columns
        assert wide["precipitation_0"][0] == 5.0


class TestBuildSupersetEnsembleMode:
    """Plan 127: ``ensemble_mode`` is derived from the NWP-consuming models, with
    a fail-fast guard on a mixed SINGLE/ENSEMBLE station (a single assembly cannot
    serve both bare and member-suffixed forcing columns — deferred to Plan 126)."""

    @staticmethod
    def _req(
        *, ensemble_mode: EnsembleMode, future: frozenset[str]
    ) -> ModelDataRequirements:
        return ModelDataRequirements(
            target_parameters=frozenset({"discharge"}),
            past_dynamic_features=frozenset(),
            future_dynamic_features=future,
            static_features=frozenset(),
            supported_time_steps=frozenset({timedelta(days=1)}),
            lookback_steps=10,
            forecast_horizon_steps=5,
            spatial_input_type=SpatialRepresentation.BASIN_AVERAGE,
            ensemble_mode=ensemble_mode,
        )

    def test_mixed_single_and_ensemble_nwp_models_raises(self) -> None:
        reqs = [
            self._req(
                ensemble_mode=EnsembleMode.SINGLE, future=frozenset({"precipitation"})
            ),
            self._req(
                ensemble_mode=EnsembleMode.ENSEMBLE,
                future=frozenset({"precipitation"}),
            ),
        ]
        with pytest.raises(ConfigurationError, match="both SINGLE and ENSEMBLE"):
            build_superset_requirements(reqs)

    def test_homogeneous_ensemble_nwp_uses_ensemble(self) -> None:
        reqs = [
            self._req(
                ensemble_mode=EnsembleMode.ENSEMBLE,
                future=frozenset({"precipitation"}),
            ),
            self._req(
                ensemble_mode=EnsembleMode.ENSEMBLE, future=frozenset({"temperature"})
            ),
        ]
        assert build_superset_requirements(reqs).ensemble_mode is EnsembleMode.ENSEMBLE

    def test_native_none_model_does_not_trip_mixed_guard(self) -> None:
        # A native model (no future features, default SINGLE) alongside an ENSEMBLE
        # NWP model must NOT trip the guard — only NWP-consuming models' modes count.
        reqs = [
            self._req(ensemble_mode=EnsembleMode.SINGLE, future=frozenset()),
            self._req(
                ensemble_mode=EnsembleMode.ENSEMBLE,
                future=frozenset({"precipitation"}),
            ),
        ]
        assert build_superset_requirements(reqs).ensemble_mode is EnsembleMode.ENSEMBLE


class TestSnowReachesPastDynamicViaHybridSourceLive:
    """Plan 146 D4/3a: the SAME stored ``recap_snow_reanalysis`` series
    reaches ``past_dynamic`` for the LIVE-inference consumer through the
    real ``default_hybrid_forcing_source`` (mirrors the training/hindcast
    consumer proofs — the third of the three call paths D4 requires)."""

    def test_swe_column_present_with_stored_value(self) -> None:
        from sapphire_flow.adapters.hybrid_reanalysis_factories import (
            default_hybrid_forcing_source,
        )
        from sapphire_flow.types.enums import ArtifactScope
        from sapphire_flow.types.model import ModelDataRequirements
        from sapphire_flow.types.station import StationWeatherSource
        from tests.fakes.fake_stores import FakeHistoricalForcingStore

        class _SnowFedModel:
            artifact_scope = ArtifactScope.STATION
            data_requirements = ModelDataRequirements(
                target_parameters=frozenset({"discharge"}),
                past_dynamic_features=frozenset({"swe"}),
                future_dynamic_features=frozenset(),
                static_features=frozenset(),
                supported_time_steps=frozenset({timedelta(hours=1)}),
                lookback_steps=10,
                forecast_horizon_steps=5,
                spatial_input_type=SpatialRepresentation.BASIN_AVERAGE,
            )

            def train(self, *args, **kwargs):  # type: ignore[no-untyped-def]
                return b""

            def predict(self, *args, **kwargs):  # type: ignore[no-untyped-def]
                return ({}, None)

            def serialize_artifact(self, artifact):  # type: ignore[no-untyped-def]
                return b""

            def deserialize_artifact(self, raw):  # type: ignore[no-untyped-def]
                return raw

        sid = StationId(uuid4())
        station_store, basin_store, obs_store, nwp_store, state_store, _ = (
            _make_stores_and_sources(sid)
        )
        station_store.store_weather_source(
            StationWeatherSource(
                station_id=sid,
                nwp_source="era5_land",
                extraction_type=SpatialRepresentation.BASIN_AVERAGE,
                status=WeatherSourceStatus.ACTIVE,
                role=WeatherSourceRole.REANALYSIS,
            )
        )

        forcing_store = FakeHistoricalForcingStore()
        obs_start = ensure_utc(_ISSUE - 20 * timedelta(hours=1))
        forcing_store.store_forcing(
            [
                make_raw_historical_forcing(
                    station_id=sid,
                    source="recap_snow_reanalysis",
                    parameter="swe",
                    valid_time=ensure_utc(
                        datetime.fromtimestamp(obs_start.timestamp() + i * 3600, tz=UTC)
                    ),
                    value=float(100 + i),
                )
                for i in range(20)
            ]
        )

        result = assemble_station_operational_inputs(
            station_id=sid,
            model=_SnowFedModel(),
            model_id=_MODEL_ID,
            issue_time=_ISSUE,
            cycle_time=_CYCLE,
            nwp_source=_NWP_SOURCE,
            forcing_source=default_hybrid_forcing_source(forcing_store=forcing_store),
            weather_forecast_store=nwp_store,
            obs_store=obs_store,
            station_store=station_store,
            basin_store=basin_store,
            model_state_store=state_store,
            clock=_clock,
            forecast_horizon_steps=5,
            time_step=timedelta(hours=1),
        )

        assert result is not None
        inputs, _ = result
        assert "swe" in inputs.data.past_dynamic.columns
        assert not inputs.data.past_dynamic.is_empty()


class TestPastDynamicHonoursDeclaredResolution:
    """Plan 239 T1: `past_dynamic` must arrive at the model's DECLARED step.

    `past_targets` has been resampled and cadence-checked since Plan 228;
    `past_dynamic` never was. A daily model bound to an hourly reanalysis
    therefore received 24x the rows it declared, silently — nothing raises,
    the forecast is simply computed from the wrong thing. Two in-code comments
    called that cadence difference legitimate; it is the defect.
    """

    @staticmethod
    def _daily_model() -> object:
        from sapphire_flow.types.enums import ArtifactScope

        class _DailyModel:
            artifact_scope = ArtifactScope.STATION
            data_requirements = ModelDataRequirements(
                target_parameters=frozenset({"discharge"}),
                past_dynamic_features=frozenset({"precipitation", "temperature"}),
                future_dynamic_features=frozenset(),
                static_features=frozenset(),
                supported_time_steps=frozenset({timedelta(days=1)}),
                lookback_steps=2,
                forecast_horizon_steps=1,
                spatial_input_type=SpatialRepresentation.POINT,
            )

            def train(self, *a, **kw):  # type: ignore[no-untyped-def]
                return b""

            def predict(self, *a, **kw):  # type: ignore[no-untyped-def]
                return ({}, None)

            def serialize_artifact(self, a):  # type: ignore[no-untyped-def]
                return b""

            def deserialize_artifact(self, r):  # type: ignore[no-untyped-def]
                return r

        return _DailyModel()

    def _assemble(self, sid: StationId, reanalysis: object) -> object:
        from sapphire_flow.types.station import StationWeatherSource

        # 72 hourly observations so past_targets covers both daily buckets —
        # otherwise a short-lookback warning confounds the cadence assertion.
        station_store, basin_store, obs_store, nwp_store, state_store, _ = (
            _make_stores_and_sources(sid, n_obs=72)
        )
        # past_dynamic is read through the REANALYSIS-role binding; without it
        # the frame is empty and the test would fail for a setup reason rather
        # than for the cadence defect it exists to prove.
        station_store.store_weather_source(
            StationWeatherSource(
                station_id=sid,
                nwp_source="era5_land",
                extraction_type=SpatialRepresentation.POINT,
                status=WeatherSourceStatus.ACTIVE,
                role=WeatherSourceRole.REANALYSIS,
            )
        )
        return assemble_station_operational_inputs(
            station_id=sid,
            model=self._daily_model(),
            model_id=_MODEL_ID,
            issue_time=_ISSUE,
            cycle_time=_CYCLE,
            nwp_source=_NWP_SOURCE,
            forcing_source=reanalysis,
            weather_forecast_store=nwp_store,
            obs_store=obs_store,
            station_store=station_store,
            basin_store=basin_store,
            model_state_store=state_store,
            clock=_clock,
            forecast_horizon_steps=1,
            time_step=timedelta(days=1),
        )

    def test_hourly_forcing_is_delivered_at_the_declared_daily_step(self) -> None:
        # The defect, stated as a test: the model declares DAILY and the
        # reanalysis is HOURLY. Before Plan 239 this frame arrived with one row
        # per hour, so the model silently read 24x its declared resolution.
        sid = StationId(uuid4())
        reanalysis = FakeWeatherReanalysisSource()
        _seed_forcing(reanalysis, sid, ensure_utc(_ISSUE - timedelta(days=3)), n_days=3)

        result = self._assemble(sid, reanalysis)

        assert result is not None
        inputs, _ = result  # type: ignore[misc]
        past_dynamic = inputs.data.past_dynamic
        assert not past_dynamic.is_empty()

        stamps = sorted(ensure_utc(ts) for ts in past_dynamic["timestamp"].to_list())
        gaps = {b - a for a, b in zip(stamps, stamps[1:], strict=False)}
        assert gaps <= {timedelta(days=1)}, (
            f"past_dynamic arrived at {gaps}, not the declared 1-day step"
        )
        # Exactly the declared lookback: two complete buckets, and NOT the
        # in-progress one at floor(issue_time).
        assert len(stamps) == 2


class TestNativeRecapHistoryAssembly:
    def test_native_writer_config_selected_utc_daily_inputs(self) -> None:
        from dataclasses import replace

        import pandas as pd

        from sapphire_flow.adapters.hybrid_reanalysis_factories import (
            select_reanalysis_source,
        )
        from sapphire_flow.config.deployment import DeploymentConfig
        from sapphire_flow.services.nepal_onboarding import history_binding
        from sapphire_flow.types.enums import AggregationMethod
        from sapphire_flow.types.nepal_onboarding import GATEWAY_HISTORY_SOURCE
        from tests.fakes.fake_stores import FakeHistoricalForcingStore
        from tests.unit.adapters.test_recap_gateway import (
            _POLY_A,
            _GoodSnow,
            _MapResolver,
            _reanalysis_adapter,
            _ReanalysisEcmwf,
            _ref,
        )

        sid = StationId(uuid4())
        start = ensure_utc(_ISSUE - timedelta(days=2))

        class HourlyHistory(_ReanalysisEcmwf):
            def era5_land_reanalysis(self, **kwargs: object) -> object:
                times = pd.date_range(start, periods=48, freq="h", name="time")
                values = (
                    [0.001] * 24 + [0.002] * 24
                    if kwargs["variable"] == "total_precipitation"
                    else [280.15] * 24 + [282.15] * 24
                )
                return pd.DataFrame(
                    {
                        _POLY_A: values,
                        "source": "era5_land",
                        "source_run": pd.Timestamp(start),
                    },
                    index=times,
                )

        binding = history_binding(sid)
        assert binding.nwp_source == "era5_land"
        assert binding.role is WeatherSourceRole.REANALYSIS
        writer = _reanalysis_adapter(
            HourlyHistory(), _GoodSnow(), _MapResolver({sid: _ref(sid, _POLY_A)})
        )
        rows = writer.fetch_reanalysis(
            [binding], start, _ISSUE, ["precipitation", "temperature"]
        )
        assert len(rows) == 96
        assert {row.source for row in rows} == {GATEWAY_HISTORY_SOURCE}
        store = FakeHistoricalForcingStore()
        store.store_forcing(
            rows + [replace(row, source="era5_land", value=999.0) for row in rows]
        )
        cfg = DeploymentConfig(
            max_retention_days=600, reanalysis_source="recap_era5_land"
        )
        reader = select_reanalysis_source(
            forcing_store=store, mode=cfg.reanalysis_source
        )
        assert (
            reader.fetch_reanalysis(
                [binding], start, _ISSUE, ["precipitation", "temperature"]
            )
            == rows
        )
        station_store, basin_store, obs_store, nwp_store, state_store, _ = (
            _make_stores_and_sources(sid, with_nwp=False)
        )
        station_store.store_weather_source(binding)
        reqs = replace(
            _make_model().data_requirements,
            lookback_steps=2,
            future_dynamic_features=frozenset(),
            supported_time_steps=frozenset({timedelta(days=1)}),
            declared_aggregations=(
                ("precipitation", AggregationMethod.SUM),
                ("temperature", AggregationMethod.MEAN),
            ),
        )
        result = assemble_station_operational_inputs(
            station_id=sid,
            model=_make_model(),
            model_id=_MODEL_ID,
            issue_time=_ISSUE,
            cycle_time=_CYCLE,
            nwp_source="ifs_ecmwf",
            forcing_source=reader,
            weather_forecast_store=nwp_store,
            obs_store=obs_store,
            station_store=station_store,
            basin_store=basin_store,
            model_state_store=state_store,
            clock=_clock,
            forecast_horizon_steps=5,
            time_step=timedelta(days=1),
            requirements_override=reqs,
        )
        assert result is not None
        frame = result[0].data.past_dynamic.sort("timestamp")
        assert frame["timestamp"].to_list() == [start, start + timedelta(days=1)]
        assert frame["precipitation"].to_list() == pytest.approx([24.0, 48.0])
        assert frame["temperature"].to_list() == pytest.approx([7.0, 9.0])


@pytest.mark.parametrize("observed_days", [(), (2,), (1, 2, 3)])
@pytest.mark.parametrize("tolerance", [0, 3])
def test_standard_daily_group_missing_discharge_reaches_fi_gate(
    observed_days: tuple[int, ...], tolerance: int
) -> None:
    import polars as pl

    from sapphire_flow.adapters import forecast_interface as fi
    from sapphire_flow.types.ids import StationGroupId
    from sapphire_flow.types.model import GroupModelInputs
    from tests.unit.flows.test_run_forecast_cycle_group_fi_resolver import (
        SyntheticGroupFIModel,
    )

    raw = SyntheticGroupFIModel()
    spec = raw.input_requirement.dynamic.pop(timedelta(hours=1))
    dynamic = spec.data[fi.FISpatialRepresentation.POINT]
    dynamic.past_known["obs"]["discharge"] = fi.PastKnownVariable(
        lookback=3, max_nan=tolerance, unit=fi.Unit.M3_PER_S
    )
    raw.input_requirement.dynamic[timedelta(days=1)] = spec
    model = fi.ForecastInterfaceAdapter(raw, station_code_resolver=lambda _: "gauge-a")
    sid = StationId(uuid4())
    station_store, basin_store, obs_store, nwp_store, state_store, reanalysis = (
        _make_stores_and_sources(sid, with_obs=False, with_nwp=False, with_state=False)
    )
    obs_store.store_observations(
        [
            make_observation(
                station_id=sid,
                parameter="discharge",
                timestamp=_ISSUE - timedelta(days=day),
                value=float(day),
                rng=random.Random(day),
            )
            for day in observed_days
        ]
    )
    result = assemble_station_operational_inputs(
        station_id=sid,
        model=model,
        model_id=_MODEL_ID,
        issue_time=_ISSUE,
        cycle_time=_CYCLE,
        nwp_source=_NWP_SOURCE,
        forcing_source=reanalysis,
        weather_forecast_store=nwp_store,
        obs_store=obs_store,
        station_store=station_store,
        basin_store=basin_store,
        model_state_store=state_store,
        clock=_clock,
        forecast_horizon_steps=1,
        time_step=timedelta(days=1),
    )
    assert result is not None
    inputs, metadata = result
    frame = inputs.data.past_targets
    assert frame["timestamp"].to_list() == [
        _ISSUE - timedelta(days=n) for n in (3, 2, 1)
    ]
    assert frame["discharge"].is_nan().sum() == 3 - len(observed_days)
    assert frame.filter(pl.col("discharge").is_finite())["discharge"].to_list() == [
        float(n) for n in (3, 2, 1) if n in observed_days
    ]
    assert metadata.input_lineage is None
    if not observed_days:
        assert metadata.observation_staleness_hours is None
    group = GroupModelInputs(
        group_id=StationGroupId(uuid4()),
        station_ids=(sid,),
        past_targets=frame.with_columns(pl.lit(str(sid)).alias("station_id")),
        past_dynamic=pl.DataFrame(
            schema={"station_id": pl.String, "timestamp": pl.Datetime("us", "UTC")}
        ),
        future_dynamic=pl.DataFrame(
            {
                "timestamp": [_ISSUE + timedelta(days=n) for n in (1, 2, 3)],
                "station_id": [str(sid)] * 3,
                "precipitation": [1.0] * 3,
                "temperature": [5.0] * 3,
            }
        ),
        static=None,
        issue_time=_ISSUE,
        time_step=timedelta(days=1),
        forecast_horizon_steps=1,
    )
    issues = model.assess_group_inputs(group)
    assert bool(issues) == (3 - len(observed_days) > tolerance)


# --- Plan 810: daily station inputs keep a regular grid with explicit nulls ---

_DAILY = timedelta(days=1)
_GAP_ISSUE = _utc(2026, 1, 20, 6)  # a non-midnight cycle, as in production
_GAP_LOOKBACK = 7


def _daily_reqs(lookback: int = _GAP_LOOKBACK) -> ModelDataRequirements:
    return ModelDataRequirements(
        target_parameters=frozenset({"discharge"}),
        past_dynamic_features=frozenset(),
        future_dynamic_features=frozenset(),
        static_features=frozenset(),
        supported_time_steps=frozenset({_DAILY}),
        lookback_steps=lookback,
        forecast_horizon_steps=5,
        spatial_input_type=SpatialRepresentation.POINT,
    )


def _day(age: int) -> UtcDatetime:
    """UTC midnight of the complete day ``age`` days before the issue day."""
    return ensure_utc(_utc(2026, 1, 20) - timedelta(days=age))


def _daily_mean(age: int) -> float:
    return 10.0 * age


def _seed_days(
    obs_store: FakeObservationStore, sid: StationId, ages: list[int]
) -> None:
    """Two readings per listed day whose mean is ``_daily_mean(age)``."""
    obs_store.store_observations(
        [
            make_observation(
                station_id=sid,
                parameter="discharge",
                timestamp=ensure_utc(_day(age) + timedelta(hours=hour)),
                value=_daily_mean(age) + offset,
                rng=random.Random(age * 100 + hour),
            )
            for age in ages
            for hour, offset in ((6, -1.0), (18, 1.0))
        ]
    )


def _assemble_daily(
    ages_present: list[int],
    *,
    gaps: PastTargetGaps | None = None,
    lookback: int = _GAP_LOOKBACK,
):
    sid = StationId(uuid4())
    station_store, basin_store, obs_store, nwp_store, state_store, reanalysis = (
        _make_stores_and_sources(sid, with_obs=False, with_nwp=False)
    )
    _seed_days(obs_store, sid, ages_present)
    extra = {} if gaps is None else {"past_target_gaps": gaps}
    return assemble_station_operational_inputs(
        station_id=sid,
        model=_make_model(),
        model_id=_MODEL_ID,
        issue_time=_GAP_ISSUE,
        cycle_time=_GAP_ISSUE,
        nwp_source=_NWP_SOURCE,
        forcing_source=reanalysis,
        weather_forecast_store=nwp_store,
        obs_store=obs_store,
        station_store=station_store,
        basin_store=basin_store,
        model_state_store=state_store,
        clock=lambda: _GAP_ISSUE,
        forecast_horizon_steps=5,
        time_step=_DAILY,
        requirements_override=_daily_reqs(lookback),
        **extra,
    )


def _missing_ages(ages_missing: set[int]) -> list[int]:
    return [age for age in range(1, _GAP_LOOKBACK + 1) if age not in ages_missing]


class TestKeepNullPastTargetGaps:
    """Plan 810 N1-N3: the operational station assembler can keep a regular
    daily grid with null rows instead of skipping the station; it never fills."""

    @pytest.mark.parametrize(
        "missing",
        [
            pytest.param({4, 5}, id="interior-two-day-hole-2433-shape"),
            pytest.param({1}, id="newest-day"),
            pytest.param({1, 2, 3}, id="three-trailing"),
            pytest.param({1, 2, 3, 4}, id="four-trailing"),
            pytest.param({7}, id="oldest-day"),
        ],
    )
    def test_gap_keeps_regular_grid_with_null_rows_and_never_fills(
        self, missing: set[int]
    ) -> None:
        result = _assemble_daily(_missing_ages(missing), gaps=PastTargetGaps.KEEP_NULL)

        assert result is not None
        frame = result[0].data.past_targets
        assert frame["timestamp"].to_list() == [
            _day(age) for age in range(_GAP_LOOKBACK, 0, -1)
        ]
        by_day = dict(
            zip(frame["timestamp"].to_list(), frame["discharge"].to_list(), strict=True)
        )
        assert {_day(age) for age in missing} == {
            day for day, value in by_day.items() if value is None
        }
        # N1: the present days are exactly the daily aggregates of the stored
        # readings; nothing was interpolated or carried forward.
        assert {day: value for day, value in by_day.items() if value is not None} == {
            _day(age): _daily_mean(age) for age in _missing_ages(missing)
        }

    def test_default_policy_still_refuses_an_interior_hole(self) -> None:
        assert _assemble_daily(_missing_ages({4, 5})) is None

    def test_explicit_refuse_returns_none_for_an_interior_hole(self) -> None:
        assert (
            _assemble_daily(_missing_ages({4, 5}), gaps=PastTargetGaps.REFUSE) is None
        )

    def test_gapless_frame_is_identical_under_both_policies(self) -> None:
        kept = _assemble_daily(_missing_ages(set()), gaps=PastTargetGaps.KEEP_NULL)
        strict = _assemble_daily(_missing_ages(set()), gaps=PastTargetGaps.REFUSE)

        assert kept is not None
        assert strict is not None
        assert kept[0].data.past_targets.equals(strict[0].data.past_targets)
        assert kept[0].data.past_targets.schema == strict[0].data.past_targets.schema

    def test_an_empty_frame_stays_empty(self) -> None:
        result = _assemble_daily([], gaps=PastTargetGaps.KEEP_NULL)

        assert result is not None
        assert result[0].data.past_targets.is_empty()

    def test_a_longer_lookback_gets_leading_nulls_beyond_the_observed_days(
        self,
    ) -> None:
        result = _assemble_daily(
            _missing_ages(set()), gaps=PastTargetGaps.KEEP_NULL, lookback=10
        )

        assert result is not None
        frame = result[0].data.past_targets
        assert frame.height == 10
        assert frame["discharge"].null_count() == 3
        assert frame["discharge"].head(3).null_count() == 3


class TestStationCyclePastTargetGapsPolicy:
    def test_daily_step_keeps_null_rows(self) -> None:
        assert (
            station_cycle_past_target_gaps(timedelta(days=1))
            is PastTargetGaps.KEEP_NULL
        )

    @pytest.mark.parametrize("step", [timedelta(hours=1), timedelta(hours=6)])
    def test_sub_daily_steps_keep_the_strict_skip(self, step: timedelta) -> None:
        assert station_cycle_past_target_gaps(step) is PastTargetGaps.REFUSE
