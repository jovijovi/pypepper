"""Job store interfaces and record model."""

from __future__ import annotations

from abc import ABCMeta, abstractmethod
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class JobRecord:
    """Job snapshot. Executors are omitted unless ``payload`` is present."""

    id: str
    category: str | None
    channel_id: str
    status: str
    created: str
    updated: str
    workflow_count: int = 0
    version: int = 1
    payload: dict[str, Any] | None = None


def validate_list_pagination(limit: int | None, offset: int) -> None:
    """Validate optional ``limit`` and ``offset`` arguments for ``IJobStore.list``."""
    if offset < 0:
        raise ValueError("offset must be >= 0")
    if limit is not None and limit < 0:
        raise ValueError("limit must be >= 0")


class IJobStore(metaclass=ABCMeta):
    """Pluggable persistence for JobRecord snapshots."""

    @abstractmethod
    def put(self, record: JobRecord) -> bool:
        """
        Upsert by ``id``.

        Returns ``True`` when the row is inserted or updated, ``False`` when the
        write is skipped (lifecycle fence or version conflict).

        Must not overwrite an existing row's ``created``. Must not replace a
        durable status with an earlier lifecycle (for example Scheduled must
        not overwrite InProgress/Completed/Failed/Cancelled). Distinct
        terminals must not overwrite each other. Same status may update other
        fields. Updates require ``record.version`` to equal the durable version
        (then the stored version is incremented).
        """
        pass

    @abstractmethod
    def get(self, job_id: str) -> JobRecord | None:
        pass

    @abstractmethod
    def delete(self, job_id: str) -> None:
        pass

    @abstractmethod
    def list(
        self,
        channel_id: str | None = None,
        *,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[JobRecord]:
        """
        Return job snapshots ordered deterministically by ``(created, id)``.

        Optionally filters by ``channel_id`` and paginates via ``offset`` (>= 0)
        and ``limit`` (>= 0, or ``None`` for all remaining rows). Raises
        ``ValueError`` if ``limit`` or ``offset`` is negative.
        """
        pass

    @abstractmethod
    def clear(self) -> None:
        pass
