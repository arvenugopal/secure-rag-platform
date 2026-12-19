"""Blob stores for original uploads. Objects are keyed by tenant and document id only."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any


class MemoryBlobStore:
    def __init__(self) -> None:
        self._data: dict[tuple[uuid.UUID, uuid.UUID], bytes] = {}

    def put(self, tenant_id: uuid.UUID, doc_id: uuid.UUID, data: bytes) -> None:
        self._data[(tenant_id, doc_id)] = data

    def get(self, tenant_id: uuid.UUID, doc_id: uuid.UUID) -> bytes:
        return self._data[(tenant_id, doc_id)]

    def delete(self, tenant_id: uuid.UUID, doc_id: uuid.UUID) -> None:
        self._data.pop((tenant_id, doc_id), None)


class LocalBlobStore:
    """Private local volume. Paths are built from UUIDs only, so no traversal is possible."""

    def __init__(self, root: str) -> None:
        self.root = Path(root)

    def _path(self, tenant_id: uuid.UUID, doc_id: uuid.UUID) -> Path:
        return self.root / str(uuid.UUID(str(tenant_id))) / f"{uuid.UUID(str(doc_id))}.bin"

    def put(self, tenant_id: uuid.UUID, doc_id: uuid.UUID, data: bytes) -> None:
        path = self._path(tenant_id, doc_id)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.write_bytes(data)
        path.chmod(0o600)

    def get(self, tenant_id: uuid.UUID, doc_id: uuid.UUID) -> bytes:
        return self._path(tenant_id, doc_id).read_bytes()

    def delete(self, tenant_id: uuid.UUID, doc_id: uuid.UUID) -> None:
        self._path(tenant_id, doc_id).unlink(missing_ok=True)


class S3BlobStore:
    """Private S3 bucket with SSE-KMS. The client is injected (boto3 in production)."""

    def __init__(self, client: Any, bucket: str, kms_key_id: str | None = None) -> None:
        self._s3 = client
        self.bucket = bucket
        self.kms_key_id = kms_key_id

    @staticmethod
    def key(tenant_id: uuid.UUID, doc_id: uuid.UUID) -> str:
        return f"tenants/{uuid.UUID(str(tenant_id))}/documents/{uuid.UUID(str(doc_id))}"

    def put(self, tenant_id: uuid.UUID, doc_id: uuid.UUID, data: bytes) -> None:
        extra: dict[str, str] = {"ServerSideEncryption": "aws:kms"}
        if self.kms_key_id:
            extra["SSEKMSKeyId"] = self.kms_key_id
        self._s3.put_object(Bucket=self.bucket, Key=self.key(tenant_id, doc_id), Body=data, **extra)

    def get(self, tenant_id: uuid.UUID, doc_id: uuid.UUID) -> bytes:
        obj = self._s3.get_object(Bucket=self.bucket, Key=self.key(tenant_id, doc_id))
        return bytes(obj["Body"].read())

    def delete(self, tenant_id: uuid.UUID, doc_id: uuid.UUID) -> None:
        self._s3.delete_object(Bucket=self.bucket, Key=self.key(tenant_id, doc_id))
