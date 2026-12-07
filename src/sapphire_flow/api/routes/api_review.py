"""Station-scoped reviewer QC, stored skill and scored-artifact discovery."""

from __future__ import annotations

import math
from datetime import datetime
from typing import TYPE_CHECKING, Annotated, Any
from uuid import UUID

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import Field

from sapphire_flow.api.deps import get_connection, get_observation_clock, get_stores
from sapphire_flow.api.rated_threshold_skills import RatedThresholdEvaluationResponse
from sapphire_flow.api.schemas import (
    ForecastQcRuleResponse,
    ForecastQcRuleSetResponse,
    ObservationQcRuleResponse,
    ObservationQcRuleSetResponse,
    QcRulesResponse,
    QcRulesUnion,
    SkillRowResponse,
    StationObservationQcRuleResponse,
    StationObservationQcRuleSetResponse,
    StationQcRulesResponse,
    StationSkillResponse,
)
from sapphire_flow.api.security import (
    Principal,
    ensure_station_in_scope,
    require_reviewer,
)
from sapphire_flow.api.skill_diagrams import (
    StationSkillDiagramsResponse,
    encode_diagram_response,
    read_skill_diagrams,
)
from sapphire_flow.api.skill_options import (
    StationSkillOptionsResponse,
    read_skill_options,
)
from sapphire_flow.config.forecast_qc_rules import resolve_forecast_qc_rules
from sapphire_flow.config.qc_rules import resolve_qc_rules
from sapphire_flow.services._qc_helpers import merge_thresholds
from sapphire_flow.services.forecast_qc import FORECAST_QC_SEVERITY
from sapphire_flow.services.qc import OBSERVATION_QC_SEVERITY
from sapphire_flow.services.qc_datum import obs_skipped_rules
from sapphire_flow.services.skill_read import (
    fetch_station_skill_rows,
    forecast_lab_stores_from_dict,
)
from sapphire_flow.services.station_qc_overrides import (
    is_ingest_station_judged,
    resolve_configured_station_qc,
)
from sapphire_flow.store.skill_period_codec import SkillPeriodPayload
from sapphire_flow.store.threshold_event_codec import ThresholdEventEvaluationResponse
from sapphire_flow.store.threshold_skill_codec import (
    encode_threshold_context,
    parse_threshold_context_payload,
)
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.domain import ForecastParameter  # noqa: TC001 -- FastAPI
from sapphire_flow.types.ids import ArtifactId, ModelId, StationId
from sapphire_flow.types.skill import SkillBreakdown

if TYPE_CHECKING:
    from sapphire_flow.types.domain import (
        ForecastQcRuleParams,
        ForecastQcRuleSet,
        QcRuleParams,
        QcRuleSet,
        StationQcOverride,
    )
    from sapphire_flow.types.station import StationConfig

router = APIRouter(prefix="/api/v1", tags=["api-review"])


@router.get(
    "/stations/{station_id}/skill-generations/{generation_id}/threshold-context",
    response_model=RatedThresholdEvaluationResponse | ThresholdEventEvaluationResponse,
)
def get_rated_threshold_context(
    station_id: str,
    generation_id: UUID,
    principal: Principal = Depends(require_reviewer),
    conn: sa.Connection = Depends(get_connection),
) -> Response:
    from sapphire_flow.api.rated_threshold_skills import evaluation_response
    from sapphire_flow.db.metadata import skill_generations
    from sapphire_flow.store.rated_threshold_codec import parse_rated_evaluation

    sid = _parse_station_id(station_id)
    ensure_station_in_scope(principal, sid)
    raw = conn.execute(
        sa.select(skill_generations.c.threshold_evaluation_manifest).where(
            skill_generations.c.id == generation_id,
            skill_generations.c.station_id == sid,
        )
    ).scalar_one_or_none()
    if raw is None:
        raise HTTPException(
            status_code=404, detail="Rated threshold evaluation not found"
        )
    payload = (
        ThresholdEventEvaluationResponse.model_validate(
            raw | {"generation_id": generation_id}
        )
        if raw.get("schema_version") == 3
        else evaluation_response(generation_id, parse_rated_evaluation(raw))
    )
    content = payload.model_dump_json().encode()
    if len(content) > 4 * 1024 * 1024:
        raise HTTPException(
            status_code=413, detail="Rated threshold context exceeds response limit"
        )
    return Response(
        content=content,
        media_type="application/json",
        headers={"Cache-Control": "no-store"},
    )


