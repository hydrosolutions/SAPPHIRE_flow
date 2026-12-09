from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import asdict, replace
from typing import TYPE_CHECKING

import sqlalchemy as sa
import structlog
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.pool import NullPool

from sapphire_flow.config.provisional_rating import RatingStationAdmission
from sapphire_flow.db.metadata import (
    native_measurement_captures,
    observations,
    rating_curves,
    rating_delivery_curves,
    rating_delivery_files,
    rating_derived_discharge,
)
from sapphire_flow.exceptions import ConfigurationError
from sapphire_flow.services.provisional_station_admission import (
    admitted_onboarding_bindings,
)
from sapphire_flow.services.rating_derived import (
    derive_rating_sample,
    select_eligible_rating,
)
from sapphire_flow.services.rating_selection import (
    RatingSelection,
    resolve_rating_selection,
)
from sapphire_flow.store.audit_log_store import PgAuditLogStore
from sapphire_flow.store.native_capture_store import (
    native_captures_at,
    resolve_native_captures,
)
from sapphire_flow.store.observation_store import PgObservationStore
from sapphire_flow.store.rating_curve_store import PgRatingCurveStore
from sapphire_flow.store.rating_selection_store import (
    ApprovedRating,
    PgRatingSelectionStore,
    rating_series,
)
from sapphire_flow.store.station_store import PgStationStore
from sapphire_flow.store.tenant_store import PgTenantStore
from sapphire_flow.types.auth import AuditEntry
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import (
    AggregationMethod,
    AuditEventType,
    ObservationSource,
    QcStatus,
)
from sapphire_flow.types.native_capture import (
    CanonicalProviderIdentity,
    CapturedLevelReference,
    CapturedSourceVersion,
    Sha256Digest,
)
from sapphire_flow.types.rating_derived import (
    NativeCaptureFeed,
    NativeFeedCustody,
    RatingDerivedDischarge,
)
from sapphire_flow.types.rating_evidence import RatingEvidenceMode
from sapphire_flow.types.rating_reconciliation import (
    AuditRecordState,
    RatingEvidenceError,
    RatingHeldSource,
    RatingHoldReason,
    RatingInputsUnavailable,
    RatingReconciliationOutcome,
    RatingWindowRead,
)
from sapphire_flow.types.rating_reference import (
    RatingReferenceProof,
    canonical_content,
    curve_snapshot,
    measurement_snapshot,
)

if TYPE_CHECKING:
    from uuid import UUID

    from sapphire_flow.config.dhm import DhmConfig
    from sapphire_flow.config.provisional_rating import NativeRatingBinding
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.ids import ObservationId
    from sapphire_flow.types.native_capture import NativeCapture
    from sapphire_flow.types.observation import Observation
    from sapphire_flow.types.rating_curve import RatingCurve

log = structlog.get_logger(__name__)

TransactionFactory = Callable[[], AbstractContextManager[sa.Connection]]


def rating_transaction_factory(url: sa.URL) -> TransactionFactory:
    @contextmanager
    def transaction() -> Iterator[sa.Connection]:
        engine = sa.create_engine(
            url, poolclass=NullPool, isolation_level="READ COMMITTED"
        )
        try:
            with engine.begin() as conn:
                yield conn
        finally:
            engine.dispose()

    return transaction


