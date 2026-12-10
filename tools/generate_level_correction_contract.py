#!/usr/bin/env python3
"""Writes docs/api/level-correction-openapi.json: `app.openapi()` filtered to the
`/api/v1/stations/{station_id}/level-correction` prefix. It holds only routes that
exist, so each level-correction milestone that adds a route regenerates it.

Usage::

    uv run python tools/generate_level_correction_contract.py
"""

from __future__ import annotations

import json
from pathlib import Path

from sapphire_flow.api.level_correction_contract import build_level_correction_openapi

_OUTPUT = (
    Path(__file__).resolve().parent.parent / "docs/api/level-correction-openapi.json"
)


def main() -> None:
    _OUTPUT.write_text(
        json.dumps(build_level_correction_openapi(), indent=2, sort_keys=True) + "\n"
    )
    print(f"wrote {_OUTPUT}")


if __name__ == "__main__":
    main()
