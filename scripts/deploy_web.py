"""Upload the status board to the web bucket and invalidate CloudFront: python scripts/deploy_web.py

index.html, app.js and styles.css go up with Cache-Control: no-cache, so a redeploy shows on the
next poll; then a CloudFront invalidation of /* clears anything already cached at the edge.
Bucket and distribution come from the stack outputs (WebBucketName, DistributionId). With
WebHosting=api there is neither: BoardFn serves the board from the HTTP API, and `sam deploy` already
shipped it, so this script only prints the URL.
"""

from __future__ import annotations

import argparse
import mimetypes
import sys
import time
from pathlib import Path

import _common

WEB_DIR = Path(__file__).resolve().parents[1] / "web"
NO_CACHE = {"index.html", "app.js", "styles.css"}
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
}


def files(web_dir: Path) -> list[Path]:
    found = sorted(
        p
        for p in web_dir.rglob("*")
        if p.is_file() and not p.name.startswith(".") and p.suffix != ".py" and "__pycache__" not in p.parts
    )  # board.py is BoardFn's code, not a page
    if not any(p.name == "index.html" for p in found):
        raise SystemExit(f"{web_dir} has no index.html")
    return found


def upload(s3, bucket: str, web_dir: Path) -> list[str]:
    keys = []
    for path in files(web_dir):
        key = path.relative_to(web_dir).as_posix()
        ctype = (
            CONTENT_TYPES.get(path.suffix) or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        )
        cache = "no-cache" if key in NO_CACHE else "public, max-age=3600"
        s3.put_object(Bucket=bucket, Key=key, Body=path.read_bytes(), ContentType=ctype, CacheControl=cache)
        keys.append(key)
        print(f"  {key:12} {ctype:28} {cache}")
    return keys


def invalidate(cloudfront, distribution_id: str) -> str:
    resp = cloudfront.create_invalidation(
        DistributionId=distribution_id,
        InvalidationBatch={
            "Paths": {"Quantity": 1, "Items": ["/*"]},
            "CallerReference": f"deploy-web-{int(time.time())}",
        },
    )
    return resp["Invalidation"]["Id"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    _common.add_aws_args(parser)
    args = parser.parse_args(argv)

    sess = _common.session(args)
    out = _common.stack_outputs(sess, args.stack)
    if "WebBucketName" not in out:
        print("WebHosting=api: BoardFn serves the board from the HTTP API; sam deploy already shipped it.")
        print(f"board: {out.get('WebUrl', '(see WebUrl output)')}")
        return 0
    bucket, distribution = out["WebBucketName"], out["DistributionId"]
    print(f"uploading {WEB_DIR} to s3://{bucket}/")
    upload(sess.client("s3"), bucket, WEB_DIR)
    inv = invalidate(sess.client("cloudfront"), distribution)
    print(f"invalidation {inv} on {distribution} (usually under a minute)")
    print(f"board: {out.get('WebUrl', '(see WebUrl output)')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
