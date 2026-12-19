"""TelegramWebhookFn: POST /tg/webhook.

1. Auth: ``X-Telegram-Bot-Api-Secret-Token`` must equal the SSM secret (hmac.compare_digest),
   otherwise 401. Telegram signs nothing else, so this header is the only proof of origin.
2. Every authenticated request gets 200, even after a logged internal error: Telegram retries
   anything else and a retry storm would follow.
3. Each update runs once: Powertools ``@idempotent_function`` keyed on ``update_id``.
4. Volunteer buttons claim the incident with one conditional UpdateItem
   (``#s = :awaiting AND attempt = :attempt AND current_volunteer = :from_id``) that also removes
   the task token. Only the winner calls Step Functions; everyone else sees "taken" and the log
   line ``ack_duplicate_ignored``.

Voice notes from registered shelter staff go to S3 and an async Transcribe job (hi-IN, ogg, no
ffmpeg, no polling). TranscribeDoneFn picks the result up from EventBridge.
"""

from __future__ import annotations

import hmac
import json
import os
from datetime import datetime
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.event_handler import APIGatewayHttpResolver, Response
from aws_lambda_powertools.utilities.idempotency import (
    DynamoDBPersistenceLayer,
    IdempotencyConfig,
    idempotent_function,
)
from aws_lambda_powertools.utilities.idempotency.exceptions import IdempotencyAlreadyInProgressError
from botocore.exceptions import ClientError

from rb_shared import aws, config, shelters, telegram
from rb_shared import templates_hi as T
from rb_shared.models import IncidentStatus, ReportSource, iso_ist
from rb_shared.parse_beds import parse_free_beds
from rb_shared.tripwire import IST

logger, tracer, metrics = Logger(), Tracer(), Metrics()
app = APIGatewayHttpResolver()

SECRET_HEADER = "X-Telegram-Bot-Api-Secret-Token"
MAX_VOICE_S = int(os.environ.get("MAX_VOICE_SECONDS", "15"))
EXPIRED_CODES = {"TaskTimedOut", "InvalidToken", "TaskDoesNotExist"}

idempotency_config = IdempotencyConfig(event_key_jmespath="update_id", expires_after_seconds=3600)
persistence = DynamoDBPersistenceLayer(table_name=os.environ.get("IDEMPOTENCY_TABLE", "IdempotencyTable"))


def _now() -> datetime:
    return datetime.now(IST)


def _incidents():
    return aws.table(config.env("INCIDENTS_TABLE"))


def _shelters():
    return aws.table(config.env("SHELTERS_TABLE"))


def _quick_keyboard(shelter_id: str) -> dict:
    return telegram.inline_keyboard([[(label, T.quick_data(shelter_id, v)) for label, v in T.QUICK_BUCKETS]])


def _confirm_keyboard(shelter_id: str, count: int) -> dict:
    return telegram.inline_keyboard(
        [
            [
                (T.BTN_CONFIRM.format(count=count), T.confirm_data(shelter_id, count)),
                (T.BTN_EDIT, T.edit_data(shelter_id)),
            ]
        ]
    )


# ----------------------------------------------------------------------------- volunteer buttons


