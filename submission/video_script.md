# Demo video script (target 2:50, hard limit 2:55)

Layout: screen capture on the left, phone (Telegram) mirrored on the right. Hindi lines get English
captions. Record 0:30–1:50 in one continuous take if you can. Commands are in
[`docs/DEPLOY.md`](../docs/DEPLOY.md), sections 4–6.

Three rules for every beat:
1. **No claims without proof on screen.** Every sentence points at something visible.
2. **Say which numbers are real.** Temperature LIVE, normal DERIVED, shelters and volunteers SIMULATED.
3. **Show failures, not only the happy path.** Escalation, double tap, stale report, Bedrock fallback.

| Time | On screen | Voiceover |
| --- | --- | --- |
| 0:00–0:12 | Text card "Delhi, 2 AM, 3°C", then the Overview | "A night-shelter coordinator in Delhi, on a cold-wave night. When every bed in a zone is full, someone has to send blankets, fast. Today that runs on phone calls." |
| 0:12–0:30 | Overview: point at the LIVE, DERIVED and SIMULATED tags in turn. Then `imd_rule.py` (thresholds) and `test_imd_rule.py` (the −6.4 boundary row) in the editor | "Tonight's minimum is live from Open-Meteo. The normal is derived from ERA5 1991–2020. The shelters are simulated, and the board says so. The IMD rule is plain Python with unit tests. Code decides; AI never decides whether to alert." |
| 0:30–0:52 | Phone: staff sends the voice note "अभी कोई जगह नहीं है". Bot replies "समझ रहे हैं…", ⏩ label with the real wait, then "✅ सही: 0 बेड", tap. Shelters view: the card drops to 0 | "Shelter staff install nothing. They send a Hindi voice note. Amazon Transcribe turns it into text, the parser reads the number, and staff confirm with one tap." |
| 0:52–1:10 | Zone is full, tripwire fires. Step Functions console, graph view, execution running. V1's phone: Hindi brief, Polly audio playing, buttons | "Cold wave plus zero free beds trips the alarm. Bedrock Nova Lite words a short Hindi brief, and Polly reads it aloud for volunteers on the move." |
| 1:10–1:30 | DEMO MODE ribbon visible. V1 does nothing; 15 s timer. Graph: `AwaitAck` → `NextVolunteer` → `PickVolunteer`. V2's phone buzzes | "No answer, so Step Functions escalates on its own. The real timeout is 10 minutes; demo mode shortens it to 15 seconds." |
| 1:30–1:50 | V2 taps "🚶 On my way" **twice**. Then "📦 Delivered"; graph reaches `MarkDelivered`. Incidents view: timeline Tripped → Volunteer 1 · no claim → Claimed by V2 → Delivered | "V2 claims it. The second tap is ignored: a conditional DynamoDB write means only one volunteer can win. It closes only when delivery is confirmed." |
| 1:50–2:02 | Shelters view, "Stale only" filter: one card with STALE > 6 h. Overview: South shows "Beds unknown", no incident | "A report older than six hours counts as unknown, never as full. A stale zone cannot trip; it would send blankets to beds that may be free." |
| 2:02–2:15 | Incidents view: second incident with "Template fallback". CloudWatch: `BriefFallbackUsed` = 1 | "If Bedrock is slow, wrong or switched off, a fixed Hindi template goes out instead, and a metric counts it. The alert never waits on AI." |
| 2:15–2:50 | Console proof, quick cuts (list below) | "All of it runs serverless in Mumbai, deployed from one SAM template: EventBridge Scheduler, Lambda, DynamoDB, Transcribe, Bedrock, Polly, Step Functions, API Gateway and CloudFront, traced with Powertools and X-Ray, tested in CI on every push." |
| 2:50–2:55 | End card: GitHub URL, live link, "Temperature LIVE · normal DERIVED · shelters SIMULATED" | "Real weather, simulated shelters. Code on GitHub." |

## Console proof shots (2:15–2:50, about 4 s each)

Region selector visibly on **Asia Pacific (Mumbai) ap-south-1** in every shot.

1. CloudFormation: stack `rain-basera`, status `CREATE_COMPLETE` or `UPDATE_COMPLETE`, Resources tab.
2. Step Functions: the escalation execution, graph with `NextVolunteer` and `MarkDelivered` green.
3. DynamoDB, `IncidentsTable` item: `status = DELIVERED`, `acked_by = V2`, and no `ack_token`.
4. CloudWatch metrics, namespace `RainBasera`: `TripwireFired`, `VolunteerEscalated`, `BriefFallbackUsed`.
5. CloudWatch Logs Insights on the `IngestWeatherFn` log group, showing the second run deduplicated:
   `fields @timestamp, message, incident_id | filter message = "incident_exists"`
6. X-Ray trace map: webhook → DynamoDB → Step Functions.
7. GitHub Actions: the latest `ci` run green.

## Screenshots for the repo (`submission/screenshots/`)

Take these on the deployed stack; they back the README.

- `stepfunctions-graph.png`: the escalation execution (shot 2)
- `dynamodb-incident.png`: the delivered incident item (shot 3)
- `cloudwatch-metrics.png`: the `RainBasera` metrics (shot 4)
- `xray-trace-map.png` (shot 6)
- `board-overview.png`, `board-incidents.png`: the board during the demo

## Before you hit record

- `python scripts/kill_switch.py status` shows off; `python scripts/demo_trip.py --dry-run` passes.
- Measure the real Transcribe wait once and use that number in the ⏩ label.
- Do not show the Telegram bot token, the SSM parameter values or volunteer chat IDs on screen.
- After recording: `demo_trip.py --off`, `kill_switch.py off`, reseed (DEPLOY.md section 6).
