"""TranscribeDoneFn: EventBridge COMPLETED / FAILED -> confirm buttons or quick buttons. Never stores."""

from __future__ import annotations

import json

import pytest
from botocore.stub import Stubber

from rb_shared import aws
from rb_shared import templates_hi as T

from .conftest import load_handler

STAFF = 2000000001
SID = "SH#DL-CENTRAL-01"


@pytest.fixture
def td(stack):
    stack.add_shelter(SID, capacity=40, free=0, staff=STAFF)
    return load_handler("transcribe_done.app")


@pytest.fixture
def transcribe():
    with Stubber(aws.transcribe()) as stub:
        yield stub


def _job(stub, status: str = "COMPLETED", chat: int = STAFF, job: str = "tg-77") -> dict:
    stub.add_response(
        "get_transcription_job",
        {
            "TranscriptionJob": {
                "TranscriptionJobName": job,
                "TranscriptionJobStatus": status,
                "Media": {"MediaFileUri": f"s3://rb-media-test/voice/{chat}/77.ogg"},
                **({"FailureReason": "test failure"} if status == "FAILED" else {}),
            }
        },
        {"TranscriptionJobName": job},
    )
    return {
        "source": "aws.transcribe",
        "detail-type": "Transcribe Job State Change",
        "detail": {"TranscriptionJobName": job, "TranscriptionJobStatus": status},
    }


def _transcript(stack, text: str, job: str = "tg-77") -> None:
    # Same shape as a Transcribe output file; the sentence is written for the test.
    doc = {"jobName": job, "results": {"transcripts": [{"transcript": text}], "items": []}}
    stack.session.client("s3").put_object(
        Bucket="rb-media-test",
        Key=f"transcripts/{job}.json",
        Body=json.dumps(doc, ensure_ascii=False).encode(),
    )


def _shelter(stack) -> dict:
    return stack.shelters.get_item(Key={"shelter_id": SID})["Item"]


def test_completed_with_a_number_asks_to_confirm(stack, td, ctx, transcribe):
    event = _job(transcribe)
    _transcript(stack, "अभी तीन बेड खाली हैं")
    assert td.handler(event, ctx) == {"handled": True, "result": "CONFIRM_ASKED", "count": 3}
    item = _shelter(stack)
    assert item["free_beds"] == 0 and item["pending_count"] == 3  # not stored until confirmed
    assert item["last_transcript"] == "अभी तीन बेड खाली हैं"
    (msg,) = stack.tg.sent()
    assert msg["chat_id"] == STAFF
    data = [b["callback_data"] for b in msg["reply_markup"]["inline_keyboard"][0]]
    assert data == [T.confirm_data(SID, 3), T.edit_data(SID)]


def test_completed_full_means_zero(stack, td, ctx, transcribe):
    event = _job(transcribe)
    _transcript(stack, "कोई जगह नहीं है")
    assert td.handler(event, ctx)["count"] == 0


def test_completed_without_a_number_shows_quick_buttons(stack, td, ctx, transcribe):
    event = _job(transcribe)
    _transcript(stack, "नमस्ते जी")
    assert td.handler(event, ctx)["result"] == "UNPARSED"
    assert "pending_count" not in _shelter(stack)
    (msg,) = stack.tg.sent()
    assert [b["callback_data"] for b in msg["reply_markup"]["inline_keyboard"][0]] == [
        T.quick_data(SID, 0),
        T.quick_data(SID, 1),
        T.quick_data(SID, 6),
    ]
    assert "नमस्ते जी" in msg["text"]


def test_count_over_capacity_is_not_proposed(stack, td, ctx, transcribe):
    event = _job(transcribe)
    _transcript(stack, "45 बेड खाली")
    assert td.handler(event, ctx)["result"] == "OVER_CAPACITY"
    assert stack.tg.texts() == [T.ASK_QUICK_TOO_MANY.format(count=45, capacity=40)]


def test_failed_job_shows_quick_buttons(stack, td, ctx, transcribe):
    assert td.handler(_job(transcribe, "FAILED"), ctx) == {"handled": True, "result": "FAILED"}
    assert len(stack.tg.sent()) == 1 and _shelter(stack)["free_beds"] == 0


def test_unknown_staff_is_ignored(stack, td, ctx, transcribe):
    assert td.handler(_job(transcribe, chat=3000000003), ctx) == {"handled": False}
    assert stack.tg.calls == []


def test_warmup(stack, td, ctx):
    assert td.handler({"warmup": True}, ctx) == {"status": "WARM"}
