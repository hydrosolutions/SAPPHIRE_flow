from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from uuid import UUID

import pydantic
import pytest

from sapphire_flow.config.deployment import (
    DeploymentConfig,
    _resolve_env_vars,
    load_config,
    parse_deployment_config,
)
from sapphire_flow.exceptions import ConfigurationError
from sapphire_flow.types.domain import DangerLevelDefinition, SeasonDefinition
from sapphire_flow.types.enums import ModelCombinationStrategy, ThresholdDirection
from sapphire_flow.types.ids import (
    CLIMATOLOGY_FALLBACK_MODEL_ID,
    NWP_RAINFALL_RUNOFF_MODEL_ID,
    StationId,
)
from sapphire_flow.types.time_grid import TimeGrid
from tests.conftest import make_deployment_config


def test_later_aquacast_section_replaces_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = tmp_path / "base.toml"
    base.write_text(
        "max_retention_days = 600\n"
        "[aquacast_models.cmal_small]\n"
        "config_path = '/private/cmal-small.yaml'\n"
        f"config_sha256 = '{'a' * 64}'\n"
    )
    overlay = tmp_path / "overlay.toml"
    overlay.write_text("[aquacast_models]\n")
    baseline = load_config(base)
    assert baseline.aquacast_models
    assert "/private/cmal-small.yaml" not in baseline.model_dump_json()

    monkeypatch.setenv("SAPPHIRE_CONFIG_OVERLAY", str(overlay))

    assert load_config(base).aquacast_models == {}


def test_invalid_aquacast_selection_hides_private_path() -> None:
    private = "relative/private/config.yaml"
    with pytest.raises(ConfigurationError, match="Invalid AquaCast selection") as error:
        parse_deployment_config(
            {
                "max_retention_days": 600,
                "aquacast_models": {
                    "cmal_small": {"config_path": private, "config_sha256": "a" * 64},
                },
            }
        )
    assert private not in str(error.value)


class TestDeclaredTimeGrid:
    def test_declared_origins_round_trip_through_evidence_json(self) -> None:
        station = "00000000-0000-0000-0000-000000000447"
        config = make_deployment_config(
            daily_grid_origin="00:00", daily_grid_origin_overrides={station: "00:00"}
        )
        snapshot = config.model_dump(mode="json")
        assert snapshot["daily_grid_origin"] == "00:00"
        assert snapshot["daily_grid_origin_overrides"] == {station: "00:00"}
        assert DeploymentConfig.model_validate(snapshot) == config
        assert DeploymentConfig.model_validate_json(config.model_dump_json()) == config

    def test_legacy_config_loads_but_cannot_resolve_an_undeclared_grid(self) -> None:
        config = make_deployment_config()
        assert config.daily_grid_origin is None
        with pytest.raises(ValueError, match="explicit daily_grid_origin"):
            config.time_grid(time_step=timedelta(days=1))

    @pytest.mark.parametrize("value", ["0:00", "24:00", "18:60", "00:00:00", " UTC", 0])
    def test_rejects_invalid_origin(self, value: object) -> None:
        with pytest.raises(pydantic.ValidationError, match="UTC HH:MM"):
            make_deployment_config(daily_grid_origin=value)

    @pytest.mark.parametrize("value", ["18:00", "18:15", "06:00", "00:01"])
    def test_nonzero_activation_remains_blocked(self, value: str) -> None:
        with pytest.raises(pydantic.ValidationError, match="cannot be activated"):
            make_deployment_config(daily_grid_origin=value)

    def test_parses_uuid_override_and_resolves_declared_grids(self) -> None:
        station = StationId(UUID("00000000-0000-0000-0000-000000000447"))
        config = make_deployment_config(
            daily_grid_origin="00:00",
            daily_grid_origin_overrides={str(station): "00:00"},
        )
        assert config.daily_grid_origin_overrides == {station: timedelta(0)}
        for step in (timedelta(days=1), timedelta(hours=3)):
            assert config.time_grid(time_step=step, station_id=station) == TimeGrid(
                step=step, phase=timedelta(0)
            )

    @pytest.mark.parametrize(
        ("origin", "overrides", "message"),
        [
            (
                None,
                {"00000000-0000-0000-0000-000000000447": "00:00"},
                "explicit daily_grid_origin",
            ),
            ("00:00", {"447": "00:00"}, "valid UUID"),
            (
                "00:00",
                {"00000000-0000-0000-0000-000000000447": "18:00"},
                "cannot be activated",
            ),
        ],
    )
    def test_rejects_invalid_override(
        self, origin: str | None, overrides: dict[str, str], message: str
    ) -> None:
        with pytest.raises(pydantic.ValidationError, match=message):
            make_deployment_config(
                daily_grid_origin=origin, daily_grid_origin_overrides=overrides
            )

    def test_resolver_rejects_unsupported_step(self) -> None:
        config = make_deployment_config(daily_grid_origin="00:00")
        with pytest.raises(ValueError, match="divide 24 hours"):
            config.time_grid(time_step=timedelta(hours=7))

    @pytest.mark.parametrize(
        "overlays",
        [
            [],
            ["mac-mini.toml"],
            ["staging-5-stations.toml"],
            ["nepal-cloud.toml", "nepal-daily-weather.toml"],
        ],
    )
    def test_shipped_deployments_explicitly_retain_utc(
        self, overlays: list[str]
    ) -> None:
        from sapphire_flow.config._overlay import load_merged_toml

        root = Path(__file__).resolve().parents[3]
        raw = load_merged_toml(
            root / "config.toml", [root / "config/overlays" / p for p in overlays]
        )
        config = parse_deployment_config(raw)
        assert config.time_grid(time_step=timedelta(days=1)) == TimeGrid(
            step=timedelta(days=1), phase=timedelta(0)
        )


