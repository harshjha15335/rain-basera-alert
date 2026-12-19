"""StatusFn: GET /api/status. Read-only aggregate for the public board.

The response is built field by field to match contracts/status_response.schema.json, whose objects
are all closed. Task tokens, chat ids, transcripts and execution ARNs are never copied, so they
cannot reach the board even if an item holds them.

Labels are fixed by where each value comes from: tonight's minimum is LIVE (Open-Meteo), the normal
is DERIVED (ERA5 1991-2020), and every shelter value is SIMULATED.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayHttpResolver, Response, content_types
from boto3.dynamodb.conditions import Key

from rb_shared import aws, config, shelters
from rb_shared.models import (
    STATION_DELHI,
    ContractError,
    Incident,
    Shelter,
    WeatherReading,
    iso_ist,
    parse_ts,
)
from rb_shared.tripwire import FRESH_WINDOW, IST, MAX_CLOCK_SKEW

logger, tracer = Logger(), Tracer()
app = APIGatewayHttpResolver()

STALE_AFTER_HOURS = 6  # the contract's const; test_status_api checks it equals tripwire.FRESH_WINDOW
MAX_INCIDENTS = 20
DISCLAIMER = "Single-point approximation of the IMD cold-wave criteria, not an official IMD declaration."
HEADERS = {"Cache-Control": "no-store"}


def _flag(fn) -> bool:
    try:
        return fn()
    except config.ConfigError as exc:
        logger.warning("flag_unreadable", extra={"error": str(exc)})
        return False


def shelter_stale(shelter: Shelter, now: datetime) -> bool:
    """Same rule as the tripwire: no report, older than 6 h, or stamped in the future."""
    if shelter.free_beds is None or shelter.reported_at is None:
        return True
    age = now - parse_ts(shelter.reported_at)
    return age < -MAX_CLOCK_SKEW or age > FRESH_WINDOW


def weather_view(now: datetime) -> dict[str, Any] | None:
    page = aws.table(config.env("WEATHER_TABLE")).query(
        KeyConditionExpression=Key("station").eq(STATION_DELHI), ScanIndexForward=False, Limit=1
    )
    items = page.get("Items") or []
    if not items:
        return None
    reading = WeatherReading.from_dict(items[0])
    return {
        "station": reading.station,
        "fetched_at": reading.fetched_at,
        "target_date": reading.target_date,
        "source": "open-meteo",
        "tmin_tonight_c": reading.tmin_tonight_c,
        "tmin_label": "LIVE",
        "normal_c": reading.normal_c,
        "normal_label": "DERIVED",
        "departure_c": reading.departure_c,
        "imd_level": reading.imd_level.value,
        "stale": reading.is_stale(now),
        "disclaimer": DISCLAIMER,
    }


def zone_view(zone: config.Zone, now: datetime) -> dict[str, Any]:
    found, bad = shelters.in_zone(aws.table(config.env("SHELTERS_TABLE")), zone.zone_id)
    if bad:
        logger.warning("malformed_shelters_hidden", extra={"zone_id": zone.zone_id, "shelter_ids": bad})
    rows = []
    for s in sorted(found, key=lambda s: s.shelter_id):
        rows.append(
            {
                "shelter_id": s.shelter_id,
                "name": s.name,
                "capacity": s.capacity,
                "free_beds": s.free_beds,
                "reported_at": s.reported_at,
                "report_source": s.report_source.value,
                "data_label": "SIMULATED",
                "stale": shelter_stale(s, now),
            }
        )
    any_stale = any(r["stale"] for r in rows)
    return {
        "zone_id": zone.zone_id,
        "zone_name_hi": zone.name_hi,
        "total_capacity": sum(r["capacity"] for r in rows),
        # A stale report is never counted as full, so the total is unknown while any is stale.
        "total_free_beds": None if any_stale or not rows else sum(r["free_beds"] for r in rows),
        "any_stale": any_stale or not rows,
        "shelters": rows,
    }


def incident_view(inc: Incident) -> dict[str, Any]:
    return {
        "incident_id": inc.incident_id,
        "zone_id": inc.zone_id,
        "night_date": inc.night_date,
        "status": inc.status.value,
        "imd_level": inc.imd_level.value,
        "tmin_c": inc.tmin_c,
        "brief_source": inc.brief_source.value if inc.brief_source else None,
        "brief_text": inc.brief_text,
        "attempt": inc.attempt,
        "acked_by": inc.acked_by,
        "acked_at": inc.acked_at,
        "delivered_at": inc.delivered_at,
        "demo_mode": inc.demo_mode,
        "created_at": inc.created_at,
        "updated_at": inc.updated_at,
    }


def incidents_view() -> list[dict[str, Any]]:
    """Newest night first, then newest update. A Scan: the table holds 30 days of a few zones."""
    table = aws.table(config.env("INCIDENTS_TABLE"))
    found: list[Incident] = []
    kwargs: dict[str, Any] = {}
    while True:
        page = table.scan(**kwargs)
        for item in page.get("Items", []):
            try:
                found.append(Incident.from_dict(item))
            except (ContractError, KeyError, ValueError):
                logger.warning(
                    "malformed_incident_hidden", extra={"incident_id": str(item.get("incident_id"))}
                )
        if "LastEvaluatedKey" not in page:
            break
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    found.sort(key=lambda i: (i.night_date, parse_ts(i.updated_at)), reverse=True)
    return [incident_view(i) for i in found[:MAX_INCIDENTS]]


@tracer.capture_method
def build_status(now: datetime) -> dict[str, Any]:
    return {
        "generated_at": iso_ist(now),
        "demo_mode": _flag(config.demo_mode),
        "kill_switch": _flag(config.kill_switch_on),
        "stale_after_hours": STALE_AFTER_HOURS,
        "weather": weather_view(now),
        "zones": [zone_view(z, now) for z in config.zones()],
        "incidents": incidents_view(),
    }


@app.get("/api/status")
def status() -> Response:
    try:
        body = build_status(datetime.now(IST))
    except config.ConfigError as exc:
        logger.error("status_config_error", extra={"error": str(exc)})
        return Response(503, content_types.APPLICATION_JSON, {"error": "configuration unavailable"}, HEADERS)
    return Response(200, content_types.APPLICATION_JSON, body, HEADERS)


@logger.inject_lambda_context(log_event=False, correlation_id_path="requestContext.requestId")
@tracer.capture_lambda_handler
def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    return app.resolve(event, context)
