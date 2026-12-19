from __future__ import annotations

import os
import re
from collections.abc import Mapping  # noqa: TC003 - injectable runtime boundary
from datetime import date, timedelta  # noqa: TC003
from pathlib import Path  # noqa: TC003
from typing import Annotated, Any, Literal, Self, cast
from uuid import UUID  # noqa: TC003 - Pydantic resolves this field at runtime.

from pydantic import (
    BaseModel,
    BeforeValidator,
    Field,
    PlainSerializer,
    field_validator,
    model_validator,
)

from sapphire_flow.config.aquacast import (
    AquacastModelConfig,  # noqa: TC001
    parse_aquacast_models,
)
from sapphire_flow.config.backup import BackupConfig
from sapphire_flow.config.daily_evaluation import DailyEvaluationConfig  # noqa: TC001
from sapphire_flow.config.evaluation_forecasts import (
    EvaluationForecastsConfig,  # noqa: TC001
)
from sapphire_flow.config.network_overview import NetworkOverviewConfig  # noqa: TC001
from sapphire_flow.config.operational_weather import (
    OperationalWeatherConfig,  # noqa: TC001
)
from sapphire_flow.config.provisional_rating import (
    ProvisionalRatingConfig,  # noqa: TC001
)
from sapphire_flow.config.swiss_overview import SwissOverviewConfig  # noqa: TC001
from sapphire_flow.config.weather_gap import WeatherGapConfig
from sapphire_flow.types.domain import (
    DangerLevelDefinition,
    SeasonDefinition,
    SkillInterpretationBand,
    SkillInterpretationScheme,
)
from sapphire_flow.types.enums import (
    LevelForecastMode,
    ModelCombinationStrategy,
    ProvisionalIfsTailMode,
    ThresholdDirection,
)
from sapphire_flow.types.ids import (
    FALLBACK_ASSIGNMENT_PRIORITIES,
    FALLBACK_MODEL_IDS,
    FALLBACK_PRIORITY_THRESHOLD,
    ModelId,
    StationId,
)
from sapphire_flow.types.model_onboarding import (
    SUPPORTED_SKILL_METRICS,
    SkillGateMetric,
)
from sapphire_flow.types.time_grid import TimeGrid

# Priority assigned to a model that has no entry in [model_priorities]. Sits
# between skill models (lower) and fallbacks (higher), so an unlisted new model
# outranks the fallbacks by default but not the tuned skill models. See Plan 089.
DEFAULT_PRIORITY = 50


class _DangerLevelInput(BaseModel):
    name: str
    level: int  # maps to display_order
    color: str
    trigger_probability: float = 0.5
    resolve_probability: float = 0.3
    min_trigger_duration_hours: float = 0.0
    min_resolve_duration_hours: float = 0.0
    direction: str = "above"


class _SeasonInput(BaseModel):
    name: str
    months: list[int]


class _SkillBandInput(BaseModel):
    lower: float
    upper: float
    label: str


class _SkillInterpretationInput(BaseModel):
    metric: str
    time_step_hours: float = 24.0
    bands: list[_SkillBandInput]


class InputQualityConfig(BaseModel):
    obs_degraded_hours: float = 12.0
    nwp_age_partial_hours: float = 9.0
    nwp_age_degraded_hours: float = 11.0
    warmup_snapshot_age_partial_hours: float = 24.0
    warmup_snapshot_age_degraded_hours: float = 42.0
    # Plan 239 T1b: how many of the MOST RECENT past-forcing steps must be
    # present before a gap counts as DEGRADED rather than PARTIAL. A fixed
    # count, one rule for every model (owner decision 2026-09-08).
    #
    # Bounded below at 0 (independent review, 2026-09-09 — minor): a negative
    # value put the cutoff in the FUTURE, so every gap — including one in the
    # most recent bucket — was labelled PARTIAL, silently inverting the rule
    # this setting exists to express. 0 is legitimate and means "no recent
    # window": every gap is old, therefore every gap is PARTIAL.
    forcing_recent_steps: int = Field(default=2, ge=0)


def _parse_daily_grid_origin(value: object) -> timedelta:
    if isinstance(value, timedelta):
        phase = value
    elif isinstance(value, str) and re.fullmatch(
        r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value
    ):
        hours, minutes = value.split(":")
        phase = timedelta(hours=int(hours), minutes=int(minutes))
    else:
        raise ValueError("daily grid origin must be a UTC HH:MM value")
    return TimeGrid(step=timedelta(days=1), phase=phase).phase


