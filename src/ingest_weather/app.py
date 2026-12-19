"""IngestWeatherFn: every 30 min, LIVE tmin -> IMD rule -> zone tripwire -> dedupe -> StartExecution.

Code decides: the only inputs to the alert decision are ``imd_rule.classify`` and
``tripwire.zone_should_trip``. Unknown or stale weather never trips.

Direct invocation (scripts/demo_trip.py):
    {"force_level": "SEVERE"}   honoured only while /rainbasera/demo_mode=true; the reading keeps the
                                real LIVE temperature and the dispatch is marked basis=DEMO_FORCED
    {"dry_run": true}           fetch and decide, write nothing, start nothing (warms the function)
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from botocore.exceptions import ClientError

from rb_shared import aws, config, shelters, telegram
from rb_shared import templates_hi as T
from rb_shared.imd_rule import ImdLevel, ImdResult, MissingReading, classify
from rb_shared.models import (
    STATION_DELHI,
    DispatchConfig,
    DispatchInput,
    ImdSnapshot,
    Incident,
    IncidentStatus,
    WeatherReading,
    iso_ist,
    target_date_for_night,
)
from rb_shared.normals import NormalsError, normal_for
from rb_shared.tripwire import IST, night_date, zone_should_trip

logger, tracer, metrics = Logger(), Tracer(), Metrics()

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
LATITUDE, LONGITUDE = 28.58, 77.21
FETCH_TIMEOUT_S = 5.0
WEATHER_TTL = timedelta(days=7)
INCIDENT_TTL = timedelta(days=30)
FORCEABLE = {"COLD_WAVE": ImdLevel.COLD_WAVE, "SEVERE": ImdLevel.SEVERE}


class ForecastUnavailable(RuntimeError):
    pass


def fetch_forecast() -> dict[str, Any]:
    """Open-Meteo forecast: 5 s timeout, one retry."""
    query = urllib.parse.urlencode(
        {
            "latitude": LATITUDE,
            "longitude": LONGITUDE,
            "daily": "temperature_2m_min",
            "timezone": "Asia/Kolkata",
            "forecast_days": 3,
        }
    )
    request = urllib.request.Request(f"{FORECAST_URL}?{query}", headers={"User-Agent": "rain-basera-alert"})
    last: Exception | None = None
    for attempt in (1, 2):
        try:
            with urllib.request.urlopen(request, timeout=FETCH_TIMEOUT_S) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            last = exc
            if attempt == 1:
                time.sleep(0.5)
    raise ForecastUnavailable(type(last).__name__)


def tmin_for(payload: dict[str, Any], target_date: str) -> float | None:
    """Forecast daily minimum for target_date (the morning after the night), or None."""
    daily = payload.get("daily") or {}
    days, values = daily.get("time") or [], daily.get("temperature_2m_min") or []
    if target_date not in days:
        return None
    value = values[days.index(target_date)] if days.index(target_date) < len(values) else None
    return float(value) if value is not None else None


def read_weather(now: datetime) -> tuple[WeatherReading, ImdResult | None]:
    night = night_date(now)
    target = target_date_for_night(night)
    try:
        tmin = tmin_for(fetch_forecast(), target)
    except ForecastUnavailable as exc:
        logger.warning("forecast_unavailable", extra={"error": str(exc)})
        tmin = None
    try:
        normal = normal_for(target)
    except NormalsError as exc:
        logger.error("normals_unavailable", extra={"error": str(exc)})
        normal = None

    try:
        imd = classify(tmin, normal)
    except MissingReading:
        imd = None
    reading = WeatherReading(
        station=STATION_DELHI,
        fetched_at=iso_ist(now),
        target_date=target,
        tmin_tonight_c=imd.tmin_c if imd else None,
        normal_c=imd.normal_c if imd else normal,
        departure_c=imd.departure_c if imd else None,
        imd_level=imd.level if imd else ImdLevel.UNKNOWN,
        expires_at=int((now + WEATHER_TTL).timestamp()),
    )
    return reading, imd


def _flag(fn, default: bool) -> bool:
    try:
        return fn()
    except config.ConfigError as exc:
        logger.warning("flag_unreadable", extra={"error": str(exc)})
        return default


def _nudge_stale(stale_ids: tuple[str, ...], zone_shelters: list, now: datetime) -> None:
    """Ask stale shelters to re-report. Stateless rate limit: only in the first half of each hour."""
    if now.minute >= 30:
        return
    by_id = {s.shelter_id: s for s in zone_shelters}
    targets = [by_id[i] for i in stale_ids if i in by_id and by_id[i].staff_chat_id]
    if not targets:
        return
    try:
        token = config.bot_token()
    except config.ConfigError as exc:
        logger.warning("nudge_skipped", extra={"error": str(exc)})
        return
    for s in targets:
        try:
            telegram.send_message(token, s.staff_chat_id, T.STALE_NUDGE.format(name=s.name))
        except telegram.TelegramError as exc:
            logger.warning("nudge_failed", extra={"shelter_id": s.shelter_id, "error": str(exc)})


def _start_dispatch(dispatch: DispatchInput, imd: ImdSnapshot, now: datetime) -> dict[str, Any]:
    incidents = aws.table(config.env("INCIDENTS_TABLE"))
    incident = Incident(
        incident_id=dispatch.incident_id,
        zone_id=dispatch.zone_id,
        night_date=dispatch.night_date,
        status=IncidentStatus.OPEN,
        imd_level=imd.level,
        tmin_c=imd.tmin_c,
        normal_c=imd.normal_c,
        departure_c=imd.departure_c,
        created_at=iso_ist(now),
        updated_at=iso_ist(now),
        expires_at=int((now + INCIDENT_TTL).timestamp()),
        demo_mode=dispatch.cfg.demo_mode,
    )
    try:
        incidents.put_item(Item=incident.to_item(), ConditionExpression="attribute_not_exists(incident_id)")
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            logger.info("incident_exists", extra={"incident_id": dispatch.incident_id})
            return {"zone_id": dispatch.zone_id, "action": "DEDUPED", "incident_id": dispatch.incident_id}
        raise

    name = f"{dispatch.zone_id}_{dispatch.night_date}_{int(now.timestamp())}"  # '#' is not allowed in names
    execution = aws.sfn().start_execution(
        stateMachineArn=config.env("STATE_MACHINE_ARN"),
        name=name,
        input=json.dumps(dispatch.to_dict(), ensure_ascii=False),
    )
    incidents.update_item(
        Key={"incident_id": dispatch.incident_id},
        UpdateExpression="SET execution_arn = :e",
        ExpressionAttributeValues={":e": execution["executionArn"]},
    )
    metrics.add_metric(name="TripwireFired", unit=MetricUnit.Count, value=1)
    logger.info("tripwire_fired", extra={"incident_id": dispatch.incident_id, "forced": imd.forced})
    return {"zone_id": dispatch.zone_id, "action": "DISPATCHED", "incident_id": dispatch.incident_id}


@tracer.capture_method
def run(event: dict[str, Any], now: datetime) -> dict[str, Any]:
    dry_run = bool(event.get("dry_run"))
    reading, imd = read_weather(now)
    if not dry_run:
        aws.table(config.env("WEATHER_TABLE")).put_item(Item=reading.to_item())
    logger.info("weather", extra={"reading": reading.to_dict()})

    forced_level = FORCEABLE.get(str(event.get("force_level", "")).upper())
    # A forced trip right after demo_trip.py flips the flag must not see a cached "false".
    demo = _flag(lambda: config.demo_mode(fresh=forced_level is not None), False)
    if forced_level and not demo:
        logger.warning("force_level_ignored", extra={"reason": "demo_mode is off"})
        forced_level = None
    if forced_level and imd is None:
        logger.warning("force_level_ignored", extra={"reason": "no LIVE temperature to attach"})
        forced_level = None

    if reading.is_stale(now) and not forced_level:
        return {"weather": reading.to_dict(), "zones": [], "note": "weather unknown or stale: never trips"}

    decide_on = replace(imd, level=forced_level) if forced_level else imd
    snapshot = ImdSnapshot.forced_from(imd, forced_level) if forced_level else None
    pre_alert = os.environ.get("PRE_ALERT", "false").lower() == "true"
    table = aws.table(config.env("SHELTERS_TABLE"))

    results = []
    for zone in config.zones():
        zone_shelters, bad = shelters.in_zone(table, zone.zone_id)
        if bad:
            logger.warning("malformed_shelters_ignored", extra={"zone_id": zone.zone_id, "shelter_ids": bad})
        decision = zone_should_trip(
            decide_on, zone.zone_id, [s.to_tripwire() for s in zone_shelters], now, pre_alert
        )
        result: dict[str, Any] = {"zone_id": zone.zone_id, "decision": decision.reason}
        if decision.reason == "STALE_REPORTS" and not dry_run:
            _nudge_stale(decision.stale_shelter_ids, zone_shelters, now)
        if decision.trip and not dry_run:
            try:
                vols, coordinator = config.volunteers()
            except config.ConfigError as exc:
                logger.error("dispatch_blocked", extra={"zone_id": zone.zone_id, "error": str(exc)})
                result["action"] = "BLOCKED_NO_VOLUNTEERS"
                results.append(result)
                continue
            imd_snap = snapshot or ImdSnapshot.from_result(imd)  # type: ignore[arg-type]
            dispatch = DispatchInput(
                incident_id=decision.incident_id,  # type: ignore[arg-type]
                zone_id=zone.zone_id,
                zone_name_hi=zone.name_hi,
                imd=imd_snap,
                shelters=tuple(s.snapshot() for s in zone_shelters),
                cfg=DispatchConfig.for_mode(vols, coordinator, demo_mode=demo),
            )
            result.update(_start_dispatch(dispatch, imd_snap, now))
        results.append(result)
    return {
        "weather": reading.to_dict(),
        "forced": forced_level.value if forced_level else None,
        "zones": results,
    }


@logger.inject_lambda_context(log_event=False)
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    return run(event or {}, datetime.now(IST))
