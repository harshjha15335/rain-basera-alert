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

## Still to do in later phases

- `StatusFn` needs `ssm:GetParameter` on `/rainbasera/demo_mode`, `/rainbasera/kill_switch` and `/rainbasera/zones`. The blueprint's IAM table gives it DynamoDB only (Phase 2).
- `TranscribeDoneFn` politely rejects a confirmed count above the shelter's capacity instead of crashing on the model check (Phase 3).