def _format_daily_grid_origin(value: timedelta) -> str:
    minutes = value // timedelta(minutes=1)
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


DailyGridOrigin = Annotated[
    timedelta,
    BeforeValidator(_parse_daily_grid_origin),
    PlainSerializer(_format_daily_grid_origin, return_type=str),
]


class DeploymentConfig(BaseModel):
    aquacast_models: dict[ModelId, AquacastModelConfig] | None = Field(
        default=None, exclude=True, repr=False
    )

    @field_validator("aquacast_models", mode="before")
    @classmethod
    def _validate_aquacast_models(
        cls, value: object
    ) -> dict[ModelId, AquacastModelConfig] | None:
        return parse_aquacast_models(value)

    # None preserves legacy config loading without declaring an implicit UTC grid.
    daily_grid_origin: DailyGridOrigin | None = None
    daily_grid_origin_overrides: dict[StationId, DailyGridOrigin] = Field(
        default_factory=lambda: dict[StationId, timedelta]()
    )

    @model_validator(mode="after")
    def _validate_daily_grid_activation(self) -> Self:
        if self.daily_grid_origin is None and self.daily_grid_origin_overrides:
            raise ValueError(
                "daily grid overrides require an explicit daily_grid_origin"
            )
        origins = [self.daily_grid_origin, *self.daily_grid_origin_overrides.values()]
        if any(origin is not None and origin != timedelta(0) for origin in origins):
            raise ValueError(
                "Nonzero daily grid origins cannot be activated before the coordinated "
                "time-grid/model cutover; current deployments must declare 00:00"
            )
        return self

    def time_grid(
        self, *, time_step: timedelta, station_id: StationId | None = None
    ) -> TimeGrid:
        if self.daily_grid_origin is None:
            raise ValueError(
                "An explicit daily_grid_origin is required to resolve a time grid"
            )
        phase = self.daily_grid_origin
        if station_id is not None:
            phase = self.daily_grid_origin_overrides.get(station_id, phase)
        return TimeGrid(
            step=time_step,
            phase=phase if time_step == timedelta(days=1) else timedelta(0),
        )

    operational_weather: OperationalWeatherConfig = Field(
        default_factory=OperationalWeatherConfig
    )
    network_overview: NetworkOverviewConfig = Field(
        default_factory=NetworkOverviewConfig
    )
    # `[backup]`: nightly dump retention and the tables whose data it skips.
    backup: BackupConfig = Field(default_factory=BackupConfig)
    swiss_overview: SwissOverviewConfig | None = None
    swiss_observation_history: bool = False
    provisional_ratings: tuple[ProvisionalRatingConfig, ...] = ()
    provisional_ifs_tail_mode: ProvisionalIfsTailMode = ProvisionalIfsTailMode.DISABLED
    level_forecast_mode: LevelForecastMode = LevelForecastMode.OFF
    # Forecast level beyond the rating table (read-time block): metres shown above
    # the top, and the share of the bottom discharge shown below. A station's
    # provisional_ratings binding may override the metres.
    level_extrapolation_above_m: float = Field(default=50.0, ge=0, le=1000)
    level_extrapolation_below_fraction: float = Field(default=0.5, ge=0, le=1)
    evaluation_forecasts: EvaluationForecastsConfig | None = None
    daily_evaluation: DailyEvaluationConfig | None = None
    # Plan 805 A8a: models that run only when named in `model_ids`; the default
    # forecast cycle never loads them and a shadow-only run writes no
    # daily-cycle heartbeat. Empty keeps the cycle unchanged.
    shadow_model_ids: frozenset[ModelId] = frozenset()
    danger_levels: list[_DangerLevelInput] = []
    seasons: list[_SeasonInput] = []
    skill_interpretation: list[_SkillInterpretationInput] = []

    weather_hot_days: int = 180
    forecast_hot_days: int = 548
    max_retention_days: int
    # Evidence-linked forecasts are held in the live database until Plan 344
    # proves a restorable cold archive. This is the CHWRR-configurable floor for
    # that later archive; it does not enable any deletion in this release.
    evidence_retention_days: int = Field(default=2192, ge=2192)
    protected_backup_max_age_hours: int = Field(default=36, gt=0)
    publication_proof_window_hours: int = Field(default=36, gt=0)
    publication_proof_retry_hours: int = Field(default=24, gt=0)
    # Plan 342 owns activation and its preflight. T3 rejects every nonempty
    # value so configuration alone cannot expose unpublished CHWRR forecasts.
    publication_active_tenant_ids: tuple[UUID, ...] = ()

    @field_validator("publication_active_tenant_ids")
    @classmethod
    def _publication_activation_requires_plan_342(
        cls, value: tuple[UUID, ...]
    ) -> tuple[UUID, ...]:
        if value:
            raise ValueError("forecast publication activation requires Plan 342")
        return value

    # Plan 095: hot window (days) for the raw NWP grid-cube zarrs under
    # nwp_grid_archive_base_path. Supersedes weather_hot_days for the raw-grid
    # zarr path only — the permanent archive is the extracted values in
    # weather_forecasts. Must be >= ceil(nwp_max_fallback_age_hours / 24) + 1
    # (fallback budget in days + one-day margin) so a still-fallback-eligible
    # cycle is not pruned then immediately re-fetched (efficiency guard, not a
    # safety guard — the adapter re-fetches from STAC, never from the zarr).
    nwp_grid_retention_days: int = 3

    observation_staleness_warning_hours: float = 6.0
    nwp_max_wait_hours: float = 3.0
    nwp_max_fallback_age_hours: float = 12.0

    # Plan 090 (D5): operator-tunable delivery delay. A snapped NWP cycle younger
    # than this (now - cycle_time) is treated as not-yet-adequately-published and
    # the adapter walks back to the next older slot (age-delay selection gate),
    # avoiding an incompletely-uploaded ICON cycle.
    # Plan 213: this DEFAULT stays 105 for backward compatibility with deployments
    # that omit the key, but 105 is BELOW the measured publication latency of
    # 160.0-173.1 min (Plan 196 T1, n = 6) — do not read it as a recommended
    # value. The shipped Swiss value is 210 (`config.toml`), a deliberate
    # over-estimate above that range rather than the measurement itself.
    nwp_cycle_min_age_minutes: int = 105

    warm_up_snapshot_max_age_hours: float = 48.0
    warm_up_snapshot_max_age_monsoon_hours: float = 24.0

    flow_regime_p50_percentile: float = 50.0
    flow_regime_p90_percentile: float = 90.0

    enable_forecast_alerts: bool = False
    enable_observation_alerts: bool = False
    enable_pipeline_alerts: bool = False
    threshold_check_mode: Literal["raw", "published", "both"] = "raw"

    # Plan 235 per-run scope (blocker #4), independent-review fixer round
    # (blocker: "generation-tagged writes enabled by default violates the
    # two-release rollout"): the two-release rollout the migration 0054
    # review demanded. Schema (skill_generations, generation-aware indexes)
    # and every generation-AWARE reader (T2) ship together in THIS release;
    # this flag governs only the WRITE side — whether
    # `flows.compute_skills`/`services.onboarding` tag rows with a
    # generation and publish one, or keep writing the pre-235 baseline
    # shape (`generation_id=NULL`, no `skill_generations` row). Defaults
    # **False** — Release A ships generation-aware readers and schema with
    # writes UNCHANGED; every caller that omits this field (including a
    # bare `deployment_config=None`, see the matching `getattr(...,
    # False)` fallbacks in `flows/compute_skills.py` and
    # `services/onboarding.py`) gets the pre-235 baseline shape. An
    # operator only flips this to `true` for Release B, in a separately
    # reviewed change, once every rollback image in the fleet is already
    # generation-aware — so a rollback during the rollout window always
    # lands on an image that already understands the rows on disk, never a
    # mix it cannot interpret (`docs/standards/cicd.md`'s one-release
    # rollback rule). See `tests/unit/config/test_deployment.py::
    # TestEnableSkillGenerationsDefault` for the Release-A locking test.
    enable_skill_generations: bool = False

    # Plan 115b4 §5D (Release A): default flipped "single" -> "hybrid".
    # "single" reads a station's ONE nwp_source binding directly and can no
    # longer see MeteoSwiss's per-product source tags (RhiresD/RprelimD/...) —
    # the "double-dark" regression this flip fixes. "hybrid" resolves the
    # per-parameter MeteoSwiss priority chain (Plan 115b4 §5B; no CAMELS-CH
    # tier) at read time. "single" remains selectable as an explicit opt-out.
    # "era5_land" (Plan 183 T4) reads the `historical_forcing` rows the
    # Plan 183 backfill wrote under ForcingSource.ERA5_LAND — ERA5-Land read
    # DIRECTLY from the `sloth-dynamic` store (the same store aquacast's
    # training lineage reads), via the same generic per-source reader every
    # other single-source mode uses. This is distinct from the Data-Gateway-
    # mediated ERA5-Land path `architecture-context.md` describes for
    # production Nepal ingest (§ "SAPPHIRE Data Gateway"). Select
    # "recap_era5_land" to map the era5_land binding to native Gateway history;
    # unmapped bindings still pass through. Swiss deployments stay hybrid.
    reanalysis_source: Literal["single", "hybrid", "era5_land", "recap_era5_land"] = (
        "hybrid"
    )

    # Per-organisation climatology window for the ERA5-Land/Caravan parity check
    # (Plan 183 T3). `None` uses the full ERA5-Land record
    # (`services/era5_land_validation.ERA5_LAND_RECORD_START/_END`). Set it when
    # this deployment's reference static attributes were computed over a
    # DIFFERENT window — comparing a recomputation over one window against
    # indices published for another is not a parity test, and a small tolerance
    # will simply be measuring the offset between the two windows.
    climatology_window: tuple[date, date] | None = None

    @field_validator("climatology_window")
    @classmethod
    def _window_is_ordered(
        cls, value: tuple[date, date] | None
    ) -> tuple[date, date] | None:
        if value is not None and value[0] >= value[1]:
            raise ValueError(
                f"climatology_window start {value[0]} must precede end {value[1]}"
            )
        return value

    alert_model_strategy: ModelCombinationStrategy = ModelCombinationStrategy.PRIMARY
    forecast_combination_strategy: ModelCombinationStrategy = (
        ModelCombinationStrategy.PRIMARY
    )
    min_operational_ensemble_size: int = 20
    min_operational_quantile_levels: int = 7

    infer_missing_thresholds: bool = False

    skill_gate_thresholds: dict[str, SkillGateMetric] = {}
    # Forecast/future-dynamic availability: parameters an NWP forecast product
    # actually delivers (ICON-CH2-EPS fetches only tot_prec + t_2m today).
    available_nwp_parameters: frozenset[str] = frozenset(
        {"precipitation", "temperature"}
    )
    # Past-dynamic-ONLY reanalysis parameters (Plan 115b1 §1E): parameters with
    # a self-derived MeteoSwiss reanalysis product but NO forecast counterpart —
    # e.g. SrelD (relative_sunshine_duration) has no NWP forecast product
    # (meteoswiss_nwp.py fetches only tot_prec/t_2m). Advertising these in
    # ``available_nwp_parameters`` would let a model declare them as
    # future-dynamic, which can never be delivered operationally.
    available_past_only_nwp_parameters: frozenset[str] = frozenset(
        {"relative_sunshine_duration"}
    )

    # model_id -> priority (lower = preferred; tried first in the PRIMARY
    # first-success fallback chain). Unlisted models get DEFAULT_PRIORITY.
    # See Plan 089 and docs/conventions.md § Model assignment priority.
    model_priorities: dict[str, int] = {}

    min_skill_samples: int = 100
    min_skill_seasons: int = 2

    default_display_timezone: str = "UTC"
    calendar: Literal["gregorian", "bikram_sambat"] = "gregorian"

    # Dataset provenance label for delivered-file discharge (blank -> None; the
    # default label "delivered file" is applied at display/export time).
    delivered_data_provider: str | None = None

    paths_data_dir: str | None = None
    nwp_grid_archive_base_path: str | None = None

    # Plan 111 (Status override 2026-07-10): the route-C BAFU forecast
    # collector's QUARANTINED archive root. Gated — unset means the collector
    # flow no-ops; it never falls back to any operational path. Set from
    # [adapters.bafu_forecast].archive_base_path (see load_config below).
    bafu_forecast_archive_path: Path | None = None

    # Plan 136: the BAFU LINDAS observation archive collector's QUARANTINED
    # archive root. Same gating semantics as bafu_forecast_archive_path above
    # — unset means the collector flow no-ops. Set from
    # [adapters.bafu_observation].archive_base_path (see load_config below).
    bafu_observation_archive_path: Path | None = None

    input_quality: InputQualityConfig = InputQualityConfig()
    weather_gap_fill: WeatherGapConfig = WeatherGapConfig()

    @field_validator("delivered_data_provider")
    @classmethod
    def _blank_provider_to_none(cls, v: str | None) -> str | None:
        return (v.strip() or None) if v is not None else None

    @field_validator("nwp_cycle_min_age_minutes")
    @classmethod
    def _validate_cycle_min_age(cls, v: int) -> int:
        if v < 0:
            from sapphire_flow.exceptions import ConfigurationError

            raise ConfigurationError(f"nwp_cycle_min_age_minutes must be >= 0, got {v}")
        return v

    @field_validator("min_operational_ensemble_size")
    @classmethod
    def _validate_min_ensemble_size(cls, v: int) -> int:
        if v < 1:
            from sapphire_flow.exceptions import ConfigurationError

            raise ConfigurationError(
                f"min_operational_ensemble_size must be >= 1, got {v}"
            )
        return v

    @field_validator("shadow_model_ids")
    @classmethod
    def _validate_shadow_model_ids(cls, v: frozenset[ModelId]) -> frozenset[ModelId]:
        if any(not mid or mid.strip() != mid or " " in mid for mid in v):
            from sapphire_flow.exceptions import ConfigurationError

            raise ConfigurationError(
                "shadow_model_ids must contain non-empty model identifiers "
                "without whitespace"
            )
        return v

    @model_validator(mode="after")
    def _validate_shadow_excludes_daily_model(self) -> Self:
        if (
            self.daily_evaluation is not None
            and ModelId(self.daily_evaluation.model_id) in self.shadow_model_ids
        ):
            from sapphire_flow.exceptions import ConfigurationError

            raise ConfigurationError(
                f"shadow_model_ids must not contain the daily_evaluation model "
                f"{self.daily_evaluation.model_id}"
            )
        return self

    @field_validator("min_operational_quantile_levels")
    @classmethod
    def _validate_min_quantile_levels(cls, v: int) -> int:
        if v < 7:
            from sapphire_flow.exceptions import ConfigurationError

            raise ConfigurationError(
                f"min_operational_quantile_levels must be >= 7, got {v}"
            )
        return v

    @model_validator(mode="after")
    def _validate_retention(self) -> Self:
        if self.max_retention_days <= self.forecast_hot_days:
            raise ValueError(
                f"max_retention_days ({self.max_retention_days}) must be > "
                f"forecast_hot_days ({self.forecast_hot_days})"
            )
        return self

    @model_validator(mode="after")
    def _validate_nwp_grid_retention(self) -> Self:
        # Pure arithmetic (no `import math`): the `+ 24` encodes the one-day
        # margin, so this is exactly
        # nwp_grid_retention_days >= ceil(nwp_max_fallback_age_hours / 24) + 1.
        if self.nwp_grid_retention_days * 24 < self.nwp_max_fallback_age_hours + 24:
            raise ValueError(
                f"nwp_grid_retention_days ({self.nwp_grid_retention_days}) must be "
                f">= ceil(nwp_max_fallback_age_hours / 24) + 1 "
                f"(nwp_max_fallback_age_hours={self.nwp_max_fallback_age_hours})"
            )
        return self

    @model_validator(mode="after")
    def _validate_skill_gate_keys(self) -> Self:
        unknown = set(self.skill_gate_thresholds.keys()) - SUPPORTED_SKILL_METRICS
        if unknown:
            raise ValueError(
                f"Unknown skill gate metric(s): {sorted(unknown)}. "
                f"Valid: {sorted(SUPPORTED_SKILL_METRICS)}"
            )
        return self

    @model_validator(mode="after")
    def _validate_input_quality_thresholds(self) -> Self:
        iq = self.input_quality
        sw = self.observation_staleness_warning_hours
        if iq.obs_degraded_hours <= sw:
            raise ValueError(
                f"obs_degraded_hours ({iq.obs_degraded_hours}) must be > "
                f"observation_staleness_warning_hours ({sw})"
            )
        nwp_gate = self.nwp_max_fallback_age_hours
        if iq.nwp_age_degraded_hours > nwp_gate:
            raise ValueError(
                f"nwp_age_degraded_hours ({iq.nwp_age_degraded_hours}) must be <= "
                f"nwp_max_fallback_age_hours ({nwp_gate})"
            )
        if iq.nwp_age_partial_hours > nwp_gate:
            raise ValueError(
                f"nwp_age_partial_hours ({iq.nwp_age_partial_hours}) must be <= "
                f"nwp_max_fallback_age_hours ({nwp_gate})"
            )
        wu_gate = self.warm_up_snapshot_max_age_hours
        if iq.warmup_snapshot_age_degraded_hours > wu_gate:
            raise ValueError(
                f"warmup_snapshot_age_degraded_hours "
                f"({iq.warmup_snapshot_age_degraded_hours}) must be <= "
                f"warm_up_snapshot_max_age_hours ({wu_gate})"
            )
        if iq.warmup_snapshot_age_partial_hours > wu_gate:
            raise ValueError(
                f"warmup_snapshot_age_partial_hours "
                f"({iq.warmup_snapshot_age_partial_hours}) must be <= "
                f"warm_up_snapshot_max_age_hours ({wu_gate})"
            )
        if iq.nwp_age_partial_hours >= iq.nwp_age_degraded_hours:
            raise ValueError("nwp_age_partial_hours must be < nwp_age_degraded_hours")
        if (
            iq.warmup_snapshot_age_partial_hours
            >= iq.warmup_snapshot_age_degraded_hours
        ):
            raise ValueError(
                "warmup_snapshot_age_partial_hours must be"
                " < warmup_snapshot_age_degraded_hours"
            )
        return self

    @model_validator(mode="after")
    def _validate_fallback_priorities(self) -> Self:
        from sapphire_flow.exceptions import ConfigurationError

        for model_id in FALLBACK_MODEL_IDS:
            configured = self.model_priorities.get(str(model_id))
            if configured is not None and configured < FALLBACK_PRIORITY_THRESHOLD:
                raise ConfigurationError(
                    f"fallback model {model_id} priority must be >= "
                    f"{FALLBACK_PRIORITY_THRESHOLD}, got {configured}"
                )
        return self

    @property
    def available_past_nwp_parameters(self) -> frozenset[str]:
        """Past-dynamic availability: reanalysis parameters usable as
        historical model inputs — the forecast/future set PLUS any past-only
        reanalysis parameters (Plan 115b1 §1E). Distinct from
        ``available_nwp_parameters`` (forecast/future-dynamic availability)
        because some reanalysis products have no forecast counterpart.
        """
        return self.available_nwp_parameters | self.available_past_only_nwp_parameters

    def priority_for_model(self, model_id: str) -> int:
        """Resolve a model's assignment priority (lower = preferred).

        Returns the configured value from [model_priorities], or
        DEFAULT_PRIORITY for models absent from the map.
        """
        return self.model_priorities.get(model_id, DEFAULT_PRIORITY)

    def assignment_priority_for_model(self, model_id: ModelId | str) -> int:
        """Resolve assignment priority without defaulting fallbacks below tier."""
        typed_model_id = ModelId(str(model_id))
        configured = self.model_priorities.get(str(typed_model_id))
        if typed_model_id in FALLBACK_MODEL_IDS:
            return (
                configured
                if configured is not None
                else FALLBACK_ASSIGNMENT_PRIORITIES[typed_model_id]
            )
        return configured if configured is not None else DEFAULT_PRIORITY

    def get_danger_level_definitions(self) -> list[DangerLevelDefinition]:
        return [
            DangerLevelDefinition(
                name=dl.name,
                display_order=dl.level,
                trigger_probability=dl.trigger_probability,
                resolve_probability=dl.resolve_probability,
                min_trigger_duration=timedelta(hours=dl.min_trigger_duration_hours),
                min_resolve_duration=timedelta(hours=dl.min_resolve_duration_hours),
                direction=ThresholdDirection(dl.direction),
            )
            for dl in self.danger_levels
        ]

    def get_season_definitions(self) -> list[SeasonDefinition]:
        return [
            SeasonDefinition(name=s.name, months=frozenset(s.months))
            for s in self.seasons
        ]

    def get_skill_interpretation_schemes(self) -> list[SkillInterpretationScheme]:
        return [
            SkillInterpretationScheme(
                metric=si.metric,
                time_step=timedelta(hours=si.time_step_hours),
                bands=tuple(
                    SkillInterpretationBand(lower=b.lower, upper=b.upper, label=b.label)
                    for b in si.bands
                ),
            )
            for si in self.skill_interpretation
        ]


