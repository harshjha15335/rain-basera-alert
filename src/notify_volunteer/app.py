"""NotifyVolunteerFn: invoked by the state machine with stage ACK | DELIVER | COORDINATOR.

ACK / DELIVER run as ``lambda:invoke.waitForTaskToken``. The task token is stored on the incident
first (so a fast tap finds it), then the volunteer gets the message. The token never goes into
Telegram: buttons carry only ``a|{incident_id}|{attempt}`` style data.

A Telegram 403 (the volunteer never sent /start, or blocked the bot) becomes
``send_task_failure(error="Undeliverable")``, which the ASL escalates like "Can't".
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit

from rb_shared import aws, config, telegram
from rb_shared import templates_hi as T
from rb_shared.models import IncidentStatus, iso_ist
from rb_shared.tripwire import IST

logger, tracer, metrics = Logger(), Tracer(), Metrics()


def _now_iso() -> str:
    return iso_ist(datetime.now(IST))


def _store_token(incident_id: str, stage: str, token: str, attempt: int, chat_id: int) -> None:
    table = aws.table(config.env("INCIDENTS_TABLE"))
    if stage == "ACK":
        table.update_item(
            Key={"incident_id": incident_id},
            UpdateExpression=(
                "SET ack_token = :t, attempt = :a, current_volunteer = :v, #s = :s, updated_at = :u"
            ),
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={
                ":t": token,
                ":a": attempt,
                ":v": chat_id,
                ":s": IncidentStatus.AWAITING_ACK.value,
                ":u": _now_iso(),
            },
        )
    else:
        table.update_item(
            Key={"incident_id": incident_id},
            UpdateExpression="SET deliver_token = :t, #s = :s, updated_at = :u",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={
                ":t": token,
                ":s": IncidentStatus.AWAITING_DELIVERY.value,
                ":u": _now_iso(),
            },
        )


def _audio(audio_key: str | None) -> bytes | None:
    if not audio_key:
        return None
    try:
        obj = aws.s3().get_object(Bucket=config.env("MEDIA_BUCKET"), Key=audio_key)
        return obj["Body"].read()
    except Exception as exc:  # audio is optional: the text alone is a complete alert
        logger.warning("audio_unavailable", extra={"audio_key": audio_key, "error": type(exc).__name__})
        return None


def _undeliverable(token: str, exc: telegram.TelegramError, event: dict[str, Any]) -> dict[str, Any]:
    aws.sfn().send_task_failure(taskToken=token, error="Undeliverable", cause=f"Telegram {exc.status}")
    logger.warning(
        "volunteer_undeliverable",
        extra={"incident_id": event["incident_id"], "volunteer": event["vol"]["id"], "status": exc.status},
    )
    return {"status": "UNDELIVERABLE"}


def notify(event: dict[str, Any]) -> dict[str, Any]:
    stage = event["stage"]
    incident_id = event["incident_id"]
    vol = event["vol"]
    chat_id = int(vol["chat_id"])
    attempt = int(event.get("attempt", 0))
    brief = event.get("brief") or {}
    demo = T.DEMO_TAG if event.get("demo_mode") else ""
    bot = config.bot_token()

    if stage == "COORDINATOR":
        metrics.add_metric(name="VolunteerEscalated", unit=MetricUnit.Count, value=1)
        text = T.COORDINATOR_ALERT.format(
            zone=event["zone_name_hi"], incident_id=incident_id, brief=brief.get("brief_text", "")
        )
        try:
            telegram.send_message(bot, chat_id, demo + text)
        except telegram.TelegramError as exc:
            logger.error("coordinator_unreachable", extra={"incident_id": incident_id, "status": exc.status})
            return {"status": "UNDELIVERABLE"}
        return {"status": "SENT"}

    token = event["taskToken"]
    _store_token(incident_id, stage, token, attempt, chat_id)
    try:
        if stage == "ACK":
            keyboard = telegram.inline_keyboard(
                [
                    [
                        (T.BTN_ACK, T.ack_data(incident_id, attempt)),
                        (T.BTN_DECLINE, T.decline_data(incident_id, attempt)),
                    ]
                ]
            )
            text = brief.get("brief_text", "")
            tag = "" if "डेमो" in text else demo  # a demo brief already says so: one label is enough
            telegram.send_message(bot, chat_id, tag + text, keyboard)
            audio = _audio(brief.get("audio_key"))
            if audio:
                try:
                    telegram.send_audio(bot, chat_id, audio, f"{incident_id.replace('#', '_')}.mp3")
                except telegram.TelegramError as exc:  # the text went out; audio is a bonus
                    logger.warning(
                        "audio_send_failed", extra={"incident_id": incident_id, "status": exc.status}
                    )
        elif stage == "DELIVER":
            keyboard = telegram.inline_keyboard([[(T.BTN_DELIVERED, T.delivered_data(incident_id))]])
            telegram.send_message(
                bot, chat_id, demo + T.DELIVER_PROMPT.format(zone=event["zone_name_hi"]), keyboard
            )
        else:
            raise ValueError(f"unknown stage {stage!r}")
    except telegram.TelegramError as exc:
        if exc.undeliverable:
            return _undeliverable(token, exc, event)
        raise  # anything else: the ASL catches the Lambda error and moves on
    logger.info(
        "volunteer_notified", extra={"incident_id": incident_id, "stage": stage, "volunteer": vol["id"]}
    )
    return {"status": "SENT"}


@logger.inject_lambda_context(log_event=False)  # the event holds a task token: never log it
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    if event.get("warmup"):
        return {"status": "WARM"}
    return notify(event)
