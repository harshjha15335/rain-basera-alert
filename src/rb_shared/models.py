"""Data contracts shared by every function (frozen Sat 2:30 PM, see docs/blueprint.md section 3).

Plain dataclasses, stdlib only: Lambda code ships no compiled packages, so no Pydantic.

* ``to_dict()`` returns JSON-ready primitives (str, int, float, bool, None, list, dict).
* ``from_dict()`` accepts either JSON or a DynamoDB item, whose numbers arrive as ``Decimal``.
* ``to_item()`` returns a DynamoDB-ready dict: floats become ``Decimal`` and ``None`` values are dropped.

``DispatchInput`` must stay in step with ``contracts/dispatch_input.schema.json``;
``tests/unit/test_contracts.py`` checks both against the same example.

Weather semantics: ``tmin_tonight_c`` is the forecast daily minimum for ``target_date``, the calendar
date of the morning that ends the night (``night_date + 1``). Open-Meteo's ``daily[0]`` is the minimum
of the morning that has already passed, so ingest must never use it for tonight.

All timestamps are ISO-8601 strings with an explicit offset (IST, ``+05:30``). Use ``iso_ist()`` to
write them and ``parse_ts()`` to read them.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any

from .imd_rule import ImdLevel, ImdResult
from .tripwire import IST
from .tripwire import Shelter as TripwireShelter

__all__ = [
    "ACK_TIMEOUT_DEMO_S",
    "ACK_TIMEOUT_S",
    "DELIVER_TIMEOUT_DEMO_S",
    "DELIVER_TIMEOUT_S",
    "DEMO_FORCED",
    "MIN_VOLUNTEERS",
    "STATION_DELHI",
    "WEATHER_STALE_AFTER",
    "BriefSource",
    "ContractError",
    "DataLabel",
    "DispatchConfig",
    "DispatchInput",
    "ImdSnapshot",
    "Incident",
    "IncidentStatus",
    "ReportSource",
    "Shelter",
    "ShelterSnapshot",
    "Volunteer",
    "WeatherReading",
    "iso_ist",
    "parse_ts",
    "target_date_for_night",
    "to_item",
]

STATION_DELHI = "DELHI_28.58_77.21"

# Step Functions timeouts (TimeoutSecondsPath reads these from $.cfg).
ACK_TIMEOUT_S = 600
DELIVER_TIMEOUT_S = 7200
ACK_TIMEOUT_DEMO_S = 15
DELIVER_TIMEOUT_DEMO_S = 45

# PickVolunteer indexes cfg.volunteers with attempt 0, 1, 2 before escalating.
MIN_VOLUNTEERS = 3

# Ingest runs every 30 min; three missed pulls make the reading STALE (never trips, board shows STALE).
WEATHER_STALE_AFTER = timedelta(minutes=90)

# imd.basis of a demo_trip.py dispatch: the level is forced, tmin/normal/departure stay the real values.
DEMO_FORCED = "DEMO_FORCED"

_INCIDENT_ID = re.compile(r"^(?P<zone>[A-Z0-9][A-Z0-9-]*)#(?P<night>\d{4}-\d{2}-\d{2})$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_BASIS = re.compile(
    r"^(NONE|DEMO_FORCED|(ACTUAL_LE_2|ACTUAL_LE_4|DEPARTURE)(\+(ACTUAL_LE_2|ACTUAL_LE_4|DEPARTURE))*)$"
)


class ContractError(ValueError):
    """A payload or item does not match the frozen contract."""


class DataLabel(StrEnum):
    LIVE = "LIVE"  # real Open-Meteo forecast
    DERIVED = "DERIVED"  # ERA5 1991-2020 normals computed by scripts/build_normals.py
    SIMULATED = "SIMULATED"  # seeded shelters and volunteers


class ReportSource(StrEnum):
    VOICE = "VOICE"
    BUTTON = "BUTTON"
    SEED = "SEED"


class BriefSource(StrEnum):
    BEDROCK = "BEDROCK"
    TEMPLATE = "TEMPLATE"  # DispatchBriefFn fallback (TEMPLATE_HI)
    STATIC_SFN = "STATIC_SFN"  # UseStaticBrief state, when DispatchBriefFn itself failed


class IncidentStatus(StrEnum):
    OPEN = "OPEN"  # written by IngestWeatherFn with attribute_not_exists
    DISPATCHING = "DISPATCHING"  # MarkDispatching
    AWAITING_ACK = "AWAITING_ACK"  # NotifyVolunteerFn stage=ACK stored the ack token
    ACKED = "ACKED"  # MarkAcked
    AWAITING_DELIVERY = "AWAITING_DELIVERY"  # NotifyVolunteerFn stage=DELIVER stored the deliver token
    DELIVERED = "DELIVERED"  # MarkDelivered (final)
    DELIVERY_OVERDUE = "DELIVERY_OVERDUE"  # MarkOverdue (final)
    ESCALATED_UNCLAIMED = "ESCALATED_UNCLAIMED"  # MarkUnclaimed (final)


FINAL_STATUSES = frozenset(
    {IncidentStatus.DELIVERED, IncidentStatus.DELIVERY_OVERDUE, IncidentStatus.ESCALATED_UNCLAIMED}
)


# --------------------------------------------------------------------------- helpers


def iso_ist(dt: datetime) -> str:
    """Aware datetime -> ISO-8601 string in IST, second precision (e.g. 2026-12-19T22:10:00+05:30)."""
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ContractError("datetime must be timezone-aware")
    return dt.astimezone(IST).replace(microsecond=0).isoformat()


def parse_ts(value: str) -> datetime:
    """ISO-8601 string with an offset -> aware datetime. Naive strings are rejected."""
    try:
        dt = datetime.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise ContractError(f"not an ISO-8601 timestamp: {value!r}") from exc
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ContractError(f"timestamp has no offset: {value!r}")
    return dt


def target_date_for_night(night: date | str) -> str:
    """The date whose daily minimum is 'tonight's minimum': the morning after night_date."""
    d = date.fromisoformat(night) if isinstance(night, str) else night
    return (d + timedelta(days=1)).isoformat()


