"""StatusFn: GET /api/status matches the contract, labels data honestly and leaks nothing."""

from __future__ import annotations

import json
from datetime import datetime, timedelta

import jsonschema
import pytest

from rb_shared.imd_rule import ImdLevel
from rb_shared.models import BriefSource, Incident, IncidentStatus, WeatherReading, iso_ist
from rb_shared.tripwire import FRESH_WINDOW, IST

from .conftest import ROOT, load_handler

SCHEMA = json.loads((ROOT / "contracts" / "status_response.schema.json").read_text(encoding="utf-8"))
TOKEN = "task-token-secret-" + "s" * 40


@pytest.fixture
def st(stack):
    return load_handler("status_api.app")


def _get(st, ctx, path="/api/status"):
    event = {
        "version": "2.0",
        "routeKey": f"GET {path}",
        "rawPath": path,
        "rawQueryString": "",
        "headers": {"accept": "application/json"},
        "requestContext": {
            "http": {"method": "GET", "path": path, "sourceIp": "203.0.113.9"},
            "requestId": "r",
            "stage": "$default",
        },
        "isBase64Encoded": False,
    }
    return st.handler(event, ctx)


def _body(st, ctx) -> dict:
    resp = _get(st, ctx)
    assert resp["statusCode"] == 200, resp
    assert resp["headers"]["Cache-Control"] == "no-store"
    body = json.loads(resp["body"])
    jsonschema.validate(body, SCHEMA)
    return body


def _weather(stack, now, tmin=3.4, level=ImdLevel.COLD_WAVE, age=timedelta(minutes=10)):
    reading = WeatherReading(
        station="DELHI_28.58_77.21",
        fetched_at=iso_ist(now - age),
        target_date=(now + timedelta(days=1)).date().isoformat(),
        tmin_tonight_c=tmin,
        normal_c=9.2,
        departure_c=None if tmin is None else round(tmin - 9.2, 1),
        imd_level=level,
        expires_at=int((now + timedelta(days=7)).timestamp()),
    )
    stack.table("WeatherReadingsTable").put_item(Item=reading.to_item())


def _incident(stack, now, **kw):
    inc = Incident(
        incident_id=kw.pop("incident_id", "DL-CENTRAL#2026-12-19"),
        zone_id=kw.pop("zone_id", "DL-CENTRAL"),
        night_date=kw.pop("night_date", "2026-12-19"),
        status=kw.pop("status", IncidentStatus.AWAITING_ACK),
        imd_level=ImdLevel.COLD_WAVE,
        tmin_c=3.4,
        normal_c=9.2,
        departure_c=-5.8,
        created_at=iso_ist(now - timedelta(minutes=5)),
        updated_at=kw.pop("updated_at", iso_ist(now)),
        expires_at=int((now + timedelta(days=30)).timestamp()),
        **kw,
    )
    stack.incidents.put_item(Item=inc.to_item())


def test_stale_window_matches_the_tripwire(st):
    assert st.STALE_AFTER_HOURS * 3600 == FRESH_WINDOW.total_seconds()


def test_empty_stack_is_valid(stack, st, ctx):
    body = _body(st, ctx)
    assert body["weather"] is None and body["incidents"] == []
    assert [z["zone_id"] for z in body["zones"]] == ["DL-CENTRAL", "DL-SOUTH"]
    assert all(z["total_free_beds"] is None and z["any_stale"] for z in body["zones"])  # no reports yet


def test_full_board(stack, st, ctx):
    now = datetime.now(IST)
    _weather(stack, now - timedelta(hours=2), tmin=6.0, level=ImdLevel.NORMAL)  # older reading
    _weather(stack, now)
    for n in (1, 2, 3):
        stack.add_shelter(
            f"SH#DL-CENTRAL-{n:02d}", free=0, reported=now - timedelta(minutes=n), staff=2000000000 + n
        )
    stack.add_shelter(
        "SH#DL-SOUTH-01", zone="DL-SOUTH", capacity=30, free=6, reported=now - timedelta(hours=1)
    )
    stack.add_shelter(
        "SH#DL-SOUTH-02", zone="DL-SOUTH", capacity=30, free=0, reported=now - timedelta(hours=8)
    )
    _incident(
        stack,
        now,
        ack_token=TOKEN,
        current_volunteer=1000000002,
        attempt=1,
        execution_arn="arn:aws:states:ap-south-1:123456789012:execution:x:y",
        brief_text="मध्य दिल्ली ...",
        brief_source=BriefSource.TEMPLATE,
    )
    body = _body(st, ctx)

    w = body["weather"]
    assert (w["tmin_tonight_c"], w["tmin_label"], w["normal_label"], w["imd_level"]) == (
        3.4,
        "LIVE",
        "DERIVED",
        "COLD_WAVE",
    )
    assert w["stale"] is False and "not an official IMD declaration" in w["disclaimer"]

    central, south = body["zones"]
    assert (central["total_free_beds"], central["total_capacity"], central["any_stale"]) == (0, 120, False)
    assert all(s["data_label"] == "SIMULATED" for z in body["zones"] for s in z["shelters"])
    assert south["any_stale"] is True and south["total_free_beds"] is None  # stale is never "full"
    assert [s["stale"] for s in south["shelters"]] == [False, True]

    (inc,) = body["incidents"]
    assert (inc["status"], inc["brief_source"], inc["attempt"]) == ("AWAITING_ACK", "TEMPLATE", 1)


