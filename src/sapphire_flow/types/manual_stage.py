"""Manual staff-gauge stage, held apart from `observations` (Plan 545 M0)."""

from __future__ import annotations

from typing import Literal

StageReference = Literal["assumed_same_as_rating", "confirmed_same_as_rating"]
"""The reference a delivered stage file declares. The GHT-to-rating datum is
believed identical; the importer records the claim and never transforms stage."""