class TestModelCombinationStrategyConfig:
    def test_min_ensemble_size_validation(self) -> None:
        with pytest.raises(ConfigurationError, match="min_operational_ensemble_size"):
            make_deployment_config(min_operational_ensemble_size=0)

    def test_min_quantile_levels_validation(self) -> None:
        with pytest.raises(ConfigurationError, match="min_operational_quantile_levels"):
            make_deployment_config(min_operational_quantile_levels=6)

    def test_alert_model_strategy_from_string(self) -> None:
        config = make_deployment_config(alert_model_strategy="primary")
        assert config.alert_model_strategy == ModelCombinationStrategy.PRIMARY

    def test_forecast_combination_strategy_default(self) -> None:
        config = make_deployment_config()
        assert config.forecast_combination_strategy == ModelCombinationStrategy.PRIMARY

    def test_enable_alert_flags_exist(self) -> None:
        config = make_deployment_config()
        assert config.enable_forecast_alerts is False
        assert config.enable_observation_alerts is False
        assert config.enable_pipeline_alerts is False


class TestShadowModelIds:
    def test_defaults_to_empty(self) -> None:
        assert make_deployment_config().shadow_model_ids == frozenset()

    def test_parses_a_toml_list(self) -> None:
        config = parse_deployment_config(
            {"max_retention_days": 600, "shadow_model_ids": ["m_a", "m_b"]}
        )
        assert config.shadow_model_ids == frozenset({"m_a", "m_b"})

    @pytest.mark.parametrize("bad", ["", " m_a", "m a"])
    def test_rejects_blank_or_spaced_ids(self, bad: str) -> None:
        with pytest.raises(ConfigurationError, match="shadow_model_ids"):
            make_deployment_config(shadow_model_ids=[bad])

    def test_rejects_overlap_with_the_daily_evaluation_model(self) -> None:
        from tests.unit.flows.test_run_forecast_cycle_shadow import (
            _daily_evaluation_config,
        )

        with pytest.raises(ConfigurationError, match="shadow_model_ids.*cmal_small"):
            make_deployment_config(
                shadow_model_ids=["cmal_small"],
                daily_evaluation=_daily_evaluation_config(),
            )


