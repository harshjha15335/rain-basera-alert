"""Contract freeze: the example payloads, the JSON Schemas and rb_shared.models must all agree."""

from __future__ import annotations

import copy
import json
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from rb_shared.imd_rule import ImdLevel, classify
from rb_shared.models import (
    ACK_TIMEOUT_DEMO_S,
    DELIVER_TIMEOUT_DEMO_S,
    DEMO_FORCED,
    ContractError,
    DispatchConfig,
    DispatchInput,
    ImdSnapshot,
    Incident,
    IncidentStatus,
    Shelter,
    Volunteer,
    WeatherReading,
    iso_ist,
    parse_ts,
    target_date_for_night,
)
from rb_shared.tripwire import IST, make_incident_id, night_date, zone_should_trip

CONTRACTS = Path(__file__).resolve().parents[2] / "contracts"


def load(name: str) -> dict:
    return json.loads((CONTRACTS / name).read_text(encoding="utf-8"))


def validator(schema_name: str) -> Draft202012Validator:
    schema = load(schema_name)
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


DISPATCH = validator("dispatch_input.schema.json")
STATUS = validator("status_response.schema.json")
DISPATCH_EXAMPLE = load("examples/dispatch_input.example.json")
STATUS_EXAMPLE = load("examples/status_response.example.json")


COORDINATOR = Volunteer("C1", "Demo Coordinator", 1000000009)


def errors(v: Draft202012Validator, payload: dict) -> list[str]:
    return [e.message for e in v.iter_errors(payload)]


# --------------------------------------------------------------------------- DispatchInput


def test_dispatch_example_matches_schema():
    assert errors(DISPATCH, DISPATCH_EXAMPLE) == []


def test_dispatch_example_round_trips_through_model():
    model = DispatchInput.from_dict(DISPATCH_EXAMPLE)
    assert model.to_dict() == DISPATCH_EXAMPLE
    assert errors(DISPATCH, model.to_dict()) == []
    assert model.night_date == "2026-12-19"
    assert model.total_free_beds == 0


def test_example_imd_block_is_what_classify_returns():
    """Override 3: tmin 3.4 / normal 7.9 is ACTUAL_LE_4+DEPARTURE, straight from imd_rule."""
    snap = ImdSnapshot.from_result(classify(3.4, 7.9))
    assert snap.to_dict() == DISPATCH_EXAMPLE["imd"]
    assert snap.basis == "ACTUAL_LE_4+DEPARTURE"


@pytest.mark.parametrize("tmin,normal", [(2.0, 3.0), (8.0, 14.4), (1.5, 9.0), (3.0, None), (9.0, 13.0)])
def test_every_dispatchable_classify_output_fits_the_schema(tmin, normal):
    payload = copy.deepcopy(DISPATCH_EXAMPLE)
    payload["imd"] = ImdSnapshot.from_result(classify(tmin, normal)).to_dict()
    assert errors(DISPATCH, payload) == []


def test_dispatch_built_from_live_objects_matches_schema():
    """The path IngestWeatherFn will take: tripwire decision -> models -> StartExecution input."""
    now = datetime(2026, 12, 20, 0, 40, tzinfo=IST)
    shelters = [
        Shelter(
            f"SH#DL-CENTRAL-0{i}",
            "DL-CENTRAL",
            f"Demo Shelter Central-0{i}",
            40,
            0,
            iso_ist(now - timedelta(hours=1)),
        )
        for i in (1, 2, 3)
    ]
    imd = classify(3.4, 7.9)
    decision = zone_should_trip(imd, "DL-CENTRAL", [s.to_tripwire() for s in shelters], now)
    assert decision.trip

    vols = [Volunteer(f"V{i}", f"Demo Volunteer {i}", 1000000000 + i) for i in (1, 2, 3)]
    di = DispatchInput(
        incident_id=decision.incident_id,  # type: ignore[arg-type]
        zone_id="DL-CENTRAL",
        zone_name_hi="मध्य दिल्ली",
        imd=ImdSnapshot.from_result(imd),
        shelters=tuple(s.snapshot() for s in shelters),
        cfg=DispatchConfig.for_mode(vols, COORDINATOR, demo_mode=True),
    )
    payload = di.to_dict()
    assert errors(DISPATCH, payload) == []
    assert payload["incident_id"] == make_incident_id("DL-CENTRAL", now) == "DL-CENTRAL#2026-12-19"
    assert payload["cfg"]["ackTimeoutSeconds"] == ACK_TIMEOUT_DEMO_S == 15
    assert payload["cfg"]["deliverTimeoutSeconds"] == DELIVER_TIMEOUT_DEMO_S == 45


