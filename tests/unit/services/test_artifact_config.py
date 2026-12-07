from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from sapphire_flow.exceptions import ArtifactIntegrityError
from sapphire_flow.services.artifact_config import require_matching_artifact_config
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.ids import ModelId
from tests.fakes.fake_stores import FakeModelArtifactStore


@pytest.mark.parametrize("stored", ["a" * 64, "b" * 64, None])
def test_external_artifact_requires_matching_binding(stored: str | None) -> None:
    model_id = ModelId("cmal_small")
    as_of = ensure_utc(datetime(2026, 12, 1, tzinfo=UTC))
    store = FakeModelArtifactStore()
    artifact = store.store_artifact(
        model_id, b"checkpoint", as_of, as_of, as_of, serving_config_sha256=stored
    )
    model = SimpleNamespace(
        deployment_runtime={"device": "cpu"}, serving_config_sha256="a" * 64
    )

    if stored == model.serving_config_sha256:
        require_matching_artifact_config(model, model_id, store, artifact.artifact_id)
    else:
        with pytest.raises(
            ArtifactIntegrityError, match="no matching serving configuration"
        ):
            require_matching_artifact_config(
                model, model_id, store, artifact.artifact_id
            )
