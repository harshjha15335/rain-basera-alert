"""TelegramWebhookFn: secret-token auth, replay safety and the single-winner ack claim.

Step Functions is a botocore Stubber: an unexpected SendTask* call has no queued response and
fails, and ``ApiSpy`` counts every call that was attempted. DynamoDB, SSM and S3 are moto.
"""

from __future__ import annotations

import json

import pytest
from botocore.stub import ANY, Stubber

from rb_shared import aws
from rb_shared import templates_hi as T

from .conftest import WEBHOOK_SECRET, ApiSpy, load_handler

INCIDENT = "DL-CENTRAL#2026-12-19"
VOL1, VOL2, VOL3 = 1000000001, 1000000002, 1000000003
STAFF = 2000000001
TOKEN_ACK = "task-token-ack-" + "t" * 40
TOKEN_DELIVER = "task-token-deliver-" + "d" * 40


@pytest.fixture
def wh(stack):
    mod = load_handler("telegram_webhook.app")
    # The persistence layer builds its client at import time; point it at moto for this test.
    stack.monkeypatch.setattr(mod.persistence, "client", stack.session.client("dynamodb"))
    stack.monkeypatch.setattr(mod.persistence, "table_name", "rb-idempotency")
    return mod


@pytest.fixture
def sfn():
    client = aws.sfn()
    spy = ApiSpy(client)
    with Stubber(client) as stub:
        yield stub, spy


def _event(
    body: dict | str, secret: str | None = WEBHOOK_SECRET, header: str = "x-telegram-bot-api-secret-token"
):
    headers = {"content-type": "application/json"}
    if secret is not None:
        headers[header] = secret
    return {
        "version": "2.0",
        "routeKey": "POST /tg/webhook",
        "rawPath": "/tg/webhook",
        "rawQueryString": "",
        "headers": headers,
        "requestContext": {
            "http": {"method": "POST", "path": "/tg/webhook", "sourceIp": "203.0.113.1"},
            "requestId": "rid",
            "stage": "$default",
        },
        "body": body if isinstance(body, str) else json.dumps(body, ensure_ascii=False),
        "isBase64Encoded": False,
    }


def _tap(update_id: int, data: str, from_id: int) -> dict:
    return {
        "update_id": update_id,
        "callback_query": {
            "id": f"cq{update_id}",
            "from": {"id": from_id},
            "message": {"message_id": 5, "chat": {"id": from_id, "type": "private"}},
            "data": data,
        },
    }


def _msg(update_id: int, chat_id: int, **fields) -> dict:
    return {
        "update_id": update_id,
        "message": {"message_id": update_id, "chat": {"id": chat_id, "type": "private"}, **fields},
    }


def _awaiting_ack(stack, attempt: int = 0, volunteer: int = VOL1, **extra) -> None:
    stack.incidents.put_item(
        Item={
            "incident_id": INCIDENT,
            "zone_id": "DL-CENTRAL",
            "night_date": "2026-12-19",
            "status": "AWAITING_ACK",
            "attempt": attempt,
            "current_volunteer": volunteer,
            "ack_token": TOKEN_ACK,
            "updated_at": "2026-12-19T22:00:00+05:30",
            **extra,
        }
    )


def _incident(stack) -> dict:
    return stack.incidents.get_item(Key={"incident_id": INCIDENT})["Item"]


def _call(wh, ctx, body, **kw) -> int:
    return wh.handler(_event(body, **kw), ctx)["statusCode"]


# --------------------------------------------------------------------------- auth


@pytest.mark.parametrize(
    "secret",
    [None, "", "wrong", WEBHOOK_SECRET[:-1], WEBHOOK_SECRET + "x", WEBHOOK_SECRET.upper()],
    ids=["missing", "empty", "wrong", "prefix", "suffix", "case"],
)
def test_wrong_or_missing_secret_is_401_and_does_nothing(stack, wh, ctx, sfn, secret):
    _awaiting_ack(stack)
    assert _call(wh, ctx, _tap(1, f"a|{INCIDENT}|0", VOL1), secret=secret) == 401
    assert stack.tg.calls == []
    assert sfn[1].calls == []
    assert _incident(stack)["status"] == "AWAITING_ACK"


def test_secret_header_name_is_case_insensitive(stack, wh, ctx):
    assert _call(wh, ctx, _msg(1, VOL1, text="/start"), header="X-Telegram-Bot-Api-Secret-Token") == 200


def test_correct_secret_is_200_even_for_junk(stack, wh, ctx):
    assert _call(wh, ctx, "not json") == 200
    assert _call(wh, ctx, {"no_update_id": True}) == 200
    assert _call(wh, ctx, _tap(2, "zz|nonsense", VOL1)) == 200


