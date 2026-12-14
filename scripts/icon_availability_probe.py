#!/usr/bin/env python3
"""Read-only probe: when does MeteoSwiss publish each ICON-CH2-EPS cycle, and complete?

Plan docs/plans/2026-12-12-forecast-cycle-schedule.md, T2. Run every 5 minutes
(launchd, scripts/launchd/ch.hydrosolutions.sapphire-icon-probe.plist). Only
normal STAC catalogue reads against the collection the adapter uses
(`adapters/meteoswiss_nwp.py`); no GRIB/asset downloads.

Per reference time (00/06/12/18Z) it appends ONE row to `<out>/icon_probe_cycles.csv`
once finished:
  (a) first poll at which the cycle is listed (and poll - reference),
  (b) item `created` / `updated` minus reference time (first/last allowlisted item,
      which item was last),
  (c) completeness of the allowlist (variable x step x ctrl|perturbed) at first
      listing, +15 min and +30 min.
A cycle already listed when the probe first sees it gets a row with status
`startup` (no first-listing time; one completeness snapshot only).

Needs only httpx (stdlib otherwise). The few adapter constants are vendored
(allowlist tokens, 120 h horizon, 1 h step); a unit test pins the tokens to the
adapter's PARAM_GROUPS. Items ordered by id: the walk jumps to a cycle with a
crafted cursor (base64 of "p=<MMDDYYYY>-<HHMM>-") and stops at its end. There is no
fallback: if the catalogue rejects the cursor the HTTP error propagates and the poll
fails (message on stderr, exit 1). A reference slot at least 8 h old, inside the
catalogue's range, with zero listed items gets ONE `ERROR` event line per slot
(remembered in the state file; stderr, exit 1 only on the poll that logs it). The
8 h threshold sits above the ~6.5 h at which the database holds a cycle.
"""

from __future__ import annotations

import argparse
import base64
import csv
import json
import re
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

STAC_BASE_URL = "https://data.geo.admin.ch/api/stac/v1"
STAC_COLLECTION = "ch.meteoschweiz.ogd-forecasting-icon-ch2"
ALLOWLIST_TOKENS: tuple[str, ...] = (
    "tot_prec",
    "t_2m",
)  # == adapter PARAM_GROUPS col 0
HORIZON_HOURS = 120
STEP_HOURS = 1
VARIANTS: tuple[str, ...] = ("ctrl", "perturbed")
CYCLE_HOURS: tuple[int, ...] = (0, 6, 12, 18)
CHECKPOINTS_MIN: tuple[int, ...] = (0, 15, 30)
MAX_PAGES = 400
REQUEST_PAUSE_S = 0.2

MAX_POLL_GAP = timedelta(minutes=20)
UNLISTED_ERROR_AFTER = timedelta(hours=8)
ERROR_PREFIX = "ERROR "
CSV_NAME = "icon_probe_cycles.csv"
STATE_NAME = "icon_probe_state.json"
CSV_COLUMNS: tuple[str, ...] = (
    "reference_time",
    "status",
    "first_listed_poll_utc",
    "first_listed_delay_min",
    "created_first_delay_min",
    "created_last_delay_min",
    "updated_last_delay_min",
    "last_item",
    "expires_minus_created_h",
    "expected_items",
    "present_first",
    "present_15",
    "present_30",
    "snapshot_first_delay_min",
    "snapshot_15_delay_min",
    "snapshot_30_delay_min",
    "missing_last_snapshot",
    "catalogue_oldest_ref_utc",
)

ItemKey = tuple[str, int, str]  # (token, step_hours, variant)

_HORIZON_RE = re.compile(r"^P(?:(\d+)D)?T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$")


@dataclass(frozen=True, kw_only=True, slots=True)
class ItemInfo:
    key: ItemKey
    created: datetime
    updated: datetime | None
    expires: datetime | None


@dataclass(frozen=True, kw_only=True, slots=True)
class Snapshot:
    taken_at: datetime
    present: int
    expected: int
    missing: tuple[ItemKey, ...]
    created_first: datetime | None
    created_last: datetime | None
    updated_last: datetime | None
    last_item: ItemKey | None
    expires_minus_created_h: float | None


