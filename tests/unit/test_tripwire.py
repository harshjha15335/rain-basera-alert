"""Tripwire rules: stale != full, dedupe key, night rollover."""

from datetime import UTC, datetime, timedelta

import pytest

from rb_shared.imd_rule import ImdLevel, classify
from rb_shared.tripwire import IST, Shelter, make_incident_id, night_date, zone_should_trip

ZONE = "DL-CENTRAL"
NOW = datetime(2026, 12, 20, 0, 40, tzinfo=IST)  # 12:40 AM IST, Sun 20 Dec
SEVERE = classify(2.0, 6.0)
COLD = classify(4.0, 6.0)
NORMAL_BELOW_GATE = classify(9.0, 12.0)  # NORMAL, but below 10 deg C
WARM = classify(14.0, 12.0)


def shelter(sid, beds, age_h=1.0, zone=ZONE):
    return Shelter(sid, zone, beds, NOW - timedelta(hours=age_h))


FULL_ZONE = [shelter("SH#1", 0), shelter("SH#2", 0), shelter("SH#3", 0)]


def test_full_zone_trips():
    d = zone_should_trip(SEVERE, ZONE, FULL_ZONE, NOW)
    assert d.trip and d.reason == "ZONE_FULL"
    assert d.total_free_beds == 0
    assert d.incident_id == "DL-CENTRAL#2026-12-19"


def test_cold_wave_also_trips():
    assert zone_should_trip(COLD, ZONE, FULL_ZONE, NOW).trip


def test_one_free_bed_does_not_trip():
    shelters = [shelter("SH#1", 0), shelter("SH#2", 1)]
    d = zone_should_trip(SEVERE, ZONE, shelters, NOW)
    assert not d.trip and d.reason == "BEDS_AVAILABLE" and d.total_free_beds == 1
    assert d.incident_id is None


def test_stale_report_is_not_full():
    shelters = [shelter("SH#1", 0), shelter("SH#2", 0, age_h=8)]
    d = zone_should_trip(SEVERE, ZONE, shelters, NOW)
    assert not d.trip
    assert d.reason == "STALE_REPORTS"
    assert d.stale_shelter_ids == ("SH#2",)


def test_exactly_six_hours_is_fresh():
    shelters = [shelter("SH#1", 0, age_h=6)]
    assert zone_should_trip(SEVERE, ZONE, shelters, NOW).trip


def test_missing_bed_count_is_stale():
    shelters = [shelter("SH#1", 0), Shelter("SH#2", ZONE, None, NOW)]
    d = zone_should_trip(SEVERE, ZONE, shelters, NOW)
    assert d.reason == "STALE_REPORTS" and d.stale_shelter_ids == ("SH#2",)


def test_future_timestamp_is_stale():
    shelters = [Shelter("SH#1", ZONE, 0, NOW + timedelta(minutes=30))]
    assert zone_should_trip(SEVERE, ZONE, shelters, NOW).reason == "STALE_REPORTS"


def test_small_clock_skew_is_fresh():
    shelters = [Shelter("SH#1", ZONE, 0, NOW + timedelta(minutes=2))]
    assert zone_should_trip(SEVERE, ZONE, shelters, NOW).trip


def test_warm_night_never_trips():
    d = zone_should_trip(WARM, ZONE, FULL_ZONE, NOW)
    assert not d.trip and d.reason == "WEATHER_NOT_COLD"


def test_below_gate_normal_needs_pre_alert():
    assert not zone_should_trip(NORMAL_BELOW_GATE, ZONE, FULL_ZONE, NOW).trip
    assert zone_should_trip(NORMAL_BELOW_GATE, ZONE, FULL_ZONE, NOW, pre_alert=True).trip


def test_pre_alert_does_not_fire_above_gate():
    assert not zone_should_trip(WARM, ZONE, FULL_ZONE, NOW, pre_alert=True).trip


def test_unknown_weather_never_trips():
    assert zone_should_trip(None, ZONE, FULL_ZONE, NOW).reason == "WEATHER_UNKNOWN"
    unknown = SEVERE.__class__(**{**SEVERE.__dict__, "level": ImdLevel.UNKNOWN})
    assert zone_should_trip(unknown, ZONE, FULL_ZONE, NOW).reason == "WEATHER_UNKNOWN"


def test_no_shelters_never_trips():
    assert zone_should_trip(SEVERE, ZONE, [], NOW).reason == "NO_SHELTERS"


@pytest.mark.parametrize(
    "moment,expected",
    [
        (datetime(2026, 12, 19, 23, 0, tzinfo=IST), "2026-12-19"),
        (datetime(2026, 12, 20, 0, 40, tzinfo=IST), "2026-12-19"),  # after midnight: same night
        (datetime(2026, 12, 20, 11, 59, tzinfo=IST), "2026-12-19"),
        (datetime(2026, 12, 20, 12, 0, tzinfo=IST), "2026-12-20"),  # noon starts the next night
    ],
)
def test_night_rollover(moment, expected):
    assert night_date(moment).isoformat() == expected


def test_dedupe_key_stable_across_midnight():
    before = datetime(2026, 12, 19, 23, 30, tzinfo=IST)
    after = datetime(2026, 12, 20, 1, 30, tzinfo=IST)
    assert make_incident_id(ZONE, before) == make_incident_id(ZONE, after)


def test_utc_input_converted_to_ist():

    # 19:10 UTC on 19 Dec = 00:40 IST on 20 Dec -> night of the 19th
    assert night_date(datetime(2026, 12, 19, 19, 10, tzinfo=UTC)).isoformat() == "2026-12-19"


def test_naive_datetime_rejected():
    with pytest.raises(ValueError):
        zone_should_trip(SEVERE, ZONE, FULL_ZONE, datetime(2026, 12, 20, 0, 40))  # noqa: DTZ001 (naive on purpose)


def test_wrong_zone_rejected():
    with pytest.raises(ValueError):
        zone_should_trip(SEVERE, ZONE, [shelter("SH#9", 0, zone="DL-SOUTH")], NOW)


def test_negative_beds_rejected():
    with pytest.raises(ValueError):
        zone_should_trip(SEVERE, ZONE, [shelter("SH#1", -1)], NOW)
