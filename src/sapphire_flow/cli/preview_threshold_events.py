from __future__ import annotations

import argparse
import math
import sys
from collections import Counter, defaultdict
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID  # noqa: TC003 -- Pydantic
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import structlog
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from sapphire_flow.db.engine import create_engine_from_env
from sapphire_flow.exceptions import ConfigurationError, SapphireError
from sapphire_flow.logging import configure_cli_logging
from sapphire_flow.services.hindcast_verification import (
    declared_observation_fetch_bounds,
    declared_observation_lookup,
    evaluation_context,
    verification_sources,
)
from sapphire_flow.services.skill.publish_threshold_events import (
    ThresholdPreviewRow,
    publish_threshold_events,
)
from sapphire_flow.services.skill.rated_thresholds import (
    RatedCrossingExclusion,
    prepare_ratings,
    resolve_rated_crossing,
)
from sapphire_flow.services.skill.runoff_return_level import (
    complete_daily_annual_maxima,
    estimate_five_year_runoff,
)
from sapphire_flow.services.skill.service import forecast_sample_at
from sapphire_flow.services.skill.threshold_comparison import (
    ThresholdCase,
    score_threshold_comparison,
)
from sapphire_flow.services.skill.thresholds import forecast_exceedance
from sapphire_flow.store.hindcast_period_codec import parse_source_periods
from sapphire_flow.store.hindcast_store import PgHindcastStore
from sapphire_flow.store.observation_store import PgObservationStore
from sapphire_flow.store.rated_threshold_codec import parse_rated_threshold_manifest
from sapphire_flow.store.skill_diagram_codec import encode_skill_diagram_data
from sapphire_flow.store.skill_period_codec import (
    SkillEvaluationPayload,
    evaluation_context_content,
)
from sapphire_flow.store.station_store import PgStationStore
from sapphire_flow.store.threshold_event_codec import EventReaderCompatibility
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import (
    AggregationMethod,
    ForcingType,
    ObservationSource,
    QcStatus,
)
from sapphire_flow.types.ids import (  # noqa: TC001 -- Pydantic
    ArtifactId,
    ModelId,
    StationId,
)
from sapphire_flow.types.rated_threshold_skill import ReportedLevelThreshold
from sapphire_flow.types.rating_reference import canonical_content, content_digest
from sapphire_flow.types.skill_evaluation import EvaluationReference, ReferenceSupport

if TYPE_CHECKING:
    from collections.abc import Mapping

    import sqlalchemy as sa

    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.forecast import HindcastForecast
    from sapphire_flow.types.probability import ExceedanceProbability
    from sapphire_flow.types.rated_threshold_skill import RatedThresholdManifest
    from sapphire_flow.types.skill import SkillEvaluationContext
    from sapphire_flow.types.skill_evaluation import SkillEvaluation

log = structlog.get_logger(__name__)
DEFAULT_COMPLETE_RUNOFF_YEARS = 20


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class _HindcastRun(_Input):
    model_id: ModelId = Field(min_length=1)
    artifact_id: ArtifactId
    run_id: UUID


class _RunoffArchive(_Input):
    source: ObservationSource
    calendar_timezone: str | None = None
    minimum_complete_years: int = Field(
        default=DEFAULT_COMPLETE_RUNOFF_YEARS, strict=True, ge=4
    )


class ThresholdPreviewRun(_Input):
    station_id: StationId
    evaluation: SkillEvaluationPayload
    issue_start: AwareDatetime
    issue_end: AwareDatetime
    hindcasts: list[_HindcastRun] = Field(min_length=1)
    forcing_type: ForcingType
    source_periods: tuple[dict[str, object], ...] = ()
    observation_sources: set[ObservationSource] | None = Field(
        default=None, min_length=1
    )
    archive_boundary: AwareDatetime | None = None
    reference_displacement_seconds: int = Field(default=0, strict=True)
    reported_threshold_manifest: Path | None = None
    runoff_archive: _RunoffArchive | None = None


