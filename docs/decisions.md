# Decisions that differ from the blueprint

`docs/blueprint.md` is the design source of truth. This file lists every place the build departs from it, and why.

## Build and packaging

| # | Blueprint | Build | Why |
| --- | --- | --- | --- |
| B1 | `SharedLayer` built with a Makefile | No layer. Every function uses `CodeUri: src/` and its own handler, e.g. `ingest_weather.app.handler`. One `src/requirements.txt` | No ambiguity about where layer files land, and no `make` on Windows. `rb_shared` adds only a few KB per function |
| B2 | Pydantic models | Stdlib `@dataclass` models in `rb_shared/models.py` | `sam build` on Windows installs Windows wheels, which break on arm64 Lambda, so Lambda code is pure Python only |
| B3 | `scripts/*.sh`, `Makefile` | `scripts/*.py`, run with `python scripts/x.py` | Developed on Windows PowerShell 5.1 |
| B4 | `normals_delhi.json` in `src/shared/` | `src/rb_shared/normals_delhi.json` | Follows B1 |

## Contracts (found in the contract review, 19 Dec)

| # | Change | Why |
| --- | --- | --- |
| C1 | `imd.basis` for 3.4 °C / 7.9 °C is `ACTUAL_LE_4+DEPARTURE` | Both bases fire. This is what `imd_rule.classify()` returns |
| C2 | New `imd.basis` value `DEMO_FORCED` | `demo_trip.py` forces the level. The schema and the model accept it only when `cfg.demo_mode` is true, and only with `COLD_WAVE` or `SEVERE`. `tmin_c`, `normal_c` and `departure_c` stay the real LIVE values, so a brief never quotes an invented temperature |
| C3 | New required `cfg.coordinator {id, name, chat_id}` | `AlertCoordinator` needs a chat id, and `NotifyVolunteerFn` has no SSM access to look one up |
| C4 | Tonight's minimum is the forecast daily minimum for `target_date = night_date + 1`. `WeatherReading` and the status `weather` block carry `target_date` | Open-Meteo's `daily[0]` is the minimum of the morning that has already passed. The coldest part of the night falls on the next calendar date, which is also when IMD reads the minimum. The normal is looked up for the same `target_date` |
| C5 | No `model_time`. Weather is `STALE` when `imd_level` is `UNKNOWN`, tmin is missing, or `fetched_at` is more than 90 min old | The forecast response has no model-run timestamp. Checked live on 19 Dec: it returns only `generationtime_ms` |
| C6 | Incident statuses `OPEN`, `AWAITING_ACK`, `AWAITING_DELIVERY` | The blueprint's conditional update tests `:awaiting`, but the blueprint doesn't name that status |
| C7 | `status_response.schema.json` written from the board's needs | The blueprint names the file but gives no example. Every object is closed, so task tokens, chat ids and transcripts cannot reach the public board |

## Data

| # | Decision | Why |
| --- | --- | --- |
| D1 | Normals request `models=era5` explicitly | The blueprint says ERA5. The archive default (`best_match`) blends ERA5 with ERA5-Land, does not equal either, and its blend can change between runs |
| D2 | Normals come from the ERA5 cell at 28.5 N, 77.25 E (0.25 deg grid). The LIVE forecast snaps to 28.576 N, 77.187 E | This is the cell ERA5 returns for the requested point. Departures therefore mix two models and two grid cells. For 1991-2020, ERA5's mean January minimum is 8.6 degC against 7.9 degC for ERA5-Land at the forecast's cell. Treat departures as approximate; this is one reason the result is labelled DERIVED and never shown as an IMD declaration |

## Infrastructure (Phase 2)

