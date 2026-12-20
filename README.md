# Rain Basera Alert: Cold-Night Shelter Tripwire

<img src="docs/assets/logo.png" alt="Rain Basera Alert logo: a shelter roof over a flame" width="420">

[![ci](https://github.com/harshjha15335/rain-basera-alert/actions/workflows/ci.yml/badge.svg)](https://github.com/harshjha15335/rain-basera-alert/actions/workflows/ci.yml)

WeMakeDevs × AWS Winter Hacks. Serverless, AWS SAM, `ap-south-1` (Mumbai), Python 3.12 on arm64.

**Problem.** On a Delhi cold-wave night, when every night-shelter (rain basera) bed in a zone is full,
someone has to send blankets and find space, fast. Today that runs on phone calls.

**What it does.** Every 30 minutes it reads tonight's real Delhi minimum, applies the IMD cold-wave rule,
and checks shelter beds. If it is a cold-wave night and every shelter in a zone reports 0 free beds,
it messages a volunteer on Telegram with a Hindi text and voice brief, escalates to the next volunteer
when nobody claims it, and closes only when the volunteer confirms delivery.

**Code decides, AI words.** Whether to alert is decided only by plain Python
([`imd_rule.py`](src/rb_shared/imd_rule.py), [`tripwire.py`](src/rb_shared/tripwire.py)). Amazon Bedrock
only words the brief, and a fixed Hindi template replaces it whenever Bedrock fails or is switched off.

## Every number, traced

| Number on screen | Label | Source | Path |
| --- | --- | --- | --- |
| Tonight's minimum | `LIVE` | [Open-Meteo forecast API](https://open-meteo.com/), `temperature_2m_min`, Asia/Kolkata | `IngestWeatherFn` every 30 min → `WeatherReadingsTable` → `/api/status` |
| Normal for the date | `DERIVED` | ERA5 reanalysis 1991–2020 via the Open-Meteo archive, mean of a ±7-day window | [`build_normals.py`](scripts/build_normals.py), run once → [`normals_delhi.json`](src/rb_shared/normals_delhi.json), in git and bundled with the Lambda code |
| Departure | `DERIVED` | tonight's minimum − normal, both rounded half-up to 0.1°C | `imd_rule.classify()` |
| Shelter beds, volunteer replies | `SIMULATED` | seeded demo shelters; staff update them by Telegram button or Hindi voice note | [`seed_shelters.py`](scripts/seed_shelters.py) → `ShelterStatusTable` |

The status board shows these labels next to the numbers. `LIVE` appears only next to an actual reading:
with no reading the board says "no reading", and nothing can trip.

```mermaid
flowchart LR
  OM[Open-Meteo forecast] -->|LIVE tmin| IW[IngestWeatherFn]
  ERA[ERA5 1991-2020 archive] -->|build_normals.py, once| NJ[normals_delhi.json]
  NJ -->|DERIVED normal| IW
  ST[Staff: button or voice] -->|SIMULATED beds| SS[(ShelterStatusTable)]
  SS --> IW
  IW --> WR[(WeatherReadingsTable)]
  IW -->|trip| SFN[Step Functions]
```

## Architecture

**1 · Decide (no AI).** EventBridge Scheduler runs `IngestWeatherFn` every 30 minutes. It classifies the
night with the IMD rule and checks every zone. A trip first writes the incident `zone#night` to
`IncidentsTable` with a conditional put; only if that succeeds does it start a Step Functions execution,
so a second run the same night starts nothing.

```mermaid
flowchart LR
  S[EventBridge Scheduler<br/>rate 30 min] --> I[IngestWeatherFn]
  I --> R{imd_rule + tripwire}
  R -->|cold wave AND zone at 0 beds| E[conditional put zone#night<br/>then StartExecution]
  R -->|otherwise| N[record reading, no alert]
```

**2 · Dispatch.** The state machine writes the brief, then offers the incident to up to three volunteers
in turn, waiting on each with `.waitForTaskToken`.

```mermaid
flowchart LR
  B[DispatchBriefFn<br/>Bedrock Nova Lite] -->|valid| P[Polly hi-IN audio]
  B -->|invalid, slow, error| T[Hindi template] --> P
  P --> V[NotifyVolunteerFn<br/>Telegram]
  V --> A{AwaitAck<br/>waitForTaskToken}
  A -->|timeout, decline, undeliverable| X[next volunteer]
  X -->|3 tried| C[coordinator alerted]
  A -->|claimed| D{AwaitDelivered}
  D --> OK[DELIVERED]
  D -->|timeout| OD[DELIVERY_OVERDUE]
```

**3 · Report back.** Telegram calls `TelegramWebhookFn` through API Gateway. Taps become a conditional
DynamoDB write (one winner) and then `SendTaskSuccess`. Voice notes go to S3 and an async Transcribe
job; EventBridge fires `TranscribeDoneFn` on completion, and the staff member confirms the parsed number
with one tap. Nothing polls.

```mermaid
flowchart LR
  TG[Telegram] -->|secret header| WH[TelegramWebhookFn]
  WH -->|tap| CW[(IncidentsTable<br/>conditional claim)] --> ST[SendTaskSuccess]
  WH -->|voice| S3[(S3)] --> TR[Transcribe batch]
  TR -->|EventBridge state change| TD[TranscribeDoneFn] -->|confirm button| TG
```

**The board.** CloudFront serves a static page from a private S3 bucket (OAC). On an AWS account that is
not yet verified for CloudFront, deploy with `WebHosting=api` and `BoardFn` serves the same four files (with the favicon)
from the HTTP API instead ([decision P4](docs/decisions.md)). Either way it polls `GET /api/status`
(`StatusFn`) every 10 seconds and has three views: Overview, Shelters and Incidents.

### The 9-step flow

1. Scheduler runs `IngestWeatherFn` (every 30 min, Asia/Kolkata).
2. It fetches tonight's minimum (`LIVE`) and looks up the normal (`DERIVED`).
3. `imd_rule` sets the level: `NORMAL`, `COLD_WAVE` or `SEVERE`.
4. `tripwire` checks each zone: every shelter fresh and at 0 free beds.
5. On a trip it writes the incident once per zone per night (conditional put), then starts an execution.
6. `DispatchBriefFn` writes the Hindi brief (Bedrock or template) and Polly audio.
7. `NotifyVolunteerFn` sends it with buttons; the state machine waits on the task token.
8. No claim in time: next volunteer; after three, the coordinator is alerted.
9. Claimed: wait for "Delivered"; a timeout marks the incident overdue.

## The IMD rule

Thresholds from the [IMD cold wave FAQ](https://internal.imd.gov.in/section/nhac/dynamic/faq.pdf), plains
station, implemented in [`imd_rule.py`](src/rb_shared/imd_rule.py):

| Condition | Level |
| --- | --- |
| Minimum above 10°C | `NORMAL` (rule not applied) |
| Departure −4.5°C to above −6.4°C, or minimum ≤ 4°C | `COLD_WAVE` |
| Departure ≤ −6.4°C, or minimum ≤ 2°C | `SEVERE` |

The FAQ lists −6.4 in both departure bands; exactly −6.4 is treated as `SEVERE`, the safer reading. When
both bases apply, the more severe level wins. Golden values: [`test_imd_rule.py`](tests/unit/test_imd_rule.py).

## Failure handling

Each line is checked by a unit test that runs in CI.

| Failure | What happens | Test |
| --- | --- | --- |
| Bedrock errors, times out, or returns text without the zone, tmin and count | Hindi template goes out; `BriefFallbackUsed` metric | `test_brief_validator.py::test_bedrock_timeout_falls_back`, `::test_rejected_bedrock_output_falls_back_to_template` |
| `DispatchBriefFn` itself crashes | Step Functions `Catch` → static brief | `test_statemachine.py::test_bedrock_failure_falls_back_to_a_static_brief` |
| Kill switch on, or unreadable | Bedrock skipped | `test_brief_validator.py::test_kill_switch_skips_bedrock`, `::test_unreadable_kill_switch_also_skips_bedrock` |
| Shelter report older than 6 h | Counts as unknown, never as full; zone cannot trip; staff nudged | `test_tripwire.py::test_stale_report_is_not_full`, `test_ingest_weather.py::test_stale_shelter_blocks_the_trip_and_nudges_staff` |
| No temperature reading | Never trips, even with a forced demo level | `test_ingest_weather.py::test_missing_temperature_never_trips` |
| Second run the same night | No second execution | `test_ingest_weather.py::test_second_run_the_same_night_is_deduplicated` |
| Telegram retries an update | One `SendTaskSuccess` | `test_webhook_auth.py::test_replayed_update_id_calls_send_task_success_exactly_once` |
| Two volunteers tap together | One winner, the other told it is taken | `test_webhook_auth.py::test_double_tap_with_new_update_ids_has_one_winner` |
| Late tap after escalation | Rejected | `test_webhook_auth.py::test_late_tap_after_escalation_is_rejected` |
| Volunteer has blocked the bot | Telegram 403 → task failure → next volunteer | `test_notify_volunteer.py::test_telegram_403_becomes_undeliverable_task_failure` |
| Transcribe fails or finds no number | Quick buttons: 0 / 1–5 / 6+ | `test_transcribe_done.py::test_failed_job_shows_quick_buttons` |
| Forged webhook call | 401, nothing happens | `test_webhook_auth.py::test_wrong_or_missing_secret_is_401_and_does_nothing` |

## Safety and cost

- **Webhook:** Telegram's secret-token header checked with `hmac.compare_digest`; a missing secret fails
  closed (503). Every authenticated request gets 200 so Telegram does not start a retry storm.
- **Idempotency:** Powertools idempotency on `update_id`; claims are conditional DynamoDB writes; task
  tokens live in `IncidentsTable`, never in button data.
- **IAM:** one role per function, no `Action: "*"`. `Resource: "*"` only where AWS offers no narrower ARN:
  starting a Transcribe job, Polly synthesis, `SendTaskSuccess`/`SendTaskFailure` (they take no resource
  type; a call needs a one-time task token from this account) and the state machine's log-delivery calls. Bedrock is
  limited to the Nova Lite profile and model.
  In S3 the webhook can touch only `voice/` and `transcripts/`. Checked by `test_template.py`.
- **Secrets:** bot token and webhook secret are SSM SecureString, created by `bootstrap_secrets.py`,
  never in git or in the template. The status API schema blocks chat IDs and transcripts.
- **Cost:** USD 10/month AWS Budget (alert at 80%), API throttle of 10 requests/s (burst 20), voice notes
  expire after 7 days, 15 s voice cap, kill switch (`python scripts/kill_switch.py on`). The webhook has
  no reserved concurrency: a new account's limit of 10 must stay unreserved ([decision P5](docs/decisions.md)).
- **Alarms:** Step Functions `ExecutionsFailed` > 0 and Lambda `Errors` > 3 email the budget address.
- **Observability:** Powertools Logger, Tracer (X-Ray) and Metrics in namespace `RainBasera`:
  `TripwireFired`, `VolunteerEscalated`, `BriefFallbackUsed`, `TranscriptionFailed`.

## Run the checks

```bash
python -m pip install -r requirements-dev.txt
ruff check .
cfn-lint --include-checks I --regions ap-south-1 -- template.yaml
python -m pytest -q
```

The tests mock AWS with moto and botocore Stubber and stub every network call, so they need no AWS
account. The same steps run in CI on every push.

## Deploy

Full runbook for Windows PowerShell 5.1: [`docs/DEPLOY.md`](docs/DEPLOY.md). In short:

```bash
python scripts/bootstrap_secrets.py
sam build
sam deploy --parameter-overrides "BudgetAlertEmail=you@example.com"
python scripts/set_webhook.py
python scripts/seed_shelters.py --reset
python scripts/deploy_web.py
```

Where the build departs from the design doc ([`docs/blueprint.md`](docs/blueprint.md)), the reason is
logged in [`docs/decisions.md`](docs/decisions.md).

## Limitations

- The cold-wave level is a single-point approximation of the IMD criteria, **not** an official IMD
  declaration. IMD also applies spatial and duration conditions.
- The normal is derived from ERA5 reanalysis on a 0.25° grid, not from IMD station normals.
- Shelters, bed counts and volunteers are simulated. There is no DUSIB integration.
- On the deployed account, Bedrock and Transcribe were still blocked by new-account verification on
  20 Dec: briefs used the Hindi template fallback and staff voice notes were not transcribed (buttons
  still work). The dispatch, escalation and delivery loop ran live end to end.
- The Hindi bed-count parser handles common phrasings only; anything else falls back to buttons.
- One weather point for all of Delhi; zones differ only in shelters.
- Lambda code uses only pure-Python dependencies (Powertools and the standard library), so it builds
  on Windows for arm64.

## Repository map

```
src/rb_shared/       rule, tripwire, models, Telegram, Hindi templates, config
src/<function>/      one folder per Lambda (6)
statemachine/        dispatch.asl.json
contracts/           JSON schemas and examples shared by code and tests
scripts/             deploy, seed, demo and normals scripts (Python, no shell)
web/                 status board (plain HTML, CSS, JS; no build step, no external requests);
                     board.py serves it from the API when WebHosting=api
tests/unit/          pytest suite (moto, Stubber)
docs/                blueprint, decisions log, deploy runbook
submission/          writeup and video script
```

## Credits

| Component | Use | License |
| --- | --- | --- |
| [Powertools for AWS Lambda (Python)](https://github.com/aws-powertools/powertools-lambda-python) | logging, tracing, metrics, idempotency, parameters | MIT-0 |
| boto3 / botocore | AWS SDK (provided by the Lambda runtime) | Apache-2.0 |
| [Open-Meteo](https://open-meteo.com/) | forecast and ERA5 archive data | data CC BY 4.0 |
| ERA5 (Copernicus Climate Change Service, Hersbach et al. 2020) | reanalysis behind the normals | Copernicus licence |
| pytest, moto, ruff, cfn-lint, jsonschema, PyYAML | development and CI only | MIT / Apache-2.0 / MIT-0 |
| Logo | generated with Google Gemini; `web/favicon.svg` redrawn from it | project's own |
| Demo video poster photos | generated with Google Gemini | project's own |
| Demo video voiceover | Piper TTS, voice `en_US-ljspeech-high` | Piper 1.9 (piper1-gpl): GPL-3.0, used as a tool only; voice: public domain (LJ Speech) |

Project code: MIT, see [LICENSE](LICENSE).
