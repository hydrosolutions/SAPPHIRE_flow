# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false
from __future__ import annotations

import math
from datetime import timedelta
from typing import TYPE_CHECKING, Any, cast
from uuid import uuid4

import sqlalchemy as sa
import structlog
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import DBAPIError
from sqlalchemy.sql.selectable import LateralFromClause  # noqa: TC002

from sapphire_flow.db.metadata import observations as observations_table
from sapphire_flow.exceptions import DeliveryCollisionError
from sapphire_flow.services.observation_history import check_history_bounds
from sapphire_flow.store._helpers import utc_from_row, utc_or_none
from sapphire_flow.store.bafu_unit_read_filter import (
    latest_unit_read_predicate,
    unit_read_predicate,
)
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.dhm_delivery import RESTRICTED_DELIVERY_IDS
from sapphire_flow.types.domain import QcFlag
from sapphire_flow.types.enums import ObservationSource, QcStatus
from sapphire_flow.types.ids import ObservationId, RatingCurveId, StationId
from sapphire_flow.types.network_overview import (
    ObservationAvailability,
    OverviewObservation,
    OverviewObservations,
    OverviewObservationSlot,
    OverviewView,
    ProtectedObservationVisibility,
)
from sapphire_flow.types.observation import (
    Observation,
    RawObservation,
    RawObservationWriteResult,
)
from sapphire_flow.types.observation_history import (
    HistoryRead,
    HistoryReading,
    HistoryReadTimeoutError,
)
from sapphire_flow.types.observation_read import (
    ObservationReadPurpose,
    ObservationWindowStart,
    QcContextRequirement,
    QcContextWindow,
    QcReadToken,
)
from sapphire_flow.types.station_readiness import ObservationSummaryRow

if TYPE_CHECKING:
    from collections.abc import Collection

    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.native_capture import (
        CaptureQcWindow,
        CaptureRecoveryWindow,
    )

log = structlog.get_logger(__name__)

_RawObservationKey = tuple[StationId, object, str, object]
_OBSERVATION_NATURAL_KEY_COLUMNS = (
    observations_table.c.station_id,
    observations_table.c.timestamp,
    observations_table.c.parameter,
    observations_table.c.source,
)


def _qc_status_values(
    qc_status: QcStatus | Collection[QcStatus],
) -> list[str]:
    """Plan 316 T1: normalise the scalar-or-collection status filter.

    ⚠️ The scalar form is NOT legacy to be migrated — 105 call sites across
    `src/` and `tests/` pass a bare `QcStatus`, and the plan requires every one
    of them to keep working verbatim. Widening to a collection ONLY would turn
    a signature change into a fleet-wide edit.
    """
    if isinstance(qc_status, QcStatus):
        return [qc_status.value]
    return [s.value for s in qc_status]


class QcBatchIntegrityError(ValueError):
    pass


