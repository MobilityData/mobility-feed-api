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
"""Start the Parquet conversion of a dataset, once, whoever asks first, and the GTFS
validation of a Garage dataset that has a `garage_validation` user task.

Subscribed to the parquet build requests topic, which carries these kinds of message:

  * The user datasets bucket's OBJECT_FINALIZE notifications. Only
    `<user_key>/uploads/<dataset_id>/source.zip` is acted on, and only when the key is
    the dataset owner's, so an object name alone cannot start another user's build.
  * `{"user_dataset_id": ...}`, published by the Garage API when it reports a dataset as
    waiting for its upload but the file is already there: the notification was lost,
    delayed, or is still being handled.
  * `{"gtfs_dataset_id": ...}`, published by the Garage API when a user asks to browse a
    catalog GTFS dataset that has no Parquet yet, or whose Parquet has expired.
  * `{"user_dataset_id": ..., "validate": true}`, published by the Garage API when a user
    asks for a dataset's validation. It starts the validation again even if it finished:
    the validator does nothing when the dataset has a report from its version.

An upload's notification and a plain `user_dataset_id` request also start the dataset's
validation, if it has a validation task that was never started or has stalled. The
validation runs on the GTFS validator worker, in parallel with the conversion.

A message is parsed into a request, and each kind of request has its own starter.

Starting a build records the task as `triggered` with `TaskExecutionTracker.try_trigger`
before it is queued, in one transaction: of two requests at once, the second waits for
the first and then does nothing.

A build whose row has not changed for `STALLED_AFTER_SECONDS` has stalled: its worker
died without recording anything, or its queued task was lost. A request for it restarts
it, one size up if it died while running, and records the stall as a failed attempt.
Once the build's attempts are spent, the next request fails it for good instead, so the
user sees `failed` rather than a conversion that never ends.

A message that can never be acted on is logged and acknowledged; any other error is
raised so Pub/Sub redelivers it.
"""

import base64
import json
import logging
import re
import zipfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

import functions_framework
from cloudevents.http import CloudEvent
from google.api_core.exceptions import NotFound
from sqlalchemy import and_, func, or_, update
from sqlalchemy.orm import Session

from shared.common import user_data_storage
from shared.common.user_data_paths import (
    UPLOAD_FILE_NAME,
    UPLOADS_PREFIX,
    user_storage_key,
)
from shared.common.user_data_retention import expiry_cutoff
from shared.common.user_task_state import (
    FINAL_FAILURE_KEY,
    STALLED_AFTER_SECONDS,
    last_activity_before,
)
from shared.database.database import with_db_session
from shared.database.users_database import UsersDatabase
from shared.database_gen.sqlacodegen_models import Gtfsdataset, TaskExecutionLog
from shared.helpers.logger import init_logger
from shared.helpers.parquet_policy import (
    MAX_ATTEMPTS,
    PARQUET_CONVERTER_VERSION,
    SIZE_TIERS,
)
from shared.helpers.parquet_requests import enqueue_sizing, is_expired, size_for
from shared.helpers.sizing import Basis, Size, choose_size
from shared.helpers.task_execution.task_execution_tracker import (
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_IN_PROGRESS,
    STATUS_TRIGGERED,
    TaskExecutionTracker,
)
from shared.helpers.task_execution.task_names import TaskName
from shared.helpers.utils import (
    create_http_gtfs_validator_user_task,
    create_http_parquet_builder_task,
    create_http_parquet_builder_user_task,
)
from shared.helpers import validator_policy
from shared.users_database_gen.sqlacodegen_models import (
    UserDataset,
    UserTask,
    t_user_task_dataset,
)

init_logger()

USER_TASK_NAME = TaskName.GARAGE_CONVERSION.value
VALIDATION_TASK_NAME = TaskName.GARAGE_VALIDATION.value
CATALOG_TASK_NAME = TaskName.PARQUET_GENERATION.value
OBJECT_FINALIZE = "OBJECT_FINALIZE"
UPLOAD_OBJECT = re.compile(
    rf"^(?P<user_key>[0-9a-f]{{32}})/{UPLOADS_PREFIX}/(?P<dataset_id>[^/]+)/"
    rf"{re.escape(UPLOAD_FILE_NAME)}$"
)
# Enough to hold a zip's central directory in one request.
CENTRAL_DIRECTORY_CHUNK = 1024 * 1024
STALLED = "stalled"
# How long a catalog dataset that failed MAX_ATTEMPTS times is left before it is tried again.
CATALOG_RETRY_COOLDOWN = timedelta(hours=24)