class TestEnableSkillGenerationsDefault:
    """Plan 235 independent-review fixer round (blocker): the two-release
    rollout requires generation-tagged writes to stay OFF for Release A.
    `DeploymentConfig`'s own field default is the backstop for every caller
    that omits the key — a bare `DeploymentConfig(...)`, a bare
    `deployment_config=None`, AND the actual shipped `config.toml`, which
    (correctly) never mentions this key at all. If any of these three ever
    default to `True` again, Release A would silently start emitting
    generation-tagged writes before every rollback image understands them.
    """

    def test_bare_config_defaults_to_disabled(self) -> None:
        config = make_deployment_config()
        assert config.enable_skill_generations is False

    def test_minimal_toml_without_the_key_loads_disabled(self, tmp_path: Path) -> None:
        cfg_file = tmp_path / "deployment.toml"
        cfg_file.write_text(_MINIMAL_TOML)
        config = load_config(cfg_file)
        assert config.enable_skill_generations is False

    def test_shipped_config_toml_does_not_opt_into_release_b(self) -> None:
        """The repo's actual deployed `config.toml` must not itself flip
        this on — Release B is a separately reviewed change, not something
        that ships by omission alongside this plan's schema/reader work.
        """
        repo_root = Path(__file__).resolve().parents[3]
        shipped_config = repo_root / "config.toml"
        assert shipped_config.is_file(), (
            f"expected the shipped deployment config at {shipped_config}"
        )
        config = load_config(shipped_config)
        assert config.enable_skill_generations is False


_MINIMAL_TOML = """\
max_retention_days = 3650
"""

_PATHS_TOML = """\
max_retention_days = 3650

[paths]
data_dir = "/some/path"
"""


class TestAvailableNwpParameters:
    """M2: onboarding compatibility for NWP-forced models needs precipitation and
    temperature exposed via available_nwp_parameters."""

    def test_default_includes_precipitation_and_temperature(self) -> None:
        config = make_deployment_config()
        assert "precipitation" in config.available_nwp_parameters
        assert "temperature" in config.available_nwp_parameters

    def test_override_exposes_listed_parameters(self) -> None:
        config = make_deployment_config(
            available_nwp_parameters=frozenset({"precipitation", "temperature"})
        )
        assert config.available_nwp_parameters == frozenset(
            {"precipitation", "temperature"}
        )


class TestAvailablePastNwpParameters:
    """Plan 115b1 §1E: past-dynamic availability is the future set PLUS any
    past-only reanalysis parameters (e.g. SrelD has no forecast product)."""

    def test_default_includes_sunshine_but_future_set_does_not(self) -> None:
        config = make_deployment_config()
        assert "relative_sunshine_duration" in config.available_past_nwp_parameters
        assert "relative_sunshine_duration" not in config.available_nwp_parameters

    def test_past_set_is_superset_of_future_set(self) -> None:
        config = make_deployment_config()
        assert config.available_nwp_parameters <= config.available_past_nwp_parameters

    def test_past_only_override_is_isolated_from_future_set(self) -> None:
        config = make_deployment_config(
            available_nwp_parameters=frozenset({"precipitation"}),
            available_past_only_nwp_parameters=frozenset({"custom_past_param"}),
        )
        assert config.available_past_nwp_parameters == frozenset(
            {"precipitation", "custom_past_param"}
        )
        assert config.available_nwp_parameters == frozenset({"precipitation"})


