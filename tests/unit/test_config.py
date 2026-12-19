"""rb_shared.config against a moto SSM (no real AWS)."""

from __future__ import annotations

import json

import boto3
import pytest
from aws_lambda_powertools.utilities import parameters
from moto import mock_aws

from rb_shared import config

VOLS = {
    "volunteers": [
        {"id": f"V{i}", "name": f"Demo Volunteer {i}", "chat_id": 1000000000 + i} for i in (1, 2, 3)
    ],
    "coordinator": {"id": "C1", "name": "Demo Coordinator", "chat_id": 1000000009},
}
ZONES = [{"zone_id": "DL-CENTRAL", "name_hi": "मध्य दिल्ली", "name_en": "Central Delhi"}]


@pytest.fixture
def ssm():
    with mock_aws():
        parameters.clear_caches()
        client = boto3.client("ssm", region_name="ap-south-1")
        put = client.put_parameter
        put(Name="/rainbasera/telegram/bot_token", Value="tok", Type="SecureString")
        put(Name="/rainbasera/telegram/webhook_secret", Value="sec", Type="SecureString")
        put(Name="/rainbasera/demo_mode", Value="false", Type="String")
        put(Name="/rainbasera/kill_switch", Value="off", Type="String")
        put(Name="/rainbasera/zones", Value=json.dumps(ZONES, ensure_ascii=False), Type="String")
        put(Name="/rainbasera/volunteers", Value=json.dumps(VOLS), Type="String")
        yield client
        parameters.clear_caches()


def _set(client, name, value):
    client.put_parameter(Name=name, Value=value, Type="String", Overwrite=True)
    parameters.clear_caches()


def test_secrets_are_decrypted(ssm):
    assert config.bot_token() == "tok"
    assert config.webhook_secret() == "sec"


@pytest.mark.parametrize("value,expected", [("true", True), ("TRUE", True), ("false", False), ("yes", False)])
def test_demo_mode_only_for_explicit_true(ssm, value, expected):
    _set(ssm, "/rainbasera/demo_mode", value)
    assert config.demo_mode() is expected


@pytest.mark.parametrize("value,expected", [("on", True), ("true", True), ("off", False), ("0", False)])
def test_kill_switch(ssm, value, expected):
    _set(ssm, "/rainbasera/kill_switch", value)
    assert config.kill_switch_on() is expected


def test_zones_parse(ssm):
    assert config.zones() == (config.Zone("DL-CENTRAL", "मध्य दिल्ली", "Central Delhi"),)


@pytest.mark.parametrize(
    "bad",
    [
        "[]",
        "{}",
        "not json",
        '[{"zone_id": "A"}]',
        '[{"zone_id":"A","name_hi":"x"},{"zone_id":"A","name_hi":"y"}]',
    ],
)
def test_bad_zones_fail_closed(ssm, bad):
    _set(ssm, "/rainbasera/zones", bad)
    with pytest.raises(config.ConfigError):
        config.zones()


def test_volunteers_and_coordinator(ssm):
    vols, coordinator = config.volunteers()
    assert [v.id for v in vols] == ["V1", "V2", "V3"]
    assert coordinator.chat_id == 1000000009


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d["volunteers"].pop(),  # only 2
        lambda d: d.pop("coordinator"),
        lambda d: d["volunteers"][0].pop("chat_id"),
        lambda d: d["volunteers"][1].update(id="V1"),  # duplicate id
    ],
)
def test_bad_volunteers_fail_closed(ssm, mutate):
    data = json.loads(json.dumps(VOLS))
    mutate(data)
    _set(ssm, "/rainbasera/volunteers", json.dumps(data))
    with pytest.raises(config.ConfigError):
        config.volunteers()


def test_missing_parameter_is_a_config_error(ssm):
    ssm.delete_parameter(Name="/rainbasera/volunteers")
    parameters.clear_caches()
    with pytest.raises(config.ConfigError, match="/rainbasera/volunteers"):
        config.volunteers()


def test_env_is_required(monkeypatch):
    monkeypatch.delenv("INCIDENTS_TABLE", raising=False)
    with pytest.raises(config.ConfigError):
        config.env("INCIDENTS_TABLE")
    monkeypatch.setenv("INCIDENTS_TABLE", "t")
    assert config.env("INCIDENTS_TABLE") == "t"