@dataclass(frozen=True)
class UserDatasetRequest:
    """Convert a user's uploaded dataset. `user_key` is set when the request names the file."""

    dataset_id: str
    user_key: Optional[str] = None
    # Asked for by the user: validate again, even a dataset already validated.
    revalidate: bool = False


@dataclass(frozen=True)
class CatalogDatasetRequest:
    """Convert a catalog GTFS dataset, by its stable id."""

    dataset_stable_id: str


def parse_request(
    message: dict, attributes: dict, uploads_bucket: Optional[str]
) -> Optional[UserDatasetRequest | CatalogDatasetRequest]:
    """The request a message makes, or None when it asks for nothing this function does."""
    catalog_dataset_id = message.get("gtfs_dataset_id")
    if catalog_dataset_id is not None:
        if isinstance(catalog_dataset_id, str) and catalog_dataset_id:
            return CatalogDatasetRequest(catalog_dataset_id)
        return None

    dataset_id = message.get("user_dataset_id")
    if dataset_id is not None:
        if not isinstance(dataset_id, str):
            return None
        return UserDatasetRequest(
            dataset_id, revalidate=message.get("validate") is True
        )

    if attributes.get("eventType") != OBJECT_FINALIZE:
        return None
    if not uploads_bucket or message.get("bucket") != uploads_bucket:
        return None
    match = UPLOAD_OBJECT.match(str(message.get("name", "")))
    if match is None:
        return None
    return UserDatasetRequest(match["dataset_id"], user_key=match["user_key"])


@functions_framework.cloud_event
def parquet_build_trigger(cloud_event: CloudEvent) -> str:
    message, attributes = _decode(cloud_event.data)
    request = parse_request(
        message, attributes, user_data_storage.datasets_bucket_name()
    )
    if request is None:
        logging.info("Ignoring a message that requests no build: %s", attributes)
        return "ignored"
    if isinstance(request, CatalogDatasetRequest):
        return start_catalog_dataset_conversion(request)
    if request.revalidate:
        return start_user_dataset_validation(request)
    outcome = start_user_dataset_conversion(request)
    validation = start_user_dataset_validation(request)
    logging.info("Validation of dataset %s: %s", request.dataset_id, validation)
    return outcome


def _decode(data: dict) -> tuple[dict, dict]:
    """The message's JSON payload and attributes, or empty ones when it has neither."""
    pubsub_message = (data or {}).get("message") or {}
    attributes = pubsub_message.get("attributes") or {}
    try:
        payload = json.loads(base64.b64decode(pubsub_message.get("data") or b""))
    except ValueError:
        payload = None
    return (payload if isinstance(payload, dict) else {}), attributes


