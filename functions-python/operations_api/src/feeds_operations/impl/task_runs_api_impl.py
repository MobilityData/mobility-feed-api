#
#   MobilityData 2026
#
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#   You may obtain a copy of the License at
#
#        http://www.apache.org/licenses/LICENSE-2.0
#
#  Unless required by applicable law or agreed to in writing, software
#  distributed under the License is distributed on an "AS IS" BASIS,
#  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.
#
"""Read-only progress of task runs recorded by TaskExecutionTracker.

A run is a task_run row; its entries are task_execution_log rows, matched to their run by
task_run_id, which is indexed. Every tracked task registers its run (start_run) before it
writes entries, so entries carry it; matching on (task_name, run_id) instead would scan
every entry of the task across all its runs, since that pair is not a usable index prefix.

Counts are computed with GROUP BY in the database, and on the list only for the runs on
the requested page.

`task_run.total_count` is overwritten by each start_run call, so a resumed or batched run
records only its latest dispatch there. Work left is therefore taken from the entry counts
(pending + triggered + in progress), never from total_count minus finished entries.
"""

import uuid
from datetime import datetime, timedelta, timezone
from typing import Iterable, List, Optional

from fastapi import HTTPException
from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session

from feeds_gen.apis.task_runs_api_base import BaseTaskRunsApi
from feeds_gen.models.task_name_info import TaskNameInfo as TaskNameInfoModel
from feeds_gen.models.task_run_counts import TaskRunCounts
from feeds_gen.models.task_run_detail import TaskRunDetail
from feeds_gen.models.task_run_entity import TaskRunEntity
from feeds_gen.models.task_run_entity_list import TaskRunEntityList
from feeds_gen.models.task_run_error_count import TaskRunErrorCount
from feeds_gen.models.task_run_list import TaskRunList
from feeds_gen.models.task_run_summary import TaskRunSummary
from feeds_gen.models.validation_coverage import ValidationCoverage
from feeds_gen.models.validation_coverage_by_status import ValidationCoverageByStatus
from feeds_operations.impl.feeds_operations_impl import _as_datetime
from shared.database.database import with_db_session
from shared.database_gen.sqlacodegen_models import (
    Feed,
    Gtfsdataset,
    Gtfsfeed,
    TaskExecutionLog,
    TaskRun,
    Validationreport,
    t_validationreportgtfsdataset,
)
from shared.helpers.task_execution.task_execution_tracker import (
    DEFAULT_METADATA_LIST_CAP,
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_IN_PROGRESS,
    STATUS_TRIGGERED,
    TaskExecutionTracker,
)
from shared.helpers.task_execution.task_names import TASK_NAME_INFO, TaskName

RUN_STATUSES = (STATUS_IN_PROGRESS, STATUS_COMPLETED, STATUS_FAILED)
ENTITY_STATUSES = (
    STATUS_TRIGGERED,
    STATUS_IN_PROGRESS,
    STATUS_COMPLETED,
    STATUS_FAILED,
)
TOP_ERRORS_LIMIT = 10
DEFAULT_LIMIT = 50


