from __future__ import annotations

import re
from dataclasses import dataclass, replace
from enum import Enum
from typing import TYPE_CHECKING, Literal, cast

if TYPE_CHECKING:
    from sapphire_flow.types.domain import StationThreshold
    from sapphire_flow.types.historical_forcing import RawHistoricalForcing
    from sapphire_flow.types.observation import Observation
    from sapphire_flow.types.operational_weather import WeatherUse
    from sapphire_flow.types.operational_weather_v2 import WeatherUseV2
    from sapphire_flow.types.weather import WeatherForecastRecord
    from sapphire_flow.types.weather_gap import WeatherGapFill


class EvidenceStatus(Enum):
    COMPLETE = "complete"
    INCOMPLETE = "evidence_incomplete"


IMAGE_ARCHIVE_GAP = "runtime_image_bytes_unpinned"
MODEL_CONFIG_ARCHIVE_GAP = "external_model_config_bytes_unpinned"
PROTECTED_ARCHIVE_GAPS = frozenset(
    {IMAGE_ARCHIVE_GAP, f"{IMAGE_ARCHIVE_GAP};{MODEL_CONFIG_ARCHIVE_GAP}"}
)


def external_model_config_digests(value: object) -> frozenset[str]:
    if not isinstance(value, list):
        raise ValueError("Expected a list of external model configuration digests")
    digests: set[str] = set()
    for digest in cast("list[object]", value):
        if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
            raise ValueError("Invalid external model configuration digest")
        digests.add(digest)
    return frozenset(digests)


@dataclass(frozen=True, kw_only=True, slots=True)
class StationSourceEvidence:
    observations: tuple[Observation, ...] = ()
    freshness_observations: tuple[Observation, ...] = ()
    historical_forcing: tuple[RawHistoricalForcing, ...] = ()
    future_weather: tuple[WeatherForecastRecord, ...] = ()
    tail_weather: tuple[WeatherForecastRecord, ...] = ()
    weather_use: WeatherUse | WeatherUseV2 | None = None
    weather_gap_fills: tuple[WeatherGapFill, ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class ForecastEvidence:
    status: EvidenceStatus
    manifest_json: str
    snapshot: bytes | None
    snapshot_sha256: str | None
    artifact: bytes | None
    artifact_sha256: str | None
    reason: str | None = None
    thresholds: tuple[StationThreshold, ...] | None = None
    weather_evidence_version: Literal[1, 2] | None = None

    def __post_init__(self) -> None:
        if self.status is EvidenceStatus.COMPLETE and (
            self.snapshot is None or self.snapshot_sha256 is None
        ):
            raise ValueError("complete forecast evidence requires a snapshot")
        if self.status is EvidenceStatus.INCOMPLETE and not self.reason:
            raise ValueError("incomplete forecast evidence requires a reason")

    def with_thresholds(
        self, thresholds: tuple[StationThreshold, ...]
    ) -> ForecastEvidence:
        return replace(self, thresholds=thresholds)


@dataclass(frozen=True, kw_only=True, slots=True)
class PersistedForecastEvidence:
    status: EvidenceStatus
    manifest_json: str
    snapshot: bytes | None
    snapshot_sha256: str | None
    artifact: bytes | None
    artifact_sha256: str | None
    thresholds_json: str | None
    reason: str | None


def incomplete_evidence(reason: str) -> ForecastEvidence:
    return ForecastEvidence(
        status=EvidenceStatus.INCOMPLETE,
        manifest_json="{}",
        snapshot=None,
        snapshot_sha256=None,
        artifact=None,
        artifact_sha256=None,
        reason=reason,
    )