@with_db_session
def start_user_dataset_conversion(
    request: UserDatasetRequest, db_session: Session = None
) -> str:
    """Queue the conversion of a user's dataset, unless it was already started.

    Returns what happened, for the log and the tests.
    """
    target = _user_task(request, USER_TASK_NAME)
    if target is None:
        return "ignored"
    user_id, task_id = target

    tracker = TaskExecutionTracker(
        task_name=USER_TASK_NAME,
        run_id=PARQUET_CONVERTER_VERSION,
        db_session=db_session,
    )
    # Committed on its own: every trigger and build upserts this one row, so its lock
    # must not be held across the storage and queue calls below.
    tracker.start_run(params={"converter_version": PARQUET_CONVERTER_VERSION})
    db_session.commit()

    row = tracker.get_entity(task_id)
    previous = (
        _latest_under_another_version(db_session, task_id) if row is None else None
    )
    if previous is not None and not _is_stalled(db_session, previous.id):
        logging.info("User task %s was started by another converter", task_id)
        return "already started"
    row_id = row.id if row is not None else None
    stalled = row is not None and _is_stalled(db_session, row_id)
    last = row if row is not None else previous
    last_status = last.status if last is not None else None
    last_since = _aware(last.triggered_at) if last is not None else None
    dispatched = _dispatched_size(last)
    # Nothing is held while the upload is read.
    db_session.rollback()
    if row is not None and not stalled:
        logging.info("User task %s was already started", task_id)
        return "already started"

    measure = _largest_member_bytes(
        user_data_storage.upload_blob(user_id, request.dataset_id)
    )
    if measure is None:
        logging.info("Dataset %s has not been uploaded yet", request.dataset_id)
        return "not uploaded"
    size = choose_size(measure, SIZE_TIERS)
    if last is not None:
        size = _restart_size(size, dispatched, last_status)

    if row is None:
        if not tracker.try_trigger(task_id, metadata={"size": size.value}):
            logging.info("User task %s was started by a concurrent request", task_id)
            return "already started"
        outcome = "started"
        if previous is not None:
            # The older converter's build stalled. Counted under this version, so a
            # build that keeps stalling still runs out of attempts.
            _record_stall(tracker, task_id, last_status, last_since)
            outcome = "restarted"
    else:
        outcome = _restart_stalled(
            tracker, db_session, row_id, task_id, size, last_status, last_since
        )
        if outcome != "restarted":
            return outcome

    # Queued before the commit: if queuing fails the claim is rolled back, so the
    # redelivered message, or the next request, can start it.
    create_http_parquet_builder_user_task(
        task_id, size=size, variant_basis=Basis.AUTO.value
    )
    db_session.commit()
    logging.info(
        "Queued user task %s for dataset %s on the %s worker (%s)",
        task_id,
        request.dataset_id,
        size.value,
        outcome,
    )
    return outcome


@with_db_session
def start_user_dataset_validation(
    request: UserDatasetRequest, db_session: Session = None
) -> str:
    """Queue the validation of a user's dataset, if it has a validation task.

    Started once, as a conversion is; restarted when it stalled, and, on the user's
    request, when it finished or failed for good. Returns what happened.
    """
    target = _user_task(request, VALIDATION_TASK_NAME, required=False)
    if target is None:
        return "no validation"
    user_id, task_id = target

    tracker = TaskExecutionTracker(
        task_name=VALIDATION_TASK_NAME,
        run_id=validator_policy.GARAGE_VALIDATION_RUN_ID,
        db_session=db_session,
    )
    tracker.start_run()
    db_session.commit()

    row = tracker.get_entity(task_id)
    stalled = row is not None and _is_stalled(db_session, row.id)
    last_status = row.status if row is not None else None
    last_since = _aware(row.triggered_at) if row is not None else None
    dispatched = _dispatched_size(row)
    finished = row is not None and (
        row.status == STATUS_COMPLETED
        or (
            row.status == STATUS_FAILED
            and (row.metadata_ or {}).get(FINAL_FAILURE_KEY) is True
        )
    )
    db_session.rollback()
    if row is not None and not stalled and not (finished and request.revalidate):
        logging.info("Validation task %s was already started", task_id)
        return "already started"

    measure = _archive_bytes(user_data_storage.upload_blob(user_id, request.dataset_id))
    if measure is None:
        logging.info("Dataset %s has not been uploaded yet", request.dataset_id)
        return "not uploaded"
    size = choose_size(measure[1], validator_policy.SIZE_TIERS)
    if stalled:
        size = _restart_size(size, dispatched, last_status)

    if row is None:
        if not tracker.try_trigger(task_id, metadata={"size": size.value}):
            logging.info("Validation task %s was started concurrently", task_id)
            return "already started"
        outcome = "started"
    else:
        # Locked and checked again, so of two requests at once only one restarts it.
        row = tracker.get_entity(task_id, for_update=True)
        if row.status != last_status or not (
            _is_stalled(db_session, row.id) or (finished and request.revalidate)
        ):
            db_session.rollback()
            return "already started"
        carried = validator_policy.round_metadata(row.metadata_)
        outcome = "restarted"
        if finished:
            # Asked for again: a new round, with the whole size ladder, however many
            # attempts the last one took.
            carried = {
                validator_policy.ROUND_STARTED_KEY: datetime.now(
                    timezone.utc
                ).isoformat()
            }
        elif last_status == STATUS_TRIGGERED:
            # Never picked up: waiting behind catalog validations in the shared queues,
            # or its queued task was lost. Sent again to the same worker, and not an
            # attempt: the worker's claim drops the copy that arrives second.
            outcome = "requeued"
        else:
            _record_stall(tracker, task_id, last_status, last_since)
            attempts = tracker.attempts_since_success(
                task_id, since=validator_policy.round_started_at(row.metadata_)
            )
            if attempts >= validator_policy.MAX_ATTEMPTS:
                tracker.mark_failed(
                    task_id,
                    error_message="The validation stalled too many times",
                    metadata={FINAL_FAILURE_KEY: True, **carried},
                )
                db_session.commit()
                logging.warning("Validation task %s failed for good", task_id)
                return "failed"
        tracker.mark_triggered(task_id, metadata={"size": size.value, **carried})

    # Queued before the commit, as for a conversion: a failed enqueue rolls the claim back.
    create_http_gtfs_validator_user_task(
        task_id, size=size, variant_basis=Basis.AUTO.value
    )
    db_session.commit()
    logging.info(
        "Queued validation task %s for dataset %s on the %s worker (%s)",
        task_id,
        request.dataset_id,
        size.value,
        outcome,
    )
    return outcome