def parse_ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def fmt_ts(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_horizon_hours(value: str) -> int | None:
    m = _HORIZON_RE.match(value)
    if m is None:
        return None
    d, h, mi, s = (int(g or 0) for g in m.groups())
    total_s = ((d * 24 + h) * 60 + mi) * 60 + s
    return total_s // 3600 if total_s % 3600 == 0 else None


def expected_keys(tokens: Iterable[str] = ALLOWLIST_TOKENS) -> frozenset[ItemKey]:
    steps = range(0, HORIZON_HOURS + 1, STEP_HOURS)
    return frozenset((t, s, v) for t in tokens for s in steps for v in VARIANTS)


def parse_item(
    feature: Mapping[str, Any], tokens: Iterable[str] = ALLOWLIST_TOKENS
) -> tuple[datetime, ItemInfo] | None:
    """(reference_time, info) for an allowlisted item, else None.

    Allowlist match mirrors the adapter: `-{token}-` in the item id.
    """
    props = feature.get("properties", {})
    ref_s = props.get("forecast:reference_datetime")
    item_id = str(feature.get("id", ""))
    token = next((t for t in tokens if f"-{t}-" in item_id), None)
    step = parse_horizon_hours(str(props.get("forecast:horizon", "")))
    created_s = props.get("created")
    if ref_s is None or token is None or step is None or created_s is None:
        return None
    variant = "perturbed" if props.get("forecast:perturbed") else "ctrl"
    updated_s, expires_s = props.get("updated"), props.get("expires")
    return parse_ts(ref_s), ItemInfo(
        key=(token, step, variant),
        created=parse_ts(created_s),
        updated=parse_ts(updated_s) if updated_s else None,
        expires=parse_ts(expires_s) if expires_s else None,
    )


def snapshot_cycle(
    infos: Iterable[ItemInfo],
    expected: frozenset[ItemKey],
    taken_at: datetime,
) -> Snapshot:
    # Duplicate listings of one key: keep the earliest created.
    by_key: dict[ItemKey, ItemInfo] = {}
    for info in infos:
        cur = by_key.get(info.key)
        if info.key in expected and (cur is None or info.created < cur.created):
            by_key[info.key] = info
    present = list(by_key.values())
    last = max(present, key=lambda i: i.created, default=None)
    updated = [i.updated for i in present if i.updated is not None]
    spans = [(i.expires - i.created) for i in present if i.expires is not None]
    return Snapshot(
        taken_at=taken_at,
        present=len(present),
        expected=len(expected),
        missing=tuple(sorted(expected - by_key.keys())),
        created_first=min((i.created for i in present), default=None),
        created_last=last.created if last else None,
        updated_last=max(updated, default=None),
        last_item=last.key if last else None,
        expires_minus_created_h=(
            round(min(spans).total_seconds() / 3600, 2) if spans else None
        ),
    )


def minutes(later: datetime | None, earlier: datetime) -> str:
    return "" if later is None else f"{(later - earlier).total_seconds() / 60:.1f}"


def format_item(key: ItemKey | None) -> str:
    return "" if key is None else f"{key[0]}/step{key[1]}/{key[2]}"


def summarise_missing(missing: Iterable[ItemKey], limit: int = 6) -> str:
    items = [format_item(k) for k in missing]
    tail = f" (+{len(items) - limit} more)" if len(items) > limit else ""
    return ";".join(items[:limit]) + tail


def build_row(
    ref: datetime,
    first_listed: datetime | None,
    snaps: Mapping[int | str, Snapshot],
    catalogue_oldest_ref: datetime | None,
) -> dict[str, str]:
    """One CSV row. `snaps` keys: 0/15/30 (first-listing run) or 'startup'."""
    first = snaps.get(0) or snaps.get("startup")
    final = snaps.get(30) or snaps.get(15) or first
    assert first is not None and final is not None
    return {
        "reference_time": fmt_ts(ref),
        "status": "first_seen" if first_listed else "startup",
        "first_listed_poll_utc": fmt_ts(first_listed) if first_listed else "",
        "first_listed_delay_min": minutes(first_listed, ref),
        "created_first_delay_min": minutes(final.created_first, ref),
        "created_last_delay_min": minutes(final.created_last, ref),
        "updated_last_delay_min": minutes(final.updated_last, ref),
        "last_item": format_item(final.last_item),
        "expires_minus_created_h": ""
        if final.expires_minus_created_h is None
        else str(final.expires_minus_created_h),
        "expected_items": str(first.expected),
        "present_first": str(first.present),
        "present_15": str(snaps[15].present) if 15 in snaps else "",
        "present_30": str(snaps[30].present) if 30 in snaps else "",
        "snapshot_first_delay_min": minutes(first.taken_at, ref),
        "snapshot_15_delay_min": minutes(snaps[15].taken_at, ref)
        if 15 in snaps
        else "",
        "snapshot_30_delay_min": minutes(snaps[30].taken_at, ref)
        if 30 in snaps
        else "",
        "missing_last_snapshot": summarise_missing(final.missing),
        "catalogue_oldest_ref_utc": fmt_ts(catalogue_oldest_ref)
        if catalogue_oldest_ref
        else "",
    }


def recent_slots(now: datetime, count: int = 4) -> list[datetime]:
    """The latest `count` 6-hourly reference slots at or before `now`, newest first."""
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    slots = [day + timedelta(hours=h) for h in CYCLE_HOURS]
    slots += [s - timedelta(days=1) for s in slots]
    slots += [s - timedelta(days=2) for s in slots[:4]]
    return sorted((s for s in slots if s <= now), reverse=True)[:count]


def cycle_cursor(ref: datetime) -> str:
    raw = f"p={ref:%m%d%Y}-{ref:%H%M}-"
    return base64.b64encode(raw.encode()).decode()


def due_checkpoints(
    first_listed: datetime, done: Iterable[int], now: datetime
) -> list[int]:
    return [
        cp
        for cp in CHECKPOINTS_MIN
        if cp not in set(done) and now >= first_listed + timedelta(minutes=cp)
    ][:1]


# --- network (not unit-tested; thin wrappers over httpx) -----------------------


class Stac:
    def __init__(self, client: httpx.Client, sleep: Callable[[float], None]) -> None:
        self._client = client
        self._sleep = sleep
        self._items = f"{STAC_BASE_URL}/collections/{STAC_COLLECTION}/items"

    def _get(self, url: str, params: dict[str, str] | None = None) -> dict[str, Any]:
        self._sleep(REQUEST_PAUSE_S)
        resp = self._client.get(url, params=params)
        resp.raise_for_status()
        data: dict[str, Any] = resp.json()
        return data

    def oldest_reference(self) -> datetime | None:
        feats = self._get(self._items, {"limit": "100"}).get("features", [])
        refs = [
            r
            for f in feats
            if (r := f.get("properties", {}).get("forecast:reference_datetime"))
        ]
        return parse_ts(min(refs)) if refs else None

    def is_listed(self, ref: datetime) -> bool:
        data = self._get(self._items, {"limit": "100", "cursor": cycle_cursor(ref)})
        target = fmt_ts(ref)
        return any(
            f.get("properties", {}).get("forecast:reference_datetime") == target
            for f in data.get("features", [])
        )

    def cycle_infos(self, ref: datetime) -> list[ItemInfo]:
        target = fmt_ts(ref)
        infos: list[ItemInfo] = []
        seen_target = False
        url: str | None = self._items
        params: dict[str, str] | None = {"limit": "100", "cursor": cycle_cursor(ref)}
        for _ in range(MAX_PAGES):
            if url is None:
                break
            data = self._get(url, params)
            params = None
            feats = data.get("features", [])
            matching = [
                f
                for f in feats
                if f.get("properties", {}).get("forecast:reference_datetime") == target
            ]
            seen_target = seen_target or bool(matching)
            infos += [p[1] for f in matching if (p := parse_item(f)) is not None]
            if seen_target and not matching:
                break  # ids sort by cycle: past the end of this one
            url = next(
                (ln["href"] for ln in data.get("links", []) if ln.get("rel") == "next"),
                None,
            )
        return infos


# --- one poll -------------------------------------------------------------------


def load_state(path: Path) -> dict[str, Any]:
    """The state file; an unreadable part falls back to empty (one stderr line)."""
    if not path.exists():
        return {"cycles": {}}
    try:
        state = json.loads(path.read_text())
    except ValueError:
        state = None
    if not isinstance(state, dict):
        print(f"state file unreadable ({path.name}): starting empty", file=sys.stderr)
        return {"cycles": {}}
    if not isinstance(state.get("cycles"), dict):
        state["cycles"] = {}
    errors = state.get("unlisted_errors", [])
    if not isinstance(errors, list):
        print("state unlisted_errors unreadable: reset", file=sys.stderr)
        state["unlisted_errors"] = []
    return state


def save_state(path: Path, state: dict[str, Any]) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True))
    tmp.replace(path)