@router.get(
    "/stations/{station_id}/skill-diagrams", response_model=StationSkillDiagramsResponse
)
def get_station_skill_diagrams(
    station_id: str,
    model_id: str = Query(min_length=1),
    artifact_id: UUID = Query(),
    lead_hours: list[Annotated[int, Field(ge=-24, le=2147483647)]] = Query(
        min_length=1, max_length=16
    ),
    threshold_level: list[Annotated[str, Field(min_length=1, max_length=64)]]
    | None = Query(None, min_length=1, max_length=8),
    include_rank_histograms: bool = False,
    evaluation_key: Annotated[str | None, Query(pattern=r"^[0-9a-f]{64}$")] = None,
    parameter: ForecastParameter = "discharge",
    stores: dict[str, Any] = Depends(get_stores),
    principal: Principal = Depends(require_reviewer),
    conn: sa.Connection = Depends(get_connection),
    now: datetime = Depends(get_observation_clock),
) -> Response:
    sid = _parse_station_id(station_id)
    ensure_station_in_scope(principal, sid)
    if stores["station_store"].fetch_station(sid) is None:
        raise HTTPException(status_code=404, detail="Station not found")
    if threshold_level is None and not include_rank_histograms:
        raise HTTPException(
            status_code=422,
            detail="Select a threshold level or include rank histograms.",
        )
    conn.execute(sa.text("SET LOCAL jit = off"))
    result = read_skill_diagrams(
        conn,
        forecast_lab_stores_from_dict(stores),
        station_id=sid,
        model_id=ModelId(model_id),
        artifact_id=ArtifactId(artifact_id),
        lead_hours=tuple(sorted(set(lead_hours))),
        threshold_levels=tuple(sorted(set(threshold_level or ()))),
        include_rank_histograms=include_rank_histograms,
        now=ensure_utc(now),
        evaluation_key=evaluation_key,
        parameter=parameter,
    )
    return Response(
        content=encode_diagram_response(result), media_type="application/json"
    )


@router.get(
    "/stations/{station_id}/skill-options", response_model=StationSkillOptionsResponse
)
def get_station_skill_options(
    station_id: str,
    model_id: str | None = Query(None),
    include_evaluations: bool = False,
    parameter: ForecastParameter = "discharge",
    stores: dict[str, Any] = Depends(get_stores),
    principal: Principal = Depends(require_reviewer),
    conn: sa.Connection = Depends(get_connection),
    now: datetime = Depends(get_observation_clock),
) -> StationSkillOptionsResponse:
    sid = _parse_station_id(station_id)
    ensure_station_in_scope(principal, sid)
    if stores["station_store"].fetch_station(sid) is None:
        raise HTTPException(status_code=404, detail="Station not found")
    conn.execute(sa.text("SET LOCAL jit = off"))
    return read_skill_options(
        conn,
        forecast_lab_stores_from_dict(stores),
        station_id=sid,
        now=ensure_utc(now),
        model_id=ModelId(model_id) if model_id is not None else None,
        include_evaluations=include_evaluations,
        parameter=parameter,
    )


def _parse_station_id(value: str) -> StationId:
    """Plan 402 T1/T2: 400 on a malformed id — unlike the existing
    `/stations/{id}` family (`api/routes/api_stations.py`), which still
    raises an unguarded `StationId(UUID(value))` -> 500 (noted on the
    consumer page, not changed here)."""
    try:
        return StationId(UUID(value))
    except ValueError as exc:
        raise HTTPException(
            status_code=400, detail=f"Invalid station_id: {value}"
        ) from exc


def _serve_thresholds(thresholds: dict[str, float]) -> dict[str, float | None]:
    return {
        name: (value if math.isfinite(value) else None)
        for name, value in thresholds.items()
    }


def _to_observation_rule_response(rule: QcRuleParams) -> ObservationQcRuleResponse:
    return ObservationQcRuleResponse(
        rule_id=rule.rule_id,
        rule_version=rule.rule_version,
        parameter=rule.parameter,
        time_step_seconds=int(rule.time_step.total_seconds()),
        network=rule.network,
        severity=OBSERVATION_QC_SEVERITY[rule.rule_id].value,  # type: ignore[arg-type]
        thresholds=_serve_thresholds(rule.thresholds),
    )