def _score_events(
    runs: dict[ModelId, list[HindcastForecast]],
    evaluation: SkillEvaluation,
    context: SkillEvaluationContext,
    reference: Mapping[UtcDatetime, float],
    manifest: RatedThresholdManifest | None,
    runoff_q5_m3s: float | None,
) -> list[ThresholdPreviewRow]:
    thresholds: dict[str, ReportedLevelThreshold | float] = {}
    if manifest is not None:
        thresholds.update(
            {f"stage_equivalent:{row.level}": row for row in manifest.thresholds}
        )
    if runoff_q5_m3s is not None:
        thresholds["runoff_q5"] = runoff_q5_m3s
    ratings = prepare_ratings(manifest) if manifest is not None else ()
    period = context.forecast_period
    displacement = context.reference_displacement
    observations: dict[tuple[str, float], dict[ThresholdCase, bool]] = defaultdict(dict)
    forecasts: dict[
        tuple[str, float], dict[ModelId, dict[ThresholdCase, ExceedanceProbability]]
    ] = defaultdict(lambda: {model_id: {} for model_id in runs})
    exclusions: dict[tuple[str, float], dict[ModelId, Counter[str]]] = defaultdict(
        lambda: {model_id: Counter() for model_id in runs}
    )
    for model_id, hindcasts in runs.items():
        for hindcast in hindcasts:
            issue = hindcast.hindcast_step
            for label in hindcast.ensemble.values["valid_time"].unique().to_list():
                start, end = period.bounds(label)
                if not evaluation.contains(
                    ensure_utc(start + displacement), ensure_utc(end + displacement)
                ):
                    continue
                lead = (label - issue).total_seconds()
                case = ThresholdCase(
                    issue_time=issue, period_start=start, period_end=end
                )
                observed = reference.get(label)
                sample = forecast_sample_at(hindcast, label)
                for name, threshold in thresholds.items():
                    key = (name, lead)
                    if observed is None or not math.isfinite(observed):
                        exclusions[key][model_id]["missing_observation"] += 1
                        continue
                    if isinstance(threshold, ReportedLevelThreshold):
                        resolved = resolve_rated_crossing(
                            threshold,
                            ratings,
                            start=start,
                            end=end,
                            reference_displacement=displacement,
                        )
                        if isinstance(resolved, RatedCrossingExclusion):
                            exclusions[key][model_id][resolved.value] += 1
                            continue
                        crossing = resolved.discharge_m3s
                    else:
                        crossing = threshold
                    observations[key][case] = observed > crossing
                    forecasts[key][model_id][case] = forecast_exceedance(
                        sample, crossing
                    )

    rows: list[ThresholdPreviewRow] = []
    for key in sorted(forecasts.keys() | exclusions.keys()):
        threshold, lead = key
        result = score_threshold_comparison(forecasts[key], observations[key])
        rows.append(
            {
                "threshold": threshold,
                "lead_seconds": lead,
                "exclusions": exclusions[key],
                "score": replace(
                    result,
                    skills=tuple(
                        replace(
                            skill,
                            reliability=encode_skill_diagram_data(
                                "reliability", skill.reliability
                            )
                            if skill.reliability is not None
                            else None,
                        )
                        for skill in result.skills
                    ),
                ),
            }
        )
    return rows


