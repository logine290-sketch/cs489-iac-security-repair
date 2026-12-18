"""Direct S3 reads and writes for the project bucket."""
from __future__ import annotations

import json
from functools import lru_cache

import boto3

from . import config


@lru_cache(maxsize=1)
def _client():
    return boto3.client("s3", region_name=config.REGION)


def new_connection() -> None:
    """Call this in a forked process: an open TLS connection cannot be shared with the parent."""
    _client.cache_clear()


def get_bytes(key: str) -> bytes:
    return _client().get_object(Bucket=config.BUCKET, Key=key)["Body"].read()


def put_bytes(key: str, body: bytes, content_type: str = "application/octet-stream") -> None:
    _client().put_object(Bucket=config.BUCKET, Key=key, Body=body, ContentType=content_type)


def get_json(key: str):
    return json.loads(get_bytes(key))


def put_json(key: str, value) -> None:
    put_bytes(key, json.dumps(value, indent=1).encode("utf-8"), "application/json")


def exists(key: str) -> bool:
    found = _client().list_objects_v2(Bucket=config.BUCKET, Prefix=key, MaxKeys=1)
    return any(item["Key"] == key for item in found.get("Contents", []))
