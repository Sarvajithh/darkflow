"""Serves the dashboard from the private site bucket through a Lambda function URL.

A stand-in for CloudFront while the AWS account waits for CloudFront verification. The bucket stays
private: only this function can read it, and it only hands out files, never lists them.
"""

import base64
import os

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8", ".json": "application/json",
    ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon",
}
TEXT = (".html", ".js", ".css", ".json", ".svg")

_s3 = None


def s3():
    global _s3
    if _s3 is None:
        import boto3  # imported here so the pure helpers below can be tested without boto3
        _s3 = boto3.client("s3")
    return _s3


def site_file(path: str) -> tuple[str, str, str] | None:
    """URL path -> (bucket key, content type, cache header), or None for anything we don't serve."""
    key = (path or "/").lstrip("/") or "index.html"
    if key.endswith("/"):
        key += "index.html"
    ext = os.path.splitext(key)[1].lower()
    if ".." in key or ext not in CONTENT_TYPES:
        return None
    # data/ changes at most a few times a night, so a minute of browser caching costs nothing and
    # keeps repeat visits from touching Lambda. The page itself changes only on deploy.
    cache = "public, max-age=60" if key.startswith("data/") or key == "config.json" else "public, max-age=300"
    return key, CONTENT_TYPES[ext], cache


def handler(event, context):
    if event.get("requestContext", {}).get("http", {}).get("method", "GET") not in ("GET", "HEAD"):
        return {"statusCode": 405, "body": "Method not allowed"}
    found = site_file(event.get("rawPath", "/"))
    if not found:
        return {"statusCode": 404, "body": "Not found"}
    key, content_type, cache = found
    try:
        body = s3().get_object(Bucket=os.environ["SITE_BUCKET"], Key=key)["Body"].read()
    except Exception as e:
        # Without list permission S3 says AccessDenied, not NoSuchKey, for a file that isn't there.
        if getattr(e, "response", {}).get("Error", {}).get("Code") in ("NoSuchKey", "AccessDenied"):
            return {"statusCode": 404, "body": "Not found"}
        raise
    headers = {"Content-Type": content_type, "Cache-Control": cache, "X-Content-Type-Options": "nosniff"}
    if key.endswith(TEXT):
        return {"statusCode": 200, "headers": headers, "body": body.decode("utf-8")}
    return {"statusCode": 200, "headers": headers, "isBase64Encoded": True,
            "body": base64.b64encode(body).decode()}
