# Rain Basera Alert engineering blueprint

Dec 19, 2026 · @Harsh

Cold-Night Shelter Tripwire for WeMakeDevs × AWS Winter Hacks. Deploy with SAM to ap-south-1 (Mumbai). Submissions close Sun 20 Dec, 11:59 PM IST.

## Verified constraints (checked 19 Dec)

Everything runs in ap-south-1, so no fallback to us-east-1 is needed. Four design decisions follow from these facts, and they’re marked ⚠ below.

| Area | Fact | Design consequence |
| --- | --- | --- |
| Bedrock | Nova Lite can be called from ap-south-1 through the APAC profile `apac.amazon.nova-lite-v1:0`, which routes to Tokyo, Seoul, Osaka, Mumbai, Singapore and Sydney ([model card](https://docs.aws.eu/bedrock/latest/userguide/model-card-amazon-nova-lite.html)). Nova 2 Lite is available via `global.amazon.nova-2-lite-v1:0` ([inference profiles](https://docs.aws.amazon.com/bedrock/latest/userguide/inference-profiles-support)). | Use `modelId="apac.amazon.nova-lite-v1:0"` with `bedrock-runtime.converse`. IAM must allow **both** the inference-profile ARN and the foundation-model ARN in every destination Region (`arn:aws:bedrock:*::foundation-model/amazon.nova-lite-v1:0`). |
| Transcribe | `hi-IN` is supported for batch and streaming ([languages](https://docs.aws.amazon.com/transcribe/latest/dg/supported-languages.md)). Ogg Opus is an accepted media format ([input](https://docs.aws.amazon.com/transcribe/latest/dg/input.html)). | Telegram voice notes are OGG/Opus, so pass them to `start_transcription_job(MediaFormat="ogg")` with **no ffmpeg conversion**. |
| Polly | Hindi voices are Aditi (standard) and Kajal (neural), and both are fully bilingual Hindi / Indian English ([voices](https://docs.aws.amazon.com/polly/latest/dg/available-voices.html), [bilingual](https://docs.aws.amazon.com/en_en/polly/latest/dg/bilingual-voices.html)). | Use `VoiceId="Kajal", Engine="neural", LanguageCode="hi-IN"`. ⚠ I didn’t confirm that neural voices are available in ap-south-1, so code a fallback to `Aditi` + `Engine="standard"` on any `ClientError`. |
| Telegram | `setWebhook` accepts a `secret_token` that is echoed in the `X-Telegram-Bot-Api-Secret-Token` header on every request ([setWebhook](https://core.telegram.org/bots/api/methods/setwebhook.md)). There is no payload signature. A downloaded file link lasts at least 1 hour, and files are capped at 20 MB. | Reject any request whose header doesn’t match the SSM secret (constant-time compare). Return 200 fast, because Telegram retries anything that isn’t 200. ⚠ `callback_data` is capped at 64 bytes (from my knowledge of the Bot API, not re-checked today), so task tokens **cannot** go in the button. Store them in DynamoDB. |
| IMD rule | A cold wave is considered when the minimum drops to 10°C or less in the plains. Departure from normal of −4.5 to −6.4°C is a cold wave and ≤ −6.4°C is severe. For plains stations, an actual minimum ≤ 4°C is a cold wave and ≤ 2°C is severe ([IMD FAQ](https://internal.imd.gov.in/section/nhac/dynamic/faq.pdf)). | `imd_rule.py` implements exactly this. ⚠ IMD *declares* cold waves using further spatial and time conditions, so label the badge “single-point approximation, not an official IMD declaration”. |
| “Normal” temperature | Open-Meteo gives forecast minimums but no climatological normal. | ⚠ Run `scripts/build_normals.py` once: take the Open-Meteo historical archive (ERA5) for Delhi, 1991–2020, and compute the mean daily minimum per calendar day over a ±7-day window, saved to `src/shared/normals_delhi.json`. Label it **DERIVED (ERA5)**, not IMD station normal. |
| Rules | Public repo. Pre-existing projects don’t qualify, and a repo history that doesn’t match the event dates disqualifies the team. AI tools are allowed but must be listed in the writeup. Video on YouTube, public or unlisted, under 3 minutes, checked in a signed-out browser. The video must **show** AWS; naming it in the writeup alone is not enough ([rules](https://www.wemakedevs.org/aws/rules)). | Commit early and often from today. Put an “AI tools used” section in the writeup. Spend 30–45 seconds of the video on console proof. |
| Judging | Criteria, in order: idea and impact, built on AWS, design and usability, execution (“Does it work?”), demo video ([event page](https://www.wemakedevs.org/aws/winter)). | Working end-to-end beats extra features. Cut scope before you cut the demo. |

## 1. System architecture and data flow

There are three ways in: a schedule (weather), a webhook (Telegram) and an event (Transcribe finished). There is one loop out, a Step Functions dispatch. The only code that decides whether to alert is `imd_rule.py` plus the zone bed check. Bedrock only writes the wording.

```
                         ┌──────────────── ap-south-1 (Mumbai) ───────────────────────────────┐
 Open-Meteo API          │                                                                    │
 (forecast, LIVE) ◀──HTTPS── IngestWeatherFn ◀── EventBridge Scheduler (rate 30 min)          │
                         │      │  imd_rule.classify(tmin, normal) → NORMAL|COLD_WAVE|SEVERE    │
                         │      │  zone_check(ShelterStatus GSI ByZone) → TRIP?               │
                         │      ├──▶ WeatherReadingsTable (latest reading, TTL 7d)            │
                         │      └──▶ IncidentsTable.put(IF NOT EXISTS zone#night)            │
                         │              └──▶ states:StartExecution ──┐                        │
                         │                                           ▼                        │
 Telegram (shelter staff │   HttpApi POST /tg/webhook          DispatchStateMachine            │
  Hindi voice note,      │   (secret header checked)           (dispatch.asl.json)             │
  volunteer buttons) ──────▶ TelegramWebhookFn                   GenerateBrief ─▶ DispatchBriefFn ─┐
         ▲               │     │ voice: getFile → S3 voice/      │                  ├▶ Bedrock  │
         │               │     │   → transcribe.StartJob(hi-IN)  │                  │ Nova Lite│
         │               │     │ button: DDB conditional update  │                  │ (APAC)   │
         │               │     │   → states:SendTaskSuccess ──────▶│                  └▶ Polly    │
         │               │     │                                 │                     Kajal  │
         │               │  S3 media bucket ── transcripts/ ──┐   │ AwaitAck (taskToken) │──▶ S3 audio/
         │               │                                     │   │  V1 → V2 → V3 on timeout   │
         │               │  EventBridge rule:                 ▼   │ AwaitDelivered (taskToken)  │
         │               │  "Transcribe Job State Change" ▶ TranscribeDoneFn               │
         │               │     parse_beds.py (deterministic) → confirm buttons → ShelterStatus│
         └──sendMessage/sendAudio── NotifyVolunteerFn ◀── (lambda:invoke.waitForTaskToken)       │
                         │                                                                    │
 Browser ── CloudFront ──┬▶ S3 web bucket (OAC)  index.html, app.js                         │
                         │└▶ /api/* → HttpApi GET /status → StatusFn (read-only)            │
                         │                                                                    │
                         │ SSM Parameter Store: /rainbasera/* (bot token = SecureString)      │
                         │ CloudWatch Logs + X-Ray (Powertools) · Alarms · AWS Budgets         │
                         └─────────────────────────────────────────────────────────────────┘
```

**Flow, step by step**

1. **Weather (LIVE).** Every 30 minutes, Scheduler invokes `IngestWeatherFn`. It calls `GET https://api.open-meteo.com/v1/forecast?latitude=28.58&longitude=77.21&daily=temperature_2m_min&timezone=Asia/Kolkata&forecast_days=2` and takes **tonight's** forecast minimum. It looks up the DERIVED normal and runs `imd_rule.classify()`.
2. **Tripwire (code decides).** For each zone, the function queries `ShelterStatusTable` (GSI `ByZone`). A zone **trips** only if all three hold: the level is `COLD_WAVE` or `SEVERE`, or tmin ≤ 10°C with the `PRE_ALERT` flag on; every shelter in the zone is **fresh** (reported ≤ 6 h ago); and the zone's total `free_beds` is 0. A stale shelter does **not** count as full. Instead it triggers a "please re-report" nudge to that shelter's staff.
3. **Dedupe.** `incident_id = "{zone_id}#{night_date}"`, written with `ConditionExpression=attribute_not_exists(incident_id)`, so each zone gets at most one incident per night. The state machine starts only if the put succeeds.
4. **Voice report (SIMULATED shelter data).** Staff send a Hindi voice note. `TelegramWebhookFn` checks the secret header, calls `getFile`, downloads the OGG, saves it to `s3://media/voice/{chat_id}/{update_id}.ogg`, starts `TranscriptionJobName=tg-{update_id}` with OutputBucketName=\<media bucket> and OutputKey=transcripts/tg-{update\_id}.json (so the transcript lands in your bucket at a known key, not in a service-managed one), and returns 200 within about 1 s.
5. **Transcript.** An EventBridge rule (`source: aws.transcribe`, `detail-type: Transcribe Job State Change`, status COMPLETED or FAILED) invokes `TranscribeDoneFn`. It reads the transcript JSON and runs deterministic `parse_beds()` (Devanagari digits, Hindi number words, phrases like "कोई जगह नहीं" for zero). It then asks the staff member to confirm with buttons "✅ सही: 0 बेड" / "✏️ बदलें". Only a confirmed count updates `ShelterStatusTable`. If transcription fails, staff get quick buttons for 0 / 1–5 / 6+.
6. **Brief (AI words).** `DispatchBriefFn` sends Nova Lite the incident facts as JSON and asks for 3 Hindi sentences of at most 60 words. A validator checks that the output contains the zone name, the temperature and the shelter count. If it doesn't, or Bedrock errors or takes more than 8 s, the function uses `TEMPLATE_HI` and sets `brief_source=TEMPLATE`. Polly turns the brief into an MP3 at `s3://media/audio/{incident}.mp3`.
7. **Ack loop.** Step Functions invokes `NotifyVolunteerFn` with `.waitForTaskToken`. The function stores the token in the incident item and sends the volunteer the text, the audio and buttons "🚶 On my way" (`a|{incident_id}|{attempt}`) and "❌ Can't" (`n|{incident_id}|{attempt}`). Timeout is `TimeoutSecondsPath: $.cfg.ackTimeoutSeconds`: 600 normally, 15 in demo mode. On `States.Timeout`, or on "Can't", it moves to the next volunteer. After 3 failures the incident becomes `ESCALATED_UNCLAIMED` and the coordinator is alerted.
8. **Close-out.** After the ack, `AwaitDelivered` waits for a second token ("📦 Delivered" button). The incident becomes `DELIVERED` only when that button is pressed. A timeout (2 h, or 45 s in demo mode) gives `DELIVERY_OVERDUE`.
9. **Board.** The browser loads the static site from CloudFront and polls `/api/status` every 10 s. CloudFront forwards `/api/*` to the HttpApi with caching disabled, so there is no stale status.

### State machine (`statemachine/dispatch.asl.json`, JSONPath)

| State | Type | Does | Next / on error |
| --- | --- | --- | --- |
| `InitConfig` | Pass | Sets `$.attempt=0` and copies `$.cfg` (volunteers, timeouts) from the input | `GenerateBrief` |
| `GenerateBrief` | Task `arn:aws:states:::lambda:invoke` | DispatchBriefFn returns `{brief_text, brief_source, audio_key}` | Retry `Lambda.ServiceException`, `Lambda.TooManyRequestsException` (2×, backoff 2). Catch `States.ALL` → `UseStaticBrief` |
| `UseStaticBrief` | Pass | Hardcoded Hindi brief, `brief_source=STATIC_SFN` | `MarkDispatching` |
| `MarkDispatching` | Task `arn:aws:states:::dynamodb:updateItem` | `status=DISPATCHING` | `PickVolunteer` |
| `PickVolunteer` | Pass | `$.vol = States.ArrayGetItem($.cfg.volunteers, $.attempt)` | `AwaitAck` |
| `AwaitAck` | Task `arn:aws:states:::lambda:invoke.waitForTaskToken` | NotifyVolunteerFn (`stage=ACK`) | Catch `States.Timeout`, `Declined` → `NextVolunteer`. Success → `MarkAcked` |
| `NextVolunteer` | Pass | `$.attempt = States.MathAdd($.attempt, 1)` | `HaveMoreVolunteers` |
| `HaveMoreVolunteers` | Choice | `$.attempt < 3` | → `PickVolunteer`, else `MarkUnclaimed` |
| `MarkUnclaimed` | Task dynamodb:updateItem | `status=ESCALATED_UNCLAIMED` | `AlertCoordinator` |
| `AlertCoordinator` | Task lambda:invoke | NotifyVolunteerFn (`stage=COORDINATOR`, no token) | `Done` |
| `MarkAcked` | Task dynamodb:updateItem | `status=ACKED`, `acked_by`, `acked_at` | `AwaitDelivered` |
| `AwaitDelivered` | Task lambda:invoke.waitForTaskToken | NotifyVolunteerFn (`stage=DELIVER`), `TimeoutSecondsPath: $.cfg.deliverTimeoutSeconds` | Catch `States.Timeout` → `MarkOverdue`. Success → `MarkDelivered` |
| `MarkDelivered` / `MarkOverdue` | Task dynamodb:updateItem | Final status | `Done` |
| `Done` | Succeed |  |  |

"❌ Can't" calls `send_task_failure(error="Declined")`, so it takes the same escalation path as a timeout, only immediately.

### IAM, least privilege per function

Each function gets its own role through SAM policy templates plus inline `Statement`s. `${...}` means a `!Sub`/`!GetAtt` ARN. No `*` resources, except Bedrock's foundation-model ARN, which has to span the APAC destination Regions, and X-Ray, which needs `*`.

| Function | Allowed actions → resources |
| --- | --- |
| `IngestWeatherFn` | `ssm:GetParameter`/`GetParametersByPath` → `parameter/rainbasera/*`; `dynamodb:PutItem` → WeatherReadings; `dynamodb:Query` → ShelterStatus + `/index/ByZone`; `dynamodb:PutItem` → Incidents; `states:StartExecution` → DispatchStateMachine. Telegram send for the stale nudge uses SSM for the token. |
| `TelegramWebhookFn` | `ssm:GetParameter` → `/rainbasera/telegram/*` (SecureString; the AWS-managed `aws/ssm` key needs no extra KMS grant, a customer key would need `kms:Decrypt`); `s3:PutObject` → `media/voice/*`, plus s3:GetObject → media/voice/\* and s3:PutObject → media/transcripts/\* (Transcribe reads the input and writes the output with the caller's permissions, so this role needs both); `transcribe:StartTranscriptionJob` (resource `*`; Transcribe has no job-level ARN scoping at start); `dynamodb:GetItem`/`UpdateItem` → Incidents; `dynamodb:PutItem`/`GetItem`/`UpdateItem`/`DeleteItem` → IdempotencyTable; `states:SendTaskSuccess`/`SendTaskFailure` → DispatchStateMachine |
| `TranscribeDoneFn` | `transcribe:GetTranscriptionJob`; `s3:GetObject` → `media/transcripts/*`; `dynamodb:UpdateItem` → ShelterStatus; `ssm:GetParameter` → `/rainbasera/telegram/*` |
| `DispatchBriefFn` | `bedrock:InvokeModel` → `inference-profile/apac.amazon.nova-lite-v1:0` + `arn:aws:bedrock:*::foundation-model/amazon.nova-lite-v1:0`; `polly:SynthesizeSpeech` (resource `*`; Polly lexicon ARNs only apply to lexicons); `s3:PutObject` → `media/audio/*`; `dynamodb:UpdateItem` → Incidents; `ssm:GetParameter` → `/rainbasera/kill_switch` |
| `NotifyVolunteerFn` | `dynamodb:UpdateItem` → Incidents (to store tokens); `s3:GetObject` → `media/audio/*`; `ssm:GetParameter` → `/rainbasera/telegram/*` |
| `StatusFn` | `dynamodb:Query`/`Scan`/`GetItem` → the three data tables and their indexes, read-only |
| `DispatchStateMachine` role | `lambda:InvokeFunction` → DispatchBriefFn, NotifyVolunteerFn; `dynamodb:UpdateItem` → Incidents; X-Ray + `logs:CreateLogDelivery` etc. (SAM adds these with `Tracing` and `Logging`) |

Every function also gets `AWSXRayDaemonWriteAccess` and its own log group with 7-day retention (`AWS::Logs::LogGroup`).

### DynamoDB tables (all `PAY_PER_REQUEST`, PITR off for the hackathon)

| Table | Keys | GSI | TTL | Attributes |
| --- | --- | --- | --- | --- |
| `ShelterStatusTable` | PK `shelter_id` (S), e.g. `SH#DL-CENTRAL-03` | `ByZone`: PK `zone_id` (S), SK `shelter_id`, projection ALL | none (live state) | `name`, `zone_id`, `capacity` (N), `free_beds` (N), `reported_at` (ISO-8601 +05:30), `report_source` (`VOICE`\|`BUTTON`\|`SEED`), `data_label` = `SIMULATED`, `staff_chat_id`, `last_transcript`, `pending_count` (N, awaiting confirmation), `lat`, `lon` |
| `IncidentsTable` | PK `incident_id` (S) = `{zone_id}#{YYYY-MM-DD}` (IST night) | `ByStatus`: PK `status` (S), SK `updated_at` (S), for the board | `expires_at` (N, epoch +30 d) | `zone_id`, `night_date`, `status`, `imd_level`, `tmin_c` (N), `normal_c` (N), `departure_c` (N), `brief_text`, `brief_source` (`BEDROCK`\|`TEMPLATE`\|`STATIC_SFN`), `audio_key`, `attempt` (N), `current_volunteer`, `ack_token`, `deliver_token`, `acked_by`, `acked_at`, `delivered_at`, `execution_arn`, `demo_mode` (BOOL), `created_at`, `updated_at` |
| `WeatherReadingsTable` | PK `station` (S) = `DELHI_28.58_77.21`, SK `fetched_at` (S) | none | `expires_at` (+7 d) | `tmin_tonight_c`, `normal_c`, `departure_c`, `imd_level`, `source` = `open-meteo`, `data_label` = `LIVE`, `model_time` |
| `IdempotencyTable` (Powertools) | PK `id` (S) | none | `expiration` | Managed by `DynamoDBPersistenceLayer`, keyed on Telegram `update_id` |

The third and fourth tables are small additions to your two-table spec. Mixing weather history or idempotency records into `IncidentsTable` would break its status GSI and its TTL rules.

### SAM resources (`template.yaml`, `Transform: AWS::Serverless-2016-10-31`)

| Logical ID | Type | Notes |
| --- | --- | --- |
| `Globals.Function` |  | `Runtime: python3.12`, `Architectures: [arm64]`, `Tracing: Active`, `Timeout: 15`, `MemorySize: 256`, env `POWERTOOLS_SERVICE_NAME`, `POWERTOOLS_METRICS_NAMESPACE=RainBasera`, `LOG_LEVEL` |
| `IngestWeatherFn` | `AWS::Serverless::Function` | Event `Type: ScheduleV2` (EventBridge Scheduler), `ScheduleExpression: rate(30 minutes)`, `ScheduleExpressionTimezone: Asia/Kolkata` |
| `TelegramWebhookFn` | `AWS::Serverless::Function` | Event `Type: HttpApi`, `Path: /tg/webhook`, `Method: POST`, `ReservedConcurrentExecutions: 5` (cost cap; dropped at deploy, see decisions P5) |
| `TranscribeDoneFn` | `AWS::Serverless::Function` | Event `Type: EventBridgeRule`, pattern `{"source":["aws.transcribe"],"detail-type":["Transcribe Job State Change"],"detail":{"TranscriptionJobStatus":["COMPLETED","FAILED"]}}` |
| `DispatchBriefFn`, `NotifyVolunteerFn` | `AWS::Serverless::Function` | No events; invoked by the state machine |
| `StatusFn` | `AWS::Serverless::Function` | Event `HttpApi` `GET /status` |
| `Api` | `AWS::Serverless::HttpApi` | CORS off (same-origin through CloudFront) |
| `DispatchStateMachine` | `AWS::Serverless::StateMachine` | `DefinitionUri: statemachine/dispatch.asl.json`, `DefinitionSubstitutions` for function and table ARNs, `Type: STANDARD` (task tokens need it), `Tracing.Enabled: true`, `Policies: [LambdaInvokePolicy, DynamoDBCrudPolicy]` |
| 4 × tables | `AWS::DynamoDB::Table` | As above. `AWS::Serverless::SimpleTable` can't do GSIs or TTL |
| `MediaBucket`, `WebBucket` | `AWS::S3::Bucket` | Public access blocked. Lifecycle on `voice/` 7 d |
| `WebOAC`, `WebDistribution`, `WebBucketPolicy` | `AWS::CloudFront::OriginAccessControl`, `AWS::CloudFront::Distribution`, `AWS::S3::BucketPolicy` | Two origins: S3 (default behaviour, managed `CachingOptimized`) and the HttpApi domain for `/api/*` (managed `CachingDisabled` + `AllViewerExceptHostHeader`) |
| `ConfigParams` | `AWS::SSM::Parameter` (String) | `/rainbasera/volunteers` (JSON), `/rainbasera/demo_mode`, `/rainbasera/kill_switch`, `/rainbasera/zones` |
| `MonthlyBudget` | `AWS::Budgets::Budget` | $10 USD, 80% email alert |
| `SfnFailAlarm`, `WebhookErrorAlarm` | `AWS::CloudWatch::Alarm` | `ExecutionsFailed > 0`, `Errors > 3` per 5 min |

Secrets are created outside CloudFormation, because CloudFormation can't create `SecureString` parameters. Run `scripts/bootstrap_secrets.sh`, which calls `aws ssm put-parameter --type SecureString` for `/rainbasera/telegram/bot_token` and `/rainbasera/telegram/webhook_secret`.

### Powertools usage (every handler)

```python
from aws_lambda_powertools import Logger, Tracer, Metrics
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities import parameters
from aws_lambda_powertools.utilities.idempotency import (
    DynamoDBPersistenceLayer, IdempotencyConfig, idempotent_function)
from aws_lambda_powertools.event_handler import APIGatewayHttpResolver

logger, tracer, metrics = Logger(), Tracer(), Metrics()

@logger.inject_lambda_context(log_event=False, correlation_id_path="requestContext.requestId")
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event, context): ...

BOT_TOKEN = parameters.get_parameter("/rainbasera/telegram/bot_token", decrypt=True, max_age=300)
```

The webhook and the status API use `APIGatewayHttpResolver` routes. Button handling uses `@idempotent_function(data_keyword_argument="update", persistence_store=DynamoDBPersistenceLayer(table_name=IDEMPOTENCY_TABLE), config=IdempotencyConfig(event_key_jmespath="update_id", expires_after_seconds=3600))`. Domain metrics: `metrics.add_metric(name="TripwireFired", unit=MetricUnit.Count, value=1)`, plus `BriefFallbackUsed` and `VolunteerEscalated`.

## 2. Repository structure

This is one SAM app with one shared package. `src/shared/` is built as a Lambda layer: `SharedLayer`, type `AWS::Serverless::LayerVersion`, with `ContentUri: src/shared`, `CompatibleRuntimes: [python3.12]` and **`Metadata.BuildMethod: makefile`**. The SAM docs don’t say where `BuildMethod: python3.12` puts your own source files, so a makefile removes the guesswork. `src/shared/Makefile` contains:

```makefile
build-SharedLayer:
	mkdir -p "$(ARTIFACTS_DIR)/python"
	cp -r rb_shared "$(ARTIFACTS_DIR)/python/"
	pip install -r requirements.txt -t "$(ARTIFACTS_DIR)/python" --platform manylinux2014_aarch64 --only-binary=:all: --python-version 3.12
```

After the first `sam build`, check that `ls .aws-sam/build/SharedLayer/python/rb_shared` lists the modules. Every function lists the layer under `Globals.Function.Layers`, so the rule engine is imported, never duplicated. Don’t put relative local paths in function `requirements.txt`. The comment on each line names the agent that owns the file.

```
rain-basera-alert/
├── README.md                      # A5 design doc: problem, architecture, LIVE vs SIMULATED, limitations, AI tools used
├── LICENSE                        # MIT
├── template.yaml                  # A1 all resources (section 1)
├── samconfig.toml                 # A1 [default.deploy.parameters] region=ap-south-1, stack_name=rain-basera, capabilities=CAPABILITY_IAM, resolve_s3=true
├── Makefile                       # A1 build · deploy · test · web · seed · logs
├── pyproject.toml                 # A2 pytest + ruff config
├── requirements-dev.txt           # pytest, moto[all], ruff, boto3-stubs
├── statemachine/
│   └── dispatch.asl.json          # A3 states from section 1, ${...} DefinitionSubstitutions
├── src/
│   ├── shared/                    # SharedLayer: Makefile + requirements.txt + rb_shared/
│   │   ├── pyproject.toml
│   │   └── rb_shared/
│   │       ├── __init__.py
│   │       ├── imd_rule.py        # A2 classify(tmin_c, normal_c) -> ImdResult (pure, no I/O)
│   │       ├── tripwire.py        # A2 zone_should_trip(level, shelters, now) -> TripDecision
│   │       ├── parse_beds.py      # A3 parse_free_beds(hindi_text) -> int | None
│   │       ├── normals_delhi.json # A2 generated, DERIVED (ERA5 1991-2020)
│   │       ├── models.py          # A2 Pydantic: Shelter, Incident, WeatherReading, DispatchInput
│   │       ├── telegram.py        # A3 send_message, send_audio, answer_callback, get_file (urllib, no SDK)
│   │       ├── templates_hi.py    # A4 TEMPLATE_HI brief + volunteer button labels
│   │       └── config.py          # A1 env + SSM accessors (Powertools parameters)
│   ├── ingest_weather/
│   │   ├── app.py                 # A2 IngestWeatherFn
│   │   └── requirements.txt       # aws-lambda-powertools[tracer], pydantic (rb_shared comes from SharedLayer)
│   ├── telegram_webhook/
│   │   ├── app.py                 # A3 voice → S3 + Transcribe; callback → send_task_success/failure
│   │   └── requirements.txt
│   ├── transcribe_done/
│   │   ├── app.py                 # A3 transcript → parse → confirm buttons
│   │   └── requirements.txt
│   ├── dispatch_brief/
│   │   ├── app.py                 # A4 Nova Lite converse + validator + template fallback + Polly
│   │   └── requirements.txt
│   ├── notify_volunteer/
│   │   ├── app.py                 # A3 stores task token, sends Telegram message (stage ACK|DELIVER|COORDINATOR)
│   │   └── requirements.txt
│   └── status_api/
│       ├── app.py                 # A4 GET /status (read-only aggregate for the board)
│       └── requirements.txt
├── tests/
│   ├── unit/
│   │   ├── test_imd_rule.py       # A2 golden table (section 3)
│   │   ├── test_tripwire.py       # A2 stale ≠ full, dedupe key
│   │   ├── test_parse_beds.py     # A3 Hindi digits / words / "कोई जगह नहीं"
│   │   ├── test_brief_validator.py# A4 rejects briefs missing numbers
│   │   └── test_webhook_auth.py   # A3 bad secret → 401, replayed update_id → no second SendTaskSuccess
│   ├── integration/
│   │   └── test_asl_local.py      # A3 optional: Step Functions Local mock config (skip if time short)
│   └── fixtures/
│       ├── open_meteo_cold.json   # recorded real response, cold night
│       ├── open_meteo_normal.json
│       ├── transcribe_hi_zero.json
│       └── tg_update_voice.json, tg_update_callback.json
├── contracts/
│   ├── dispatch_input.schema.json # A1/A3 shape StartExecution passes in
│   └── status_response.schema.json# A4 shape /api/status returns
├── scripts/
│   ├── bootstrap_secrets.sh       # A1 SecureString bot token + webhook secret
│   ├── set_webhook.sh             # A3 setWebhook url=$API/tg/webhook secret_token=... allowed_updates=[message,callback_query]
│   ├── build_normals.py           # A2 Open-Meteo archive → normals_delhi.json
│   ├── seed_shelters.py           # A1 6 SIMULATED shelters in 2 zones (one zone at 0 beds)
│   ├── demo_trip.py               # A3 forces a trip: sets demo_mode=true, invokes IngestWeatherFn with ?force_level=SEVERE (only works while demo_mode=true)
│   ├── kill_switch.sh             # A1 on|off → /rainbasera/kill_switch
│   └── deploy-web.sh              # A4 aws s3 sync web/ + cloudfront create-invalidation "/*"
├── web/
│   ├── index.html                 # A4 single screen
│   ├── app.js                     # polls /api/status every 10 s
│   └── styles.css
├── submission/
│   ├── architecture.png           # A5 exported from the ASCII/diagram tool
│   ├── demo-script.md             # A5 section 6
│   ├── writeup.md                 # A5 problem, build, where AWS fits, AI tools used
│   └── screenshots/               # Step Functions graph, CloudWatch, X-Ray, DynamoDB items
└── .github/workflows/ci.yml       # A2 ruff + pytest on push (green badge in README)
```

## 3. Sub-agent build plan

Freeze the contracts first (30 min, you and A2), then run A1–A4 in parallel and A5 last. Everything else depends on three files: `rb_shared/models.py`, `contracts/dispatch_input.schema.json` and `contracts/status_response.schema.json`. If they change after Sat 4 PM, every agent has to rework. Give each agent this whole doc plus its own row, and tell it **not to touch files it doesn’t own**.

**Contract freeze (Sat 2:00–2:30 PM).** `DispatchInput` is the StartExecution payload:

```json
{
  "incident_id": "DL-CENTRAL#2026-12-19",
  "zone_id": "DL-CENTRAL", "zone_name_hi": "मध्य दिल्ली",
  "imd": {"level": "COLD_WAVE", "tmin_c": 3.4, "normal_c": 7.9, "departure_c": -4.5, "basis": "ACTUAL_LE_4+DEPARTURE"},
  "shelters": [{"shelter_id": "SH#DL-CENTRAL-03", "name": "...", "free_beds": 0, "reported_at": "...", "data_label": "SIMULATED"}],
  "cfg": {"volunteers": [{"id": "V1", "name": "...", "chat_id": 0}, {"id": "V2"}, {"id": "V3"}],
          "ackTimeoutSeconds": 600, "deliverTimeoutSeconds": 7200, "demo_mode": false}
}
```

| Agent | Owns (files) | Needs (inputs and contracts) | Done when (verification) | Time box |
| --- | --- | --- | --- | --- |
| **A1: Infra and SAM architect** | `template.yaml`, `samconfig.toml`, `Makefile`, `rb_shared/config.py`, `scripts/bootstrap_secrets.sh`, `seed_shelters.py`, `kill_switch.sh` | Table schemas and IAM table (section 1); function handler paths (section 2) | `sam validate --lint` passes · `sam build && sam deploy` creates the stack in ap-south-1 · `aws cloudformation describe-stacks --stack-name rain-basera --query "Stacks[0].Outputs"` shows `ApiUrl`, `WebUrl`, `StateMachineArn` · `python scripts/seed_shelters.py` writes 6 items · Bedrock console → Model access shows Nova Lite usable in ap-south-1 (check this in the first 15 min) | Sat 2:30–6:00 PM, plus fix-ups on request |
| **A2: Core rule and data engine** | `models.py`, `imd_rule.py`, `tripwire.py`, `normals_delhi.json`, `scripts/build_normals.py`, `src/ingest_weather/app.py`, `tests/unit/test_imd_rule.py`, `test_tripwire.py`, `fixtures/open_meteo_*.json`, `.github/workflows/ci.yml` | IMD thresholds (verified section); DispatchInput contract | `pytest tests/unit/test_imd_rule.py test_tripwire.py -q` all green · `sam remote invoke IngestWeatherFn --stack-name rain-basera` writes a `WeatherReadings` item with `data_label=LIVE` · with seeded 0-bed zone + `force_level=SEVERE` in demo mode, one execution starts, and a second invoke starts **none** (dedupe) | Sat 2:30–7:30 PM |
| **A3: Step Functions and Telegram** | `statemachine/dispatch.asl.json`, `src/telegram_webhook/`, `src/transcribe_done/`, `src/notify_volunteer/`, `rb_shared/telegram.py`, `parse_beds.py`, `scripts/set_webhook.sh`, `demo_trip.py`, `tests/unit/test_parse_beds.py`, `test_webhook_auth.py` | Bot token (from @BotFather), 3 volunteer chat IDs (your own and 2 friends’ Telegram accounts, labelled demo volunteers), `ApiUrl` from A1, DispatchInput | `curl -X POST $API/tg/webhook` with no secret header → 401 · a real Hindi voice note "अभी कोई जगह नहीं है" reaches a confirm button within the measured latency · `python scripts/demo_trip.py` → V1 gets the message; if ignored, V2 gets it within \~15 s; “On my way” → `ACKED`; “Delivered” → `DELIVERED` (check `aws stepfunctions describe-execution`) · tapping the same button twice gives one `SendTaskSuccess` (check the CloudWatch log line `ack_duplicate_ignored`) | Sat 2:30 PM–Sun 1:00 AM (largest risk) |
| **A4: AI wording, voice and board** | `src/dispatch_brief/`, `src/status_api/`, `rb_shared/templates_hi.py`, `web/*`, `scripts/deploy-web.sh`, `tests/unit/test_brief_validator.py`, `contracts/status_response.schema.json` | DispatchInput; status schema; `WebUrl` and bucket from A1 | A sample DispatchInput through `sam remote invoke DispatchBriefFn` gives `brief_source=BEDROCK` and an MP3 that plays · with `FORCE_BRIEF_FALLBACK=true` it gives `TEMPLATE` · `curl $WEB/api/status \| jq` matches the schema · the board shows a **LIVE** badge on temperature, **SIMULATED** on beds, **DERIVED** on normal, and a stale tag when `reported_at` is over 6 h old · Lighthouse mobile is readable at 375 px | Sat 2:30–10:00 PM; polish Sun 9–11 AM |
| **A5: Auditor, demo and submission** | `README.md`, `submission/*`, final IAM review notes | Deployed stack, all agents’ done criteria | `git log --reverse --format=%ad \| head -1` is after Thu 17 Dec 8:00 AM IST · no secrets in git (`git grep -nE "[0-9]{8,10}:[A-Za-z0-9_-]{35}"` returns nothing; that pattern is a Telegram bot-token shape) · IAM: no `Action: "*"` and no `Resource: "*"` except where section 1 says so (`cfn-lint` + manual read) · YouTube link plays in a signed-out incognito window · video ≤ 2:55 | Sun 11 AM–10 PM |

**Golden values for `test_imd_rule.py`.** Round to 0.1°C before comparing. The IMD FAQ puts −6.4 in both bands, so treat exactly −6.4 as **SEVERE** (the safer reading) and note it in the README.

| tmin °C | normal °C | departure | Expected level | Basis |
| --- | --- | --- | --- | --- |
| 12.0 | 18.5 | −6.5 | NORMAL | above the 10°C gate, so departure is ignored |
| 10.0 | 14.5 | −4.5 | COLD\_WAVE | departure |
| 9.0 | 13.0 | −4.0 | NORMAL (`below_10=true`) | departure too small |
| 8.0 | 14.4 | −6.4 | SEVERE | departure boundary |
| 6.0 | 12.6 | −6.6 | SEVERE | departure |
| 4.0 | 6.0 | −2.0 | COLD\_WAVE | actual ≤ 4 |
| 2.1 | 5.0 | −2.9 | COLD\_WAVE | actual ≤ 4 |
| 2.0 | 3.0 | −1.0 | SEVERE | actual ≤ 2 |
| 5.0 | 10.0 | −5.0 | COLD\_WAVE | departure |
| None | 8.0 | — | raises `MissingReading`; ingest stores `UNKNOWN` and never trips | stale or missing data |

When both bases apply, the more severe one wins: tmin 3.0 with departure −7.0 is SEVERE because of the departure.

## 4. Hour-by-hour schedule (Sat 19 Dec 2 PM → Sun 20 Dec 11:59 PM IST)

The working target is **submitted by Sun 9:00 PM**. The real deadline gives you 3 hours of buffer. The three freezes are not negotiable, because anything built after them can’t appear in the video.

| When (IST) | Work | Gate |
| --- | --- | --- |
| Sat 2:00–2:30 PM | Create the repo and make the first commit (README stub). Freeze contracts. Create the bot in @BotFather. Collect the 3 volunteer chat IDs. Check Bedrock model access in ap-south-1. | First commit timestamped during the event |
| Sat 2:30–4:00 PM | A1: skeleton `template.yaml` with tables, buckets and a hello-world function, first `sam deploy`. A2: `imd_rule.py` + golden tests. A3: webhook auth and voice download to S3. A4: brief prompt and validator. | Stack exists in ap-south-1 |
| Sat 4:00–6:00 PM | A2: `build_normals.py` + `IngestWeatherFn` against live Open-Meteo. A3: Transcribe start + EventBridge → `TranscribeDoneFn` + `parse_beds`. A4: Nova Lite call, Polly MP3, template fallback. A1: CloudFront + OAC + `/api/*` behaviour, seed script. | A real Delhi tmin lands in DynamoDB |
| Sat 6:00–7:00 PM | Break and food. Measure the Transcribe end-to-end latency on 5 real voice notes and write down the median. | Latency number recorded |
| Sat 7:00–10:00 PM | A3: `dispatch.asl.json` + `NotifyVolunteerFn` + button callbacks. Get V1 → V2 escalation working in demo mode. A4: board v1 reading `/api/status`. A2: tripwire + dedupe wired to StartExecution. | One full escalation in the Step Functions console |
| Sat 10:00–11:30 PM | Integration: voice note → 0 beds confirmed → `demo_trip.py` → brief → V1 timeout → V2 “On my way” → “Delivered” → board shows DELIVERED. | **FREEZE 1, MVP live link working (11:30 PM)** |
| Sat 11:30 PM–1:00 AM | Fix only what broke in the integration run. Idempotency test. Kill switch. Push everything. | All tests green in CI |
| Sun 1:00–7:30 AM | **Sleep.** A tired video loses more points than a missing feature. |  |
| Sun 7:30–9:00 AM | Fresh full run in demo mode from a clean state (`seed_shelters.py --reset`). Fix blockers only. |  |
| Sun 9:00–11:00 AM | A4: board polish (badges, staleness, mobile). A1: alarms + budget. A5: README architecture section + limitations. | **FREEZE 2, features (11:00 AM)**: from here, only bug fixes and docs |
| Sun 11:00 AM–1:00 PM | A5: security and IAM audit, secret scan, screenshots (Step Functions graph, X-Ray trace, CloudWatch metrics, DynamoDB items). Rehearse the demo script twice. | Audit checklist all ticked |
| Sun 1:00–4:00 PM | Record the video: screen capture plus a phone for Telegram. Do 2–3 takes per beat, then edit to ≤ 2:55. | Raw takes done |
| Sun 4:00–6:00 PM | Edit, add captions, upload unlisted to YouTube, check in a signed-out incognito window. | **FREEZE 3, video final (6:00 PM)** |
| Sun 6:00–8:00 PM | `submission/writeup.md` (problem, build, where AWS fits, AI tools used), final README, final push, check the live link in incognito. |  |
| Sun 8:00–9:00 PM | Fill in the submission form. Check student verification on AWS Builder Center. | **Submitted by 9:00 PM** |
| Sun 9:00–11:59 PM | Buffer only. Don’t push risky changes, because the deployed link is what judges may open. |  |

If you’re behind at Freeze 1, cut in this order: (1) the voice confirmation buttons (accept the parsed number directly), (2) the coordinator alert, (3) `AwaitDelivered` (close on “On my way”), (4) Polly audio (text only). **Never cut** the IMD rule, the V1 → V2 escalation or the LIVE/SIMULATED labels. Those are the core of the pitch.

## 5. Edge cases and failure modes

The two biggest risks for the demo are Transcribe latency and the bot being unable to message a volunteer. Handle both on Saturday.

| Risk | What goes wrong | Handling in code | How it shows in the demo |
| --- | --- | --- | --- |
| **Transcribe latency** | Batch jobs aren't instant. A voice note can take tens of seconds to become text, which kills video pacing. Polling from Lambda burns time and money. | Never poll. The webhook starts the job and immediately replies "🎙️ आपका संदेश मिला, समझ रहे हैं…". The EventBridge `Transcribe Job State Change` rule fires `TranscribeDoneFn` on COMPLETED or FAILED. FAILED, or no number parsed, falls back to 0 / 1–5 / 6+ buttons. Keep clips short (Telegram voice duration < 15 s is enforced in code with a polite reject). Streaming Transcribe isn't worth it in 34 h. | Show the instant "समझ रहे हैं" reply, then cut with an on-screen "⏩ real wait: Ns" label using the number you measured on Saturday. That's honest and keeps the pace. |
| **Bot can't message a volunteer** | Telegram bots can only message users who have started a chat with the bot (Bot API rule, from my knowledge; not re-checked today). V2 gets nothing, and the escalation looks broken. | Sat 2 PM setup: all 3 volunteers and the coordinator send `/start`, and the webhook stores their `chat_id`. `NotifyVolunteerFn` treats a Telegram 403 as an immediate `send_task_failure(error="Undeliverable")`, which the ASL catches like `Declined` and escalates. | Don't show it. Just make sure it can't happen. |
| **Bedrock unavailable or slow** | Model access isn't enabled, the APAC profile is throttled, or the call hangs. | `boto3.client("bedrock-runtime", config=Config(connect_timeout=2, read_timeout=8, retries={"max_attempts": 1, "mode": "standard"}))`. `inferenceConfig={"maxTokens": 300, "temperature": 0.2}`. The validator requires the zone name, tmin and shelter count in the output, otherwise TEMPLATE. `/rainbasera/kill_switch=on` or `FORCE_BRIEF_FALLBACK=true` skips Bedrock. The Step Functions `Catch → UseStaticBrief` covers a crashed Lambda. The `BriefFallbackUsed` metric is emitted. | Run one incident with the fallback forced. The board shows `Brief: TEMPLATE (fallback)`, and the CloudWatch metric shows 1. That proves "AI only words" in about 5 seconds of video. |
| **Double ack** (two taps, Telegram retry, late tap after escalation) | A second `send_task_success` errors, or worse, V1's late tap claims an incident V2 already has. | (1) Powertools `@idempotent_function` on `update_id`. (2) Call `answerCallbackQuery` first, so the spinner stops. (3) Run a DynamoDB `UpdateItem` with `ConditionExpression="#s = :awaiting AND attempt = :attempt AND current_volunteer = :from_id"`. Only the winner calls `send_task_success`. (4) Catch `ConditionalCheckFailedException` → "यह अनुरोध अब किसी और के पास है", logged as `ack_duplicate_ignored`. (5) Catch `sfn.exceptions.TaskTimedOut` / `InvalidToken` / `TaskDoesNotExist` after the DynamoDB update → revert the status and tell the volunteer it expired. | Tap "On my way" twice on camera and show a single log line in CloudWatch. That's a strong correctness beat if you have the seconds. |
| **Forged webhook calls** | Anyone who finds the URL can post fake updates. | `hmac.compare_digest(headers["x-telegram-bot-api-secret-token"], secret)`, otherwise 401. `setWebhook(..., secret_token=..., allowed_updates=["message","callback_query"])`. `ReservedConcurrentExecutions: 5` (dropped at deploy, see decisions P5). Return 200 for every authenticated request, even after an internal error that has been logged, because Telegram retries non-200 responses and you'd get retry storms. | Mention it in the README security section. |
| **CloudFront staleness and cold starts** | The board shows yesterday's JS or cached status. The first Lambda call is slow while you're recording. A new distribution takes minutes to deploy. | Create the distribution on **Saturday**. `/api/*` uses managed `CachingDisabled`. `deploy-web.sh` uploads `index.html` and `app.js` with `--cache-control no-cache` and runs `aws cloudfront create-invalidation --paths "/*"`. Two minutes before recording, open the board and run `demo_trip.py --dry-run` to warm every function. arm64 + Python + small packages keep cold starts short, so provisioned concurrency isn't needed. | The board refreshes on camera within 10 s. |
| **Weather data missing or stale** | Open-Meteo times out, or returns yesterday's run. | 5 s timeout, one retry. If there's no reading, or the model time is over 12 h old, store `imd_level=UNKNOWN`, **never trip**, and show the board badge `STALE`. Only real Open-Meteo data feeds the rule outside demo mode. | The badge is visible on the board. |
| **Midnight rollover** | An incident at 12:40 AM gets a new `night_date`, so the dedupe breaks and a duplicate dispatch goes out. | `night_date = (now_IST - 12 h).date()`, so one "night" runs from noon to noon. Scheduler uses `ScheduleExpressionTimezone: Asia/Kolkata`. | Golden test `test_tripwire.py::test_night_rollover`. |
| **Stale shelter report counted as full** | A shelter that hasn't reported in 8 h has `free_beds=0` stored and triggers a false dispatch. | `tripwire.zone_should_trip` needs **every** shelter in the zone fresh (≤ 6 h). Otherwise it sends a re-report nudge. | Board stale tag. Mention it in the limitations section. |
| **Demo mode leaking into real runs** | `force_level` or 15 s timeouts stay on after recording. | `force_level` is honoured only when `/rainbasera/demo_mode=true`. The board shows a red `DEMO MODE` ribbon while it's on. `make demo-off` resets it. | The ribbon is visible on camera, which is honest about the fast-forward. |
| **Cost runaway** | A webhook loop or retry storm keeps calling Bedrock, Transcribe or Polly. | Reserved concurrency (dropped at deploy for the API throttle, see decisions P5), kill switch, $10 `AWS::Budgets::Budget`, `voice/` lifecycle 7 d, 15 s clip cap. | README shows the cost cap. |

## 6. Demo video script (target 2:50) and submission checklist

The video is the only thing judges see, and the rules say it must **show** AWS. So the last 35 seconds are console proof, not slides. Layout: screen capture on the left, phone (Telegram) mirrored on the right. Hindi lines get English captions.

| Time | On screen | Voiceover (say it close to this) |
| --- | --- | --- |
| 0:00–0:15 | Black screen with white text “Delhi, 2 AM, 3°C”, then the board with a red SEVERE badge | “This is a night-shelter coordinator in Delhi on a cold-wave night. When every bed in a zone is full, someone has to send blankets and find space, fast, and right now that happens through phone calls.” |
| 0:15–0:35 | Board close-up: LIVE Delhi tmin from Open-Meteo, DERIVED normal, departure, badge. Then `imd_rule.py` in the editor, with the IMD FAQ thresholds as comments | “Rain Basera Alert pulls tonight’s real minimum for Delhi every 30 minutes and applies the IMD cold-wave rule in plain Python. Code decides. AI never decides whether to alert.” |
| 0:35–1:00 | Phone: staff sends a Hindi voice note "अभी कोई जगह नहीं है". Bot replies "समझ रहे हैं…". ⏩ label. Confirm button “✅ सही: 0 बेड”, tap. Board: shelter flips to 0 (SIMULATED tag visible) | “Shelter staff don’t install anything. They send a Hindi voice note on Telegram. Amazon Transcribe turns it into text, our parser reads the number, and the staff member confirms it with one tap.” |
| 1:00–1:20 | Zone hits 0 beds and the tripwire fires. Step Functions execution starts (console, graph view). V1’s phone gets the Hindi brief + Polly audio playing + buttons | “Severe cold and zero free beds trips the alarm. Amazon Bedrock with Nova Lite writes a short Hindi brief, and Polly reads it aloud for volunteers on the move.” |
| 1:20–1:45 | DEMO MODE ribbon visible. V1 ignores it, and the 15 s timer is shown. Graph: `AwaitAck` → `NextVolunteer` → `PickVolunteer`. V2’s phone buzzes | “If the first volunteer doesn’t answer, Step Functions escalates on its own. We’ve sped the 10-minute timeout up to 15 seconds for this demo.” |
| 1:45–2:05 | V2 taps “🚶 On my way” (tap twice). Board: ACKED by V2. Then “📦 Delivered”, graph reaches `MarkDelivered` in green. Board: DELIVERED | “V2 claims it. A double tap is ignored, because only one volunteer can claim an incident. The incident closes only when the volunteer confirms delivery.” |
| 2:05–2:15 | Board shows a second incident with `Brief: TEMPLATE (fallback)` | “If Bedrock is slow or down, a fixed Hindi template goes out instead. The alert never waits on AI.” |
| 2:15–2:50 | Console proof, quick cuts: CloudFormation stack in **ap-south-1** (`rain-basera`), Lambda list, DynamoDB items, X-Ray service map, CloudWatch metrics `TripwireFired` / `BriefFallbackUsed`, the S3 audio object | “All of it runs serverless in Mumbai, deployed with AWS SAM: EventBridge Scheduler, Lambda, DynamoDB, Transcribe, Bedrock, Polly, Step Functions and CloudFront, with Powertools tracing everything.” |
| 2:50–2:55 | End card: GitHub URL, live link, “Temperature LIVE · shelters SIMULATED” | “Real weather, simulated shelters. Code is on GitHub.” |

Record beats 0:35–2:05 in **one continuous take** if you can. Judges trust an unbroken flow more than a cut-up one.

### Submission checklist

**Rules and eligibility**

- [ ] The GitHub repo is **public**, and its first commit is after Thu 17 Dec 8:00 AM IST (`git log --reverse --format="%ad %s" | head -3`)
- [ ] Commits are spread across Sat and Sun, not one giant final push
- [ ] Every third-party library or template is credited in the README, with a license that allows use
- [ ] Student verification on AWS Builder Center is complete (you can do it before or after you submit, but check it)
- [ ] One submission per team, and each teammate (if any) is registered with their own account

**Video**

- [ ] Under 3:00 (aim for ≤ 2:55), on YouTube as **unlisted or public**
- [ ] The link opens and plays in a **signed-out incognito** window
- [ ] The first 15 s name the user and the problem
- [ ] The AWS console is visibly in ap-south-1, and the Step Functions graph and CloudWatch are shown
- [ ] The DEMO MODE ribbon is visible during the fast-forward escalation, and LIVE / SIMULATED badges are readable

**Writeup (`submission/writeup.md`)**

- [ ] Problem, build and where AWS fits, each in a short paragraph
- [ ] **AI tools used**, listed by name with what each was used for (for example: “Claude for the architecture blueprint and code generation”)
- [ ] LIVE vs SIMULATED vs DERIVED data is stated plainly

**README (design doc)**

- [ ] Architecture diagram + the 9-step flow
- [ ] “Code decides, AI words” section with the IMD thresholds and a link to the IMD FAQ
- [ ] Safety section: webhook secret, idempotency, least-privilege IAM, kill switch, budget
- [ ] **Limitations:** single-point IMD approximation, not an official declaration; ERA5-derived normal; shelters and volunteers simulated; Hindi parsing handles common phrasings only; no real DUSIB integration
- [ ] Deploy steps that work from a clean clone: `bootstrap_secrets.sh` → `sam build && sam deploy` → `set_webhook.sh` → `seed_shelters.py` → `deploy-web.sh`
- [ ] CI badge green, and `pytest` passes locally

**Final technical checks (Sun 8 PM)**

- [ ] `demo_mode=false` and the kill switch is off on the live stack
- [ ] No secrets in git history (bot-token regex scan)
- [ ] Live CloudFront link loads in incognito, and `/api/status` returns 200
- [ ] Budget alert email confirmed

### Sources

- [IMD cold wave FAQ](https://internal.imd.gov.in/section/nhac/dynamic/faq.pdf)
- [MoHFW cold wave public health advisory](https://ncdc.mohfw.gov.in/wp-content/uploads/2024/04/88873217491672207210.pdf)
- [Winter Hacks event page](https://www.wemakedevs.org/aws/winter) · [Bharat Builds rules](https://www.wemakedevs.org/aws/rules)
- [Nova Lite model card (APAC profile)](https://docs.aws.eu/bedrock/latest/userguide/model-card-amazon-nova-lite.html) · [Bedrock inference profiles](https://docs.aws.amazon.com/bedrock/latest/userguide/inference-profiles-support)
- [Transcribe supported languages](https://docs.aws.amazon.com/transcribe/latest/dg/supported-languages.md) · [Transcribe media formats](https://docs.aws.amazon.com/transcribe/latest/dg/input.html)
- [Polly available voices](https://docs.aws.amazon.com/polly/latest/dg/available-voices.html) · [Polly bilingual voices](https://docs.aws.amazon.com/en_en/polly/latest/dg/bilingual-voices.html)
- [Telegram setWebhook](https://core.telegram.org/bots/api/methods/setwebhook.md)