| # | Blueprint | Build | Why |
| --- | --- | --- | --- |
| I1 | Functions reference `DispatchStateMachine` | The state machine has the fixed name `${AWS::StackName}-dispatch`, and function policies and env vars build its ARN with `!Sub` | The state machine needs NotifyVolunteerFn's ARN, and NotifyVolunteerFn's role needs the state machine ARN (`SendTaskFailure` on a Telegram 403). `!Ref` both ways is a dependency cycle CloudFormation rejects |
| I2 | HttpApi `GET /status` | `GET /api/status` | CloudFront forwards `/api/*` with the path unchanged. `/status` would never match |
| I3 | `/rainbasera/volunteers` owned by `ConfigParams` | Written by `scripts/bootstrap_secrets.py --volunteers volunteers.local.json` (git-ignored) | Chat ids are personal identifiers and the repo is public. It also avoids JSON quoting in PowerShell 5.1 `--parameter-overrides` |
| I4 | Webhook: Incidents + Idempotency only | Also `GetItem`/`UpdateItem`/`Scan` on ShelterStatus | The bed-confirm buttons (✅ सही / ✏️ बदलें, 0 / 1–5 / 6+) are callbacks, so they land in the webhook. Scan finds the sender's shelter among 6 items |
| I5 | TranscribeDoneFn: ShelterStatus `UpdateItem` | Also `Scan` | Maps the voice note's chat id (from the S3 key) to its shelter |
| I6 | NotifyVolunteerFn: no Step Functions access | `states:SendTaskFailure` on the dispatch state machine | Telegram 403 → `send_task_failure(error="Undeliverable")` |
| I7 | IngestWeatherFn: Incidents `PutItem` | `PutItem` + `UpdateItem` | Stores `execution_arn` on the incident after `StartExecution` |
| I8 | StatusFn: DynamoDB only | Plus `ssm:GetParameter` on `demo_mode`, `kill_switch` and `zones` (exact ARNs) | The status contract requires the DEMO MODE flag, the kill switch and zone names |
| I9 | X-Ray via `AWSXRayDaemonWriteAccess` | `Tracing: Active`, which makes SAM attach `AWSXrayWriteOnlyAccess` | Same permissions, and no managed-policy name lookup at deploy |
| I10 | Alarms with no action | Alarms notify an SNS topic subscribed to the budget email | An alarm nobody hears about doesn't protect the demo |
| I11 | Lifecycle on `voice/` only | `voice/` and `transcripts/` 7 d, `audio/` 30 d | Hindi transcripts are personal data too |
| I12 | Default deletion behaviour | Explicit `DeletionPolicy`/`UpdateReplacePolicy: Delete` on tables and log groups | Demo data only. `sam delete` leaves nothing behind, and cfn-lint I3011 is clean |
| I13 | Step Functions logs | Level `ERROR`, `IncludeExecutionData: false` | Keeps task tokens and chat ids out of CloudWatch Logs |

## Workflow and Telegram (Phase 3)

| # | Blueprint | Build | Why |
| --- | --- | --- | --- |
| W1 | `attempt` incremented in the escalation loop | `NextVolunteer` is a Pass state that rebuilds the whole state with `"attempt.$": "States.MathAdd($.attempt, 1)"` | JSONPath Pass `ResultPath` cannot overwrite one field with an intrinsic of itself. Rebuilding keeps the state small and explicit |
| W2 | `AwaitAck` catches Timeout / Declined / Undeliverable | Those three, plus a `States.ALL` catch, all go to `NextVolunteer` | A Lambda or Telegram 5xx on one volunteer must not stop the escalation. The next volunteer, and finally the coordinator, still get the alert |
| W3 | Conditional update before `send_task_success` | The same UpdateItem also `REMOVE`s `ack_token` and returns `ALL_OLD`. The webhook only calls Step Functions with the token it removed | Exactly one tap can hold the token, even if two taps with different `update_id`s race. Idempotency on `update_id` covers Telegram redelivering the same update |
| W4 | — | If `send_task_success` answers `TaskTimedOut` / `InvalidToken` / `TaskDoesNotExist`, the claim is reverted and the volunteer sees "request expired" | A tap that lands just after the timeout fired must not leave the incident looking ACKED |
| W5 | 0 / 1–5 / 6+ quick buttons | They store 0, 1 and 6 (the lower bound) | Enough to tell "full" from "not full", which is all the tripwire needs, and never over-reports beds |
| W6 | Nudge stale shelters | Only on runs in the first half of each hour | A stateless rate limit: with the 30-minute schedule, at most one nudge an hour, and no extra table |
| W7 | `record_count` checks capacity | The condition uses `#cap` | `CAPACITY` is a DynamoDB reserved word. moto rejected the plain name, and so would DynamoDB |
| W8 | Typed bed reports | Text messages from staff go through the same parser and confirm buttons as voice | No extra path to test, and nothing is stored before staff confirm |
| W9 | `demo_mode` cached 30 s | A `force_level` invocation reads it with `force_fetch` | `demo_trip.py` flips the flag and invokes at once. A warm container must not use a cached "false" |

## Brief, status API and board (Phase 4)

| # | Blueprint | Build | Why |
| --- | --- | --- | --- |
| A1 | Validator: zone name, temperature, shelter count | Also: every number in the brief must be one of the facts (tmin, shelter count, free beds, normal, departure); Hindi script must dominate; at most 80 words (the prompt asks for 60); a demo run must say "डेमो" | A volunteer acts on these numbers. An invented "50 blankets" or "2 बजे" is worse than the plain template, so it goes to TEMPLATE. Number words are not checked: "एक" also means "a" |
| A2 | `TEMPLATE_HI` | Must pass the same validator (tested for every level, demo on/off, negative and whole-degree temperatures) | The fallback can never be the thing that fails |
| A3 | Kill switch skips Bedrock | If the kill switch cannot be read, Bedrock is skipped too | Fail cheap. The alert still goes out with the template |
| A4 | Polly speaks the brief | `°C` is replaced by "डिग्री सेल्सियस" for speech only | Polly otherwise reads the symbol oddly |
| A5 | Audio at `audio/{incident}.mp3` | `#` in the incident id becomes `_` in the key | Keys stay URL- and console-friendly |
| A6 | StatusFn returns tonight's data | Responses are built field by field; `Cache-Control: no-store`; malformed items are hidden and logged, never fatal; 503 if `/rainbasera/zones` is unreadable | The status schema is closed, so tokens, chat ids, transcripts and ARNs can't leak even if an item holds them |
| A7 | Board marks stale reports | The server flags stale (same 6 h rule as the tripwire) and the browser re-checks on every poll | A board left open still ages reports between polls |
| A8 | `deploy-web.sh` | `scripts/deploy_web.py`: boto3 uploads with `no-cache` on `index.html`, `app.js` and `styles.css`, then a `/*` invalidation | PowerShell 5.1, Python-only scripts |