def _select_approved_legacy(
    conn: sa.Connection,
    binding: NativeRatingBinding,
    observation: Observation,
    curve: RatingCurve,
    selected: sa.RowMapping,
    *,
    at: UtcDatetime,
) -> RatingDerivedDischarge | None:
    segments = [
        segment
        for segment in binding.legacy_segments
        if segment.feed.start <= observation.timestamp < segment.feed.end
    ]
    if not segments:
        return None
    approved = {
        fingerprint.value
        for segment in segments
        for fingerprint in segment.fingerprints
    }
    candidates = (
        conn.execute(
            sa.select(rating_derived_discharge)
            .where(
                rating_derived_discharge.c.tenant_id == binding.tenant_id,
                rating_derived_discharge.c.station_id == binding.station_id,
                rating_derived_discharge.c.observation_id == observation.id,
                rating_derived_discharge.c.evidence_version == 1,
                rating_derived_discharge.c.fingerprint.in_(approved),
            )
            .limit(1001)
        )
        .mappings()
        .all()
    )
    if len(candidates) > 1000:
        raise RatingInputsUnavailable(
            (
                RatingHeldSource(
                    observation_id=observation.id,
                    source_version_sha256=None,
                    reason=RatingHoldReason.CHUNK_LIMIT,
                ),
            )
        )
    by_fingerprint = {row["fingerprint"]: row for row in candidates}
    for segment in segments:
        candidate = derive_rating_sample(
            observation,
            curve,
            file_id=selected["id"],
            file_sha256=selected["sha256"],
            delivered_on=selected["delivered_on"].isoformat(),
            feed=segment.feed,
            reference=binding.reference,
            at=at,
        )
        persisted = by_fingerprint.get(candidate.fingerprint)
        if (
            Sha256Digest(value=candidate.fingerprint) in segment.fingerprints
            and persisted is not None
            and persisted["content"] == candidate.content
            and persisted["capture_id"] is None
        ):
            return candidate
    return None


