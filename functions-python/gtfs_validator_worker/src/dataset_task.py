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
"""Validate one stored dataset and publish its reports, as the workflow does today.

Same report paths and names, same skip-if-reports-exist check, same hand-off to
`process-validation-report`, which stays the step that marks the dataset completed.
Returns normally on failure: the attempt is recorded, and Cloud Tasks must not retry
a run that the worker re-queues itself on a bigger size when that is what is needed.
"""

import logging
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from google.cloud import storage
from sqlalchemy.orm import Session

from runtime.budget import HeapBudget
from runtime.cli_runner import (
    REPORT_HTML,
    REPORT_JSON,
    SYSTEM_ERRORS,
    ValidatorFailed,
    ValidatorTimeout,
    run_validator,
)
from shared.database_gen.sqlacodegen_models import Gtfsdataset, TaskExecutionAttempt
from shared.helpers.ephemeral_workdir import EphemeralOrDebugWorkdir
from shared.helpers.sizing import (
    Basis,
    Size,
    classify_failure,
    demote,
    escalate,
    fits_within,
    function_name,
    measure_dataset,
    record_size_override,
    size_override,
    tier_for,
)
from shared.helpers.task_execution.task_execution_tracker import TaskExecutionTracker
from shared.helpers.task_execution.task_names import TaskName
from shared.helpers.utils import (
    create_http_gtfs_validator_task,
    create_http_process_validation_report_task,
)
from shared.helpers.validator_policy import (
    DOWNSIZE_HEADROOM,
    DOWNSIZE_STREAK,
    MAX_ATTEMPTS,
    MEASURE,
    SIZE_CONFIG_NAMESPACE,
    SIZE_TIERS,
    WORKER_BASE,
)

TASK_NAME = TaskName.GTFS_VALIDATION.value
WORKDIR_PREFIX = "gtfs_validator_"


@dataclass(frozen=True)
class ValidatorRuntime:
    """What the worker was started with, read once per instance."""

    jar_path: str
    version: str
    volume_path: str
    budget: HeapBudget
    deadline_seconds: Optional[float] = None


def report_names(version: str) -> dict:
    """CLI output name -> published name, e.g. report.json -> report_9.0.1.json."""
    return {
        REPORT_JSON: f"report_{version}.json",
        REPORT_HTML: f"report_{version}.html",
        SYSTEM_ERRORS: f"system_errors_{version}.json",
    }


def own_variant() -> Optional[Size]:
    """This worker's size, from the service name Cloud Run gives it."""
    service = os.getenv("K_SERVICE") or ""
    for size in Size:
        if service == function_name(WORKER_BASE, size, os.getenv("ENVIRONMENT", "")):
            return size
    return None


def _reports_exist(bucket, prefix: str, version: str) -> bool:
    return all(
        bucket.blob(f"{prefix}/{name}").exists()
        for name in report_names(version).values()
    )


def _publish(bucket, prefix: str, files: dict, version: str) -> list:
    published = []
    # report.json last: its presence is what says the reports are there.
    names = sorted(
        report_names(version).items(), key=lambda item: item[0] == REPORT_JSON
    )
    for source_name, target_name in names:
        path = files.get(source_name)
        if path is None:
            continue
        blob = bucket.blob(f"{prefix}/{target_name}")
        blob.upload_from_filename(str(path), predefined_acl="publicRead")
        published.append(blob.name)
    return published


def _publish_system_errors(bucket, prefix: str, error, version: str) -> None:
    """Publish only system_errors for a run the validator could not finish, as the
    workflow does: a report from such a run would read as a feed with no notices."""
    files = getattr(getattr(error, "run_result", None), "files", None) or {}
    if SYSTEM_ERRORS not in files:
        return
    try:
        _publish(bucket, prefix, {SYSTEM_ERRORS: files[SYSTEM_ERRORS]}, version)
    except Exception:
        logging.exception("Could not publish the system errors of %s", prefix)


def _dataset_row(db_session, dataset_id: str):
    try:
        return (
            db_session.query(Gtfsdataset)
            .filter(Gtfsdataset.stable_id == dataset_id)
            .one_or_none()
        )
    except Exception:
        logging.exception("Could not read dataset %s", dataset_id)
        db_session.rollback()
        return None


def _attempt_metadata(runtime: ValidatorRuntime, run_result=None) -> dict:
    metadata = runtime.budget.as_metadata()
    metadata["peak_volume_bytes"] = getattr(run_result, "peak_volume_bytes", None)
    metadata["validator_version"] = runtime.version
    return metadata


