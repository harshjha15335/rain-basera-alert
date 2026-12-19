"""IngestWeatherFn: LIVE tmin -> IMD rule -> tripwire -> dedupe -> StartExecution.

The forecast payloads here are SYNTHETIC test inputs in Open-Meteo's response shape, not recorded
data: the temperatures are chosen to hit each branch (3.4 °C cold, 10.0 °C not cold). The normal
is the real DERIVED ERA5 value from normals_delhi.json (12-20 -> 9.2 °C).
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta

import jsonschema
import pytest
from botocore.stub import ANY, Stubber

from rb_shared import aws
from rb_shared.tripwire import IST

from .conftest import ROOT, STATE_MACHINE_ARN, ApiSpy, load_handler

NOW = datetime(2026, 12, 19, 22, 0, tzinfo=IST)  # night 2026-12-19, target morning 2026-12-20
SCHEMA = json.loads((ROOT / "contracts" / "dispatch_input.schema.json").read_text(encoding="utf-8"))


def synthetic_forecast(tmin_target: float | None) -> dict:
    return {
        "latitude": 28.625,
        "longitude": 77.25,
        "timezone": "Asia/Kolkata",
        "daily_units": {"time": "iso8601", "temperature_2m_min": "°C"},
        "daily": {
            "time": ["2026-12-19", "2026-12-20", "2026-12-21"],
            "temperature_2m_min": [6.1, tmin_target, 7.0],
        },
    }


@pytest.fixture
def iw(stack):
    for n in (1, 2, 3):  # DL-CENTRAL full, DL-SOUTH has beds, all reported just now
        stack.add_shelter(f"SH#DL-CENTRAL-{n:02d}", capacity=40, free=0, reported=NOW - timedelta(minutes=5))
        stack.add_shelter(
            f"SH#DL-SOUTH-{n:02d}", zone="DL-SOUTH", capacity=30, free=n, reported=NOW - timedelta(minutes=5)
        )
    return load_handler("ingest_weather.app")


@pytest.fixture
def forecast(iw, stack):
    def set_tmin(value):
        stack.monkeypatch.setattr(iw, "fetch_forecast", lambda: synthetic_forecast(value))

    set_tmin(3.4)
    return set_tmin


@pytest.fixture
def sfn():
    client = aws.sfn()
    spy = ApiSpy(client)
    with Stubber(client) as stub:
        yield stub, spy


def _expect_start(stub, n: int = 1) -> None:
    for i in range(n):
        stub.add_response(
            "start_execution",
            {
                "executionArn": f"{STATE_MACHINE_ARN.replace(':stateMachine:', ':execution:')}:x{i}",
                "startDate": NOW,
            },
            {"stateMachineArn": STATE_MACHINE_ARN, "name": ANY, "input": ANY},
        )


def _zones(result: dict) -> dict:
    return {z["zone_id"]: z for z in result["zones"]}


def test_cold_full_zone_trips_once_with_a_schema_valid_input(stack, iw, forecast, sfn):
    stub, spy = sfn
    _expect_start(stub)
    result = iw.run({}, NOW)

    zones = _zones(result)
    assert zones["DL-CENTRAL"] == {
        "zone_id": "DL-CENTRAL",
        "decision": "ZONE_FULL",
        "action": "DISPATCHED",
        "incident_id": "DL-CENTRAL#2026-12-19",
    }
    assert zones["DL-SOUTH"]["decision"] == "BEDS_AVAILABLE" and "action" not in zones["DL-SOUTH"]
    assert result["weather"]["target_date"] == "2026-12-20"
    assert (result["weather"]["tmin_tonight_c"], result["weather"]["normal_c"]) == (3.4, 9.2)

    ((name, params),) = spy.calls
    assert name == "StartExecution" and params["name"] == f"DL-CENTRAL_2026-12-19_{int(NOW.timestamp())}"
    dispatch = json.loads(params["input"])
    jsonschema.validate(dispatch, SCHEMA)
    assert dispatch["imd"]["basis"] == "ACTUAL_LE_4+DEPARTURE"
    assert dispatch["cfg"]["ackTimeoutSeconds"] == 600 and dispatch["cfg"]["demo_mode"] is False
    assert [v["id"] for v in dispatch["cfg"]["volunteers"]] == ["V1", "V2", "V3"]

    incident = stack.incidents.get_item(Key={"incident_id": "DL-CENTRAL#2026-12-19"})["Item"]
    assert incident["status"] == "OPEN" and incident["execution_arn"].endswith(":x0")
    weather = stack.table("WeatherReadingsTable").scan()["Items"]
    assert len(weather) == 1 and weather[0]["data_label"] == "LIVE"


def test_second_run_the_same_night_is_deduplicated(stack, iw, forecast, sfn):
    stub, spy = sfn
    _expect_start(stub)
    iw.run({}, NOW)
    later = iw.run({}, NOW + timedelta(minutes=30))
    assert _zones(later)["DL-CENTRAL"]["action"] == "DEDUPED"
    assert spy.names() == ["StartExecution"]


def test_not_cold_never_trips(stack, iw, forecast, sfn):
    forecast(10.0)
    result = iw.run({}, NOW)
    assert {z["decision"] for z in result["zones"]} == {"WEATHER_NOT_COLD"}
    assert sfn[1].calls == []


@pytest.mark.parametrize("tmin", [None])
def test_missing_temperature_never_trips(stack, iw, forecast, sfn, tmin):
    forecast(tmin)
    result = iw.run({}, NOW)
    assert result["zones"] == [] and result["weather"]["imd_level"] == "UNKNOWN"
    assert sfn[1].calls == []


def test_forecast_outage_never_trips(stack, iw, sfn):
    def down():
        raise iw.ForecastUnavailable("URLError")

    stack.monkeypatch.setattr(iw, "fetch_forecast", down)
    result = iw.run({}, NOW)
    assert result["zones"] == [] and sfn[1].calls == []


def test_force_level_is_ignored_unless_demo_mode(stack, iw, forecast, sfn):
    forecast(10.0)
    result = iw.run({"force_level": "SEVERE"}, NOW)
    assert result["forced"] is None and sfn[1].calls == []


def test_force_level_in_demo_mode_keeps_the_live_temperature(stack, iw, forecast, sfn):
    stub, spy = sfn
    forecast(10.0)
    stack.put_param("demo_mode", "true")
    _expect_start(stub)
    result = iw.run({"force_level": "SEVERE"}, NOW)
    assert result["forced"] == "SEVERE"
    dispatch = json.loads(spy.calls[0][1]["input"])
    jsonschema.validate(dispatch, SCHEMA)
    assert dispatch["imd"] == {
        "level": "SEVERE",
        "tmin_c": 10.0,  # the real reading, not a made-up cold one
        "normal_c": 9.2,
        "departure_c": 0.8,
        "basis": "DEMO_FORCED",
    }
    assert dispatch["cfg"]["demo_mode"] is True and dispatch["cfg"]["ackTimeoutSeconds"] == 15


def test_force_level_reads_demo_mode_fresh(stack, iw, forecast, sfn):
    """demo_trip.py flips demo_mode and invokes at once: a cached 'false' must not win."""
    stub, _ = sfn
    from rb_shared import config

    assert config.demo_mode() is False  # now cached for 30 s
    stack.session.client("ssm").put_parameter(
        Name="/rainbasera/demo_mode", Value="true", Type="String", Overwrite=True
    )  # no cache clear
    _expect_start(stub)
    assert iw.run({"force_level": "SEVERE"}, NOW)["forced"] == "SEVERE"


def test_dry_run_writes_and_starts_nothing(stack, iw, forecast, sfn):
    result = iw.run({"dry_run": True}, NOW)
    assert _zones(result)["DL-CENTRAL"]["decision"] == "ZONE_FULL"
    assert sfn[1].calls == []
    assert stack.incidents.scan()["Items"] == []
    assert stack.table("WeatherReadingsTable").scan()["Items"] == []


def test_missing_volunteers_blocks_dispatch(stack, iw, forecast, sfn):
    stack.session.client("ssm").delete_parameter(Name="/rainbasera/volunteers")
    from aws_lambda_powertools.utilities import parameters

    parameters.clear_caches()
    result = iw.run({}, NOW)
    assert _zones(result)["DL-CENTRAL"]["action"] == "BLOCKED_NO_VOLUNTEERS"
    assert sfn[1].calls == [] and stack.incidents.scan()["Items"] == []


def test_stale_shelter_blocks_the_trip_and_nudges_staff(stack, iw, forecast, sfn):
    stack.add_shelter(
        "SH#DL-CENTRAL-02", capacity=40, free=0, reported=NOW - timedelta(hours=8), staff=2000000002
    )
    result = iw.run({}, NOW)
    assert _zones(result)["DL-CENTRAL"]["decision"] == "STALE_REPORTS"
    assert sfn[1].calls == []
    (nudge,) = stack.tg.sent()
    assert nudge["chat_id"] == 2000000002


def test_stale_nudge_is_rate_limited_to_the_first_half_hour(stack, iw, forecast, sfn):
    stack.add_shelter(
        "SH#DL-CENTRAL-02", capacity=40, free=0, reported=NOW - timedelta(hours=8), staff=2000000002
    )
    iw.run({}, NOW + timedelta(minutes=30))
    assert stack.tg.sent() == []


def test_tmin_for_picks_the_target_morning():
    from ingest_weather.app import tmin_for

    payload = synthetic_forecast(3.4)
    assert tmin_for(payload, "2026-12-20") == 3.4
    assert tmin_for(payload, "2026-12-19") == 6.1
    assert tmin_for(payload, "2026-12-25") is None
    assert tmin_for({}, "2026-12-20") is None
