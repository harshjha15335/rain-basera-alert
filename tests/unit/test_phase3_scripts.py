"""set_webhook.py and demo_trip.py against moto SSM, with Telegram, Lambda and the stack stubbed."""

from __future__ import annotations

import importlib
import io
import json
import sys

import pytest

from rb_shared import telegram

from .conftest import BOT_TOKEN, ROOT, WEBHOOK_SECRET

sys.path.insert(0, str(ROOT / "scripts"))
set_webhook = importlib.import_module("set_webhook")
demo_trip = importlib.import_module("demo_trip")
_common = importlib.import_module("_common")

OUTPUTS = {
    "ApiUrl": "https://abc123.execute-api.ap-south-1.amazonaws.com/",
    "WebUrl": "https://d111.cloudfront.net",
    "StateMachineArn": "arn:aws:states:ap-south-1:123456789012:stateMachine:rain-basera-dispatch",
    "IngestWeatherFnName": "rb-ingest",
    "DispatchBriefFnName": "rb-brief",
    "NotifyVolunteerFnName": "rb-notify",
    "TranscribeDoneFnName": "rb-transcribe-done",
}
AWS = ["--region", "ap-south-1"]


@pytest.fixture
def outputs(stack, monkeypatch):
    monkeypatch.setattr(_common, "stack_outputs", lambda sess, name: OUTPUTS)
    return OUTPUTS


def test_set_webhook_sends_secret_token_and_allowed_updates(stack, outputs, capsys):
    stack.tg.calls.clear()
    assert set_webhook.main(AWS) == 0
    (method, params), *_ = stack.tg.calls
    assert method == "setWebhook"
    assert params["url"] == "https://abc123.execute-api.ap-south-1.amazonaws.com/tg/webhook"
    assert params["secret_token"] == WEBHOOK_SECRET
    assert params["allowed_updates"] == ["message", "callback_query"]
    out = capsys.readouterr()
    assert BOT_TOKEN not in out.out + out.err and WEBHOOK_SECRET not in out.out + out.err


def test_set_webhook_reports_telegram_errors_without_the_token(stack, outputs, capsys):
    stack.tg.fail["setWebhook"] = telegram.TelegramError("setWebhook", 401, "Unauthorized")
    assert set_webhook.main(AWS) == 1
    out = capsys.readouterr()
    assert "Unauthorized" in out.err and BOT_TOKEN not in out.out + out.err


def test_set_webhook_needs_bootstrap_first(stack, outputs):
    stack.session.client("ssm").delete_parameter(Name="/rainbasera/telegram/bot_token")
    with pytest.raises(SystemExit, match="bootstrap_secrets"):
        set_webhook.main(AWS)


class FakeLambda:
    def __init__(self, result: dict):
        self.result, self.calls = result, []

    def invoke(self, FunctionName, Payload):
        self.calls.append((FunctionName, json.loads(Payload)))
        body = self.result if FunctionName == "rb-ingest" else {"status": "WARM"}
        return {"StatusCode": 200, "Payload": io.BytesIO(json.dumps(body).encode())}


@pytest.fixture
def lam(stack, outputs, monkeypatch):
    fake = FakeLambda(
        {
            "weather": {
                "tmin_tonight_c": 10.0,
                "target_date": "2026-12-20",
                "normal_c": 9.2,
                "imd_level": "NORMAL",
            },
            "forced": "SEVERE",
            "zones": [
                {
                    "zone_id": "DL-CENTRAL",
                    "decision": "ZONE_FULL",
                    "action": "DISPATCHED",
                    "incident_id": "x",
                },
                {"zone_id": "DL-SOUTH", "decision": "BEDS_AVAILABLE"},
            ],
        }
    )
    real_session = _common.session

    def session(args):
        sess = real_session(args)
        client = sess.client

        sess.client = lambda name, **kw: fake if name == "lambda" else client(name, **kw)
        return sess

    monkeypatch.setattr(_common, "session", session)
    return fake


def _demo_mode(stack) -> str:
    return stack.session.client("ssm").get_parameter(Name="/rainbasera/demo_mode")["Parameter"]["Value"]


def test_demo_trip_turns_on_demo_mode_and_forces_severe(stack, lam, capsys):
    assert demo_trip.main(AWS) == 0
    assert _demo_mode(stack) == "true"
    assert lam.calls == [("rb-ingest", {"force_level": "SEVERE"})]
    assert "DISPATCHED" in capsys.readouterr().out


def test_demo_trip_off(stack, lam):
    stack.put_param("demo_mode", "true")
    assert demo_trip.main([*AWS, "--off"]) == 0
    assert _demo_mode(stack) == "false" and lam.calls == []


def test_demo_trip_dry_run_only_warms(stack, lam, monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(
        demo_trip, "_http_status", lambda url, method="GET": seen.append((method, url)) or 401
    )
    assert demo_trip.main([*AWS, "--dry-run"]) == 0
    assert _demo_mode(stack) == "false"
    assert lam.calls[0] == ("rb-ingest", {"dry_run": True})
    assert all(payload == {"warmup": True} for _, payload in lam.calls[1:]) and len(lam.calls) == 4
    assert ("POST", "https://abc123.execute-api.ap-south-1.amazonaws.com/tg/webhook") in seen
    assert ("GET", "https://d111.cloudfront.net/api/status") in seen
