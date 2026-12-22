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
"""The task names recorded in task_run.task_name by TaskExecutionTracker.

Every task that tracks its runs must use a member of TaskName, so the Operations API can
list the tasks and validate a task_name filter without querying the database. Add a member
here before a new task starts tracking runs; keep a member after its task is retired while
its runs are still in the database.
"""

from dataclasses import dataclass
from enum import StrEnum


class TaskName(StrEnum):
    GTFS_VALIDATION = "gtfs_validation"
    PARQUET_GENERATION = "parquet_generation"
    NOTIFICATIONS_DISPATCH_RUN = "notifications_dispatch_run"
    SEAL_ORCHESTRATOR_RUN = "seal_orchestrator_run"
    SEAL_BACKFILL_RUN = "seal_backfill_run"
    # Shared with the users database: user_task.kind, which the API reads state by.
    GARAGE_CONVERSION = "garage"
    GARAGE_VALIDATION = "garage_validation"


@dataclass(frozen=True)
class TaskNameInfo:
    label: str
    description: str
    run_id_meaning: str


TASK_NAME_INFO: dict[TaskName, TaskNameInfo] = {
    TaskName.GTFS_VALIDATION: TaskNameInfo(
        label="GTFS validation reports",
        description=(
            "Rebuilds GTFS validation reports for datasets, usually after a GTFS "
            "Validator release. One entry per dataset; an entry completes when its "
            "validation report is processed."
        ),
        run_id_meaning="GTFS Validator version",
    ),
    TaskName.PARQUET_GENERATION: TaskNameInfo(
        label="Parquet generation",
        description=(
            "Converts GTFS datasets into Parquet files on demand. One entry per "
            "dataset."
        ),
        run_id_meaning="Parquet converter version",
    ),
    TaskName.NOTIFICATIONS_DISPATCH_RUN: TaskNameInfo(
        label="Notifications dispatch",
        description=(
            "Sends queued notification events to subscribers. One entry per worker "
            "batch."
        ),
        run_id_meaning="Dispatch run ID",
    ),
    TaskName.SEAL_ORCHESTRATOR_RUN: TaskNameInfo(
        label="Seal of reliability",
        description="Computes the seal of reliability for feeds. One entry per batch.",
        run_id_meaning="Run prefix and start time",
    ),
    TaskName.SEAL_BACKFILL_RUN: TaskNameInfo(
        label="Seal of reliability backfill",
        description=(
            "Backfills historical seal of reliability results. One entry per batch."
        ),
        run_id_meaning="Run prefix and start time",
    ),
    TaskName.GARAGE_CONVERSION: TaskNameInfo(
        label="Garage conversion",
        description=(
            "Converts the GTFS datasets users upload to the Garage into Parquet files. "
            "One entry per user task."
        ),
        run_id_meaning="Parquet converter version",
    ),
    TaskName.GARAGE_VALIDATION: TaskNameInfo(
        label="Garage validation",
        description=(
            "Validates the GTFS datasets users upload to the Garage with the GTFS "
            "validator. One entry per user task."
        ),
        run_id_meaning="Always garage_validation: one run for every user task",
    ),
}
