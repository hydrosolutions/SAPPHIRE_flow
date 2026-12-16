"""Fill holes in the live discharge record from BAFU's hourly files (Plan 805 A10c).

For each gauge of a station group, every hour from the gauge's first live row to
`until` that the stored record cannot serve (fewer than `MIN_LIVE_READINGS` usable
live readings and no `MANUAL_IMPORT` row) gets one END-stamped hourly row from the
file, source `MANUAL_IMPORT`. Rows that exist are never written again: an hour with a
`MANUAL_IMPORT` row counts as present whatever its QC verdict, so a rerun writes
nothing and nothing is overwritten.

Files are START-stamped (Plan 802): the hour ending at ``h`` is the row stamped
``h - 1 h``, so the hour ending 00:00 on the 1st sits in the previous month's file.
Network, clock and sleep are injected; all files are fetched and verified before the
first write, so a file that cannot be read writes nothing.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import Enum
from typing import TYPE_CHECKING, Final

import polars as pl
import structlog

from sapphire_flow.services.bafu_hourly import (
    Fetcher,
    Month,
    MonthDownloadError,
    _fetch_verified,  # pyright: ignore[reportPrivateUsage]
    month_range,
)
from sapphire_flow.services.input_quality import MODEL_INPUT_QC_STATUSES
from sapphire_flow.services.station_observation_qc import (
    Stage1QcReport,
    qc_loaded_observations,
)
from sapphire_flow.services.write_principal import enforce_tenant_isolation
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import AuditEventType, ObservationSource, QcStatus
from sapphire_flow.types.observation import RawObservation

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from uuid import UUID

    from sapphire_flow.protocols.stores import (
        AuditLogStore,
        ClimBaselineStore,
        ObservationStore,
        StationStore,
        TenantStore,
    )
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.domain import QcRuleSet
    from sapphire_flow.types.observation import Observation
    from sapphire_flow.types.station import StationConfig, StationGroup
    from sapphire_flow.types.write_principal import WritePrincipal

log = structlog.get_logger(__name__)

HOUR: Final = timedelta(hours=1)
PARAMETER: Final = "discharge"
MIN_LIVE_READINGS: Final = 5  # the A4b / scoreboard 5-of-6 rule
FLAGGED_SHARE_LIMIT: Final = 0.005  # stop for the owner above this (A6 gate)
QC_ATTEMPTS: Final = 3  # a stale QC verdict is recomputed, as the load CLI asks
_FLAGGED: Final = frozenset({QcStatus.QC_FAILED, QcStatus.QC_SUSPECT})
_FAR_PAST: Final = ensure_utc(datetime(2000, 1, 1, tzinfo=UTC))
_BACKOFF_SECONDS: Final = 2.0


class WriteMode(Enum):
    DRY_RUN = "dry_run"
    APPLY = "apply"


class FlaggedGate(Enum):
    ENFORCE = "enforce"
    ALLOW_ABOVE_THRESHOLD = "allow_above_threshold"


class GaugeStatus(Enum):
    PROCESSED = "processed"
    REFUSED_LITRE_LABELLED = "refused_litre_labelled"
    NOT_A_BAFU_GAUGE = "not_a_bafu_gauge"
    NO_LIVE_ROWS = "no_live_rows"


class RunOutcome(Enum):
    DRY_RUN = "dry_run"
    APPLIED = "applied"
    REFUSED_FLAGGED_ABOVE_THRESHOLD = "refused_flagged_above_threshold"


@dataclass(frozen=True, kw_only=True, slots=True)
class GaugeReport:
    code: str
    status: GaugeStatus
    holes: int = 0
    filled: int = 0
    still_missing: int = 0
    flagged: int = 0
    unjudged: int = 0

    def to_json(self) -> dict[str, object]:
        return {
            "status": self.status.value,
            "holes": self.holes,
            "filled": self.filled,
            "still_missing": self.still_missing,
            "flagged": self.flagged,
            "unjudged": self.unjudged,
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
    def flagged_share(self) -> float:
        return self.flagged / self.filled if self.filled else 0.0

    @property
    def above_flagged_threshold(self) -> bool:
        return self.flagged_share > FLAGGED_SHARE_LIMIT

    def to_json(self) -> dict[str, object]:
        return {
            "mode": self.mode.value,
            "outcome": self.outcome.value,
            "until": self.until.isoformat(),
            "filled": self.filled,
            "flagged": self.flagged,
            "flagged_share": round(self.flagged_share, 6),
            "above_flagged_threshold": self.above_flagged_threshold,
            "files_sha256": dict(self.file_sha256),
            "months_unpublished": list(self.months_unpublished),
            "gauges": {g.code: g.to_json() for g in self.gauges},
        }


class GapFillError(Exception):
    """The run could not read a needed file; nothing was written."""


# ---- which hours are holes ----------------------------------------------------


def _hour_end(stamp: datetime) -> datetime:
    """The end of the hour ``(h - 1 h, h]`` a reading stamped ``stamp`` belongs to."""
    floor = stamp.replace(minute=0, second=0, microsecond=0)
    return floor if floor == stamp else floor + HOUR


def first_live_row(observations: Sequence[Observation]) -> datetime | None:
    """The first usable reading that is not on the hour.

    Same definition as `subdaily_operational_inputs._hourly_discharge` (A4b): the
    imported hourly history (A6) sits on the hour and only before this stamp.
    """
    return min(
        (
            o.timestamp
            for o in observations
            if o.qc_status in MODEL_INPUT_QC_STATUSES
            and o.value is not None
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
    live = Counter(
        _hour_end(o.timestamp)
        for o in observations
        if o.source is not ObservationSource.MANUAL_IMPORT
        and o.qc_status in MODEL_INPUT_QC_STATUSES
        and o.value is not None
    )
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
    observations: list[Observation]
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
    unjudged: int


def _judge(
    work: _GaugeWork,
    raws: list[RawObservation],
    *,
    store: ObservationStore | None,
    baselines: ClimBaselineStore,
    tenants: TenantStore,
    qc_rules: QcRuleSet,
    clock: Callable[[], UtcDatetime],
    new_id: Callable[[], UUID],
) -> _QcCounts:
    """Stage 1 QC of the filled hours, exactly as the station load tool runs it.

    Without a store the hours are judged in memory against the stored readings
    around them; with one their verdicts are written (a stale verdict is retried).
    """
    first, last = raws[0].timestamp, raws[-1].timestamp
    window = [o for o in work.observations if first - timedelta(hours=2) <= o.timestamp]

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
            context=[o for o in window if o.timestamp <= last],
        )

    report, observed = evaluate()
    for _ in range(QC_ATTEMPTS - 1):
        if not report.stale:
            break
        report, observed = evaluate()
    stamps = {r.timestamp for r in raws}
    verdicts = [
        report.statuses[o.id]
        for o in observed
        if o.source is ObservationSource.MANUAL_IMPORT and o.timestamp in stamps
    ]
    return _QcCounts(
        flagged=sum(v in _FLAGGED for v in verdicts),
        unjudged=sum(v is QcStatus.RAW for v in verdicts),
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
    principal: WritePrincipal | None = None


def fill_hourly_gaps(
    group: StationGroup,
    deps: GapFillDeps,
    *,
    until: UtcDatetime,
    mode: WriteMode,
    gate: FlaggedGate,
    excluded_gauges: frozenset[str],
) -> GapFillReport:
    reports: dict[str, GaugeReport] = {}
    works: list[_GaugeWork] = []
    for station_id in sorted(group.station_ids, key=str):
        station = deps.stations.fetch_station(station_id)
        if station is None:
            continue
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
        observations = deps.observations.fetch_observations(
            station.id,
            PARAMETER,
            _FAR_PAST,
            ensure_utc(until + timedelta(microseconds=1)),
        )
        first_live = first_live_row(observations)
        if first_live is None:
            reports[station.code] = GaugeReport(
                code=station.code, status=GaugeStatus.NO_LIVE_ROWS
            )
            continue
        works.append(
            _GaugeWork(
                station=station,
                gauge=gauge,
                observations=observations,
                first_live=first_live,
                holes=hole_hours(observations, first_live=first_live, until=until),
            )
        )

    holes = [h for w in works for h in w.holes]
    files = fetch_hourly_files(
        first_hour=min(holes, default=until),
        last_hour=max(holes, default=until - HOUR),
        gauges=frozenset(w.gauge for w in works if w.holes),
        fetcher=deps.fetcher,
        sleep=deps.sleep,
    )

    # Judge everything in memory first: the gate must hold before any write.
    planned = {
        w.station.code: _candidates(w, files.values.get(w.gauge, {}))
        for w in works
        if w.holes
    }
    judged = {
        w.station.code: _judge(
            w,
            planned[w.station.code],
            store=None,
            baselines=deps.baselines,
            tenants=deps.tenants,
            qc_rules=deps.qc_rules,
            clock=deps.clock,
            new_id=deps.new_id,
        )
        for w in works
        if planned.get(w.station.code)
    }
    flagged = sum(c.flagged for c in judged.values())
    filled = sum(len(r) for r in planned.values())
    refuse = (
        mode is WriteMode.APPLY
        and filled > 0
        and flagged / filled > FLAGGED_SHARE_LIMIT
        and gate is FlaggedGate.ENFORCE
    )
    if mode is WriteMode.APPLY and not refuse:
        judged = {
            w.station.code: _write_and_judge(w, planned[w.station.code], deps)
            for w in works
            if planned.get(w.station.code)
        }

    for w in works:
        raws = planned.get(w.station.code, [])
        counts = judged.get(w.station.code, _QcCounts(flagged=0, unjudged=0))
        reports[w.station.code] = GaugeReport(
            code=w.station.code,
            status=GaugeStatus.PROCESSED,
            holes=len(w.holes),
            filled=len(raws),
            still_missing=len(w.holes) - len(raws),
            flagged=counts.flagged,
            unjudged=counts.unjudged,
        )
    outcome = (
        RunOutcome.REFUSED_FLAGGED_ABOVE_THRESHOLD
        if refuse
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
    work: _GaugeWork, raws: list[RawObservation], deps: GapFillDeps
) -> _QcCounts:
    # Only hours without a `MANUAL_IMPORT` row reach here (`hole_hours`), so the
    # store's upsert can only ever insert.
    deps.observations.store_raw_observations(raws)
    return _judge(
        work,
        raws,
        store=deps.observations,
        baselines=deps.baselines,
        tenants=deps.tenants,
        qc_rules=deps.qc_rules,
        clock=deps.clock,
        new_id=deps.new_id,
    )
