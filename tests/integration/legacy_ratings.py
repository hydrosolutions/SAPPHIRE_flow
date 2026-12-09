"""Seed rating curves for migration tests running before dated selection."""

from __future__ import annotations

import json
from dataclasses import asdict
from typing import TYPE_CHECKING

import sqlalchemy as sa

if TYPE_CHECKING:
    from sapphire_flow.types.rating_curve import RatingCurve


def store_legacy_rating_curve(conn: sa.Connection, curve: RatingCurve) -> None:
    conn.execute(
        sa.text(
            "INSERT INTO rating_curves (id, station_id, version, valid_from, "
            "valid_to, points, interpolation, uploaded_by, created_at, delivery_id, "
            "rating_type_label) VALUES (:id, :station_id, :version, "
            ":valid_from, :valid_to, CAST(:points AS jsonb), "
            ":interpolation, :uploaded_by, :created_at, :delivery_id, "
            ":rating_type_label)"
        ),
        {
            **asdict(curve),
            "points": json.dumps(curve.points),
            "interpolation": curve.interpolation.value,
        },
    )
