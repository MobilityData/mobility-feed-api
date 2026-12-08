"""Execution state of users' tasks, read from TaskExecutionTracker's rows in the feeds database.

A user_task lives in the users database; the worker that runs it records its status, progress and
error with TaskExecutionTracker, with task_name = user_task.kind and entity_id = user_task.id. The
two databases share no foreign key, so the state is looked up by those two values. The tracker
never holds the user id: ownership is checked in the users database before any task id reaches
this module.

The tracker's `failed` only means an attempt failed: the task is free to be dispatched again, and
usually will be. A worker that gives up for good also sets `final` to true in the metadata, and only
then is the failure final.
"""

from dataclasses import dataclass
from typing import Dict, List, Optional

from sqlalchemy import func, text
from sqlalchemy.orm import Session

from shared.database.database import with_db_session
from shared.database_gen.sqlacodegen_models import TaskExecutionLog

# TaskExecutionTracker's statuses, repeated here because the API cannot import the tracker.
TRACKER_TRIGGERED = "triggered"
TRACKER_IN_PROGRESS = "in_progress"
TRACKER_COMPLETED = "completed"
TRACKER_FAILED = "failed"
# Set to true in the metadata by a worker that will not retry a failed task.
FINAL_FAILURE_KEY = "final"
# A task that has not finished and whose row has not changed for this long has stalled: its
# worker died without recording anything, or the request that should have started it was lost.
# Longer than the tracker's claim lease and the queue's dispatch deadline (both 30 minutes), so a
# worker that is still running, or still waiting to be dispatched, is never taken for stalled.
STALLED_AFTER_SECONDS = 45 * 60


@dataclass(frozen=True)
class TaskState:
    status: str  # one of the TRACKER_* statuses
    phase: Optional[str]  # the worker's step code (start, extract, convert...), from its last heartbeat
    progress: Optional[int]  # percentage of the current phase, from the worker's last heartbeat
    final_failure: bool  # failed, and the worker will not retry it
    stalled: bool = False  # not finished, and nothing has happened for STALLED_AFTER_SECONDS
    done: Optional[int] = None  # units of the current step finished, from the worker's last heartbeat
    total: Optional[int] = None  # units in the current step, 0 when the step does not count them
    detail: Optional[str] = None  # what the current step is working on, such as a table name


@with_db_session
def task_states(task_name: str, task_ids: List[str], db_session: Session) -> Dict[str, TaskState]:
    """The latest tracked state of each task, keyed by task id. Tasks never triggered are absent."""
    if not task_ids:
        return {}
    rows = (
        db_session.query(TaskExecutionLog, last_activity_before(STALLED_AFTER_SECONDS).label("idle"))
        .filter(TaskExecutionLog.task_name == task_name, TaskExecutionLog.entity_id.in_(task_ids))
        # One row per task: a task retried under a new run_id (converter version) has several. The newest
        # run is the last inserted; triggered_at cannot tell, as heartbeats rewrite it.
        .distinct(TaskExecutionLog.entity_id)
        .order_by(TaskExecutionLog.entity_id, TaskExecutionLog.id.desc())
        .all()
    )
    return {row.entity_id: _state(row, idle) for row, idle in rows}


def last_activity_before(seconds: int):
    """Whether a tracker row last changed more than `seconds` ago, as a SQL expression.

    Compared in the database: the row's timestamps are written with the database's clock.
    Heartbeats move triggered_at, so a worker that reports progress keeps its row fresh.
    """
    last_activity = func.coalesce(TaskExecutionLog.completed_at, TaskExecutionLog.triggered_at)
    return last_activity < func.now() - text("make_interval(secs => :stalled_seconds)").bindparams(
        stalled_seconds=seconds
    )


def _state(row: TaskExecutionLog, idle: bool = False) -> TaskState:
    metadata = row.metadata_ or {}
    phase, detail = metadata.get("phase"), metadata.get("detail")
    final_failure = row.status == TRACKER_FAILED and metadata.get(FINAL_FAILURE_KEY) is True
    return TaskState(
        status=row.status,
        phase=phase if isinstance(phase, str) and phase else None,
        progress=_progress(metadata),
        final_failure=final_failure,
        stalled=bool(idle) and row.status != TRACKER_COMPLETED and not final_failure,
        done=_count(metadata.get("done")),
        total=_count(metadata.get("total")),
        detail=detail if isinstance(detail, str) and detail else None,
    )


def _progress(metadata: dict) -> Optional[int]:
    """The percentage done, from the `done` and `total` counts the worker reports in its heartbeat."""
    done, total = metadata.get("done"), metadata.get("total")
    if not isinstance(done, (int, float)) or not isinstance(total, (int, float)) or total <= 0:
        return None
    return max(0, min(100, int(done * 100 / total)))


def _count(value) -> Optional[int]:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or value < 0:
        return None
    return int(value)