def _escalate(
    tracker, db_session, dataset, feed_id, dataset_id, variant, error, payload
) -> Optional[Size]:
    """Move the feed up one size and re-queue, for a resource failure only."""
    kind = classify_failure(error)
    if not kind.is_resource:
        return None
    attempts = tracker.attempts_since_success(dataset_id)
    target = escalate(variant, SIZE_TIERS, attempts=attempts, max_attempts=MAX_ATTEMPTS)
    feed = getattr(dataset, "feed", None)
    if target is None or feed is None:
        logging.warning(
            "Not escalating %s: %s on %s after %s attempt(s)",
            dataset_id,
            kind.value,
            variant.value if variant else "an unknown worker",
            attempts,
        )
        return None
    if size_override(db_session, feed, SIZE_CONFIG_NAMESPACE).locked:
        logging.warning(
            "Not escalating %s: feed %s has a locked size", dataset_id, feed.stable_id
        )
        return None

    record_size_override(
        db_session,
        feed,
        dataset,
        target,
        tiers=SIZE_TIERS,
        namespace=SIZE_CONFIG_NAMESPACE,
        by=MEASURE,
    )
    db_session.commit()
    create_http_gtfs_validator_task(
        feed_id,
        dataset_id,
        size=target,
        bypass_db_update=payload.bypass_db_update,
        variant_basis=Basis.AUTO.value,
        override=target.value,
    )
    logging.info(
        "Escalated %s from %s to %s after %s",
        dataset_id,
        variant.value,
        target.value,
        kind.value,
    )
    return target


def _downsize(db_session, dataset, variant: Optional[Size], version: str) -> None:
    """Lower the feed's size after a streak of comfortable runs on the smaller rung.

    Compares the JVM's peak RSS against the smaller rung's heap, and the measured total
    against its band. Best-effort: never fails a run that worked.
    """
    try:
        target = demote(variant, SIZE_TIERS)
        feed = getattr(dataset, "feed", None)
        if target is None or feed is None:
            return
        current = size_override(db_session, feed, SIZE_CONFIG_NAMESPACE)
        if current.size is not variant or current.locked:
            return
        dataset_ids = [
            row[0]
            for row in db_session.query(Gtfsdataset.stable_id)
            .filter(Gtfsdataset.feed_id == feed.id)
            .all()
        ]
        attempts = (
            db_session.query(TaskExecutionAttempt)
            .filter(
                TaskExecutionAttempt.task_name == TASK_NAME,
                TaskExecutionAttempt.run_id == version,
                TaskExecutionAttempt.entity_id.in_(dataset_ids),
            )
            .order_by(TaskExecutionAttempt.finished_at.desc())
            .limit(DOWNSIZE_STREAK)
            .all()
        )
        if len(attempts) < DOWNSIZE_STREAK:
            return
        tier = tier_for(target, SIZE_TIERS)
        for attempt in attempts:
            if (
                attempt.status != "completed"
                or attempt.variant != variant.value
                or not fits_within(
                    tier,
                    peak_vms_bytes=attempt.peak_rss_bytes,
                    largest_member_bytes=(attempt.metadata_ or {}).get("measure_bytes"),
                    headroom=DOWNSIZE_HEADROOM,
                )
            ):
                return
        record_size_override(
            db_session,
            feed,
            dataset,
            target,
            tiers=SIZE_TIERS,
            namespace=SIZE_CONFIG_NAMESPACE,
            by=MEASURE,
        )
        db_session.commit()
        logging.info(
            "Lowered %s from %s to %s", feed.stable_id, variant.value, target.value
        )
    except Exception:
        logging.exception("Could not review the worker size")
        db_session.rollback()


@dataclass(frozen=True)
class DatasetTask:
    feed_id: str
    dataset_id: str
    bypass_db_update: bool = False
    variant_basis: Optional[str] = None
    override: Optional[str] = None


