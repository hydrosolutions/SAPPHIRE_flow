from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from sapphire_flow.db.metadata import (
    rating_delivery_curves,
    rating_delivery_files,
    rating_selections,
)
from sapphire_flow.services.rating_selection import RatingSelection
from sapphire_flow.store.rating_curve_store import PgRatingCurveStore
from sapphire_flow.store.rating_reference_store import (
    PgRatingReferenceStore,
    parse_reference_evidence,
)
from sapphire_flow.store.station_store import PgStationStore
from sapphire_flow.store.tenant_store import PgTenantStore
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.ids import RatingCurveId
from sapphire_flow.types.native_capture import canonical_provider_endpoint
from sapphire_flow.types.rating_reference import (
    OwnerAssumedZeroReference,
    RatingReferenceProof,
    assumed_curve_content,
    canonical_content,
    curve_snapshot,
)

if TYPE_CHECKING:
    from uuid import UUID

    from sapphire_flow.config.dhm import DhmConfig
    from sapphire_flow.config.provisional_rating import NativeRatingBinding
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.ids import RatingReferenceProofId, StationId, TenantId
    from sapphire_flow.types.rating_curve import RatingCurve
    from sapphire_flow.types.rating_reference import RatingReferenceEvidence


def rating_series(dhm: DhmConfig, station_code: str) -> dict[str, str | int]:
    (binding,) = (item for item in dhm.bindings if item.station_code == station_code)
    return {
        "endpoint": canonical_provider_endpoint(dhm.endpoint),
        "api_station_id": binding.api_station_id,
        "level_reference": binding.level_reference,
        "level_unit": "m",
    }


def _reference_time(reference: RatingReferenceEvidence) -> UtcDatetime:
    if isinstance(reference, OwnerAssumedZeroReference):
        return reference.binding_at
    return reference.verified_at


def validate_selection_reference(
    reference: RatingReferenceEvidence,
    curve: RatingCurve,
    tenant_id: TenantId,
    series: dict[str, str | int],
    at: UtcDatetime,
) -> None:
    if (
        reference.tenant_id != tenant_id
        or reference.station_id != curve.station_id
        or reference.rating_curve_id != curve.id
        or canonical_provider_endpoint(reference.endpoint) != series["endpoint"]
        or reference.api_station_id != series["api_station_id"]
        or reference.level_unit != series["level_unit"]
        or _reference_time(reference) > at
        or (
            isinstance(reference, RatingReferenceProof)
            and reference.level_reference != series["level_reference"]
        )
        or assumed_curve_content(reference.curve.content)
        != curve_snapshot(curve).content
    ):
        raise ValueError("approved rating requires an exact scoped curve/reference")


@dataclass(frozen=True, kw_only=True, slots=True)
class ApprovedRating:
    selection: RatingSelection
    curve: RatingCurve
    file: sa.RowMapping
    reference: RatingReferenceEvidence
    event: sa.RowMapping

    @property
    def evidence(self) -> dict[str, object] | None:
        if self.event["kind"] == "baseline":
            return None
        return {
            "id": self.selection.id,
            "valid_from": self.selection.valid_from,
            "valid_to": self.selection.valid_to,
            "approved_at": ensure_utc(self.event["approved_at"]),
            "recorded_at": ensure_utc(self.event["recorded_at"]),
            "authority": self.event["authority"],
            "supersedes": self.selection.supersedes,
            "preliminary": self.event["preliminary"],
            "series": self.event["series"],
        }