def append_row(path: Path, row: dict[str, str]) -> None:
    new = not path.exists()
    with path.open("a", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_COLUMNS)
        if new:
            writer.writeheader()
        writer.writerow(row)


def _snap_to_json(s: Snapshot) -> dict[str, Any]:
    return {
        "taken_at": fmt_ts(s.taken_at),
        "present": s.present,
        "expected": s.expected,
        "missing": [list(k) for k in s.missing],
        "created_first": s.created_first and fmt_ts(s.created_first),
        "created_last": s.created_last and fmt_ts(s.created_last),
        "updated_last": s.updated_last and fmt_ts(s.updated_last),
        "last_item": list(s.last_item) if s.last_item else None,
        "expires_minus_created_h": s.expires_minus_created_h,
    }


def _snap_from_json(d: Mapping[str, Any]) -> Snapshot:
    def ts(v: str | None) -> datetime | None:
        return parse_ts(v) if v else None

    return Snapshot(
        taken_at=parse_ts(d["taken_at"]),
        present=d["present"],
        expected=d["expected"],
        missing=tuple((k[0], k[1], k[2]) for k in d["missing"]),
        created_first=ts(d["created_first"]),
        created_last=ts(d["created_last"]),
        updated_last=ts(d["updated_last"]),
        last_item=tuple(d["last_item"]) if d["last_item"] else None,  # type: ignore[arg-type]
        expires_minus_created_h=d["expires_minus_created_h"],
    )


