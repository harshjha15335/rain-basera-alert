"""Point the Telegram bot at the deployed webhook: python scripts/set_webhook.py

Reads ApiUrl from the stack outputs and the bot token + webhook secret from SSM (SecureString),
then calls setWebhook with secret_token and allowed_updates=[message, callback_query].
Neither secret is printed.

    --info     only show getWebhookInfo
    --delete   remove the webhook
"""

from __future__ import annotations

import argparse
import sys

import _common

from rb_shared import telegram

TOKEN_PARAM = "/rainbasera/telegram/bot_token"
SECRET_PARAM = "/rainbasera/telegram/webhook_secret"


def _secure(ssm, name: str) -> str:
    try:
        return ssm.get_parameter(Name=name, WithDecryption=True)["Parameter"]["Value"]
    except ssm.exceptions.ParameterNotFound:
        raise SystemExit(f"{name} is missing: run python scripts/bootstrap_secrets.py first") from None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    _common.add_aws_args(parser)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--info", action="store_true")
    mode.add_argument("--delete", action="store_true")
    args = parser.parse_args(argv)

    sess = _common.session(args)
    ssm = sess.client("ssm")
    token = _secure(ssm, TOKEN_PARAM)
    try:
        if args.delete:
            telegram._call(token, "deleteWebhook", {"drop_pending_updates": True})
            print("webhook deleted")
        elif not args.info:
            url = _common.stack_outputs(sess, args.stack)["ApiUrl"].rstrip("/") + "/tg/webhook"
            telegram._call(
                token,
                "setWebhook",
                {
                    "url": url,
                    "secret_token": _secure(ssm, SECRET_PARAM),
                    "allowed_updates": ["message", "callback_query"],
                    "drop_pending_updates": True,
                    "max_connections": 5,
                },
            )
            print(f"webhook set: {url}")
        info = telegram._call(token, "getWebhookInfo")
    except telegram.TelegramError as exc:
        print(f"Telegram refused: {exc}", file=sys.stderr)
        return 1
    print(f"  url: {info.get('url') or '(none)'}")
    print(f"  pending updates: {info.get('pending_update_count', 0)}")
    if info.get("last_error_message"):
        print(f"  last error: {info['last_error_message']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
