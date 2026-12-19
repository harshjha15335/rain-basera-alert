"""DispatchBriefFn: the validator, the TEMPLATE_HI fallback, Bedrock and Polly (all stubbed).

The "model outputs" below are written for these tests to hit each validator rule. They are not
real Nova Lite responses. Bedrock and Polly are botocore Stubbers; S3 and DynamoDB are moto.
"""

from __future__ import annotations

import io
import json

import pytest
from botocore.exceptions import ReadTimeoutError
from botocore.response import StreamingBody
from botocore.stub import ANY, Stubber

from rb_shared import aws
from rb_shared import templates_hi as T

from .conftest import ROOT, ApiSpy, load_handler

EXAMPLE = json.loads(
    (ROOT / "contracts" / "examples" / "dispatch_input.example.json").read_text(encoding="utf-8")
)
GOOD = "मध्य दिल्ली के सभी 3 रैन बसेरे भर चुके हैं। आज रात न्यूनतम तापमान 3.4°C है और शीतलहर है। कृपया कंबल लेकर तुरंत पहुँचें।"


def _event(**over) -> dict:
    event = {k: EXAMPLE[k] for k in ("incident_id", "zone_id", "zone_name_hi", "imd", "shelters")}
    event["demo_mode"] = EXAMPLE["cfg"]["demo_mode"]
    event.update(over)
    return event


@pytest.fixture
def db():
    return load_handler("dispatch_brief.app")


@pytest.fixture
def facts(db):
    return db.BriefFacts.from_event(_event())


# --------------------------------------------------------------------------- validator


def test_good_brief_passes(db, facts):
    assert db.validate_brief(GOOD, facts) == []


def test_devanagari_digits_count(db, facts):
    text = GOOD.replace("3.4", "३.४").replace("सभी 3", "सभी ३")
    assert db.validate_brief(text, facts) == []


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        (None, "empty"),
        ("   ", "empty"),
        (GOOD.replace("मध्य दिल्ली", "दिल्ली"), "zone name missing"),
        (GOOD.replace("3.4°C", "बहुत कम"), "temperature 3.4 missing"),
        (GOOD.replace("3.4", "3"), "temperature 3.4 missing"),
        (GOOD.replace("3.4", "4.3"), "temperature 3.4 missing"),
        (GOOD.replace("सभी 3", "सभी"), "shelter count 3 missing"),
        (GOOD.replace("सभी 3", "सभी तीन"), "shelter count 3 missing"),
        (GOOD + " 50 कंबल साथ लाएँ।", "numbers not in the facts: ['50']"),
        (GOOD + " रात 2 बजे तक पहुँचें।", "numbers not in the facts: ['2']"),
        (GOOD.replace("3.4°C", "-3.4°C"), "numbers not in the facts: ['-3.4']"),
        (GOOD + " कृपया जल्दी करें।" * 30, "too long"),
        (
            "All 3 shelters in मध्य दिल्ली are full, minimum 3.4°C tonight, please bring blankets now.",
            "not Hindi",
        ),
    ],
)
def test_validator_rejects(db, facts, text, reason):
    assert any(p.startswith(reason) for p in db.validate_brief(text, facts)), db.validate_brief(text, facts)


def test_normal_and_departure_may_be_quoted(db, facts):
    text = GOOD + " यह सामान्य 7.9°C से 4.5 डिग्री कम है।"
    assert db.validate_brief(text, facts) == []


def test_demo_drill_must_say_so(db):
    demo = db.BriefFacts.from_event(_event(demo_mode=True))
    assert "demo drill not marked" in db.validate_brief(GOOD, demo)
    assert db.validate_brief("डेमो अभ्यास: " + GOOD, demo) == []


def test_demo_forced_basis_counts_as_demo(db):
    imd = {**EXAMPLE["imd"], "level": "SEVERE", "basis": "DEMO_FORCED"}
    assert db.BriefFacts.from_event(_event(imd=imd)).demo


def test_shelter_count_is_the_number_of_shelters(db, facts):
    assert (facts.shelter_count, facts.total_free_beds, facts.tmin_text) == (3, 0, "3.4")


# --------------------------------------------------------------------------- TEMPLATE_HI


