"""Shared moto stack for the handler tests (Phase 3).

``stack`` builds, inside ``mock_aws``: the four DynamoDB tables with the key schemas, GSIs read
from template.yaml (so a template change cannot drift from the tests), the media bucket, and the
SSM parameters. Telegram is replaced by ``FakeTelegram``; nothing leaves the process.

Every value here is a test fixture, not real data: chat ids are the 10000000xx placeholders from
volunteers.example.json and the bot token / webhook secret only have the right shape.
"""

from __future__ import annotations

import importlib
import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import boto3
import pytest
import yaml
from aws_lambda_powertools.utilities import parameters
from moto import mock_aws

from rb_shared import aws, telegram
from rb_shared.models import ReportSource, Shelter, iso_ist

ROOT = Path(__file__).resolve().parents[2]
BOT_TOKEN = "123456789:" + "B" * 35  # shape only
WEBHOOK_SECRET = "test-secret-" + "x" * 40
STATE_MACHINE_ARN = "arn:aws:states:ap-south-1:123456789012:stateMachine:rain-basera-dispatch"
MEDIA_BUCKET = "rb-media-test"
TABLES = {
    "ShelterStatusTable": ("SHELTERS_TABLE", "rb-shelters"),
    "IncidentsTable": ("INCIDENTS_TABLE", "rb-incidents"),
    "WeatherReadingsTable": ("WEATHER_TABLE", "rb-weather"),
    "IdempotencyTable": ("IDEMPOTENCY_TABLE", "rb-idempotency"),
}


class _CfnLoader(yaml.SafeLoader):
    pass


_CfnLoader.add_multi_constructor("!", lambda loader, suffix, node: None)


def _table_specs() -> dict[str, dict[str, Any]]:
    template = yaml.load((ROOT / "template.yaml").read_text(encoding="utf-8"), Loader=_CfnLoader)
    return {name: template["Resources"][name]["Properties"] for name in TABLES}


@dataclass
class FakeTelegram:
    """Records every Bot API call; ``fail`` maps method -> TelegramError to raise."""

    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    fail: dict[str, telegram.TelegramError] = field(default_factory=dict)

    def call(self, token, method, params=None, files=None, timeout=None):
        assert token == BOT_TOKEN
        self.calls.append((method, dict(params or {}), *([files] if files else [])))
        if method in self.fail:
            raise self.fail[method]
        if method == "getFile":
            return {"file_id": params["file_id"], "file_path": "voice/file_7.oga"}
        if method == "answerCallbackQuery":
            return True
        return {"message_id": len(self.calls)}

    def sent(self, method: str = "sendMessage") -> list[dict[str, Any]]:
        return [c[1] for c in self.calls if c[0] == method]

    def texts(self) -> list[str]:
        return [p["text"] for p in self.sent()]


class ApiSpy:
    """Records the parameters of every call made through one boto3 client (works with Stubber)."""

    def __init__(self, client):
        self.calls: list[tuple[str, dict[str, Any]]] = []
        client.meta.events.register("provide-client-params.*.*", self._record)

    def _record(self, params, model, **_):
        self.calls.append((model.name, dict(params)))

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]


@dataclass
class Stack:
    session: boto3.Session
    tg: FakeTelegram
    monkeypatch: pytest.MonkeyPatch

    def table(self, logical: str):
        return self.session.resource("dynamodb").Table(TABLES[logical][1])

    @property
    def shelters(self):
        return self.table("ShelterStatusTable")

    @property
    def incidents(self):
        return self.table("IncidentsTable")

    def put_param(self, suffix: str, value: str, secure: bool = False) -> None:
        self.session.client("ssm").put_parameter(
            Name=f"/rainbasera/{suffix}",
            Value=value,
            Type="SecureString" if secure else "String",
            Overwrite=True,
        )
        parameters.clear_caches()

    def add_shelter(
        self,
        sid: str,
        zone: str = "DL-CENTRAL",
        capacity: int = 40,
        free: int | None = 0,
        reported: datetime | None = None,
        staff: int | None = None,
    ) -> Shelter:
        shelter = Shelter(
            shelter_id=sid,
            zone_id=zone,
            name=f"Demo Shelter {sid[-5:]}",
            capacity=capacity,
            free_beds=free,
            reported_at=iso_ist(reported) if reported else None,
            report_source=ReportSource.SEED,
            staff_chat_id=staff,
        )
        self.shelters.put_item(Item=shelter.to_item())
        return shelter


@pytest.fixture
def stack(monkeypatch):
    with mock_aws():
        sess = boto3.Session(region_name="ap-south-1")
        ddb = sess.client("dynamodb")
        for logical, props in _table_specs().items():
            env_name, table_name = TABLES[logical]
            kwargs: dict[str, Any] = {
                "TableName": table_name,
                "BillingMode": props["BillingMode"],
                "AttributeDefinitions": props["AttributeDefinitions"],
                "KeySchema": props["KeySchema"],
            }
            if props.get("GlobalSecondaryIndexes"):
                kwargs["GlobalSecondaryIndexes"] = props["GlobalSecondaryIndexes"]
            ddb.create_table(**kwargs)
            monkeypatch.setenv(env_name, table_name)
        sess.client("s3").create_bucket(
            Bucket=MEDIA_BUCKET, CreateBucketConfiguration={"LocationConstraint": "ap-south-1"}
        )
        monkeypatch.setenv("MEDIA_BUCKET", MEDIA_BUCKET)
        monkeypatch.setenv("STATE_MACHINE_ARN", STATE_MACHINE_ARN)
        monkeypatch.setenv("PARAM_PREFIX", "/rainbasera")

        tg = FakeTelegram()
        monkeypatch.setattr(telegram, "_call", tg.call)
        monkeypatch.setattr(telegram, "download_file", lambda token, path, **kw: b"OggS-test-audio")
        aws.reset()
        st = Stack(sess, tg, monkeypatch)
        st.put_param("telegram/bot_token", BOT_TOKEN, secure=True)
        st.put_param("telegram/webhook_secret", WEBHOOK_SECRET, secure=True)
        st.put_param("volunteers", (ROOT / "volunteers.example.json").read_text(encoding="utf-8"))
        st.put_param("demo_mode", "false")
        st.put_param("kill_switch", "off")
        st.put_param(
            "zones",
            json.dumps(
                [
                    {"zone_id": "DL-CENTRAL", "name_hi": "मध्य दिल्ली", "name_en": "Central Delhi"},
                    {"zone_id": "DL-SOUTH", "name_hi": "दक्षिण दिल्ली", "name_en": "South Delhi"},
                ],
                ensure_ascii=False,
            ),
        )
        yield st
        aws.reset()
        parameters.clear_caches()


@dataclass
class FakeContext:
    function_name: str = "test-fn"
    memory_limit_in_mb: int = 256
    invoked_function_arn: str = "arn:aws:lambda:ap-south-1:123456789012:function:test-fn"
    aws_request_id: str = "req-1"

    def get_remaining_time_in_millis(self) -> int:
        return 10_000


@pytest.fixture
def ctx():
    return FakeContext()


def load_handler(module: str):
    """Import a handler module inside the moto context (some create clients at import time)."""
    return importlib.import_module(module)
