from __future__ import annotations

from datetime import UTC, datetime, timedelta
from itertools import takewhile
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from sapphire_flow.cli.register_deployments import (
    BACKUP_POOL,
    INGEST_POOL,
    WORK_POOL,
    DeploymentSpec,
    _build_specs,
    _flow_source_root,
    _register_one,
    main,
    register_all,
)


def _cron_minute_set(cron: str | None) -> set[int]:
    """Minimal 5-field cron minute-field parser — only the forms this repo's
    schedules actually use: a literal minute (``37``), a step (``*/5``), or a
    comma-separated list of literals (Plan 176 D1, e.g.
    ``1,4,7,11,...``). Not a general cron parser."""
    assert cron is not None
    minute_field = cron.split()[0]
    if minute_field == "*":
        return set(range(60))
    if minute_field.startswith("*/"):
        step = int(minute_field[2:])
        return set(range(0, 60, step))
    return {int(m) for m in minute_field.split(",")}


DEPLOYMENT_NAMES = {
    "ingest-operational-era5-history",
    "ingest-observations",
    "forecast-cycle",
    "backup-database",
    "train-models",
    "run-hindcast",
    "compute-skills",
    "compute-combined-skills",
    "onboard-stations",
    "onboard-model",
    "ingest-weather-history",
    "ingest-recap-reanalysis",
    "collect-bafu-forecasts",
    "collect-bafu-observations",
    # Plan 157 T3: the external-artifact import path — manually triggered,
    # no cron, on the `default` pool like every other non-ingest deployment.
    "import-model-artifact",
    # Plan 805 A5a: the sub-daily shadow cycle, inert until its cron is set.
    "forecast-cycle-shadow",
    # Plan 805 A10c: the BAFU hourly gap fill, inert until its cron is set.
    "fill-bafu-hourly-gaps",
}

# ---------------------------------------------------------------------------
# _build_specs — pure function (env-var driven)
# ---------------------------------------------------------------------------