def poll_once(stac: Stac, out: Path, now: datetime) -> list[str]:
    out.mkdir(parents=True, exist_ok=True)
    state_path, csv_path = out / STATE_NAME, out / CSV_NAME
    state = load_state(state_path)
    cycles: dict[str, Any] = state["cycles"]
    # A cycle first seen after a gap in polling (or on the first run) was listed at
    # an unknown time: record it as `startup`, not as first listed "now".
    last_poll = state.get("last_poll")
    first_run = (
        not cycles or last_poll is None or now - parse_ts(last_poll) > MAX_POLL_GAP
    )
    expected = expected_keys()
    errored: set[str] = set(state.get("unlisted_errors", []))
    oldest = stac.oldest_reference()
    events: list[str] = [
        f"poll now={fmt_ts(now)} catalogue_oldest_ref={oldest and fmt_ts(oldest)}"
    ]

    for ref in sorted(recent_slots(now)):
        key = fmt_ts(ref)
        entry = cycles.get(key)
        if entry is not None and entry.get("done"):
            continue
        if entry is None:
            if not stac.is_listed(ref):
                if (
                    now - ref >= UNLISTED_ERROR_AFTER
                    and key not in errored
                    and (oldest is None or ref >= oldest)
                ):
                    errored.add(key)
                    age_h = (now - ref).total_seconds() / 3600
                    events.append(
                        f"{ERROR_PREFIX}no items listed for ref={key}, "
                        f"{age_h:.1f} h old (catalogue oldest ref="
                        f"{oldest and fmt_ts(oldest)})"
                    )
                continue
            entry = cycles[key] = {
                "first_listed": None if first_run else fmt_ts(now),
                "snaps": {},
                "done": False,
            }
            events.append(f"listed ref={key} first_run={first_run}")
        first_listed = (
            parse_ts(entry["first_listed"]) if entry["first_listed"] else None
        )
        if first_listed is None:  # startup: one snapshot, then done
            todo: list[int | str] = (
                ["startup"] if "startup" not in entry["snaps"] else []
            )
        else:
            todo = list(
                due_checkpoints(first_listed, [int(k) for k in entry["snaps"]], now)
            )
        for cp in todo:
            snap = snapshot_cycle(stac.cycle_infos(ref), expected, now)
            entry["snaps"][str(cp)] = _snap_to_json(snap)
            events.append(
                f"snapshot ref={key} cp={cp} present={snap.present}/{snap.expected}"
            )
        snaps = {
            (int(k) if k.isdigit() else k): _snap_from_json(v)
            for k, v in entry["snaps"].items()
        }
        if "startup" in snaps or 30 in snaps:
            row = build_row(ref, first_listed, snaps, oldest)
            append_row(csv_path, row)
            entry["done"] = True
            events.append("row " + json.dumps(row))
        save_state(state_path, state)

    # forget finished cycles beyond the 4-slot window to keep the state small
    window = {fmt_ts(r) for r in recent_slots(now, 8)}
    state["cycles"] = {k: v for k, v in cycles.items() if k in window or not v["done"]}
    state["unlisted_errors"] = sorted(errored & window)
    state["last_poll"] = fmt_ts(now)
    save_state(state_path, state)
    return events


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0] if __doc__ else "")
    p.add_argument("--out", type=Path, default=Path.home() / "icon_probe")
    args = p.parse_args(argv)
    now = datetime.now(UTC)
    with httpx.Client(timeout=30.0, headers={"User-Agent": "sapphire-icon-probe"}) as c:
        try:
            events = poll_once(Stac(c, time.sleep), args.out, now)
        except httpx.HTTPError as exc:
            print(f"{fmt_ts(now)} poll failed: {exc!r}", file=sys.stderr)
            return 1
    errors = [e for e in events if e.startswith(ERROR_PREFIX)]
    for e in events:
        print(
            f"{fmt_ts(now)} {e}",
            file=sys.stderr if e in errors else sys.stdout,
            flush=True,
        )
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
