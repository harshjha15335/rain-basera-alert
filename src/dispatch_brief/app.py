"""DispatchBriefFn: Hindi brief for volunteers. AI writes words only; code decided to alert.

1. Nova Lite (``bedrock-runtime.converse``, APAC inference profile) gets the incident facts as
   JSON and is asked for 3 Hindi sentences of at most 60 words.
2. ``validate_brief`` must accept the output: it has to contain the zone name, tonight's
   temperature and the shelter count, be in Hindi, be short, and quote no number that is not
   one of the facts. Anything else is discarded.
3. Otherwise, and whenever Bedrock is skipped (``FORCE_BRIEF_FALLBACK=true`` or
   ``/rainbasera/kill_switch=on``), fails or times out (connect 2 s, read 8 s, one attempt), the
   fixed ``TEMPLATE_HI`` goes out with ``brief_source=TEMPLATE`` and the ``BriefFallbackUsed``
   metric.
4. Polly reads the brief (Kajal, neural, hi-IN; Aditi, standard, on any ClientError) into
   ``s3://{media}/audio/{incident}.mp3``. Audio is optional: if Polly fails the text still goes out.

Returns ``{"brief_text", "brief_source", "audio_key"}`` to the state machine.
"""

from __future__ import annotations

import json
import os
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from botocore.exceptions import ClientError

from rb_shared import aws, config
from rb_shared import templates_hi as T
from rb_shared.models import DEMO_FORCED, BriefSource, ImdSnapshot, ShelterSnapshot, iso_ist
from rb_shared.tripwire import IST

logger, tracer, metrics = Logger(), Tracer(), Metrics()

MODEL_ID_DEFAULT = "apac.amazon.nova-lite-v1:0"
INFERENCE = {"maxTokens": 300, "temperature": 0.2}
MAX_WORDS = 80  # the prompt asks for 60; a little slack, but no essays
MAX_CHARS = 700
VOICES = (
    {"VoiceId": "Kajal", "Engine": "neural", "LanguageCode": "hi-IN"},
    {"VoiceId": "Aditi", "Engine": "standard", "LanguageCode": "hi-IN"},
)

SYSTEM_PROMPT = (
    "You write short, calm Hindi alerts for night-shelter volunteers in Delhi. "
    "Use only the facts in the JSON you are given. Never add a number, place, time or quantity "
    "that is not in the facts. Write in Hindi (Devanagari script). Output only the alert text."
)

_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
_NUMBER = re.compile(r"(?<![\d.])[-−]?\d+(?:\.\d+)?")
_DEVANAGARI = re.compile(r"[\u0900-\u097F]")
_LATIN = re.compile(r"[A-Za-z]")


@dataclass(frozen=True)
class BriefFacts:
    """Everything the brief may say. Built from the DispatchInput the state machine passes in."""

    incident_id: str
    zone_name_hi: str
    tmin_c: float
    level: str
    shelter_count: int
    total_free_beds: int
    normal_c: float | None
    departure_c: float | None
    demo: bool

    @property
    def tmin_text(self) -> str:
        return _fmt(self.tmin_c)

    @classmethod
    def from_event(cls, event: dict[str, Any]) -> BriefFacts:
        imd = ImdSnapshot.from_dict(event["imd"])
        shelters = [ShelterSnapshot.from_dict(s) for s in event.get("shelters") or []]
        if not shelters:
            raise ValueError("a dispatch always carries the zone's shelters")
        if imd.tmin_c is None:
            raise ValueError("a dispatch always carries the LIVE temperature")
        return cls(
            incident_id=str(event["incident_id"]),
            zone_name_hi=unicodedata.normalize("NFC", str(event["zone_name_hi"])),
            tmin_c=float(imd.tmin_c),
            level=imd.level.value,
            shelter_count=len(shelters),
            total_free_beds=sum(s.free_beds for s in shelters),
            normal_c=imd.normal_c,
            departure_c=imd.departure_c,
            demo=bool(event.get("demo_mode")) or imd.basis == DEMO_FORCED,
        )

    def prompt_json(self) -> str:
        return json.dumps(
            {
                "zone_name_hi": self.zone_name_hi,
                "tonight_min_temperature_c": self.tmin_text,
                "cold_level_hi": T.LEVEL_HI[self.level],
                "shelters_in_zone": self.shelter_count,
                "free_beds_in_zone": self.total_free_beds,
                "is_demo_drill": self.demo,
            },
            ensure_ascii=False,
        )

    def allowed_numbers(self) -> set[str]:
        values = {self.tmin_c, float(self.shelter_count), float(self.total_free_beds)}
        values |= {v for v in (self.normal_c, self.departure_c) if v is not None}
        if self.departure_c is not None:
            values.add(abs(self.departure_c))
        return {_fmt(v) for v in values}


