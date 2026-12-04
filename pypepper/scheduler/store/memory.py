"""In-memory JobStore (default / tests)."""

from __future__ import annotations

from dataclasses import replace
from threading import Lock

from pypepper.scheduler.store.interfaces import IJobStore, JobRecord, validate_list_pagination
from pypepper.scheduler.store.lifecycle import put_may_write


class InMemoryJobStore(IJobStore):
    """Thread-safe dict-backed job store."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._store: dict[str, JobRecord] = {}

    def put(self, record: JobRecord) -> bool:
        with self._lock:
            existing = self._store.get(record.id)
            if existing is None:
                self._store[record.id] = record
                return True
            if not put_may_write(existing.status, existing.version, record.status, record.version):
                return False
            self._store[record.id] = replace(
                record,
                created=existing.created,
                version=existing.version + 1,
            )
            return True

    def get(self, job_id: str) -> JobRecord | None:
        with self._lock:
            return self._store.get(job_id)

    def delete(self, job_id: str) -> None:
        with self._lock:
            self._store.pop(job_id, None)

    def list(
        self,
        channel_id: str | None = None,
        *,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[JobRecord]:
        validate_list_pagination(limit, offset)
        if limit == 0:
            return []
        with self._lock:
            records = list(self._store.values())
        if channel_id is not None:
            records = [r for r in records if r.channel_id == channel_id]
        records.sort(key=lambda r: (r.created, r.id))
        if limit is None:
            return records[offset:]
        return records[offset : offset + limit]

    def clear(self) -> None:
        with self._lock:
            self._store.clear()