class TestNwpGridRetention:
    """Plan 095: retention floor >= ceil(nwp_max_fallback_age_hours / 24) + 1."""

    def test_default_passes_with_default_fallback(self) -> None:
        # Default nwp_grid_retention_days=3 with default fallback=12.0 -> floor 2.
        config = make_deployment_config()
        assert config.nwp_grid_retention_days == 3

    def test_below_floor_rejected(self) -> None:
        # nwp_max_fallback_age_hours=24.0 -> floor ceil(24/24)+1 = 2; reject 2? No:
        # 2*24=48 >= 24+24=48, so 2 is exactly the floor (accepted); 1 is rejected.
        with pytest.raises(pydantic.ValidationError, match="nwp_grid_retention_days"):
            make_deployment_config(
                nwp_grid_retention_days=1, nwp_max_fallback_age_hours=24.0
            )

    def test_floor_boundary_accepted(self) -> None:
        config = make_deployment_config(
            nwp_grid_retention_days=2, nwp_max_fallback_age_hours=24.0
        )
        assert config.nwp_grid_retention_days == 2

    def test_two_rejected_when_fallback_forces_three(self) -> None:
        # A fallback of 25h -> ceil(25/24)+1 = 3, so retention=2 must be rejected.
        with pytest.raises(pydantic.ValidationError, match="nwp_grid_retention_days"):
            make_deployment_config(
                nwp_grid_retention_days=2, nwp_max_fallback_age_hours=25.0
            )


class TestModelPriorities:
    """Plan 089: config-driven model priority map (lower = preferred)."""

    def test_listed_model_resolves_configured_priority(self) -> None:
        config = make_deployment_config(
            model_priorities={"nwp_rainfall_runoff": 20, "climatology_fallback": 100}
        )
        assert config.priority_for_model("nwp_rainfall_runoff") == 20
        assert config.priority_for_model("climatology_fallback") == 100

    def test_unlisted_model_returns_default_priority(self) -> None:
        from sapphire_flow.config.deployment import DEFAULT_PRIORITY

        config = make_deployment_config(model_priorities={"nwp_rainfall_runoff": 20})
        assert config.priority_for_model("some_new_model") == DEFAULT_PRIORITY

    def test_default_priority_sits_between_skill_and_fallback(self) -> None:
        from sapphire_flow.config.deployment import DEFAULT_PRIORITY

        assert 30 < DEFAULT_PRIORITY < 90

    def test_empty_map_default(self) -> None:
        config = make_deployment_config()
        assert config.model_priorities == {}

    def test_explicit_below_tier_fallback_priority_rejected(self) -> None:
        with pytest.raises(ConfigurationError, match="climatology_fallback"):
            make_deployment_config(
                model_priorities={str(CLIMATOLOGY_FALLBACK_MODEL_ID): 5}
            )

    def test_omitted_fallback_priorities_load(self) -> None:
        config = make_deployment_config(
            model_priorities={str(NWP_RAINFALL_RUNOFF_MODEL_ID): 20}
        )
        assert config.priority_for_model(str(CLIMATOLOGY_FALLBACK_MODEL_ID)) == 50
        assert (
            config.assignment_priority_for_model(CLIMATOLOGY_FALLBACK_MODEL_ID) == 100
        )

    def test_configured_fallback_assignment_priority_used_when_present(self) -> None:
        config = make_deployment_config(
            model_priorities={str(CLIMATOLOGY_FALLBACK_MODEL_ID): 110}
        )
        assert (
            config.assignment_priority_for_model(CLIMATOLOGY_FALLBACK_MODEL_ID) == 110
        )

    def test_skill_assignment_priority_uses_config_default_chain(self) -> None:
        config = make_deployment_config(
            model_priorities={str(NWP_RAINFALL_RUNOFF_MODEL_ID): 20}
        )
        assert config.assignment_priority_for_model(NWP_RAINFALL_RUNOFF_MODEL_ID) == 20
        assert config.assignment_priority_for_model("some_new_model") == 50