def _fmt(value: float) -> str:
    """3.4 -> '3.4', 3.0 -> '3', -0.5 -> '-0.5'."""
    text = f"{value:.1f}"
    return text[:-2] if text.endswith(".0") else text


def _normalise(text: str) -> str:
    return unicodedata.normalize("NFC", text).translate(_DEVANAGARI_DIGITS).replace("−", "-")


def validate_brief(text: str | None, facts: BriefFacts) -> list[str]:
    """Reasons to reject ``text``; an empty list means it may be sent."""
    if not text or not text.strip():
        return ["empty"]
    norm = _normalise(text.strip())
    problems = []
    if facts.zone_name_hi not in norm:
        problems.append("zone name missing")
    numbers = {_fmt(float(n.replace("−", "-"))) for n in _NUMBER.findall(norm)}
    if facts.tmin_text not in numbers:
        problems.append(f"temperature {facts.tmin_text} missing")
    if _fmt(float(facts.shelter_count)) not in numbers:
        problems.append(f"shelter count {facts.shelter_count} missing")
    invented = numbers - facts.allowed_numbers()
    if invented:
        problems.append(f"numbers not in the facts: {sorted(invented)}")
    if len(norm.split()) > MAX_WORDS or len(norm) > MAX_CHARS:
        problems.append("too long")
    if len(_DEVANAGARI.findall(norm)) <= len(_LATIN.findall(norm)):
        problems.append("not Hindi")
    if facts.demo and "डेमो" not in norm:
        problems.append("demo drill not marked")
    return problems


def template_brief(facts: BriefFacts) -> str:
    text = T.TEMPLATE_HI.format(
        zone=facts.zone_name_hi,
        count=facts.shelter_count,
        tmin=facts.tmin_text,
        level=T.LEVEL_HI[facts.level],
    )
    return (T.DEMO_PREFIX_HI + text) if facts.demo else text


def _user_prompt(facts: BriefFacts) -> str:
    demo = " Start with 'डेमो अभ्यास:' because this is a demo drill." if facts.demo else ""
    return (
        f"Facts: {facts.prompt_json()}\n"
        "Write exactly 3 short Hindi sentences, at most 60 words in total, for volunteers who must "
        "bring blankets to people sleeping outside. Include the zone name exactly as given, the "
        "temperature as written followed by °C, and the number of shelters as a digit. Use digits "
        f"only for those facts and no other numbers.{demo}"
    )


def _skip_reason() -> str | None:
    if os.environ.get("FORCE_BRIEF_FALLBACK", "false").lower() == "true":
        return "FORCE_BRIEF_FALLBACK"
    try:
        if config.kill_switch_on():
            return "kill_switch"
    except config.ConfigError as exc:  # fail cheap: no Bedrock if the switch cannot be read
        logger.warning("kill_switch_unreadable", extra={"error": str(exc)})
        return "kill_switch_unreadable"
    return None