@with_db_session
def start_catalog_dataset_conversion(
    request: CatalogDatasetRequest, db_session: Session = None
) -> str:
    """Queue the Parquet build of a catalog dataset, unless it is converted or under way.

    A failed build, a stalled one and an expired set are started again: the request
    comes from a user asking to browse the dataset now. A failure the builder is retrying
    counts as under way, and a dataset whose retries are spent waits out a cool-down.
    Returns what happened, for the log and the tests.
    """
    dataset_stable_id = request.dataset_stable_id
    dataset = (
        db_session.query(Gtfsdataset)
        .filter(Gtfsdataset.stable_id == dataset_stable_id)
        .one_or_none()
    )
    if dataset is None:
        logging.info("No catalog GTFS dataset %s", dataset_stable_id)
        return "ignored"
    feed = dataset.feed

    tracker = TaskExecutionTracker(
        task_name=CATALOG_TASK_NAME,
        run_id=PARQUET_CONVERTER_VERSION,
        db_session=db_session,
    )
    tracker.start_run(params={"converter_version": PARQUET_CONVERTER_VERSION})
    db_session.commit()
    sizing = enqueue_sizing(size_for(db_session, feed, dataset))

    # Locked from the check to the commit, so of two requests at once the second
    # reads the first's `triggered` and queues nothing.
    started = {"phase": "start", "done": 0, "total": 0, "detail": ""}
    row = tracker.get_entity(dataset_stable_id, for_update=True)
    if row is None:
        if not tracker.try_trigger(dataset_stable_id, metadata=started):
            db_session.rollback()
            logging.info("Dataset %s is already being converted", dataset_stable_id)
            return "already started"
    else:
        if row.status == STATUS_COMPLETED and not is_expired(row.metadata_ or {}):
            db_session.rollback()
            logging.info("Dataset %s is already converted", dataset_stable_id)
            return "already converted"
        if _catalog_build_under_way(row) and not _is_stalled(db_session, row.id):
            db_session.rollback()
            logging.info("Dataset %s is already being converted", dataset_stable_id)
            return "already started"
        if row.status == STATUS_FAILED and _catalog_retries_spent(
            tracker, dataset_stable_id
        ):
            db_session.rollback()
            logging.warning(
                "Dataset %s failed %s times; not retrying it before %s has passed",
                dataset_stable_id,
                MAX_ATTEMPTS,
                CATALOG_RETRY_COOLDOWN,
            )
            return "retries spent"
        tracker.mark_triggered(dataset_stable_id, metadata=started)
    # Committed before the queueing, as the Operations API does: the builder can be
    # dispatched before this returns, and its claim must find the row `triggered`.
    db_session.commit()
    try:
        create_http_parquet_builder_task(
            feed.stable_id, dataset_stable_id, require_queue=True, **sizing
        )
    except Exception as error:
        # Left `triggered`, the dataset would read as being converted until it stalls.
        tracker.mark_failed(
            dataset_stable_id, error_message=f"Could not start the conversion: {error}"
        )
        db_session.commit()
        raise
    logging.info(
        "Queued dataset %s on the %s worker (%s)",
        dataset_stable_id,
        sizing["size"].value,
        sizing["variant_basis"],
    )
    return "started"


