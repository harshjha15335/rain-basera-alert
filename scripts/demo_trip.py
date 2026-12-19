"""Force a trip for the demo video: python scripts/demo_trip.py

1. Sets /rainbasera/demo_mode=true (15 s ack timeout, 45 s delivery timeout, DEMO MODE ribbon).
2. Invokes IngestWeatherFn with {"force_level": "SEVERE"}. The function honours it only while
   demo_mode is true; the real LIVE temperature is kept and the dispatch is marked DEMO_FORCED.
3. Prints what each zone decided and the execution ARN to watch in the Step Functions console.

Seed first (python scripts/seed_shelters.py --reset): one incident per zone per night, so a
second run the same night is deduplicated on purpose.

    --level COLD_WAVE   force COLD_WAVE instead of SEVERE
    --dry-run           warm every function (no writes, no dispatch, demo_mode untouched)
    --off               set demo_mode=false and stop (do this after recording)
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request

import _common

DEMO_PARAM = "/rainbasera/demo_mode"


def _invoke(lam, name: str, payload: dict) -> dict:
    resp = lam.invoke(FunctionName=name, Payload=json.dumps(payload).encode())
    body = json.loads(resp["Payload"].read() or b"{}")
    if resp.get("FunctionError"):
        raise SystemExit(f"{name} failed: {body.get('errorType')}: {body.get('errorMessage')}")
    return body


def _http_status(url: str, method: str = "GET") -> int:
    req = urllib.request.Request(url, data=b"{}" if method == "POST" else None, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code


def warm(lam, out: dict[str, str]) -> None:
    _invoke(lam, out["IngestWeatherFnName"], {"dry_run": True})
    print("  IngestWeatherFn   warm (dry run)")
    for key in ("DispatchBriefFnName", "NotifyVolunteerFnName", "TranscribeDoneFnName"):
        _invoke(lam, out[key], {"warmup": True})
        print(f"  {key[:-4]:17} warm")
    web, api = out["WebUrl"].rstrip("/"), out["ApiUrl"].rstrip("/")
    print(f"  StatusFn          GET /api/status -> {_http_status(web + '/api/status')}")
    code = _http_status(api + "/tg/webhook", "POST")
    print(f"  TelegramWebhookFn POST without secret -> {code} (401 expected)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    _common.add_aws_args(parser)
    parser.add_argument("--level", choices=["SEVERE", "COLD_WAVE"], default="SEVERE")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--off", action="store_true")
    args = parser.parse_args(argv)

    sess = _common.session(args)
    ssm = sess.client("ssm")
    if args.off:
        ssm.put_parameter(Name=DEMO_PARAM, Value="false", Type="String", Overwrite=True)
        print(f"{DEMO_PARAM} = false (functions pick it up within 30 s)")
        return 0

    out = _common.stack_outputs(sess, args.stack)
    lam = sess.client("lambda")
    if args.dry_run:
        print("warming functions:")
        warm(lam, out)
        return 0

    ssm.put_parameter(Name=DEMO_PARAM, Value="true", Type="String", Overwrite=True)
    print(f"{DEMO_PARAM} = true")
    result = _invoke(lam, out["IngestWeatherFnName"], {"force_level": args.level})
    weather = result.get("weather") or {}
    print(
        f"LIVE tmin {weather.get('tmin_tonight_c')} degC for {weather.get('target_date')}, "
        f"DERIVED normal {weather.get('normal_c')} degC, rule says {weather.get('imd_level')}; "
        f"forced {result.get('forced')}"
    )
    for zone in result.get("zones", []):
        print(
            f"  {zone['zone_id']:11} {zone.get('decision'):17} "
            f"{zone.get('action', '')} {zone.get('incident_id', '')}"
        )
    if not any(z.get("action") == "DISPATCHED" for z in result.get("zones", [])):
        print("no dispatch started (already ran tonight? run seed_shelters.py --reset first)")
    print(f"board: {out['WebUrl']}")
    print(f"state machine: {out['StateMachineArn']}")
    print("after recording: python scripts/demo_trip.py --off")
    return 0


if __name__ == "__main__":
    sys.exit(main())
