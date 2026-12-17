"""Fill holes in the live discharge record from BAFU's hourly files (Plan 805 A10c).

For each gauge of a station group, every hour from the gauge's first live row to
`until` that the stored record cannot serve (fewer than `MIN_LIVE_READINGS` usable
live readings and no `MANUAL_IMPORT` row) gets one END-stamped hourly row from the
file, source `MANUAL_IMPORT`. Rows that exist are not written again: an hour with a
`MANUAL_IMPORT` row counts as present whatever its QC verdict, so a rerun finds
nothing to write. That rests on reading before writing, not on the store: its upsert
would overwrite a differing value and reset QC, so every write is checked afterwards
and any update of an existing row fails the run and rolls the gauge's rows back.
Each gauge is written and QC-judged in one transaction, as the station load tool
does; a verdict that does not settle rolls the gauge back.

The filled rows are QC-judged with the HOURLY (3600 s) rule set, whatever mix of
readings surrounds them: the 10 minute live readings next to a filled hour are
neighbours only, and judging the mixed group at its inferred cadence (600 s) would
apply the 10 minute spike tolerance, drop the per-station hourly overrides and
switch on the frozen-sensor rule. Reads are bounded: the first live row is searched
for forward from `since` in `_SCAN_CHUNK` windows, and a gauge's rows are read only
while it is being planned, judged or written, so memory stays flat across gauges.

Hours before the gauge's first live row at or after `since` are never filled, and
`since` must be before `until`; the first live row found is reported per gauge, with
a warning when it sits within one scan window of `since`.

Files are START-stamped (Plan 802): the hour ending at ``h`` is the row stamped
``h - 1 h``, so the hour ending 00:00 on the 1st sits in the previous month's file.
Network, clock and sleep are injected; all files are fetched and verified before the
first write, so a file that cannot be read writes nothing.
"""

from __future__ import annotations

import hashlib
import math
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import Enum
from fractions import Fraction
from typing import TYPE_CHECKING, Final, Protocol

import polars as pl
import structlog

from sapphire_flow.exceptions import ConfigurationError
from sapphire_flow.protocols.stores import ObservationStore
from sapphire_flow.services.bafu_hourly import (
    Fetcher,
    Month,
    MonthDownloadError,
    _fetch_verified,  # pyright: ignore[reportPrivateUsage]
    month_range,
)
from sapphire_flow.services.input_quality import MODEL_INPUT_QC_STATUSES
from sapphire_flow.services.station_observation_qc import (
    QC_CONTEXT,
    Stage1QcReport,
    qc_loaded_observations,
)
from sapphire_flow.services.write_principal import enforce_tenant_isolation
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import AuditEventType, ObservationSource, QcStatus
from sapphire_flow.types.observation import RawObservation

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from contextlib import AbstractContextManager
    from uuid import UUID

    from sapphire_flow.protocols.stores import (
        AuditLogStore,
        ClimBaselineStore,
        StationStore,
        TenantStore,
    )
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.domain import QcRuleSet
    from sapphire_flow.types.ids import ObservationId, StationId
    from sapphire_flow.types.observation import (
        Observation,
        RawObservationWriteResult,
    )
    from sapphire_flow.types.station import StationConfig, StationGroup
    from sapphire_flow.types.write_principal import WritePrincipal

log = structlog.get_logger(__name__)

HOUR: Final = timedelta(hours=1)
PARAMETER: Final = "discharge"
MIN_LIVE_READINGS: Final = 5  # the A4b / scoreboard 5-of-6 rule
# Stop for the owner when MORE than 0.5 % of the rows to fill would be flagged
# (A6 gate): exactly 0.5 % passes. Exact arithmetic, so the boundary is exact.
FLAGGED_SHARE_LIMIT: Final = Fraction(1, 200)
_SCAN_CHUNK: Final = timedelta(days=90)
# The cadence the filled rows are judged for (see the module docstring).
HOURLY_STEP: Final = HOUR
# Where the first-live-row search starts by default: the start of the A6 hourly
# history load, so the older, unbounded past is never read.
HOURLY_HISTORY_START: Final = ensure_utc(datetime(2026, 4, 1, tzinfo=UTC))
QC_ATTEMPTS: Final = 3  # a stale QC verdict is recomputed, as the load CLI asks
_FLAGGED: Final = frozenset({QcStatus.QC_FAILED, QcStatus.QC_SUSPECT})
_BACKOFF_SECONDS: Final = 2.0


