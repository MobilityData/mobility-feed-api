#
#   MobilityData 2026
#
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#  You may obtain a copy of the License at
#
#        http://www.apache.org/licenses/LICENSE-2.0
#
#  Unless required by applicable law or agreed to in writing, software
#  distributed under the License is distributed on an "AS IS" BASIS,
#  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.
#
"""Validate a dataset a user uploaded to the Garage, for its `garage_validation` user task.

Reads the upload from the private user datasets bucket and writes the reports to the
task's folder in the user task outputs bucket, then records them in user_task_file, which
is what the Garage API returns and what deleting the dataset removes. Nothing is written
to the catalog database and `process-validation-report` is not queued.

Tracked as `garage_validation` with entity_id = user_task.id, as the parquet builder
tracks a Garage conversion. A failure is final, and shown to the user as failed, unless it
is re-queued on a larger worker.
"""

import logging
import os
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from sqlalchemy.orm import Session

from dataset_task import ValidatorRuntime, own_variant, report_names
from runtime.cli_runner import (
    REPORT_JSON,
    SYSTEM_ERRORS,
    ValidatorFailed,
    ValidatorTimeout,
    run_validator,
)
from shared.common import user_data_storage
from shared.common.user_data_paths import task_files_prefix
from shared.common.user_task_state import FINAL_FAILURE_KEY
from shared.database.users_database import UsersDatabase
from shared.helpers.ephemeral_workdir import EphemeralOrDebugWorkdir
from shared.helpers.sizing import Basis, Size, classify_failure, escalate
from shared.helpers.task_execution.task_execution_tracker import (
    STATUS_FAILED,
    TaskExecutionTracker,
)
from shared.helpers.task_execution.task_names import TaskName
from shared.helpers.utils import create_http_gtfs_validator_user_task
from shared.helpers.validator_policy import (
    GARAGE_VALIDATION_RUN_ID,
    MAX_ATTEMPTS,
    SIZE_TIERS,
    round_metadata,
    round_started_at,
)
from shared.users_database_gen.sqlacodegen_models import (
    UserTask,
    UserTaskFile,
    t_user_task_dataset,
)

USER_TASK_NAME = TaskName.GARAGE_VALIDATION.value
WORKDIR_PREFIX = "gtfs_validator_"


class UserTaskGone(Exception):
    """The user task, or its dataset, no longer exists: the user deleted it."""


@dataclass(frozen=True)
class UserDatasetTask:
    user_task_id: str
    variant_basis: Optional[str] = None


def _user_task_source(user_task_id: str) -> Optional[tuple[str, str]]:
    """The (user id, dataset id) a validation task works on, or None when it is gone."""
    with UsersDatabase().start_db_session() as session:
        row = (
            session.query(UserTask.user_id, t_user_task_dataset.c.dataset_id)
            .join(t_user_task_dataset, t_user_task_dataset.c.task_id == UserTask.id)
            .filter(UserTask.id == user_task_id, UserTask.kind == USER_TASK_NAME)
            .order_by(t_user_task_dataset.c.dataset_id)
            .first()
        )
    return (row.user_id, row.dataset_id) if row else None


def _recorded_files(user_task_id: str) -> set:
    with UsersDatabase().start_db_session() as session:
        return {
            filename
            for (filename,) in session.query(UserTaskFile.filename).filter(
                UserTaskFile.task_id == user_task_id
            )
        }


def _record_task_files(user_task_id: str, bucket_name: str, written: dict) -> None:
    """Replace the task's recorded files with this run's, {filename: (object, size)}.

    The task row is locked first, as the API's delete locks it before removing the task's
    files: either the delete waits and then removes every file written here, or this
    waits, finds the task gone, and raises UserTaskGone so the caller removes them.
    """
    with UsersDatabase().start_db_session() as session:
        locked = (
            session.query(UserTask.id)
            .filter(UserTask.id == user_task_id)
            .with_for_update()
            .one_or_none()
        )
        if locked is None:
            raise UserTaskGone(f"User task {user_task_id} no longer exists")
        session.query(UserTaskFile).filter(UserTaskFile.task_id == user_task_id).delete(
            synchronize_session=False
        )
        session.add_all(
            UserTaskFile(
                task_id=user_task_id,
                filename=filename,
                url=user_data_storage.public_url(bucket_name, object_name),
                size_bytes=size,
            )
            for filename, (object_name, size) in sorted(written.items())
        )