def test_nothing_private_reaches_the_board(stack, st, ctx):
    now = datetime.now(IST)
    stack.add_shelter("SH#DL-CENTRAL-01", free=0, reported=now, staff=2000000001)
    stack.shelters.update_item(
        Key={"shelter_id": "SH#DL-CENTRAL-01"},
        UpdateExpression="SET last_transcript = :t, pending_count = :p",
        ExpressionAttributeValues={":t": "निजी ट्रांसक्रिप्ट", ":p": 2},
    )
    _incident(
        stack,
        now,
        status=IncidentStatus.AWAITING_DELIVERY,
        ack_token=TOKEN,
        deliver_token=TOKEN + "d",
        current_volunteer=1000000002,
        acked_by="V2",
        acked_at=iso_ist(now),
        execution_arn="arn:aws:states:ap-south-1:123456789012:execution:secret",
    )
    raw = _get(st, ctx)["body"]
    for secret in (
        TOKEN,
        "1000000002",
        "2000000001",
        "निजी",
        "execution:secret",
        "pending_count",
        "staff_chat_id",
    ):
        assert secret not in raw
    assert json.loads(raw)["incidents"][0]["acked_by"] == "V2"


def test_flags(stack, st, ctx):
    stack.put_param("demo_mode", "true")
    stack.put_param("kill_switch", "on")
    body = _body(st, ctx)
    assert body["demo_mode"] is True and body["kill_switch"] is True


def test_stale_and_unknown_weather_is_flagged(stack, st, ctx):
    now = datetime.now(IST)
    _weather(stack, now, age=timedelta(hours=3))
    assert _body(st, ctx)["weather"]["stale"] is True


def test_missing_weather_reading_is_flagged(stack, st, ctx):
    _weather(stack, datetime.now(IST), tmin=None, level=ImdLevel.UNKNOWN)
    w = _body(st, ctx)["weather"]
    assert w["stale"] is True and w["tmin_tonight_c"] is None and w["imd_level"] == "UNKNOWN"


def test_incidents_newest_night_first_then_newest_update(stack, st, ctx):
    now = datetime.now(IST)
    _incident(
        stack,
        now,
        incident_id="DL-CENTRAL#2026-12-18",
        night_date="2026-12-18",
        status=IncidentStatus.DELIVERED,
    )
    _incident(stack, now - timedelta(minutes=9), incident_id="DL-SOUTH#2026-12-19", zone_id="DL-SOUTH")
    _incident(stack, now)
    ids = [i["incident_id"] for i in _body(st, ctx)["incidents"]]
    assert ids == ["DL-CENTRAL#2026-12-19", "DL-SOUTH#2026-12-19", "DL-CENTRAL#2026-12-18"]


def test_step_functions_timestamps_are_accepted(stack, st, ctx):
    """MarkDispatching writes updated_at from $$.State.EnteredTime (UTC, milliseconds, Z)."""
    now = datetime.now(IST)
    _incident(stack, now, updated_at="2026-12-19T16:40:02.123Z")
    assert _body(st, ctx)["incidents"][0]["updated_at"] == "2026-12-19T16:40:02.123Z"


def test_malformed_items_are_hidden_not_fatal(stack, st, ctx):
    stack.incidents.put_item(Item={"incident_id": "garbage", "status": "OPEN"})
    stack.shelters.put_item(Item={"shelter_id": "SH#DL-CENTRAL-09", "zone_id": "DL-CENTRAL"})
    body = _body(st, ctx)
    assert body["incidents"] == [] and body["zones"][0]["shelters"] == []


def test_missing_zones_config_is_503(stack, st, ctx):
    stack.session.client("ssm").delete_parameter(Name="/rainbasera/zones")
    from aws_lambda_powertools.utilities import parameters

    parameters.clear_caches()
    resp = _get(st, ctx)
    assert resp["statusCode"] == 503 and "configuration" in resp["body"]


def test_unknown_route_is_404(stack, st, ctx):
    assert _get(st, ctx, "/api/other")["statusCode"] == 404


def test_contract_example_still_validates():
    example = json.loads(
        (ROOT / "contracts" / "examples" / "status_response.example.json").read_text(encoding="utf-8")
    )
    jsonschema.validate(example, SCHEMA)