@tracer.capture_method
def ask_bedrock(facts: BriefFacts) -> str:
    resp = aws.bedrock().converse(
        modelId=os.environ.get("BEDROCK_MODEL_ID", MODEL_ID_DEFAULT),
        system=[{"text": SYSTEM_PROMPT}],
        messages=[{"role": "user", "content": [{"text": _user_prompt(facts)}]}],
        inferenceConfig=INFERENCE,
    )
    parts = resp["output"]["message"]["content"]
    return " ".join(p["text"] for p in parts if "text" in p).strip()


def write_brief(facts: BriefFacts) -> tuple[str, BriefSource, str]:
    """(text, source, why). ``why`` names the fallback reason, or 'ok'."""
    skip = _skip_reason()
    if skip is None:
        try:
            text = ask_bedrock(facts)
        except Exception as exc:  # ClientError, timeouts, throttling, malformed response
            why = f"bedrock_error:{type(exc).__name__}"
        else:
            problems = validate_brief(text, facts)
            if not problems:
                return unicodedata.normalize("NFC", text.strip()), BriefSource.BEDROCK, "ok"
            why = "rejected:" + "; ".join(problems)
    else:
        why = f"skipped:{skip}"
    metrics.add_metric(name="BriefFallbackUsed", unit=MetricUnit.Count, value=1)
    logger.warning("brief_fallback", extra={"incident_id": facts.incident_id, "why": why})
    return template_brief(facts), BriefSource.TEMPLATE, why


def _speech_text(text: str) -> str:
    return text.replace("°C", " डिग्री सेल्सियस")


@tracer.capture_method
def speak(text: str, incident_id: str) -> str | None:
    """MP3 in the media bucket, or None. Kajal neural first, Aditi standard on any ClientError."""
    audio = None
    for voice in VOICES:
        try:
            resp = aws.polly().synthesize_speech(Text=_speech_text(text), OutputFormat="mp3", **voice)
            audio = resp["AudioStream"].read()
            break
        except ClientError as exc:
            logger.warning(
                "polly_voice_failed", extra={"voice": voice["VoiceId"], "code": exc.response["Error"]["Code"]}
            )
    if not audio:
        return None
    key = f"audio/{incident_id.replace('#', '_')}.mp3"
    try:
        aws.s3().put_object(Bucket=config.env("MEDIA_BUCKET"), Key=key, Body=audio, ContentType="audio/mpeg")
    except ClientError as exc:
        logger.warning("audio_upload_failed", extra={"code": exc.response["Error"]["Code"]})
        return None
    return key


def _record(facts: BriefFacts, text: str, source: BriefSource, audio_key: str | None) -> None:
    """Best effort: MarkDispatching writes text and source again, so a failure here costs only audio_key."""
    try:
        aws.table(config.env("INCIDENTS_TABLE")).update_item(
            Key={"incident_id": facts.incident_id},
            UpdateExpression="SET brief_text = :t, brief_source = :s, audio_key = :a, updated_at = :u",
            ConditionExpression="attribute_exists(incident_id)",
            ExpressionAttributeValues={
                ":t": text,
                ":s": source.value,
                ":a": audio_key,
                ":u": iso_ist(datetime.now(IST)),
            },
        )
    except ClientError as exc:
        logger.warning("brief_not_recorded", extra={"code": exc.response["Error"]["Code"]})


def run(event: dict[str, Any]) -> dict[str, Any]:
    facts = BriefFacts.from_event(event)
    text, source, why = write_brief(facts)
    audio_key = speak(text, facts.incident_id)
    _record(facts, text, source, audio_key)
    logger.info(
        "brief_ready",
        extra={
            "incident_id": facts.incident_id,
            "source": source.value,
            "why": why,
            "audio": bool(audio_key),
        },
    )
    return {"brief_text": text, "brief_source": source.value, "audio_key": audio_key}


@logger.inject_lambda_context(log_event=False)
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    if event.get("warmup"):
        return {"status": "WARM"}
    return run(event)
