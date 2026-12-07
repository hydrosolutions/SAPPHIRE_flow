from __future__ import annotations

from typing import TYPE_CHECKING

from sapphire_flow.exceptions import ArtifactIntegrityError

if TYPE_CHECKING:
    from sapphire_flow.protocols.stores import ModelArtifactStore
    from sapphire_flow.types.ids import ArtifactId, ModelId


def require_matching_artifact_config(
    model: object,
    model_id: ModelId,
    artifact_store: ModelArtifactStore,
    artifact_id: ArtifactId,
) -> None:
    if not isinstance(getattr(model, "deployment_runtime", None), dict):
        return
    record = artifact_store.fetch_artifact_record(artifact_id)
    if record is None or record.model_id != model_id:
        raise ArtifactIntegrityError(
            f"Artifact {artifact_id} does not belong to {model_id}"
        )
    recorded = record.serving_config_sha256
    imported = record.imported_config_sha256
    expected = getattr(model, "serving_config_sha256", None)
    if recorded is not None and imported is not None and recorded != imported:
        raise ArtifactIntegrityError(
            f"Artifact {artifact_id} has conflicting configuration provenance"
        )
    if expected is None or (recorded or imported) != expected:
        raise ArtifactIntegrityError(
            f"Artifact {artifact_id} has no matching serving configuration "
            f"for {model_id}"
        )
