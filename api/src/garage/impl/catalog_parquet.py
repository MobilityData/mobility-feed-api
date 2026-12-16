"""The Parquet state of a catalog GTFS dataset, read from the builder's tracking row.

The Parquet builder tracks each catalog dataset with TaskExecutionTracker, task_name
`parquet_generation` and entity_id = the dataset's stable id, and records `base_url` and
`expires_at` in the metadata when it publishes the files. The newest row is read whatever its
converter version: an older version's files are still readable until they expire.
"""

import logging
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy.orm import Session

from garage_gen.models.gtfs_dataset_parquet import GtfsDatasetParquet
from garage_gen.models.gtfs_dataset_parquet_status import GtfsDatasetParquetStatus
from shared.common.user_task_state import (
    FINAL_FAILURE_KEY,
    STALLED_AFTER_SECONDS,
    TRACKER_COMPLETED,
    TRACKER_FAILED,
    last_activity_before,
)
from shared.database_gen.sqlacodegen_models import Gtfsdataset, TaskExecutionLog

# TaskName.PARQUET_GENERATION, repeated here because the API cannot import the helpers.
PARQUET_TASK_NAME = "parquet_generation"


def dataset_exists(db_session: Session, dataset_stable_id: str) -> bool:
    return db_session.query(Gtfsdataset.id).filter(Gtfsdataset.stable_id == dataset_stable_id).first() is not None


def parquet_state(db_session: Session, dataset_stable_id: str) -> GtfsDatasetParquet:
    """Where the dataset's Parquet stands.

    A failure the builder is retrying reads as `preparing`, and only a final one as `failed`. A
    conversion that has not moved for STALLED_AFTER_SECONDS reads as `absent`, as do expired files:
    asking again then starts a new conversion, which the trigger does in both cases.
    """
    result = (
        db_session.query(TaskExecutionLog, last_activity_before(STALLED_AFTER_SECONDS).label("idle"))
        .filter(
            TaskExecutionLog.task_name == PARQUET_TASK_NAME,
            TaskExecutionLog.entity_id == dataset_stable_id,
        )
        .order_by(TaskExecutionLog.id.desc())
        .first()
    )
    absent = GtfsDatasetParquet(id=dataset_stable_id, status=GtfsDatasetParquetStatus.ABSENT)
    if result is None:
        return absent
    row, idle = result
    metadata = row.metadata_ or {}

    if row.status == TRACKER_COMPLETED:
        expires = _expires_at(metadata)
        if expires is not None and expires <= datetime.now(timezone.utc):
            return absent
        return GtfsDatasetParquet(
            id=dataset_stable_id,
            status=GtfsDatasetParquetStatus.READY,
            base_url=metadata.get("base_url"),
            expires_at=expires,
        )
    if row.status == TRACKER_FAILED and metadata.get(FINAL_FAILURE_KEY) is False:
        # The builder re-queued it on a larger worker, so it is still being converted.
        return absent if idle else preparing(dataset_stable_id)
    if row.status == TRACKER_FAILED:
        return GtfsDatasetParquet(
            id=dataset_stable_id,
            status=GtfsDatasetParquetStatus.FAILED,
            message=row.error_message or "The conversion failed.",
        )
    if idle:
        return absent
    return preparing(dataset_stable_id, metadata)


def preparing(dataset_stable_id: str, metadata: Optional[dict] = None) -> GtfsDatasetParquet:
    metadata = metadata or {}
    return GtfsDatasetParquet(
        id=dataset_stable_id,
        status=GtfsDatasetParquetStatus.PREPARING,
        phase=_text(metadata.get("phase")) or "start",
        done=_count(metadata.get("done")),
        total=_count(metadata.get("total")),
        detail=_text(metadata.get("detail")),
    )


def _expires_at(metadata: dict) -> Optional[datetime]:
    """The recorded expiry, or None when the files never expire or the value cannot be read."""
    raw = metadata.get("expires_at")
    if not raw:
        return None
    try:
        expires = datetime.fromisoformat(raw)
    except (TypeError, ValueError):
        logging.warning("Ignoring unparsable expires_at %r", raw)
        return None
    return expires if expires.tzinfo is not None else expires.replace(tzinfo=timezone.utc)


def _count(value) -> int:
    return int(value) if isinstance(value, (int, float)) else 0


def _text(value) -> str:
    return value if isinstance(value, str) else ""