class PgRatingDerivedStore:
    def __init__(self, transaction_factory: TransactionFactory) -> None:
        self._transaction = transaction_factory

    def reconcile_chunk(
        self,
        binding: NativeRatingBinding,
        dhm: DhmConfig,
        *,
        start: UtcDatetime,
        end: UtcDatetime,
        at: UtcDatetime,
    ) -> tuple[RatingDerivedDischarge, ...]:
        records, outcome, error = self._reconcile_attempt(
            binding, dhm, start=start, end=end, at=at
        )
        if error is not None:
            raise error
        if outcome.held:
            raise RatingInputsUnavailable(outcome.held)
        return records

    def reconcile_chunk_outcome(
        self,
        binding: NativeRatingBinding,
        dhm: DhmConfig,
        *,
        start: UtcDatetime,
        end: UtcDatetime,
        at: UtcDatetime,
    ) -> RatingReconciliationOutcome:
        return self._reconcile_attempt(binding, dhm, start=start, end=end, at=at)[1]

    def _reconcile_attempt(
        self,
        binding: NativeRatingBinding,
        dhm: DhmConfig,
        *,
        start: UtcDatetime,
        end: UtcDatetime,
        at: UtcDatetime,
    ) -> tuple[
        tuple[RatingDerivedDischarge, ...],
        RatingReconciliationOutcome,
        Exception | None,
    ]:
        try:
            with self._transaction() as conn:
                held: list[RatingHeldSource] = []
                records = self._current(
                    conn, binding, dhm, start=start, end=end, at=at, held=held
                )
                inserted = 0
                for record in records:
                    values = asdict(record)
                    values.pop("warnings")
                    values.pop("recorded_at")
                    added = conn.execute(
                        insert(rating_derived_discharge)
                        .values(
                            **values,
                            fingerprint=record.fingerprint,
                            captured_at=at,
                        )
                        .on_conflict_do_nothing(index_elements=["fingerprint"])
                        .returning(rating_derived_discharge.c.fingerprint)
                    ).scalar_one_or_none()
                    inserted += added is not None
                outcome = RatingReconciliationOutcome(
                    start=start,
                    end=end,
                    accepted=sum(record.discharge is not None for record in records),
                    rejected=sum(record.rejection is not None for record in records),
                    inserted=inserted,
                    held=tuple(held),
                    qc_unassessed=sum(
                        record.discharge is not None
                        and "qc_unassessed" in record.warnings
                        for record in records
                    ),
                )
                policies = tuple(
                    sorted({json.loads(record.content)["policy"] for record in records})
                )
                self._append_outcome(conn, binding, outcome, policies=policies, at=at)
            return records, outcome, None
        except Exception as exc:
            if isinstance(exc, RatingInputsUnavailable):
                held_sources = exc.held
            else:
                reason = (
                    exc.reason
                    if isinstance(exc, RatingEvidenceError)
                    else RatingHoldReason.STORAGE_ERROR
                )
                held_sources = (
                    RatingHeldSource(
                        observation_id=None, source_version_sha256=None, reason=reason
                    ),
                )
            outcome = RatingReconciliationOutcome(
                start=start,
                end=end,
                accepted=0,
                rejected=0,
                inserted=0,
                held=held_sources,
                qc_unassessed=0,
            )
            try:
                with self._transaction() as conn:
                    self._append_outcome(conn, binding, outcome, policies=(), at=at)
            except Exception:
                outcome = replace(outcome, audit_record_state=AuditRecordState.FAILED)
                log.error(
                    "rating.reconciliation_audit_failed",
                    station_id=str(binding.station_id),
                    reason="storage_error",
                )
            return (), outcome, exc

    @staticmethod
    def _append_outcome(
        conn: sa.Connection,
        binding: NativeRatingBinding,
        outcome: RatingReconciliationOutcome,
        *,
        policies: tuple[str, ...],
        at: UtcDatetime,
    ) -> None:
        from sapphire_flow.types.datetime import ensure_utc

        counts = {
            reason.value: sum(source.reason is reason for source in outcome.held)
            for reason in RatingHoldReason
            if any(source.reason is reason for source in outcome.held)
        }
        recorded_at = ensure_utc(
            conn.execute(sa.select(sa.func.clock_timestamp())).scalar_one()
        )
        PgAuditLogStore(conn).append_entry(
            AuditEntry.system(  # pyright: ignore[reportUnknownMemberType]
                event_type=AuditEventType.DELIVERY_IMPORTED,
                target_type="station",
                target_id=str(binding.station_id),
                detail={
                    "command": "rating-derived-reconcile",
                    "schema_version": 2,
                    "window_start": outcome.start.isoformat(),
                    "window_end": outcome.end.isoformat(),
                    "explicit_backfill": binding.dated_backfill,
                    "accepted": outcome.accepted,
                    "rejected": outcome.rejected,
                    "inserted": outcome.inserted,
                    "held_counts": counts,
                    "qc_unassessed": outcome.qc_unassessed,
                    "policies": list(policies),
                    "policy": policies[0]
                    if len(policies) == 1
                    else "mixed"
                    if policies
                    else None,
                    "state": "held" if outcome.held else "complete",
                    "validation_at": at.isoformat(),
                },
                ip_address=None,
                created_at=recorded_at,
            )
        )

    def read_current(
        self,
        binding: NativeRatingBinding,
        dhm: DhmConfig,
        *,
        start: UtcDatetime,
        end: UtcDatetime,
        at: UtcDatetime,
    ) -> tuple[RatingDerivedDischarge, ...]:
        window = self.read_current_window(binding, dhm, start=start, end=end, at=at)
        hard = tuple(
            source
            for source in window.held
            if source.reason is not RatingHoldReason.UNRECONCILED
        )
        if hard:
            raise RatingInputsUnavailable(hard)
        return window.records

    def read_current_window(
        self,
        binding: NativeRatingBinding,
        dhm: DhmConfig,
        *,
        start: UtcDatetime,
        end: UtcDatetime,
        at: UtcDatetime,
    ) -> RatingWindowRead:
        import json

        held: list[RatingHeldSource] = []
        with self._transaction() as conn:
            current = self._current(
                conn,
                binding,
                dhm,
                start=start,
                end=end,
                at=at,
                held=held,
                read_stored=binding.dated_selection,
            )
            source_count = len(current) + len(held)
            fingerprints = [record.fingerprint for record in current]
            stored = dict(
                conn.execute(
                    sa.select(
                        rating_derived_discharge.c.fingerprint,
                        rating_derived_discharge.c.recorded_at,
                    ).where(
                        rating_derived_discharge.c.fingerprint.in_(fingerprints),
                        rating_derived_discharge.c.tenant_id == binding.tenant_id,
                        rating_derived_discharge.c.station_id == binding.station_id,
                    )
                )
                .tuples()
                .all()
            )
            captures = dict(
                conn.execute(
                    sa.select(
                        native_measurement_captures.c.id,
                        native_measurement_captures.c.registered_at,
                    ).where(
                        native_measurement_captures.c.id.in_(
                            [
                                record.capture_id
                                for record in current
                                if record.capture_id
                            ]
                        ),
                        native_measurement_captures.c.tenant_id == binding.tenant_id,
                        native_measurement_captures.c.station_id == binding.station_id,
                    )
                )
                .tuples()
                .all()
            )
            if binding.dated_selection:
                stored = {
                    key: timestamp
                    for key, timestamp in stored.items()
                    if timestamp <= at
                }
            for record in current:
                if record.fingerprint in stored:
                    continue
                data = json.loads(record.content)
                source_version = data["feed"].get("source_version_sha256")
                held.append(
                    RatingHeldSource(
                        observation_id=record.observation_id,
                        timestamp=record.timestamp,
                        source_version_sha256=Sha256Digest(value=source_version)
                        if source_version
                        else None,
                        source_snapshot_sha256=Sha256Digest.of(
                            canonical_content(data["source"])
                        ),
                        reason=RatingHoldReason.UNRECONCILED,
                    )
                )
            return RatingWindowRead(
                start=start,
                end=end,
                records=tuple(
                    replace(record, recorded_at=stored[record.fingerprint])
                    for record in current
                    if record.fingerprint in stored
                ),
                held=tuple(held),
                source_count=source_count,
                source_availability=tuple(
                    (record.fingerprint, captures[record.capture_id])
                    for record in current
                    if record.fingerprint in stored and record.capture_id in captures
                ),
            )

    @staticmethod
    def _current(
        conn: sa.Connection,
        binding: NativeRatingBinding,
        dhm: DhmConfig,
        *,
        start: UtcDatetime,
        end: UtcDatetime,
        at: UtcDatetime,
        held: list[RatingHeldSource] | None = None,
        read_stored: bool = False,
    ) -> tuple[RatingDerivedDischarge, ...]:
        if binding.evidence_mode is RatingEvidenceMode.LEGACY_CUSTODY and (
            binding.custody_start is None
            or binding.custody_end is None
            or not binding.custody_start <= start < end <= binding.custody_end
        ):
            raise RatingEvidenceError(
                RatingHoldReason.MISSING_CAPTURE,
                "requested interval lacks documented native feed custody",
            )
        PgTenantStore(conn).lock_tenant(binding.tenant_id)
        station = PgStationStore(conn).fetch_station(binding.station_id)
        if (
            station is None
            or station.tenant_id != binding.tenant_id
            or station.code != binding.station_code
            or station.network != "dhm"
        ):
            raise RatingEvidenceError(
                RatingHoldReason.SOURCE_IDENTITY_MISMATCH,
                "native rating station identity mismatch",
            )
        if binding.station_admission is RatingStationAdmission.ONBOARDING_EVALUATION:
            try:
                admitted = admitted_onboarding_bindings([station], (binding,), dhm)
            except ConfigurationError:
                admitted = ()
            if not admitted:
                raise RatingEvidenceError(
                    RatingHoldReason.SOURCE_IDENTITY_MISMATCH,
                    "onboarding evaluation admission is no longer valid",
                )
        matches = [item for item in dhm.bindings if item.station_code == station.code]
        reference = binding.reference
        if len(matches) != 1 or (dhm.endpoint, matches[0].api_station_id) != (
            reference.endpoint,
            reference.api_station_id,
        ):
            raise RatingEvidenceError(
                RatingHoldReason.SOURCE_IDENTITY_MISMATCH,
                "native feed differs from exact reference binding",
            )
        level_reference = matches[0].level_reference
        if isinstance(reference, RatingReferenceProof) and (
            level_reference != reference.level_reference
        ):
            raise RatingEvidenceError(
                RatingHoldReason.SOURCE_IDENTITY_MISMATCH,
                "native feed datum differs from exact reference binding",
            )
        compatible_unit = (
            station.water_level_unit in ("m", "m a.s.l.")
            if level_reference == "masl"
            else station.water_level_unit == "m"
            and station.water_level_datum_masl is None
        )
        if not compatible_unit:
            raise RatingEvidenceError(
                RatingHoldReason.SOURCE_IDENTITY_MISMATCH,
                "native feed requires compatible metre unit and datum",
            )
        register = PgRatingSelectionStore(conn)
        baseline = register.baseline(binding.tenant_id, binding.station_id)
        schedule: tuple[RatingSelection, ...] = ()
        snapshots: dict[UUID, ApprovedRating] = {}
        if binding.dated_selection:
            if baseline is None or baseline["series"] != rating_series(
                dhm, station.code
            ):
                raise RatingEvidenceError(
                    RatingHoldReason.REFERENCE_UNAVAILABLE,
                    "dated rating requires a matching pinned delivery baseline",
                )
            events = register.events_at(binding.tenant_id, binding.station_id, at)
            schedule = tuple(
                RatingSelection(
                    id=event["id"],
                    valid_from=ensure_utc(event["valid_from"]),
                    valid_to=ensure_utc(event["valid_to"])
                    if event["valid_to"]
                    else None,
                    supersedes=event["target_id"],
                )
                for event in events
            )
            for event in events:
                try:
                    if event["series"] == baseline["series"]:
                        snapshots[event["id"]] = register.snapshot(event, at=at)
                except ValueError:
                    # Keep its place on the schedule so a failed proof holds its scope.
                    continue
        legacy_files = sa.select(rating_delivery_files).where(
            rating_delivery_files.c.station_id == binding.station_id,
            rating_delivery_files.c.tenant_id == binding.tenant_id,
        )
        if baseline is not None:
            legacy_files = legacy_files.where(
                rating_delivery_files.c.id == baseline["file_id"]
            )
        selected_candidates = (
            conn.execute(
                legacy_files.order_by(
                    rating_delivery_files.c.delivered_on.desc()
                ).limit(2)
            )
            .mappings()
            .all()
        )
        if not selected_candidates:
            raise RatingEvidenceError(
                RatingHoldReason.REFERENCE_UNAVAILABLE, "no admitted rating delivery"
            )
        selected = selected_candidates[0]
        if len(selected_candidates) > 1 and (
            selected_candidates[1]["delivered_on"] == selected["delivered_on"]
        ):
            raise RatingEvidenceError(
                RatingHoldReason.REFERENCE_UNAVAILABLE,
                "ambiguous tied newest rating deliveries",
            )
        curve_ids = list(
            conn.execute(
                sa.select(rating_delivery_curves.c.rating_curve_id).where(
                    rating_delivery_curves.c.file_id == selected["id"],
                )
            ).scalars()
        )
        conn.execute(
            sa.select(rating_curves.c.id)
            .where(rating_curves.c.id.in_(curve_ids))
            .with_for_update(read=True)
        ).all()
        curves = [
            curve
            for curve in PgRatingCurveStore(conn).fetch_all_curves_for_station(
                binding.station_id
            )
            if curve.id in curve_ids
        ]
        locked = conn.execute(
            sa.select(observations.c.id)
            .where(
                observations.c.station_id == binding.station_id,
                observations.c.parameter == "water_level",
                observations.c.source == ObservationSource.MEASURED.value,
                observations.c.timestamp >= start,
                observations.c.timestamp < end,
            )
            .limit(1001)
            .with_for_update(read=True)
        ).all()
        if len(locked) > 1000:
            raise RatingEvidenceError(
                RatingHoldReason.CHUNK_LIMIT,
                "rating chunk exceeds 1000 source observations",
            )
        rows = PgObservationStore(conn).fetch_observations(
            binding.station_id,
            "water_level",
            start,
            end,
            source=ObservationSource.MEASURED,
        )
        if (
            binding.dated_selection
            and not read_stored
            and binding.native_level_step
            and binding.accepted_source_periods
        ):
            rows = _native_discharge_gaps(
                conn, binding, rows, start=start, end=end, at=at
            )
        from sapphire_flow.adapters.dhm_files import parse_rating_tables
        from sapphire_flow.adapters.nepal_local_day import nepal_day_start

        original = parse_rating_tables(bytes(selected["original"]).decode("utf-8-sig"))
        locked_ids = {row.id for row in locked}
        captured_history: set[ObservationId] = set()
        if binding.evidence_mode is RatingEvidenceMode.LEGACY_CUSTODY:
            captured_history = set(
                conn.execute(
                    sa.select(native_measurement_captures.c.observation_id)
                    .where(
                        native_measurement_captures.c.tenant_id == binding.tenant_id,
                        native_measurement_captures.c.station_id == binding.station_id,
                        native_measurement_captures.c.observation_id.in_(locked_ids),
                    )
                    .distinct()
                ).scalars()
            )
            if captured_history:
                log.warning(
                    "rating.native_capture_required",
                    station_id=str(binding.station_id),
                    count=len(captured_history),
                    reason="native_capture_required",
                )
        result: list[RatingDerivedDischarge] = []
        historic_captures = (
            native_captures_at(
                conn,
                binding.tenant_id,
                binding.station_id,
                locked_ids,
                at=at,
            )
            if read_stored
            else {}
        )
        historic_conversions = (
            _dated_conversion_history(
                conn,
                binding,
                historic_captures,
                at=at,
            )
            if historic_captures
            else {}
        )
        for observation in rows:
            if observation.id not in locked_ids:
                continue
            if observation.id in captured_history:
                blocked = RatingHeldSource(
                    observation_id=observation.id,
                    source_version_sha256=None,
                    reason=RatingHoldReason.SOURCE_IDENTITY_MISMATCH,
                )
                if held is None:
                    raise RatingInputsUnavailable((blocked,))
                held.append(blocked)
                continue
            starts = [
                nepal_day_start(block.from_date)
                for block in original.blocks
                if nepal_day_start(block.from_date) <= observation.timestamp
            ]
            decision = None
            approved: ApprovedRating | None = None
            file = selected
            proof = reference
            try:
                if binding.dated_selection:
                    selection = resolve_rating_selection(
                        schedule, observation.timestamp
                    )
                    approved = snapshots.get(selection.id)
                    if approved is None:
                        raise ValueError("selected rating proof is unavailable")
                    curve, file, proof = (
                        approved.curve,
                        approved.file,
                        approved.reference,
                    )
                    decision = approved.evidence
                    if decision is None and curve != _legacy_curve(
                        starts, curves, observation.timestamp
                    ):
                        raise ValueError(
                            "legacy baseline block lacks its exact binding"
                        )
                else:
                    curve = _legacy_curve(starts, curves, observation.timestamp)
            except ValueError:
                if not binding.dated_selection or held is None:
                    raise
                held.append(
                    RatingHeldSource(
                        observation_id=observation.id,
                        timestamp=observation.timestamp,
                        source_version_sha256=None,
                        reason=RatingHoldReason.REFERENCE_UNAVAILABLE,
                    )
                )
                continue
            feed: NativeFeedCustody | NativeCaptureFeed
            if binding.evidence_mode is RatingEvidenceMode.NATIVE_CAPTURE:
                legacy = (
                    _select_approved_legacy(
                        conn,
                        binding,
                        observation,
                        curve,
                        file,
                        at=at,
                    )
                    if decision is None
                    else None
                )
                if legacy is not None:
                    result.append(legacy)
                    continue
                if read_stored:
                    capture = historic_captures.get(observation.id)
                    stored = _find_dated_conversion(
                        historic_conversions.get(capture.id, [])
                        if capture is not None
                        else [],
                        approved=approved,
                        capture=capture,
                        at=at,
                    )
                    if stored is not None:
                        result.append(stored)
                    elif held is not None:
                        needs_backfill = (
                            approved is not None
                            and capture is not None
                            and _needs_dated_backfill(conn, capture, approved)
                        )
                        held.append(
                            RatingHeldSource(
                                observation_id=observation.id,
                                timestamp=observation.timestamp,
                                source_version_sha256=capture.source_version.version_sha256
                                if capture is not None
                                else None,
                                reason=(
                                    RatingHoldReason.MISSING_CAPTURE
                                    if capture is None
                                    else RatingHoldReason.BACKFILL_REQUIRED
                                    if needs_backfill
                                    else RatingHoldReason.CONVERSION_UNAVAILABLE
                                ),
                            )
                        )
                    continue
                try:
                    version = CapturedSourceVersion(
                        tenant_id=binding.tenant_id,
                        station_id=binding.station_id,
                        observation_id=observation.id,
                        measurement=measurement_snapshot(observation),
                        provider=CanonicalProviderIdentity.parse(
                            dhm.endpoint,
                            matches[0].api_station_id,
                        ),
                        level_reference=CapturedLevelReference(level_reference),
                    )
                except ValueError:
                    version = None
                captured = (
                    resolve_native_captures(
                        conn,
                        (version,),
                        at=at if binding.dated_selection else None,
                    )
                    if version
                    else ()
                )
                if not captured:
                    missing = RatingHeldSource(
                        observation_id=observation.id,
                        timestamp=observation.timestamp,
                        source_version_sha256=version.version_sha256
                        if version
                        else None,
                        reason=RatingHoldReason.MISSING_CAPTURE,
                    )
                    if held is None:
                        raise RatingInputsUnavailable((missing,))
                    held.append(missing)
                    continue
                if (
                    approved is not None
                    and not binding.dated_backfill
                    and _needs_dated_backfill(conn, captured[0], approved)
                ):
                    capture = captured[0]
                    history = _dated_conversion_history(
                        conn,
                        binding,
                        {observation.id: capture},
                        at=at,
                    )
                    if (
                        _find_dated_conversion(
                            history.get(capture.id, []),
                            approved=approved,
                            capture=capture,
                            at=at,
                        )
                        is None
                    ):
                        pending = RatingHeldSource(
                            observation_id=observation.id,
                            timestamp=observation.timestamp,
                            source_version_sha256=capture.source_version.version_sha256,
                            reason=RatingHoldReason.BACKFILL_REQUIRED,
                        )
                        if held is None:
                            raise RatingInputsUnavailable((pending,))
                        held.append(pending)
                    continue
                feed = NativeCaptureFeed(capture=captured[0])
            else:
                if (
                    binding.custody_start is None
                    or binding.custody_end is None
                    or binding.custody_reference is None
                ):
                    raise RatingEvidenceError(
                        RatingHoldReason.MISSING_CAPTURE,
                        "legacy custody is unavailable",
                    )
                feed = NativeFeedCustody(
                    tenant_id=binding.tenant_id,
                    station_id=binding.station_id,
                    endpoint=dhm.endpoint,
                    api_station_id=matches[0].api_station_id,
                    evidence_reference=binding.custody_reference,
                    start=binding.custody_start,
                    end=binding.custody_end,
                )
            result.append(
                derive_rating_sample(
                    observation,
                    curve,
                    file_id=file["id"],
                    file_sha256=file["sha256"],
                    delivered_on=file["delivered_on"].isoformat(),
                    feed=feed,
                    reference=proof,
                    at=at,
                    selection=decision,
                )
            )
        return tuple(result)


