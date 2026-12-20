"""Static audit of template.yaml: blueprint section 1 resources, keys and least-privilege IAM."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]


class _CfnLoader(yaml.SafeLoader):
    """Reads CloudFormation short-form tags (!Ref, !Sub, !GetAtt ...) as {"Tag": value}."""


def _tag(loader, suffix, node):
    if isinstance(node, yaml.ScalarNode):
        value = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        value = loader.construct_mapping(node, deep=True)
    return {suffix: value}


_CfnLoader.add_multi_constructor("!", _tag)

TEXT = (ROOT / "template.yaml").read_text(encoding="utf-8")
TEMPLATE = yaml.load(TEXT, Loader=_CfnLoader)
RES = TEMPLATE["Resources"]
FUNCTIONS = {k: v for k, v in RES.items() if v["Type"] == "AWS::Serverless::Function"}
SM_NAME_SUFFIX = ":stateMachine:${AWS::StackName}-dispatch"

# The only actions allowed on Resource "*", each because the service has no narrower ARN.
# SendTask* list no resource type in the Service Authorization Reference: scoped to the state
# machine ARN they are denied, and every button tap fails.
STAR_OK = {
    "transcribe:StartTranscriptionJob",
    "polly:SynthesizeSpeech",
    "states:SendTaskSuccess",
    "states:SendTaskFailure",
}


def _statements(fn):
    for policy in fn["Properties"].get("Policies", []):
        if isinstance(policy, dict) and "Statement" in policy:
            yield from policy["Statement"]


def _as_list(x):
    return x if isinstance(x, list) else [x]


def test_six_functions_with_handlers_in_src_plus_the_optional_board():
    board = FUNCTIONS["BoardFn"]
    assert board["Condition"] == "UseApiHosting"
    assert board["Properties"]["CodeUri"] == "web/" and board["Properties"]["Handler"] == "board.handler"
    assert (ROOT / "web" / "board.py").is_file()
    expected = {
        "IngestWeatherFn": "ingest_weather.app.handler",
        "TelegramWebhookFn": "telegram_webhook.app.handler",
        "TranscribeDoneFn": "transcribe_done.app.handler",
        "DispatchBriefFn": "dispatch_brief.app.handler",
        "NotifyVolunteerFn": "notify_volunteer.app.handler",
        "StatusFn": "status_api.app.handler",
    }
    assert {k: v["Properties"]["Handler"] for k, v in FUNCTIONS.items() if k != "BoardFn"} == expected
    for handler in expected.values():
        assert (ROOT / "src" / handler.split(".")[0]).is_dir(), handler


def test_no_shared_layer_and_globals():
    g = TEMPLATE["Globals"]["Function"]
    assert g["CodeUri"] == "src/" and g["Runtime"] == "python3.12" and g["Architectures"] == ["arm64"]
    assert g["Tracing"] == "Active"
    assert not [k for k, v in RES.items() if v["Type"] == "AWS::Serverless::LayerVersion"]
    assert not any("Layers" in f["Properties"] for f in FUNCTIONS.values())


def test_every_function_logs_to_a_7_day_group():
    for name, fn in FUNCTIONS.items():
        group = fn["Properties"]["LoggingConfig"]["LogGroup"]["Ref"]
        assert RES[group]["Properties"]["RetentionInDays"] == 7, name


def test_no_wildcard_actions_and_star_resources_only_where_unavoidable():
    for name, fn in FUNCTIONS.items():
        for st in _statements(fn):
            actions = _as_list(st["Action"])
            assert all(a != "*" and not a.endswith(":*") for a in actions), (name, actions)
            if "*" in _as_list(st["Resource"]):
                assert set(actions) <= STAR_OK, (name, actions)


def test_bedrock_allows_exactly_the_profile_and_model():
    (st,) = [s for s in _statements(FUNCTIONS["DispatchBriefFn"]) if s["Action"] == "bedrock:InvokeModel"]
    arns = [r["Sub"] for r in st["Resource"]]
    assert arns == [
        "arn:${AWS::Partition}:bedrock:${AWS::Region}:${AWS::AccountId}:inference-profile/apac.amazon.nova-lite-v1:0",
        "arn:${AWS::Partition}:bedrock:*::foundation-model/amazon.nova-lite-v1:0",
    ]
    env = FUNCTIONS["DispatchBriefFn"]["Properties"]["Environment"]["Variables"]
    assert env["BEDROCK_MODEL_ID"] == "apac.amazon.nova-lite-v1:0"


def test_webhook_can_feed_transcribe_but_nothing_else_in_s3():
    resources = {
        r["Sub"].split("/", 1)[1]: _as_list(s["Action"])
        for s in _statements(FUNCTIONS["TelegramWebhookFn"])
        for r in _as_list(s["Resource"])
        if isinstance(r, dict) and "MediaBucket.Arn" in r.get("Sub", "")
    }
    assert resources == {"voice/*": ["s3:PutObject", "s3:GetObject"], "transcripts/*": ["s3:PutObject"]}


def test_state_machine_arn_is_built_not_referenced():
    """Functions must not !Ref the state machine (dependency cycle); they !Sub its fixed name."""
    sm = RES["DispatchStateMachine"]["Properties"]
    assert sm["Name"] == {"Sub": "${AWS::StackName}-dispatch"} and sm["Type"] == "STANDARD"
    starts = [s for s in _statements(FUNCTIONS["IngestWeatherFn"]) if s["Action"] == "states:StartExecution"]
    assert [st["Resource"]["Sub"] for st in starts] == [
        "arn:${AWS::Partition}:states:${AWS::Region}:${AWS::AccountId}" + SM_NAME_SUFFIX
    ]
    assert "DispatchStateMachine" not in str(FUNCTIONS)


def test_task_token_calls_are_not_scoped_to_an_arn():
    """SendTask* have no resource type; a stateMachine ARN never matches, so taps would be denied."""
    for name, wanted in (
        ("TelegramWebhookFn", {"states:SendTaskSuccess", "states:SendTaskFailure"}),
        ("NotifyVolunteerFn", {"states:SendTaskFailure"}),
    ):
        (st,) = [s for s in _statements(FUNCTIONS[name]) if str(s["Action"]).count("states:SendTask")]
        assert set(_as_list(st["Action"])) == wanted and st["Resource"] == "*", name


def test_state_machine_logging_hides_execution_data():
    logging = RES["DispatchStateMachine"]["Properties"]["Logging"]
    assert logging["IncludeExecutionData"] is False  # task tokens and chat ids stay out of logs


def test_state_machine_role_can_deliver_logs():
    """Without these, CreateStateMachine fails: "not authorized to access the Log Destination"."""
    statements = list(_statements(RES["DispatchStateMachine"]))
    (st,) = [s for s in statements if "*" in _as_list(s["Resource"])]
    assert set(st["Action"]) == {
        "logs:CreateLogDelivery",
        "logs:GetLogDelivery",
        "logs:UpdateLogDelivery",
        "logs:DeleteLogDelivery",
        "logs:ListLogDeliveries",
        "logs:PutResourcePolicy",
        "logs:DescribeResourcePolicies",
        "logs:DescribeLogGroups",
    }


def test_webhook_cost_cap_and_routes():
    hook = FUNCTIONS["TelegramWebhookFn"]["Properties"]
    # No reservation: new accounts have a Lambda limit of 10, all of which must stay unreserved.
    assert "ReservedConcurrentExecutions" not in hook
    throttle = RES["Api"]["Properties"]["DefaultRouteSettings"]
    assert (throttle["ThrottlingRateLimit"], throttle["ThrottlingBurstLimit"]) == (10, 20)
    assert hook["Events"]["Webhook"]["Properties"]["Path"] == "/tg/webhook"
    status = FUNCTIONS["StatusFn"]["Properties"]["Events"]["Status"]["Properties"]
    assert (status["Path"], status["Method"]) == ("/api/status", "GET")


def test_schedule_and_transcribe_rule():
    sched = FUNCTIONS["IngestWeatherFn"]["Properties"]["Events"]["Every30Min"]
    assert sched["Type"] == "ScheduleV2"
    assert sched["Properties"] == {
        "ScheduleExpression": "rate(30 minutes)",
        "ScheduleExpressionTimezone": "Asia/Kolkata",
    }
    rule = FUNCTIONS["TranscribeDoneFn"]["Properties"]["Events"]["JobStateChange"]["Properties"]["Pattern"]
    assert rule["detail-type"] == ["Transcribe Job State Change"]
    assert rule["detail"]["TranscriptionJobStatus"] == ["COMPLETED", "FAILED"]


@pytest.mark.parametrize(
    "table,hash_key,range_key,gsi,ttl",
    [
        ("ShelterStatusTable", "shelter_id", None, ("ByZone", "zone_id", "shelter_id"), None),
        ("IncidentsTable", "incident_id", None, ("ByStatus", "status", "updated_at"), "expires_at"),
        ("WeatherReadingsTable", "station", "fetched_at", None, "expires_at"),
        ("IdempotencyTable", "id", None, None, "expiration"),
    ],
)
def test_tables_match_the_blueprint(table, hash_key, range_key, gsi, ttl):
    p = RES[table]["Properties"]
    assert p["BillingMode"] == "PAY_PER_REQUEST"
    keys = {k["KeyType"]: k["AttributeName"] for k in p["KeySchema"]}
    assert keys.get("HASH") == hash_key and keys.get("RANGE") == range_key
    if gsi:
        (index,) = p["GlobalSecondaryIndexes"]
        idx_keys = {k["KeyType"]: k["AttributeName"] for k in index["KeySchema"]}
        assert (index["IndexName"], idx_keys["HASH"], idx_keys["RANGE"]) == gsi
        assert index["Projection"] == {"ProjectionType": "ALL"}
    else:
        assert "GlobalSecondaryIndexes" not in p
    assert (p.get("TimeToLiveSpecification") or {}).get("AttributeName") == ttl


def test_buckets_are_private_and_voice_expires():
    for name in ("MediaBucket", "WebBucket"):
        block = RES[name]["Properties"]["PublicAccessBlockConfiguration"]
        assert all(block.values()), name
    rules = {
        r["Prefix"]: r["ExpirationInDays"]
        for r in RES["MediaBucket"]["Properties"]["LifecycleConfiguration"]["Rules"]
    }
    assert rules["voice/"] == 7


def test_cloudfront_never_caches_the_api():
    cfg = RES["WebDistribution"]["Properties"]["DistributionConfig"]
    (api,) = cfg["CacheBehaviors"]
    assert api["PathPattern"] == "/api/*"
    assert api["CachePolicyId"] == "4135ea2d-6df8-44a3-9df3-4b5a84be39ad"  # Managed-CachingDisabled
    assert api["OriginRequestPolicyId"] == "b689b0a8-53d0-40ab-baf2-68738e2966ac"  # AllViewerExceptHostHeader
    assert cfg["DefaultCacheBehavior"]["CachePolicyId"] == "658327ea-f89d-4fab-a63d-7e88639e58f6"
    (web,) = [o for o in cfg["Origins"] if o["Id"] == "web"]
    assert "OriginAccessControlId" in web


def test_web_hosting_switch_is_all_or_nothing():
    """WebHosting=cloudfront builds the bucket + CloudFront path; api builds only BoardFn. Never both."""
    param = TEMPLATE["Parameters"]["WebHosting"]
    assert param["AllowedValues"] == ["cloudfront", "api"] and param["Default"] == "cloudfront"
    cf_only = {"WebBucket", "WebBucketPolicy", "WebOAC", "WebDistribution"}
    assert {k for k, v in RES.items() if v.get("Condition") == "UseCloudFront"} == cf_only
    assert {k for k, v in RES.items() if v.get("Condition") == "UseApiHosting"} == {"BoardFn", "BoardLogs"}
    outputs = TEMPLATE["Outputs"]
    assert outputs["DistributionId"]["Condition"] == outputs["WebBucketName"]["Condition"] == "UseCloudFront"
    assert "If" in outputs["WebUrl"]["Value"]
    events = FUNCTIONS["BoardFn"]["Properties"]["Events"].values()
    assert sorted(e["Properties"]["Path"] for e in events) == [
        "/",
        "/app.js",
        "/favicon.svg",
        "/index.html",
        "/styles.css",
    ]
    assert "Policies" not in FUNCTIONS["BoardFn"]["Properties"]


def test_ssm_params_budget_and_alarms():
    names = {v["Properties"]["Name"] for v in RES.values() if v["Type"] == "AWS::SSM::Parameter"}
    assert names == {"/rainbasera/demo_mode", "/rainbasera/kill_switch", "/rainbasera/zones"}
    budget = RES["MonthlyBudget"]["Properties"]
    assert budget["Budget"]["BudgetLimit"] == {"Amount": 10, "Unit": "USD"}
    assert budget["NotificationsWithSubscribers"][0]["Notification"]["Threshold"] == 80
    assert RES["SfnFailAlarm"]["Properties"]["MetricName"] == "ExecutionsFailed"
    assert RES["WebhookErrorAlarm"]["Properties"]["Threshold"] == 3


def test_outputs_the_scripts_need():
    assert {
        "ApiUrl",
        "WebUrl",
        "StateMachineArn",
        "DistributionId",
        "WebBucketName",
        "ShelterStatusTableName",
        "IncidentsTableName",
        "IngestWeatherFnName",
        "DispatchBriefFnName",
        "NotifyVolunteerFnName",
        "TranscribeDoneFnName",
    } <= set(TEMPLATE["Outputs"])


def test_no_secrets_or_emails_in_template():
    assert not re.search(r"[0-9]{8,10}:[A-Za-z0-9_-]{35}", TEXT)
    assert not re.search(r"[\w.+-]+@[\w-]+\.[a-z]{2,}", TEXT)  # the budget email is a deploy-time parameter
