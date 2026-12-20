# Deploy and demo runbook (Windows PowerShell 5.1)

One command per line. PowerShell 5.1 has no `&&`; run each line on its own. Everything targets
`ap-south-1` and the stack `rain-basera` (set in `samconfig.toml` and the scripts' defaults).

Nothing in the repo deploys by itself. These are the steps you run.

## 0. Prerequisites (once)

- Python 3.12 (`py -3.12 --version`). `sam build` packages with the local Python, so it must match the
  `python3.12` runtime.
- AWS CLI v2 and AWS SAM CLI (MSI installers), and a profile for your account.
- A Telegram bot from @BotFather. Keep the token out of files and chat; the bootstrap script asks
  for it with a hidden prompt and stores it as an SSM SecureString.

```powershell
cd rain-basera-alert
```
```powershell
git checkout claude/youthful-heisenberg-h6xwe9
```
```powershell
py -3.12 -m venv .venv
```
```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
```
```powershell
.\.venv\Scripts\Activate.ps1
```
```powershell
python -m pip install -r requirements-dev.txt
```
```powershell
python -m pytest -q
```
```powershell
aws sts get-caller-identity --region ap-south-1
```

If you use a named profile, add `--profile NAME` to the `aws`/`sam` commands and to every
`python scripts/...` command below (the scripts accept `--profile`).

## 1. Secrets, build, deploy

```powershell
python scripts/bootstrap_secrets.py
```
Paste the bot token at the hidden prompt. It stores `/rainbasera/telegram/bot_token` and a generated
`/rainbasera/telegram/webhook_secret` (both SecureString) and prints neither.

```powershell
sam validate --lint
```
```powershell
sam build
```
```powershell
sam deploy --parameter-overrides "BudgetAlertEmail=you@example.com"
```
Use your real address. Review the change set and answer `y`. The first deploy takes several minutes
(CloudFront is the slow part).

**If CloudFront is refused** (`Your account must be verified before you can add new CloudFront
resources`): serve the board from the HTTP API instead. Remove the failed stack first (it holds nothing;
the SSM secrets are not part of it):
```powershell
sam delete --stack-name rain-basera --region ap-south-1
```
```powershell
sam deploy --parameter-overrides "BudgetAlertEmail=you@example.com" "WebHosting=api"
```
Then `WebUrl` is the API URL, `deploy_web.py` only prints it, and every later redeploy needs the same
`WebHosting=api`. Once AWS Support verifies the account, deploy with `WebHosting=cloudfront` and run
`deploy_web.py` again.

About the Windows build: `src/requirements.txt` is pure Python except `wrapt` (pulled in by
`aws-lambda-powertools[tracer]` via `aws-xray-sdk`). A Windows build bundles wrapt's
`_wrappers.cp312-win_amd64.pyd`, which cannot load on arm64 Linux; wrapt catches that `ImportError`
and uses its pure-Python implementation. This was checked: with the Windows-resolved packages, all
six handlers import on Linux with tracing enabled (see `docs/decisions.md`, P1).

```powershell
python scripts/set_webhook.py
```
```powershell
python scripts/seed_shelters.py --reset
```
```powershell
python scripts/deploy_web.py
```
It prints the board URL (`WebUrl`). `/api/status` should answer within a minute of the invalidation.

## 2. Register people (needs the bot live)

Everyone (3 volunteers, 1 coordinator, shelter staff) opens the bot in Telegram and sends `/start`.
The bot replies with their chat id. The bot cannot message anyone who has not done this: Telegram
returns 403, and a volunteer who never sent `/start` is treated as "Undeliverable" and skipped.

```powershell
Copy-Item volunteers.example.json volunteers.local.json
```
```powershell
notepad volunteers.local.json
```
Replace the placeholder chat ids with the real ones, in escalation order. The file is git-ignored.

```powershell
python scripts/bootstrap_secrets.py --skip-token --volunteers volunteers.local.json
```
```powershell
python scripts/seed_shelters.py --reset --staff-chat-id "SH#DL-CENTRAL-03=STAFF_CHAT_ID"
```
Quote the argument: it contains `#`. Replace `STAFF_CHAT_ID` with the staff member's chat id.

## 3. Manual console checks

These need you in the AWS console or your inbox; no script can do them.

1. **Bedrock model access (ap-south-1).** Bedrock console, Region Asia Pacific (Mumbai), Model access:
   make sure Amazon Nova Lite is available to the account. If the page says access is granted
   automatically, nothing to do. Proof after a dispatch: the board shows `Brief: BEDROCK (Nova Lite)`.
   If an incident shows `Template fallback`, the DispatchBriefFn log line `brief_fallback` gives the
   reason, e.g. `bedrock_error:AccessDeniedException`.
2. **Alarm email confirmation.** The stack subscribes `BudgetAlertEmail` to the alarm SNS topic. AWS
   sends "AWS Notification - Subscription Confirmation"; click the link or the two alarms
   (state machine failures, webhook errors) notify nobody. The $10 budget's email needs no
   confirmation.
3. **Polly voice.** After the first dispatch, check the DispatchBriefFn logs for `polly_voice_failed`.
   If Kajal (neural) is not offered in ap-south-1, Aditi (standard) is used automatically.
4. **Volunteers sent `/start`.** Everyone in `volunteers.local.json` must have messaged the bot.
5. **Flags off.** `/rainbasera/demo_mode` is `false` and the kill switch is off (step 4 checks both).

## 4. Before recording

```powershell
python scripts/kill_switch.py status
```
```powershell
python scripts/demo_trip.py --dry-run
```
Warms every function. Expect `POST without secret -> 401` and `GET /api/status -> 200`.

## 5. Demo run

```powershell
python scripts/seed_shelters.py --reset --staff-chat-id "SH#DL-CENTRAL-03=STAFF_CHAT_ID"
```
```powershell
python scripts/demo_trip.py
```
Turns on demo mode (15 s ack timeout, 45 s delivery timeout, amber DEMO MODE ribbon) and forces
SEVERE on DL-CENTRAL while keeping the real LIVE temperature. The dispatch is marked `DEMO_FORCED`.

For the stale-report beat (a full zone with one report older than 6 h must not trip):

```powershell
python scripts/seed_shelters.py --full DL-SOUTH --stale "SH#DL-SOUTH-02"
```
```powershell
python scripts/demo_trip.py
```
DL-CENTRAL is deduplicated and DL-SOUTH does not trip: the board shows "Beds unknown" and the
Shelters view's "Stale only" filter shows the card with `STALE > 6 h`.

For the "Template fallback" beat (a second incident whose brief comes from the fixed template):

```powershell
python scripts/kill_switch.py on
```
```powershell
python scripts/seed_shelters.py --full DL-SOUTH
```
```powershell
python scripts/demo_trip.py
```
DL-CENTRAL is deduplicated (one incident per zone per night); DL-SOUTH trips with
`Template fallback` (Incidents view).

## 6. After recording

```powershell
python scripts/demo_trip.py --off
```
```powershell
python scripts/kill_switch.py off
```
```powershell
python scripts/seed_shelters.py --reset --staff-chat-id "SH#DL-CENTRAL-03=STAFF_CHAT_ID"
```

## 7. Tear down (after judging)

```powershell
python scripts/set_webhook.py --delete
```
```powershell
sam delete --stack-name rain-basera --region ap-south-1
```
`sam delete` cannot remove a non-empty S3 bucket. If it reports the media or web bucket, empty it in
the S3 console and run `sam delete` again. The SSM parameters written by `bootstrap_secrets.py` are
not part of the stack; delete `/rainbasera/telegram/bot_token`, `/rainbasera/telegram/webhook_secret`
and `/rainbasera/volunteers` in Systems Manager, Parameter Store, and revoke the token with
@BotFather (`/revoke`) if the repo or a screen recording ever showed it.