def validate_dataset(
    payload: DatasetTask, runtime: ValidatorRuntime, db_session: Session
) -> dict:
    feed_id, dataset_id, version = payload.feed_id, payload.dataset_id, runtime.version
    bucket = storage.Client().get_bucket(os.environ["DATASETS_BUCKET_NAME"])
    prefix = f"{feed_id}/{dataset_id}"

    if _reports_exist(bucket, prefix, version):
        logging.info("Reports for %s %s already exist", dataset_id, version)
        if not payload.bypass_db_update:
            create_http_process_validation_report_task(feed_id, dataset_id, version)
        return {"status": "skipped", "reason": "reports exist", "dataset": dataset_id}

    tracker = TaskExecutionTracker(
        task_name=TASK_NAME, run_id=version, db_session=db_session
    )
    tracker.ensure_run(params={"validator_version": version})
    # The reports are missing, so a completed row is stale (reports deleted, or a run
    # that bypassed the DB). Never touches a row another worker holds.
    tracker.release_for_retry(dataset_id)
    if not tracker.try_acquire(dataset_id, execution_ref=os.getenv("K_REVISION")):
        db_session.commit()
        return {"status": "skipped", "reason": "in progress", "dataset": dataset_id}
    db_session.commit()

    variant = own_variant()
    started_at = datetime.now(timezone.utc)
    dataset = _dataset_row(db_session, dataset_id)
    measure_bytes = (
        measure_dataset(db_session, dataset, by=MEASURE)[0] if dataset else None
    )

    def heartbeat() -> None:
        try:
            tracker.heartbeat(dataset_id)
            db_session.commit()
        except Exception:
            logging.exception("Heartbeat failed for %s", dataset_id)
            db_session.rollback()

    run_result = None
    try:
        with EphemeralOrDebugWorkdir(
            owner_prefix=WORKDIR_PREFIX,
            dir=runtime.volume_path,
            prefix=f"{dataset_id}_",
        ) as workdir_name:
            workdir = Path(workdir_name)
            archive = workdir / f"{dataset_id}.zip"
            bucket.blob(f"{prefix}/{dataset_id}.zip").download_to_filename(str(archive))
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
                # A killed JVM leaves no account worth publishing.
                if not isinstance(error, ValidatorTimeout):
                    _publish_system_errors(bucket, prefix, error, version)
                raise
            # The archive is no longer needed; free the volume before uploading.
            archive.unlink(missing_ok=True)
            published = _publish(bucket, prefix, run_result.files, version)

        metadata = _attempt_metadata(runtime, run_result)
        metadata["measure_bytes"] = measure_bytes
        tracker.record_attempt(
            dataset_id,
            status="completed",
            started_at=started_at,
            variant=variant.value if variant else None,
            variant_basis=payload.variant_basis,
            override_at_attempt=payload.override,
            metrics=run_result.metrics(),
            metadata=metadata,
        )
        if payload.bypass_db_update:
            tracker.mark_completed(dataset_id)
        db_session.commit()
    except Exception as error:
        return _record_failure(
            error,
            tracker,
            db_session,
            dataset,
            payload,
            runtime,
            variant,
            started_at,
            run_result,
        )

    _downsize(db_session, dataset, variant, version)
    if not payload.bypass_db_update:
        try:
            create_http_process_validation_report_task(feed_id, dataset_id, version)
        except Exception as error:
            # The reports are published and the attempt recorded; only the DB update is
            # missing. Re-queuing the dataset skips validation and queues it again.
            logging.exception("Could not queue process-validation-report")
            return {"status": "error", "dataset": dataset_id, "error": repr(error)}
    return {"status": "success", "dataset": dataset_id, "reports": published}


def _record_failure(
    error,
    tracker,
    db_session,
    dataset,
    payload,
    runtime,
    variant,
    started_at,
    run_result,
) -> dict:
    dataset_id = payload.dataset_id
    logging.error("Validation failed for %s", dataset_id, exc_info=error)
    db_session.rollback()
    run_result = run_result or getattr(error, "run_result", None)
    try:
        tracker.mark_failed(dataset_id, error_message=str(error) or repr(error))
        # Before escalating: the bigger worker's claim is refused while this one still
        # holds the entity, and a failed escalation must not take the failure with it.
        db_session.commit()
        try:
            escalated_to = _escalate(
                tracker,
                db_session,
                dataset,
                payload.feed_id,
                dataset_id,
                variant,
                error,
                payload,
            )
        except Exception:
            logging.exception("Could not escalate %s", dataset_id)
            db_session.rollback()
            escalated_to = None
        tracker.record_attempt(
            dataset_id,
            status="failed",
            started_at=started_at,
            variant=variant.value if variant else None,
            variant_basis=payload.variant_basis,
            override_at_attempt=payload.override,
            escalated_to=escalated_to.value if escalated_to else None,
            failure_kind=classify_failure(error).value,
            error=error,
            metrics=run_result.metrics() if run_result else None,
            metadata=_attempt_metadata(runtime, run_result),
        )
        db_session.commit()
    except Exception:
        logging.exception("Could not record the failure for %s", dataset_id)
        db_session.rollback()
    return {"status": "error", "dataset": dataset_id, "error": repr(error)}