class TestBuildSpecs:
    def test_default_schedules(self) -> None:
        specs = _build_specs()
        by_name = {s.deployment_name: s for s in specs}

        assert by_name["ingest-observations"].cron == "*/5 * * * *"
        assert by_name["forecast-cycle"].cron == "0 */6 * * *"
        assert by_name["backup-database"].cron == "0 2 * * *"

    def test_on_demand_flows_have_no_cron(self) -> None:
        specs = _build_specs()
        on_demand = {
            "train-models",
            "run-hindcast",
            "compute-skills",
            "compute-combined-skills",
            "onboard-stations",
            "onboard-model",
        }
        for spec in specs:
            if spec.deployment_name in on_demand:
                assert spec.cron is None, f"{spec.deployment_name} should have no cron"

    def test_concurrency_limits(self) -> None:
        specs = _build_specs()
        by_name = {s.deployment_name: s for s in specs}

        assert by_name["forecast-cycle"].concurrency_limit == 1
        assert by_name["train-models"].concurrency_limit == 1
        assert by_name["onboard-model"].concurrency_limit == 1
        assert by_name["ingest-weather-history"].concurrency_limit == 1
        assert by_name["ingest-recap-reanalysis"].concurrency_limit == 1
        # Others should have no concurrency limit
        assert by_name["ingest-observations"].concurrency_limit is None
        assert by_name["backup-database"].concurrency_limit is None
        assert by_name["run-hindcast"].concurrency_limit is None

    def test_ingest_observations_routes_to_ingest_pool(self) -> None:
        specs = _build_specs()
        by_name = {s.deployment_name: s for s in specs}

        assert by_name["ingest-observations"].work_pool_name == "ingest"
        for name, spec in by_name.items():
            if name in (
                "ingest-observations",
                "ingest-operational-era5-history",
                "backup-database",
                "collect-bafu-observations",
                # Plan 805 A10c: downloads from BAFU and writes observations.
                "fill-bafu-hourly-gaps",
            ):
                continue
            assert spec.work_pool_name == "default"
            assert spec.work_pool_name == WORK_POOL

    def test_backup_database_routes_to_the_dedicated_backup_pool(self) -> None:
        """Plan 162 D2: the only worker serving this pool holds the
        read-everything `sapphire_backup` credential."""
        by_name = {s.deployment_name: s for s in _build_specs()}
        assert by_name["backup-database"].work_pool_name == "backup"
        assert by_name["backup-database"].work_pool_name == BACKUP_POOL

    def test_env_var_overrides(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("SCHEDULE_INGEST_OBSERVATIONS", "*/10 * * * *")
        monkeypatch.setenv("SCHEDULE_FORECAST_CYCLE", "0 */3 * * *")
        monkeypatch.setenv("SCHEDULE_BACKUP_DATABASE", "0 4 * * *")
        monkeypatch.setenv("SCHEDULE_INGEST_WEATHER_HISTORY", "30 5 * * *")

        specs = _build_specs()
        by_name = {s.deployment_name: s for s in specs}

        assert by_name["ingest-observations"].cron == "*/10 * * * *"
        assert by_name["forecast-cycle"].cron == "0 */3 * * *"
        assert by_name["backup-database"].cron == "0 4 * * *"
        assert by_name["ingest-weather-history"].cron == "30 5 * * *"

    def test_returns_all_specs(self) -> None:
        # Plan 071 adds weather-history ingest; Plan 111 adds the BAFU
        # forecast collector; Plan 136 adds the BAFU observation collector;
        # Plan 146 adds the recap-reanalysis snow ingest; Plan 157 adds the
        # external-artifact import path; Plan 805 A5a adds the shadow cycle and
        # A10c the BAFU hourly gap fill.
        specs = _build_specs()
        assert len(specs) == 17
        assert {s.deployment_name for s in specs} == DEPLOYMENT_NAMES

    def test_import_model_artifact_is_manual_and_on_the_default_pool(self) -> None:
        """Plan 157 T3. Manually triggered (no cron) and serialized. It sits on
        `default`: a dedicated forecast-cycle pool was built for it and
        REVERTED — with the same image on both sides it bought nothing while
        adding a third pool and a mixed-version upgrade window. A shim-backed
        model will need routing to whichever worker carries that distribution
        (see the split-out shim plan)."""
        by_name = {s.deployment_name: s for s in _build_specs()}
        spec = by_name["import-model-artifact"]
        assert spec.cron is None
        assert spec.concurrency_limit == 1
        assert spec.work_pool_name == WORK_POOL

    def test_bafu_collector_hourly_and_serialized(self) -> None:
        by_name = {s.deployment_name: s for s in _build_specs()}
        bafu = by_name["collect-bafu-forecasts"]
        assert bafu.cron == "0 * * * *"  # hourly default
        assert bafu.concurrency_limit == 1  # never overlap runs
        assert bafu.work_pool_name == WORK_POOL  # default pool, not ingest

    def test_bafu_cron_env_override(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("SCHEDULE_COLLECT_BAFU_FORECASTS", "*/30 * * * *")
        by_name = {s.deployment_name: s for s in _build_specs()}
        assert by_name["collect-bafu-forecasts"].cron == "*/30 * * * *"

    def test_bafu_observation_collector_serialized_and_on_ingest_pool(self) -> None:
        """Plan 176 D5/T1: routed onto the `ingest` pool (nearly-idle,
        dedicated event loop) rather than the shared `default` pool, so a
        CPU-pegging forecast-cycle run cannot starve the collector's poll
        loop the way Plan 098 measured on `default`."""
        by_name = {s.deployment_name: s for s in _build_specs()}
        bafu_obs = by_name["collect-bafu-observations"]
        assert bafu_obs.concurrency_limit == 1  # never overlap runs
        assert bafu_obs.work_pool_name == INGEST_POOL  # Plan 176 D5, not default

    def test_bafu_observation_cron_env_override(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("SCHEDULE_COLLECT_BAFU_OBSERVATIONS", "*/15 * * * *")
        by_name = {s.deployment_name: s for s in _build_specs()}
        assert by_name["collect-bafu-observations"].cron == "*/15 * * * *"

    def test_bafu_observation_default_minute_is_disjoint_from_the_other_schedules(
        self,
    ) -> None:
        """Plan 175 D4 lock: a future "tidy the cron back onto a round
        number" edit must not silently re-collide the collector with
        ingest-observations' `*/5` tick or the BAFU-forecast collector's
        `0 * * * *` tick."""
        by_name = {s.deployment_name: s for s in _build_specs()}
        bafu_obs_minutes = _cron_minute_set(by_name["collect-bafu-observations"].cron)
        ingest_minutes = _cron_minute_set(by_name["ingest-observations"].cron)
        bafu_forecast_minutes = _cron_minute_set(by_name["collect-bafu-forecasts"].cron)

        assert all(m % 5 != 0 for m in bafu_obs_minutes)
        assert bafu_obs_minutes.isdisjoint(ingest_minutes)
        assert bafu_obs_minutes.isdisjoint(bafu_forecast_minutes)


def _cyclic_gaps(minutes: set[int]) -> list[int]:
    """Consecutive gaps between sorted minutes, INCLUDING the wrap from the
    largest minute back to the smallest across the `:59 -> :01` hour
    boundary — a plain `diff` would miss exactly that wrap gap."""
    ordered = sorted(minutes)
    # strict=False (deliberate, not the default omission): a single-minute
    # cron has an empty `ordered[1:]` — zip must degrade to [] there, not
    # raise, so the wrap-only gap below still produces a clean (large)
    # assertion failure rather than a crash.
    gaps = [b - a for a, b in zip(ordered, ordered[1:], strict=False)]
    gaps.append((ordered[0] + 60) - ordered[-1])
    return gaps


class TestBafuObservationCadenceProperties:
    """Plan 176 D1, tightened by Plan 189 T2 — the schedule is locked as
    PROPERTIES, not a literal cron string: max cyclic gap <=3 min (a 2.33x
    margin on Plan 176 T7's measured 7.0 min minimum publish gap — the
    original 4 min bound was only a 1.75x margin against that same
    measurement, below D1's own "tighten if under ~8 min" pre-commitment),
    min gap >=2 min (RELAXED from D1's original >=3 — `max<=3` AND `min>=3`
    together are arithmetically incompatible with "no minute divisible by
    5", see docs/plans/archive/189-audit-window-edge-and-poll-bound.md § T2), and
    every minute non-divisible by 5 (never shares a minute with
    ingest-observations' `*/5` tick)."""

    def test_max_cyclic_gap_is_at_most_three_minutes(self) -> None:
        by_name = {s.deployment_name: s for s in _build_specs()}
        minutes = _cron_minute_set(by_name["collect-bafu-observations"].cron)
        assert max(_cyclic_gaps(minutes)) <= 3

    def test_min_gap_is_at_least_two_minutes(self) -> None:
        by_name = {s.deployment_name: s for s in _build_specs()}
        minutes = _cron_minute_set(by_name["collect-bafu-observations"].cron)
        assert min(_cyclic_gaps(minutes)) >= 2

    def test_cron_is_accepted_by_prefects_cron_schedule(self) -> None:
        """A property test over the minute FIELD ALONE would miss a
        malformed full cron string (bad field count, invalid day/month
        syntax) — parse the whole thing through Prefect's own validator,
        the way the reviewer checked the proposed list (Plan 189 T2)."""
        from prefect.client.schemas.schedules import CronSchedule

        by_name = {s.deployment_name: s for s in _build_specs()}
        cron = by_name["collect-bafu-observations"].cron
        assert cron is not None
        CronSchedule(cron=cron)  # raises on an invalid expression

    def test_runs_every_hour_of_every_day(self) -> None:
        # The gap/divisibility assertions above read ONLY the minute field, so
        # a cron restricted to (say) hour 00 would satisfy every one of them
        # while silently dropping 23 hours of slots a day. Pin the rest of the
        # expression too.
        by_name = {s.deployment_name: s for s in _build_specs()}
        cron = by_name["collect-bafu-observations"].cron
        assert cron is not None
        fields = cron.split()
        assert len(fields) == 5, f"expected a 5-field cron, got {cron!r}"
        assert fields[1:] == ["*", "*", "*", "*"], (
            f"collector cron must run every hour of every day, got {cron!r} — "
            "a restricted hour/day field loses whole days of 10-minute slots "
            "while still passing the minute-only gap assertions"
        )

    def test_every_scheduled_minute_is_non_divisible_by_five(self) -> None:
        by_name = {s.deployment_name: s for s in _build_specs()}
        minutes = _cron_minute_set(by_name["collect-bafu-observations"].cron)
        assert all(m % 5 != 0 for m in minutes)
        assert len(minutes) >= 15  # roughly 2.5x the grid's 6/hour

    def test_ingest_weather_history_daily_deployment(self) -> None:
        """Plan-071 rolling-ingest flow is registered as a daily deployment."""
        specs = _build_specs()
        by_name = {s.deployment_name: s for s in specs}

        spec = by_name["ingest-weather-history"]
        assert spec.cron == "0 6 * * *"
        assert spec.flow_module == "sapphire_flow.flows.ingest_weather_history"
        assert spec.flow_attr == "ingest_weather_history_flow"

    def test_ingest_recap_reanalysis_daily_deployment(self) -> None:
        """Plan 146 D2: the recap-reanalysis snow ingest is a daily, serialized
        deployment — mirrors ingest-weather-history's shape."""
        specs = _build_specs()
        by_name = {s.deployment_name: s for s in specs}

        spec = by_name["ingest-recap-reanalysis"]
        assert spec.cron == "0 5 * * *"
        assert spec.concurrency_limit == 1
        assert spec.flow_module == "sapphire_flow.flows.ingest_recap_reanalysis"
        assert spec.flow_attr == "ingest_recap_reanalysis_flow"
        assert spec.work_pool_name == WORK_POOL

    def test_ingest_recap_reanalysis_cron_env_override(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("SCHEDULE_INGEST_SNOW_REANALYSIS", "15 4 * * *")
        by_name = {s.deployment_name: s for s in _build_specs()}
        assert by_name["ingest-recap-reanalysis"].cron == "15 4 * * *"

    def test_all_deployment_names_unique(self) -> None:
        specs = _build_specs()
        names = [s.deployment_name for s in specs]
        assert len(names) == len(set(names))

    def test_all_flow_modules_are_valid_python_paths(self) -> None:
        specs = _build_specs()
        for spec in specs:
            parts = spec.flow_module.split(".")
            assert all(p.isidentifier() for p in parts), (
                f"{spec.flow_module} is not a valid Python module path"
            )

    def test_all_flow_modules_importable_and_attrs_exist(self) -> None:
        """Catch stale module/attr references — the #1 risk mocks hide."""
        import importlib

        specs = _build_specs()
        for spec in specs:
            module = importlib.import_module(spec.flow_module)
            flow_fn = getattr(module, spec.flow_attr, None)
            assert flow_fn is not None, (
                f"{spec.flow_module}.{spec.flow_attr} does not exist"
            )
            assert hasattr(flow_fn, "fn"), (
                f"{spec.flow_module}.{spec.flow_attr} is not a Prefect flow"
            )


# ---------------------------------------------------------------------------
# _register_one — needs mocked import + adeploy
# ---------------------------------------------------------------------------


class TestRegisterOne:
    @pytest.mark.asyncio
    async def test_registers_scheduled_flow(self) -> None:
        spec = DeploymentSpec(
            flow_module="sapphire_flow.flows.backup",
            flow_attr="backup_database_flow",
            deployment_name="backup-database",
            cron="0 2 * * *",
            work_pool_name=WORK_POOL,
        )

        mock_sourced_flow = MagicMock()
        mock_sourced_flow.adeploy = AsyncMock(return_value="deploy-id-123")
        mock_flow = MagicMock()
        mock_flow.afrom_source = AsyncMock(return_value=mock_sourced_flow)
        mock_module = MagicMock()
        mock_module.backup_database_flow = mock_flow

        client = AsyncMock()
        client.read_deployment_by_name.return_value.parameters = {}
        with (
            patch("prefect.client.orchestration.get_client") as get_client,
            patch("importlib.import_module", return_value=mock_module) as mock_import,
        ):
            get_client.return_value.__aenter__ = AsyncMock(return_value=client)
            get_client.return_value.__aexit__ = AsyncMock(return_value=False)
            await _register_one(spec)

        mock_import.assert_called_once_with("sapphire_flow.flows.backup")
        mock_flow.afrom_source.assert_awaited_once()
        from_source_kwargs = mock_flow.afrom_source.call_args[1]
        assert from_source_kwargs["source"] == "/app"
        assert (
            from_source_kwargs["entrypoint"]
            == "src/sapphire_flow/flows/backup.py:backup_database_flow"
        )
        mock_sourced_flow.adeploy.assert_awaited_once()
        call_kwargs = mock_sourced_flow.adeploy.call_args[1]
        assert call_kwargs["name"] == "backup-database"
        assert call_kwargs["work_pool_name"] == spec.work_pool_name
        assert call_kwargs["cron"] == "0 2 * * *"
        assert call_kwargs["build"] is False
        assert call_kwargs["push"] is False
        assert "concurrency_limit" not in call_kwargs

    @pytest.mark.asyncio
    async def test_registers_on_demand_flow_with_concurrency(self) -> None:
        spec = DeploymentSpec(
            flow_module="sapphire_flow.flows.train_models",
            flow_attr="train_models_flow",
            deployment_name="train-models",
            concurrency_limit=1,
        )

        mock_sourced_flow = MagicMock()
        mock_sourced_flow.adeploy = AsyncMock(return_value="deploy-id-456")
        mock_flow = MagicMock()
        mock_flow.afrom_source = AsyncMock(return_value=mock_sourced_flow)
        mock_module = MagicMock()
        mock_module.train_models_flow = mock_flow

        with patch("importlib.import_module", return_value=mock_module):
            await _register_one(spec)

        call_kwargs = mock_sourced_flow.adeploy.call_args[1]
        assert "cron" not in call_kwargs
        assert call_kwargs["concurrency_limit"] == 1

    @pytest.mark.asyncio
    async def test_register_one_uses_spec_work_pool(self) -> None:
        spec = DeploymentSpec(
            flow_module="sapphire_flow.flows.ingest_observations",
            flow_attr="ingest_observations_flow",
            deployment_name="ingest-observations",
            cron="*/5 * * * *",
            work_pool_name="ingest",
        )

        mock_sourced_flow = MagicMock()
        mock_sourced_flow.adeploy = AsyncMock(return_value="deploy-id-789")
        mock_flow = MagicMock()
        mock_flow.afrom_source = AsyncMock(return_value=mock_sourced_flow)
        mock_module = MagicMock()
        mock_module.ingest_observations_flow = mock_flow

        with patch("importlib.import_module", return_value=mock_module):
            await _register_one(spec)

        assert mock_sourced_flow.adeploy.call_args[1]["work_pool_name"] == "ingest"

    @pytest.mark.asyncio
    async def test_import_error_propagates(self) -> None:
        spec = DeploymentSpec(
            flow_module="nonexistent.module",
            flow_attr="some_flow",
            deployment_name="bad-deploy",
        )
        with (
            patch(
                "importlib.import_module",
                side_effect=ModuleNotFoundError("nonexistent"),
            ),
            pytest.raises(ModuleNotFoundError),
        ):
            await _register_one(spec)


# ---------------------------------------------------------------------------
# register_all — needs mocked Prefect client
# ---------------------------------------------------------------------------


class TestRegisterAll:
    @pytest.mark.asyncio
    async def test_creates_work_pool_and_registers_all(self) -> None:
        mock_client = AsyncMock()
        mock_client.create_work_pool = AsyncMock()

        mock_register = AsyncMock()

        with (
            patch(
                "prefect.client.orchestration.get_client",
            ) as mock_get_client,
            patch(
                "sapphire_flow.cli.register_deployments._register_one",
                mock_register,
            ),
        ):
            mock_get_client.return_value.__aenter__ = AsyncMock(
                return_value=mock_client
            )
            mock_get_client.return_value.__aexit__ = AsyncMock(return_value=False)

            await register_all()

        assert mock_client.create_work_pool.await_count == 3
        assert {
            c.args[0].name for c in mock_client.create_work_pool.await_args_list
        } == {"default", "ingest", "backup"}
        assert {
            c.args[0].deployment_name for c in mock_register.await_args_list
        } == DEPLOYMENT_NAMES

    @pytest.mark.asyncio
    async def test_handles_existing_work_pool(self) -> None:
        from prefect.exceptions import ObjectAlreadyExists

        def _raise_if_default(work_pool):  # type: ignore[no-untyped-def]
            if work_pool.name == "default":
                raise ObjectAlreadyExists("pool exists")
            return None

        mock_client = AsyncMock()
        mock_client.create_work_pool = AsyncMock(side_effect=_raise_if_default)

        mock_register = AsyncMock()

        with (
            patch(
                "prefect.client.orchestration.get_client",
            ) as mock_get_client,
            patch(
                "sapphire_flow.cli.register_deployments._register_one",
                mock_register,
            ),
        ):
            mock_get_client.return_value.__aenter__ = AsyncMock(
                return_value=mock_client
            )
            mock_get_client.return_value.__aexit__ = AsyncMock(return_value=False)

            # Should NOT raise — the per-iteration guard catches the raising call
            # ("default" pre-exists) while "ingest" and "backup" are created.
            await register_all()

        # All three pools were attempted despite one raising.
        assert {
            c.args[0].name for c in mock_client.create_work_pool.await_args_list
        } == {"default", "ingest", "backup"}
        assert {
            c.args[0].deployment_name for c in mock_register.await_args_list
        } == DEPLOYMENT_NAMES

    @pytest.mark.asyncio
    async def test_handles_all_work_pools_existing(self) -> None:
        from prefect.exceptions import ObjectAlreadyExists

        mock_client = AsyncMock()
        mock_client.create_work_pool = AsyncMock(
            side_effect=[
                ObjectAlreadyExists("pool exists"),
                ObjectAlreadyExists("pool exists"),
                ObjectAlreadyExists("pool exists"),
            ]
        )

        mock_register = AsyncMock()

        with (
            patch(
                "prefect.client.orchestration.get_client",
            ) as mock_get_client,
            patch(
                "sapphire_flow.cli.register_deployments._register_one",
                mock_register,
            ),
        ):
            mock_get_client.return_value.__aenter__ = AsyncMock(
                return_value=mock_client
            )
            mock_get_client.return_value.__aexit__ = AsyncMock(return_value=False)

            # All three pools already exist — every raise is caught, all specs
            # register.
            await register_all()

        assert mock_client.create_work_pool.await_count == 3
        assert mock_register.await_count == len(DEPLOYMENT_NAMES)


# ---------------------------------------------------------------------------
# Plan 511 D4/T2: a host can opt out of deployments (SAPPHIRE_SKIP_DEPLOYMENTS)
# ---------------------------------------------------------------------------

_NEPAL_SKIP = (
    "collect-bafu-forecasts,collect-bafu-observations,"
    "ingest-operational-era5-history,forecast-cycle-shadow,fill-bafu-hourly-gaps"
)


class TestSkippedDeployments:
    def test_unset_registers_every_deployment(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("SAPPHIRE_SKIP_DEPLOYMENTS", raising=False)
        assert {s.deployment_name for s in _build_specs()} == DEPLOYMENT_NAMES

    def test_the_nepal_skip_list_leaves_the_complete_named_set(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("SAPPHIRE_SKIP_DEPLOYMENTS", _NEPAL_SKIP)
        names = {s.deployment_name for s in _build_specs()}
        assert names == {
            "ingest-observations",
            "forecast-cycle",
            "backup-database",
            "train-models",
            "run-hindcast",
            "compute-skills",
            "compute-combined-skills",
            "onboard-stations",
            "onboard-model",
            "ingest-weather-history",
            "ingest-recap-reanalysis",
            "import-model-artifact",
        }

    def test_no_bafu_deployment_survives_the_nepal_skip_list(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("SAPPHIRE_SKIP_DEPLOYMENTS", _NEPAL_SKIP)
        assert not [s for s in _build_specs() if "bafu" in s.deployment_name]

    def test_whitespace_and_empty_entries_are_tolerated(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(
            "SAPPHIRE_SKIP_DEPLOYMENTS", " collect-bafu-forecasts , ,train-models,"
        )
        names = {s.deployment_name for s in _build_specs()}
        assert names == DEPLOYMENT_NAMES - {"collect-bafu-forecasts", "train-models"}

    def test_an_unknown_name_fails_loudly(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("SAPPHIRE_SKIP_DEPLOYMENTS", "collect-bafu-forecast")
        with pytest.raises(ValueError, match="unknown deployments"):
            _build_specs()

    def test_the_compose_skip_list_is_accepted(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The value the Nepal compose overlay actually sets names real deployments."""
        import yaml

        overlay = yaml.safe_load(
            (
                Path(__file__).resolve().parents[3] / "docker-compose.nepal-cloud.yml"
            ).read_text()
        )
        monkeypatch.setenv(
            "SAPPHIRE_SKIP_DEPLOYMENTS",
            overlay["services"]["init"]["environment"]["SAPPHIRE_SKIP_DEPLOYMENTS"],
        )
        assert not [s for s in _build_specs() if "bafu" in s.deployment_name]


class TestOnlyDeployments:
    def test_unset_returns_every_spec(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("SAPPHIRE_ONLY_DEPLOYMENTS", raising=False)
        monkeypatch.delenv("SAPPHIRE_SKIP_DEPLOYMENTS", raising=False)
        assert {s.deployment_name for s in _build_specs()} == DEPLOYMENT_NAMES

    def test_returns_exactly_the_named_specs(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("SAPPHIRE_SKIP_DEPLOYMENTS", raising=False)
        monkeypatch.setenv(
            "SAPPHIRE_ONLY_DEPLOYMENTS",
            "ingest-operational-era5-history, import-model-artifact",
        )
        assert {s.deployment_name for s in _build_specs()} == {
            "ingest-operational-era5-history",
            "import-model-artifact",
        }

    def test_an_unknown_name_fails_loudly(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("SAPPHIRE_SKIP_DEPLOYMENTS", raising=False)
        monkeypatch.setenv("SAPPHIRE_ONLY_DEPLOYMENTS", "no-such-deployment")
        with pytest.raises(ValueError, match="SAPPHIRE_ONLY_DEPLOYMENTS"):
            _build_specs()

    def test_only_together_with_skip_is_rejected(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("SAPPHIRE_ONLY_DEPLOYMENTS", "train-models")
        monkeypatch.setenv("SAPPHIRE_SKIP_DEPLOYMENTS", "run-hindcast")
        with pytest.raises(ValueError, match="cannot both be set"):
            _build_specs()

    @pytest.mark.asyncio
    async def test_register_all_creates_pools_only_for_selected_specs(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("SAPPHIRE_SKIP_DEPLOYMENTS", raising=False)
        monkeypatch.setenv("SAPPHIRE_ONLY_DEPLOYMENTS", "import-model-artifact")
        mock_client = AsyncMock()
        with (
            patch("prefect.client.orchestration.get_client") as mock_get_client,
            patch(
                "sapphire_flow.cli.register_deployments._register_one",
                AsyncMock(),
            ) as mock_register,
        ):
            mock_get_client.return_value.__aenter__ = AsyncMock(
                return_value=mock_client
            )
            mock_get_client.return_value.__aexit__ = AsyncMock(return_value=False)
            await register_all()

        created = {c.args[0].name for c in mock_client.create_work_pool.call_args_list}
        assert created == {WORK_POOL}
        assert mock_register.await_count == 1


class TestFlowSourceRoot:
    def test_defaults_to_app(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("SAPPHIRE_FLOW_SOURCE_ROOT", raising=False)
        assert _flow_source_root() == "/app"

    def test_env_overrides_default(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("SAPPHIRE_FLOW_SOURCE_ROOT", "/tmp/checkout")
        assert _flow_source_root() == "/tmp/checkout"

    @pytest.mark.asyncio
    async def test_register_one_passes_env_source_root(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("SAPPHIRE_FLOW_SOURCE_ROOT", "/tmp/checkout")
        spec = DeploymentSpec(
            flow_module="sapphire_flow.flows.import_model_artifact",
            flow_attr="import_model_artifact_flow",
            deployment_name="import-model-artifact",
        )
        sourced = MagicMock()
        sourced.adeploy = AsyncMock(return_value="id")
        flow = MagicMock()
        flow.afrom_source = AsyncMock(return_value=sourced)
        module = MagicMock()
        module.import_model_artifact_flow = flow
        with patch("importlib.import_module", return_value=module):
            await _register_one(spec)
        assert flow.afrom_source.call_args[1]["source"] == "/tmp/checkout"


class TestForecastConfigOverlay:
    @pytest.mark.parametrize("raw", [None, ""])
    def test_disabled(self, raw: str | None) -> None:
        from sapphire_flow.cli.register_deployments import ForecastConfigOverlay

        assert ForecastConfigOverlay.parse(raw) is None

    @pytest.mark.parametrize(
        "raw",
        [
            " ",
            "relative.toml",
            "/a,,/b",
            "/a,",
            "/a/../b",
            "/a/./b",
            "/a//b",
            "/a\n/b",
            "/${PATH}/a",
        ],
    )
    def test_malformed_paths_fail_without_echoing_input(self, raw: str) -> None:
        from sapphire_flow.cli.register_deployments import ForecastConfigOverlay

        with pytest.raises(ValueError, match="forecast overlays"):
            ForecastConfigOverlay.parse(raw)

    def test_order_and_runtime_parser_round_trip(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from sapphire_flow.cli.register_deployments import ForecastConfigOverlay
        from sapphire_flow.config._overlay import _resolve_overlay_paths

        overlay = ForecastConfigOverlay.parse(
            " /app/base.toml, /app/config/overlays/nhs-provider.toml "
        )
        assert overlay is not None
        monkeypatch.setenv("SAPPHIRE_CONFIG_OVERLAY", overlay.environment_value())
        assert tuple(_resolve_overlay_paths()) == overlay.paths

    def test_only_forecast_spec_receives_selection(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(
            "SAPPHIRE_FORECAST_CONFIG_OVERLAY",
            "/app/base.toml,/app/config/overlays/nhs-provider.toml",
        )
        specs = _build_specs()
        assert [
            s.deployment_name for s in specs if s.forecast_config_overlay is not None
        ] == ["forecast-cycle", "forecast-cycle-shadow"]

    def test_skipped_forecast_stays_skipped(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(
            "SAPPHIRE_FORECAST_CONFIG_OVERLAY",
            "/app/base.toml,/app/config/overlays/nhs-provider.toml",
        )
        monkeypatch.setenv("SAPPHIRE_SKIP_DEPLOYMENTS", "forecast-cycle")
        assert "forecast-cycle" not in {s.deployment_name for s in _build_specs()}


class TestForecastJobVariables:
    def test_set_repeat_and_clear_preserve_unrelated_values(self) -> None:
        from copy import deepcopy

        from sapphire_flow.cli.register_deployments import (
            ForecastConfigOverlay,
            forecast_job_variables,
        )

        existing = {
            "env": {"OTHER": "unchanged", "NULL": None},
            "working_dir": "/app",
            "labels": {"safe": "value"},
        }
        original = deepcopy(existing)
        overlay = ForecastConfigOverlay.parse(
            "/app/base.toml,/app/config/overlays/nhs-provider.toml"
        )
        configured = forecast_job_variables(existing, overlay)
        assert forecast_job_variables(configured, overlay) == configured
        assert forecast_job_variables(configured, None) == original
        assert existing == original
        assert configured["env"] == {
            "OTHER": "unchanged",
            "NULL": None,
            "SAPPHIRE_FORECAST_CONFIG_OVERLAY": (
                "/app/base.toml,/app/config/overlays/nhs-provider.toml"
            ),
        }

    @pytest.mark.parametrize(
        "existing",
        [None, [], {"env": None}, {"env": []}, {1: "bad"}, {"env": {1: "bad"}}],
    )
    def test_malformed_shapes_refuse(self, existing: object) -> None:
        from sapphire_flow.cli.register_deployments import forecast_job_variables

        with pytest.raises(ValueError, match="must be a string-keyed mapping"):
            forecast_job_variables(existing, None)

    def test_new_disabled_deployment_does_not_add_environment(self) -> None:
        from sapphire_flow.cli.register_deployments import forecast_job_variables

        assert forecast_job_variables({}, None) == {}


class TestForecastDeploymentRegistration:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("existing", [False, True])
    async def test_actual_adeploy_kwargs_preserve_operator_parameters(
        self, existing: bool
    ) -> None:
        from copy import deepcopy
        from types import SimpleNamespace

        from prefect.exceptions import ObjectNotFound

        from sapphire_flow.cli.register_deployments import ForecastConfigOverlay

        parameters = {
            "data_use": "provisional_rating",
            "cycle_time": None,
            "station_ids": ["synthetic"],
        }
        variables = {"env": {"OTHER": "preserved"}, "working_dir": "/app"}
        original = deepcopy((parameters, variables))
        client = AsyncMock()
        if existing:
            client.read_deployment_by_name.return_value = SimpleNamespace(
                parameters=parameters,
                job_variables=variables,
            )
        else:
            client.read_deployment_by_name.side_effect = ObjectNotFound(
                http_exc=RuntimeError("absent")
            )
        sourced = MagicMock(adeploy=AsyncMock(return_value="deployment-id"))
        flow = MagicMock(afrom_source=AsyncMock(return_value=sourced))
        flow.name = "run-forecast-cycle"
        module = SimpleNamespace(run_forecast_cycle_flow=flow)
        overlay = ForecastConfigOverlay.parse(
            "/app/config/overlays/nepal-daily-weather.toml,/app/config/overlays/nhs-provider.toml"
        )
        spec = DeploymentSpec(
            flow_module="sapphire_flow.flows.run_forecast_cycle",
            flow_attr="run_forecast_cycle_flow",
            deployment_name="forecast-cycle",
            cron="15 0 * * *",
            concurrency_limit=1,
            forecast_config_overlay=overlay,
        )
        with (
            patch("prefect.client.orchestration.get_client") as get_client,
            patch("importlib.import_module", return_value=module),
        ):
            get_client.return_value.__aenter__ = AsyncMock(return_value=client)
            get_client.return_value.__aexit__ = AsyncMock(return_value=False)
            await _register_one(spec)
            await _register_one(spec)
        for call in sourced.adeploy.await_args_list:
            assert call.kwargs["parameters"] == (parameters if existing else {})
            assert call.kwargs["cron"] == "15 0 * * *"
            assert call.kwargs["concurrency_limit"] == 1
            assert (
                call.kwargs["job_variables"]["env"]["SAPPHIRE_FORECAST_CONFIG_OVERLAY"]
                == overlay.environment_value()
            )
            if existing:
                assert call.kwargs["job_variables"]["env"]["OTHER"] == "preserved"
        assert (parameters, variables) == original


class TestBackupDeploymentRegistration:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("existing", [False, True])
    async def test_preserves_operator_parameters_but_drops_config_owned_ones(
        self, existing: bool
    ) -> None:
        from types import SimpleNamespace

        from prefect.client.schemas.responses import DeploymentResponse
        from prefect.exceptions import ObjectNotFound

        parameters = {
            "backup_dir": "/operator/backups",
            "keep_count": 2,
            "exclude_table_data": [],
            "future_parameter": {"preserve": ["all", "values"]},
        }
        # keep_count / exclude_table_data are owned by the deployment config's
        # [backup] section; a stored copy would silently override it.
        expected = {
            "backup_dir": "/operator/backups",
            "future_parameter": {"preserve": ["all", "values"]},
        }
        client = AsyncMock()
        if existing:
            client.read_deployment_by_name.return_value = DeploymentResponse(
                name="backup-database",
                flow_id="00000000-0000-0000-0000-000000000001",
                parameters=parameters,
            )
        else:
            client.read_deployment_by_name.side_effect = ObjectNotFound(
                http_exc=RuntimeError("absent")
            )
        sourced = MagicMock(adeploy=AsyncMock(return_value="deployment-id"))
        flow = MagicMock(afrom_source=AsyncMock(return_value=sourced))
        flow.name = "backup-database"
        module = SimpleNamespace(backup_database_flow=flow)
        spec = next(s for s in _build_specs() if s.deployment_name == "backup-database")
        with (
            patch("prefect.client.orchestration.get_client") as get_client,
            patch("importlib.import_module", return_value=module),
        ):
            get_client.return_value.__aenter__ = AsyncMock(return_value=client)
            get_client.return_value.__aexit__ = AsyncMock(return_value=False)
            await _register_one(spec)
            await _register_one(spec)
        assert client.read_deployment_by_name.await_count == 2
        client.read_deployment_by_name.assert_awaited_with(
            "backup-database/backup-database"
        )
        for call in sourced.adeploy.await_args_list:
            assert call.kwargs["parameters"] == (expected if existing else {})
            assert "job_variables" not in call.kwargs
            assert call.kwargs["work_pool_name"] == BACKUP_POOL
            assert call.kwargs["cron"] == "0 2 * * *"
            assert "concurrency_limit" not in call.kwargs

    @pytest.mark.asyncio
    async def test_lookup_failure_stops_registration(self) -> None:
        from types import SimpleNamespace

        client = AsyncMock()
        client.read_deployment_by_name.side_effect = RuntimeError("lookup unavailable")
        sourced = MagicMock(adeploy=AsyncMock())
        flow = MagicMock(afrom_source=AsyncMock(return_value=sourced))
        flow.name = "backup-database"
        spec = next(s for s in _build_specs() if s.deployment_name == "backup-database")
        with (
            patch("prefect.client.orchestration.get_client") as get_client,
            patch(
                "importlib.import_module",
                return_value=SimpleNamespace(backup_database_flow=flow),
            ),
            pytest.raises(RuntimeError, match="lookup unavailable"),
        ):
            get_client.return_value.__aenter__ = AsyncMock(return_value=client)
            get_client.return_value.__aexit__ = AsyncMock(return_value=False)
            await _register_one(spec)
        sourced.adeploy.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("existing", [False, True])
    async def test_real_prefect_deployment_drops_config_owned_parameters(
        self, existing: bool
    ) -> None:
        from prefect.client.schemas.responses import DeploymentResponse
        from prefect.exceptions import ObjectNotFound

        from sapphire_flow.flows.backup import backup_database_flow

        parameters = {
            "backup_dir": "/operator/backups",
            "keep_count": 2,
            "exclude_table_data": [],
        }
        client = AsyncMock()
        if existing:
            client.read_deployment_by_name.return_value = DeploymentResponse(
                name="backup-database",
                flow_id="00000000-0000-0000-0000-000000000001",
                parameters=parameters,
            )
        else:
            client.read_deployment_by_name.side_effect = ObjectNotFound(
                http_exc=RuntimeError("absent")
            )
        spec = next(s for s in _build_specs() if s.deployment_name == "backup-database")
        with (
            patch("prefect.client.orchestration.get_client") as get_client,
            patch.object(
                backup_database_flow,
                "afrom_source",
                AsyncMock(return_value=backup_database_flow),
            ),
            patch(
                "prefect.deployments.runner.adeploy", new_callable=AsyncMock
            ) as deploy,
        ):
            get_client.return_value.__aenter__ = AsyncMock(return_value=client)
            get_client.return_value.__aexit__ = AsyncMock(return_value=False)
            deploy.return_value = ["deployment-id"]
            await _register_one(spec)
            deployment = deploy.await_args.args[0]
            # The real pinned Prefect Flow.adeploy / ato_deployment constructs
            # the model used for the API update. Omitting parameters resets it.
            assert deployment.model_dump(exclude_unset=True)["parameters"] == (
                {"backup_dir": "/operator/backups"} if existing else {}
            )
            await backup_database_flow.adeploy(
                name="backup-database",
                work_pool_name=BACKUP_POOL,
                build=False,
                push=False,
                print_next_steps=False,
            )
            assert (
                deploy.await_args.args[0].model_dump(exclude_unset=True)["parameters"]
                == {}
            )
        defaults = backup_database_flow.parameters.properties
        assert defaults["backup_dir"]["default"] == "/data/backups"
        # unset: resolved at run time from the deployment config's [backup]
        assert defaults["keep_count"]["default"] is None
        assert defaults["exclude_table_data"]["default"] is None


def test_explicit_spec_environment_ignores_ambient(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sapphire_flow.cli.register_deployments import build_deployment_specs

    baseline = build_deployment_specs({})
    monkeypatch.setenv("SCHEDULE_FORECAST_CYCLE", "7 * * * *")
    monkeypatch.setenv("SAPPHIRE_SKIP_DEPLOYMENTS", "collect-bafu-forecasts")
    assert build_deployment_specs({}) == baseline
    runtime = {spec.deployment_name: spec for spec in _build_specs()}
    assert runtime["forecast-cycle"].cron == "7 * * * *"
    assert "collect-bafu-forecasts" not in runtime


def test_explicit_subset_ignores_ambient_and_logs_only_at_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import Mock

    from sapphire_flow.cli import register_deployments as registrar

    log = Mock()
    monkeypatch.setattr(registrar, "log", log)
    monkeypatch.setenv("SAPPHIRE_ONLY_DEPLOYMENTS", "forecast-cycle")
    monkeypatch.setenv("SAPPHIRE_FLOW_SOURCE_ROOT", "/tmp/runtime-checkout")
    monkeypatch.delenv("SAPPHIRE_SKIP_DEPLOYMENTS", raising=False)

    def forbid_runtime_source_root() -> str:
        pytest.fail("Pure preview must not resolve the runtime source root")

    with monkeypatch.context() as preview_patch:
        preview_patch.setattr(
            registrar, "_flow_source_root", forbid_runtime_source_root
        )
        explicit = registrar.build_deployment_specs(
            {"SAPPHIRE_ONLY_DEPLOYMENTS": "collect-bafu-forecasts"}
        )
        assert [spec.deployment_name for spec in explicit] == ["collect-bafu-forecasts"]
        assert len(registrar.build_deployment_specs({})) > 1
        log.info.assert_not_called()
    assert registrar._flow_source_root() == "/tmp/runtime-checkout"
    assert [spec.deployment_name for spec in registrar._build_specs()] == [
        "forecast-cycle"
    ]
    log.info.assert_called_once_with("deployments.subset", only=["forecast-cycle"])


def test_explicit_subset_preserves_selector_validation() -> None:
    from sapphire_flow.cli.register_deployments import build_deployment_specs

    with pytest.raises(ValueError, match="SAPPHIRE_ONLY_DEPLOYMENTS"):
        build_deployment_specs({"SAPPHIRE_ONLY_DEPLOYMENTS": "unknown"})
    with pytest.raises(ValueError, match="SAPPHIRE_SKIP_DEPLOYMENTS"):
        build_deployment_specs(
            {
                "SAPPHIRE_ONLY_DEPLOYMENTS": "forecast-cycle",
                "SAPPHIRE_SKIP_DEPLOYMENTS": "collect-bafu-forecasts",
            }
        )


class TestEra5RefreshRegistration:
    def test_opt_in_preserves_existing_specs(self) -> None:
        baseline = _build_specs({})
        specs = _build_specs(
            {
                "SCHEDULE_REFRESH_OPERATIONAL_ERA5": "35 0 * * *",
                "SAPPHIRE_ERA5_WEATHER_SCOPE": "nepal21",
            }
        )
        refresh = specs[0]
        assert specs[1:] == baseline
        assert refresh.parameters == (("weather_scope", "nepal21"),)
        assert (refresh.work_pool_name, refresh.concurrency_limit, refresh.cron) == (
            "ingest",
            1,
            "35 0 * * *",
        )

    @pytest.mark.parametrize(
        "env",
        [
            {"SCHEDULE_REFRESH_OPERATIONAL_ERA5": "35 0 * * *"},
            {"SAPPHIRE_ERA5_WEATHER_SCOPE": "nepal21"},
            {
                "SCHEDULE_REFRESH_OPERATIONAL_ERA5": "bad",
                "SAPPHIRE_ERA5_WEATHER_SCOPE": "nepal21",
            },
        ],
    )
    def test_bad_configuration_fails_before_registration(
        self, env: dict[str, str]
    ) -> None:
        with pytest.raises(ValueError):
            _build_specs(env)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("scope", ["nepal21", "other"])
    async def test_registration_preserves_parameters_or_rejects_scope_change(
        self, scope: str
    ) -> None:
        from types import SimpleNamespace

        spec = _build_specs(
            {
                "SCHEDULE_REFRESH_OPERATIONAL_ERA5": "35 0 * * *",
                "SAPPHIRE_ERA5_WEATHER_SCOPE": "nepal21",
            }
        )[0]
        parameters = {
            "weather_scope": scope,
            "window_days": 20,
            "lag_days": 9,
            "parameters": ["temperature"],
        }
        client = AsyncMock()
        client.read_deployment_by_name.return_value = SimpleNamespace(
            parameters=parameters, job_variables={}
        )
        sourced = MagicMock(adeploy=AsyncMock(return_value="id"))
        flow = MagicMock(afrom_source=AsyncMock(return_value=sourced))
        flow.name = "refresh-operational-era5-history"
        with (
            patch("prefect.client.orchestration.get_client") as get_client,
            patch(
                "importlib.import_module",
                return_value=SimpleNamespace(
                    refresh_operational_era5_history_flow=flow
                ),
            ),
        ):
            get_client.return_value.__aenter__ = AsyncMock(return_value=client)
            if scope != "nepal21":
                with pytest.raises(ValueError, match="scope differs"):
                    await _register_one(spec)
                sourced.adeploy.assert_not_called()
            else:
                await _register_one(spec)
                assert sourced.adeploy.call_args.kwargs["parameters"] == parameters
                from inspect import signature

                from prefect.flows import Flow

                kwargs = sourced.adeploy.call_args.kwargs
                signature(Flow.adeploy).bind(sourced, **kwargs)
                assert kwargs["schedule"].timezone == "UTC"
                assert kwargs["schedule"].cron == "35 0 * * *"


# Plan 805 A5a. Measured read-only on the staging mini (Prefect `flow_run`,
# 2026-12-16): 89 cron runs of `forecast-cycle` since 2026-11-24 finished at
# most 85 min 08 s after their scheduled start (p99 82 min; since 2026-11-30
# at most 44 min). Rounded up. Runs before 2026-11-24 took up to 2 h 37 min.
DAILY_RUN_MAX_DURATION = timedelta(minutes=86)
# The activation value A5c sets (the default stays empty, so nothing runs).
SHADOW_ACTIVATION_CRON = "30 1,7,13,19 * * *"
# The daily cron the READY schedule plan (2026-12-12) may move to.
SCHEDULE_PLAN_DAILY_CRON = "30 3,9,15,21 * * *"


def _fires(cron: str, day: datetime) -> list[datetime]:
    from cronsim import CronSim

    end = day + timedelta(days=1)
    start = day - timedelta(microseconds=1)
    return list(takewhile(lambda t: t < end, CronSim(cron, start)))


class TestShadowForecastDeployment:
    def test_default_is_registered_but_unscheduled(self) -> None:
        by_name = {s.deployment_name: s for s in _build_specs({})}
        shadow = by_name["forecast-cycle-shadow"]
        daily = by_name["forecast-cycle"]
        assert shadow.cron is None
        assert daily.cron == "0 */6 * * *"
        assert (shadow.flow_module, shadow.flow_attr) == (
            daily.flow_module,
            daily.flow_attr,
        )
        assert shadow.work_pool_name == WORK_POOL
        assert shadow.concurrency_limit == 1
        assert shadow.parameters == (("model_ids", ("cmal_global_subdaily_pt",)),)

    @pytest.mark.parametrize("raw", ["", "   "])
    def test_blank_cron_stays_unscheduled(self, raw: str) -> None:
        by_name = {
            s.deployment_name: s
            for s in _build_specs({"SCHEDULE_FORECAST_CYCLE_SHADOW": raw})
        }
        assert by_name["forecast-cycle-shadow"].cron is None

    @pytest.mark.parametrize("raw", ["not a cron", "61 * * * *"])
    def test_invalid_cron_fails_before_registration(self, raw: str) -> None:
        with pytest.raises(ValueError, match="SCHEDULE_FORECAST_CYCLE_SHADOW"):
            _build_specs({"SCHEDULE_FORECAST_CYCLE_SHADOW": raw})

    @pytest.mark.asyncio
    async def test_invalid_cron_registers_nothing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("SAPPHIRE_SKIP_DEPLOYMENTS", raising=False)
        monkeypatch.delenv("SAPPHIRE_ONLY_DEPLOYMENTS", raising=False)
        monkeypatch.setenv("SCHEDULE_FORECAST_CYCLE_SHADOW", "61 * * * *")
        with (
            patch("prefect.client.orchestration.get_client") as get_client,
            patch(
                "sapphire_flow.cli.register_deployments._register_one", AsyncMock()
            ) as register,
            pytest.raises(ValueError, match="SCHEDULE_FORECAST_CYCLE_SHADOW"),
        ):
            await register_all()
        get_client.assert_not_called()
        register.assert_not_called()

    def test_valid_cron_is_accepted(self) -> None:
        by_name = {
            s.deployment_name: s
            for s in _build_specs(
                {"SCHEDULE_FORECAST_CYCLE_SHADOW": f" {SHADOW_ACTIVATION_CRON} "}
            )
        }
        assert by_name["forecast-cycle-shadow"].cron == SHADOW_ACTIVATION_CRON

    def test_overlay_unused_is_logged_only_when_both_forecast_deployments_skip(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from unittest.mock import Mock

        from sapphire_flow.cli import register_deployments as registrar

        monkeypatch.setenv(
            "SAPPHIRE_FORECAST_CONFIG_OVERLAY",
            "/app/base.toml,/app/config/overlays/nhs-provider.toml",
        )
        monkeypatch.delenv("SAPPHIRE_ONLY_DEPLOYMENTS", raising=False)
        log = Mock()
        monkeypatch.setattr(registrar, "log", log)
        monkeypatch.setenv("SAPPHIRE_SKIP_DEPLOYMENTS", "forecast-cycle")
        registrar._build_specs()
        log.info.assert_not_called()
        monkeypatch.setenv(
            "SAPPHIRE_SKIP_DEPLOYMENTS", "forecast-cycle,forecast-cycle-shadow"
        )
        registrar._build_specs()
        log.info.assert_called_once_with(
            "deployment.forecast_config_unused", reason="deployment_skipped"
        )

    def test_both_cron_strings_are_independent(self) -> None:
        by_name = {
            s.deployment_name: s
            for s in _build_specs(
                {
                    "SCHEDULE_FORECAST_CYCLE": SCHEDULE_PLAN_DAILY_CRON,
                    "SCHEDULE_FORECAST_CYCLE_SHADOW": SHADOW_ACTIVATION_CRON,
                }
            )
        }
        assert by_name["forecast-cycle"].cron == SCHEDULE_PLAN_DAILY_CRON
        assert by_name["forecast-cycle-shadow"].cron == SHADOW_ACTIVATION_CRON

    def test_daily_spec_is_unchanged_by_the_shadow_cron(self) -> None:
        def daily(env: dict[str, str]) -> DeploymentSpec:
            return next(
                s for s in _build_specs(env) if s.deployment_name == "forecast-cycle"
            )

        assert daily({"SCHEDULE_FORECAST_CYCLE_SHADOW": SHADOW_ACTIVATION_CRON}) == (
            daily({})
        )
        assert daily({}) == DeploymentSpec(
            flow_module="sapphire_flow.flows.run_forecast_cycle",
            flow_attr="run_forecast_cycle_flow",
            deployment_name="forecast-cycle",
            cron="0 */6 * * *",
            concurrency_limit=1,
        )

    @pytest.mark.parametrize("daily_override", [None, SCHEDULE_PLAN_DAILY_CRON])
    def test_activation_cron_starts_after_the_daily_run_has_finished(
        self, daily_override: str | None
    ) -> None:
        """The scratch sweep deletes other cycles' NWP directories, so a shadow
        run must not start while the preceding daily run can still be running."""
        env = {"SCHEDULE_FORECAST_CYCLE_SHADOW": SHADOW_ACTIVATION_CRON}
        if daily_override is not None:
            env["SCHEDULE_FORECAST_CYCLE"] = daily_override
        by_name = {s.deployment_name: s for s in _build_specs(env)}
        daily_cron = by_name["forecast-cycle"].cron
        shadow_cron = by_name["forecast-cycle-shadow"].cron
        assert daily_cron is not None
        assert shadow_cron is not None
        day = datetime(2026, 12, 16, tzinfo=UTC)
        daily_starts = _fires(daily_cron, day - timedelta(days=1)) + _fires(
            daily_cron, day
        )
        shadow_starts = _fires(shadow_cron, day)
        assert len(shadow_starts) == 4
        for start in shadow_starts:
            preceding = max(t for t in daily_starts if t <= start)
            assert start - preceding >= DAILY_RUN_MAX_DURATION, (start, preceding)

    def test_nepal_compose_skips_the_shadow_deployment(self) -> None:
        import yaml

        overlay = yaml.safe_load(
            (
                Path(__file__).resolve().parents[3] / "docker-compose.nepal-cloud.yml"
            ).read_text()
        )
        skip = overlay["services"]["init"]["environment"]["SAPPHIRE_SKIP_DEPLOYMENTS"]
        names = {
            s.deployment_name for s in _build_specs({"SAPPHIRE_SKIP_DEPLOYMENTS": skip})
        }
        assert "forecast-cycle-shadow" not in names
        assert "forecast-cycle" in names

    def test_compose_forwards_an_empty_default(self) -> None:
        import yaml

        compose = yaml.safe_load(
            (Path(__file__).resolve().parents[3] / "docker-compose.yml").read_text()
        )
        env = compose["services"]["init"]["environment"]
        assert env["SCHEDULE_FORECAST_CYCLE_SHADOW"] == (
            "${SCHEDULE_FORECAST_CYCLE_SHADOW:-}"
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("existing", [False, True])
    async def test_registration_pins_model_ids_and_keeps_operator_values(
        self, existing: bool
    ) -> None:
        from types import SimpleNamespace

        from prefect.exceptions import ObjectNotFound

        overlay_value = "/app/base.toml,/app/config/overlays/nhs-provider.toml"
        spec = next(
            s
            for s in _build_specs(
                {
                    "SAPPHIRE_FORECAST_CONFIG_OVERLAY": overlay_value,
                    "SCHEDULE_FORECAST_CYCLE_SHADOW": SHADOW_ACTIVATION_CRON,
                }
            )
            if s.deployment_name == "forecast-cycle-shadow"
        )
        client = AsyncMock()
        if existing:
            client.read_deployment_by_name.return_value = SimpleNamespace(
                parameters={"model_ids": ["edited"], "station_ids": ["2009"]},
                job_variables={"env": {"OTHER": "kept"}},
            )
        else:
            client.read_deployment_by_name.side_effect = ObjectNotFound(
                http_exc=RuntimeError("absent")
            )
        sourced = MagicMock(adeploy=AsyncMock(return_value="id"))
        flow = MagicMock(afrom_source=AsyncMock(return_value=sourced))
        flow.name = "forecast-cycle"
        with (
            patch("prefect.client.orchestration.get_client") as get_client,
            patch(
                "importlib.import_module",
                return_value=SimpleNamespace(run_forecast_cycle_flow=flow),
            ),
        ):
            get_client.return_value.__aenter__ = AsyncMock(return_value=client)
            get_client.return_value.__aexit__ = AsyncMock(return_value=False)
            await _register_one(spec)

        client.read_deployment_by_name.assert_awaited_once_with(
            "forecast-cycle/forecast-cycle-shadow"
        )
        kwargs = sourced.adeploy.call_args.kwargs
        expected: dict[str, object] = {"model_ids": ["cmal_global_subdaily_pt"]}
        if existing:
            expected["station_ids"] = ["2009"]
            assert kwargs["job_variables"]["env"]["OTHER"] == "kept"
        assert kwargs["parameters"] == expected
        assert kwargs["cron"] == SHADOW_ACTIVATION_CRON
        assert kwargs["concurrency_limit"] == 1
        assert kwargs["work_pool_name"] == WORK_POOL
        assert (
            kwargs["job_variables"]["env"]["SAPPHIRE_FORECAST_CONFIG_OVERLAY"]
            == overlay_value
        )

    @pytest.mark.asyncio
    async def test_default_registration_has_no_schedule(self) -> None:
        from types import SimpleNamespace

        from prefect.exceptions import ObjectNotFound

        spec = next(
            s for s in _build_specs({}) if s.deployment_name == "forecast-cycle-shadow"
        )
        client = AsyncMock()
        client.read_deployment_by_name.side_effect = ObjectNotFound(
            http_exc=RuntimeError("absent")
        )
        sourced = MagicMock(adeploy=AsyncMock(return_value="id"))
        flow = MagicMock(afrom_source=AsyncMock(return_value=sourced))
        flow.name = "forecast-cycle"
        with (
            patch("prefect.client.orchestration.get_client") as get_client,
            patch(
                "importlib.import_module",
                return_value=SimpleNamespace(run_forecast_cycle_flow=flow),
            ),
        ):
            get_client.return_value.__aenter__ = AsyncMock(return_value=client)
            get_client.return_value.__aexit__ = AsyncMock(return_value=False)
            await _register_one(spec)

        kwargs = sourced.adeploy.call_args.kwargs
        assert "cron" not in kwargs
        assert "schedule" not in kwargs


class TestMainHelp:
    def test_help_exits_without_registering(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with (
            patch(
                "sapphire_flow.cli.register_deployments.register_all",
                new=AsyncMock(),
            ) as register,
            pytest.raises(SystemExit) as exit_info,
        ):
            main(["--help"])
        assert exit_info.value.code == 0
        assert "register_deployments" in capsys.readouterr().out
        register.assert_not_called()


class TestFillBafuHourlyGapsDeployment:
    def by_name(self, env: dict[str, str]) -> dict[str, DeploymentSpec]:
        return {s.deployment_name: s for s in _build_specs(env)}

    def test_default_is_registered_but_unscheduled(self) -> None:
        spec = self.by_name({})["fill-bafu-hourly-gaps"]
        assert spec.cron is None
        assert spec.flow_module == "sapphire_flow.flows.fill_bafu_hourly_gaps"
        assert spec.concurrency_limit == 1
        assert spec.work_pool_name == INGEST_POOL

    @pytest.mark.parametrize("raw", ["", "   "])
    def test_blank_cron_stays_unscheduled(self, raw: str) -> None:
        env = {"SCHEDULE_FILL_BAFU_HOURLY_GAPS": raw}
        assert self.by_name(env)["fill-bafu-hourly-gaps"].cron is None

    def test_valid_cron_is_accepted(self) -> None:
        env = {"SCHEDULE_FILL_BAFU_HOURLY_GAPS": " 15 1,7,13,19 * * * "}
        assert self.by_name(env)["fill-bafu-hourly-gaps"].cron == "15 1,7,13,19 * * *"

    @pytest.mark.parametrize("raw", ["not a cron", "61 * * * *"])
    def test_invalid_cron_fails_naming_the_variable(self, raw: str) -> None:
        with pytest.raises(ValueError, match="SCHEDULE_FILL_BAFU_HOURLY_GAPS"):
            _build_specs({"SCHEDULE_FILL_BAFU_HOURLY_GAPS": raw})

    @pytest.mark.asyncio
    async def test_invalid_cron_registers_nothing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("SAPPHIRE_SKIP_DEPLOYMENTS", raising=False)
        monkeypatch.delenv("SAPPHIRE_ONLY_DEPLOYMENTS", raising=False)
        monkeypatch.setenv("SCHEDULE_FILL_BAFU_HOURLY_GAPS", "61 * * * *")
        with (
            patch("prefect.client.orchestration.get_client") as get_client,
            patch(
                "sapphire_flow.cli.register_deployments._register_one", AsyncMock()
            ) as register,
            pytest.raises(ValueError, match="SCHEDULE_FILL_BAFU_HOURLY_GAPS"),
        ):
            await register_all()
        get_client.assert_not_called()
        register.assert_not_called()

    def test_the_shadow_cron_is_independent(self) -> None:
        env = {"SCHEDULE_FORECAST_CYCLE_SHADOW": SHADOW_ACTIVATION_CRON}
        specs = self.by_name(env)
        assert specs["forecast-cycle-shadow"].cron == SHADOW_ACTIVATION_CRON
        assert specs["fill-bafu-hourly-gaps"].cron is None

    def test_nepal_overlay_skips_it(self) -> None:
        import yaml

        overlay = yaml.safe_load(
            (
                Path(__file__).resolve().parents[3] / "docker-compose.nepal-cloud.yml"
            ).read_text()
        )
        skip = overlay["services"]["init"]["environment"]["SAPPHIRE_SKIP_DEPLOYMENTS"]
        names = {
            s.deployment_name for s in _build_specs({"SAPPHIRE_SKIP_DEPLOYMENTS": skip})
        }
        assert "fill-bafu-hourly-gaps" not in names

    def test_compose_forwards_an_empty_default(self) -> None:
        import yaml

        compose = yaml.safe_load(
            (Path(__file__).resolve().parents[3] / "docker-compose.yml").read_text()
        )
        env = compose["services"]["init"]["environment"]
        assert env["SCHEDULE_FILL_BAFU_HOURLY_GAPS"] == (
            "${SCHEDULE_FILL_BAFU_HOURLY_GAPS:-}"
        )
