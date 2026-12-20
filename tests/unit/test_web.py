"""Static checks on the board (web/) and scripts/deploy_web.py against moto S3 + a CloudFront Stubber."""

from __future__ import annotations

import importlib
import re
import sys

import boto3
from botocore.stub import ANY, Stubber

from .conftest import ROOT

WEB = ROOT / "web"
HTML = (WEB / "index.html").read_text(encoding="utf-8")
JS = (WEB / "app.js").read_text(encoding="utf-8")
CSS = (WEB / "styles.css").read_text(encoding="utf-8")

sys.path.insert(0, str(ROOT / "scripts"))
deploy_web = importlib.import_module("deploy_web")
_common = importlib.import_module("_common")


def test_board_polls_status_every_10_seconds():
    assert re.search(r"POLL_MS\s*=\s*10000\b", JS)
    assert '"/api/status"' in JS and 'cache: "no-store"' in JS


def test_board_never_renders_api_data_as_html():
    assert "innerHTML" not in JS and "outerHTML" not in JS and "insertAdjacentHTML" not in JS
    assert "eval(" not in JS and "document.write" not in JS


def test_board_shows_every_data_label_and_the_demo_ribbon():
    for label in (
        "LIVE",
        "DERIVED",
        "SIMULATED",
        "STALE",
        "DEMO MODE",
        "KILL SWITCH ON",
        "Template fallback",
    ):
        assert label in HTML + JS, label
    assert 'id="demo-ribbon"' in HTML and "data.demo_mode" in JS


def test_board_is_mobile_first_and_self_contained():
    assert 'name="viewport" content="width=device-width, initial-scale=1"' in HTML
    assert "@media (min-width: 768px)" in CSS  # bottom nav and one column below that
    assert not re.search(r"https?://", HTML + CSS + JS)  # no CDN, fonts or trackers


def test_board_states_that_shelters_are_demo_data():
    assert "not real shelters" in HTML and "not an official IMD declaration" in HTML


class _Session:
    def __init__(self, s3, cloudfront):
        self._clients = {"s3": s3, "cloudfront": cloudfront}

    def client(self, name, **_):
        return self._clients[name]


def test_deploy_web_uploads_no_cache_and_invalidates(stack, monkeypatch, capsys):
    s3 = stack.session.client("s3")
    s3.create_bucket(Bucket="rb-web-test", CreateBucketConfiguration={"LocationConstraint": "ap-south-1"})
    cloudfront = boto3.client("cloudfront", region_name="us-east-1")
    outputs = {
        "WebBucketName": "rb-web-test",
        "DistributionId": "E2TESTDIST",
        "WebUrl": "https://d111.cloudfront.net",
    }
    monkeypatch.setattr(_common, "stack_outputs", lambda sess, name: outputs)
    monkeypatch.setattr(_common, "session", lambda args: _Session(s3, cloudfront))

    with Stubber(cloudfront) as stub:
        stub.add_response(
            "create_invalidation",
            {
                "Invalidation": {
                    "Id": "I1",
                    "Status": "InProgress",
                    "CreateTime": "2026-12-19T00:00:00Z",
                    "InvalidationBatch": {"Paths": {"Quantity": 1, "Items": ["/*"]}, "CallerReference": "x"},
                }
            },
            {
                "DistributionId": "E2TESTDIST",
                "InvalidationBatch": {"Paths": {"Quantity": 1, "Items": ["/*"]}, "CallerReference": ANY},
            },
        )
        assert deploy_web.main(["--region", "ap-south-1"]) == 0
        stub.assert_no_pending_responses()

    for key, ctype in (
        ("index.html", "text/html"),
        ("app.js", "text/javascript"),
        ("styles.css", "text/css"),
    ):
        head = s3.head_object(Bucket="rb-web-test", Key=key)
        assert head["CacheControl"] == "no-cache" and head["ContentType"].startswith(ctype)
    body = s3.get_object(Bucket="rb-web-test", Key="index.html")["Body"].read().decode("utf-8")
    assert body == HTML
    assert "I1" in capsys.readouterr().out


def test_live_badge_only_next_to_a_reading():
    """Seen in the local run: LIVE sat next to "—" when Open-Meteo returned nothing."""
    assert "w.tmin_tonight_c === null" in JS and '"no reading"' in JS


def test_board_respects_reduced_motion_and_uses_accessible_inks():
    """The pulsing dot stops for reduced motion; small accent text uses the darker AA inks."""
    assert "prefers-reduced-motion: reduce" in CSS
    assert "--ink-warm" in CSS and "--ink-amber" in CSS


def _board():
    sys.path.insert(0, str(WEB))
    try:
        return importlib.import_module("board")
    finally:
        sys.path.remove(str(WEB))


def test_board_fn_serves_exactly_the_four_files_with_security_headers():
    board = _board()
    for path, name, ctype in (
        ("/", "index.html", "text/html"),
        ("/index.html", "index.html", "text/html"),
        ("/app.js", "app.js", "text/javascript"),
        ("/styles.css", "styles.css", "text/css"),
        ("/favicon.svg", "favicon.svg", "image/svg+xml"),
    ):
        resp = board.handler({"rawPath": path}, None)
        assert resp["statusCode"] == 200, path
        assert resp["body"] == (WEB / name).read_text(encoding="utf-8")
        assert resp["headers"]["content-type"].startswith(ctype)
        assert resp["headers"]["cache-control"] == "no-cache"
        assert "default-src 'self'" in resp["headers"]["content-security-policy"]
        assert resp["headers"]["x-content-type-options"] == "nosniff"
    for path in ("/board.py", "/../template.yaml", "/api/other", "/.git/config"):
        resp = board.handler({"rawPath": path}, None)
        assert resp["statusCode"] == 404 and resp["body"] == "not found", path


def test_deploy_web_never_uploads_board_code():
    names = {p.name for p in deploy_web.files(WEB)}
    assert {"index.html", "app.js", "styles.css", "favicon.svg"} <= names and "board.py" not in names


def test_deploy_web_in_api_mode_only_prints_the_url(monkeypatch, capsys):
    outputs = {"ApiUrl": "https://abc.execute-api.ap-south-1.amazonaws.com", "WebUrl": "https://abc.example/"}
    monkeypatch.setattr(_common, "stack_outputs", lambda sess, name: outputs)
    monkeypatch.setattr(_common, "session", lambda args: None)  # any AWS call would fail
    assert deploy_web.main(["--region", "ap-south-1"]) == 0
    out = capsys.readouterr().out
    assert "WebHosting=api" in out and "https://abc.example/" in out