def _claim(incident_id: str, attempt: int, from_id: int, next_status: IncidentStatus) -> str | None:
    """Atomically take the ack token. Returns it, or None if someone else (or a timeout) got there first."""
    try:
        old = _incidents().update_item(
            Key={"incident_id": incident_id},
            UpdateExpression="SET #s = :next, updated_at = :u REMOVE ack_token",
            ConditionExpression=(
                "#s = :awaiting AND attempt = :attempt AND current_volunteer = :from_id"
                " AND attribute_exists(ack_token)"
            ),
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={
                ":next": next_status.value,
                ":awaiting": IncidentStatus.AWAITING_ACK.value,
                ":attempt": attempt,
                ":from_id": from_id,
                ":u": iso_ist(_now()),
            },
            ReturnValues="ALL_OLD",
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return None
        raise
    return old["Attributes"]["ack_token"]


def _revert_ack(incident_id: str, attempt: int, claimed: IncidentStatus) -> None:
    try:
        _incidents().update_item(
            Key={"incident_id": incident_id},
            UpdateExpression="SET #s = :awaiting, updated_at = :u",
            ConditionExpression="#s = :claimed AND attempt = :attempt",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={
                ":awaiting": IncidentStatus.AWAITING_ACK.value,
                ":claimed": claimed.value,
                ":attempt": attempt,
                ":u": iso_ist(_now()),
            },
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise


_HELD = {IncidentStatus.ACKED, IncidentStatus.AWAITING_DELIVERY, IncidentStatus.DELIVERY_OVERDUE}


def _rejected_reply(incident_id: str, from_id: int) -> str:
    """Reply to a tap that lost the claim: was it this volunteer's own repeat, or someone else's turn?"""
    item = _incidents().get_item(Key={"incident_id": incident_id}).get("Item") or {}
    if item.get("current_volunteer") is None or int(item["current_volunteer"]) != from_id:
        return T.TAKEN_BY_OTHER
    status = item.get("status")
    if status == IncidentStatus.ESCALATED_UNCLAIMED.value:
        return T.REQUEST_EXPIRED
    if status == IncidentStatus.DELIVERED.value:
        return T.ALREADY_DELIVERED
    if status in {s.value for s in _HELD}:
        return T.ALREADY_YOURS
    return T.TAKEN_BY_OTHER


def on_ack_or_decline(kind: str, incident_id: str, attempt: int, from_id: int) -> str:
    next_status = IncidentStatus.ACKED if kind == "a" else IncidentStatus.DISPATCHING
    token = _claim(incident_id, attempt, from_id, next_status)
    if token is None:
        logger.info(
            "ack_duplicate_ignored", extra={"incident_id": incident_id, "attempt": attempt, "kind": kind}
        )
        return _rejected_reply(incident_id, from_id)
    try:
        if kind == "a":
            output = {"acked_at": iso_ist(_now())}
            aws.sfn().send_task_success(taskToken=token, output=json.dumps(output))
        else:
            aws.sfn().send_task_failure(taskToken=token, error="Declined", cause="volunteer tapped Can't")
    except ClientError as exc:
        if exc.response["Error"]["Code"] in EXPIRED_CODES:
            _revert_ack(incident_id, attempt, next_status)
            logger.info(
                "ack_expired", extra={"incident_id": incident_id, "code": exc.response["Error"]["Code"]}
            )
            return T.REQUEST_EXPIRED
        raise
    logger.info("ack_recorded" if kind == "a" else "decline_recorded", extra={"incident_id": incident_id})
    return T.ACK_THANKS if kind == "a" else T.DECLINE_THANKS


def on_delivered(incident_id: str, from_id: int) -> str:
    table = _incidents()
    try:
        old = table.update_item(
            Key={"incident_id": incident_id},
            UpdateExpression="SET #s = :done, updated_at = :u REMOVE deliver_token",
            ConditionExpression=(
                "#s = :awaiting AND current_volunteer = :from_id AND attribute_exists(deliver_token)"
            ),
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={
                ":done": IncidentStatus.DELIVERED.value,
                ":awaiting": IncidentStatus.AWAITING_DELIVERY.value,
                ":from_id": from_id,
                ":u": iso_ist(_now()),
            },
            ReturnValues="ALL_OLD",
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            logger.info("ack_duplicate_ignored", extra={"incident_id": incident_id, "kind": "d"})
            return _rejected_reply(incident_id, from_id)
        raise
    try:
        output = {"delivered_at": iso_ist(_now())}
        aws.sfn().send_task_success(taskToken=old["Attributes"]["deliver_token"], output=json.dumps(output))
    except ClientError as exc:
        if exc.response["Error"]["Code"] in EXPIRED_CODES:
            try:
                table.update_item(
                    Key={"incident_id": incident_id},
                    UpdateExpression="SET #s = :awaiting",
                    ConditionExpression="#s = :done",
                    ExpressionAttributeNames={"#s": "status"},
                    ExpressionAttributeValues={
                        ":awaiting": IncidentStatus.AWAITING_DELIVERY.value,
                        ":done": IncidentStatus.DELIVERED.value,
                    },
                )
            except ClientError:
                pass  # MarkOverdue already moved it on
            return T.REQUEST_EXPIRED
        raise
    logger.info("delivery_recorded", extra={"incident_id": incident_id})
    return T.DELIVERED_THANKS


# ----------------------------------------------------------------------------- staff buttons


def on_bed_count(
    shelter_id: str, count: int, from_id: int, source: ReportSource, bot: str, chat_id: int
) -> None:
    table = _shelters()
    shelter = shelters.get(table, shelter_id)
    if shelter is None or shelter.staff_chat_id != from_id:
        telegram.send_message(bot, chat_id, T.NOT_YOUR_SHELTER)
        return
    if count > shelter.capacity:
        text = T.ASK_QUICK_TOO_MANY.format(count=count, capacity=shelter.capacity)
        telegram.send_message(bot, chat_id, text, _quick_keyboard(shelter_id))
        return
    try:
        shelters.record_count(table, shelter_id, count, source, _now())
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        telegram.send_message(bot, chat_id, T.NOT_YOUR_SHELTER)
        return
    logger.info("beds_recorded", extra={"shelter_id": shelter_id, "free_beds": count, "source": source.value})
    telegram.send_message(bot, chat_id, T.BEDS_SAVED.format(name=shelter.name, count=count))


def handle_callback(cq: dict[str, Any], bot: str) -> dict[str, Any]:
    telegram.answer_callback(bot, cq["id"])  # first, so the button spinner stops
    from_id = int(cq["from"]["id"])
    chat_id = int((cq.get("message") or {}).get("chat", {}).get("id", from_id))
    kind, *parts = str(cq.get("data", "")).split("|")
    try:
        if kind in ("a", "n") and len(parts) == 2:
            telegram.send_message(bot, chat_id, on_ack_or_decline(kind, parts[0], int(parts[1]), from_id))
        elif kind == "d" and len(parts) == 1:
            telegram.send_message(bot, chat_id, on_delivered(parts[0], from_id))
        elif kind in ("c", "b") and len(parts) == 2:
            source = ReportSource.VOICE if kind == "c" else ReportSource.BUTTON
            on_bed_count(parts[0], int(parts[1]), from_id, source, bot, chat_id)
        elif kind == "e" and len(parts) == 1:
            telegram.send_message(bot, chat_id, T.ASK_QUICK.format(heard=""), _quick_keyboard(parts[0]))
        else:
            logger.warning("unknown_callback", extra={"kind": kind})
            return {"handled": False}
    except ValueError:
        logger.warning("malformed_callback", extra={"kind": kind})
        return {"handled": False}
    return {"handled": True, "kind": kind}


# ----------------------------------------------------------------------------- messages


def _start_transcription(update_id: int, chat_id: int, voice: dict[str, Any], bot: str) -> None:
    meta = telegram.get_file(bot, voice["file_id"])
    audio = telegram.download_file(bot, meta["file_path"])
    bucket = config.env("MEDIA_BUCKET")
    key = f"voice/{chat_id}/{update_id}.ogg"
    aws.s3().put_object(Bucket=bucket, Key=key, Body=audio, ContentType="audio/ogg")
    job = f"tg-{update_id}"
    try:
        aws.transcribe().start_transcription_job(
            TranscriptionJobName=job,
            LanguageCode="hi-IN",
            MediaFormat="ogg",
            Media={"MediaFileUri": f"s3://{bucket}/{key}"},
            OutputBucketName=bucket,
            OutputKey=f"transcripts/{job}.json",
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ConflictException":  # same job name: already started
            raise
    logger.info("transcription_started", extra={"job": job, "duration_s": voice.get("duration")})


def handle_message(msg: dict[str, Any], update_id: int, bot: str) -> dict[str, Any]:
    chat = msg.get("chat") or {}
    if chat.get("type") != "private":
        return {"handled": False, "reason": "not a private chat"}
    chat_id = int(chat["id"])
    text = (msg.get("text") or "").strip()

    if text.startswith("/start"):
        telegram.send_message(bot, chat_id, T.START_REPLY.format(chat_id=chat_id))
        return {"handled": True, "kind": "start"}

    voice = msg.get("voice")
    if not voice and not text:
        return {"handled": False}
    shelter = shelters.by_staff_chat(_shelters(), chat_id)
    if shelter is None:
        telegram.send_message(bot, chat_id, T.UNKNOWN_STAFF)
        return {"handled": True, "kind": "unknown_staff"}

    if voice:
        if int(voice.get("duration") or 0) >= MAX_VOICE_S:
            telegram.send_message(bot, chat_id, T.VOICE_TOO_LONG.format(limit=MAX_VOICE_S))
            return {"handled": True, "kind": "voice_too_long"}
        _start_transcription(update_id, chat_id, voice, bot)
        telegram.send_message(bot, chat_id, T.VOICE_RECEIVED)
        return {"handled": True, "kind": "voice"}

    count = parse_free_beds(text)  # a typed report works too, through the same confirm step
    shelters.set_pending(_shelters(), shelter.shelter_id, count, text)
    if count is None:
        telegram.send_message(bot, chat_id, T.ASK_QUICK.format(heard=""), _quick_keyboard(shelter.shelter_id))
    else:
        reply = T.ASK_CONFIRM.format(transcript=text[:200], count=count)
        telegram.send_message(bot, chat_id, reply, _confirm_keyboard(shelter.shelter_id, count))
    return {"handled": True, "kind": "text"}


@idempotent_function(data_keyword_argument="update", persistence_store=persistence, config=idempotency_config)
def process_update(update: dict[str, Any]) -> dict[str, Any]:
    bot = config.bot_token()
    if "callback_query" in update:
        return handle_callback(update["callback_query"], bot)
    if "message" in update:
        return handle_message(update["message"], int(update["update_id"]), bot)
    return {"handled": False}


@app.post("/tg/webhook")
def webhook() -> Response:
    try:
        secret = config.webhook_secret()
    except config.ConfigError:
        logger.error("webhook_secret_unavailable")
        return Response(status_code=503, content_type="text/plain", body="unavailable")
    given = app.current_event.headers.get(SECRET_HEADER) or ""  # header lookup is case-insensitive
    if not hmac.compare_digest(given.encode("utf-8"), secret.encode("utf-8")):
        logger.warning("webhook_unauthorized")
        return Response(status_code=401, content_type="text/plain", body="unauthorized")

    try:
        update = app.current_event.json_body
        if isinstance(update, dict) and "update_id" in update:
            result = process_update(update=update)
            logger.info("update_processed", extra={"update_id": update["update_id"], "result": result})
    except IdempotencyAlreadyInProgressError:
        logger.info("update_in_progress")
    except Exception:  # logged, but still 200: Telegram retries anything else
        logger.exception("update_failed")
    return Response(status_code=200, content_type="text/plain", body="ok")


@logger.inject_lambda_context(log_event=False, correlation_id_path="requestContext.requestId")
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    idempotency_config.register_lambda_context(context)
    return app.resolve(event, context)