class TaskRunsApiImpl(BaseTaskRunsApi):
    """Implementation of the Operations task runs API."""

    def list_task_names(self) -> List[TaskNameInfoModel]:
        return [
            TaskNameInfoModel(
                name=name.value,
                label=info.label,
                description=info.description,
                run_id_meaning=info.run_id_meaning,
            )
            for name, info in TASK_NAME_INFO.items()
        ]

    @with_db_session
    def list_task_runs(
        self,
        task_name: Optional[str] = None,
        status: Optional[str] = None,
        created_after: Optional[str] = None,
        created_before: Optional[str] = None,
        limit: Optional[int] = DEFAULT_LIMIT,
        offset: Optional[int] = 0,
        db_session: Session = None,
    ) -> TaskRunList:
        limit = limit or DEFAULT_LIMIT
        offset = offset or 0
        created_after = _as_datetime(created_after)
        created_before = _as_datetime(created_before)

        q = db_session.query(TaskRun)
        if task_name:
            q = q.filter(TaskRun.task_name == _task_name(task_name))
        if status:
            q = q.filter(TaskRun.status == _one_of(status, RUN_STATUSES, "run status"))
        if created_after:
            q = q.filter(TaskRun.created_at >= _naive_utc(created_after))
        if created_before:
            q = q.filter(TaskRun.created_at < _naive_utc(created_before))

        total = q.count()
        runs = (
            q.order_by(TaskRun.created_at.desc().nulls_last(), TaskRun.id)
            .offset(offset)
            .limit(limit)
            .all()
        )
        stats = _entry_stats(db_session, runs)
        return TaskRunList(
            total=total,
            offset=offset,
            limit=limit,
            runs=[_summary(run, stats.get(run.id)) for run in runs],
        )

    @with_db_session
    def get_task_run(self, id: str, db_session: Session = None) -> TaskRunDetail:
        run = _get_run(db_session, id)
        stats = _entry_stats(db_session, [run]).get(run.id)
        summary = _summary(run, stats)

        hour_ago = func.timezone("UTC", func.now()) - timedelta(hours=1)
        completed_last_hour = (
            _entries(db_session, run)
            .filter(
                TaskExecutionLog.status == STATUS_COMPLETED,
                TaskExecutionLog.completed_at >= hour_ago,
            )
            .count()
        )
        top_errors = (
            db_session.query(TaskExecutionLog.error_message, func.count())
            .filter(
                TaskExecutionLog.task_run_id == run.id,
                TaskExecutionLog.status == STATUS_FAILED,
            )
            .group_by(TaskExecutionLog.error_message)
            .order_by(func.count().desc(), TaskExecutionLog.error_message)
            .limit(TOP_ERRORS_LIMIT)
            .all()
        )
        # Completed entries only: some tasks store progress (e.g. done/total) on
        # entries still running, which means nothing once summed.
        metadata_rows = (
            db_session.query(TaskExecutionLog.metadata_)
            .filter(
                TaskExecutionLog.task_run_id == run.id,
                TaskExecutionLog.status == STATUS_COMPLETED,
                TaskExecutionLog.metadata_.isnot(None),
            )
            .yield_per(1000)
        )
        metadata_summary = TaskExecutionTracker._aggregate_metadata(
            (row.metadata_ for row in metadata_rows), DEFAULT_METADATA_LIST_CAP
        )

        return TaskRunDetail(
            **summary.model_dump(),
            params=run.params,
            completed_last_hour=completed_last_hour,
            estimated_seconds_remaining=_eta_seconds(
                run.status, summary.counts, completed_last_hour
            ),
            top_errors=[
                TaskRunErrorCount(error_message=message or "(no message)", count=count)
                for message, count in top_errors
            ],
            metadata_summary=metadata_summary,
        )

    @with_db_session
    def list_task_run_entities(
        self,
        id: str,
        status: Optional[str] = None,
        entity_id: Optional[str] = None,
        limit: Optional[int] = DEFAULT_LIMIT,
        offset: Optional[int] = 0,
        db_session: Session = None,
    ) -> TaskRunEntityList:
        limit = limit or DEFAULT_LIMIT
        offset = offset or 0
        run = _get_run(db_session, id)
        q = _entries(db_session, run)
        if status:
            q = q.filter(
                TaskExecutionLog.status
                == _one_of(status, ENTITY_STATUSES, "entry status")
            )
        if entity_id:
            q = q.filter(TaskExecutionLog.entity_id == entity_id)

        total = q.count()
        last_change = func.coalesce(
            TaskExecutionLog.completed_at, TaskExecutionLog.triggered_at
        )
        rows = (
            q.order_by(last_change.desc().nulls_last(), TaskExecutionLog.id.desc())
            .offset(offset)
            .limit(limit)
            .all()
        )
        return TaskRunEntityList(
            total=total,
            offset=offset,
            limit=limit,
            entities=[
                TaskRunEntity(
                    entity_id=row.entity_id,
                    status=row.status,
                    execution_ref=row.execution_ref,
                    error_message=row.error_message,
                    metadata=row.metadata_,
                    triggered_at=_aware(row.triggered_at),
                    completed_at=_aware(row.completed_at),
                )
                for row in rows
            ],
        )

    @with_db_session
    def get_task_run_validation_coverage(
        self, id: str, db_session: Session = None
    ) -> ValidationCoverage:
        run = _get_run(db_session, id)
        if run.task_name != TaskName.GTFS_VALIDATION:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Validation coverage only applies to "
                    f"{TaskName.GTFS_VALIDATION.value} runs."
                ),
            )
        validator_version = run.run_id
        has_report = exists(
            select(1)
            .select_from(
                t_validationreportgtfsdataset.join(
                    Validationreport,
                    Validationreport.id
                    == t_validationreportgtfsdataset.c.validation_report_id,
                )
            )
            .where(
                t_validationreportgtfsdataset.c.dataset_id == Gtfsdataset.id,
                Validationreport.validator_version == validator_version,
            )
        )
        rows = (
            db_session.query(
                Feed.status,
                func.count(),
                func.count().filter(has_report),
            )
            .select_from(Gtfsfeed)
            .join(Gtfsdataset, Gtfsfeed.latest_dataset_id == Gtfsdataset.id)
            .group_by(Feed.status)
            .order_by(Feed.status)
            .all()
        )
        by_status = [
            ValidationCoverageByStatus(
                feed_status=feed_status, latest_datasets=total, with_report=covered
            )
            for feed_status, total, covered in rows
        ]
        return ValidationCoverage(
            validator_version=validator_version,
            latest_datasets=sum(s.latest_datasets for s in by_status),
            with_report=sum(s.with_report for s in by_status),
            by_feed_status=by_status,
        )