def preview_threshold_events(
    conn: sa.Connection,
    request: ThresholdPreviewRun,
    manifest: RatedThresholdManifest | None,
    now: UtcDatetime,
) -> dict[str, object]:
    evaluation = request.evaluation.to_domain()
    issue_start, issue_end = (
        ensure_utc(request.issue_start),
        ensure_utc(request.issue_end),
    )
    if issue_start >= issue_end:
        raise ConfigurationError("hindcast issue start must precede its end")
    evaluation.validate_archive_boundary(
        ensure_utc(request.archive_boundary)
        if request.archive_boundary is not None
        else None
    )
    if (
        evaluation.provisional
        or evaluation.reference is not EvaluationReference.ORDINARY
        or evaluation.event_scope_sha256 is not None
    ):
        raise ConfigurationError(
            "threshold preview requires ordinary discharge hindcasts"
        )
    if manifest is None and request.runoff_archive is None:
        raise ConfigurationError(
            "select a reported threshold manifest or runoff archive"
        )
    displacement = timedelta(seconds=request.reference_displacement_seconds)
    if displacement and evaluation.support is ReferenceSupport.NATIVE_AGGREGATE:
        raise ConfigurationError("native aggregate references require exact support")
    if len({target.model_id for target in request.hindcasts}) != len(request.hindcasts):
        raise ConfigurationError("select one hindcast run per model")
    station = PgStationStore(conn).fetch_station(request.station_id)
    if station is None:
        raise ConfigurationError("selected station was not found")
    if manifest is not None and (
        manifest.station_id,
        manifest.tenant_id,
        manifest.network,
        manifest.station_code,
    ) != (station.id, station.tenant_id, station.network, station.code):
        raise ConfigurationError(
            "reported threshold manifest belongs to another station"
        )

    catalog = parse_source_periods(request.source_periods)
    store = PgHindcastStore(conn)
    runs: dict[ModelId, list[HindcastForecast]] = {}
    contexts: list[SkillEvaluationContext] = []
    for target in request.hindcasts:
        rows = store.fetch_hindcasts(
            station.id,
            target.model_id,
            issue_start,
            issue_end,
            forcing_type=request.forcing_type,
            hindcast_run_id=target.run_id,
            parameter="discharge",
        )
        if not rows:
            raise ConfigurationError(
                f"no hindcasts for selected model {target.model_id}"
            )
        if any(row.model_artifact_id != target.artifact_id for row in rows):
            raise ConfigurationError("hindcast run contains another model artifact")
        if any(row.ensemble.units not in {"m3/s", "m³/s"} for row in rows):
            raise ConfigurationError("threshold preview requires discharge in m³/s")
        if len({row.hindcast_step for row in rows}) != len(rows):
            raise ConfigurationError("hindcast run must have unique issue times")
        context = evaluation_context(rows, displacement, catalog)
        if context is None:
            raise ConfigurationError(
                "threshold preview requires declared hindcast periods"
            )
        sources = verification_sources(rows, catalog)
        if request.observation_sources is not None:
            selected = {item.value for item in request.observation_sources}
            sources = tuple(item for item in sources if item.source in selected)
            if {item.source for item in sources} != selected:
                raise ConfigurationError(
                    "selected observation source has no declared period"
                )
        runs[target.model_id] = rows
        contexts.append(replace(context, source_periods=sources))

    context = contexts[0]
    if any(item != context for item in contexts[1:]):
        raise ConfigurationError(
            "selected hindcast runs require the same qualified reference"
        )
    knowledge = evaluation.knowledge.value
    if knowledge == "strict_as_of":
        knowledge = "recorded_only"
    if context.input_availability_policy.value != knowledge:
        raise ConfigurationError("evaluation knowledge differs from the retained runs")
    all_forecasts = [row for run in runs.values() for row in run]
    sources = context.source_periods
    start, end = declared_observation_fetch_bounds(all_forecasts, context, sources)
    observation_store = PgObservationStore(conn)
    observations = [
        row
        for source in sources
        for row in observation_store.fetch_observations(
            station.id,
            "discharge",
            start,
            end,
            qc_status=QcStatus.QC_PASSED,
            source=ObservationSource(source.source),
        )
    ]
    reference = declared_observation_lookup(
        observations, sources=sources, context=context, now=now
    )

    fit = None
    fit_evidence = None
    if request.runoff_archive is not None:
        archive = request.runoff_archive
        if (
            context.reference_period.grid.step != timedelta(days=1)
            or context.reference_period.aggregation is not AggregationMethod.MEAN
        ):
            raise ConfigurationError(
                "five-year runoff skill requires daily mean discharge forecasts"
            )
        source_period = next(
            (item for item in sources if item.source == archive.source.value), None
        )
        if (
            source_period is None
            or source_period.period.grid != context.reference_period.grid
        ):
            raise ConfigurationError(
                "runoff archive must cover the same daily periods as the reference"
            )
        timezone_name = archive.calendar_timezone or station.timezone
        try:
            timezone = ZoneInfo(timezone_name)
        except ZoneInfoNotFoundError as exc:
            raise ConfigurationError(
                "unknown runoff archive calendar timezone"
            ) from exc
        archive_rows = observation_store.fetch_observations(
            station.id,
            "discharge",
            ensure_utc(datetime.min.replace(tzinfo=UTC)),
            now,
            qc_status=QcStatus.QC_PASSED,
            source=archive.source,
        )
        maxima = complete_daily_annual_maxima(
            archive_rows, source_period, timezone, now
        )
        if len(maxima) < archive.minimum_complete_years:
            raise ConfigurationError(
                f"runoff archive has {len(maxima)} complete years; "
                f"this evaluation requires {archive.minimum_complete_years}"
            )
        fit = estimate_five_year_runoff(maxima)
        fit_evidence = {
            "fit": fit,
            "calendar_timezone": timezone.key,
            "source": archive.source,
            "minimum_complete_years": archive.minimum_complete_years,
            "annual_maxima_sha256": content_digest(canonical_content(maxima)),
            "years_overlapping_evaluation": [
                year
                for year in fit.years
                if evaluation.start.astimezone(timezone).year
                <= year
                <= (evaluation.end - timedelta(microseconds=1))
                .astimezone(timezone)
                .year
            ],
        }

    results = _score_events(
        runs,
        evaluation,
        context,
        reference,
        manifest,
        fit.discharge_m3s if fit else None,
    )
    if not results:
        raise ConfigurationError("no forecast periods in the evaluation window")
    return {
        "station_id": station.id,
        "hindcasts": [item.model_dump(mode="json") for item in request.hindcasts],
        "issue_start": issue_start,
        "issue_end": issue_end,
        "forcing_type": request.forcing_type,
        "archive_boundary": request.archive_boundary,
        "evaluation": evaluation_context_content(
            replace(context, evaluation=evaluation)
        ),
        "observation_sources": [item.source for item in sources],
        "reported_threshold_manifest_sha256": manifest.digest.value
        if manifest is not None
        else None,
        "reported_thresholds": {
            "source_url": manifest.source_url,
            "retrieved_at": manifest.retrieved_at,
            "reference_basis": manifest.reference_basis,
            "reference_evidence": manifest.reference_evidence,
            "reference_operator": manifest.reference_operator,
            "reference_approved_at": manifest.reference_approved_at,
            "threshold_basis": manifest.threshold_basis,
            "levels_m": {item.level: item.value for item in manifest.thresholds},
            "ratings": [
                {
                    "physical_sha256": item.content_sha256,
                    "deliveries": item.references,
                    "valid_from": item.valid_from,
                    "valid_to": item.valid_to,
                }
                for item in prepare_ratings(manifest)
            ],
        }
        if manifest is not None
        else None,
        "runoff_threshold": fit_evidence,
        "threshold_results": results,
    }