def _to_forecast_rule_response(rule: ForecastQcRuleParams) -> ForecastQcRuleResponse:
    return ForecastQcRuleResponse(
        rule_id=rule.rule_id,
        rule_version=rule.rule_version,
        parameter=rule.parameter,
        time_step_seconds=int(rule.time_step.total_seconds()),
        severity=FORECAST_QC_SEVERITY[rule.rule_id].value,  # type: ignore[arg-type]
        thresholds=_serve_thresholds(rule.thresholds),
    )


def _build_observation_rule_set(
    rule_set: QcRuleSet, source: str
) -> ObservationQcRuleSetResponse:
    return ObservationQcRuleSetResponse(
        version=rule_set.version,
        source=source,  # type: ignore[arg-type]
        rules=[_to_observation_rule_response(r) for r in rule_set.rules],
    )


def _build_forecast_rule_set(
    rule_set: ForecastQcRuleSet, source: str
) -> ForecastQcRuleSetResponse:
    return ForecastQcRuleSetResponse(
        version=rule_set.version,
        source=source,  # type: ignore[arg-type]
        rules=[_to_forecast_rule_response(r) for r in rule_set.rules],
    )


def _station_selected_rules(rule_set: QcRuleSet, *, network: str) -> list[QcRuleParams]:
    """The rules `QcRuleSet.rules_for` selects for EVERY distinct
    `(parameter, time_step)` pair the set declares, listed in the set's own
    config order (D15) — reuses `rules_for`, never a second copy of the
    replacement logic."""
    order_index = {id(rule): i for i, rule in enumerate(rule_set.rules)}
    pairs = dict.fromkeys((r.parameter, r.time_step) for r in rule_set.rules)
    selected: list[QcRuleParams] = []
    for parameter, time_step in pairs:
        selected.extend(rule_set.rules_for(parameter, time_step, network=network))
    selected.sort(key=lambda r: order_index[id(r)])
    return selected


def _build_station_observation_rule_set(
    rule_set: QcRuleSet,
    source: str,
    *,
    station: StationConfig,
    overrides: list[StationQcOverride],
) -> StationObservationQcRuleSetResponse:
    rows: list[StationObservationQcRuleResponse] = []
    for rule in _station_selected_rules(rule_set, network=station.network):
        merged = merge_thresholds(
            rule.thresholds,
            overrides,
            station.id,
            rule.rule_id,
            rule.parameter,
            rule.time_step,
        )
        station_names = sorted(
            {
                name
                for o in overrides
                if o.station_id == station.id
                and o.rule_id == rule.rule_id
                and o.parameter == rule.parameter
                and o.time_step == rule.time_step
                for name, value in o.thresholds.items()
                if value is not None
            }
        )
        skipped = (
            "no_datum"
            if rule.rule_id
            in obs_skipped_rules(rule.parameter, station.water_level_datum_masl)
            else None
        )
        rows.append(
            StationObservationQcRuleResponse(
                rule_id=rule.rule_id,
                rule_version=rule.rule_version,
                parameter=rule.parameter,
                time_step_seconds=int(rule.time_step.total_seconds()),
                network=rule.network,
                severity=OBSERVATION_QC_SEVERITY[rule.rule_id].value,  # type: ignore[arg-type]
                thresholds=_serve_thresholds(merged),
                station_thresholds=station_names,
                skipped=skipped,  # type: ignore[arg-type]
            )
        )
    return StationObservationQcRuleSetResponse(
        version=rule_set.version,
        source=source,  # type: ignore[arg-type]
        rules=rows,
    )