def _catalog_build_under_way(row) -> bool:
    """Queued or running, or failed with the builder retrying it on a larger worker."""
    if row.status in (STATUS_TRIGGERED, STATUS_IN_PROGRESS):
        return True
    return (
        row.status == STATUS_FAILED
        and (row.metadata_ or {}).get(FINAL_FAILURE_KEY) is False
    )


def _catalog_retries_spent(tracker, dataset_stable_id: str) -> bool:
    """Whether the dataset has failed MAX_ATTEMPTS times since it last succeeded, the
    latest within CATALOG_RETRY_COOLDOWN.

    Any Garage user can ask for a failed dataset again, so one that always fails would
    otherwise be rebuilt on every request, on the largest worker if an escalation pinned
    it there. The cool-down lets it be tried again once whatever failed may have changed.
    """
    if tracker.attempts_since_success(dataset_stable_id) < MAX_ATTEMPTS:
        return False
    last = tracker.last_failure(dataset_stable_id)
    if last is None or last.finished_at is None:
        return False
    finished_at = last.finished_at
    if finished_at.tzinfo is None:
        finished_at = finished_at.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - finished_at < CATALOG_RETRY_COOLDOWN


def _stalled_rows(row_id):
    """The tracking row, if it has stalled: unfinished, and unchanged for too long."""
    final = TaskExecutionLog.metadata_[FINAL_FAILURE_KEY].as_boolean()
    return and_(
        TaskExecutionLog.id == row_id,
        or_(
            TaskExecutionLog.status.in_([STATUS_TRIGGERED, STATUS_IN_PROGRESS]),
            and_(
                TaskExecutionLog.status == STATUS_FAILED,
                func.coalesce(final, False).is_(False),
            ),
        ),
        last_activity_before(STALLED_AFTER_SECONDS),
    )


def _is_stalled(db_session: Session, row_id) -> bool:
    return (
        db_session.query(TaskExecutionLog.id).filter(_stalled_rows(row_id)).first()
        is not None
    )


def _restart_stalled(
    tracker,
    db_session: Session,
    row_id,
    task_id: str,
    size: Size,
    stalled_status: str,
    stalled_since: Optional[datetime],
) -> str:
    """Record the stall as a failed attempt, then restart the build or fail it for good.

    Both are a single conditional update of a row that is still stalled, so of two
    requests at once only one acts. Returns "restarted", "failed" or "already started".
    """
    attempts = tracker.attempts_since_success(task_id)
    give_up = attempts + 1 >= MAX_ATTEMPTS
    row = TaskExecutionLog
    values = (
        {
            row.status: STATUS_FAILED,
            row.error_message: "The conversion stalled too many times",
            row.completed_at: func.now(),
            row.metadata_: {FINAL_FAILURE_KEY: True},
        }
        if give_up
        else {
            row.status: STATUS_TRIGGERED,
            row.error_message: None,
            row.triggered_at: func.now(),
            row.completed_at: None,
            row.metadata_: {"size": size.value, "restarted_from": stalled_status},
        }
    )
    changed = db_session.execute(
        update(TaskExecutionLog)
        .where(_stalled_rows(row_id))
        .values(values)
        .returning(TaskExecutionLog.id)
        .execution_options(synchronize_session=False)
    ).first()
    if changed is None:
        db_session.rollback()
        return "already started"
    _record_stall(tracker, task_id, stalled_status, stalled_since)
    if give_up:
        db_session.commit()
        logging.warning("User task %s stalled too many times; failed for good", task_id)
        return "failed"
    logging.warning(
        "User task %s stalled while %s; restarting", task_id, stalled_status
    )
    return "restarted"


def _record_stall(tracker, task_id: str, stalled_status, stalled_since) -> None:
    tracker.record_attempt(
        task_id,
        status=STATUS_FAILED,
        started_at=stalled_since or datetime.now(timezone.utc),
        failure_kind=STALLED,
        error=RuntimeError(f"Stalled while {stalled_status}"),
    )


def _aware(value: Optional[datetime]) -> Optional[datetime]:
    """The tracker's timestamps are stored without a zone, in the database's UTC."""
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