def _publish(bucket, prefix: str, files: dict, version: str) -> dict:
    """Upload the CLI's outputs under their published names. {filename: (object, size)}.

    No ACL: the task outputs bucket is readable by policy, by exact name.
    """
    written = {}
    # report.json last, as for the catalog: its presence says the reports are there.
    names = sorted(
        report_names(version).items(), key=lambda item: item[0] == REPORT_JSON
    )
    for source_name, target_name in names:
        path = files.get(source_name)
        if path is None:
            continue
        blob = bucket.blob(f"{prefix}{target_name}")
        blob.upload_from_filename(str(path))
        written[target_name] = (blob.name, Path(path).stat().st_size)
    return written


def _uncompressed_bytes(archive: Path) -> Optional[int]:
    try:
        with zipfile.ZipFile(archive) as zipped:
            return sum(m.file_size for m in zipped.infolist() if not m.is_dir())
    except Exception:
        return None


def _remove_output(user_id: str, user_task_id: str) -> None:
    try:
        user_data_storage.delete_task_files(user_id, user_task_id)
    except Exception:
        logging.exception("Could not remove the output of user task %s", user_task_id)


def validate_user_dataset(
    payload: UserDatasetTask, runtime: ValidatorRuntime, db_session: Session
) -> dict:
    task_id, version = payload.user_task_id, runtime.version
    tracker = TaskExecutionTracker(
        task_name=USER_TASK_NAME, run_id=GARAGE_VALIDATION_RUN_ID, db_session=db_session
    )
    tracker.ensure_run()
    # A late duplicate of a task that already failed for good must not run it again.
    if not tracker.try_acquire(
        task_id,
        execution_ref=os.getenv("K_REVISION"),
        final_failure_key=FINAL_FAILURE_KEY,
    ):
        db_session.commit()
        existing = tracker.get_entity(task_id)
        reason = (
            "failed"
            if existing is not None and existing.status == STATUS_FAILED
            else "in progress"
        )
        return {"status": "skipped", "reason": reason, "user_task": task_id}
    db_session.commit()

    source = _user_task_source(task_id)
    if source is None:
        tracker.mark_failed(
            task_id,
            error_message="The user task no longer exists",
            metadata={FINAL_FAILURE_KEY: True},
        )
        db_session.commit()
        return {"status": "skipped", "reason": "gone", "user_task": task_id}
    user_id, dataset_id = source

    names = report_names(version)
    if {names[REPORT_JSON], names[SYSTEM_ERRORS]} <= _recorded_files(task_id):
        logging.info("User task %s already has a %s report", task_id, version)
        tracker.mark_completed(task_id, metadata={"validator_version": version})
        db_session.commit()
        return {"status": "skipped", "reason": "reports exist", "user_task": task_id}

    variant = own_variant()
    started_at = datetime.now(timezone.utc)
    bucket = user_data_storage.task_outputs_bucket()
    prefix = task_files_prefix(user_id, task_id)
    measure_bytes = None

    def heartbeat() -> None:
        try:
            tracker.heartbeat(task_id)
            db_session.commit()
        except Exception:
            logging.exception("Heartbeat failed for user task %s", task_id)
            db_session.rollback()

    run_result = None
    try:
        with EphemeralOrDebugWorkdir(
            owner_prefix=WORKDIR_PREFIX,
            dir=runtime.volume_path,
            prefix=f"user_{task_id}_",
        ) as workdir_name:
            workdir = Path(workdir_name)
            archive = workdir / "source.zip"
            user_data_storage.upload_blob(user_id, dataset_id).download_to_filename(
                str(archive)
            )
            measure_bytes = _uncompressed_bytes(archive)
            try:
                run_result = run_validator(
                    jar_path=runtime.jar_path,
                    version=version,
                    input_path=archive,
                    work_dir=workdir,
                    volume_path=runtime.volume_path,
                    heap_bytes=runtime.budget.heap_bytes,
                    on_tick=heartbeat,
                    deadline_seconds=runtime.deadline_seconds,
                )
            except ValidatorFailed as error:
                # Only system_errors, as for the catalog: a report from a run the
                # validator could not finish would read as a feed with no notices.
                files = getattr(getattr(error, "run_result", None), "files", None)
                if not isinstance(error, ValidatorTimeout) and SYSTEM_ERRORS in (
                    files or {}
                ):
                    _publish_system_errors(
                        bucket, prefix, user_id, task_id, files[SYSTEM_ERRORS], version
                    )
                raise
            archive.unlink(missing_ok=True)
            written = _publish(bucket, prefix, run_result.files, version)

        _record_task_files(task_id, bucket.name, written)
        tracker.mark_completed(task_id, metadata={"validator_version": version})
        tracker.record_attempt(
            task_id,
            status="completed",
            started_at=started_at,
            variant=variant.value if variant else None,
            variant_basis=payload.variant_basis,
            metrics=run_result.metrics(),
            metadata=_attempt_metadata(runtime, run_result, measure_bytes),
        )
        db_session.commit()
        return {"status": "success", "user_task": task_id, "reports": sorted(written)}
    except Exception as error:
        logging.error("Validation failed for user task %s", task_id, exc_info=error)
        db_session.rollback()
        if isinstance(error, UserTaskGone):
            _remove_output(user_id, task_id)
        run_result = run_result or getattr(error, "run_result", None)
        escalated_to = _fail(tracker, db_session, task_id, variant, error)
        try:
            tracker.record_attempt(
                task_id,
                status="failed",
                started_at=started_at,
                variant=variant.value if variant else None,
                variant_basis=payload.variant_basis,
                escalated_to=escalated_to.value if escalated_to else None,
                failure_kind=classify_failure(error).value,
                error=error,
                metrics=run_result.metrics() if run_result else None,
                metadata=_attempt_metadata(runtime, run_result, measure_bytes),
            )
            db_session.commit()
        except Exception:
            logging.exception("Could not record the attempt for user task %s", task_id)
            db_session.rollback()
        return {"status": "error", "user_task": task_id, "error": repr(error)}


