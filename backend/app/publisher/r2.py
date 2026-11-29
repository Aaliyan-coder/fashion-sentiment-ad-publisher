"""Cloudflare R2 access through its S3-compatible API (read-only).

Use an R2 API token with "Object Read only" permission scoped to the ads bucket.
"""
from __future__ import annotations

import mimetypes
import posixpath

VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi", ".mpg", ".mpeg", ".wmv", ".flv", ".3gp"}
MAX_YOUTUBE_BYTES = 256 * 1024 ** 3      # YouTube's maximum file size
_EXTRA_TYPES = {".mkv": "video/x-matroska", ".flv": "video/x-flv", ".wmv": "video/x-ms-wmv", ".3gp": "video/3gpp"}


class R2Error(Exception):
    pass


class R2NotFound(R2Error):
    pass


class R2ObjectChanged(R2Error):
    pass


def is_video_key(key: str) -> bool:
    return posixpath.splitext(key)[1].lower() in VIDEO_EXTENSIONS


def video_content_type(key: str, stored: str | None = None) -> str:
    """A `video/*` type YouTube accepts; falls back to application/octet-stream."""
    if stored and stored.lower().startswith("video/"):
        return stored.split(";")[0].strip().lower()
    ext = posixpath.splitext(key)[1].lower()
    guess = _EXTRA_TYPES.get(ext) or mimetypes.guess_type("x" + ext)[0]
    return guess if guess and guess.startswith("video/") else "application/octet-stream"


def _clean_etag(etag: str | None) -> str:
    return (etag or "").strip('"')


class R2Store:
    def __init__(self, settings, client=None):
        self.bucket = settings.r2_bucket
        self.prefix = settings.r2_key_prefix
        if client is None:
            if not settings.r2_configured:
                raise R2Error("Cloudflare R2 is not configured. Set R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, "
                              "R2_SECRET_ACCESS_KEY and R2_BUCKET in .env.")
            import boto3
            from botocore.config import Config

            client = boto3.client(
                "s3",
                endpoint_url=settings.r2_endpoint,
                aws_access_key_id=settings.r2_access_key_id,
                aws_secret_access_key=settings.r2_secret_access_key,
                region_name="auto",
                config=Config(signature_version="s3v4", connect_timeout=10, read_timeout=120,
                              retries={"max_attempts": 5, "mode": "standard"}),
            )
        self.client = client

    # ------------------------------------------------------------------ #
    def allowed(self, key: str) -> bool:
        """Only video files inside the configured folder may be read."""
        return bool(key) and key.startswith(self.prefix) and is_video_key(key) and ".." not in key.split("/")

    def _call(self, name: str, **kwargs):
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            return getattr(self.client, name)(Bucket=self.bucket, **kwargs)
        except ClientError as exc:
            err = exc.response.get("Error", {})
            code = str(err.get("Code", ""))
            status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
            if code in ("NoSuchKey", "404", "NotFound") or status == 404:
                raise R2NotFound("That file no longer exists in the R2 bucket.") from exc
            if code == "PreconditionFailed" or status == 412:
                raise R2ObjectChanged("The file in R2 was replaced while it was being uploaded.") from exc
            if code == "NoSuchBucket":
                raise R2Error(f"R2 bucket '{self.bucket}' does not exist.") from exc
            if code in ("AccessDenied", "InvalidAccessKeyId", "SignatureDoesNotMatch", "Unauthorized") \
                    or status in (401, 403):
                raise R2Error("Cloudflare R2 rejected the credentials. Check the R2 API token and that it "
                              f"can read bucket '{self.bucket}'.") from exc
            raise R2Error(f"Cloudflare R2 error ({code or status}): {err.get('Message', '')}".strip()) from exc
        except BotoCoreError as exc:
            raise R2Error(f"Could not reach Cloudflare R2: {exc}") from exc

    # ------------------------------------------------------------------ #
    def list_videos(self, limit: int = 1000) -> tuple[list[dict], bool]:
        """Video objects under the configured folder, newest first. Returns (videos, truncated)."""
        out: list[dict] = []
        token = None
        scanned = 0
        while True:
            kwargs = {"Prefix": self.prefix, "MaxKeys": 1000}
            if token:
                kwargs["ContinuationToken"] = token
            page = self._call("list_objects_v2", **kwargs)
            for obj in page.get("Contents") or []:
                scanned += 1
                if obj.get("Size", 0) > 0 and is_video_key(obj["Key"]):
                    out.append({"key": obj["Key"], "size": obj["Size"], "etag": _clean_etag(obj.get("ETag")),
                                "last_modified": obj.get("LastModified")})
            token = page.get("NextContinuationToken")
            if not token or scanned >= 20_000:
                break
        out.sort(key=lambda o: str(o["last_modified"] or ""), reverse=True)
        return out[:limit], bool(token) or len(out) > limit

    def head(self, key: str) -> dict:
        r = self._call("head_object", Key=key)
        return {"key": key, "size": r["ContentLength"], "etag": _clean_etag(r.get("ETag")),
                "content_type": video_content_type(key, r.get("ContentType")),
                "last_modified": r.get("LastModified")}

    def read_range(self, key: str, start: int, end: int, etag: str | None = None) -> bytes:
        """Bytes start..end inclusive. With `etag`, fails if the object was replaced in the meantime."""
        kwargs = {"Key": key, "Range": f"bytes={start}-{end}"}
        if etag:
            kwargs["IfMatch"] = f'"{etag}"'
        body = self._call("get_object", **kwargs)["Body"]
        try:
            return body.read()
        except Exception as exc:       # connection dropped mid-read
            raise R2Error(f"Reading from Cloudflare R2 failed: {exc}") from exc
        finally:
            body.close()

    def presign(self, key: str, expires: int = 900) -> str:
        """Short-lived private link so the browser can preview the video."""
        return self.client.generate_presigned_url(
            "get_object", Params={"Bucket": self.bucket, "Key": key}, ExpiresIn=expires)
