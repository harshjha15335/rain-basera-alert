"""DERIVED normals: the committed file, the loader, and the builder's maths (no network)."""

from __future__ import annotations

import importlib.util
import json
from datetime import date, timedelta
from pathlib import Path

import pytest

from rb_shared import normals as nm
from rb_shared.imd_rule import ImdLevel, classify
from rb_shared.models import target_date_for_night

ROOT = Path(__file__).resolve().parents[2]


def _load_builder():
    spec = importlib.util.spec_from_file_location("build_normals", ROOT / "scripts" / "build_normals.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


bn = _load_builder()


# --------------------------------------------------------------------------- committed file + loader


def test_committed_file_is_complete_and_labelled():
    doc = nm.load_normals()
    assert doc["data_label"] == "DERIVED"
    assert list(doc["normals"]) == bn.calendar_keys()
    assert doc["source"]["model_param"] == "era5"
    assert doc["source"]["period"] == {"start": "1991-01-01", "end": "2020-12-31"}
    assert "15-day window" in doc["method"]["window"]


def test_committed_file_passes_the_builders_own_checks():
    bn.check_normals(nm.load_normals()["normals"])


def test_committed_feb29_is_the_mean_of_its_neighbours():
    n = nm.load_normals()["normals"]
    assert n["02-29"] == pytest.approx((n["02-28"] + n["03-01"]) / 2, abs=0.051)


def test_normal_for_accepts_date_and_string():
    assert nm.normal_for("2026-12-20") == nm.normal_for(date(2026, 12, 20))
    assert nm.normal_for("2028-02-29") == nm.load_normals()["normals"]["02-29"]


def test_tonights_normal_uses_the_morning_after():
    night = "2026-12-19"
    assert nm.normal_for(target_date_for_night(night)) == nm.load_normals()["normals"]["12-20"]


def test_normal_feeds_classify():
    normal = nm.normal_for("2026-12-20")
    assert classify(normal - 4.5, normal).level in (ImdLevel.COLD_WAVE, ImdLevel.SEVERE)
    assert classify(normal - 1.0, normal).level is not ImdLevel.SEVERE


def test_metadata_excludes_the_table():
    meta = nm.normals_metadata()
    assert "normals" not in meta and meta["data_label"] == "DERIVED"


def _write(tmp_path: Path, doc) -> Path:
    p = tmp_path / "n.json"
    p.write_text(json.dumps(doc), encoding="utf-8")
    return p


def _valid_doc() -> dict:
    return {
        "data_label": "DERIVED",
        "source": {},
        "method": {},
        "normals": dict.fromkeys(bn.calendar_keys(), 10.0),
    }


def test_loader_accepts_a_valid_file(tmp_path):
    assert nm.normal_for("2026-01-05", _write(tmp_path, _valid_doc())) == 10.0


@pytest.mark.parametrize(
    "breakage",
    [
        lambda d: d.update(data_label="LIVE"),
        lambda d: d.pop("source"),
        lambda d: d["normals"].pop("02-29"),
        lambda d: d["normals"].update({"01-01": "cold"}),
        lambda d: d["normals"].update({"01-01": True}),
    ],
)
def test_loader_rejects_malformed_files(tmp_path, breakage):
    doc = _valid_doc()
    breakage(doc)
    with pytest.raises(nm.NormalsError):
        nm.load_normals(_write(tmp_path, doc))


def test_loader_reports_a_missing_file(tmp_path):
    with pytest.raises(nm.NormalsError, match="build_normals"):
        nm.load_normals(tmp_path / "absent.json")


# --------------------------------------------------------------------------- builder maths


def _series(start: date, end: date, value_for):
    days, vals = [], []
    d = start
    while d <= end:
        days.append(d.isoformat())
        vals.append(value_for(d))
        d += timedelta(days=1)
    return days, vals


S, E = date(2001, 1, 1), date(2003, 12, 31)


def test_constant_series_gives_constant_normals():
    normals, counts = bn.compute_normals(*_series(S, E, lambda d: 7.0), start=S, end=E)
    assert set(normals.values()) == {7.0}
    assert counts["06-15"] == 3 * 15  # 3 years x 15-day window


def test_window_is_plus_minus_seven_days():
    # 10 degC on 10 Jun only, 0 elsewhere: visible from 03 Jun to 17 Jun, not on 02 or 18 Jun.
    days, vals = _series(S, E, lambda d: 10.0 if (d.month, d.day) == (6, 10) else 0.0)
    normals, _ = bn.compute_normals(days, vals, start=S, end=E)
    assert normals["06-03"] == normals["06-17"] == round(10 / 15, 1)
    assert normals["06-02"] == normals["06-18"] == 0.0


def test_window_wraps_across_the_new_year():
    # A spike on 28 Dec reaches 01 Jan of the next year (4 days later), except after the last year.
    days, vals = _series(S, E, lambda d: 15.0 if (d.month, d.day) == (12, 28) else 0.0)
    normals, counts = bn.compute_normals(days, vals, start=S, end=E)
    assert normals["01-01"] > 0
    assert counts["01-01"] == 3 * 15 - 7  # no data before S


def test_feb29_is_mean_of_neighbours():
    days, vals = _series(S, E, lambda d: float(d.timetuple().tm_yday % 7))
    normals, _ = bn.compute_normals(days, vals, start=S, end=E)
    assert normals["02-29"] == pytest.approx((normals["02-28"] + normals["03-01"]) / 2, abs=0.051)


def test_missing_values_are_skipped_not_zeroed():
    days, vals = _series(S, E, lambda d: None if d.day == 15 else 5.0)
    normals, counts = bn.compute_normals(days, vals, start=S, end=E)
    assert set(normals.values()) == {5.0}
    assert counts["06-15"] == 3 * 14


def test_rounding_is_half_up():
    assert bn._round1(8.25) == 8.3
    assert bn._round1(8.15) == 8.2


def test_check_response_rejects_short_or_gappy_data():
    days, vals = _series(bn.START, bn.END, lambda d: 10.0)
    good = {"daily": {"time": days, "temperature_2m_min": vals}, "daily_units": {"temperature_2m_min": "°C"}}
    assert bn.check_response(good)[0] == days
    short = {**good, "daily": {"time": days[:-1], "temperature_2m_min": vals[:-1]}}
    with pytest.raises(bn.BuildError):
        bn.check_response(short)
    gappy_vals = [None if i % 50 == 0 else v for i, v in enumerate(vals)]  # 2% missing
    with pytest.raises(bn.BuildError):
        bn.check_response({**good, "daily": {"time": days, "temperature_2m_min": gappy_vals}})
    with pytest.raises(bn.BuildError):
        bn.check_response({"error": True, "reason": "bad model"})


def test_check_normals_rejects_flat_or_absurd_tables():
    with pytest.raises(bn.BuildError, match="contrast"):
        bn.check_normals(dict.fromkeys(bn.calendar_keys(), 15.0))
    absurd = dict.fromkeys(bn.calendar_keys(), 15.0)
    absurd["06-01"] = 80.0
    with pytest.raises(bn.BuildError, match="implausible"):
        bn.check_normals(absurd)


def test_network_failure_writes_nothing(tmp_path, monkeypatch, capsys):
    def boom(*_a, **_k):
        raise bn.BuildError("could not reach the Open-Meteo archive")

    monkeypatch.setattr(bn, "fetch", boom)
    out = tmp_path / "normals.json"
    assert bn.main(["--out", str(out)]) == 1
    assert not out.exists()
    assert "nothing written" in capsys.readouterr().err
