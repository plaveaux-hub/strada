"""Bounded reading of uploaded files (ISO 25010 audit, REC-10).

`await upload.read()` loads the whole file in memory before any size check: a multi-gigabyte
upload could exhaust the server. read_upload() reads in 1 MB chunks and stops as soon as the
limit is passed.
"""
from fastapi import HTTPException

CHUNK = 1024 * 1024
DEFAULT_LIMIT = 50 * 1024 * 1024        # documents, spreadsheets, ontologies
BACKUP_LIMIT = 200 * 1024 * 1024        # project backups


class UploadTooLarge(HTTPException):
    def __init__(self, limit: int):
        super().__init__(status_code=413, detail=f"File too large (max {limit // (1024 * 1024)} MB)")


async def read_upload(upload, limit: int = DEFAULT_LIMIT) -> bytes:
    """Return the file content, or raise UploadTooLarge (HTTP 413) past `limit` bytes."""
    parts, size = [], 0
    while True:
        chunk = await upload.read(CHUNK)
        if not chunk:
            break
        size += len(chunk)
        if size > limit:
            raise UploadTooLarge(limit)
        parts.append(chunk)
    return b"".join(parts)
