"""Serve the status board from the HTTP API when CloudFront is off (template parameter WebHosting=api).

AWS can refuse CloudFront on an unverified account. This handler serves exactly four files
(index.html, app.js, styles.css, favicon.svg) read once from its own folder, on the same origin as
/api/status, so app.js needs no change. Anything else is a 404. Standard library only.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
}
BODIES = {name: (HERE / name).read_text(encoding="utf-8") for name, _ in FILES.values()}

# What the CloudFront Managed-SecurityHeadersPolicy adds, plus a CSP: the board loads nothing external.
SECURITY_HEADERS = {
    "strict-transport-security": "max-age=31536000",
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "strict-origin-when-cross-origin",
    "content-security-policy": (
        "default-src 'self'; img-src 'self' data:; base-uri 'none'; "
        "form-action 'none'; frame-ancestors 'none'"
    ),
}


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    path = event.get("rawPath") or "/"
    found = FILES.get(path)
    if found is None:
        return {
            "statusCode": 404,
            "headers": {"content-type": "text/plain; charset=utf-8", **SECURITY_HEADERS},
            "body": "not found",
        }
    name, ctype = found
    return {
        "statusCode": 200,
        "headers": {"content-type": ctype, "cache-control": "no-cache", **SECURITY_HEADERS},
        "body": BODIES[name],
    }