@pytest.mark.parametrize("level", ["COLD_WAVE", "SEVERE", "NORMAL"])
@pytest.mark.parametrize("demo", [False, True])
@pytest.mark.parametrize("tmin", [3.4, 10.0, -0.5, 4.0])
def test_template_always_passes_its_own_validator(db, level, demo, tmin):
    imd = {**EXAMPLE["imd"], "level": level, "tmin_c": tmin}
    facts = db.BriefFacts.from_event(_event(imd=imd, demo_mode=demo))
    assert db.validate_brief(db.template_brief(facts), facts) == []


def test_template_text(db, facts):
    assert db.template_brief(facts) == T.TEMPLATE_HI.format(
        zone="मध्य दिल्ली", count=3, tmin="3.4", level="शीतलहर"
    )


# --------------------------------------------------------------------------- handler


def _converse_response(text: str) -> dict:
    return {
        "output": {"message": {"role": "assistant", "content": [{"text": text}]}},
        "stopReason": "end_turn",
        "usage": {"inputTokens": 100, "outputTokens": 50, "totalTokens": 150},
        "metrics": {"latencyMs": 900},
    }


def _audio(data: bytes = b"ID3-test-mp3") -> dict:
    return {"AudioStream": StreamingBody(io.BytesIO(data), len(data)), "ContentType": "audio/mpeg"}


@pytest.fixture
def bedrock():
    client = aws.bedrock()
    spy = ApiSpy(client)
    with Stubber(client) as stub:
        yield stub, spy


@pytest.fixture
def polly():
    client = aws.polly()
    spy = ApiSpy(client)
    with Stubber(client) as stub:
        yield stub, spy


def _speak_ok(stub, voice="Kajal", engine="neural"):
    stub.add_response(
        "synthesize_speech",
        _audio(),
        {"Text": ANY, "OutputFormat": "mp3", "VoiceId": voice, "Engine": engine, "LanguageCode": "hi-IN"},
    )


def _metrics(capsys) -> list[str]:
    names = []
    for line in capsys.readouterr().out.splitlines():
        try:
            doc = json.loads(line)
        except ValueError:
            continue
        for d in doc.get("_aws", {}).get("CloudWatchMetrics", []):
            names += [m["Name"] for m in d["Metrics"]]
    return names


@pytest.fixture
def incident(stack):
    stack.incidents.put_item(Item={"incident_id": EXAMPLE["incident_id"], "status": "OPEN"})


def test_bedrock_brief_is_used_when_valid(stack, db, ctx, bedrock, polly, incident, capsys):
    stub, spy = bedrock
    stub.add_response(
        "converse",
        _converse_response(GOOD),
        {
            "modelId": "apac.amazon.nova-lite-v1:0",
            "system": ANY,
            "messages": ANY,
            "inferenceConfig": {"maxTokens": 300, "temperature": 0.2},
        },
    )
    _speak_ok(polly[0])
    out = db.handler(_event(), ctx)
    assert out == {
        "brief_text": GOOD,
        "brief_source": "BEDROCK",
        "audio_key": "audio/DL-CENTRAL_2026-12-19.mp3",
    }
    prompt = spy.calls[0][1]["messages"][0]["content"][0]["text"]
    assert "मध्य दिल्ली" in prompt and '"3.4"' in prompt  # facts go in as JSON
    obj = stack.session.client("s3").get_object(Bucket="rb-media-test", Key=out["audio_key"])
    assert obj["Body"].read() == b"ID3-test-mp3" and obj["ContentType"] == "audio/mpeg"
    item = stack.incidents.get_item(Key={"incident_id": EXAMPLE["incident_id"]})["Item"]
    assert (item["brief_source"], item["audio_key"]) == ("BEDROCK", out["audio_key"])
    assert "°C" not in polly[1].calls[0][1]["Text"]  # read aloud as डिग्री सेल्सियस
    assert "BriefFallbackUsed" not in _metrics(capsys)


