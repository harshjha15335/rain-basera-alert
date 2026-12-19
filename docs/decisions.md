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

## Still to do in later phases

- `TranscribeDoneFn` politely rejects a confirmed count above the shelter's capacity instead of crashing on the model check (Phase 3).
- `statemachine/dispatch.asl.json` is written in Phase 3. `sam validate` passes without it, but `sam build` needs it.
- Check at first deploy: `states:SendTaskSuccess`/`SendTaskFailure` are scoped to the state machine ARN. If AWS rejects task-token calls with AccessDenied, that scoping is the first thing to check.