def _task_name(value: str) -> str:
    try:
        return TaskName(value).value
    except ValueError:
        raise HTTPException(
            status_code=400, detail=f"Unknown task name: {value}"
        ) from None


def _one_of(value: str, allowed: Iterable[str], what: str) -> str:
    if value not in allowed:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid {what}: {value}. Expected one of {', '.join(allowed)}.",
        )
    return value


def _get_run(db_session: Session, run_id: str) -> TaskRun:
    try:
        key = uuid.UUID(str(run_id))
    except ValueError:
        raise HTTPException(status_code=404, detail="Task run not found.") from None
    run = db_session.get(TaskRun, key)
    if run is None:
        raise HTTPException(status_code=404, detail="Task run not found.")
    return run


def _entries(db_session: Session, run: TaskRun):
    return db_session.query(TaskExecutionLog).filter(
        TaskExecutionLog.task_run_id == run.id
    )


def _entry_stats(db_session: Session, runs: List[TaskRun]) -> dict:
    """Per task_run id: {status: count, ..., "_last_activity": datetime}."""
    if not runs:
        return {}
    rows = (
        db_session.query(
            TaskExecutionLog.task_run_id,
            TaskExecutionLog.status,
            func.count(),
            func.max(
                func.greatest(
                    TaskExecutionLog.triggered_at, TaskExecutionLog.completed_at
                )
            ),
        )
        .filter(TaskExecutionLog.task_run_id.in_([run.id for run in runs]))
        .group_by(TaskExecutionLog.task_run_id, TaskExecutionLog.status)
        .all()
    )
    stats: dict = {}
    for task_run_id, status, count, last_activity in rows:
        entry = stats.setdefault(task_run_id, {"_last_activity": None})
        entry[status] = count
        if last_activity and (
            entry["_last_activity"] is None or last_activity > entry["_last_activity"]
        ):
            entry["_last_activity"] = last_activity
    return stats


def _summary(run: TaskRun, stats: Optional[dict]) -> TaskRunSummary:
    stats = stats or {}
    counts = {status: stats.get(status, 0) for status in ENTITY_STATUSES}
    tracked = sum(counts.values())
    pending = max(0, (run.total_count or 0) - tracked)
    return TaskRunSummary(
        id=str(run.id),
        task_name=run.task_name,
        run_id=run.run_id,
        status=run.status,
        total_count=run.total_count,
        counts=TaskRunCounts(pending=pending, **counts),
        created_at=_aware(run.created_at),
        completed_at=_aware(run.completed_at),
        last_activity_at=_aware(stats.get("_last_activity")),
    )


def _eta_seconds(
    run_status: str, counts: TaskRunCounts, completed_last_hour: int
) -> Optional[int]:
    """Time to finish the entries left at the last hour's completion rate."""
    remaining = counts.pending + counts.triggered + counts.in_progress
    if run_status != STATUS_IN_PROGRESS or not completed_last_hour or remaining <= 0:
        return None
    return int(remaining * 3600 / completed_last_hour)


def _naive_utc(value: datetime) -> datetime:
    """The tracker's columns are timestamps without time zone holding UTC."""
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def _aware(value: Optional[datetime]) -> Optional[datetime]:
    """Mark a stored UTC timestamp as UTC so clients don't read it as local time."""
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)