def _num(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ContractError(f"expected a number, got {value!r}")
    return float(value)


def _int(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ContractError(f"expected an integer, got {value!r}")
    if isinstance(value, Decimal | float) and value != int(value):
        raise ContractError(f"expected an integer, got {value!r}")
    return int(value)


def _req(data: Mapping[str, Any], key: str) -> Any:
    try:
        value = data[key]
    except KeyError:
        raise ContractError(f"missing required field {key!r}") from None
    if value is None:
        raise ContractError(f"field {key!r} must not be null")
    return value


def _ts_or_none(value: Any) -> str | None:
    if value is None:
        return None
    parse_ts(value)
    return str(value)


def _to_ddb(value: Any) -> Any:
    if isinstance(value, bool):
        return value
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, dict):
        return {k: _to_ddb(v) for k, v in value.items() if v is not None}
    if isinstance(value, list | tuple):
        return [_to_ddb(v) for v in value]
    return value


def to_item(data: Mapping[str, Any]) -> dict[str, Any]:
    """JSON-ready dict -> DynamoDB item (floats as Decimal, None values dropped)."""
    return _to_ddb(dict(data))


# --------------------------------------------------------------------------- table models


@dataclass(frozen=True)
class Shelter:
    """One item in ShelterStatusTable (PK shelter_id, GSI ByZone)."""

    shelter_id: str
    zone_id: str
    name: str
    capacity: int
    free_beds: int | None
    reported_at: str | None
    report_source: ReportSource = ReportSource.SEED
    data_label: DataLabel = DataLabel.SIMULATED
    staff_chat_id: int | None = None
    last_transcript: str | None = None
    pending_count: int | None = None
    lat: float | None = None
    lon: float | None = None

    def __post_init__(self) -> None:
        if self.capacity < 0:
            raise ContractError(f"{self.shelter_id}: capacity must be >= 0")
        if self.free_beds is not None and not 0 <= self.free_beds <= self.capacity:
            raise ContractError(f"{self.shelter_id}: free_beds must be between 0 and capacity")
        if self.reported_at is not None:
            parse_ts(self.reported_at)

    def to_tripwire(self) -> TripwireShelter:
        reported = parse_ts(self.reported_at) if self.reported_at else None
        return TripwireShelter(self.shelter_id, self.zone_id, self.free_beds, reported)

    def snapshot(self) -> ShelterSnapshot:
        """Freeze this shelter into a dispatch. Only fresh shelters dispatch, so both fields must be set."""
        if self.free_beds is None or self.reported_at is None:
            raise ContractError(f"{self.shelter_id}: no bed report to snapshot (stale is not full)")
        return ShelterSnapshot(
            shelter_id=self.shelter_id,
            name=self.name,
            free_beds=self.free_beds,
            reported_at=self.reported_at,
            data_label=self.data_label,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "shelter_id": self.shelter_id,
            "zone_id": self.zone_id,
            "name": self.name,
            "capacity": self.capacity,
            "free_beds": self.free_beds,
            "reported_at": self.reported_at,
            "report_source": self.report_source.value,
            "data_label": self.data_label.value,
            "staff_chat_id": self.staff_chat_id,
            "last_transcript": self.last_transcript,
            "pending_count": self.pending_count,
            "lat": self.lat,
            "lon": self.lon,
        }

    def to_item(self) -> dict[str, Any]:
        return to_item(self.to_dict())

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Shelter:
        try:
            return cls(
                shelter_id=str(_req(data, "shelter_id")),
                zone_id=str(_req(data, "zone_id")),
                name=str(_req(data, "name")),
                capacity=_int(_req(data, "capacity")),  # type: ignore[arg-type]
                free_beds=_int(data.get("free_beds")),
                reported_at=data.get("reported_at"),
                report_source=ReportSource(data.get("report_source", ReportSource.SEED)),
                data_label=DataLabel(data.get("data_label", DataLabel.SIMULATED)),
                staff_chat_id=_int(data.get("staff_chat_id")),
                last_transcript=data.get("last_transcript"),
                pending_count=_int(data.get("pending_count")),
                lat=_num(data.get("lat")),
                lon=_num(data.get("lon")),
            )
        except ValueError as exc:  # bad enum value
            raise ContractError(str(exc)) from exc


@dataclass(frozen=True)
class WeatherReading:
    """One item in WeatherReadingsTable (PK station, SK fetched_at)."""

    station: str
    fetched_at: str
    target_date: str
    tmin_tonight_c: float | None
    normal_c: float | None
    departure_c: float | None
    imd_level: ImdLevel
    expires_at: int
    source: str = "open-meteo"
    data_label: DataLabel = DataLabel.LIVE

    def __post_init__(self) -> None:
        parse_ts(self.fetched_at)
        if not _DATE.match(self.target_date):
            raise ContractError(f"target_date must be YYYY-MM-DD, got {self.target_date!r}")
        if self.tmin_tonight_c is None and self.imd_level is not ImdLevel.UNKNOWN:
            raise ContractError("a reading without tmin must have imd_level UNKNOWN")

    def is_stale(self, now: datetime) -> bool:
        """A missing or old reading never trips; the board shows STALE."""
        if self.imd_level is ImdLevel.UNKNOWN or self.tmin_tonight_c is None:
            return True
        return now - parse_ts(self.fetched_at) > WEATHER_STALE_AFTER

    def to_dict(self) -> dict[str, Any]:
        return {
            "station": self.station,
            "fetched_at": self.fetched_at,
            "target_date": self.target_date,
            "tmin_tonight_c": self.tmin_tonight_c,
            "normal_c": self.normal_c,
            "departure_c": self.departure_c,
            "imd_level": self.imd_level.value,
            "expires_at": self.expires_at,
            "source": self.source,
            "data_label": self.data_label.value,
        }

    def to_item(self) -> dict[str, Any]:
        return to_item(self.to_dict())

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> WeatherReading:
        try:
            return cls(
                station=str(_req(data, "station")),
                fetched_at=str(_req(data, "fetched_at")),
                target_date=str(_req(data, "target_date")),
                tmin_tonight_c=_num(data.get("tmin_tonight_c")),
                normal_c=_num(data.get("normal_c")),
                departure_c=_num(data.get("departure_c")),
                imd_level=ImdLevel(_req(data, "imd_level")),
                expires_at=_int(_req(data, "expires_at")),  # type: ignore[arg-type]
                source=str(data.get("source", "open-meteo")),
                data_label=DataLabel(data.get("data_label", DataLabel.LIVE)),
            )
        except ValueError as exc:
            if isinstance(exc, ContractError):
                raise
            raise ContractError(str(exc)) from exc


@dataclass(frozen=True)
class Incident:
    """One item in IncidentsTable (PK incident_id = {zone_id}#{night_date}, GSI ByStatus).

    ``ack_token`` and ``deliver_token`` are Step Functions task tokens. They live only here (never in
    Telegram callback_data, capped at 64 bytes) and must never be returned by the status API.
    ``current_volunteer`` is the Telegram user id of the volunteer being asked; in a private chat this
    equals their chat_id, and the webhook compares it with ``callback_query.from.id``.
    """

    incident_id: str
    zone_id: str
    night_date: str
    status: IncidentStatus
    imd_level: ImdLevel
    tmin_c: float
    normal_c: float | None
    departure_c: float | None
    created_at: str
    updated_at: str
    expires_at: int
    demo_mode: bool = False
    attempt: int = 0
    brief_text: str | None = None
    brief_source: BriefSource | None = None
    audio_key: str | None = None
    current_volunteer: int | None = None
    ack_token: str | None = None
    deliver_token: str | None = None
    acked_by: str | None = None
    acked_at: str | None = None
    delivered_at: str | None = None
    execution_arn: str | None = None

    def __post_init__(self) -> None:
        m = _INCIDENT_ID.match(self.incident_id)
        if not m or m["zone"] != self.zone_id or m["night"] != self.night_date:
            expected = f"{self.zone_id}#{self.night_date}"
            raise ContractError(f"incident_id {self.incident_id!r} must be {expected!r}")
        for name in ("created_at", "updated_at", "acked_at", "delivered_at"):
            _ts_or_none(getattr(self, name))
        if self.attempt < 0:
            raise ContractError("attempt must be >= 0")

    @property
    def is_final(self) -> bool:
        return self.status in FINAL_STATUSES

    def to_dict(self) -> dict[str, Any]:
        return {
            "incident_id": self.incident_id,
            "zone_id": self.zone_id,
            "night_date": self.night_date,
            "status": self.status.value,
            "imd_level": self.imd_level.value,
            "tmin_c": self.tmin_c,
            "normal_c": self.normal_c,
            "departure_c": self.departure_c,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "expires_at": self.expires_at,
            "demo_mode": self.demo_mode,
            "attempt": self.attempt,
            "brief_text": self.brief_text,
            "brief_source": self.brief_source.value if self.brief_source else None,
            "audio_key": self.audio_key,
            "current_volunteer": self.current_volunteer,
            "ack_token": self.ack_token,
            "deliver_token": self.deliver_token,
            "acked_by": self.acked_by,
            "acked_at": self.acked_at,
            "delivered_at": self.delivered_at,
            "execution_arn": self.execution_arn,
        }

    def to_item(self) -> dict[str, Any]:
        return to_item(self.to_dict())

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Incident:
        try:
            brief_source = data.get("brief_source")
            return cls(
                incident_id=str(_req(data, "incident_id")),
                zone_id=str(_req(data, "zone_id")),
                night_date=str(_req(data, "night_date")),
                status=IncidentStatus(_req(data, "status")),
                imd_level=ImdLevel(_req(data, "imd_level")),
                tmin_c=_num(_req(data, "tmin_c")),  # type: ignore[arg-type]
                normal_c=_num(data.get("normal_c")),
                departure_c=_num(data.get("departure_c")),
                created_at=str(_req(data, "created_at")),
                updated_at=str(_req(data, "updated_at")),
                expires_at=_int(_req(data, "expires_at")),  # type: ignore[arg-type]
                demo_mode=bool(data.get("demo_mode", False)),
                attempt=_int(data.get("attempt", 0)) or 0,
                brief_text=data.get("brief_text"),
                brief_source=BriefSource(brief_source) if brief_source else None,
                audio_key=data.get("audio_key"),
                current_volunteer=_int(data.get("current_volunteer")),
                ack_token=data.get("ack_token"),
                deliver_token=data.get("deliver_token"),
                acked_by=data.get("acked_by"),
                acked_at=data.get("acked_at"),
                delivered_at=data.get("delivered_at"),
                execution_arn=data.get("execution_arn"),
            )
        except ValueError as exc:
            if isinstance(exc, ContractError):
                raise
            raise ContractError(str(exc)) from exc


# --------------------------------------------------------------------------- DispatchInput


@dataclass(frozen=True)
class ImdSnapshot:
    level: ImdLevel
    tmin_c: float
    normal_c: float | None
    departure_c: float | None
    basis: str

    def __post_init__(self) -> None:
        if self.level is ImdLevel.UNKNOWN:
            raise ContractError("an incident is never dispatched on UNKNOWN weather")
        if not _BASIS.match(self.basis):
            raise ContractError(f"unknown imd basis {self.basis!r}")
        if self.basis == DEMO_FORCED and self.level not in (ImdLevel.COLD_WAVE, ImdLevel.SEVERE):
            raise ContractError("a forced level must be COLD_WAVE or SEVERE")

    @property
    def forced(self) -> bool:
        return self.basis == DEMO_FORCED

    @classmethod
    def from_result(cls, result: ImdResult) -> ImdSnapshot:
        return cls(result.level, result.tmin_c, result.normal_c, result.departure_c, result.basis)

    @classmethod
    def forced_from(cls, result: ImdResult, level: ImdLevel) -> ImdSnapshot:
        """demo_trip.py: force the level, keep the real LIVE temperature, normal and departure."""
        return cls(level, result.tmin_c, result.normal_c, result.departure_c, DEMO_FORCED)

    def to_dict(self) -> dict[str, Any]:
        return {
            "level": self.level.value,
            "tmin_c": self.tmin_c,
            "normal_c": self.normal_c,
            "departure_c": self.departure_c,
            "basis": self.basis,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ImdSnapshot:
        try:
            level = ImdLevel(_req(data, "level"))
        except ValueError as exc:
            if isinstance(exc, ContractError):
                raise
            raise ContractError(str(exc)) from exc
        return cls(
            level=level,
            tmin_c=_num(_req(data, "tmin_c")),  # type: ignore[arg-type]
            normal_c=_num(data.get("normal_c")),
            departure_c=_num(data.get("departure_c")),
            basis=str(_req(data, "basis")),
        )


@dataclass(frozen=True)
class ShelterSnapshot:
    """The shelter facts frozen into a dispatch (what the brief may quote)."""

    shelter_id: str
    name: str
    free_beds: int
    reported_at: str
    data_label: DataLabel = DataLabel.SIMULATED

    def __post_init__(self) -> None:
        if self.free_beds < 0:
            raise ContractError(f"{self.shelter_id}: free_beds must be >= 0")
        if self.data_label is not DataLabel.SIMULATED:
            raise ContractError(f"{self.shelter_id}: shelter data is SIMULATED, never {self.data_label}")
        parse_ts(self.reported_at)

    def to_dict(self) -> dict[str, Any]:
        return {
            "shelter_id": self.shelter_id,
            "name": self.name,
            "free_beds": self.free_beds,
            "reported_at": self.reported_at,
            "data_label": self.data_label.value,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ShelterSnapshot:
        try:
            label = DataLabel(data.get("data_label", DataLabel.SIMULATED))
        except ValueError as exc:
            raise ContractError(str(exc)) from exc
        return cls(
            shelter_id=str(_req(data, "shelter_id")),
            name=str(_req(data, "name")),
            free_beds=_int(_req(data, "free_beds")),  # type: ignore[arg-type]
            reported_at=str(_req(data, "reported_at")),
            data_label=label,
        )


@dataclass(frozen=True)
class Volunteer:
    id: str
    name: str
    chat_id: int

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "chat_id": self.chat_id}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Volunteer:
        return cls(
            id=str(_req(data, "id")),
            name=str(_req(data, "name")),
            chat_id=_int(_req(data, "chat_id")),  # type: ignore[arg-type]
        )


@dataclass(frozen=True)
class DispatchConfig:
    """``$.cfg`` of the execution input. JSON keys keep the blueprint's camelCase timeout names."""

    volunteers: tuple[Volunteer, ...]
    coordinator: Volunteer  # AlertCoordinator target after 3 failed attempts (ESCALATED_UNCLAIMED)
    ack_timeout_seconds: int = ACK_TIMEOUT_S
    deliver_timeout_seconds: int = DELIVER_TIMEOUT_S
    demo_mode: bool = False

    def __post_init__(self) -> None:
        if len(self.volunteers) < MIN_VOLUNTEERS:
            raise ContractError(f"cfg.volunteers needs at least {MIN_VOLUNTEERS} entries")
        if len({v.id for v in self.volunteers}) != len(self.volunteers):
            raise ContractError("cfg.volunteers ids must be unique")
        if self.ack_timeout_seconds < 1 or self.deliver_timeout_seconds < 1:
            raise ContractError("timeouts must be at least 1 second")

    @classmethod
    def for_mode(
        cls,
        volunteers: list[Volunteer] | tuple[Volunteer, ...],
        coordinator: Volunteer,
        demo_mode: bool,
    ) -> DispatchConfig:
        if demo_mode:
            return cls(tuple(volunteers), coordinator, ACK_TIMEOUT_DEMO_S, DELIVER_TIMEOUT_DEMO_S, True)
        return cls(tuple(volunteers), coordinator, ACK_TIMEOUT_S, DELIVER_TIMEOUT_S, False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "volunteers": [v.to_dict() for v in self.volunteers],
            "coordinator": self.coordinator.to_dict(),
            "ackTimeoutSeconds": self.ack_timeout_seconds,
            "deliverTimeoutSeconds": self.deliver_timeout_seconds,
            "demo_mode": self.demo_mode,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> DispatchConfig:
        return cls(
            volunteers=tuple(Volunteer.from_dict(v) for v in _req(data, "volunteers")),
            coordinator=Volunteer.from_dict(_req(data, "coordinator")),
            ack_timeout_seconds=_int(_req(data, "ackTimeoutSeconds")),  # type: ignore[arg-type]
            deliver_timeout_seconds=_int(_req(data, "deliverTimeoutSeconds")),  # type: ignore[arg-type]
            demo_mode=bool(_req(data, "demo_mode")),
        )


@dataclass(frozen=True)
class DispatchInput:
    """The Step Functions StartExecution payload (contracts/dispatch_input.schema.json)."""

    incident_id: str
    zone_id: str
    zone_name_hi: str
    imd: ImdSnapshot
    shelters: tuple[ShelterSnapshot, ...]
    cfg: DispatchConfig = field(repr=False)

    def __post_init__(self) -> None:
        m = _INCIDENT_ID.match(self.incident_id)
        if not m or m["zone"] != self.zone_id:
            raise ContractError(f"incident_id {self.incident_id!r} must start with '{self.zone_id}#'")
        if not self.shelters:
            raise ContractError("a dispatch needs at least one shelter")
        if not self.zone_name_hi.strip():
            raise ContractError("zone_name_hi must not be empty")
        if self.imd.forced and not self.cfg.demo_mode:
            raise ContractError("a DEMO_FORCED level is only allowed while demo_mode is on")

    @property
    def night_date(self) -> str:
        return self.incident_id.split("#", 1)[1]

    @property
    def total_free_beds(self) -> int:
        return sum(s.free_beds for s in self.shelters)

    def to_dict(self) -> dict[str, Any]:
        return {
            "incident_id": self.incident_id,
            "zone_id": self.zone_id,
            "zone_name_hi": self.zone_name_hi,
            "imd": self.imd.to_dict(),
            "shelters": [s.to_dict() for s in self.shelters],
            "cfg": self.cfg.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> DispatchInput:
        return cls(
            incident_id=str(_req(data, "incident_id")),
            zone_id=str(_req(data, "zone_id")),
            zone_name_hi=str(_req(data, "zone_name_hi")),
            imd=ImdSnapshot.from_dict(_req(data, "imd")),
            shelters=tuple(ShelterSnapshot.from_dict(s) for s in _req(data, "shelters")),
            cfg=DispatchConfig.from_dict(_req(data, "cfg")),
        )
