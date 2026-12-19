"""Lazily created AWS clients, one set per container. Tests call ``reset()`` inside moto."""

from __future__ import annotations

from functools import cache
from typing import Any

import boto3
from botocore.config import Config

__all__ = ["bedrock", "ddb", "polly", "reset", "s3", "sfn", "table", "transcribe"]

_DEFAULT = Config(connect_timeout=2, read_timeout=5, retries={"max_attempts": 2, "mode": "standard"})
# Blueprint section 5: Bedrock gets one attempt and an 8 s read timeout, then TEMPLATE_HI.
_BEDROCK = Config(connect_timeout=2, read_timeout=8, retries={"max_attempts": 1, "mode": "standard"})


@cache
def ddb() -> Any:
    return boto3.resource("dynamodb", config=_DEFAULT)


@cache
def table(name: str) -> Any:
    return ddb().Table(name)


@cache
def s3() -> Any:
    return boto3.client("s3", config=_DEFAULT)


@cache
def sfn() -> Any:
    return boto3.client("stepfunctions", config=_DEFAULT)


@cache
def transcribe() -> Any:
    return boto3.client("transcribe", config=_DEFAULT)


@cache
def polly() -> Any:
    return boto3.client("polly", config=_DEFAULT)


@cache
def bedrock() -> Any:
    return boto3.client("bedrock-runtime", config=_BEDROCK)


def reset() -> None:
    for fn in (ddb, table, s3, sfn, transcribe, polly, bedrock):
        fn.cache_clear()
