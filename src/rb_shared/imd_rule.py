"""IMD cold-wave classification for a single station.

Pure function, no I/O. "Code decides, AI words": this module alone decides
the cold-wave level; Bedrock only rewords its output.

Thresholds come from the IMD Cold Wave FAQ
(https://internal.imd.gov.in/section/nhac/dynamic/faq.pdf):

* Cold wave is considered only when the minimum temperature is
  <= 10 deg C (plains) or <= 0 deg C (hills).
* Departure from normal: -4.5 to -6.4 deg C -> cold wave,
  -6.4 deg C or less -> severe cold wave.
* Actual minimum (plains stations only): <= 4 deg C -> cold wave,
  <= 2 deg C -> severe cold wave.

Notes:
* The FAQ lists -6.4 in both departure bands. We treat exactly -6.4 as
  SEVERE, the safer reading.
* When both bases apply, the more severe level wins.
* This is a single-point approximation. IMD *declares* a cold wave using
  further spatial and time conditions, so the result must never be shown
  as an official IMD declaration.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum

__all__ = [
    "GATE_C",
    "ImdLevel",
    "ImdResult",
    "MissingReading",
    "Region",
    "classify",
]


class ImdLevel(StrEnum):
    NORMAL = "NORMAL"
    COLD_WAVE = "COLD_WAVE"
    SEVERE = "SEVERE"
    UNKNOWN = "UNKNOWN"  # never produced by classify(); used by callers when data is missing


class Region(StrEnum):
    PLAINS = "PLAINS"
    HILLS = "HILLS"


class MissingReading(ValueError):
    """Raised when there is no minimum temperature to classify."""


# Minimum temperature at or below which cold-wave criteria are considered at all.
GATE_C: dict[Region, Decimal] = {
    Region.PLAINS: Decimal("10.0"),
    Region.HILLS: Decimal("0.0"),
}

# Departure-from-normal thresholds (deg C, negative = colder than normal).
DEP_COLD_WAVE = Decimal("-4.5")
DEP_SEVERE = Decimal("-6.4")

# Actual-minimum thresholds, plains stations only.
ACTUAL_COLD_WAVE = Decimal("4.0")
ACTUAL_SEVERE = Decimal("2.0")

_RANK = {ImdLevel.NORMAL: 0, ImdLevel.COLD_WAVE: 1, ImdLevel.SEVERE: 2}
_TENTH = Decimal("0.1")


def _round1(value: float | int | Decimal | str) -> Decimal:
    """Round half-up to 0.1 using Decimal, so 14.45 -> 14.5 and no float drift."""
    return Decimal(str(value)).quantize(_TENTH, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class ImdResult:
    level: ImdLevel
    tmin_c: float
    normal_c: float | None
    departure_c: float | None
    basis: str  # e.g. "DEPARTURE", "ACTUAL_LE_4", "ACTUAL_LE_2+DEPARTURE", "ABOVE_GATE", "NONE"
    below_gate: bool  # tmin at or below the 10 deg C (plains) / 0 deg C (hills) gate
    region: Region

    def to_dict(self) -> dict:
        return {
            "level": self.level.value,
            "tmin_c": self.tmin_c,
            "normal_c": self.normal_c,
            "departure_c": self.departure_c,
            "basis": self.basis,
            "below_gate": self.below_gate,
            "region": self.region.value,
        }


def classify(
    tmin_c: float | int | Decimal | str | None,
    normal_c: float | int | Decimal | str | None,
    region: Region = Region.PLAINS,
) -> ImdResult:
    """Classify one night's minimum temperature against the IMD cold-wave criteria.

    Args:
        tmin_c: forecast or observed minimum temperature, deg C. Required.
        normal_c: climatological normal minimum for the date, deg C. If None,
            only the actual-minimum basis is evaluated.
        region: PLAINS (Delhi) or HILLS. The actual-minimum basis applies
            to plains only.

    Raises:
        MissingReading: if tmin_c is None.
    """
    if tmin_c is None:
        raise MissingReading("tmin_c is required")

    tmin = _round1(tmin_c)
    normal = _round1(normal_c) if normal_c is not None else None
    departure = (tmin - normal) if normal is not None else None
    below_gate = tmin <= GATE_C[region]

    def result(level: ImdLevel, basis: str) -> ImdResult:
        return ImdResult(
            level=level,
            tmin_c=float(tmin),
            normal_c=float(normal) if normal is not None else None,
            departure_c=float(departure) if departure is not None else None,
            basis=basis,
            below_gate=below_gate,
            region=region,
        )

    if not below_gate:
        return result(ImdLevel.NORMAL, "ABOVE_GATE")

    candidates: list[tuple[ImdLevel, str]] = []

    if departure is not None:
        if departure <= DEP_SEVERE:
            candidates.append((ImdLevel.SEVERE, "DEPARTURE"))
        elif departure <= DEP_COLD_WAVE:
            candidates.append((ImdLevel.COLD_WAVE, "DEPARTURE"))

    if region is Region.PLAINS:
        if tmin <= ACTUAL_SEVERE:
            candidates.append((ImdLevel.SEVERE, "ACTUAL_LE_2"))
        elif tmin <= ACTUAL_COLD_WAVE:
            candidates.append((ImdLevel.COLD_WAVE, "ACTUAL_LE_4"))

    if not candidates:
        return result(ImdLevel.NORMAL, "NONE")

    top = max(_RANK[level] for level, _ in candidates)
    level = next(lvl for lvl, _ in candidates if _RANK[lvl] == top)
    basis = "+".join(sorted(b for lvl, b in candidates if _RANK[lvl] == top))
    return result(level, basis)