## Packaging and runbook (Phase 5)

| # | Blueprint | Build | Why |
| --- | --- | --- | --- |
| P1 | Pure-Python Lambda dependencies | `aws-lambda-powertools[tracer]` brings `wrapt` (via `aws-xray-sdk`), which ships a compiled extension. Kept, because wrapt falls back to pure Python | Resolved for `win_amd64` with `--only-binary`, the bundle holds `wrapt/_wrappers.cp312-win_amd64.pyd` and `botocore` 1.45.5. Loaded on Linux from that folder, all six handlers import with tracing on; the `.pyd` raises `ImportError`, which `wrapt/__wrapt__.py` catches. The bundled botocore shadows the runtime's, which is newer than the runtime boto3 expects but backward compatible |
| P2 | Second "TEMPLATE fallback" incident in the demo video | `seed_shelters.py --full ZONE` reports 0 free beds for a zone's SIMULATED shelters | One incident per zone per night: the fallback beat needs the second zone to trip. Run it with the kill switch on |
| P3 | `make demo-off`, deploy steps in README | `docs/DEPLOY.md`: PowerShell 5.1 runbook, one command per line, plus the manual console checks | No Makefile or shell scripts on Windows |
| P4 | Board on CloudFront + private S3 (OAC) | Parameter `WebHosting`: `cloudfront` (default, unchanged) or `api`, where `BoardFn` (stdlib, `web/board.py`) serves exactly `index.html`, `app.js` and `styles.css` from the HTTP API, same origin as `/api/status`, with the security headers of CloudFront's managed policy plus a CSP | The first deploy failed: AWS refuses new CloudFront resources until it verifies the account ("Your account must be verified before you can add new CloudFront resources"). Verification goes through AWS Support and can outlast the deadline. No public S3 bucket is needed; switching back is a normal stack update |

## First deploy (20 Dec)

| # | Blueprint said | Built instead | Why |
| --- | --- | --- | --- |
| P5 | `TelegramWebhookFn` with `ReservedConcurrentExecutions: 5` as the cost cap | No reserved concurrency. Cost stays capped by the HTTP API throttle (10 requests/s, burst 20), the kill switch, the USD 10 budget, the 7-day `voice/` expiry and the 15 s clip cap | A new account has an account-wide Lambda concurrency limit of 10, and AWS requires at least 10 to stay unreserved, so any reservation fails the deploy. Can return once AWS raises the account limit |
| P6 | State machine logging to `/aws/vendedlogs/states/...` | The state machine role also gets the CloudWatch Logs delivery actions (`logs:CreateLogDelivery`, `GetLogDelivery`, `UpdateLogDelivery`, `DeleteLogDelivery`, `ListLogDeliveries`, `PutResourcePolicy`, `DescribeResourcePolicies`, `DescribeLogGroups`) on `Resource: "*"` | SAM does not add them, and `CreateStateMachine` failed with "The state machine IAM Role is not authorized to access the Log Destination". These actions take no narrower resource |
| P7 | Button taps call `SendTaskSuccess`/`SendTaskFailure` with IAM scoped to the dispatch state machine ARN | Those two actions on `Resource: "*"` (webhook and NotifyVolunteerFn) | The Service Authorization Reference lists no resource type for `SendTask*`, so an ARN-scoped grant never matches and every tap would be denied. A call still needs a one-time task token issued in this account. Found by review before the first live tap |

The first deploy also needed `WebHosting=api` (P4). Deployed: 49 resources in ap-south-1. Verified
there: board and `/api/status` 200, webhook without the secret 401, every function warm, a LIVE reading
(10.7°C, normal 9.0°C, NORMAL).

Dry run the same evening, after P7: a forced SEVERE dispatch ran end to end (V1 timed out, V1's late tap
was refused, V2 claimed and delivered); a stale zone did not trip; the kill-switch run used the template.
Blocked by new-account verification: Bedrock (`ValidationException: Operation not allowed`, so briefs used
the template fallback) and Transcribe (`SubscriptionRequiredException`, so voice notes were not
transcribed). Not tested live: V2's double tap and a typed staff report.

## Still to do in later phases

- First deploy: confirm Bedrock model access for Nova Lite in ap-south-1, and whether Kajal (neural) works there. If not, the logs show `polly_voice_failed` and Aditi is used.
- If `StartExecution` fails after the incident PutItem, the incident stays OPEN and that night is deduplicated. Re-run `seed_shelters.py --reset` for a demo.
- Check at first deploy: `states:SendTaskSuccess`/`SendTaskFailure` are scoped to the state machine ARN. If AWS rejects task-token calls with AccessDenied, that scoping is the first thing to check.
