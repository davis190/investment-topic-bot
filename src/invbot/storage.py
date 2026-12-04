"""Blob storage behind one interface: S3 in AWS, local filesystem for tests.

Layout:
  ref/sec_company_tickers.json   SEC ticker → CIK map (refreshed daily)
  health/sources.json            last source health check
  raw/ items/ prices/            Phase 1
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol


class Storage(Protocol):
    def get_bytes(self, key: str) -> bytes | None: ...
    def put_bytes(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> None: ...
    def modified_at(self, key: str) -> datetime | None: ...


def read_json(store: Storage, key: str, default=None):
    raw = store.get_bytes(key)
    return default if raw is None else json.loads(raw)


def write_json(store: Storage, key: str, data) -> None:
    store.put_bytes(key, json.dumps(data, separators=(",", ":")).encode(), "application/json")


def age_hours(store: Storage, key: str) -> float | None:
    ts = store.modified_at(key)
    return None if ts is None else (datetime.now(UTC) - ts).total_seconds() / 3600


class LocalStorage:
    def __init__(self, root: str | Path):
        self.root = Path(root)

    def get_bytes(self, key: str) -> bytes | None:
        p = self.root / key
        return p.read_bytes() if p.exists() else None

    def put_bytes(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> None:
        p = self.root / key
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    def modified_at(self, key: str) -> datetime | None:
        p = self.root / key
        return datetime.fromtimestamp(p.stat().st_mtime, tz=UTC) if p.exists() else None


class S3Storage:
    def __init__(self, bucket: str, client=None):
        import boto3

        self.bucket = bucket
        self.s3 = client or boto3.client("s3")

    def get_bytes(self, key: str) -> bytes | None:
        try:
            return self.s3.get_object(Bucket=self.bucket, Key=key)["Body"].read()
        except self.s3.exceptions.NoSuchKey:
            return None

    def put_bytes(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> None:
        self.s3.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType=content_type)

    def modified_at(self, key: str) -> datetime | None:
        try:
            return self.s3.head_object(Bucket=self.bucket, Key=key)["LastModified"]
        except self.s3.exceptions.ClientError:
            return None


def get_storage() -> Storage:
    from invbot.settings import get_settings

    s = get_settings()
    return S3Storage(s.data_bucket) if s.is_aws else LocalStorage(s.local_data_dir)
