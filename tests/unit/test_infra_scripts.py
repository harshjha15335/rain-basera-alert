"""A1 operator scripts against moto (no real AWS): bootstrap_secrets, seed_shelters, kill_switch."""

from __future__ import annotations

import importlib
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

from rb_shared.imd_rule import classify
from rb_shared.models import Shelter, parse_ts
from rb_shared.tripwire import IST, zone_should_trip

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
bootstrap = importlib.import_module("bootstrap_secrets")
seed_mod = importlib.import_module("seed_shelters")
kill = importlib.import_module("kill_switch")

TOKEN = "123456789:" + "A" * 35  # shape only; not a real token
AWS = ["--region", "ap-south-1"]


@pytest.fixture
def aws():
    with mock_aws():
        yield boto3.Session(region_name="ap-south-1")


def _param(sess, name, decrypt=True):
    return sess.client("ssm").get_parameter(Name=name, WithDecryption=decrypt)["Parameter"]


# --------------------------------------------------------------------------- bootstrap_secrets


def test_bootstrap_stores_securestrings_and_never_prints_them(aws, monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(bootstrap.getpass, "getpass", lambda _prompt: TOKEN)
    vols = tmp_path / "volunteers.local.json"
    vols.write_text((ROOT / "volunteers.example.json").read_text(encoding="utf-8"), encoding="utf-8")

    assert bootstrap.main([*AWS, "--volunteers", str(vols)]) == 0

    token = _param(aws, bootstrap.TOKEN_PARAM)
    secret = _param(aws, bootstrap.SECRET_PARAM)
    assert (token["Type"], token["Value"]) == ("SecureString", TOKEN)
    assert secret["Type"] == "SecureString" and bootstrap.WEBHOOK_SECRET_RE.match(secret["Value"])
    assert len(secret["Value"]) >= 32
    stored = json.loads(_param(aws, bootstrap.VOLUNTEERS_PARAM)["Value"])
    assert [v["id"] for v in stored["volunteers"]] == ["V1", "V2", "V3"] and stored["coordinator"][
        "id"
    ] == "C1"

    out = capsys.readouterr()
    assert TOKEN not in out.out + out.err and secret["Value"] not in out.out + out.err


def test_bootstrap_keeps_webhook_secret_unless_rotated(aws, monkeypatch):
    monkeypatch.setattr(bootstrap.getpass, "getpass", lambda _prompt: TOKEN)
    bootstrap.main(AWS)
    first = _param(aws, bootstrap.SECRET_PARAM)["Value"]
    bootstrap.main([*AWS, "--skip-token"])
    assert _param(aws, bootstrap.SECRET_PARAM)["Value"] == first
    bootstrap.main([*AWS, "--skip-token", "--rotate-webhook-secret"])
    assert _param(aws, bootstrap.SECRET_PARAM)["Value"] != first


def test_bootstrap_rejects_a_malformed_token(aws, monkeypatch):
    monkeypatch.setattr(bootstrap.getpass, "getpass", lambda _prompt: "not-a-token")
    assert bootstrap.main(AWS) == 1
    with pytest.raises(aws.client("ssm").exceptions.ParameterNotFound):
        _param(aws, bootstrap.TOKEN_PARAM)


def test_bootstrap_rejects_a_bad_volunteer_file(aws, tmp_path):
    bad = tmp_path / "v.json"
    bad.write_text(json.dumps({"volunteers": [{"id": "V1", "name": "x", "chat_id": 1}]}), encoding="utf-8")
    with pytest.raises(SystemExit):
        bootstrap.main([*AWS, "--skip-token", "--volunteers", str(bad)])


def test_example_volunteer_file_is_valid():
    assert (
        json.loads(bootstrap.load_volunteers(ROOT / "volunteers.example.json"))["coordinator"]["id"] == "C1"
    )


# --------------------------------------------------------------------------- seed_shelters


@pytest.fixture
def tables(aws):
    ddb = aws.resource("dynamodb")
    shelters = ddb.create_table(
        TableName="shelters",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[
            {"AttributeName": "shelter_id", "AttributeType": "S"},
            {"AttributeName": "zone_id", "AttributeType": "S"},
        ],
        KeySchema=[{"AttributeName": "shelter_id", "KeyType": "HASH"}],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "ByZone",
                "KeySchema": [
                    {"AttributeName": "zone_id", "KeyType": "HASH"},
                    {"AttributeName": "shelter_id", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
    )
    incidents = ddb.create_table(
        TableName="incidents",
        BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "incident_id", "AttributeType": "S"}],
        KeySchema=[{"AttributeName": "incident_id", "KeyType": "HASH"}],
    )
    return shelters, incidents


NOW = datetime(2026, 12, 19, 22, 0, tzinfo=IST)


def _zone(table, zone):
    from boto3.dynamodb.conditions import Key

    items = table.query(IndexName="ByZone", KeyConditionExpression=Key("zone_id").eq(zone))["Items"]
    return [Shelter.from_dict(i) for i in items]


def test_seed_writes_six_simulated_shelters_one_zone_full(tables):
    shelters, incidents = tables
    seed_mod.seed(shelters, incidents, reset=False, staff={}, stale=set(), now=NOW)
    central, south = _zone(shelters, "DL-CENTRAL"), _zone(shelters, "DL-SOUTH")
    assert len(central) == len(south) == 3
    assert all(s.data_label.value == "SIMULATED" and s.report_source.value == "SEED" for s in central + south)
    assert all(parse_ts(s.reported_at) == NOW for s in central + south)
    assert sum(s.free_beds for s in central) == 0 and sum(s.free_beds for s in south) > 0


def test_seeded_zones_drive_the_tripwire(tables):
    shelters, incidents = tables
    seed_mod.seed(shelters, incidents, reset=False, staff={}, stale=set(), now=NOW)
    severe = classify(2.0, 6.0)
    later = NOW + timedelta(minutes=30)
    central = zone_should_trip(
        severe, "DL-CENTRAL", [s.to_tripwire() for s in _zone(shelters, "DL-CENTRAL")], later
    )
    south = zone_should_trip(
        severe, "DL-SOUTH", [s.to_tripwire() for s in _zone(shelters, "DL-SOUTH")], later
    )
    assert (central.trip, central.reason) == (True, "ZONE_FULL")
    assert (south.trip, south.reason) == (False, "BEDS_AVAILABLE")


def test_stale_flag_backdates_one_report(tables):
    shelters, incidents = tables
    seed_mod.seed(shelters, incidents, reset=False, staff={}, stale={"SH#DL-CENTRAL-02"}, now=NOW)
    d = zone_should_trip(
        classify(2.0, 6.0),
        "DL-CENTRAL",
        [s.to_tripwire() for s in _zone(shelters, "DL-CENTRAL")],
        NOW,
    )
    assert d.reason == "STALE_REPORTS" and d.stale_shelter_ids == ("SH#DL-CENTRAL-02",)


def test_reseed_keeps_staff_chat_ids_and_reset_clears_everything(tables):
    shelters, incidents = tables
    seed_mod.seed(shelters, incidents, reset=False, staff={"SH#DL-CENTRAL-03": 42}, stale=set(), now=NOW)
    seed_mod.seed(shelters, incidents, reset=False, staff={}, stale=set(), now=NOW)
    item = shelters.get_item(Key={"shelter_id": "SH#DL-CENTRAL-03"})["Item"]
    assert int(item["staff_chat_id"]) == 42

    incidents.put_item(Item={"incident_id": "DL-CENTRAL#2026-12-19"})
    shelters.put_item(Item={"shelter_id": "SH#OLD-99", "zone_id": "OLD"})
    seed_mod.seed(shelters, incidents, reset=True, staff={}, stale=set(), now=NOW)
    assert incidents.scan()["Count"] == 0
    ids = {i["shelter_id"] for i in shelters.scan()["Items"]}
    assert len(ids) == 6 and "SH#OLD-99" not in ids
    assert "staff_chat_id" not in shelters.get_item(Key={"shelter_id": "SH#DL-CENTRAL-03"})["Item"]


@pytest.mark.parametrize("pair", ["SH#DL-CENTRAL-03", "SH#NOPE-01=5", "SH#DL-CENTRAL-03=abc"])
def test_parse_staff_rejects_bad_pairs(pair):
    with pytest.raises(SystemExit):
        seed_mod.parse_staff([pair])


def test_seed_main_reads_table_names_from_stack_outputs(tables, monkeypatch, capsys):
    monkeypatch.setattr(
        seed_mod._common,
        "stack_outputs",
        lambda _sess, _stack: {"ShelterStatusTableName": "shelters", "IncidentsTableName": "incidents"},
    )
    assert seed_mod.main([*AWS, "--staff-chat-id", "SH#DL-CENTRAL-03=7"]) == 0
    assert "seeded 6 SIMULATED shelters" in capsys.readouterr().out


# --------------------------------------------------------------------------- kill_switch


def test_kill_switch_on_off_status(aws, capsys):
    aws.client("ssm").put_parameter(Name=kill.PARAM, Value="off", Type="String")
    assert kill.main(["on", *AWS]) == 0
    assert _param(aws, kill.PARAM)["Value"] == "on"
    assert kill.main(["off", *AWS]) == 0
    assert kill.main(["status", *AWS]) == 0
    assert capsys.readouterr().out.strip().endswith("/rainbasera/kill_switch = off")


def test_seed_full_zone_for_a_second_demo_incident(tables):
    shelters, incidents = tables
    seed_mod.seed(
        shelters, incidents, reset=False, staff={}, stale=set(), now=NOW, full=frozenset({"DL-SOUTH"})
    )
    south = _zone(shelters, "DL-SOUTH")
    assert [s.free_beds for s in south] == [0, 0, 0]
    assert all(s.data_label.value == "SIMULATED" for s in south)
    assert zone_should_trip(classify(3.4, 9.2), "DL-SOUTH", [s.to_tripwire() for s in south], NOW).trip


def test_seed_full_rejects_unknown_zone(tables, monkeypatch):
    with pytest.raises(SystemExit):
        seed_mod.main([*AWS, "--full", "DL-NOWHERE"])