def _legacy_curve(
    starts: list[UtcDatetime],
    curves: list[RatingCurve],
    timestamp: UtcDatetime,
) -> RatingCurve:
    if not starts:
        raise RatingEvidenceError(
            RatingHoldReason.REFERENCE_UNAVAILABLE,
            "selected delivery has no eligible historical block",
        )
    selected_start = max(starts)
    if starts.count(selected_start) != 1 or not any(
        c.valid_from == selected_start for c in curves
    ):
        raise ValueError("selected historical rating block is invalid; no fallback")
    return select_eligible_rating(curves, timestamp)


def _native_discharge_gaps(
    conn: sa.Connection,
    binding: NativeRatingBinding,
    water_levels: list[Observation],
    *,
    start: UtcDatetime,
    end: UtcDatetime,
    at: UtcDatetime,
) -> list[Observation]:
    from sapphire_flow.services.hindcast_inputs import source_fetch_bounds
    from sapphire_flow.services.rating_inputs import (
        accepted_discharge_periods,
        accepted_rating_labels,
    )
    from sapphire_flow.types.forecast_period import ForecastPeriodDefinition
    from sapphire_flow.types.time_grid import PeriodLabel

    grid = binding.native_level_grid
    assert grid is not None
    period = ForecastPeriodDefinition(
        grid=grid,
        label=PeriodLabel.START,
        aggregation=AggregationMethod.MEAN,
    )
    lo, hi = source_fetch_bounds(start, end, binding.accepted_source_periods)
    observations = PgObservationStore(conn).fetch_observations(
        station_id=binding.station_id,
        parameter="discharge",
        start=lo,
        end=hi,
        qc_status=QcStatus.QC_PASSED,
    )
    accepted = accepted_discharge_periods(
        observations, binding=binding, period=period, issue=at
    )
    covered = accepted_rating_labels(accepted, period=period, issue=at)
    return [
        row for row in water_levels if period.grid.floor(row.timestamp) not in covered
    ]


