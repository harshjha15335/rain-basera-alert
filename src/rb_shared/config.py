"""Runtime configuration: environment variables set by template.yaml, plus SSM Parameter Store.

Parameter layout (prefix ``/rainbasera``):

=============================  ============  =========================================
name                           type          owner
=============================  ============  =========================================
telegram/bot_token             SecureString  scripts/bootstrap_secrets.py
telegram/webhook_secret        SecureString  scripts/bootstrap_secrets.py
volunteers                     String JSON   scripts/bootstrap_secrets.py (chat ids stay out of git)
demo_mode                      String        template.yaml, flipped by scripts/demo_trip.py
kill_switch                    String        template.yaml, flipped by scripts/kill_switch.py
zones                          String JSON   template.yaml (ZonesConfig parameter)
=============================  ============  =========================================

Values are cached per container by Powertools: secrets and lists for 5 minutes, the two
flags for 30 seconds so a flip takes effect quickly.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any

from aws_lambda_powertools.utilities import parameters

from .models import ContractError, DispatchConfig, Volunteer

__all__ = [
    "FLAG_MAX_AGE_S",
    "SECRET_MAX_AGE_S",
    "ConfigError",
    "Zone",
    "bot_token",
    "demo_mode",
    "env",
    "kill_switch_on",
    "param_name",
    "volunteers",
    "webhook_secret",
    "zones",
]

SECRET_MAX_AGE_S = 300
FLAG_MAX_AGE_S = 30


class ConfigError(RuntimeError):
    """Missing or malformed configuration. Fail closed: never trip or dispatch on bad config."""


@dataclass(frozen=True)
class Zone:
    zone_id: str
    name_hi: str
    name_en: str = ""


def env(name: str) -> str:
    """A required environment variable (table names, bucket, state machine ARN)."""
    value = os.environ.get(name)
    if not value:
        raise ConfigError(f"environment variable {name} is not set")
    return value


def param_name(suffix: str) -> str:
    prefix = os.environ.get("PARAM_PREFIX", "/rainbasera").rstrip("/")
    return f"{prefix}/{suffix.lstrip('/')}"


def _get(
    suffix: str, *, decrypt: bool = False, max_age: int = SECRET_MAX_AGE_S, force_fetch: bool = False
) -> str:
    try:
        value = parameters.get_parameter(
            param_name(suffix), decrypt=decrypt, max_age=max_age, force_fetch=force_fetch
        )
    except parameters.exceptions.GetParameterError as exc:
        raise ConfigError(f"cannot read SSM parameter {param_name(suffix)}: {exc}") from exc
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"SSM parameter {param_name(suffix)} is empty")
    return value.strip()


def _get_json(suffix: str) -> Any:
    raw = _get(suffix)
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"SSM parameter {param_name(suffix)} is not valid JSON") from exc


def bot_token() -> str:
    return _get("telegram/bot_token", decrypt=True)


def webhook_secret() -> str:
    return _get("telegram/webhook_secret", decrypt=True)


def _flag(suffix: str, on_values: frozenset[str], fresh: bool = False) -> bool:
    return _get(suffix, max_age=FLAG_MAX_AGE_S, force_fetch=fresh).lower() in on_values


def demo_mode(fresh: bool = False) -> bool:
    """True only for an explicit 'true'. ``fresh`` skips the 30 s cache (used before a forced trip)."""
    return _flag("demo_mode", frozenset({"true"}), fresh)


def kill_switch_on() -> bool:
    return _flag("kill_switch", frozenset({"on", "true"}))


def zones() -> tuple[Zone, ...]:
    data = _get_json("zones")
    if not isinstance(data, list) or not data:
        raise ConfigError("/rainbasera/zones must be a non-empty JSON list")
    try:
        result = tuple(Zone(str(z["zone_id"]), str(z["name_hi"]), str(z.get("name_en", ""))) for z in data)
    except (KeyError, TypeError) as exc:
        raise ConfigError(f"/rainbasera/zones entry is malformed: {exc}") from exc
    if len({z.zone_id for z in result}) != len(result):
        raise ConfigError("/rainbasera/zones has duplicate zone_id values")
    return result


def volunteers() -> tuple[tuple[Volunteer, ...], Volunteer]:
    """(volunteers in escalation order, coordinator), validated against the DispatchInput rules."""
    data = _get_json("volunteers")
    try:
        vols = tuple(Volunteer.from_dict(v) for v in data["volunteers"])
        coordinator = Volunteer.from_dict(data["coordinator"])
    except (KeyError, TypeError, ContractError) as exc:
        raise ConfigError(f"/rainbasera/volunteers is malformed: {exc}") from exc
    try:  # reuse the contract checks (>= 3 volunteers, unique ids) without building a dispatch
        DispatchConfig(vols, coordinator)
    except ContractError as exc:
        raise ConfigError(f"/rainbasera/volunteers: {exc}") from exc
    return vols, coordinator