def _publish_system_errors(bucket, prefix, user_id, task_id, path, version) -> None:
    try:
        written = _publish(bucket, prefix, {SYSTEM_ERRORS: path}, version)
        _record_task_files(task_id, bucket.name, written)
    except UserTaskGone:
        # Deleted with its dataset while running: nothing would delete this file later.
        _remove_output(user_id, task_id)
    except Exception:
        logging.exception(
            "Could not publish the system errors of user task %s", task_id
        )


def _attempt_metadata(runtime, run_result, measure_bytes) -> dict:
    metadata = runtime.budget.as_metadata()
    metadata["peak_volume_bytes"] = getattr(run_result, "peak_volume_bytes", None)
    metadata["validator_version"] = runtime.version
    metadata["measure_bytes"] = measure_bytes
    return metadata


def _fail(tracker, db_session, task_id, variant, error) -> Optional[Size]:
    """Record the failure, then re-queue one size up when it was for lack of resources.

    As the parquet builder does for a Garage conversion: the failure is committed before
    the re-queue, so the bigger worker's claim finds the row `failed`; it is final unless
    a re-queue is planned, and made final again if the re-queue fails.
    """
    target = None
    # The round the user's latest request started; kept when the metadata is replaced.
    carried = {}
    try:
        row = tracker.get_entity(task_id)
        metadata = row.metadata_ if row is not None else None
        carried = round_metadata(metadata)
        if not isinstance(error, UserTaskGone) and classify_failure(error).is_resource:
            target = escalate(
                variant,
                SIZE_TIERS,
                attempts=tracker.attempts_since_success(
                    task_id, since=round_started_at(metadata)
                ),
                max_attempts=MAX_ATTEMPTS,
            )
    except Exception:
        logging.exception("Could not decide whether to retry user task %s", task_id)
        db_session.rollback()

    def record(final: bool) -> bool:
        metadata = {FINAL_FAILURE_KEY: final, **carried}
        if not final:
            # Read by the trigger if the re-queued run is lost and stalls.
            metadata["size"] = target.value
        try:
            tracker.mark_failed(
                task_id, error_message=str(error) or repr(error), metadata=metadata
            )
            db_session.commit()
            return True
        except Exception:
            logging.exception("Could not record the failure for user task %s", task_id)
            db_session.rollback()
            return False

    if not record(final=target is None) or target is None:
        return None
    try:
        create_http_gtfs_validator_user_task(
            task_id, size=target, variant_basis=Basis.AUTO.value
        )
        logging.info("Escalated user task %s to %s", task_id, target.value)
        return target
    except Exception:
        logging.exception("Could not re-queue user task %s", task_id)
        record(final=True)
        return None