class PgRatingSelectionStore:
    def __init__(self, conn: sa.Connection) -> None:
        self.conn = conn

    def baseline(
        self, tenant_id: TenantId, station_id: StationId
    ) -> sa.RowMapping | None:
        return (
            self.conn.execute(
                sa.select(rating_selections).where(
                    rating_selections.c.tenant_id == tenant_id,
                    rating_selections.c.station_id == station_id,
                    rating_selections.c.kind == "baseline",
                )
            )
            .mappings()
            .one_or_none()
        )

    def events_at(
        self, tenant_id: TenantId, station_id: StationId, at: UtcDatetime
    ) -> tuple[sa.RowMapping, ...]:
        events = (
            self.conn.execute(
                sa.select(rating_selections).where(
                    rating_selections.c.tenant_id == tenant_id,
                    rating_selections.c.station_id == station_id,
                    rating_selections.c.approved_at <= at,
                    sa.or_(
                        rating_selections.c.kind == "baseline",
                        rating_selections.c.recorded_at <= at,
                    ),
                )
            )
            .mappings()
            .all()
        )
        withdrawn = {
            event["target_id"] for event in events if event["kind"] == "withdraw"
        }
        return tuple(
            event
            for event in events
            if event["kind"] != "withdraw" and event["id"] not in withdrawn
        )

    def snapshot(self, event: sa.RowMapping, *, at: UtcDatetime) -> ApprovedRating:
        file = (
            self.conn.execute(
                sa.select(rating_delivery_files).where(
                    rating_delivery_files.c.id == event["file_id"],
                    rating_delivery_files.c.tenant_id == event["tenant_id"],
                    rating_delivery_files.c.station_id == event["station_id"],
                    rating_delivery_files.c.admitted_at <= at,
                )
            )
            .mappings()
            .one_or_none()
        )
        curve = PgRatingCurveStore(self.conn).fetch_curve_by_id(
            event["station_id"],
            event["curve_id"],
            include_dated=True,
        )
        reference = parse_reference_evidence(event["reference_content"])
        valid_from = ensure_utc(event["valid_from"])
        valid_to = ensure_utc(event["valid_to"]) if event["valid_to"] else None
        if (
            file is None
            or curve is None
            or curve.created_at > at
            or curve.valid_from != valid_from
            or curve.valid_to != valid_to
            or (event["kind"] == "approve" and event["reference_id"] != reference.id)
        ):
            raise ValueError("approved rating snapshot is unavailable at cutoff")
        validate_selection_reference(
            reference, curve, event["tenant_id"], event["series"], at
        )
        return ApprovedRating(
            selection=RatingSelection(
                id=event["id"],
                valid_from=valid_from,
                valid_to=valid_to,
                supersedes=event["target_id"],
            ),
            curve=curve,
            file=file,
            reference=reference,
            event=event,
        )

    def _prepare(
        self, binding: NativeRatingBinding, dhm: DhmConfig
    ) -> dict[str, str | int]:
        if (
            not self.conn.in_transaction()
            or self.conn.get_execution_options().get("isolation_level") == "AUTOCOMMIT"
            or not self.conn.scalar(
                sa.text(
                    "SELECT session_user = pg_get_userbyid(relowner) FROM pg_class "
                    "WHERE oid = 'public.rating_selections'::regclass"
                )
            )
        ):
            raise ValueError("rating approval requires an owner transaction")
        PgTenantStore(self.conn).lock_tenant(binding.tenant_id)
        station = PgStationStore(self.conn).fetch_station(binding.station_id)
        if (
            station is None
            or station.tenant_id != binding.tenant_id
            or station.code != binding.station_code
            or station.network != "dhm"
        ):
            raise ValueError("rating approval station scope mismatch")
        return rating_series(dhm, station.code)

    def pin_baseline(
        self,
        binding: NativeRatingBinding,
        dhm: DhmConfig,
        *,
        event_id: UUID,
        authority: str,
        now: UtcDatetime,
    ) -> None:
        series = self._prepare(binding, dhm)
        prior = self.baseline(binding.tenant_id, binding.station_id)
        reference = binding.reference
        files = (
            self.conn.execute(
                sa.select(rating_delivery_files)
                .where(
                    rating_delivery_files.c.station_id == binding.station_id,
                    rating_delivery_files.c.tenant_id == binding.tenant_id,
                )
                .order_by(rating_delivery_files.c.delivered_on.desc())
                .limit(2)
            )
            .mappings()
            .all()
            if prior is None
            else (self.snapshot(prior, at=now).file,)
        )
        if not files or (
            len(files) > 1 and files[0]["delivered_on"] == files[1]["delivered_on"]
        ):
            raise ValueError("baseline requires an unambiguous current delivery")
        self._approve(
            binding,
            series,
            event_id=event_id,
            file_id=files[0]["id"],
            reference=reference,
            baseline=True,
            target_id=None,
            preliminary=False,
            authority=authority,
            now=now,
        )

    def append_approval(
        self,
        binding: NativeRatingBinding,
        dhm: DhmConfig,
        *,
        event_id: UUID,
        file_id: UUID,
        reference_id: RatingReferenceProofId,
        target_id: UUID | None,
        preliminary: bool,
        authority: str,
        now: UtcDatetime,
    ) -> None:
        series = self._prepare(binding, dhm)
        self._require_target(binding, series, target_id, now)
        reference = PgRatingReferenceStore(self.conn).fetch_reference_evidence(
            reference_id
        )
        if reference is None:
            raise ValueError("rating approval requires a protected reference proof")
        self._approve(
            binding,
            series,
            event_id=event_id,
            file_id=file_id,
            reference=reference,
            baseline=False,
            target_id=target_id,
            preliminary=preliminary,
            authority=authority,
            now=now,
        )

    def append_withdrawal(
        self,
        binding: NativeRatingBinding,
        dhm: DhmConfig,
        *,
        event_id: UUID,
        target_id: UUID,
        authority: str,
        now: UtcDatetime,
    ) -> None:
        series = self._prepare(binding, dhm)
        self._require_target(binding, series, target_id, now)
        baseline = self.baseline(binding.tenant_id, binding.station_id)
        if baseline is not None and baseline["id"] == target_id:
            raise ValueError("the pinned rating baseline cannot be withdrawn")
        self._append(
            id=event_id,
            tenant_id=binding.tenant_id,
            station_id=binding.station_id,
            kind="withdraw",
            series=series,
            target_id=target_id,
            preliminary=False,
            authority=authority,
            approved_at=now,
        )

    def _require_target(
        self,
        binding: NativeRatingBinding,
        series: dict[str, str | int],
        target_id: UUID | None,
        now: UtcDatetime,
    ) -> None:
        baseline = self.baseline(binding.tenant_id, binding.station_id)
        if baseline is None or baseline["series"] != series:
            raise ValueError("rating approval requires the matching pinned baseline")
        active = self.events_at(binding.tenant_id, binding.station_id, now)
        if target_id is not None and not any(
            event["id"] == target_id for event in active
        ):
            raise ValueError("rating approval target is outside the eligible series")

    def _approve(
        self,
        binding: NativeRatingBinding,
        series: dict[str, str | int],
        *,
        event_id: UUID,
        file_id: UUID,
        reference: RatingReferenceEvidence,
        baseline: bool,
        target_id: UUID | None,
        preliminary: bool,
        authority: str,
        now: UtcDatetime,
    ) -> None:
        curve = PgRatingCurveStore(self.conn).fetch_curve_by_id(
            binding.station_id,
            RatingCurveId(reference.rating_curve_id),
            include_dated=True,
        )
        admitted_at = self.conn.scalar(
            sa.select(rating_delivery_files.c.admitted_at)
            .join(
                rating_delivery_curves,
                rating_delivery_curves.c.file_id == rating_delivery_files.c.id,
            )
            .where(
                rating_delivery_files.c.id == file_id,
                rating_delivery_files.c.tenant_id == binding.tenant_id,
                rating_delivery_files.c.station_id == binding.station_id,
                rating_delivery_curves.c.rating_curve_id == reference.rating_curve_id,
            )
        )
        if (
            curve is None
            or admitted_at is None
            or admitted_at > now
            or curve.created_at > now
        ):
            raise ValueError(
                "rating approval requires a validated native delivery link"
            )
        validate_selection_reference(reference, curve, binding.tenant_id, series, now)
        approved_at = (
            max(ensure_utc(admitted_at), curve.created_at, _reference_time(reference))
            if baseline
            else now
        )
        self._append(
            id=event_id,
            tenant_id=binding.tenant_id,
            station_id=binding.station_id,
            kind="baseline" if baseline else "approve",
            file_id=file_id,
            curve_id=curve.id,
            reference_id=None if baseline else reference.id,
            reference_content=canonical_content(asdict(reference)),
            series=series,
            valid_from=curve.valid_from,
            valid_to=curve.valid_to,
            target_id=target_id,
            preliminary=preliminary,
            authority=authority,
            approved_at=approved_at,
        )

    def _append(self, **values: object) -> None:
        self.conn.execute(
            insert(rating_selections)
            .values(**values)
            .on_conflict_do_nothing(index_elements=["id"])
        )
        row = (
            self.conn.execute(
                sa.select(rating_selections).where(
                    rating_selections.c.id == values["id"]
                )
            )
            .mappings()
            .one()
        )
        for key, value in values.items():
            if key == "series" and isinstance(row[key], str):
                actual: object = json.loads(row[key])
            else:
                actual = row[key]
            if actual != value:
                raise ValueError(
                    "rating selection identity already has different content"
                )
