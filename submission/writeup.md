# Rain Basera Alert: Cold-Night Shelter Tripwire

## Problem

On a Delhi cold-wave night, people who cannot get a night-shelter (rain basera) bed sleep outside in
temperatures that can kill. When every shelter in a zone is full, a coordinator has to get a volunteer
out with blankets and find space, quickly. Today that runs on phone calls, and nothing escalates when a
call goes unanswered.

## What I built

A serverless tripwire. Every 30 minutes it reads tonight's real Delhi minimum temperature, applies the
IMD cold-wave rule in plain Python, and checks shelter bed reports. If it is a cold-wave night and every
shelter in a zone reports 0 free beds, it sends a volunteer a Hindi text and voice brief on Telegram,
escalates to the next volunteer if nobody claims it in time, alerts the coordinator after three, and
closes only when the volunteer confirms delivery. Shelter staff update bed counts with a button or a
Hindi voice note. A status board shows tonight's reading, every shelter and every incident.

Code decides, AI words: only `imd_rule.py` and `tripwire.py` decide whether to alert. Bedrock writes the
wording, and a fixed Hindi template replaces it whenever Bedrock fails. Stale bed reports (older than
6 hours) count as unknown, never as full, so a zone with a stale report cannot trip.

## Live test on AWS (20 Dec, ap-south-1)

- **Worked end to end:** a forced SEVERE night in demo mode tripped one zone; Step Functions sent V1 the
  Hindi brief with buttons, V1's 15 s timeout passed and V1's late tap was refused; V2 claimed and confirmed
  delivery; the incident closed. A zone with a stale report did not trip, and the kill-switch run used the
  fixed Hindi template.
- **Integrated but blocked by new-account verification:** Amazon Bedrock (Nova Lite) returned
  `ValidationException: Operation not allowed`, so every brief used the Hindi template fallback, which is
  the designed path. Amazon Transcribe returned `SubscriptionRequiredException`, so staff voice notes could
  not be transcribed; staff can still report beds with buttons. Both are covered by unit tests with stubbed
  AWS clients.

## Where AWS fits

| Service | Role |
| --- | --- |
| AWS SAM / CloudFormation | the whole stack from one `template.yaml`, in ap-south-1 (Mumbai) |
| EventBridge Scheduler | runs the weather check every 30 minutes |
| AWS Lambda (Python 3.12, arm64) | six functions: ingest, Telegram webhook, transcription result, brief, notify, status API |
| AWS Step Functions | dispatch workflow: `.waitForTaskToken` per volunteer, escalation, delivery timeout |
| Amazon DynamoDB | shelters, incidents (conditional writes for one winner), weather readings, idempotency |
| Amazon Bedrock (Nova Lite) | wording of the Hindi brief only, validated before use |
| Amazon Polly | Hindi audio of the brief |
| Amazon Transcribe | Hindi voice notes from shelter staff (batch, result via EventBridge, no polling) |
| Amazon S3 + CloudFront | voice and audio media; the status board behind Origin Access Control (or served by a small Lambda on the HTTP API while CloudFront awaits account verification) |
| Amazon API Gateway (HTTP API) | Telegram webhook and `GET /api/status` |
| SSM Parameter Store | bot token and webhook secret (SecureString), kill switch, demo mode |
| CloudWatch, X-Ray, AWS Budgets | Powertools logs, traces and metrics; two alarms; a USD 10/month budget |

## Data: what is real

- **LIVE:** tonight's Delhi minimum temperature, from the Open-Meteo forecast API.
- **DERIVED:** the normal for the date, from ERA5 1991–2020 reanalysis via the Open-Meteo archive
  (mean of a ±7-day window), and the departure from it.
- **SIMULATED:** shelter names, bed counts and volunteer replies.

The cold-wave level is a single-point approximation of the IMD criteria, not an official IMD declaration.

## AI tools used

- **Claude (Claude Code):** architecture blueprint, code generation, tests and documentation.
- **Google Gemini:** generated the logo image, the demo video's script draft and its poster photos; the board's SVG icon was redrawn from it.
- **Piper TTS** (open source, run locally; voice `en_US-ljspeech-high`, public domain): the demo video's English voiceover.
