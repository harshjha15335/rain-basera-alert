"""Loader for the DERIVED Delhi normals (normals_delhi.json, built by scripts/build_normals.py).

The file is packaged with every function (CodeUri: src/) and read once per container.
Look the normal up by ``target_date``, the date of the morning that ends the night
(see ``rb_shared.models.target_date_for_night``), not by the night date.
"""

from __future__ import annotations

import json
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any

__all__ = [
    "NORMALS_PATH",
    "NormalsError",
    "load_normals",
    "normal_for",
    "normals_metadata",
]

NORMALS_PATH = Path(__file__).with_name("normals_delhi.json")
_EXPECTED_DAYS = 366


class NormalsError(RuntimeError):
    """The normals file is missing or malformed. Callers classify with normal_c=None (actual basis only)."""


def _validate(doc: Any) -> dict[str, Any]:
    if not isinstance(doc, dict):
        raise NormalsError("normals file is not a JSON object")
    if doc.get("data_label") != "DERIVED":
        raise NormalsError(f"normals must be labelled DERIVED, got {doc.get('data_label')!r}")
    for key in ("source", "method"):
        if not isinstance(doc.get(key), dict):
            raise NormalsError(f"normals file has no {key!r} block")
    normals = doc.get("normals")
    if not isinstance(normals, dict) or len(normals) != _EXPECTED_DAYS or "02-29" not in normals:
        raise NormalsError(f"normals must cover all {_EXPECTED_DAYS} calendar days")
    for k, v in normals.items():
        if isinstance(v, bool) or not isinstance(v, int | float):
            raise NormalsError(f"normal for {k} is not a number: {v!r}")
    return doc


@lru_cache(maxsize=4)
def load_normals(path: Path = NORMALS_PATH) -> dict[str, Any]:
    """Parse and validate the normals file once per container."""
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise NormalsError(f"{path} not found; run python scripts/build_normals.py") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise NormalsError(f"cannot read {path}: {exc}") from exc
    return _validate(doc)


def normal_for(target: date | str, path: Path = NORMALS_PATH) -> float:
    """Normal minimum (deg C) for a calendar date. Accepts a date or an ISO string (YYYY-MM-DD)."""
    d = date.fromisoformat(target) if isinstance(target, str) else target
    return float(load_normals(path)["normals"][d.strftime("%m-%d")])


def normals_metadata(path: Path = NORMALS_PATH) -> dict[str, Any]:
    """The source/method/provenance fields, for logs and the README."""
    doc = load_normals(path)
    return {k: v for k, v in doc.items() if k != "normals"}