def _mutate(path: list, value=None, delete=False) -> dict:
    payload = copy.deepcopy(DISPATCH_EXAMPLE)
    target = payload
    for key in path[:-1]:
        target = target[key]
    if delete:
        del target[path[-1]]
    else:
        target[path[-1]] = value
    return payload


BAD_DISPATCH = {
    "missing zone_name_hi": _mutate(["zone_name_hi"], delete=True),
    "UNKNOWN level": _mutate(["imd", "level"], "UNKNOWN"),
    "made-up basis": _mutate(["imd", "basis"], "GUESS"),
    "negative beds": _mutate(["shelters", 0, "free_beds"], -1),
    "LIVE shelter": _mutate(["shelters", 0, "data_label"], "LIVE"),
    "naive timestamp": _mutate(["shelters", 0, "reported_at"], "2026-12-19T22:10:00"),
    "no shelters": _mutate(["shelters"], []),
    "two volunteers": _mutate(["cfg", "volunteers"], DISPATCH_EXAMPLE["cfg"]["volunteers"][:2]),
    "volunteer without chat_id": _mutate(["cfg", "volunteers", 1, "chat_id"], delete=True),
    "task token smuggled into cfg": _mutate(["cfg", "taskToken"], "AQB..."),
    "zero timeout": _mutate(["cfg", "ackTimeoutSeconds"], 0),
    "lower-case incident id": _mutate(["incident_id"], "dl-central#2026-12-19"),
    "no coordinator": _mutate(["cfg", "coordinator"], delete=True),
    "coordinator without chat_id": _mutate(["cfg", "coordinator", "chat_id"], delete=True),
    "forced level outside demo mode": _mutate(["imd", "basis"], DEMO_FORCED),
}


@pytest.mark.parametrize("case", list(BAD_DISPATCH))
def test_schema_rejects_bad_dispatch(case):
    assert errors(DISPATCH, BAD_DISPATCH[case]), case


# The model ignores unknown keys (only the closed schema rejects them); every other bad case fails both.
MODEL_CATCHES = [c for c in BAD_DISPATCH if c != "task token smuggled into cfg"]


@pytest.mark.parametrize("case", MODEL_CATCHES)
def test_model_rejects_bad_dispatch(case):
    with pytest.raises(ContractError):
        DispatchInput.from_dict(BAD_DISPATCH[case])


def test_model_rejects_incident_id_for_another_zone():
    with pytest.raises(ContractError):
        DispatchInput.from_dict(_mutate(["incident_id"], "DL-SOUTH#2026-12-19"))


# --------------------------------------------------------------------------- status response


def test_status_example_matches_schema():
    assert errors(STATUS, STATUS_EXAMPLE) == []


def test_status_example_is_consistent_with_the_rules():
    stale_cutoff = timedelta(hours=STATUS_EXAMPLE["stale_after_hours"])
    generated = parse_ts(STATUS_EXAMPLE["generated_at"])
    for zone in STATUS_EXAMPLE["zones"]:
        for s in zone["shelters"]:
            assert s["stale"] == (generated - parse_ts(s["reported_at"]) > stale_cutoff), s["shelter_id"]
        assert zone["any_stale"] == any(s["stale"] for s in zone["shelters"])
        if zone["any_stale"]:
            assert zone["total_free_beds"] is None  # stale is never "full"
        else:
            assert zone["total_free_beds"] == sum(s["free_beds"] for s in zone["shelters"])


@pytest.mark.parametrize("secret_field", ["ack_token", "deliver_token", "current_volunteer", "execution_arn"])
def test_status_schema_blocks_secrets_on_incidents(secret_field):
    payload = copy.deepcopy(STATUS_EXAMPLE)
    payload["incidents"][0][secret_field] = "x"
    assert errors(STATUS, payload)