@router.get("/qc/rules", response_model=QcRulesUnion)
def get_qc_rules(
    station_id: str | None = Query(None),
    stores: dict[str, Any] = Depends(get_stores),
    principal: Principal = Depends(require_reviewer),
) -> QcRulesResponse | StationQcRulesResponse:
    observation_rule_set, observation_source = resolve_qc_rules()
    forecast_rule_set, forecast_source = resolve_forecast_qc_rules()

    if station_id is None:
        return QcRulesResponse(
            scope="deployment",
            observation=_build_observation_rule_set(
                observation_rule_set, observation_source
            ),
            forecast=_build_forecast_rule_set(forecast_rule_set, forecast_source),
        )

    sid = _parse_station_id(station_id)
    ensure_station_in_scope(principal, sid)
    station = stores["station_store"].fetch_station(sid)
    if station is None:
        raise HTTPException(status_code=404, detail="Station not found")

    all_stations = stores["station_store"].fetch_all_stations()
    outcome = resolve_configured_station_qc(
        all_stations, observation_rule_set, stores["tenant_store"]
    )
    station_overrides = [o for o in outcome.overrides if o.station_id == sid]

    return StationQcRulesResponse(
        scope="station",
        station_id=str(sid),
        station_qc="judged" if is_ingest_station_judged(station) else "not_judged",
        water_level_datum_masl=station.water_level_datum_masl,
        observation=_build_station_observation_rule_set(
            observation_rule_set,
            observation_source,
            station=station,
            overrides=station_overrides,
        ),
        forecast=_build_forecast_rule_set(forecast_rule_set, forecast_source),
    )


@router.get("/stations/{station_id}/skill", response_model=StationSkillResponse)
def get_station_skill(
    station_id: str,
    model_id: str | None = Query(None),
    artifact_id: UUID | None = Query(None),
    breakdown: SkillBreakdown = Query(
        SkillBreakdown.ALL,
        description=(
            "Select stored overall, season-only, flow-regime-only or joint rows; "
            "all preserves the complete response. No scores are recomputed."
        ),
    ),
    evaluation_key: Annotated[str | None, Query(pattern=r"^[0-9a-f]{64}$")] = None,
    parameter: ForecastParameter = "discharge",
    stores: dict[str, Any] = Depends(get_stores),
    conn: sa.Connection = Depends(get_connection),
    principal: Principal = Depends(require_reviewer),
    now: datetime = Depends(get_observation_clock),
) -> StationSkillResponse:
    if evaluation_key is not None and (model_id is None or artifact_id is None):
        raise HTTPException(
            status_code=422,
            detail="Bounded evaluation requires model_id and artifact_id",
        )
    sid = _parse_station_id(station_id)
    ensure_station_in_scope(principal, sid)
    station = stores["station_store"].fetch_station(sid)
    if station is None:
        raise HTTPException(status_code=404, detail="Station not found")

    # The stores share this request transaction; the setting resets on exit.
    conn.execute(sa.text("SET LOCAL jit = off"))
    rows = fetch_station_skill_rows(
        forecast_lab_stores_from_dict(stores),
        stores["artifact_store"],
        stores["skill_store"],
        station_id=sid,
        now=ensure_utc(now),
        model_id=ModelId(model_id) if model_id is not None else None,
        requested_artifact_id=ArtifactId(artifact_id)
        if artifact_id is not None
        else None,
        breakdown=breakdown,
        evaluation_key=evaluation_key,
        parameter=parameter,
    )
    return StationSkillResponse(
        station_id=str(sid),
        selection="explicit_artifact"
        if artifact_id is not None
        else "latest_generation_on_forecast_artifact",
        rows=[
            SkillRowResponse(
                model_id=str(r.model_id),
                model_artifact_id=str(r.model_artifact_id),
                generation_id=str(r.generation_id) if r.generation_id else None,
                skill_source=r.skill_source.value,  # type: ignore[arg-type]
                forcing_type=r.forcing_type.value if r.forcing_type else None,  # type: ignore[arg-type]
                computation_version=r.computation_version,
                time_step_seconds=r.time_step_seconds,
                phase_offset_seconds=r.phase_offset_seconds,
                eval_period_start=r.eval_period_start,
                eval_period_end=r.eval_period_end,
                training_period_start=r.training_period_start,
                training_period_end=r.training_period_end,
                evaluated_on=r.evaluated_on,
                lead_time_hours=r.lead_time_hours,
                season=r.season,
                flow_regime=r.flow_regime.value if r.flow_regime else None,  # type: ignore[arg-type]
                metric=r.metric,
                score=r.score if math.isfinite(r.score) else None,
                sample_size=r.sample_size,
                evaluation_context=SkillPeriodPayload.from_domain(r.evaluation_context),
                threshold_context=parse_threshold_context_payload(
                    encode_threshold_context(r.threshold_context)
                )
                if r.threshold_context is not None
                else None,
            )
            for r in rows
        ],
    )
