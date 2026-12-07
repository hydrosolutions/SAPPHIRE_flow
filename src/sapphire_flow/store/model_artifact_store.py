# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

import sqlalchemy as sa

from sapphire_flow.db.metadata import (
    model_artifact_provenance,
    model_artifacts,
    station_group_members,
)
from sapphire_flow.exceptions import ArtifactIntegrityError
from sapphire_flow.store._helpers import utc_from_row, utc_or_none
from sapphire_flow.types.enums import ModelArtifactStatus, TrainingProvenance
from sapphire_flow.types.ids import ArtifactId, ModelId, StationGroupId, StationId
from sapphire_flow.types.model import (
    ModelArtifactRecord,
    StoredArtifact,
    validate_training_provenance,
)

if TYPE_CHECKING:
    from sapphire_flow.types.datetime import UtcDatetime


class PgModelArtifactStore:
    def __init__(self, conn: sa.Connection, artifact_dir: Path) -> None:
        self._conn = conn
        self._artifact_dir = artifact_dir

    def _read_and_verify(
        self, aid: ArtifactId, artifact_path: str, sha256_hash: str
    ) -> bytes:
        resolved = Path(artifact_path).resolve()
        if not resolved.is_relative_to(self._artifact_dir.resolve()):
            raise ArtifactIntegrityError(
                f"artifact path {artifact_path!r} is outside artifact_dir"
            )
        stored = resolved.read_bytes()
        actual = hashlib.sha256(stored).hexdigest()
        if actual != sha256_hash:
            raise ArtifactIntegrityError(
                f"SHA-256 mismatch for artifact {aid}: "
                f"expected {sha256_hash}, got {actual}"
            )
        return stored

    def store_artifact(
        self,
        model_id: ModelId,
        artifact_bytes: bytes,
        training_period_start: UtcDatetime | None,
        training_period_end: UtcDatetime | None,
        trained_at: UtcDatetime | None,
        *,
        training_provenance: TrainingProvenance = TrainingProvenance.KNOWN,
        serving_config_sha256: str | None = None,
        station_id: StationId | None = None,
        group_id: StationGroupId | None = None,
        status: ModelArtifactStatus = ModelArtifactStatus.TRAINING,
    ) -> StoredArtifact:
        validate_training_provenance(
            training_provenance, trained_at, training_period_start, training_period_end
        )
        aid = ArtifactId(uuid4())
        sha256 = hashlib.sha256(artifact_bytes).hexdigest()
        safe_model_dir = Path(str(model_id)).name
        artifact_path = self._artifact_dir / safe_model_dir / f"{aid}.bin"
        artifact_path.parent.mkdir(parents=True, exist_ok=True)
        artifact_path.write_bytes(artifact_bytes)

        # The file above is written before this INSERT. If the INSERT itself
        # fails (e.g. an FK violation on model_id, a check-constraint
        # violation, ...) the caller has no row and therefore no path to
        # clean up — self-heal HERE rather than leaking an orphan file that
        # only a caller who already knows our internal path scheme could
        # find (Plan 157 T3 fixer round, finding G8).
        try:
            self._conn.execute(
                sa.insert(model_artifacts).values(
                    id=aid,
                    model_id=model_id,
                    station_id=station_id,
                    group_id=group_id,
                    status=status.value,
                    artifact_path=str(artifact_path),
                    sha256_hash=sha256,
                    serving_config_sha256=serving_config_sha256,
                    training_period_start=training_period_start,
                    training_period_end=training_period_end,
                    trained_at=trained_at,
                    training_provenance=training_provenance.value,
                    promoted_at=None,
                    promoted_by=None,
                    superseded_at=None,
                )
            )
        except Exception:
            artifact_path.unlink(missing_ok=True)
            raise
        return StoredArtifact(
            artifact_id=aid, sha256_hash=sha256, artifact_path=str(artifact_path)
        )

    def fetch_artifact(
        self, artifact_id: ArtifactId
    ) -> tuple[ArtifactId, bytes] | None:
        row = (
            self._conn.execute(
                sa.select(
                    model_artifacts.c.artifact_path,
                    model_artifacts.c.sha256_hash,
                ).where(model_artifacts.c.id == artifact_id)
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            return None
        stored = self._read_and_verify(
            artifact_id, row["artifact_path"], row["sha256_hash"]
        )
        return artifact_id, stored

    def fetch_active_artifact(
        self,
        model_id: ModelId,
        *,
        station_id: StationId | None = None,
        group_id: StationGroupId | None = None,
    ) -> tuple[ArtifactId, bytes] | None:
        conditions = [
            model_artifacts.c.model_id == model_id,
            model_artifacts.c.status == ModelArtifactStatus.ACTIVE.value,
        ]
        if station_id is not None:
            conditions.append(model_artifacts.c.station_id == station_id)
        if group_id is not None:
            conditions.append(model_artifacts.c.group_id == group_id)

        row = (
            self._conn.execute(
                sa.select(
                    model_artifacts.c.id,
                    model_artifacts.c.artifact_path,
                    model_artifacts.c.sha256_hash,
                ).where(sa.and_(*conditions))
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            return None
        aid = ArtifactId(row["id"])
        stored = self._read_and_verify(aid, row["artifact_path"], row["sha256_hash"])
        return (aid, stored)

    def _active_artifact_row_for_station(
        self,
        station_id: StationId,
        model_id: ModelId,
    ) -> sa.engine.row.RowMapping | None:
        """The query `fetch_active_artifact_for_station` and
        `fetch_active_artifact_id_for_station` (Plan 402 T2) share — the
        station's own active artifact first, else an active group artifact of
        a group the station belongs to."""
        # Branch 1 (priority 0): direct station-scoped match
        direct = sa.select(
            model_artifacts.c.id,
            model_artifacts.c.artifact_path,
            model_artifacts.c.sha256_hash,
            sa.literal(0).label("priority"),
        ).where(
            sa.and_(
                model_artifacts.c.station_id == station_id,
                model_artifacts.c.model_id == model_id,
                model_artifacts.c.status == ModelArtifactStatus.ACTIVE.value,
            )
        )

        # Branch 2 (priority 1): group-scoped match via group membership
        group_subq = sa.select(station_group_members.c.group_id).where(
            station_group_members.c.station_id == station_id
        )
        via_group = sa.select(
            model_artifacts.c.id,
            model_artifacts.c.artifact_path,
            model_artifacts.c.sha256_hash,
            sa.literal(1).label("priority"),
        ).where(
            sa.and_(
                model_artifacts.c.group_id.in_(group_subq),
                model_artifacts.c.model_id == model_id,
                model_artifacts.c.status == ModelArtifactStatus.ACTIVE.value,
            )
        )

        union_stmt = sa.union_all(direct, via_group).subquery()
        stmt = (
            sa.select(
                union_stmt.c.id,
                union_stmt.c.artifact_path,
                union_stmt.c.sha256_hash,
            )
            .order_by(union_stmt.c.priority)
            .limit(1)
        )
        return self._conn.execute(stmt).mappings().one_or_none()

    def fetch_active_artifact_for_station(
        self,
        station_id: StationId,
        model_id: ModelId,
    ) -> tuple[ArtifactId, bytes] | None:
        row = self._active_artifact_row_for_station(station_id, model_id)
        if row is None:
            return None
        aid = ArtifactId(row["id"])
        stored = self._read_and_verify(aid, row["artifact_path"], row["sha256_hash"])
        return (aid, stored)

    def fetch_active_artifact_id_for_station(
        self,
        station_id: StationId,
        model_id: ModelId,
    ) -> ArtifactId | None:
        """Plan 402 T2: the same resolution as
        `fetch_active_artifact_for_station`, minus the artifact-bytes read —
        the skill endpoint needs only the id."""
        row = self._active_artifact_row_for_station(station_id, model_id)
        return ArtifactId(row["id"]) if row is not None else None

    def fetch_artifact_record(
        self, artifact_id: ArtifactId
    ) -> ModelArtifactRecord | None:
        row = (
            self._conn.execute(
                sa.select(
                    model_artifacts,
                    model_artifact_provenance.c.config_hash.label(
                        "imported_config_sha256"
                    ),
                )
                .outerjoin(
                    model_artifact_provenance,
                    model_artifact_provenance.c.artifact_id == model_artifacts.c.id,
                )
                .where(model_artifacts.c.id == artifact_id)
            )
            .mappings()
            .one_or_none()
        )
        return _row_to_record(row) if row is not None else None

    def fetch_artifacts_by_status(
        self,
        model_id: ModelId,
        status: ModelArtifactStatus,
        *,
        station_id: StationId | None = None,
        group_id: StationGroupId | None = None,
    ) -> list[ArtifactId]:
        conditions = [
            model_artifacts.c.model_id == model_id,
            model_artifacts.c.status == status.value,
        ]
        if station_id is not None:
            conditions.append(model_artifacts.c.station_id == station_id)
        if group_id is not None:
            conditions.append(model_artifacts.c.group_id == group_id)

        rows = self._conn.execute(
            sa.select(model_artifacts.c.id).where(sa.and_(*conditions))
        ).all()
        return [ArtifactId(row[0]) for row in rows]

    def transition_artifact_status(
        self,
        artifact_id: ArtifactId,
        new_status: ModelArtifactStatus,
        promoted_by: UUID | None = None,
    ) -> None:
        now = sa.func.now()
        updates: dict[str, object] = {"status": new_status.value}

        if new_status == ModelArtifactStatus.ACTIVE:
            updates["promoted_at"] = now
            updates["promoted_by"] = promoted_by
        elif new_status == ModelArtifactStatus.SUPERSEDED:
            updates["superseded_at"] = now

        self._conn.execute(
            sa.update(model_artifacts)
            .where(model_artifacts.c.id == artifact_id)
            .values(**updates)
        )


def _row_to_record(row: sa.engine.row.RowMapping) -> ModelArtifactRecord:
    return ModelArtifactRecord(
        id=ArtifactId(row["id"]),
        model_id=ModelId(row["model_id"]),
        station_id=(
            StationId(row["station_id"]) if row["station_id"] is not None else None
        ),
        group_id=(
            StationGroupId(row["group_id"]) if row["group_id"] is not None else None
        ),
        status=ModelArtifactStatus(row["status"]),
        artifact_path=row["artifact_path"],
        sha256_hash=row["sha256_hash"],
        training_period_start=utc_or_none(row["training_period_start"]),
        training_period_end=utc_or_none(row["training_period_end"]),
        trained_at=utc_or_none(row["trained_at"]),
        promoted_at=utc_or_none(row["promoted_at"]),
        promoted_by=row["promoted_by"],
        superseded_at=utc_or_none(row["superseded_at"]),
        created_at=utc_from_row(row["created_at"]),
        training_provenance=TrainingProvenance(row["training_provenance"]),
        serving_config_sha256=row["serving_config_sha256"],
        imported_config_sha256=row["imported_config_sha256"],
    )
