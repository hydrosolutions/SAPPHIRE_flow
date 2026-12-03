# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Literal
from uuid import UUID, uuid4

import polars as pl
import sqlalchemy as sa
import structlog
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import insert as pg_insert

from sapphire_flow.db.metadata import hindcast_forecasts, hindcast_values
from sapphire_flow.exceptions import StoreError
from sapphire_flow.store._helpers import utc_from_row
from sapphire_flow.store.forecast_period_codec import parse_forecast_period
from sapphire_flow.store.hindcast_period_codec import (
    parse_source_periods,
    source_periods_content,
)
from sapphire_flow.store.provisional_hindcast_codec import parse_provisional_hindcast
from sapphire_flow.types.domain import QcFlag
from sapphire_flow.types.ensemble import ForecastEnsemble
from sapphire_flow.types.enums import EnsembleRepresentation, ForcingType, QcStatus
from sapphire_flow.types.forecast import HindcastForecast
from sapphire_flow.types.hindcast_inputs import HistoricalAvailabilityPolicy
from sapphire_flow.types.ids import ArtifactId, HindcastForecastId, ModelId, StationId
from sapphire_flow.types.provisional_hindcast import (
    ProvisionalHindcastEvidence,
    ProvisionalHindcastSummary,
)
from sapphire_flow.types.skill_evaluation import (
    EvaluationInputPurpose,
    EvaluationKnowledge,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from contextlib import AbstractContextManager as ContextManager

    from sapphire_flow.types.datetime import UtcDatetime

log = structlog.get_logger(__name__)


class PgHindcastStore:
    def __init__(
        self,
        conn: sa.Connection,
        *,
        transaction_factory: Callable[[], ContextManager[sa.Connection]] | None = None,
    ) -> None:
        self._conn = conn
        self._begin = (
            transaction_factory
            if transaction_factory is not None
            else conn.engine.begin
        )

    def store_hindcast(self, hindcast: HindcastForecast) -> HindcastForecastId:
        if isinstance(hindcast.provisional_evidence, ProvisionalHindcastSummary):
            raise StoreError("cannot store projected hindcast evidence")
        ens = hindcast.ensemble
        df = ens.values
        if df.is_empty():
            raise ValueError("cannot store hindcast with empty ensemble")
        period = (
            ens.period_definition.content if ens.period_definition is not None else None
        )
        sources = (
            source_periods_content(hindcast.source_periods)
            if hindcast.source_periods
            else None
        )
        policy = (
            hindcast.input_availability_policy.value
            if hindcast.input_availability_policy is not None
            else None
        )
        supplied = (period is not None, sources is not None, policy is not None)
        if any(supplied) and not all(supplied):
            raise StoreError(
                "declared hindcasts require source periods and availability policy"
            )
        if period is not None and any(
            (value - hindcast.hindcast_step) % timedelta(hours=1)
            for value in df["valid_time"].unique().to_list()
        ):
            raise StoreError(
                "declared hindcast lead must be an integral number of hours"
            )

        is_members = ens.representation == EnsembleRepresentation.MEMBERS
        hindcast_step_dt = hindcast.hindcast_step
        qc_flags_json = [
            {
                "rule_id": f.rule_id,
                "rule_version": f.rule_version,
                "status": f.status.value,
                "detail": f.detail,
            }
            for f in hindcast.qc_flags
        ]

        with self._begin() as txn:
            header_id = txn.execute(
                pg_insert(hindcast_forecasts)
                .values(
                    id=hindcast.id,
                    station_id=hindcast.station_id,
                    model_id=hindcast.model_id,
                    model_artifact_id=hindcast.model_artifact_id,
                    hindcast_step=hindcast.hindcast_step,
                    forcing_type=hindcast.forcing_type.value,
                    representation=hindcast.representation.value,
                    hindcast_run_id=hindcast.hindcast_run_id,
                    parameter=hindcast.ensemble.parameter,
                    units=hindcast.ensemble.units,
                    created_at=hindcast.created_at,
                    qc_status=hindcast.qc_status.value,
                    qc_flags=qc_flags_json,
                    # Plan 228 review fixer round: the ensemble's own
                    # authoritative time_step, not inferred from valid_time
                    # gaps on read (which defaulted to a hardcoded 1 hour for
                    # a horizon-1 hindcast — silently wrong for a horizon-1
                    # DAILY model).
                    time_step_seconds=int(ens.time_step.total_seconds()),
                    period_definition=period,
                    source_periods=sources,
                    input_availability_policy=policy,
                    input_purpose=hindcast.input_purpose.value,
                    provisional_evidence=hindcast.provisional_evidence.content
                    if hindcast.provisional_evidence is not None
                    else None,
                )
                .on_conflict_do_update(
                    index_elements=[
                        "station_id",
                        "model_id",
                        "hindcast_step",
                        "parameter",
                        "hindcast_run_id",
                        "forcing_type",
                    ],
                    set_={
                        # created_at is NOT overwritten: it records first-storage
                        # time and stays tied to the surviving header on replace.
                        "model_artifact_id": hindcast.model_artifact_id,
                        "units": hindcast.ensemble.units,
                        "representation": hindcast.representation.value,
                        "qc_status": hindcast.qc_status.value,
                        "qc_flags": qc_flags_json,
                        "time_step_seconds": int(ens.time_step.total_seconds()),
                    },
                    where=sa.and_(
                        hindcast_forecasts.c.input_purpose
                        == hindcast.input_purpose.value,
                        hindcast_forecasts.c.provisional_evidence.is_not_distinct_from(
                            hindcast.provisional_evidence.content
                            if hindcast.provisional_evidence is not None
                            else None
                        ),
                        hindcast_forecasts.c.period_definition.is_not_distinct_from(
                            sa.bindparam(
                                "expected_period",
                                period,
                                type_=hindcast_forecasts.c.period_definition.type,
                            )
                        ),
                        hindcast_forecasts.c.source_periods.is_not_distinct_from(
                            sa.bindparam(
                                "expected_sources",
                                sources,
                                type_=hindcast_forecasts.c.source_periods.type,
                            )
                        ),
                        hindcast_forecasts.c.input_availability_policy.is_not_distinct_from(
                            policy
                        ),
                    ),
                )
                .returning(hindcast_forecasts.c.id)
            ).scalar_one_or_none()
            if header_id is None:
                raise StoreError(
                    "hindcast run identity cannot change period "
                    "or availability contract"
                )

            # Full-replace the value payload keyed to the row actually in the DB.
            # On a clean insert the DELETE is a harmless no-op.
            txn.execute(
                sa.delete(hindcast_values).where(
                    hindcast_values.c.hindcast_forecast_id == header_id
                )
            )

            # Build rows inside the txn, keyed to header_id (NOT hindcast.id).
            rows = [
                {
                    "id": uuid4(),
                    "hindcast_forecast_id": header_id,
                    "hindcast_step": hindcast_step_dt,
                    "valid_time": row["valid_time"],
                    "lead_time_hours": int(
                        (row["valid_time"] - hindcast_step_dt).total_seconds() // 3600
                    ),
                    "member_id": row["member_id"] if is_members else None,
                    "quantile": None if is_members else row["quantile"],
                    "value": row["value"],
                }
                for row in df.to_dicts()
            ]
            if rows:
                txn.execute(sa.insert(hindcast_values), rows)

        return header_id

    def fetch_hindcasts(
        self,
        station_id: StationId,
        model_id: ModelId,
        start: UtcDatetime,
        end: UtcDatetime,
        forcing_type: ForcingType | None = None,
        hindcast_run_id: UUID | None = None,
        parameter: str | None = None,
        input_purpose: EvaluationInputPurpose = EvaluationInputPurpose.ORDINARY,
        evidence_read: Literal["full", "summary"] = "full",
    ) -> list[HindcastForecast]:
        q = sa.select(hindcast_forecasts).where(
            sa.and_(
                hindcast_forecasts.c.station_id == station_id,
                hindcast_forecasts.c.model_id == model_id,
                hindcast_forecasts.c.input_purpose == input_purpose.value,
                hindcast_forecasts.c.hindcast_step >= start,
                hindcast_forecasts.c.hindcast_step < end,
            )
        )
        if forcing_type is not None:
            q = q.where(hindcast_forecasts.c.forcing_type == forcing_type.value)
        if hindcast_run_id is not None:
            q = q.where(hindcast_forecasts.c.hindcast_run_id == hindcast_run_id)
        if parameter is not None:
            q = q.where(hindcast_forecasts.c.parameter == parameter)

        if evidence_read == "summary":
            evidence = hindcast_forecasts.c.provisional_evidence
            payload = sa.cast(evidence, JSONB)
            q = q.with_only_columns(
                *(
                    column
                    for column in hindcast_forecasts.c
                    if column.name != "provisional_evidence"
                ),
                sa.func.encode(
                    sa.func.sha256(sa.func.convert_to(evidence, "UTF8")), "hex"
                ).label("provisional_digest"),
                payload["knowledge"].astext.label("provisional_knowledge"),
                payload["source_availability"].astext.label(
                    "provisional_source_availability"
                ),
            )
        header_rows = self._conn.execute(q).mappings().all()
        if not header_rows:
            return []

        forecast_ids = [row["id"] for row in header_rows]
        vq = sa.select(hindcast_values).where(
            hindcast_values.c.hindcast_forecast_id.in_(forecast_ids)
        )
        value_rows = self._conn.execute(vq).mappings().all()

        values_by_id: dict[UUID, list[dict]] = {}
        for row in value_rows:
            fid = row["hindcast_forecast_id"]
            values_by_id.setdefault(fid, []).append(dict(row))

        result = []
        for header in header_rows:
            fid = header["id"]
            rows_for_id = values_by_id.get(fid, [])
            if not rows_for_id:
                # Independent-review fixer round (blocker): a header with
                # zero value rows is data CORRUPTION (a crashed write, or
                # an out-of-band delete) — always true, but only
                # OBSERVABLE as a gap when the caller asked for a SPECIFIC
                # `hindcast_run_id`. An unscoped fetch cannot tell "this
                # step legitimately has no hindcast" from "this step's
                # hindcast was silently dropped here", so it keeps logging
                # and skipping; a caller that named an exact run gets a
                # loud failure instead of a quietly incomplete result the
                # completeness gate (`flows.compute_skills`) never sees,
                # since this drop happens upstream of every cohort/rejected
                # -count accounting there.
                if hindcast_run_id is not None:
                    raise StoreError(
                        f"hindcast_forecasts row {fid} for station "
                        f"{station_id}, model {model_id}, run "
                        f"{hindcast_run_id} has no hindcast_values rows — "
                        "an orphan header cannot be silently excluded from "
                        "a run-scoped fetch."
                    )
                log.warning(
                    "hindcast.orphan_header_skipped",
                    hindcast_forecast_id=fid,
                    station_id=station_id,
                )
                continue
            ensemble = _reconstruct_ensemble(header, rows_for_id, station_id)
            result.append(
                HindcastForecast(
                    id=HindcastForecastId(fid),
                    station_id=StationId(header["station_id"]),
                    model_id=ModelId(header["model_id"]),
                    model_artifact_id=ArtifactId(header["model_artifact_id"]),
                    hindcast_step=utc_from_row(header["hindcast_step"]),
                    forcing_type=ForcingType(header["forcing_type"]),
                    representation=EnsembleRepresentation(header["representation"]),
                    hindcast_run_id=UUID(str(header["hindcast_run_id"])),
                    ensemble=ensemble,
                    input_purpose=EvaluationInputPurpose(header["input_purpose"]),
                    provisional_evidence=_provisional_evidence_from_row(header),
                    source_periods=parse_source_periods(header.get("source_periods")),
                    input_availability_policy=HistoricalAvailabilityPolicy(
                        header["input_availability_policy"]
                    )
                    if header.get("input_availability_policy") is not None
                    else None,
                    created_at=utc_from_row(header["created_at"]),
                    qc_status=QcStatus(header["qc_status"]),
                    qc_flags=tuple(
                        QcFlag(
                            rule_id=f["rule_id"],
                            rule_version=f["rule_version"],
                            status=QcStatus(f["status"]),
                            detail=f.get("detail"),
                        )
                        for f in (header["qc_flags"] or [])
                    ),
                )
            )
        return result

    def fetch_hindcasts_by_station(
        self,
        station_id: StationId,
        parameter: str,
        period_start: UtcDatetime,
        period_end: UtcDatetime,
        hindcast_run_ids: dict[ModelId, UUID] | None = None,
    ) -> dict[ModelId, list[HindcastForecast]]:
        """Plan 235 T3: `hindcast_run_ids` scopes each combined model to ONE
        of its own hindcast runs (models are combined pairwise, each on its
        own schedule — a single shared run id cannot express that). Omitting
        it (`None`) fetches every run in the window, unscoped — the defect
        the plan's "trap for Plan 226" section names: a recompute that omits
        per-model run ids can publish both an old and a newly-anchored
        cohort inside one generation. `compute_combined_skills_task`
        requires it.

        Fixer round (blocker): an explicitly EMPTY mapping (`{}`) must NOT
        be treated the same as omitting the argument. `if hindcast_run_ids:`
        is falsy for both `None` and `{}`, so a caller that is REQUIRED to
        pass a mapping (per T3) but passes an empty one used to silently
        fall through to the unscoped, un-filtered fetch this parameter
        exists to prevent — mixing anchored and unanchored cohorts under
        one generation exactly like the omitted-argument case. An empty
        mapping names zero models, so it can only ever match zero rows.
        """
        if hindcast_run_ids is not None and not hindcast_run_ids:
            return {}
        q = sa.select(hindcast_forecasts).where(
            sa.and_(
                hindcast_forecasts.c.station_id == station_id,
                hindcast_forecasts.c.parameter == parameter,
                hindcast_forecasts.c.input_purpose
                == EvaluationInputPurpose.ORDINARY.value,
                hindcast_forecasts.c.hindcast_step >= period_start,
                hindcast_forecasts.c.hindcast_step < period_end,
            )
        )
        if hindcast_run_ids is not None:
            q = q.where(
                sa.or_(
                    *(
                        sa.and_(
                            hindcast_forecasts.c.model_id == model_id,
                            hindcast_forecasts.c.hindcast_run_id == run_id,
                        )
                        for model_id, run_id in hindcast_run_ids.items()
                    )
                )
            )
        header_rows = self._conn.execute(q).mappings().all()
        if not header_rows:
            return {}

        forecast_ids = [row["id"] for row in header_rows]
        vq = sa.select(hindcast_values).where(
            hindcast_values.c.hindcast_forecast_id.in_(forecast_ids)
        )
        value_rows = self._conn.execute(vq).mappings().all()

        values_by_id: dict[UUID, list[dict]] = {}
        for row in value_rows:
            fid = row["hindcast_forecast_id"]
            values_by_id.setdefault(fid, []).append(dict(row))

        result: dict[ModelId, list[HindcastForecast]] = {}
        for header in header_rows:
            fid = header["id"]
            rows_for_id = values_by_id.get(fid, [])
            if not rows_for_id:
                # Independent-review fixer round (blocker): see the
                # identical note in `fetch_hindcasts` — an orphan header
                # silently dropped here happens BEFORE any caller's
                # rejected-hindcast completeness accounting can see it, so
                # a run-scoped request (a real `hindcast_run_ids` mapping,
                # required by every production caller of this method per
                # T3) must fail loudly rather than quietly under-report.
                if hindcast_run_ids is not None:
                    raise StoreError(
                        f"hindcast_forecasts row {fid} for station "
                        f"{station_id}, model {header['model_id']}, run "
                        f"{header['hindcast_run_id']} has no "
                        "hindcast_values rows — an orphan header cannot be "
                        "silently excluded from a run-scoped fetch."
                    )
                log.warning(
                    "hindcast.orphan_header_skipped",
                    hindcast_forecast_id=fid,
                    station_id=station_id,
                )
                continue
            ensemble = _reconstruct_ensemble(header, rows_for_id, station_id)
            hindcast = HindcastForecast(
                id=HindcastForecastId(fid),
                station_id=StationId(header["station_id"]),
                model_id=ModelId(header["model_id"]),
                model_artifact_id=ArtifactId(header["model_artifact_id"]),
                hindcast_step=utc_from_row(header["hindcast_step"]),
                forcing_type=ForcingType(header["forcing_type"]),
                representation=EnsembleRepresentation(header["representation"]),
                hindcast_run_id=UUID(str(header["hindcast_run_id"])),
                ensemble=ensemble,
                input_purpose=EvaluationInputPurpose(header["input_purpose"]),
                provisional_evidence=parse_provisional_hindcast(
                    header["provisional_evidence"]
                ),
                source_periods=parse_source_periods(header.get("source_periods")),
                input_availability_policy=HistoricalAvailabilityPolicy(
                    header["input_availability_policy"]
                )
                if header.get("input_availability_policy") is not None
                else None,
                created_at=utc_from_row(header["created_at"]),
                qc_status=QcStatus(header["qc_status"]),
                qc_flags=tuple(
                    QcFlag(
                        rule_id=f["rule_id"],
                        rule_version=f["rule_version"],
                        status=QcStatus(f["status"]),
                        detail=f.get("detail"),
                    )
                    for f in (header["qc_flags"] or [])
                ),
            )
            model_id = ModelId(header["model_id"])
            result.setdefault(model_id, []).append(hindcast)
        return result


def _provisional_evidence_from_row(
    header: sa.engine.row.RowMapping,
) -> ProvisionalHindcastEvidence | ProvisionalHindcastSummary | None:
    if "provisional_digest" not in header:
        return parse_provisional_hindcast(header["provisional_evidence"])
    if header["provisional_digest"] is None:
        return None
    return ProvisionalHindcastSummary(
        station_id=StationId(header["station_id"]),
        issue_time=utc_from_row(header["hindcast_step"]),
        knowledge=EvaluationKnowledge(header["provisional_knowledge"]),
        source_availability=HistoricalAvailabilityPolicy(
            header["provisional_source_availability"]
        ),
        fingerprint=header["provisional_digest"],
    )


def _reconstruct_ensemble(
    header: sa.engine.row.RowMapping,
    rows: list[dict],
    station_id: StationId,
) -> ForecastEnsemble:
    representation = EnsembleRepresentation(header["representation"])
    issued_at = utc_from_row(header["hindcast_step"])
    parameter = header["parameter"]
    units = header["units"]

    if not rows:
        raise ValueError(
            f"No hindcast_values rows for hindcast_forecast_id={header['id']}"
        )

    df = pl.DataFrame(
        {
            "valid_time": [
                datetime.fromtimestamp(
                    r["valid_time"].timestamp()
                    if hasattr(r["valid_time"], "timestamp")
                    else r["valid_time"].replace(tzinfo=UTC).timestamp(),
                    tz=UTC,
                )
                for r in rows
            ],
            **(
                {"member_id": [r["member_id"] for r in rows]}
                if representation == EnsembleRepresentation.MEMBERS
                else {"quantile": [r["quantile"] for r in rows]}
            ),
            "value": [r["value"] for r in rows],
        }
    ).with_columns(pl.col("valid_time").cast(pl.Datetime("us", "UTC")))

    if representation == EnsembleRepresentation.MEMBERS:
        df = df.with_columns(pl.col("member_id").cast(pl.Int32))

    # Plan 228 review fixer round: `time_step_seconds` is the ensemble's own
    # authoritative value, persisted at write time — NOT inferred from the
    # gap between stored `valid_time`s. The old inference defaulted to a
    # hardcoded 1 hour whenever a hindcast has a single lead step (the
    # normal shape for any horizon-1 model), which was silently wrong for a
    # horizon-1 DAILY model (true time_step 1 day, not 1 hour).
    time_step = timedelta(seconds=header["time_step_seconds"])

    if representation == EnsembleRepresentation.MEMBERS:
        return ForecastEnsemble.from_members(
            station_id=station_id,
            issued_at=issued_at,
            parameter=parameter,
            units=units,
            time_step=time_step,
            values=df,
            period_definition=parse_forecast_period(header.get("period_definition")),
        )
    return ForecastEnsemble.from_quantiles(
        station_id=station_id,
        issued_at=issued_at,
        parameter=parameter,
        units=units,
        time_step=time_step,
        values=df,
        period_definition=parse_forecast_period(header.get("period_definition")),
    )