@pytest.mark.parametrize(
    "bad",
    [GOOD.replace("3.4", "2.1"), GOOD + " 100 लोग बाहर हैं।", "Shelters are full.", ""],
    ids=["wrong-temp", "invented-number", "english", "empty"],
)
def test_rejected_bedrock_output_falls_back_to_template(
    stack, db, ctx, bedrock, polly, incident, capsys, bad
):
    bedrock[0].add_response("converse", _converse_response(bad), None)
    _speak_ok(polly[0])
    out = db.handler(_event(), ctx)
    assert out["brief_source"] == "TEMPLATE"
    assert out["brief_text"] == db.template_brief(db.BriefFacts.from_event(_event()))
    assert "BriefFallbackUsed" in _metrics(capsys)


def test_bedrock_error_falls_back(stack, db, ctx, bedrock, polly, incident, capsys):
    bedrock[0].add_client_error("converse", service_error_code="AccessDeniedException", http_status_code=403)
    _speak_ok(polly[0])
    assert db.handler(_event(), ctx)["brief_source"] == "TEMPLATE"
    assert "BriefFallbackUsed" in _metrics(capsys)


def test_bedrock_timeout_falls_back(stack, db, ctx, polly, incident, monkeypatch, capsys):
    def slow(facts):
        raise ReadTimeoutError(endpoint_url="https://bedrock-runtime.ap-south-1.amazonaws.com")

    monkeypatch.setattr(db, "ask_bedrock", slow)
    _speak_ok(polly[0])
    assert db.handler(_event(), ctx)["brief_source"] == "TEMPLATE"
    assert "BriefFallbackUsed" in _metrics(capsys)


def test_force_fallback_env_skips_bedrock(stack, db, ctx, bedrock, polly, incident, monkeypatch, capsys):
    monkeypatch.setenv("FORCE_BRIEF_FALLBACK", "true")
    _speak_ok(polly[0])
    assert db.handler(_event(), ctx)["brief_source"] == "TEMPLATE"
    assert bedrock[1].calls == []
    assert "BriefFallbackUsed" in _metrics(capsys)


def test_kill_switch_skips_bedrock(stack, db, ctx, bedrock, polly, incident, capsys):
    stack.put_param("kill_switch", "on")
    _speak_ok(polly[0])
    assert db.handler(_event(), ctx)["brief_source"] == "TEMPLATE"
    assert bedrock[1].calls == []


def test_unreadable_kill_switch_also_skips_bedrock(stack, db, ctx, bedrock, polly, incident):
    stack.session.client("ssm").delete_parameter(Name="/rainbasera/kill_switch")
    from aws_lambda_powertools.utilities import parameters

    parameters.clear_caches()
    _speak_ok(polly[0])
    assert db.handler(_event(), ctx)["brief_source"] == "TEMPLATE"
    assert bedrock[1].calls == []


def test_polly_falls_back_to_aditi_standard(stack, db, ctx, polly, incident, monkeypatch):
    monkeypatch.setenv("FORCE_BRIEF_FALLBACK", "true")
    stub, spy = polly
    stub.add_client_error("synthesize_speech", service_error_code="ValidationException", http_status_code=400)
    _speak_ok(stub, voice="Aditi", engine="standard")
    assert db.handler(_event(), ctx)["audio_key"] == "audio/DL-CENTRAL_2026-12-19.mp3"
    assert [c[1]["VoiceId"] for c in spy.calls] == ["Kajal", "Aditi"]


def test_no_audio_still_returns_the_text(stack, db, ctx, polly, incident, monkeypatch):
    monkeypatch.setenv("FORCE_BRIEF_FALLBACK", "true")
    for _ in range(2):
        polly[0].add_client_error(
            "synthesize_speech", service_error_code="ServiceFailure", http_status_code=500
        )
    out = db.handler(_event(), ctx)
    assert out["audio_key"] is None and out["brief_source"] == "TEMPLATE" and out["brief_text"]


def test_missing_incident_item_does_not_fail_the_brief(stack, db, ctx, polly, monkeypatch):
    monkeypatch.setenv("FORCE_BRIEF_FALLBACK", "true")
    _speak_ok(polly[0])
    assert db.handler(_event(), ctx)["brief_source"] == "TEMPLATE"
    assert "Item" not in stack.incidents.get_item(
        Key={"incident_id": EXAMPLE["incident_id"]}
    )  # no stray item


def test_warmup(db, ctx):
    assert db.handler({"warmup": True}, ctx) == {"status": "WARM"}