def test_status_schema_blocks_staff_chat_id_and_transcript():
    for key in ("staff_chat_id", "last_transcript"):
        payload = copy.deepcopy(STATUS_EXAMPLE)
        payload["zones"][0]["shelters"][0][key] = "x"
        assert errors(STATUS, payload), key


def test_status_allows_no_weather_yet():
    payload = copy.deepcopy(STATUS_EXAMPLE)
    payload["weather"] = None
    assert errors(STATUS, payload) == []


def test_status_labels_are_fixed():
    for path, bad in ((("weather", "tmin_label"), "SIMULATED"), (("weather", "normal_label"), "LIVE")):
        payload = copy.deepcopy(STATUS_EXAMPLE)
        payload[path[0]][path[1]] = bad
        assert errors(STATUS, payload)


# --------------------------------------------------------------------------- table models


def test_incident_round_trips_a_dynamodb_item():
    item = {
        "incident_id": "DL-CENTRAL#2026-12-19",
        "zone_id": "DL-CENTRAL",
        "night_date": "2026-12-19",
        "status": "AWAITING_ACK",
        "imd_level": "COLD_WAVE",
        "tmin_c": Decimal("3.4"),
        "normal_c": Decimal("7.9"),
        "departure_c": Decimal("-4.5"),
        "created_at": "2026-12-20T00:40:02+05:30",
        "updated_at": "2026-12-20T00:40:05+05:30",
        "expires_at": Decimal("1769107202"),
        "demo_mode": True,
        "attempt": Decimal("1"),
        "current_volunteer": Decimal("1000000002"),
        "ack_token": "AQB-token",
    }
    inc = Incident.from_dict(item)
    assert inc.status is IncidentStatus.AWAITING_ACK
    assert inc.tmin_c == 3.4 and inc.attempt == 1 and inc.current_volunteer == 1000000002
    assert not inc.is_final
    back = inc.to_item()
    assert back["tmin_c"] == Decimal("3.4") and isinstance(back["tmin_c"], Decimal)
    assert "brief_text" not in back  # None values are dropped, not written as NULL
    assert Incident.from_dict(back) == inc


def test_incident_id_must_match_zone_and_night():
    base = {
        "incident_id": "DL-CENTRAL#2026-12-19",
        "zone_id": "DL-CENTRAL",
        "night_date": "2026-12-20",
        "status": "OPEN",
        "imd_level": "SEVERE",
        "tmin_c": 2.0,
        "created_at": "2026-12-20T00:40:02+05:30",
        "updated_at": "2026-12-20T00:40:02+05:30",
        "expires_at": 1,
    }
    with pytest.raises(ContractError):
        Incident.from_dict(base)


def test_weather_reading_unknown_when_tmin_missing():
    station, at = "DELHI_28.58_77.21", "2026-12-20T00:30:02+05:30"
    with pytest.raises(ContractError):
        WeatherReading(station, at, "2026-12-20", None, 7.9, None, ImdLevel.SEVERE, 1)
    ok = WeatherReading(station, at, "2026-12-20", None, 7.9, None, ImdLevel.UNKNOWN, 1)
    assert WeatherReading.from_dict(ok.to_item()) == ok


def test_shelter_round_trip_and_tripwire_view():
    item = {
        "shelter_id": "SH#DL-CENTRAL-03",
        "zone_id": "DL-CENTRAL",
        "name": "Demo Shelter Central-03",
        "capacity": Decimal("40"),
        "free_beds": Decimal("0"),
        "reported_at": "2026-12-19T22:10:00+05:30",
        "report_source": "VOICE",
        "data_label": "SIMULATED",
        "staff_chat_id": Decimal("1000000009"),
    }
    sh = Shelter.from_dict(item)
    assert sh.to_tripwire().reported_at == datetime(2026, 12, 19, 22, 10, tzinfo=IST)
    assert Shelter.from_dict(sh.to_item()) == sh


def test_stale_shelter_cannot_be_snapshotted():
    with pytest.raises(ContractError):
        Shelter("SH#X-1", "X", "x", 10, None, None).snapshot()


def test_free_beds_cannot_exceed_capacity():
    with pytest.raises(ContractError):
        Shelter("SH#X-1", "X", "x", 10, 11, "2026-12-19T22:10:00+05:30")