class TestLoadConfig:
    def test_model_priorities_table_parsed_without_swallowing_scalars(
        self, tmp_path: Path
    ) -> None:
        toml = (
            _MINIMAL_TOML
            + '\ncalendar = "gregorian"\n'
            + "\n[model_priorities]\n"
            + "nwp_rainfall_runoff = 20\n"
            + "climatology_fallback = 100\n"
        )
        cfg_file = tmp_path / "deployment.toml"
        cfg_file.write_text(toml)
        config = load_config(cfg_file)
        assert config.model_priorities == {
            "nwp_rainfall_runoff": 20,
            "climatology_fallback": 100,
        }
        # A [model_priorities] table must not swallow preceding top-level scalars.
        assert config.calendar == "gregorian"

    def test_nwp_cycle_min_age_minutes_defaults_and_parses(
        self, tmp_path: Path
    ) -> None:
        # Default when omitted.
        cfg_file = tmp_path / "deployment.toml"
        cfg_file.write_text(_MINIMAL_TOML)
        assert load_config(cfg_file).nwp_cycle_min_age_minutes == 105

        # Plan 090: the delivery-delay scalar must parse AND (TOML-safety) not be
        # swallowed by the following [model_priorities] table header.
        toml = (
            _MINIMAL_TOML
            + "nwp_cycle_min_age_minutes = 120\n"
            + "\n[model_priorities]\n"
            + "climatology_fallback = 100\n"
        )
        override = tmp_path / "override.toml"
        override.write_text(toml)
        config = load_config(override)
        assert config.nwp_cycle_min_age_minutes == 120

    def test_nwp_grid_retention_days_defaults_and_parses(self, tmp_path: Path) -> None:
        # Default when omitted.
        cfg_file = tmp_path / "deployment.toml"
        cfg_file.write_text(_MINIMAL_TOML)
        assert load_config(cfg_file).nwp_grid_retention_days == 3

        # Plan 095: the scalar must parse AND (TOML-safety) not be swallowed by a
        # following [model_priorities] table header.
        toml = (
            _MINIMAL_TOML
            + "nwp_grid_retention_days = 5\n"
            + "\n[model_priorities]\n"
            + "climatology_fallback = 100\n"
        )
        override = tmp_path / "override.toml"
        override.write_text(toml)
        config = load_config(override)
        assert config.nwp_grid_retention_days == 5
        assert config.model_priorities == {"climatology_fallback": 100}

    def test_minimal_toml_populates_fields(self, tmp_path: Path) -> None:
        cfg_file = tmp_path / "deployment.toml"
        cfg_file.write_text(_MINIMAL_TOML)
        config = load_config(cfg_file)
        assert config.max_retention_days == 3650
        assert config.forecast_hot_days == 548

    def test_paths_section_parsed_into_paths_data_dir(self, tmp_path: Path) -> None:
        cfg_file = tmp_path / "deployment.toml"
        cfg_file.write_text(_PATHS_TOML)
        config = load_config(cfg_file)
        assert config.paths_data_dir == "/some/path"

    def test_adapter_sections_stripped(self, tmp_path: Path) -> None:
        toml = _MINIMAL_TOML + "\n[adapters]\nfoo = 1\n[models]\nbar = 2\n"
        cfg_file = tmp_path / "deployment.toml"
        cfg_file.write_text(toml)
        config = load_config(cfg_file)
        assert not hasattr(config, "adapters")
        assert not hasattr(config, "models")

    def test_bafu_forecast_archive_path_defaults_to_none(self, tmp_path: Path) -> None:
        cfg_file = tmp_path / "deployment.toml"
        cfg_file.write_text(_MINIMAL_TOML)
        config = load_config(cfg_file)
        assert config.bafu_forecast_archive_path is None

    def test_bafu_forecast_archive_path_parsed_from_adapters_section(
        self, tmp_path: Path
    ) -> None:
        toml = (
            _MINIMAL_TOML
            + '\n[adapters.bafu_forecast]\narchive_base_path = "/data/bafu_forecast"\n'
        )
        cfg_file = tmp_path / "deployment.toml"
        cfg_file.write_text(toml)
        config = load_config(cfg_file)
        assert config.bafu_forecast_archive_path == Path("/data/bafu_forecast")

    def test_bafu_observation_archive_path_defaults_to_none(
        self, tmp_path: Path
    ) -> None:
        cfg_file = tmp_path / "deployment.toml"
        cfg_file.write_text(_MINIMAL_TOML)
        config = load_config(cfg_file)
        assert config.bafu_observation_archive_path is None

    def test_bafu_observation_archive_path_parsed_from_adapters_section(
        self, tmp_path: Path
    ) -> None:
        toml = (
            _MINIMAL_TOML + "\n[adapters.bafu_observation]\n"
            'archive_base_path = "/data/bafu_observations"\n'
        )
        cfg_file = tmp_path / "deployment.toml"
        cfg_file.write_text(toml)
        config = load_config(cfg_file)
        assert config.bafu_observation_archive_path == Path("/data/bafu_observations")

    def test_bafu_observation_archive_path_blank_string_normalizes_to_none(
        self, tmp_path: Path
    ) -> None:
        toml = (
            _MINIMAL_TOML + '\n[adapters.bafu_observation]\narchive_base_path = "  "\n'
        )
        cfg_file = tmp_path / "deployment.toml"
        cfg_file.write_text(toml)
        config = load_config(cfg_file)
        assert config.bafu_observation_archive_path is None

    def test_uses_sapphire_config_env_var(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cfg_file = tmp_path / "deployment.toml"
        cfg_file.write_text(_MINIMAL_TOML)
        monkeypatch.setenv("SAPPHIRE_CONFIG", str(cfg_file))
        config = load_config()
        assert config.max_retention_days == 3650

    def test_raises_when_no_path_and_no_env_var(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("SAPPHIRE_CONFIG", raising=False)
        with pytest.raises(ValueError, match="SAPPHIRE_CONFIG is not set"):
            load_config()

    def test_overlay_patches_scalar(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cfg_file = tmp_path / "deployment.toml"
        cfg_file.write_text(_MINIMAL_TOML)
        overlay_file = tmp_path / "overlay.toml"
        overlay_file.write_text("max_retention_days = 5000\n")
        monkeypatch.setenv("SAPPHIRE_CONFIG_OVERLAY", str(overlay_file))

        config = load_config(cfg_file)

        assert config.max_retention_days == 5000


class TestResolveEnvVars:
    def test_substitutes_set_env_var(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("SAPPHIRE_MY_VAR", "hello")
        assert (
            _resolve_env_vars("prefix_${SAPPHIRE_MY_VAR}_suffix")
            == "prefix_hello_suffix"
        )

    def test_multiple_substitutions(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("SAPPHIRE_A", "foo")
        monkeypatch.setenv("SAPPHIRE_B", "bar")
        assert _resolve_env_vars("${SAPPHIRE_A}/${SAPPHIRE_B}") == "foo/bar"

    def test_no_placeholders_unchanged(self) -> None:
        assert _resolve_env_vars("no placeholders here") == "no placeholders here"

    def test_unset_env_var_raises_value_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("SAPPHIRE_MISSING_VAR", raising=False)
        with pytest.raises(ValueError, match=r"\$\{SAPPHIRE_MISSING_VAR\} is not set"):
            _resolve_env_vars("${SAPPHIRE_MISSING_VAR}")

    def test_non_sapphire_prefix_raises_value_error(self) -> None:
        with pytest.raises(ValueError, match="not in the allowlist"):
            _resolve_env_vars("${DATABASE_URL}")


class TestGetDangerLevelDefinitions:
    def test_returns_list_of_danger_level_definitions(self) -> None:
        config = make_deployment_config(
            danger_levels=[
                {
                    "name": "Low",
                    "level": 1,
                    "color": "#00ff00",
                    "trigger_probability": 0.3,
                    "resolve_probability": 0.1,
                },
                {
                    "name": "Medium",
                    "level": 2,
                    "color": "#ffff00",
                    "trigger_probability": 0.5,
                    "resolve_probability": 0.2,
                },
                {
                    "name": "High",
                    "level": 3,
                    "color": "#ff0000",
                    "trigger_probability": 0.8,
                    "resolve_probability": 0.4,
                },
            ]
        )
        result = config.get_danger_level_definitions()
        assert len(result) == 3
        assert all(isinstance(d, DangerLevelDefinition) for d in result)
        assert result[0].name == "Low"
        assert result[0].display_order == 1
        assert result[0].trigger_probability == 0.3
        assert result[0].min_trigger_duration == timedelta(0)
        assert result[2].name == "High"
        assert result[2].direction == ThresholdDirection.ABOVE

    def test_empty_danger_levels_returns_empty_list(self) -> None:
        config = make_deployment_config()
        assert config.get_danger_level_definitions() == []


class TestGetSeasonDefinitions:
    def test_returns_list_of_season_definitions(self) -> None:
        config = make_deployment_config(
            seasons=[
                {"name": "Monsoon", "months": [6, 7, 8, 9]},
                {"name": "Dry", "months": [11, 12, 1, 2]},
            ]
        )
        result = config.get_season_definitions()
        assert len(result) == 2
        assert all(isinstance(s, SeasonDefinition) for s in result)
        assert result[0].name == "Monsoon"
        assert result[0].months == frozenset({6, 7, 8, 9})
        assert result[1].name == "Dry"
        assert result[1].months == frozenset({11, 12, 1, 2})

    def test_empty_seasons_returns_empty_list(self) -> None:
        config = make_deployment_config()
        assert config.get_season_definitions() == []


class TestValidateRetention:
    def test_raises_when_max_retention_not_greater_than_forecast_hot_days(
        self,
    ) -> None:
        with pytest.raises(pydantic.ValidationError, match="max_retention_days"):
            make_deployment_config(forecast_hot_days=548, max_retention_days=548)

    def test_raises_when_max_retention_less_than_forecast_hot_days(self) -> None:
        with pytest.raises(pydantic.ValidationError, match="max_retention_days"):
            make_deployment_config(forecast_hot_days=548, max_retention_days=100)

    def test_valid_when_max_retention_greater_than_forecast_hot_days(self) -> None:
        config = make_deployment_config(forecast_hot_days=548, max_retention_days=549)
        assert config.max_retention_days == 549

    def test_evidence_retention_has_six_year_floor(self) -> None:
        with pytest.raises(pydantic.ValidationError, match="evidence_retention_days"):
            make_deployment_config(evidence_retention_days=2191)
        config = make_deployment_config(evidence_retention_days=2500)
        assert config.evidence_retention_days == 2500

    def test_backup_freshness_must_be_positive(self) -> None:
        with pytest.raises(
            pydantic.ValidationError, match="protected_backup_max_age_hours"
        ):
            make_deployment_config(protected_backup_max_age_hours=0)


class TestProvisionalIfsTailConfig:
    def test_default_disabled_and_explicit_mode(self) -> None:
        from sapphire_flow.types.enums import ProvisionalIfsTailMode

        assert (
            DeploymentConfig(max_retention_days=3650).provisional_ifs_tail_mode
            is ProvisionalIfsTailMode.DISABLED
        )
        assert (
            DeploymentConfig.model_validate(
                {"max_retention_days": 3650, "provisional_ifs_tail_mode": "control_3h"}
            ).provisional_ifs_tail_mode
            is ProvisionalIfsTailMode.CONTROL_3H
        )

    def test_unknown_mode_is_rejected(self) -> None:
        from pydantic import ValidationError

        with pytest.raises(ValidationError, match="provisional_ifs_tail_mode"):
            DeploymentConfig.model_validate(
                {
                    "max_retention_days": 3650,
                    "provisional_ifs_tail_mode": "all_forecasts",
                }
            )
