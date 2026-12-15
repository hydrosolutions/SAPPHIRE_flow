"""The preview digest of a level correction (Stage 2 M2-write, F4).

SHA-256 over canonical JSON of the proposal and the evidence it rests on (rating
curve ids and versions, reference-delivery ids), followed by the exact sorted
`(timestamp, value, qc_status)` rows of the automatic and manual readings inside
the fit window and checked range, hashed one row at a time. New readings after the
fit window do not change it; a changed value or qc status inside it does."""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime

    from sapphire_flow.api.level_correction_diagnosis import DiagnosisReader
    from sapphire_flow.types.level_correction import LevelCorrection
    from sapphire_flow.types.rating_curve import RatingCurve


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def preview_digest(
    reader: DiagnosisReader,
    record: LevelCorrection,
    curves: Sequence[RatingCurve],
) -> str:
    """`curves` is the one list the request read (pairing uses the same list)."""
    curve_keys = sorted((str(c.id), c.version) for c in curves)
    header = {
        "station_id": str(record.station_id),
        "method": record.method,
        "basis": record.basis,
        "offset_m": record.offset_m,
        "offset_end_m": record.offset_end_m,
        "slope": record.slope,
        "pivot_stage_m": record.pivot_stage_m,
        "range_min_m": record.range_min_m,
        "range_max_m": record.range_max_m,
        "valid_from": _iso(record.valid_from),
        "valid_to": _iso(record.valid_to),
        "fit_start": _iso(record.fit_start),
        "fit_end": _iso(record.fit_end),
        "rating_curves": curve_keys,
        "reference_deliveries": reader.reference_deliveries(record.station_id),
    }
    digest = hashlib.sha256(
        json.dumps(header, sort_keys=True, separators=(",", ":")).encode()
    )
    if record.fit_start is not None and record.fit_end is not None:
        stage_range = (
            None
            if record.range_min_m is None or record.range_max_m is None
            else (record.range_min_m, record.range_max_m)
        )
        for tag, rows in (
            (
                "automatic",
                reader.digest_automatic(
                    record.station_id, record.fit_start, record.fit_end, stage_range
                ),
            ),
            (
                "manual",
                reader.digest_manual(
                    record.station_id, record.fit_start, record.fit_end, stage_range
                ),
            ),
        ):
            digest.update(f"\n{tag}\n".encode())
            for timestamp, value, state in rows:
                digest.update(f"{timestamp.isoformat()}|{value!r}|{state}\n".encode())
    return digest.hexdigest()