def _dated_conversion_history(
    conn: sa.Connection,
    binding: NativeRatingBinding,
    captures: dict[ObservationId, NativeCapture],
    *,
    at: UtcDatetime,
) -> dict[UUID, list[sa.RowMapping]]:
    table = rating_derived_discharge
    stored: dict[UUID, list[sa.RowMapping]] = {}
    rows = conn.execute(
        sa.select(table)
        .where(
            table.c.tenant_id == binding.tenant_id,
            table.c.station_id == binding.station_id,
            table.c.capture_id.in_([capture.id for capture in captures.values()]),
            table.c.recorded_at <= at,
        )
        .order_by(table.c.recorded_at.desc(), table.c.stored_order.desc())
    ).mappings()
    for row in rows:
        stored.setdefault(row["capture_id"], []).append(row)
    return stored


def _needs_dated_backfill(
    conn: sa.Connection, capture: NativeCapture, approval: ApprovedRating
) -> bool:
    if approval.event["kind"] != "approve":
        return False
    registered_at = conn.scalar(
        sa.select(native_measurement_captures.c.registered_at).where(
            native_measurement_captures.c.id == capture.id,
        )
    )
    return registered_at is None or registered_at < approval.event["recorded_at"]


def _find_dated_conversion(
    rows: list[sa.RowMapping],
    *,
    approved: ApprovedRating | None,
    capture: NativeCapture | None,
    at: UtcDatetime,
) -> RatingDerivedDischarge | None:
    if approved is None or capture is None:
        return None
    feed = NativeCaptureFeed(capture=capture)
    if (
        feed.endpoint != approved.event["series"]["endpoint"]
        or feed.api_station_id != approved.event["series"]["api_station_id"]
        or capture.source_version.level_reference.value
        != approved.event["series"]["level_reference"]
    ):
        return None
    expected_selection = (
        approved.evidence or "newest_delivery_then_latest_eligible_start"
    )
    for row in rows:
        if (
            row["rating_curve_id"] != approved.curve.id
            or row["file_id"] != approved.file["id"]
        ):
            continue
        data = json.loads(row["content"])
        if (
            canonical_content(data["selection"])
            != canonical_content(expected_selection)
            or canonical_content(data["reference"])
            != canonical_content(asdict(approved.reference))
            or canonical_content(data["curve"])
            != curve_snapshot(approved.curve).content
            or canonical_content(data["feed"]) != canonical_content(feed.content)
            or data["file_sha256"] != approved.file["sha256"]
        ):
            continue
        record = RatingDerivedDischarge(
            tenant_id=row["tenant_id"],
            station_id=row["station_id"],
            observation_id=row["observation_id"],
            rating_curve_id=row["rating_curve_id"],
            file_id=row["file_id"],
            timestamp=ensure_utc(row["timestamp"]),
            discharge=row["discharge"],
            rejection=row["rejection"],
            content=row["content"],
            warnings=tuple(data["warnings"]),
            capture_id=capture.id,
            evidence_version=2,
            recorded_at=ensure_utc(row["recorded_at"]),
        )
        if (
            record.fingerprint != row["fingerprint"]
            or record.recorded_at is None
            or record.recorded_at > at
        ):
            raise ValueError(
                "stored dated conversion disagrees with its fingerprint or cutoff"
            )
        return record
    return None
