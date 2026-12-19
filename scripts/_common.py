"""Shared helpers for the operator scripts (run from the repo root: python scripts/<name>.py)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))  # makes rb_shared importable from the scripts

DEFAULT_REGION = "ap-south-1"
DEFAULT_STACK = "rain-basera"


def add_aws_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--region", default=DEFAULT_REGION, help=f"AWS Region (default {DEFAULT_REGION})")
    parser.add_argument("--profile", default=None, help="AWS CLI profile (default: your default credentials)")
    parser.add_argument(
        "--stack", default=DEFAULT_STACK, help=f"CloudFormation stack (default {DEFAULT_STACK})"
    )


def session(args: argparse.Namespace):
    import boto3

    return boto3.Session(profile_name=args.profile, region_name=args.region)


def stack_outputs(sess, stack: str) -> dict[str, str]:
    """OutputKey -> OutputValue for a deployed stack."""
    cfn = sess.client("cloudformation")
    try:
        stacks = cfn.describe_stacks(StackName=stack)["Stacks"]
    except cfn.exceptions.ClientError as exc:
        raise SystemExit(f"cannot read stack {stack!r}: {exc}. Has `sam deploy` finished?") from exc
    return {o["OutputKey"]: o["OutputValue"] for o in stacks[0].get("Outputs", [])}
