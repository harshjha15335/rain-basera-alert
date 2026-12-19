"""NotifyVolunteerFn: token stored before the message, never put in Telegram; 403 -> Undeliverable."""

from __future__ import annotations

import json

import pytest
from botocore.stub import Stubber

from rb_shared import aws, telegram
from rb_shared import templates_hi as T

from .conftest import ApiSpy, load_handler

INCIDENT = "DL-CENTRAL#2026-12-19"
TOKEN = "task-token-" + "k" * 60
VOL = {"id": "V2", "name": "Demo Volunteer 2", "chat_id": 1000000002}
BRIEF = {
    "brief_text": "मध्य दिल्ली: आज रात 3.4°C, 0 खाली बेड।",
    "brief_source": "TEMPLATE_HI",
    "audio_key": None,
}


@pytest.fixture
def nv(stack):
    stack.incidents.put_item(Item={"incident_id": INCIDENT, "status": "DISPATCHING", "attempt": 0})
    return load_handler("notify_volunteer.app")


@pytest.fixture
def sfn():
    client = aws.sfn()
    spy = ApiSpy(client)
    with Stubber(client) as stub:
        yield stub, spy


def _event(stage: str = "ACK", **kw) -> dict:
    return {
        "stage": stage,
        "taskToken": TOKEN,
        "incident_id": INCIDENT,
        "zone_name_hi": "मध्य दिल्ली",
        "attempt": 1,
        "vol": VOL,
        "brief": BRIEF,
        "demo_mode": False,
        **kw,
    }


def _item(stack) -> dict:
    return stack.incidents.get_item(Key={"incident_id": INCIDENT})["Item"]


def test_ack_stores_token_then_sends_buttons_without_it(stack, nv, ctx, sfn):
    assert nv.handler(_event(), ctx) == {"status": "SENT"}
    item = _item(stack)
    assert item["ack_token"] == TOKEN
    assert (item["status"], item["attempt"], item["current_volunteer"]) == ("AWAITING_ACK", 1, VOL["chat_id"])

    (msg,) = stack.tg.sent()
    assert msg["chat_id"] == VOL["chat_id"] and msg["text"] == BRIEF["brief_text"]
    buttons = msg["reply_markup"]["inline_keyboard"][0]
    assert [b["callback_data"] for b in buttons] == [f"a|{INCIDENT}|1", f"n|{INCIDENT}|1"]
    assert TOKEN not in json.dumps(stack.tg.calls, ensure_ascii=False)
    assert sfn[1].calls == []


def test_demo_mode_tags_the_message(stack, nv, ctx):
    nv.handler(_event(demo_mode=True), ctx)
    assert stack.tg.texts()[0].startswith(T.DEMO_TAG)


def test_audio_is_attached_when_present(stack, nv, ctx):
    stack.session.client("s3").put_object(Bucket="rb-media-test", Key="audio/x.mp3", Body=b"ID3-test")
    nv.handler(_event(brief={**BRIEF, "audio_key": "audio/x.mp3"}), ctx)
    (audio,) = [c for c in stack.tg.calls if c[0] == "sendAudio"]
    assert audio[2]["audio"][1] == b"ID3-test"


def test_missing_audio_does_not_block_the_text(stack, nv, ctx):
    assert nv.handler(_event(brief={**BRIEF, "audio_key": "audio/missing.mp3"}), ctx) == {"status": "SENT"}
    assert len(stack.tg.sent()) == 1


def test_telegram_403_becomes_undeliverable_task_failure(stack, nv, ctx, sfn):
    stub, _ = sfn
    stack.tg.fail["sendMessage"] = telegram.TelegramError("sendMessage", 403, "bot was blocked by the user")
    stub.add_response(
        "send_task_failure", {}, {"taskToken": TOKEN, "error": "Undeliverable", "cause": "Telegram 403"}
    )
    assert nv.handler(_event(), ctx) == {"status": "UNDELIVERABLE"}
    stub.assert_no_pending_responses()


def test_other_telegram_errors_raise_for_the_asl_to_catch(stack, nv, ctx, sfn):
    stack.tg.fail["sendMessage"] = telegram.TelegramError("sendMessage", 500, "Internal Server Error")
    with pytest.raises(telegram.TelegramError):
        nv.handler(_event(), ctx)
    assert sfn[1].calls == []


def test_deliver_stage_stores_deliver_token(stack, nv, ctx):
    assert nv.handler(_event("DELIVER"), ctx) == {"status": "SENT"}
    item = _item(stack)
    assert item["deliver_token"] == TOKEN and item["status"] == "AWAITING_DELIVERY"
    (msg,) = stack.tg.sent()
    assert msg["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == f"d|{INCIDENT}"


def test_coordinator_alert_needs_no_token(stack, nv, ctx, sfn):
    event = _event("COORDINATOR", vol={"id": "C1", "name": "Demo Coordinator", "chat_id": 1000000009})
    del event["taskToken"]
    assert nv.handler(event, ctx) == {"status": "SENT"}
    (msg,) = stack.tg.sent()
    assert msg["chat_id"] == 1000000009 and INCIDENT in msg["text"]
    assert "ack_token" not in _item(stack) and sfn[1].calls == []


def test_unreachable_coordinator_does_not_fail_the_execution(stack, nv, ctx):
    stack.tg.fail["sendMessage"] = telegram.TelegramError("sendMessage", 403, "Forbidden")
    event = _event("COORDINATOR", vol={"id": "C1", "name": "Demo Coordinator", "chat_id": 1000000009})
    assert nv.handler(event, ctx) == {"status": "UNDELIVERABLE"}


def test_warmup_does_nothing(stack, nv, ctx):
    assert nv.handler({"warmup": True}, ctx) == {"status": "WARM"}
    assert stack.tg.calls == []


def test_demo_brief_is_not_labelled_twice(stack, nv, ctx):
    """Seen in the local run: "[DEMO MODE] डेमो अभ्यास: ..." carried two demo labels."""
    demo_brief = {**BRIEF, "brief_text": "डेमो अभ्यास: " + BRIEF["brief_text"]}
    nv.handler(_event(demo_mode=True, brief=demo_brief), ctx)
    assert stack.tg.texts() == [demo_brief["brief_text"]]


def test_static_sfn_brief_still_gets_the_demo_tag(stack, nv, ctx):
    static = {**BRIEF, "brief_source": "STATIC_SFN"}  # UseStaticBrief has no demo wording
    nv.handler(_event(demo_mode=True, brief=static), ctx)
    assert stack.tg.texts() == [T.DEMO_TAG + BRIEF["brief_text"]]
