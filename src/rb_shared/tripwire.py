"""Zone tripwire: decides whether a zone needs a volunteer dispatch tonight.

Pure function, no I/O. A zone trips only when all three hold:

1. the IMD level is COLD_WAVE or SEVERE (or, with pre_alert on, the minimum
   is at or below the 10 deg C gate);
2. every shelter in the zone has a fresh report (at most 6 hours old);
3. the zone's total free beds is 0.

A stale or missing report never counts as "full". It produces a
STALE_REPORTS decision so the caller can nudge those shelters to re-report.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from .imd_rule import ImdLevel, ImdResult

__all__ = [
    "FRESH_WINDOW",
    "IST",
    "Shelter",
    "TripDecision",
    "make_incident_id",
    "night_date",
    "zone_should_trip",
]

# India has no daylight saving, so a fixed offset is exact and avoids
# depending on tzdata being present in the Lambda runtime.
IST = timezone(timedelta(hours=5, minutes=30), name="IST")

FRESH_WINDOW = timedelta(hours=6)
# Reports stamped further in the future than this are treated as bad data.
MAX_CLOCK_SKEW = timedelta(minutes=5)
# A "night" runs from noon to noon IST, so 12:40 AM belongs to the previous date.
NIGHT_OFFSET = timedelta(hours=12)


@dataclass(frozen=True)
class Shelter:
    shelter_id: str
    zone_id: str
    free_beds: int | None
    reported_at: datetime | None


@dataclass(frozen=True)
class TripDecision:
    trip: bool
    # ZONE_FULL | BEDS_AVAILABLE | STALE_REPORTS | WEATHER_NOT_COLD | WEATHER_UNKNOWN | NO_SHELTERS
    reason: str
    zone_id: str
    total_free_beds: int | None
    stale_shelter_ids: tuple[str, ...] = field(default_factory=tuple)
    incident_id: str | None = None


def _require_aware(dt: datetime, name: str) -> None:
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")


def night_date(now: datetime) -> date:
    """The IST 'night' a moment belongs to (noon-to-noon)."""
    _require_aware(now, "now")
    return (now.astimezone(IST) - NIGHT_OFFSET).date()


def make_incident_id(zone_id: str, now: datetime) -> str:
    """Deterministic id: one incident per zone per night (used for the DynamoDB dedupe)."""
    return f"{zone_id}#{night_date(now).isoformat()}"


def _is_stale(shelter: Shelter, now: datetime) -> bool:
    if shelter.free_beds is None or shelter.reported_at is None:
        return True
    _require_aware(shelter.reported_at, f"reported_at of {shelter.shelter_id}")
    age = now - shelter.reported_at
    if age < -MAX_CLOCK_SKEW:
        return True  # stamped in the future: bad data
    return age > FRESH_WINDOW


def zone_should_trip(
    imd: ImdResult | None,
    zone_id: str,
    shelters: list[Shelter],
    now: datetime,
    pre_alert: bool = False,
) -> TripDecision:
    """Decide whether one zone trips. See module docstring for the rule."""
    _require_aware(now, "now")
    for s in shelters:
        if s.zone_id != zone_id:
            raise ValueError(f"shelter {s.shelter_id} is in zone {s.zone_id}, not {zone_id}")
        if s.free_beds is not None and s.free_beds < 0:
            raise ValueError(f"shelter {s.shelter_id} has negative free_beds")

    def decision(trip: bool, reason: str, total: int | None, stale: tuple[str, ...] = ()) -> TripDecision:
        return TripDecision(
            trip=trip,
            reason=reason,
            zone_id=zone_id,
            total_free_beds=total,
            stale_shelter_ids=stale,
            incident_id=make_incident_id(zone_id, now) if trip else None,
        )

    if imd is None or imd.level is ImdLevel.UNKNOWN:
        return decision(False, "WEATHER_UNKNOWN", None)

    cold = imd.level in (ImdLevel.COLD_WAVE, ImdLevel.SEVERE) or (pre_alert and imd.below_gate)
    if not cold:
        return decision(False, "WEATHER_NOT_COLD", None)

    if not shelters:
        return decision(False, "NO_SHELTERS", None)

    stale = tuple(sorted(s.shelter_id for s in shelters if _is_stale(s, now)))
    if stale:
        return decision(False, "STALE_REPORTS", None, stale)

    total = sum(s.free_beds for s in shelters)  # type: ignore[misc]  # all fresh => not None
    if total > 0:
        return decision(False, "BEDS_AVAILABLE", total)

    return decision(True, "ZONE_FULL", 0)
