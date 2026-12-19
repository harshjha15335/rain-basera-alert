"""TranscribeDoneFn: EventBridge "Transcribe Job State Change" (COMPLETED or FAILED, jobs named tg-*).

COMPLETED: read transcripts/{job}.json, run the deterministic ``parse_free_beds``, store it as
``pending_count`` and ask the staff member to confirm ("✅ सही: N बेड" / "✏️ बदलें"). Nothing reaches
``free_beds`` until they tap confirm (handled by the webhook).
FAILED, or no number heard: show the 0 / 1-5 / 6+ quick buttons instead.
"""

from __future__ import annotations

import json
import re
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit

from rb_shared import aws, config, shelters, telegram
from rb_shared import templates_hi as T
from rb_shared.parse_beds import parse_free_beds

logger, tracer, metrics = Logger(), Tracer(), Metrics()

# s3://{bucket}/voice/{chat_id}/{update_id}.ogg, written by the webhook
_MEDIA_KEY = re.compile(r"^s3://[^/]+/voice/(?P<chat>-?\d+)/(?P<update>\d+)\.ogg$")


def _transcript_text(bucket: str, job_name: str) -> str:
    body = aws.s3().get_object(Bucket=bucket, Key=f"transcripts/{job_name}.json")["Body"].read()
    doc = json.loads(body.decode("utf-8"))
    parts = (doc.get("results") or {}).get("transcripts") or []
    return " ".join(p.get("transcript", "") for p in parts).strip()


def _quick(shelter_id: str) -> dict:
    return telegram.inline_keyboard([[(label, T.quick_data(shelter_id, v)) for label, v in T.QUICK_BUCKETS]])


def process(detail: dict[str, Any]) -> dict[str, Any]:
    job_name = detail["TranscriptionJobName"]
    status = detail["TranscriptionJobStatus"]
    job = aws.transcribe().get_transcription_job(TranscriptionJobName=job_name)["TranscriptionJob"]
    m = _MEDIA_KEY.match((job.get("Media") or {}).get("MediaFileUri", ""))
    if not m:
        logger.warning("unexpected_media_uri", extra={"job": job_name})
        return {"handled": False}
    chat_id = int(m["chat"])

    table = aws.table(config.env("SHELTERS_TABLE"))
    shelter = shelters.by_staff_chat(table, chat_id)
    if shelter is None:  # staff mapping changed since the note was sent
        logger.warning("voice_from_unknown_staff", extra={"job": job_name})
        return {"handled": False}
    bot = config.bot_token()

    if status != "COMPLETED":
        logger.warning("transcription_failed", extra={"job": job_name, "reason": job.get("FailureReason")})
        metrics.add_metric(name="TranscriptionFailed", unit=MetricUnit.Count, value=1)
        telegram.send_message(bot, chat_id, T.ASK_QUICK.format(heard=""), _quick(shelter.shelter_id))
        return {"handled": True, "result": "FAILED"}

    text = _transcript_text(config.env("MEDIA_BUCKET"), job_name)
    count = parse_free_beds(text)
    shelters.set_pending(table, shelter.shelter_id, count, text)
    logger.info("transcript_parsed", extra={"job": job_name, "parsed": count, "chars": len(text)})

    if count is None:
        heard = f" (“{text[:120]}”)" if text else ""
        telegram.send_message(bot, chat_id, T.ASK_QUICK.format(heard=heard), _quick(shelter.shelter_id))
        return {"handled": True, "result": "UNPARSED"}
    if count > shelter.capacity:
        reply = T.ASK_QUICK_TOO_MANY.format(count=count, capacity=shelter.capacity)
        telegram.send_message(bot, chat_id, reply, _quick(shelter.shelter_id))
        return {"handled": True, "result": "OVER_CAPACITY"}

    keyboard = telegram.inline_keyboard(
        [
            [
                (T.BTN_CONFIRM.format(count=count), T.confirm_data(shelter.shelter_id, count)),
                (T.BTN_EDIT, T.edit_data(shelter.shelter_id)),
            ]
        ]
    )
    telegram.send_message(bot, chat_id, T.ASK_CONFIRM.format(transcript=text[:200], count=count), keyboard)
    return {"handled": True, "result": "CONFIRM_ASKED", "count": count}


@logger.inject_lambda_context(log_event=False)
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    if event.get("warmup"):
        return {"status": "WARM"}
    return process(event["detail"])