class PgObservationStore:
    def __init__(
        self,
        conn: sa.Connection,
        *,
        purpose: ObservationReadPurpose = ObservationReadPurpose.TRUSTED,
    ) -> None:
        if purpose not in tuple(ObservationReadPurpose):
            raise ValueError("observation read purpose must be typed")
        if purpose is ObservationReadPurpose.SOURCE_AUDIT:
            raise ValueError("SOURCE_AUDIT requires a restricted D2 capability")
        self._conn = conn
        self._purpose = purpose

    def qc_context_reader(self) -> PgObservationStore:
        return PgObservationStore(self._conn, purpose=ObservationReadPurpose.QC_CONTEXT)

    def _select_observations(self) -> sa.Select[Any]:
        return sa.select(observations_table)

    def _select_qc_window(self, window: QcContextWindow) -> sa.Select[Any]:
        context = sa.func.public.observation_qc_window(
            window.station_id,
            window.parameter,
            window.start,
            window.end,
            window.source.value if window.source is not None else None,
        ).table_valued(
            "observation_id",
            "state_sha256",
            "context_sha256",
            "qc_context_segment",
            "unit_governed",
            "qc_state_sha256",
            "cohort_size",
        )
        return (
            sa.select(observations_table, context)
            .join(context, context.c.observation_id == observations_table.c.id)
            .where(
                observations_table.c.station_id == window.station_id,
                observations_table.c.parameter == window.parameter,
                observations_table.c.timestamp >= window.start,
                observations_table.c.timestamp < window.end,
            )
            .order_by(observations_table.c.timestamp, observations_table.c.source)
        )

    def fetch_observation_by_id(
        self, observation_id: ObservationId
    ) -> Observation | None:
        # A single-target read is not a temporal group snapshot. Callers which
        # evaluate neighbours must use fetch_observations over their full window.
        row = (
            self._conn.execute(
                sa.select(observations_table).where(
                    observations_table.c.id == observation_id,
                    unit_read_predicate(observations_table, self._purpose),
                )
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            return None
        if self._purpose is ObservationReadPurpose.QC_CONTEXT:
            rows = self.fetch_observations(
                StationId(row["station_id"]),
                row["parameter"],
                utc_from_row(row["timestamp"]),
                utc_from_row(row["timestamp"] + timedelta(microseconds=1)),
                source=ObservationSource(row["source"]),
            )
            return next((obs for obs in rows if obs.id == observation_id), None)
        return _row_to_domain(row)

    def update_qc_if_current(
        self,
        observation: Observation,
        qc_status: QcStatus,
        qc_flags: list[QcFlag],
        qc_rule_version: str | None = None,
    ) -> bool:
        return self.update_qc_batch_if_current(
            [(observation, qc_status, qc_flags)], qc_rule_version
        )

    def update_qc_batch_if_current(
        self,
        updates: list[tuple[Observation, QcStatus, list[QcFlag]]],
        qc_rule_version: str | None = None,
    ) -> bool:
        if not updates:
            return True
        token = updates[0][0].qc_read_token
        if token is None or token.window is None:
            raise ValueError("conditional QC requires a bounded snapshot read token")
        for observation, _, _ in updates:
            current = observation.qc_read_token
            if (
                current is None
                or current.window != token.window
                or current.context_sha256 != token.context_sha256
            ):
                raise ValueError("conditional QC batch requires one shared snapshot")
        if len({obs.id for obs, _, _ in updates}) != len(updates):
            raise ValueError("conditional QC batch requires distinct targets")
        if any(
            obs.qc_read_token is None or obs.qc_read_token.qc_state_sha256 is None
            for obs, _, _ in updates
        ):
            raise ValueError("conditional QC requires prior QC state")
        window = token.window
        verdicts = [
            {
                "id": str(obs.id),
                "state_sha256": obs.qc_read_token.state_sha256,
                "qc_state_sha256": obs.qc_read_token.qc_state_sha256,
                "status": status.value,
                "flags": _serialize_flags(flags),
                "version": qc_rule_version,
            }
            for obs, status, flags in updates
            if obs.qc_read_token is not None
        ]
        try:
            return bool(
                self._conn.execute(
                    sa.select(
                        sa.func.public.observation_qc_batch_compare_and_set(
                            window.station_id,
                            window.parameter,
                            window.start,
                            window.end,
                            window.source.value if window.source is not None else None,
                            token.context_sha256,
                            sa.bindparam("verdicts", verdicts, type_=JSONB),
                        )
                    )
                ).scalar_one()
            )
        except DBAPIError as exc:
            if getattr(exc.orig, "sqlstate", None) == "PQC01":
                raise QcBatchIntegrityError("QC batch postcondition failed") from exc
            raise

    def fetch_delivery_observations(
        self, delivery_id: str, station_ids: list[StationId]
    ) -> list[Observation]:
        if not station_ids:
            return []
        if self._purpose is ObservationReadPurpose.QC_CONTEXT:
            raise ValueError("delivery QC requires an explicit bounded context window")
        rows = (
            self._conn.execute(
                self._select_observations()
                # Per-row trust check, as in the bounded readers: a flattened
                # EXISTS evaluates the whole security-barrier view (minutes to
                # hours on a deployment with a large observation history).
                .where(
                    sa.select(unit_read_predicate(observations_table, self._purpose))
                    .correlate(observations_table)
                    .scalar_subquery()
                )
                .where(observations_table.c.delivery_id == delivery_id)
                .where(observations_table.c.station_id.in_(station_ids))
                .order_by(
                    observations_table.c.station_id, observations_table.c.timestamp
                )
            )
            .mappings()
            .all()
        )
        return [_row_to_domain(row) for row in rows]

    def delete_delivery_observations(
        self, delivery_id: str, station_ids: list[StationId]
    ) -> int:
        if not station_ids:
            return 0
        result = self._conn.execute(
            sa.delete(observations_table)
            .where(observations_table.c.delivery_id == delivery_id)
            .where(observations_table.c.station_id.in_(station_ids))
        )
        return result.rowcount

    def store_observations(self, observations: list[Observation]) -> None:
        if not observations:
            return
        self._assert_delivery_collisions(
            [
                (
                    (obs.station_id, obs.timestamp, obs.parameter, obs.source.value),
                    obs.delivery_id,
                )
                for obs in observations
            ]
        )
        for obs in observations:
            stmt = (
                pg_insert(observations_table)
                .values(**_obs_to_values(obs))
                .on_conflict_do_update(
                    index_elements=_OBSERVATION_NATURAL_KEY_COLUMNS,
                    set_={
                        "value": obs.value,
                        "qc_status": obs.qc_status.value,
                        "qc_flags": _serialize_flags(obs.qc_flags),
                        "qc_rule_version": obs.qc_rule_version,
                        # A restated curve changes provenance without necessarily
                        # changing the value — refresh it too (Plan 035 Task 2).
                        "rating_curve_id": obs.rating_curve_id,
                        "rating_curve_correction_version": (
                            obs.rating_curve_correction_version
                        ),
                        "delivery_id": obs.delivery_id,
                    },
                    where=observations_table.c.delivery_id.is_not_distinct_from(
                        obs.delivery_id
                    ),
                )
                .returning(observations_table.c.id)
            )
            written_id = self._conn.execute(stmt).scalar_one_or_none()
            if written_id is None:
                raise DeliveryCollisionError(obs.station_id)

    _BATCH_SIZE = 5000  # same as PgHistoricalForcingStore; 11 cols × 5000 = 55K params

    def store_raw_observations(
        self, observations: list[RawObservation]
    ) -> list[ObservationId]:
        return list(self.store_raw_observations_detailed(observations).written_ids)

    def store_raw_observations_detailed(
        self, observations: list[RawObservation]
    ) -> RawObservationWriteResult:
        if not observations:
            return RawObservationWriteResult()

        deduped = _dedupe_raw_observations(observations)
        self._assert_delivery_collisions(
            [
                (
                    (raw.station_id, raw.timestamp, raw.parameter, raw.source.value),
                    raw.delivery_id,
                )
                for raw in deduped
            ]
        )
        rows = [
            {
                "id": ObservationId(uuid4()),
                "station_id": raw.station_id,
                "timestamp": raw.timestamp,
                "parameter": raw.parameter,
                "value": raw.value,
                "source": raw.source.value,
                "rating_curve_id": raw.rating_curve_id,
                "rating_curve_correction_version": (
                    raw.rating_curve_correction_version
                ),
                "qc_status": QcStatus.RAW.value,
                "qc_flags": None,
                "qc_rule_version": None,
                "delivery_id": raw.delivery_id,
            }
            for raw in deduped
        ]

        ids: list[ObservationId] = []
        inserted_ids: list[ObservationId] = []
        updated_ids: list[ObservationId] = []
        inserted_count = 0
        updated_count = 0
        for i in range(0, len(rows), self._BATCH_SIZE):
            batch = rows[i : i + self._BATCH_SIZE]
            proposed_ids = {cast("ObservationId", row["id"]) for row in batch}
            insert_stmt = pg_insert(observations_table).values(batch)
            stmt = insert_stmt.on_conflict_do_update(
                index_elements=_OBSERVATION_NATURAL_KEY_COLUMNS,
                set_={
                    "value": insert_stmt.excluded.value,
                    "rating_curve_id": insert_stmt.excluded.rating_curve_id,
                    "rating_curve_correction_version": (
                        insert_stmt.excluded.rating_curve_correction_version
                    ),
                    "qc_status": QcStatus.RAW.value,
                    "qc_flags": None,
                    "qc_rule_version": None,
                    "delivery_id": insert_stmt.excluded.delivery_id,
                },
                # Fire when value OR provenance changed, so a restated curve
                # refreshes provenance even at an unchanged value (Plan 035 Task 2).
                where=sa.and_(
                    observations_table.c.delivery_id.is_not_distinct_from(
                        insert_stmt.excluded.delivery_id
                    ),
                    sa.or_(
                        observations_table.c.value.is_distinct_from(
                            insert_stmt.excluded.value
                        ),
                        observations_table.c.rating_curve_id.is_distinct_from(
                            insert_stmt.excluded.rating_curve_id
                        ),
                        observations_table.c.rating_curve_correction_version.is_distinct_from(
                            insert_stmt.excluded.rating_curve_correction_version
                        ),
                    ),
                ),
            ).returning(observations_table.c.id)
            written_ids = [
                cast("ObservationId", obs_id)
                for obs_id in self._conn.execute(stmt).scalars()
            ]
            written_id_set = set(written_ids)
            ids.extend(written_ids)
            inserted_ids.extend(
                identity for identity in written_ids if identity in proposed_ids
            )
            updated_ids.extend(
                identity for identity in written_ids if identity not in proposed_ids
            )
            inserted_count += len(written_id_set & proposed_ids)
            updated_count += len(written_id_set - proposed_ids)

        log.info(
            "observation.raw_upsert",
            inserted=inserted_count,
            updated=updated_count,
            skipped=len(observations) - inserted_count - updated_count,
            input_count=len(observations),
            deduped_count=len(rows),
        )

        return RawObservationWriteResult(
            written_ids=tuple(ids),
            inserted_ids=tuple(inserted_ids),
            updated_ids=tuple(updated_ids),
        )

    def _assert_delivery_collisions(
        self,
        entries: list[tuple[_RawObservationKey, str | None]],
    ) -> None:
        expected: dict[_RawObservationKey, str | None] = {}
        for key, delivery_id in entries:
            if key in expected and expected[key] != delivery_id:
                raise DeliveryCollisionError(key[0])
            expected[key] = delivery_id
        keys = list(expected)
        for offset in range(0, len(keys), 500):
            rows = self._conn.execute(
                sa.select(
                    observations_table.c.station_id,
                    observations_table.c.timestamp,
                    observations_table.c.parameter,
                    observations_table.c.source,
                    observations_table.c.delivery_id,
                ).where(
                    sa.tuple_(*_OBSERVATION_NATURAL_KEY_COLUMNS).in_(
                        keys[offset : offset + 500]
                    )
                )
            ).all()
            for station_id, timestamp, parameter, source, delivery_id in rows:
                key = (station_id, timestamp, parameter, source)
                if expected[key] != delivery_id:
                    raise DeliveryCollisionError(StationId(station_id))

    def update_qc(
        self,
        observation_id: ObservationId,
        qc_status: QcStatus,
        qc_flags: list[QcFlag],
        qc_rule_version: str | None = None,
    ) -> None:
        self._conn.execute(
            sa.update(observations_table)
            .where(observations_table.c.id == observation_id)
            .values(
                qc_status=qc_status.value,
                qc_flags=_serialize_flags(qc_flags),
                qc_rule_version=qc_rule_version,
            )
        )

    def update_delivery_qc(
        self,
        observation_id: ObservationId,
        delivery_id: str,
        qc_status: QcStatus,
        qc_flags: list[QcFlag],
        qc_rule_version: str | None,
    ) -> bool:
        result = self._conn.execute(
            sa.update(observations_table)
            .where(observations_table.c.id == observation_id)
            .where(observations_table.c.delivery_id == delivery_id)
            .values(
                qc_status=qc_status.value,
                qc_flags=_serialize_flags(qc_flags),
                qc_rule_version=qc_rule_version,
            )
        )
        return result.rowcount == 1

    def fetch_observations(
        self,
        station_id: StationId,
        parameter: str,
        start: UtcDatetime,
        end: UtcDatetime,
        qc_status: QcStatus | Collection[QcStatus] | None = None,
        source: ObservationSource | None = None,
    ) -> list[Observation]:
        if self._purpose is ObservationReadPurpose.QC_CONTEXT:
            if qc_status is not None:
                raise ValueError(
                    "QC context requires full cohort; select targets after reading"
                )
            window = QcContextWindow(
                station_id=station_id,
                parameter=parameter,
                start=start,
                end=end,
                source=source,
            )
            rows = self._conn.execute(self._select_qc_window(window)).mappings().all()
            return [_row_to_domain(row, window=window) for row in rows]
        stmt = (
            self._select_observations()
            # Keep trust checks per bounded candidate, as in the latest reader.
            # Flattening EXISTS can scan the full historical trust projection.
            .where(
                sa.select(unit_read_predicate(observations_table, self._purpose))
                .correlate(observations_table)
                .scalar_subquery()
            )
            .where(observations_table.c.station_id == station_id)
            .where(observations_table.c.parameter == parameter)
            .where(observations_table.c.timestamp >= start)
            .where(observations_table.c.timestamp < end)
            # Plan 228 review fixer round (major): PostgreSQL makes NO row-order
            # guarantee without ORDER BY. A downstream `.tail(n)` (hindcast
            # validation) trims the CHRONOLOGICAL tail, so returning physical
            # storage order let a recent gap evade validation (or an
            # irrelevant old gap suppress it). Callers must not have to
            # re-derive correctness from an unordered result.
            .order_by(observations_table.c.timestamp)
        )
        if qc_status is not None:
            # Plan 316 T1: `IN` rather than `=`, so a caller can ask for
            # `{QC_PASSED, QC_UNCHECKED}` — which Plan 272 D5's consumer policy
            # requires and the scalar form could not express. An EMPTY
            # collection accepts nothing, which is what it says.
            stmt = stmt.where(
                observations_table.c.qc_status.in_(_qc_status_values(qc_status))
            )
        if source is not None:
            stmt = stmt.where(observations_table.c.source == source.value)
        rows = self._conn.execute(stmt).mappings().all()
        return [_row_to_domain(row) for row in rows]

    def fetch_capture_qc_window(
        self,
        recovery: CaptureRecoveryWindow,
        *,
        context_window_hours: float,
        excluded_ids: frozenset[ObservationId] = frozenset(),
    ) -> CaptureQcWindow:
        import math

        from sapphire_flow.db.metadata import native_measurement_captures
        from sapphire_flow.store.native_capture_predicates import (
            current_capture_matches_observation,
        )
        from sapphire_flow.types.datetime import ensure_utc
        from sapphire_flow.types.native_capture import CaptureQcWindow
        from sapphire_flow.types.rating_reconciliation import (
            RatingHeldSource,
            RatingHoldReason,
            RatingInputsUnavailable,
        )

        if self._purpose is not ObservationReadPurpose.QC_CONTEXT:
            raise ValueError("capture recovery requires a QC-context reader")
        if not math.isfinite(context_window_hours) or context_window_hours < 0:
            raise ValueError("capture recovery requires finite nonnegative context")
        targets = tuple(
            row
            for row in recovery.current_raw
            if row.observation_id not in excluded_ids
        )
        if not targets:
            return CaptureQcWindow(observations=(), target_ids=frozenset())
        window = QcContextWindow(
            station_id=recovery.station_id,
            parameter="water_level",
            start=ensure_utc(recovery.start - timedelta(hours=context_window_hours)),
            end=ensure_utc(recovery.end + timedelta(hours=context_window_hours)),
            source=None,
        )
        bounded = (
            sa.select(observations_table.c.id)
            .where(
                observations_table.c.station_id == window.station_id,
                observations_table.c.parameter == window.parameter,
                observations_table.c.timestamp >= window.start,
                observations_table.c.timestamp < window.end,
            )
            .limit(1001)
            .cte("recovery_candidates")
            .prefix_with("MATERIALIZED")
        )
        size = (
            sa.select(sa.func.count().label("n"))
            .select_from(bounded)
            .cte("recovery_size")
        )
        guarded_start = sa.case((size.c.n <= 1000, window.start), else_=window.end)
        context = (
            sa.func.public.observation_qc_window(
                window.station_id,
                window.parameter,
                guarded_start,
                window.end,
                None,
            )
            .table_valued(
                "observation_id",
                "state_sha256",
                "context_sha256",
                "qc_context_segment",
                "unit_governed",
                "qc_state_sha256",
                "cohort_size",
            )
            .lateral()
        )
        proof = sa.exists(
            sa.select(1)
            .select_from(native_measurement_captures)
            .where(
                current_capture_matches_observation(),
                sa.tuple_(
                    native_measurement_captures.c.id,
                    native_measurement_captures.c.observation_id,
                    native_measurement_captures.c.source_version_sha256,
                ).in_(
                    [
                        (
                            row.capture_id,
                            row.observation_id,
                            row.source_version_sha256.value,
                        )
                        for row in targets
                    ]
                ),
            )
            .correlate(observations_table)
        )
        query = (
            sa.select(
                observations_table,
                context,
                size.c.n,
                sa.and_(
                    observations_table.c.qc_status == QcStatus.RAW.value, proof
                ).label("recovery_target"),
            )
            .select_from(
                size.outerjoin(context, sa.true()).outerjoin(
                    observations_table,
                    observations_table.c.id == context.c.observation_id,
                )
            )
            .order_by(observations_table.c.timestamp, observations_table.c.source)
        )
        rows = self._conn.execute(query).mappings().all()
        if rows[0]["n"] > 1000:
            raise RatingInputsUnavailable(
                (
                    RatingHeldSource(
                        observation_id=None,
                        source_version_sha256=None,
                        reason=RatingHoldReason.CHUNK_LIMIT,
                    ),
                )
            )
        actual = tuple(
            _row_to_domain(row, window=window) for row in rows if row["id"] is not None
        )
        return CaptureQcWindow(
            observations=actual,
            target_ids=frozenset(
                ObservationId(row["id"]) for row in rows if row["recovery_target"]
            ),
        )

    def fetch_latest_timestamp(
        self, station_id: StationId, parameter: str
    ) -> UtcDatetime | None:
        row = self._conn.execute(
            sa.select(sa.func.max(observations_table.c.timestamp)).where(
                sa.and_(
                    observations_table.c.station_id == station_id,
                    observations_table.c.parameter == parameter,
                    latest_unit_read_predicate(observations_table, self._purpose),
                )
            )
        ).scalar_one_or_none()
        return utc_or_none(row)

    def fetch_station_summary(
        self, station_id: StationId
    ) -> tuple[ObservationSummaryRow, ...]:
        t = observations_table
        rows = self._conn.execute(
            sa.select(
                t.c.parameter,
                t.c.source,
                t.c.qc_status,
                t.c.qc_rule_version,
                sa.func.count().label("n"),
                sa.func.min(t.c.timestamp).label("first"),
                sa.func.max(t.c.timestamp).label("last"),
            )
            .where(
                t.c.station_id == station_id,
                unit_read_predicate(t, self._purpose),
            )
            .group_by(t.c.parameter, t.c.source, t.c.qc_status, t.c.qc_rule_version)
            .order_by(t.c.parameter, t.c.source, t.c.qc_status, t.c.qc_rule_version)
        ).all()
        return tuple(
            ObservationSummaryRow(
                parameter=r.parameter,
                source=r.source,
                qc_status=QcStatus(r.qc_status),
                qc_rule_version=r.qc_rule_version,
                count=r.n,
                first=utc_from_row(r.first),
                last=utc_from_row(r.last),
            )
            for r in rows
        )

    def fetch_observation_history(
        self, request: HistoryRead
    ) -> tuple[HistoryReading, ...]:
        if self._purpose is not ObservationReadPurpose.TRUSTED:
            raise ValueError("observation history requires a trusted read purpose")
        if not request.station_ids:
            return ()
        table = observations_table
        statement = (
            sa.select(table.c.station_id, table.c.timestamp, table.c.value)
            .where(
                table.c.station_id.in_(request.station_ids),
                table.c.parameter == request.parameter,
                table.c.source == request.source.value,
                table.c.qc_status == request.qc_status.value,
                table.c.timestamp >= request.start,
                table.c.timestamp <= request.as_of,
                sa.or_(
                    table.c.delivery_id.is_(None),
                    table.c.delivery_id.not_in(request.excluded_delivery_ids),
                ),
                table.c.value > float("-inf"),
                table.c.value < float("inf"),
                sa.select(unit_read_predicate(table, self._purpose))
                .correlate(table)
                .scalar_subquery(),
            )
            .order_by(table.c.station_id, table.c.timestamp)
            .limit(request.fleet_row_cap + 1)
        )
        try:
            self._conn.execute(sa.text("SET LOCAL statement_timeout = '5s'"))
            rows = tuple(
                HistoryReading(
                    station_id=StationId(row.station_id),
                    timestamp=utc_from_row(row.timestamp),
                    value=row.value,
                )
                for row in self._conn.execute(statement)
            )
        except DBAPIError as exc:
            if getattr(exc.orig, "sqlstate", None) == "57014":
                raise HistoryReadTimeoutError(
                    "observation history read timed out"
                ) from None
            raise
        check_history_bounds(request, rows)
        return rows

    def fetch_latest_observations(
        self,
        station_ids: list[StationId],
        parameter: str,
        window_start: UtcDatetime,
        as_of: UtcDatetime,
        *,
        source: ObservationSource,
        excluded_delivery_ids: frozenset[str] = frozenset(),
        qc_status: QcStatus | None = None,
        window_start_bound: ObservationWindowStart = ObservationWindowStart.INCLUSIVE,
    ) -> dict[StationId, Observation | None]:
        if self._purpose is not ObservationReadPurpose.TRUSTED:
            raise ValueError("latest observations require a trusted read purpose")
        if window_start > as_of:
            raise ValueError("latest observation window starts after as_of")
        if not station_ids:
            return {}
        requested = (
            sa.values(sa.column("station_id", sa.Uuid()), name="requested_stations")
            .data([(sid,) for sid in dict.fromkeys(station_ids)])
            .cte()
        )
        # Keep trust checks correlated per candidate; flattening EXISTS can
        # materialize all historical trust rows before applying the window.
        candidate = self._select_observations().where(
            observations_table.c.station_id == requested.c.station_id,
            observations_table.c.parameter == parameter,
            observations_table.c.source == source.value,
            (observations_table.c.timestamp > window_start)
            if window_start_bound is ObservationWindowStart.EXCLUSIVE
            else (observations_table.c.timestamp >= window_start),
            observations_table.c.timestamp <= as_of,
            sa.select(unit_read_predicate(observations_table, self._purpose))
            .correlate(observations_table)
            .scalar_subquery(),
        )
        if excluded_delivery_ids:
            candidate = candidate.where(
                sa.or_(
                    observations_table.c.delivery_id.is_(None),
                    observations_table.c.delivery_id.not_in(excluded_delivery_ids),
                )
            )
        if qc_status is not None:
            candidate = candidate.where(
                observations_table.c.qc_status == qc_status.value
            )
        latest = (
            candidate.order_by(observations_table.c.timestamp.desc())
            .limit(1)
            .correlate(requested)
            .lateral("latest")
        )
        rows = self._conn.execute(
            sa.select(latest).select_from(requested.join(latest, sa.true()))
        ).mappings()
        result: dict[StationId, Observation | None] = dict.fromkeys(station_ids)
        for row in rows:
            observation = _row_to_domain(row)
            result[observation.station_id] = observation
        return result

    def fetch_overview_observations(
        self,
        station_ids: list[StationId],
        *,
        as_of: UtcDatetime,
        protected_visibility: ProtectedObservationVisibility,
        view: OverviewView = OverviewView.FULL,
    ) -> dict[tuple[StationId, str], OverviewObservations]:
        if self._purpose is not ObservationReadPurpose.TRUSTED:
            raise ValueError("overview observations require trusted read purpose")
        if protected_visibility not in tuple(ProtectedObservationVisibility):
            raise ValueError("overview protected visibility must be typed")
        if len(station_ids) > 200:
            raise ValueError("overview station admission exceeded")
        if not station_ids:
            return {}
        # Duplicates would repeat VALUES rows and fake an equal-time ambiguity.
        station_ids = list(dict.fromkeys(station_ids))
        hour = ensure_utc(as_of.replace(minute=0, second=0, microsecond=0))
        windows = [(0, ensure_utc(as_of - timedelta(hours=168)), as_of)] + [
            (
                index + 1,
                ensure_utc(hour - timedelta(hours=72 - index)),
                ensure_utc(hour - timedelta(hours=71 - index)),
            )
            for index in range(72)
        ]
        obs = observations_table
        parameters = ("water_level", "discharge")
        eligible: list[sa.ColumnElement[bool]] = [
            obs.c.source.in_(
                (
                    ObservationSource.MEASURED.value,
                    ObservationSource.MANUAL_IMPORT.value,
                )
            ),
            # A scalar subquery keeps this a per-row check; as a semi-join the
            # planner would evaluate the whole security-barrier view.
            sa.select(unit_read_predicate(obs, self._purpose))
            .correlate(obs)
            .scalar_subquery(),
        ]
        if protected_visibility is ProtectedObservationVisibility.EXCLUDE:
            eligible.append(
                sa.or_(
                    obs.c.delivery_id.is_(None),
                    obs.c.delivery_id.not_in(RESTRICTED_DELIVERY_IDS),
                )
            )
        accepted = [
            obs.c.qc_status.in_(
                [
                    status.value
                    for status in (
                        QcStatus.RAW,
                        QcStatus.QC_UNCHECKED,
                        QcStatus.QC_SUSPECT,
                        QcStatus.QC_PASSED,
                    )
                ]
            ),
            obs.c.value > float("-inf"),
            obs.c.value < float("inf"),
        ]
        series = sa.values(
            sa.column("station_id", sa.Uuid),
            sa.column("parameter", sa.Text),
            name="overview_series",
        ).data([(sid, parameter) for sid in station_ids for parameter in parameters])
        slots = sa.values(
            sa.column("slot", sa.Integer),
            sa.column("lower", sa.DateTime(timezone=True)),
            sa.column("upper", sa.DateTime(timezone=True)),
            name="overview_slots",
        ).data(windows[1:])

        # Walk the station/time index newest-first and stop at the first eligible
        # sample, so the costly unit-read check runs on candidates, not the cohort.
        def newest(*bounds: sa.ColumnElement[bool]) -> LateralFromClause:
            return (
                sa.select(obs.c.timestamp, obs.c.value, obs.c.source, obs.c.qc_status)
                .where(
                    obs.c.station_id == series.c.station_id,
                    obs.c.parameter == series.c.parameter,
                    *bounds,
                    *accepted,
                    *eligible,
                )
                .order_by(obs.c.timestamp.desc())
                .fetch(1, with_ties=True)
                .lateral()
            )

        latest = newest(obs.c.timestamp >= windows[0][1], obs.c.timestamp <= as_of)
        hourly = newest(
            obs.c.timestamp > slots.c.lower, obs.c.timestamp <= slots.c.upper
        )
        no_failure = sa.cast(sa.null(), sa.DateTime(timezone=True)).label("failed_at")
        latest_query = sa.select(
            series.c.station_id,
            series.c.parameter,
            latest,
            sa.literal(0).label("slot"),
            no_failure,
        ).select_from(series.join(latest, sa.true()))
        hourly_query = sa.select(
            series.c.station_id,
            series.c.parameter,
            hourly,
            slots.c.slot,
            no_failure,
        ).select_from(series.join(slots, sa.true()).join(hourly, sa.true()))
        failed_query = (
            sa.select(
                obs.c.station_id,
                obs.c.parameter,
                sa.cast(sa.null(), sa.DateTime(timezone=True)).label("timestamp"),
                sa.cast(sa.null(), sa.Float()).label("value"),
                sa.cast(sa.null(), sa.Text()).label("source"),
                sa.cast(sa.null(), sa.Text()).label("qc_status"),
                sa.literal(-1).label("slot"),
                sa.func.max(obs.c.timestamp).label("failed_at"),
            )
            .where(
                obs.c.station_id.in_(station_ids),
                obs.c.parameter.in_(parameters),
                obs.c.timestamp >= windows[0][1],
                obs.c.timestamp <= as_of,
                obs.c.qc_status == QcStatus.QC_FAILED.value,
                *eligible,
            )
            .group_by(obs.c.station_id, obs.c.parameter)
        )
        self._conn.execute(sa.text("SET LOCAL statement_timeout = '2s'"))
        # The per-row unit check inflates cost estimates; JIT compilation then
        # takes longer than the early-stopping index walks it would speed up.
        self._conn.execute(sa.text("SET LOCAL jit = off"))
        rows = self._conn.execute(
            latest_query.union_all(failed_query)
            if view is OverviewView.SUMMARY
            else latest_query.union_all(hourly_query, failed_query)
        ).mappings()
        selected: dict[tuple[StationId, str, int], list[OverviewObservation]] = {}
        failed_times: dict[tuple[StationId, str], UtcDatetime | None] = {}
        for row in rows:
            sid = StationId(row["station_id"])
            key = (sid, row["parameter"], row["slot"])
            samples = selected.setdefault(key, [])
            if row["timestamp"] is not None:
                samples.append(
                    OverviewObservation(
                        timestamp=utc_from_row(row["timestamp"]),
                        value=row["value"],
                        source=ObservationSource(row["source"]),
                        qc_status=QcStatus(row["qc_status"]),
                    )
                )
            if row["slot"] == -1:
                failed_times[(sid, row["parameter"])] = utc_or_none(row["failed_at"])

        def slot(sid: StationId, parameter: str, index: int) -> OverviewObservationSlot:
            samples = selected.get((sid, parameter, index), [])
            ambiguous = (
                len(samples) == 2 and samples[0].timestamp == samples[1].timestamp
            )
            state = (
                ObservationAvailability.AMBIGUOUS_SOURCE
                if ambiguous
                else ObservationAvailability.AVAILABLE
                if samples
                else ObservationAvailability.NO_ELIGIBLE
            )
            return OverviewObservationSlot(
                end=windows[index][2],
                availability=state,
                sample=samples[0] if samples and not ambiguous else None,
            )

        return {
            (sid, parameter): OverviewObservations(
                station_id=sid,
                parameter=parameter,
                latest=slot(sid, parameter, 0),
                latest_failed_at=failed_times.get((sid, parameter)),
                hourly=()
                if view is OverviewView.SUMMARY
                else tuple(slot(sid, parameter, index) for index in range(1, 73)),
            )
            for sid in station_ids
            for parameter in ("water_level", "discharge")
        }

    def fetch_latest_capture_timestamp(
        self, station_id: StationId, parameter: str
    ) -> UtcDatetime | None:
        return utc_or_none(
            self._conn.execute(
                sa.select(sa.func.max(observations_table.c.timestamp)).where(
                    observations_table.c.station_id == station_id,
                    observations_table.c.parameter == parameter,
                )
            ).scalar_one_or_none()
        )

    def fetch_observations_batch(
        self,
        station_ids: list[StationId],
        parameter: str,
        start: UtcDatetime,
        end: UtcDatetime,
        qc_status: QcStatus | None = None,
        source: ObservationSource | None = None,
    ) -> dict[StationId, list[Observation]]:
        if self._purpose is ObservationReadPurpose.QC_CONTEXT and qc_status is not None:
            raise ValueError(
                "QC context requires full cohort; select targets after reading"
            )
        if not station_ids:
            return {}
        if self._purpose is ObservationReadPurpose.QC_CONTEXT:
            return {
                sid: self.fetch_observations(
                    sid, parameter, start, end, qc_status, source
                )
                for sid in station_ids
            }
        stmt = (
            self._select_observations()
            .where(unit_read_predicate(observations_table, self._purpose))
            .where(observations_table.c.station_id.in_(station_ids))
            .where(observations_table.c.parameter == parameter)
            .where(observations_table.c.timestamp >= start)
            .where(observations_table.c.timestamp < end)
        )
        if qc_status is not None:
            stmt = stmt.where(observations_table.c.qc_status == qc_status.value)
        if source is not None:
            stmt = stmt.where(observations_table.c.source == source.value)
        rows = self._conn.execute(stmt).mappings().all()

        result: dict[StationId, list[Observation]] = {sid: [] for sid in station_ids}
        for row in rows:
            sid = StationId(row["station_id"])
            result[sid].append(_row_to_domain(row))
        return result

    def fetch_derived_observations_by_curve(
        self,
        station_id: StationId,
        rating_curve_id: RatingCurveId,
    ) -> list[Observation]:
        raise NotImplementedError("Rating curves deferred to v1")


def _serialize_flags(flags: list[QcFlag]) -> list[dict[str, str | None]] | None:
    if not flags:
        return None
    return [
        {
            "rule_id": f.rule_id,
            "rule_version": f.rule_version,
            "status": f.status.value,
            "detail": f.detail,
        }
        for f in flags
    ]


def _dedupe_raw_observations(
    observations: list[RawObservation],
) -> list[RawObservation]:
    deduped: dict[_RawObservationKey, RawObservation] = {}
    for raw in observations:
        _validate_raw_observation(raw)
        key = (raw.station_id, raw.timestamp, raw.parameter, raw.source)
        deduped[key] = raw
    return list(deduped.values())


def _validate_raw_observation(raw: RawObservation) -> None:
    if not raw.parameter.strip():
        raise ValueError("RawObservation.parameter must not be empty")
    if not math.isfinite(raw.value):
        raise ValueError("RawObservation.value must be finite")


def _deserialize_flags(raw: list[dict[str, Any]] | None) -> list[QcFlag]:
    if not raw:
        return []
    return [
        QcFlag(
            rule_id=item["rule_id"],
            rule_version=item["rule_version"],
            status=QcStatus(item["status"]),
            detail=item.get("detail"),
        )
        for item in raw
    ]


def _obs_to_values(obs: Observation) -> dict[str, object]:
    return {
        "id": obs.id,
        "station_id": obs.station_id,
        "timestamp": obs.timestamp,
        "parameter": obs.parameter,
        "value": obs.value,
        "source": obs.source.value,
        "rating_curve_id": obs.rating_curve_id,
        "rating_curve_correction_version": obs.rating_curve_correction_version,
        "qc_status": obs.qc_status.value,
        "qc_flags": _serialize_flags(obs.qc_flags),
        "qc_rule_version": obs.qc_rule_version,
        "delivery_id": obs.delivery_id,
        "created_at": obs.created_at,
    }


def _row_to_domain(
    row: sa.engine.row.RowMapping,
    *,
    window: QcContextWindow | None = None,
) -> Observation:
    return Observation(
        id=ObservationId(row["id"]),
        station_id=StationId(row["station_id"]),
        timestamp=utc_from_row(row["timestamp"]),
        parameter=row["parameter"],
        value=row["value"],
        source=ObservationSource(row["source"]),
        rating_curve_id=(
            RatingCurveId(row["rating_curve_id"])
            if row["rating_curve_id"] is not None
            else None
        ),
        rating_curve_correction_version=row["rating_curve_correction_version"],
        qc_status=QcStatus(row["qc_status"]),
        qc_flags=_deserialize_flags(row["qc_flags"]),
        qc_rule_version=row["qc_rule_version"],
        created_at=utc_from_row(row["created_at"]),
        delivery_id=row["delivery_id"],
        qc_read_token=(
            QcReadToken(
                state_sha256=row["state_sha256"],
                context_sha256=row["context_sha256"],
                qc_state_sha256=row["qc_state_sha256"],
                cohort_size=row["cohort_size"],
                window=window,
            )
            if "state_sha256" in row
            else None
        ),
        qc_context_segment=row.get("qc_context_segment", 0),
        qc_context_requirement=(
            QcContextRequirement.UNIT_GOVERNED
            if row.get("unit_governed", False)
            else QcContextRequirement.ORDINARY
        ),
    )
