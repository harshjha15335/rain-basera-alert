"""Build the DERIVED climatological normals for Delhi: src/rb_shared/normals_delhi.json.

Run once, from the repo root, with network access:

    python scripts/build_normals.py

Source: Open-Meteo historical archive, ERA5 reanalysis only (``models=era5``, 0.25 deg grid),
daily ``temperature_2m_min`` for 1991-01-01 .. 2020-12-31 in Asia/Kolkata days.

Method: for every calendar day MM-DD, the mean of all daily minimums whose date lies within
+-7 days of MM-DD in any year 1991..2020 (a 15-day window, about 450 values). Only dates inside
1991-2020 are used, so the windows at the very start and end of the period are slightly shorter.
29 Feb is the mean of the 28 Feb and 1 Mar normals. Values are rounded half-up to 0.1 deg C.

This is a gridded reanalysis normal, NOT an IMD station normal. It is labelled DERIVED everywhere.

If the archive cannot be reached, or the response is incomplete, the script exits non-zero and
writes nothing. It never writes placeholder values.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
LATITUDE = 28.58
LONGITUDE = 77.21
TIMEZONE = "Asia/Kolkata"
MODEL = "era5"
START = date(1991, 1, 1)
END = date(2020, 12, 31)
HALF_WINDOW_DAYS = 7
# Refuse to build if more than this share of daily values is missing.
MAX_MISSING_FRACTION = 0.01
# Physically plausible range for a Delhi daily-minimum normal, deg C.
PLAUSIBLE_C = (-5.0, 35.0)

OUT_PATH = Path(__file__).resolve().parents[1] / "src" / "rb_shared" / "normals_delhi.json"
USER_AGENT = "rain-basera-alert/build_normals (open-source hackathon project)"


class BuildError(RuntimeError):
    """The normals could not be built from real data. Nothing is written."""


def calendar_keys() -> list[str]:
    """All 366 MM-DD keys in calendar order, 02-29 included."""
    leap = date(2000, 1, 1)
    return [(leap + timedelta(days=i)).strftime("%m-%d") for i in range(366)]


def _round1(value: float) -> float:
    return float(Decimal(str(value)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def compute_normals(
    days: Sequence[str],
    tmin: Sequence[float | None],
    start: date = START,
    end: date = END,
    half_window: int = HALF_WINDOW_DAYS,
) -> tuple[dict[str, float], dict[str, int]]:
    """Pure computation, no I/O. Returns ({MM-DD: normal_c}, {MM-DD: sample_count}).

    ``days`` are ISO dates and ``tmin`` the matching daily minimums (None = missing).
    """
    if len(days) != len(tmin):
        raise BuildError("time and temperature arrays differ in length")
    by_date: dict[date, float] = {}
    for d, v in zip(days, tmin, strict=True):
        if v is not None:
            by_date[date.fromisoformat(d)] = float(v)

    normals: dict[str, float] = {}
    counts: dict[str, int] = {}
    for key in calendar_keys():
        if key == "02-29":
            continue
        month, day = int(key[:2]), int(key[3:])
        total, n = 0.0, 0
        for year in range(start.year, end.year + 1):
            centre = date(year, month, day)
            for offset in range(-half_window, half_window + 1):
                d = centre + timedelta(days=offset)
                if start <= d <= end and d in by_date:
                    total += by_date[d]
                    n += 1
        if n == 0:
            raise BuildError(f"no data in the window for {key}")
        normals[key] = total / n
        counts[key] = n

    normals["02-29"] = (normals["02-28"] + normals["03-01"]) / 2
    counts["02-29"] = min(counts["02-28"], counts["03-01"])  # an average of two windows, not a new sample
    ordered = {k: _round1(normals[k]) for k in calendar_keys()}
    return ordered, {k: counts[k] for k in calendar_keys()}


def check_response(payload: Mapping) -> tuple[list[str], list[float | None]]:
    """Validate the archive response and return (days, tmin)."""
    if payload.get("error"):
        raise BuildError(f"Open-Meteo error: {payload.get('reason')}")
    daily = payload.get("daily") or {}
    days, tmin = daily.get("time"), daily.get("temperature_2m_min")
    if not days or not tmin:
        raise BuildError("response has no daily temperature_2m_min")
    expected = (END - START).days + 1
    if len(days) != expected or days[0] != START.isoformat() or days[-1] != END.isoformat():
        raise BuildError(f"expected {expected} days {START}..{END}, got {len(days)} ({days[0]}..{days[-1]})")
    unit = (payload.get("daily_units") or {}).get("temperature_2m_min")
    if unit != "°C":
        raise BuildError(f"unexpected unit {unit!r}")
    missing = sum(v is None for v in tmin)
    if missing / expected > MAX_MISSING_FRACTION:
        raise BuildError(f"{missing} of {expected} daily values are missing")
    return days, tmin


def check_normals(normals: Mapping[str, float]) -> None:
    """Sanity checks on the result: complete, plausible, and seasonal."""
    if list(normals) != calendar_keys():
        raise BuildError("normals do not cover all 366 calendar days in order")
    lo, hi = PLAUSIBLE_C
    bad = {k: v for k, v in normals.items() if not lo <= v <= hi}
    if bad:
        raise BuildError(f"implausible normals: {bad}")
    jan = sum(v for k, v in normals.items() if k.startswith("01-")) / 31
    jun = sum(v for k, v in normals.items() if k.startswith("06-")) / 30
    if not jan + 10 < jun:
        raise BuildError(f"no winter/summer contrast (Jan {jan:.1f}, Jun {jun:.1f}): wrong data?")


def fetch(retries: int = 3, timeout: float = 60.0) -> dict:
    query = urllib.parse.urlencode(
        {
            "latitude": LATITUDE,
            "longitude": LONGITUDE,
            "start_date": START.isoformat(),
            "end_date": END.isoformat(),
            "daily": "temperature_2m_min",
            "timezone": TIMEZONE,
            "models": MODEL,
        }
    )
    request = urllib.request.Request(f"{ARCHIVE_URL}?{query}", headers={"User-Agent": USER_AGENT})
    last: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")[:300]
            last = BuildError(f"HTTP {exc.code} from Open-Meteo: {body}")
            if exc.code < 500 and exc.code != 429:
                break
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            last = exc
        if attempt < retries:
            time.sleep(2**attempt)
    raise BuildError(f"could not reach the Open-Meteo archive after {retries} attempts: {last}")


def build_document(payload: Mapping, normals: Mapping[str, float], counts: Mapping[str, int]) -> dict:
    return {
        "data_label": "DERIVED",
        "units": "degC",
        "description": "Climatological mean daily minimum temperature for Delhi, per calendar day. "
        "Gridded ERA5 reanalysis, not an IMD station normal.",
        "source": {
            "provider": "Open-Meteo historical weather API",
            "endpoint": ARCHIVE_URL,
            "dataset": "ERA5 reanalysis (Copernicus Climate Change Service, ECMWF)",
            "model_param": MODEL,
            "variable": "temperature_2m_min (daily)",
            "requested_point": {"latitude": LATITUDE, "longitude": LONGITUDE},
            "grid_cell": {
                "latitude": payload.get("latitude"),
                "longitude": payload.get("longitude"),
                "elevation_m": payload.get("elevation"),
            },
            "timezone": TIMEZONE,
            "period": {"start": START.isoformat(), "end": END.isoformat()},
            "license": "Open-Meteo data CC BY 4.0; contains modified Copernicus Climate Change Service "
            "information (ERA5).",
        },
        "method": {
            "statistic": "arithmetic mean of daily minimum temperature",
            "window": f"+-{HALF_WINDOW_DAYS} days around each calendar day, pooled over all years "
            f"{START.year}-{END.year} ({2 * HALF_WINDOW_DAYS + 1}-day window)",
            "edges": "only dates inside the period are used, so windows at the period's first and last "
            "days are slightly shorter",
            "feb_29": "mean of the 02-28 and 03-01 normals",
            "rounding": "half-up to 0.1 degC",
            "samples_per_day": {"min": min(counts.values()), "max": max(counts.values())},
            "script": "scripts/build_normals.py",
        },
        "generated_at": datetime.now(UTC).replace(microsecond=0).isoformat(),
        "normals": dict(normals),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, default=OUT_PATH, help=f"output file (default {OUT_PATH})")
    args = parser.parse_args(argv)
    try:
        payload = fetch()
        days, tmin = check_response(payload)
        normals, counts = compute_normals(days, tmin)
        check_normals(normals)
    except BuildError as exc:
        print(f"build_normals: FAILED, nothing written. {exc}", file=sys.stderr)
        return 1

    doc = build_document(payload, normals, counts)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    cell = doc["source"]["grid_cell"]
    print(f"wrote {args.out} ({len(normals)} days, grid cell {cell['latitude']}, {cell['longitude']})")
    for key in ("01-01", "01-15", "02-29", "06-01", "12-19", "12-20", "12-31"):
        print(f"  {key}: {normals[key]} degC (n={counts[key]})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
