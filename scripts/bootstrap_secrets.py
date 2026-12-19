"""Create the Telegram secrets (SecureString) and the volunteer list in SSM. Run before `sam deploy`.

    python scripts/bootstrap_secrets.py --volunteers volunteers.local.json

* /rainbasera/telegram/bot_token: asked for with a hidden prompt (never a command-line argument,
  so it stays out of shell history). Paste the token from @BotFather.
* /rainbasera/telegram/webhook_secret: generated here, and kept on re-runs unless you pass
  --rotate-webhook-secret (then run scripts/set_webhook.py again).
* /rainbasera/volunteers: read from a local JSON file that is git-ignored, because chat ids are
  personal identifiers and this repo is public. See volunteers.example.json.

CloudFormation cannot create SecureString parameters, which is why this script exists.
Secret values are never printed.
"""

from __future__ import annotations

import argparse
import getpass
import json
import re
import secrets
import sys
from pathlib import Path

import _common

from rb_shared.models import ContractError, DispatchConfig, Volunteer

TOKEN_PARAM = "/rainbasera/telegram/bot_token"
SECRET_PARAM = "/rainbasera/telegram/webhook_secret"
VOLUNTEERS_PARAM = "/rainbasera/volunteers"
BOT_TOKEN_RE = re.compile(r"^[0-9]{8,10}:[A-Za-z0-9_-]{35}$")
# Telegram secret_token: 1-256 characters of A-Z, a-z, 0-9, _ and -.
WEBHOOK_SECRET_RE = re.compile(r"^[A-Za-z0-9_-]{1,256}$")


def new_webhook_secret() -> str:
    value = secrets.token_urlsafe(48)  # 64 URL-safe characters
    assert WEBHOOK_SECRET_RE.match(value)
    return value


def load_volunteers(path: Path) -> str:
    """Validate the volunteer file against the DispatchInput rules; return compact JSON for SSM."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        vols = tuple(Volunteer.from_dict(v) for v in data["volunteers"])
        coordinator = Volunteer.from_dict(data["coordinator"])
        cfg = DispatchConfig(vols, coordinator)
    except (OSError, json.JSONDecodeError, KeyError, TypeError, ContractError) as exc:
        raise SystemExit(f"{path}: not a valid volunteer file ({exc}). See volunteers.example.json.") from exc
    return json.dumps(
        {"volunteers": [v.to_dict() for v in cfg.volunteers], "coordinator": coordinator.to_dict()},
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _exists(ssm, name: str) -> bool:
    try:
        ssm.get_parameter(Name=name)  # no WithDecryption: we only check that it exists
        return True
    except ssm.exceptions.ParameterNotFound:
        return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    _common.add_aws_args(parser)
    parser.add_argument("--volunteers", type=Path, help="JSON file with volunteers + coordinator")
    parser.add_argument("--skip-token", action="store_true", help="keep the stored bot token")
    parser.add_argument("--rotate-webhook-secret", action="store_true")
    args = parser.parse_args(argv)
    ssm = _common.session(args).client("ssm")

    if not args.skip_token:
        token = getpass.getpass("Telegram bot token from @BotFather (input hidden): ").strip()
        if not BOT_TOKEN_RE.match(token):
            print(
                "That does not look like a bot token (digits:35 characters). Nothing written.",
                file=sys.stderr,
            )
            return 1
        ssm.put_parameter(Name=TOKEN_PARAM, Value=token, Type="SecureString", Overwrite=True)
        print(f"stored {TOKEN_PARAM} (SecureString)")

    if args.rotate_webhook_secret or not _exists(ssm, SECRET_PARAM):
        ssm.put_parameter(Name=SECRET_PARAM, Value=new_webhook_secret(), Type="SecureString", Overwrite=True)
        print(f"stored a new {SECRET_PARAM} (SecureString). Run scripts/set_webhook.py after deploy.")
    else:
        print(f"kept the existing {SECRET_PARAM}")

    if args.volunteers:
        value = load_volunteers(args.volunteers)
        ssm.put_parameter(Name=VOLUNTEERS_PARAM, Value=value, Type="String", Overwrite=True)
        print(f"stored {VOLUNTEERS_PARAM} ({len(json.loads(value)['volunteers'])} volunteers + coordinator)")
    elif not _exists(ssm, VOLUNTEERS_PARAM):
        print(f"warning: {VOLUNTEERS_PARAM} is not set; dispatches fail closed until you pass --volunteers")
    return 0


if __name__ == "__main__":
    sys.exit(main())
