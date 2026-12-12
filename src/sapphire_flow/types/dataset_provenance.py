from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, get_args

from sapphire_flow.types.enums import ObservationSource

if TYPE_CHECKING:
    from sapphire_flow.types.ids import RatingCurveId

ValueSource = Literal[
    "calculated_from_level",
    "delivered",
    "manual_import",
    "measured_feed",
    "component_derived",
    "mixed",
]

VALUE_SOURCES: tuple[str, ...] = get_args(ValueSource)

DEFAULT_DELIVERED_LABEL = "delivered file"


def classify_value_source(
    source: ObservationSource, delivery_id: str | None
) -> ValueSource:
    match source:
        case ObservationSource.RATING_CURVE_DERIVED:
            return "calculated_from_level"
        case ObservationSource.MANUAL_IMPORT:
            return "delivered" if delivery_id else "manual_import"
        case ObservationSource.MEASURED:
            return "measured_feed"
        case ObservationSource.COMPONENT_DERIVED:
            return "component_derived"


def display_label(value_source: str, provider: str | None) -> str:
    """Operator-facing label; the provider name comes only from deployment config."""
    if value_source == "delivered":
        return provider or DEFAULT_DELIVERED_LABEL
    return value_source.replace("_", " ")


@dataclass(frozen=True, kw_only=True, slots=True)
class DatasetProvenance:
    """Where one value came from. Lives beside the target frame, never in it.

    ``correction_version`` stays empty until corrections are used in training (M-D).
    """

    value_source: ValueSource
    delivery_id: str | None
    rating_curve_id: RatingCurveId | None
    rating_curve_version: int | None
    correction_version: str | None = None
