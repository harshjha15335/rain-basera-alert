"""Turn the Bedrock kill switch on or off: python scripts/kill_switch.py on|off|status

on: DispatchBriefFn skips Bedrock and every brief uses TEMPLATE_HI (metric BriefFallbackUsed).
Functions cache the flag for up to 30 seconds.
"""

from __future__ import annotations

import argparse
import sys

import _common

PARAM = "/rainbasera/kill_switch"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("state", choices=["on", "off", "status"])
    _common.add_aws_args(parser)
    args = parser.parse_args(argv)
    ssm = _common.session(args).client("ssm")
    if args.state != "status":
        ssm.put_parameter(Name=PARAM, Value=args.state, Type="String", Overwrite=True)
    value = ssm.get_parameter(Name=PARAM)["Parameter"]["Value"]
    print(f"{PARAM} = {value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
