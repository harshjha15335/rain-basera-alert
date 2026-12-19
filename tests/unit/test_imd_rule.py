"""Golden values for the IMD cold-wave rule (blueprint section 3)."""

import pytest

from rb_shared.imd_rule import ImdLevel, MissingReading, Region, classify

GOLDEN = [
    # tmin, normal, expected level, expected basis, expected departure
    (12.0, 18.5, ImdLevel.NORMAL, "ABOVE_GATE", -6.5),  # above the 10 deg C gate: departure ignored
    (10.0, 14.5, ImdLevel.COLD_WAVE, "DEPARTURE", -4.5),
    (9.0, 13.0, ImdLevel.NORMAL, "NONE", -4.0),  # below gate, departure too small
    (8.0, 14.4, ImdLevel.SEVERE, "DEPARTURE", -6.4),  # -6.4 boundary -> SEVERE
    (6.0, 12.6, ImdLevel.SEVERE, "DEPARTURE", -6.6),
    (4.0, 6.0, ImdLevel.COLD_WAVE, "ACTUAL_LE_4", -2.0),
    (2.1, 5.0, ImdLevel.COLD_WAVE, "ACTUAL_LE_4", -2.9),
    (2.0, 3.0, ImdLevel.SEVERE, "ACTUAL_LE_2", -1.0),
    (5.0, 10.0, ImdLevel.COLD_WAVE, "DEPARTURE", -5.0),
    (3.0, 10.0, ImdLevel.SEVERE, "DEPARTURE", -7.0),  # departure beats actual
    (3.4, 7.9, ImdLevel.COLD_WAVE, "ACTUAL_LE_4+DEPARTURE", -4.5),  # both bases agree
    (1.5, 9.0, ImdLevel.SEVERE, "ACTUAL_LE_2+DEPARTURE", -7.5),
]


@pytest.mark.parametrize("tmin,normal,level,basis,departure", GOLDEN)
def test_golden(tmin, normal, level, basis, departure):
    r = classify(tmin, normal)
    assert r.level is level
    assert r.basis == basis
    assert r.departure_c == pytest.approx(departure)


def test_missing_tmin_raises():
    with pytest.raises(MissingReading):
        classify(None, 8.0)


def test_missing_normal_uses_actual_basis_only():
    assert classify(3.0, None).level is ImdLevel.COLD_WAVE
    assert classify(7.0, None).level is ImdLevel.NORMAL
    assert classify(7.0, None).departure_c is None


def test_gate_is_inclusive_at_10():
    r = classify(10.0, 20.0)
    assert r.below_gate is True
    assert r.level is ImdLevel.SEVERE  # departure -10.0


def test_just_above_gate_is_normal():
    r = classify(10.1, 20.0)
    assert r.below_gate is False
    assert r.level is ImdLevel.NORMAL


def test_rounding_half_up_avoids_float_drift():
    # 9.95 rounds to 10.0 (below gate); 14.45 rounds to 14.5 -> departure exactly -4.5
    r = classify(9.95, 14.45)
    assert r.tmin_c == 10.0
    assert r.normal_c == 14.5
    assert r.level is ImdLevel.COLD_WAVE


def test_departure_just_short_of_band():
    assert classify(9.0, 13.4).level is ImdLevel.NORMAL  # -4.4


@pytest.mark.parametrize(
    "tmin,normal,level",
    [
        (1.0, 6.0, ImdLevel.NORMAL),  # above the 0 deg C hills gate
        (0.0, 5.0, ImdLevel.COLD_WAVE),  # departure -5.0
        (-3.0, -2.0, ImdLevel.NORMAL),  # no actual-minimum basis in hills
        (-8.0, -1.0, ImdLevel.SEVERE),  # departure -7.0
    ],
)
def test_hills(tmin, normal, level):
    assert classify(tmin, normal, Region.HILLS).level is level


def test_accepts_strings_and_ints():
    assert classify("4", 6).level is ImdLevel.COLD_WAVE


def test_to_dict_is_json_ready():
    d = classify(3.4, 7.9).to_dict()
    assert d == {
        "level": "COLD_WAVE",
        "tmin_c": 3.4,
        "normal_c": 7.9,
        "departure_c": -4.5,
        "basis": "ACTUAL_LE_4+DEPARTURE",
        "below_gate": True,
        "region": "PLAINS",
    }