def _one_size_up(size: Size) -> Size:
    ladder = [tier.size for tier in SIZE_TIERS]
    return ladder[min(ladder.index(size) + 1, len(ladder) - 1)]


def _dispatched_size(row) -> Optional[Size]:
    """The size of the worker the row's build was last sent to, or None if unrecorded.

    Recorded by the trigger, by the worker's heartbeats, and by a worker that escalates.
    """
    if row is None:
        return None
    return Size.parse((row.metadata_ or {}).get("size"))


def _restart_size(measured: Size, dispatched: Optional[Size], stalled_status) -> Size:
    """The size to restart a stalled build on.

    Escalated from the size it last ran on, not re-measured from the archive: that
    would send every restart back to the same rung and never reach the largest.
    """
    size = dispatched or measured
    if stalled_status == STATUS_IN_PROGRESS:
        # Killed while running, most likely for want of memory or disk.
        return _one_size_up(size)
    return size


def _user_task(
    request: UserDatasetRequest, kind: str, required: bool = True
) -> Optional[tuple[str, str]]:
    """(owner's user id, newest task id of this kind) of a live dataset the request may
    start. `required` logs a dataset with no such task as a problem."""
    with UsersDatabase().start_db_session() as session:
        dataset = session.get(UserDataset, request.dataset_id)
        if dataset is None:
            logging.info("Dataset %s does not exist", request.dataset_id)
            return None
        if (
            request.user_key is not None
            and user_storage_key(dataset.user_id) != request.user_key
        ):
            logging.warning(
                "Ignoring an upload of dataset %s under another user's folder",
                request.dataset_id,
            )
            return None
        if dataset.created_at <= expiry_cutoff():
            logging.info("Dataset %s has expired", request.dataset_id)
            return None
        task_id = (
            session.query(UserTask.id)
            .join(t_user_task_dataset, t_user_task_dataset.c.task_id == UserTask.id)
            .filter(
                t_user_task_dataset.c.dataset_id == dataset.id,
                UserTask.kind == kind,
            )
            .order_by(UserTask.created_at.desc(), UserTask.id.desc())
            .limit(1)
            .scalar()
        )
        if task_id is None:
            if required:
                logging.warning("Dataset %s has no %s task", request.dataset_id, kind)
            return None
        return dataset.user_id, task_id


def _latest_under_another_version(
    db_session: Session, task_id: str
) -> Optional[TaskExecutionLog]:
    """The task's newest tracking row under another converter version, if any.

    A new converter version must not start finished conversions again: the API reads
    the newest row whatever its version, and rebuilding is not asked for here. A build
    that stalled under the old version is restarted under this one.
    """
    return (
        db_session.query(TaskExecutionLog)
        .filter(
            TaskExecutionLog.task_name == USER_TASK_NAME,
            TaskExecutionLog.entity_id == task_id,
            TaskExecutionLog.run_id != PARQUET_CONVERTER_VERSION,
        )
        .order_by(TaskExecutionLog.id.desc())
        .first()
    )


def _largest_member_bytes(blob) -> Optional[int]:
    """The largest uncompressed file in the uploaded zip, which sizes the Parquet worker."""
    sizes = _archive_bytes(blob)
    return sizes[0] if sizes is not None else None


def _archive_bytes(blob) -> Optional[tuple[int, int]]:
    """(largest, total) uncompressed bytes of the uploaded zip's files.

    The largest file sizes the Parquet worker, the total the validator: it loads every
    table. Read from the zip's central directory, at its end, without downloading the
    file. None when nothing is uploaded. A file whose directory cannot be read is sized
    by its own length: the task will fail on any worker, so it should fail on a small
    one, and fail for good there rather than have this message redelivered forever.
    """
    try:
        blob.reload()
    except NotFound:
        return None
    length = int(blob.size or 0)
    try:
        with blob.open("rb", chunk_size=CENTRAL_DIRECTORY_CHUNK) as handle:
            with zipfile.ZipFile(handle) as archive:
                sizes = [m.file_size for m in archive.infolist() if not m.is_dir()]
    except Exception as error:
        logging.warning("Could not read the zip's directory: %r", error)
        return length, length
    if not sizes:
        return length, length
    return max(sizes), sum(sizes)