def test_missing_secret_parameter_fails_closed_with_503(stack, wh, ctx):
    stack.session.client("ssm").delete_parameter(Name="/rainbasera/telegram/webhook_secret")
    from aws_lambda_powertools.utilities import parameters

    parameters.clear_caches()
    assert _call(wh, ctx, _msg(1, VOL1, text="/start")) == 503
    assert stack.tg.calls == []


def test_internal_error_still_returns_200(stack, wh, ctx, sfn):
    stub, _ = sfn
    _awaiting_ack(stack)
    stub.add_client_error("send_task_success", service_error_code="ServiceUnavailable", http_status_code=503)
    assert _call(wh, ctx, _tap(3, f"a|{INCIDENT}|0", VOL1)) == 200


def test_start_replies_with_chat_id(stack, wh, ctx):
    assert _call(wh, ctx, _msg(1, VOL1, text="/start")) == 200
    assert str(VOL1) in stack.tg.texts()[0]


def test_group_chats_are_ignored(stack, wh, ctx):
    body = {
        "update_id": 9,
        "message": {"message_id": 1, "chat": {"id": -100, "type": "group"}, "text": "/start"},
    }
    assert _call(wh, ctx, body) == 200
    assert stack.tg.calls == []


# --------------------------------------------------------------------------- ack claim


def test_ack_sends_task_success_once_and_removes_the_token(stack, wh, ctx, sfn):
    stub, spy = sfn
    _awaiting_ack(stack)
    stub.add_response("send_task_success", {}, {"taskToken": TOKEN_ACK, "output": ANY})
    assert _call(wh, ctx, _tap(10, f"a|{INCIDENT}|0", VOL1)) == 200
    stub.assert_no_pending_responses()
    output = json.loads(spy.calls[0][1]["output"])
    assert set(output) == {"acked_at"}
    item = _incident(stack)
    assert item["status"] == "ACKED" and "ack_token" not in item
    assert stack.tg.texts() == [T.ACK_THANKS]
    assert stack.tg.sent("answerCallbackQuery")  # spinner stopped first


def test_replayed_update_id_calls_send_task_success_exactly_once(stack, wh, ctx, sfn):
    stub, spy = sfn
    _awaiting_ack(stack)
    stub.add_response("send_task_success", {}, {"taskToken": TOKEN_ACK, "output": ANY})
    update = _tap(11, f"a|{INCIDENT}|0", VOL1)
    for _ in range(3):  # Telegram redelivers the same update_id
        assert _call(wh, ctx, update) == 200
    assert spy.names() == ["SendTaskSuccess"]
    stub.assert_no_pending_responses()
    assert len(stack.tg.texts()) == 1  # the replay is answered from the idempotency record


def test_double_tap_with_new_update_ids_has_one_winner(stack, wh, ctx, sfn):
    stub, spy = sfn
    _awaiting_ack(stack)
    stub.add_response("send_task_success", {}, {"taskToken": TOKEN_ACK, "output": ANY})
    assert _call(wh, ctx, _tap(12, f"a|{INCIDENT}|0", VOL1)) == 200
    assert _call(wh, ctx, _tap(13, f"a|{INCIDENT}|0", VOL1)) == 200
    assert spy.names() == ["SendTaskSuccess"]
    assert stack.tg.texts() == [T.ACK_THANKS, T.ALREADY_YOURS]


def test_late_tap_after_escalation_is_rejected(stack, wh, ctx, sfn):
    """Volunteer 1 timed out, the state machine moved to volunteer 2; volunteer 1 taps too late."""
    _, spy = sfn
    _awaiting_ack(stack, attempt=1, volunteer=VOL2)
    assert _call(wh, ctx, _tap(14, f"a|{INCIDENT}|0", VOL1)) == 200
    assert spy.calls == []
    assert stack.tg.texts() == [T.TAKEN_BY_OTHER]
    item = _incident(stack)
    assert item["status"] == "AWAITING_ACK" and item["ack_token"] == TOKEN_ACK  # volunteer 2 can still ack


def test_late_tap_after_all_volunteers_escalated_is_rejected(stack, wh, ctx, sfn):
    _, spy = sfn
    stack.incidents.put_item(
        Item={
            "incident_id": INCIDENT,
            "status": "ESCALATED_UNCLAIMED",
            "attempt": 2,
            "current_volunteer": VOL3,
        }
    )
    assert _call(wh, ctx, _tap(15, f"a|{INCIDENT}|2", VOL3)) == 200
    assert spy.calls == []
    assert stack.tg.texts() == [T.REQUEST_EXPIRED]
    assert _incident(stack)["status"] == "ESCALATED_UNCLAIMED"


def test_someone_elses_button_is_rejected(stack, wh, ctx, sfn):
    _, spy = sfn
    _awaiting_ack(stack)
    assert _call(wh, ctx, _tap(16, f"a|{INCIDENT}|0", VOL2)) == 200
    assert spy.calls == [] and stack.tg.texts() == [T.TAKEN_BY_OTHER]