_ENV_VAR_PATTERN = re.compile(r"\$\{(\w+)\}")


def _resolve_env_vars(  # pyright: ignore[reportUnusedFunction]
    text: str, environment: Mapping[str, str] | None = None
) -> str:
    # Called cross-module by config._overlay; pyright's reportUnusedFunction
    # doesn't track external callers of private-prefixed module functions.
    def _replace(match: re.Match[str]) -> str:
        var_name = match.group(1)
        if not var_name.startswith("SAPPHIRE_"):
            raise ValueError(
                f"Environment variable ${{{var_name}}} is not in the allowlist; "
                "only variables prefixed with SAPPHIRE_ may be referenced in config"
            )
        value = (os.environ if environment is None else environment).get(var_name)
        if value is None:
            raise ValueError(f"Environment variable ${{{var_name}}} is not set")
        return value

    return _ENV_VAR_PATTERN.sub(_replace, text)


def _adapter_section(adapters: dict[str, Any], name: str) -> dict[str, Any]:
    """Pull one ``[adapters.<name>]`` TOML table as a plainly-typed dict,
    tolerating a missing/non-table entry — never Unknown-typed for pyright."""
    section = adapters.get(name)
    if isinstance(section, dict):
        return cast("dict[str, Any]", section)
    return {}