def test_timestamps_must_be_aware():
    with pytest.raises(ContractError):
        parse_ts("2026-12-19T22:10:00")
    with pytest.raises(ContractError):
        iso_ist(datetime(2026, 12, 19, 22, 10))  # noqa: DTZ001 (naive on purpose)
    assert iso_ist(datetime(2026, 12, 19, 16, 40, 12, 999, tzinfo=IST).astimezone(IST)) == (
        "2026-12-19T16:40:12+05:30"
    )


# --------------------------------------------------------------------------- review fixes 1-4


def _demo_payload(level: str = "SEVERE") -> dict:
    payload = copy.deepcopy(DISPATCH_EXAMPLE)
    payload["cfg"]["demo_mode"] = True
    payload["imd"]["level"] = level
    payload["imd"]["basis"] = DEMO_FORCED
    return payload


def test_fix1_forced_level_is_valid_in_demo_mode():
    payload = _demo_payload()
    assert errors(DISPATCH, payload) == []
    model = DispatchInput.from_dict(payload)
    assert model.imd.forced and model.to_dict() == payload


def test_fix1_forced_keeps_the_real_temperature():
    real = classify(8.9, 13.2)  # a NORMAL night
    assert real.level is ImdLevel.NORMAL
    snap = ImdSnapshot.forced_from(real, ImdLevel.SEVERE)
    assert (snap.level, snap.basis) == (ImdLevel.SEVERE, DEMO_FORCED)
    assert (snap.tmin_c, snap.normal_c, snap.departure_c) == (real.tmin_c, real.normal_c, real.departure_c)


def test_fix1_forced_normal_is_rejected():
    assert errors(DISPATCH, _demo_payload("NORMAL"))
    with pytest.raises(ContractError):
        DispatchInput.from_dict(_demo_payload("NORMAL"))


def test_fix2_coordinator_round_trips():
    model = DispatchInput.from_dict(DISPATCH_EXAMPLE)
    assert model.cfg.coordinator == COORDINATOR
    assert model.to_dict()["cfg"]["coordinator"] == DISPATCH_EXAMPLE["cfg"]["coordinator"]


@pytest.mark.parametrize(
    "night,target",
    [("2026-12-19", "2026-12-20"), ("2026-12-31", "2027-01-01"), ("2028-02-28", "2028-02-29")],
)
def test_fix3_target_date_is_the_morning_after(night, target):
    assert target_date_for_night(night) == target


def test_fix3_target_date_from_a_moment_after_midnight():
    moment = datetime(2026, 12, 20, 0, 40, tzinfo=IST)  # still the night of the 19th
    assert target_date_for_night(night_date(moment)) == "2026-12-20"


def test_fix3_status_example_targets_the_morning_after_its_incident_night():
    night = STATUS_EXAMPLE["incidents"][0]["night_date"]
    assert STATUS_EXAMPLE["weather"]["target_date"] == target_date_for_night(night)


def test_fix3_weather_reading_requires_iso_target_date():
    with pytest.raises(ContractError):
        WeatherReading("S", "2026-12-20T00:30:02+05:30", "20-12-2026", 3.4, 7.9, -4.5, ImdLevel.COLD_WAVE, 1)


def test_fix4_model_time_is_gone():
    payload = copy.deepcopy(STATUS_EXAMPLE)
    payload["weather"]["model_time"] = "2026-12-19T18:00:00Z"
    assert errors(STATUS, payload)
    assert "model_time" not in WeatherReading.__dataclass_fields__


@pytest.mark.parametrize(
    "minutes_old,level,stale",
    [
        (0, ImdLevel.COLD_WAVE, False),
        (90, ImdLevel.COLD_WAVE, False),
        (91, ImdLevel.COLD_WAVE, True),
        (5, ImdLevel.UNKNOWN, True),
    ],
)
def test_fix4_weather_staleness_uses_fetched_at(minutes_old, level, stale):
    now = datetime(2026, 12, 20, 0, 40, tzinfo=IST)
    tmin = None if level is ImdLevel.UNKNOWN else 3.4
    fetched = iso_ist(now - timedelta(minutes=minutes_old))
    reading = WeatherReading("S", fetched, "2026-12-20", tmin, 7.9, None, level, 1)
    assert reading.is_stale(now) is stale