def test_decline_sends_task_failure_declined(stack, wh, ctx, sfn):
    stub, _ = sfn
    _awaiting_ack(stack)
    stub.add_response("send_task_failure", {}, {"taskToken": TOKEN_ACK, "error": "Declined", "cause": ANY})
    assert _call(wh, ctx, _tap(17, f"n|{INCIDENT}|0", VOL1)) == 200
    stub.assert_no_pending_responses()
    item = _incident(stack)
    assert item["status"] == "DISPATCHING" and "ack_token" not in item
    assert stack.tg.texts() == [T.DECLINE_THANKS]


@pytest.mark.parametrize("code", ["TaskTimedOut", "InvalidToken", "TaskDoesNotExist"])
def test_expired_token_reverts_the_claim(stack, wh, ctx, sfn, code):
    stub, _ = sfn
    _awaiting_ack(stack)
    stub.add_client_error("send_task_success", service_error_code=code, http_status_code=400)
    assert _call(wh, ctx, _tap(18, f"a|{INCIDENT}|0", VOL1)) == 200
    assert stack.tg.texts() == [T.REQUEST_EXPIRED]
    assert _incident(stack)["status"] == "AWAITING_ACK"


def test_callback_data_never_needs_the_token(stack, wh, ctx):
    assert len(T.ack_data(INCIDENT, 2).encode()) <= 64
    assert TOKEN_ACK not in T.ack_data(INCIDENT, 2)


# --------------------------------------------------------------------------- delivery


def _awaiting_delivery(stack, volunteer: int = VOL1) -> None:
    stack.incidents.put_item(
        Item={
            "incident_id": INCIDENT,
            "status": "AWAITING_DELIVERY",
            "attempt": 0,
            "current_volunteer": volunteer,
            "deliver_token": TOKEN_DELIVER,
            "acked_by": "V1",
        }
    )


def test_delivered_sends_task_success_once(stack, wh, ctx, sfn):
    stub, spy = sfn
    _awaiting_delivery(stack)
    stub.add_response("send_task_success", {}, {"taskToken": TOKEN_DELIVER, "output": ANY})
    assert _call(wh, ctx, _tap(20, f"d|{INCIDENT}", VOL1)) == 200
    assert _call(wh, ctx, _tap(21, f"d|{INCIDENT}", VOL1)) == 200  # second tap
    assert spy.names() == ["SendTaskSuccess"]
    assert set(json.loads(spy.calls[0][1]["output"])) == {"delivered_at"}
    assert _incident(stack)["status"] == "DELIVERED"
    assert stack.tg.texts() == [T.DELIVERED_THANKS, T.ALREADY_DELIVERED]


def test_delivered_by_another_volunteer_is_rejected(stack, wh, ctx, sfn):
    _, spy = sfn
    _awaiting_delivery(stack)
    assert _call(wh, ctx, _tap(22, f"d|{INCIDENT}", VOL2)) == 200
    assert spy.calls == [] and _incident(stack)["status"] == "AWAITING_DELIVERY"


def test_delivered_after_overdue_reports_expired(stack, wh, ctx, sfn):
    stub, _ = sfn
    _awaiting_delivery(stack)
    stub.add_client_error("send_task_success", service_error_code="TaskTimedOut", http_status_code=400)
    assert _call(wh, ctx, _tap(23, f"d|{INCIDENT}", VOL1)) == 200
    assert stack.tg.texts() == [T.REQUEST_EXPIRED]


# --------------------------------------------------------------------------- shelter staff


def _staff_shelter(stack, **kw):
    return stack.add_shelter("SH#DL-CENTRAL-01", capacity=40, free=0, staff=STAFF, **kw)


def test_confirm_button_stores_the_count(stack, wh, ctx):
    _staff_shelter(stack)
    assert _call(wh, ctx, _tap(30, T.confirm_data("SH#DL-CENTRAL-01", 4), STAFF)) == 200
    item = stack.shelters.get_item(Key={"shelter_id": "SH#DL-CENTRAL-01"})["Item"]
    assert (item["free_beds"], item["report_source"]) == (4, "VOICE")
    assert "4" in stack.tg.texts()[-1]


def test_quick_button_stores_its_lower_bound(stack, wh, ctx):
    _staff_shelter(stack)
    assert _call(wh, ctx, _tap(31, T.quick_data("SH#DL-CENTRAL-01", 6), STAFF)) == 200
    item = stack.shelters.get_item(Key={"shelter_id": "SH#DL-CENTRAL-01"})["Item"]
    assert (item["free_beds"], item["report_source"]) == (6, "BUTTON")