class WriteMode(Enum):
    DRY_RUN = "dry_run"
    APPLY = "apply"


class FlaggedGate(Enum):
    ENFORCE = "enforce"
    ALLOW_ABOVE_THRESHOLD = "allow_above_threshold"


class UncheckedPolicy(Enum):
    REFUSE = "refuse"
    ALLOW = "allow"


class GaugeStatus(Enum):
    PROCESSED = "processed"
    REFUSED_LITRE_LABELLED = "refused_litre_labelled"
    NOT_A_BAFU_GAUGE = "not_a_bafu_gauge"
    NO_LIVE_ROWS = "no_live_rows"


class RunOutcome(Enum):
    DRY_RUN = "dry_run"
    APPLIED = "applied"
    REFUSED_FLAGGED_ABOVE_THRESHOLD = "refused_flagged_above_threshold"
    REFUSED_UNCHECKED = "refused_unchecked"


@dataclass(frozen=True, kw_only=True, slots=True)
class GaugeReport:
    code: str
    status: GaugeStatus
    holes: int = 0
    filled: int = 0
    still_missing: int = 0
    flagged: int = 0
    unchecked: int = 0  # no QC rule applied to the rows
    unjudged: int = 0  # rules applied but none could judge the rows
    # Flagged hours by the rule that flagged them (a row two rules flag counts under
    # both, so the values can sum to more than `flagged`).
    flagged_by_rule: Mapping[str, int] = field(default_factory=dict[str, int])
    # The first live row found (searched for forward from `since`); hours before it
    # are never filled.
    first_live: datetime | None = None

    def to_json(self) -> dict[str, object]:
        return {
            "status": self.status.value,
            "holes": self.holes,
            "filled": self.filled,
            "still_missing": self.still_missing,
            "flagged": self.flagged,
            "unchecked": self.unchecked,
            "unjudged": self.unjudged,
            "flagged_by_rule": dict(sorted(self.flagged_by_rule.items())),
            "first_live": self.first_live.isoformat() if self.first_live else None,
        }


@dataclass(frozen=True, kw_only=True, slots=True)
class GapFillReport:
    mode: WriteMode
    outcome: RunOutcome
    until: UtcDatetime
    group_name: str
    gauges: tuple[GaugeReport, ...]
    file_sha256: Mapping[str, str] = field(default_factory=dict[str, str])
    months_unpublished: tuple[str, ...] = ()

    @property
    def filled(self) -> int:
        return sum(g.filled for g in self.gauges)

    @property
    def flagged(self) -> int:
        return sum(g.flagged for g in self.gauges)

    @property
    def unchecked(self) -> int:
        return sum(g.unchecked for g in self.gauges)

    @property
    def flagged_share(self) -> float:
        return self.flagged / self.filled if self.filled else 0.0

    @property
    def above_flagged_threshold(self) -> bool:
        return _above_limit(self.flagged, self.filled)

    def to_json(self) -> dict[str, object]:
        return {
            "mode": self.mode.value,
            "outcome": self.outcome.value,
            "until": self.until.isoformat(),
            "filled": self.filled,
            "flagged": self.flagged,
            "unchecked": self.unchecked,
            "flagged_share": round(self.flagged_share, 6),
            "above_flagged_threshold": self.above_flagged_threshold,
            "files_sha256": dict(self.file_sha256),
            "months_unpublished": list(self.months_unpublished),
            "gauges": {g.code: g.to_json() for g in self.gauges},
        }