def _normalize_blank_path(value: object) -> Any:
    """Treat a blank/whitespace archive-path string (e.g. an unfilled config
    template or an env-var that resolved to "") as UNSET, so a collector's
    quarantine gate ("no-op unless explicitly configured") cannot be bypassed
    by ``Path("")`` silently resolving to the current working directory."""
    if isinstance(value, str) and not value.strip():
        return None
    return value


def load_config(path: Path | str | None = None) -> DeploymentConfig:
    from pathlib import Path as _Path

    from sapphire_flow.config._overlay import (
        _resolve_overlay_paths,  # pyright: ignore[reportPrivateUsage]
        load_merged_toml,
    )

    if path is None:
        env_path = os.environ.get("SAPPHIRE_CONFIG")
        if env_path is None:
            raise ValueError("No config path provided and SAPPHIRE_CONFIG is not set")
        path = env_path
    path = _Path(path)
    # Cast to dict[str, Any] — post-parse code treats TOML values loosely
    # (same behaviour as the prior tomllib.loads return type).
    return parse_deployment_config(load_merged_toml(path, _resolve_overlay_paths()))


def parse_deployment_config(raw: dict[str, object]) -> DeploymentConfig:
    """Parse an already loaded configuration snapshot without changing it."""
    data = cast("dict[str, Any]", dict(raw))
    # Extract NWP grid archive path before popping adapters section
    _adapters = _adapter_section(data, "adapters")
    _weather_forecast = _adapter_section(_adapters, "weather_forecast")
    nwp_grid_archive_base_path = _weather_forecast.get("archive_base_path")
    # Plan 111: extract the quarantined BAFU-forecast-collector archive path
    # before popping the adapters section, mirroring nwp_grid_archive_base_path
    # (same shape, same blank->None normalization).
    _bafu_forecast = _adapter_section(_adapters, "bafu_forecast")
    bafu_forecast_archive_path = _normalize_blank_path(
        _bafu_forecast.get("archive_base_path")
    )
    # Plan 136: extract the quarantined BAFU-observation-collector archive path
    # before popping the adapters section, mirroring bafu_forecast_archive_path
    # above (same shape, same blank->None normalization).
    _bafu_observation = _adapter_section(_adapters, "bafu_observation")
    bafu_observation_archive_path = _normalize_blank_path(
        _bafu_observation.get("archive_base_path")
    )
    # Remove adapter sections (not part of DeploymentConfig)
    data.pop("adapters", None)
    data.pop("monitoring", None)
    data.pop("models", None)
    data.pop("api", None)
    data.pop("onboarding", None)
    paths_section = data.pop("paths", {})
    data["paths_data_dir"] = paths_section.get("data_dir")
    data["nwp_grid_archive_base_path"] = nwp_grid_archive_base_path
    data["bafu_forecast_archive_path"] = bafu_forecast_archive_path
    data["bafu_observation_archive_path"] = bafu_observation_archive_path
    return DeploymentConfig.model_validate(data)