def test_staff_cannot_report_for_another_shelter(stack, wh, ctx):
    _staff_shelter(stack)
    stack.add_shelter("SH#DL-SOUTH-01", zone="DL-SOUTH", capacity=30, free=3, staff=STAFF + 1)
    assert _call(wh, ctx, _tap(32, T.confirm_data("SH#DL-SOUTH-01", 0), STAFF)) == 200
    assert stack.shelters.get_item(Key={"shelter_id": "SH#DL-SOUTH-01"})["Item"]["free_beds"] == 3
    assert stack.tg.texts() == [T.NOT_YOUR_SHELTER]


def test_count_over_capacity_is_not_stored(stack, wh, ctx):
    _staff_shelter(stack)
    assert _call(wh, ctx, _tap(33, T.confirm_data("SH#DL-CENTRAL-01", 41), STAFF)) == 200
    assert stack.shelters.get_item(Key={"shelter_id": "SH#DL-CENTRAL-01"})["Item"]["free_beds"] == 0


def test_typed_report_asks_for_confirmation_first(stack, wh, ctx):
    _staff_shelter(stack)
    assert _call(wh, ctx, _msg(34, STAFF, text="अभी तीन बेड खाली हैं")) == 200
    item = stack.shelters.get_item(Key={"shelter_id": "SH#DL-CENTRAL-01"})["Item"]
    assert item["free_beds"] == 0 and item["pending_count"] == 3  # nothing stored until confirmed
    markup = stack.tg.sent()[-1]["reply_markup"]["inline_keyboard"][0]
    assert markup[0]["callback_data"] == T.confirm_data("SH#DL-CENTRAL-01", 3)


def test_unknown_sender_is_told_to_register(stack, wh, ctx):
    assert _call(wh, ctx, _msg(35, 3000000001, text="5")) == 200
    assert stack.tg.texts() == [T.UNKNOWN_STAFF]


# --------------------------------------------------------------------------- voice notes


@pytest.fixture
def transcribe():
    client = aws.transcribe()
    with Stubber(client) as stub:
        yield stub


def test_voice_note_goes_to_s3_and_an_async_transcribe_job(stack, wh, ctx, transcribe):
    _staff_shelter(stack)
    transcribe.add_response(
        "start_transcription_job",
        {"TranscriptionJob": {"TranscriptionJobName": "tg-40"}},
        {
            "TranscriptionJobName": "tg-40",
            "LanguageCode": "hi-IN",
            "MediaFormat": "ogg",
            "Media": {"MediaFileUri": f"s3://rb-media-test/voice/{STAFF}/40.ogg"},
            "OutputBucketName": "rb-media-test",
            "OutputKey": "transcripts/tg-40.json",
        },
    )
    body = _msg(40, STAFF, voice={"file_id": "F1", "duration": 6, "mime_type": "audio/ogg"})
    assert _call(wh, ctx, body) == 200
    transcribe.assert_no_pending_responses()
    obj = stack.session.client("s3").get_object(Bucket="rb-media-test", Key=f"voice/{STAFF}/40.ogg")
    assert obj["Body"].read() == b"OggS-test-audio"
    assert stack.tg.texts() == [T.VOICE_RECEIVED]


def test_voice_note_of_15_seconds_or_more_is_politely_rejected(stack, wh, ctx, transcribe):
    _staff_shelter(stack)
    assert _call(wh, ctx, _msg(41, STAFF, voice={"file_id": "F2", "duration": 15})) == 200
    assert stack.tg.texts() == [T.VOICE_TOO_LONG.format(limit=15)]
    assert stack.tg.sent("getFile") == []


def test_voice_from_unknown_sender_is_not_transcribed(stack, wh, ctx, transcribe):
    assert _call(wh, ctx, _msg(42, 3000000002, voice={"file_id": "F3", "duration": 3})) == 200
    assert stack.tg.texts() == [T.UNKNOWN_STAFF]


def test_own_repeat_tap_is_told_it_already_has_the_request(stack, wh, ctx, sfn):
    """Seen in the local run: V2's second tap said "now with someone else" although V2 held it."""
    stub, spy = sfn
    _awaiting_ack(stack, attempt=1, volunteer=VOL2)
    stub.add_response("send_task_success", {}, {"taskToken": TOKEN_ACK, "output": ANY})
    _call(wh, ctx, _tap(60, f"a|{INCIDENT}|1", VOL2))
    _call(wh, ctx, _tap(61, f"a|{INCIDENT}|1", VOL2))  # On my way again
    _call(wh, ctx, _tap(62, f"n|{INCIDENT}|1", VOL2))  # Can't, after claiming
    _call(wh, ctx, _tap(63, f"a|{INCIDENT}|0", VOL1))  # someone else
    assert spy.names() == ["SendTaskSuccess"]
    assert stack.tg.texts() == [T.ACK_THANKS, T.ALREADY_YOURS, T.ALREADY_YOURS, T.TAKEN_BY_OTHER]