def _above_limit(flagged: int, filled: int) -> bool:
    return filled > 0 and Fraction(flagged, filled) > FLAGGED_SHARE_LIMIT


class GapFillError(Exception):
    """The run could not finish. A file that cannot be read writes nothing; a
    gauge whose write or QC fails is rolled back.

    `committed` lists the gauges whose rows were already committed when it failed."""

    committed: tuple[str, ...] = ()


class QcNotSettledError(GapFillError):
    """A gauge's QC verdicts did not settle (stale after the retries, or rows with
    no rule), so its rows were rolled back, as the load tool does."""


# ---- which hours are holes ----------------------------------------------------


def _hour_end(stamp: datetime) -> datetime:
    """The end of the hour ``(h - 1 h, h]`` a reading stamped ``stamp`` belongs to."""
    floor = stamp.replace(minute=0, second=0, microsecond=0)
    return floor if floor == stamp else floor + HOUR


def _usable(o: Observation) -> bool:
    return (
        o.qc_status in MODEL_INPUT_QC_STATUSES
        and o.value is not None
        and math.isfinite(o.value)
    )


def first_live_row(observations: Sequence[Observation]) -> datetime | None:
    """The first usable reading that is not on the hour.

    Same definition as `subdaily_operational_inputs._hourly_discharge` (A4b): the
    imported hourly history (A6) sits on the hour and only before this stamp.
    """
    return min(
        (
            o.timestamp
            for o in observations
            if _usable(o)
            and o.timestamp != o.timestamp.replace(minute=0, second=0, microsecond=0)
        ),
        default=None,
    )