def main(argv: list[str] | None = None) -> int:
    configure_cli_logging()
    parser = argparse.ArgumentParser(
        description="Preview threshold skill from retained hindcasts"
    )
    parser.add_argument(
        "run_file", type=Path, help="JSON file with one station and its selected runs"
    )
    parser.add_argument(
        "--publish-with-receipt",
        type=Path,
        help="Publish using a JSON receipt of completed compatibility checks",
    )
    args = parser.parse_args(argv)
    try:
        receipt = (
            EventReaderCompatibility.model_validate_json(
                args.publish_with_receipt.read_bytes()
            )
            if args.publish_with_receipt is not None
            else None
        )
        request = ThresholdPreviewRun.model_validate_json(args.run_file.read_bytes())
        manifest = (
            parse_rated_threshold_manifest(
                (args.run_file.parent / request.reported_threshold_manifest).read_text()
            )
            if request.reported_threshold_manifest is not None
            else None
        )
        engine = create_engine_from_env()
        try:
            with (
                engine.connect().execution_options(
                    isolation_level="REPEATABLE READ"
                ) as conn,
                conn.begin(),
            ):
                if receipt is None:
                    conn.exec_driver_sql("SET TRANSACTION READ ONLY")
                now = ensure_utc(datetime.now(UTC))
                result = preview_threshold_events(conn, request, manifest, now)
                if receipt is not None:
                    result = publish_threshold_events(conn, result, receipt, now)
        finally:
            engine.dispose()
        sys.stdout.write(canonical_content(result, dataclass_values=True) + "\n")
    except (OSError, ValueError, SapphireError) as exc:
        log.error("threshold_preview_failed", error=str(exc))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
