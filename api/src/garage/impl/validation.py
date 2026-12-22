"""The GTFS validation of a user's dataset: a `garage_validation` user task next to its `garage` one.

The validator worker writes `report_<version>.json`, `report_<version>.html` and
`system_errors_<version>.json` to the task's folder and records them in user_task_file. Its state is
in TaskExecutionTracker under task_name = `garage_validation`, entity_id = the task id.
"""

import re
from typing import List, Optional, Tuple

from garage_gen.models.user_dataset_validation import UserDatasetValidation
from garage_gen.models.user_dataset_validation_status import UserDatasetValidationStatus
from shared.common.error_handling import user_dataset_validation_failed
from shared.common.user_task_state import (
    TRACKER_COMPLETED,
    TRACKER_IN_PROGRESS,
    TRACKER_TRIGGERED,
    TaskState,
)

TASK_KIND_VALIDATION = "garage_validation"
# The preference that validates every upload, and the feature flag gating it, which also gates validation.
PREFERENCE_NAMESPACE = "garage"
AUTO_VALIDATE_KEY = "auto_validate"

_REPORT_JSON = re.compile(r"^report_(?P<version>.+)\.json$")

_STATUS_BY_TRACKER = {
    TRACKER_TRIGGERED: UserDatasetValidationStatus.PENDING,
    TRACKER_IN_PROGRESS: UserDatasetValidationStatus.RUNNING,
    TRACKER_COMPLETED: UserDatasetValidationStatus.COMPLETED,
}


def _report(task_files: List[Tuple[str, str]]) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """(validator version, JSON report URL, HTML report URL) from the task's recorded files."""
    urls = dict(task_files)
    for filename, url in task_files:
        match = _REPORT_JSON.match(filename)
        if match:
            version = match["version"]
            return version, url, urls.get(f"report_{version}.html")
    return None, None, None


def to_api(state: Optional[TaskState], task_files: List[Tuple[str, str]]) -> UserDatasetValidation:
    """The validation of a dataset that has a validation task, from its tracked state and files."""
    if state is None:
        return UserDatasetValidation(status=UserDatasetValidationStatus.PENDING)
    if state.final_failure:
        return UserDatasetValidation(status=UserDatasetValidationStatus.FAILED, error=user_dataset_validation_failed)
    # A failed attempt that is being retried on a larger worker, or a status the tracker may add later.
    status = _STATUS_BY_TRACKER.get(state.status, UserDatasetValidationStatus.RUNNING)
    if status != UserDatasetValidationStatus.COMPLETED:
        return UserDatasetValidation(status=status)
    version, json_url, html_url = _report(task_files)
    return UserDatasetValidation(
        status=status, validator_version=version, report_json_url=json_url, report_html_url=html_url
    )


def needs_request(state: Optional[TaskState]) -> bool:
    """Whether a validation should be asked for again: never started, or stalled."""
    return state is None or state.stalled


def is_under_way(state: Optional[TaskState]) -> bool:
    return state is not None and not state.stalled and not state.final_failure and state.status != TRACKER_COMPLETED