def hole_hours(
    observations: Sequence[Observation], *, first_live: datetime, until: datetime
) -> list[datetime]:
    """Hour ends from the first live row to `until` the stored record cannot serve.

    Present: at least `MIN_LIVE_READINGS` usable readings in ``(h - 1 h, h]`` from
    any source but `MANUAL_IMPORT`, or a `MANUAL_IMPORT` row stamped ``h`` (any QC
    verdict, so a flagged filled hour is never written twice).
    """
    imported = {
        o.timestamp for o in observations if o.source is ObservationSource.MANUAL_IMPORT
    }
    # As `_hourly_discharge` (A4b): finite readings, one per timestamp.
    live_stamps = {
        o.timestamp
        for o in observations
        if o.source is not ObservationSource.MANUAL_IMPORT and _usable(o)
    }
    live = Counter(_hour_end(stamp) for stamp in live_stamps)
    first_hour = _hour_end(first_live)
    last_hour = until.replace(minute=0, second=0, microsecond=0)
    count = max(0, (last_hour - first_hour) // HOUR + 1)
    return [
        hour
        for k in range(count)
        if (hour := first_hour + k * HOUR) not in imported
        and live[hour] < MIN_LIVE_READINGS
    ]


# ---- the BAFU files -----------------------------------------------------------


@dataclass(frozen=True, kw_only=True, slots=True)
class HourlyFiles:
    values: Mapping[int, Mapping[datetime, float]]  # gauge -> hour end -> m3/s
    sha256: Mapping[str, str]
    unpublished: tuple[str, ...]


def fetch_hourly_files(
    *,
    first_hour: datetime,
    last_hour: datetime,
    gauges: frozenset[int],
    fetcher: Fetcher,
    sleep: Callable[[float], None],
) -> HourlyFiles:
    """Every month holding a stamp for the hours ``first_hour .. last_hour``.

    The hour ending ``h`` is the row stamped ``h - 1 h``. A month that cannot be
    fetched and read within the Plan 802 retry cap raises `GapFillError`.
    """
    if not gauges or last_hour < first_hour:
        return HourlyFiles(values={}, sha256={}, unpublished=())
    first_stamp, last_stamp = first_hour - HOUR, last_hour - HOUR
    months = month_range(
        Month(year=first_stamp.year, month=first_stamp.month),
        Month(year=last_stamp.year, month=last_stamp.month),
    )
    frames: list[pl.DataFrame] = []
    digests: dict[str, str] = {}
    unpublished: list[str] = []
    for month in months:
        try:
            result = _fetch_verified(month, gauges, fetcher, sleep, _BACKOFF_SECONDS)
        except MonthDownloadError as exc:
            raise GapFillError(str(exc)) from exc
        if result is None:
            unpublished.append(month.label())
            continue
        content, parsed = result
        digests[month.label()] = hashlib.sha256(content).hexdigest()
        frames.append(parsed.frame)
    values: dict[int, dict[datetime, float]] = {g: {} for g in gauges}
    if frames:
        end_stamped = (
            pl.concat(frames)
            .filter(pl.col("value_m3s").is_not_null())
            .select(
                pl.col("station_no").cast(pl.Int64),
                (
                    pl.col("raw_timestamp_utc").str.to_datetime(
                        time_zone="UTC", time_unit="us"
                    )
                    + pl.duration(hours=1)
                ).alias("hour_end"),
                pl.col("value_m3s"),
            )
        )
        for gauge, hour_end, value in end_stamped.iter_rows():
            values[int(gauge)][hour_end] = float(value)
    return HourlyFiles(values=values, sha256=digests, unpublished=tuple(unpublished))


# ---- one gauge ----------------------------------------------------------------


@dataclass(frozen=True, kw_only=True, slots=True)
class _GaugeWork:
    station: StationConfig
    gauge: int
    first_live: datetime
    holes: list[datetime]


def _gauge_number(station: StationConfig) -> int | None:
    return int(station.code) if station.code.isdigit() else None


def _candidates(
    work: _GaugeWork, values: Mapping[datetime, float]
) -> list[RawObservation]:
    return [
        RawObservation(
            station_id=work.station.id,
            timestamp=ensure_utc(hour),
            parameter=PARAMETER,
            value=values[hour],
            source=ObservationSource.MANUAL_IMPORT,
        )
        for hour in work.holes
        if hour in values
    ]


@dataclass(frozen=True, kw_only=True, slots=True)
class _QcCounts:
    flagged: int
    unchecked: int
    unjudged: int
    by_rule: Mapping[str, int] = field(default_factory=dict[str, int])


class WritableObservationStore(ObservationStore, Protocol):
    """The Postgres store's insert report, which says whether a row was UPDATED."""

    def store_raw_observations_detailed(
        self, observations: list[RawObservation]
    ) -> RawObservationWriteResult: ...

    def fetch_observation_by_id(
        self, observation_id: ObservationId
    ) -> Observation | None: ...


def _judge(
    work: _GaugeWork,
    raws: list[RawObservation],
    *,
    context: Sequence[Observation],
    store: ObservationStore | None,
    baselines: ClimBaselineStore,
    tenants: TenantStore,
    qc_rules: QcRuleSet,
    clock: Callable[[], UtcDatetime],
    new_id: Callable[[], UUID],
) -> _QcCounts:
    """Stage 1 QC of the filled hours, exactly as the station load tool runs it.

    Without a store the hours are judged in memory against the stored readings
    around them; with one their verdicts are written (a stale verdict is retried,
    and one that never settles raises `QcNotSettledError`, like the load tool's
    rollback).
    """
    first, last = raws[0].timestamp, raws[-1].timestamp

    def evaluate() -> tuple[Stage1QcReport, list[Observation]]:
        return qc_loaded_observations(
            station=work.station,
            parameter=PARAMETER,
            raws=raws,
            first=first,
            last=last,
            datum=work.station.water_level_datum_masl,
            observations=store,
            baselines=baselines,
            tenants=tenants,
            qc_rules=qc_rules,
            clock=clock,
            new_id=new_id,
            context=context,
            time_step=HOURLY_STEP,
        )

    report, observed = evaluate()
    for _ in range(QC_ATTEMPTS - 1):
        if not report.stale:
            break
        report, observed = evaluate()
    if report.stale:
        raise QcNotSettledError(
            f"gauge {work.station.code}: QC verdicts still stale after "
            f"{QC_ATTEMPTS} attempts"
        )
    stamps = {r.timestamp for r in raws}
    verdicts = [
        report.statuses[o.id]
        for o in observed
        if o.source is ObservationSource.MANUAL_IMPORT and o.timestamp in stamps
    ]
    if QcStatus.RAW in verdicts:
        raise QcNotSettledError(
            f"gauge {work.station.code}: {verdicts.count(QcStatus.RAW)} filled hours "
            "were not judged by QC"
        )
    by_rule = Counter(
        flag.rule_id
        for o in observed
        if o.source is ObservationSource.MANUAL_IMPORT
        and o.timestamp in stamps
        and report.statuses[o.id] in _FLAGGED
        for flag in report.flags.get(o.id, ())
    )
    return _QcCounts(
        flagged=sum(v in _FLAGGED for v in verdicts),
        unchecked=report.counts["unchecked"],
        unjudged=report.counts["unjudged"],
        by_rule=dict(by_rule),
    )


def _find_first_live(
    store: ObservationStore, station_id: StationId, *, since: datetime, until: datetime
) -> datetime | None:
    """The gauge's first usable non-hour reading at or after `since`.

    Searched for forward in `_SCAN_CHUNK` windows, each a bounded read, so neither
    the history before it (A6) nor anything before `since` is read.
    """
    end = ensure_utc(until + timedelta(microseconds=1))
    start = ensure_utc(since)
    while start < end:
        chunk_end = min(ensure_utc(start + _SCAN_CHUNK), end)
        chunk = store.fetch_observations(station_id, PARAMETER, start, chunk_end)
        if (first_live := first_live_row(chunk)) is not None:
            return first_live
        start = chunk_end
    return None


def _read_range(
    store: ObservationStore,
    station_id: StationId,
    first: datetime,
    last: datetime,
) -> list[Observation]:
    """The rows from `QC_CONTEXT` before `first` to `last`, as one bounded read."""
    return store.fetch_observations(
        station_id,
        PARAMETER,
        ensure_utc(first - QC_CONTEXT),
        ensure_utc(last + timedelta(microseconds=1)),
    )


# ---- the run ------------------------------------------------------------------


@dataclass(frozen=True, kw_only=True, slots=True)
class GapFillDeps:
    stations: StationStore
    observations: ObservationStore
    baselines: ClimBaselineStore
    tenants: TenantStore
    audit: AuditLogStore | None
    qc_rules: QcRuleSet
    fetcher: Fetcher
    clock: Callable[[], UtcDatetime]
    sleep: Callable[[float], None]
    new_id: Callable[[], UUID]
    # One gauge's write and QC happen inside one scope: it commits on exit and rolls
    # back when anything raises (the load tool's transaction). The Postgres wiring is
    # a transaction of its own; the store it yields is `WritableObservationStore`.
    write_scope: Callable[[], AbstractContextManager[WritableObservationStore]]
    principal: WritePrincipal | None = None


def _select_stations(
    group: StationGroup, deps: GapFillDeps, gauge_codes: frozenset[str] | None
) -> list[StationConfig]:
    """The group's stations, restricted to `gauge_codes`; an unknown code fails fast."""
    stations = [
        station
        for station_id in sorted(group.station_ids, key=str)
        if (station := deps.stations.fetch_station(station_id)) is not None
    ]
    if gauge_codes is None:
        return stations
    if not gauge_codes:
        raise ConfigurationError("gauge_codes is empty; pass None for the whole group")
    unknown = gauge_codes - {s.code for s in stations}
    if unknown:
        raise ConfigurationError(
            f"gauge codes not in group {group.name!r}: {sorted(unknown)}"
        )
    return [s for s in stations if s.code in gauge_codes]


def _plan_gauge(
    station: StationConfig,
    gauge: int,
    deps: GapFillDeps,
    *,
    since: datetime,
    until: datetime,
) -> _GaugeWork | None:
    """The gauge's holes; its rows are read here and released before it returns."""
    first_live = _find_first_live(
        deps.observations, station.id, since=since, until=until
    )
    if first_live is None:
        return None
    if first_live - since < _SCAN_CHUNK:
        # The search starts at `since`, so a first live row this close to it may not
        # be the gauge's true first one: hours before `since` are never filled.
        log.warning(
            "bafu_gap_fill.first_live_near_since",
            gauge=station.code,
            first_live=first_live.isoformat(),
            since=since.isoformat(),
        )
    observations = _read_range(deps.observations, station.id, first_live, until)
    return _GaugeWork(
        station=station,
        gauge=gauge,
        first_live=first_live,
        holes=hole_hours(observations, first_live=first_live, until=until),
    )


def _judge_in_memory(
    work: _GaugeWork, raws: list[RawObservation], deps: GapFillDeps
) -> _QcCounts:
    context = _read_range(
        deps.observations, work.station.id, raws[0].timestamp, raws[-1].timestamp
    )
    return _judge(
        work,
        raws,
        context=context,
        store=None,
        baselines=deps.baselines,
        tenants=deps.tenants,
        qc_rules=deps.qc_rules,
        clock=deps.clock,
        new_id=deps.new_id,
    )


def fill_hourly_gaps(
    group: StationGroup,
    deps: GapFillDeps,
    *,
    until: UtcDatetime,
    mode: WriteMode,
    gate: FlaggedGate,
    unchecked: UncheckedPolicy = UncheckedPolicy.REFUSE,
    excluded_gauges: frozenset[str],
    since: datetime = HOURLY_HISTORY_START,
    gauge_codes: frozenset[str] | None = None,
) -> GapFillReport:
    if since >= until:
        raise ConfigurationError(
            f"since {since.isoformat()} must be before until {until.isoformat()}"
        )
    reports: dict[str, GaugeReport] = {}
    works: list[_GaugeWork] = []
    # Pass 1, one gauge at a time: find the holes, keep nothing else of the gauge.
    for station in _select_stations(group, deps, gauge_codes):
        if station.code in excluded_gauges:
            # LINDAS litres labelled m3/s: the unit guard does not cover this source.
            log.warning("bafu_gap_fill.refused_litre_labelled", gauge=station.code)
            reports[station.code] = GaugeReport(
                code=station.code, status=GaugeStatus.REFUSED_LITRE_LABELLED
            )
            continue
        gauge = _gauge_number(station)
        if gauge is None:
            reports[station.code] = GaugeReport(
                code=station.code, status=GaugeStatus.NOT_A_BAFU_GAUGE
            )
            continue
        enforce_tenant_isolation(
            principal=deps.principal,
            target_tenant_id=station.tenant_id,
            audit_log_store=deps.audit,
            event_type=AuditEventType.OBSERVATIONS_LOADED,
            target_type="station",
            target_id=str(station.id),
            detail={"code": station.code, "parameter": PARAMETER},
            now=deps.clock(),
        )
        work = _plan_gauge(station, gauge, deps, since=since, until=until)
        if work is None:
            reports[station.code] = GaugeReport(
                code=station.code, status=GaugeStatus.NO_LIVE_ROWS
            )
            continue
        works.append(work)

    holes = [h for w in works for h in w.holes]
    files = fetch_hourly_files(
        first_hour=min(holes, default=until),
        last_hour=max(holes, default=until - HOUR),
        gauges=frozenset(w.gauge for w in works if w.holes),
        fetcher=deps.fetcher,
        sleep=deps.sleep,
    )

    # Pass 2: judge everything in memory (one gauge's rows at a time) so the gate
    # holds before any write.
    planned = {
        w.station.code: _candidates(w, files.values.get(w.gauge, {}))
        for w in works
        if w.holes
    }
    judged = {
        w.station.code: _judge_in_memory(w, planned[w.station.code], deps)
        for w in works
        if planned.get(w.station.code)
    }
    flagged = sum(c.flagged for c in judged.values())
    filled = sum(len(r) for r in planned.values())
    refuse_flagged = (
        mode is WriteMode.APPLY
        and _above_limit(flagged, filled)
        and gate is FlaggedGate.ENFORCE
    )
    refuse_unchecked = (
        mode is WriteMode.APPLY
        and not refuse_flagged
        and sum(c.unchecked for c in judged.values()) > 0
        and unchecked is UncheckedPolicy.REFUSE
    )
    if mode is WriteMode.APPLY and not (refuse_flagged or refuse_unchecked):
        judged = dict[str, _QcCounts]()
        for w in (w for w in works if planned.get(w.station.code)):
            try:
                judged[w.station.code] = _write_and_judge(
                    w, planned[w.station.code], deps, unchecked
                )
            except GapFillError as exc:
                exc.committed = tuple(judged)
                raise

    for w in works:
        raws = planned.get(w.station.code, [])
        counts = judged.get(
            w.station.code, _QcCounts(flagged=0, unchecked=0, unjudged=0)
        )
        reports[w.station.code] = GaugeReport(
            code=w.station.code,
            status=GaugeStatus.PROCESSED,
            holes=len(w.holes),
            filled=len(raws),
            still_missing=len(w.holes) - len(raws),
            flagged=counts.flagged,
            unchecked=counts.unchecked,
            unjudged=counts.unjudged,
            flagged_by_rule=counts.by_rule,
            first_live=w.first_live,
        )
    outcome = (
        RunOutcome.REFUSED_FLAGGED_ABOVE_THRESHOLD
        if refuse_flagged
        else RunOutcome.REFUSED_UNCHECKED
        if refuse_unchecked
        else RunOutcome.APPLIED
        if mode is WriteMode.APPLY
        else RunOutcome.DRY_RUN
    )
    report = GapFillReport(
        mode=mode,
        outcome=outcome,
        until=until,
        group_name=group.name,
        gauges=tuple(sorted(reports.values(), key=lambda g: g.code)),
        file_sha256=files.sha256,
        months_unpublished=files.unpublished,
    )
    for g in report.gauges:
        log.info("bafu_gap_fill.gauge", mode=mode.value, gauge=g.code, **g.to_json())
    log.info(
        "bafu_gap_fill.done",
        mode=mode.value,
        outcome=outcome.value,
        filled=report.filled,
        flagged=report.flagged,
        flagged_share=report.flagged_share,
    )
    return report


def _write_and_judge(
    work: _GaugeWork,
    raws: list[RawObservation],
    deps: GapFillDeps,
    unchecked: UncheckedPolicy,
) -> _QcCounts:
    with deps.write_scope() as store:
        written = store.store_raw_observations_detailed(raws)
        if written.updated_ids:
            # The store's upsert would have changed an existing row and reset its QC.
            # Reading before writing should make this impossible; if it happens, stop.
            hours = sorted(
                row.timestamp.isoformat()
                for identity in written.updated_ids
                if (row := store.fetch_observation_by_id(identity)) is not None
            )
            raise GapFillError(
                f"gauge {work.station.code}: the store UPDATED "
                f"{len(written.updated_ids)} existing rows instead of inserting "
                f"(hours {hours}); rolled back"
            )
        counts = _judge(
            work,
            raws,
            context=(),
            store=store,
            baselines=deps.baselines,
            tenants=deps.tenants,
            qc_rules=deps.qc_rules,
            clock=deps.clock,
            new_id=deps.new_id,
        )
        if counts.unchecked and unchecked is UncheckedPolicy.REFUSE:
            raise QcNotSettledError(
                f"gauge {work.station.code}: {counts.unchecked} filled hours "
                "matched no QC rule (unchecked); rolled back"
            )
        return counts
