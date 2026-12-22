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
"""GTFS validation worker: the CLI in a container, run per dataset from Cloud Tasks.

Public validation routes can be mounted on this app later; they would reuse
`runtime/` and not `dataset_task`.
"""

import logging
import os
from functools import lru_cache
from typing import Optional

from fastapi import FastAPI
from pydantic import BaseModel

from dataset_task import DatasetTask, ValidatorRuntime, validate_dataset
from runtime.budget import compute_heap_budget
from runtime.version import read_jar_version
from shared.database.database import with_db_session
from shared.helpers.logger import init_logger
from user_dataset_task import UserDatasetTask, validate_user_dataset


def _init_logging() -> None:
    init_logger()
    # basicConfig's plain handler repeats every line the Cloud Logging handler writes.
    root = logging.getLogger()
    if len(root.handlers) > 1:
        root.handlers = [
            h for h in root.handlers if type(h) is not logging.StreamHandler
        ]


_init_logging()

app = FastAPI(title="GTFS validation worker")


@lru_cache(maxsize=1)
def get_runtime() -> ValidatorRuntime:
    jar_path = os.getenv("VALIDATOR_JAR", "/opt/gtfs-validator/gtfs-validator-cli.jar")
    volume_path = os.getenv("VALIDATOR_WORKDIR", "/tmp/in-memory")
    version = read_jar_version(jar_path)
    logging.info("GTFS validator %s from %s", version, jar_path)
    return ValidatorRuntime(
        jar_path=jar_path,
        version=version,
        volume_path=volume_path,
        budget=compute_heap_budget(volume_path),
        # Under the 1800s request timeout, leaving time to download and upload.
        deadline_seconds=float(os.getenv("VALIDATOR_DEADLINE_SECONDS", "1500")),
    )


class ValidateDatasetRequest(BaseModel):
    feed_id: str
    dataset_id: str
    bypass_db_update: bool = False
    variant_basis: Optional[str] = None
    override: Optional[str] = None


class ValidateUserDatasetRequest(BaseModel):
    user_task_id: str
    variant_basis: Optional[str] = None


@app.get("/version")
def version() -> dict:
    """Same shape as the web validator's `/version`, so callers can switch over."""
    return {"version": get_runtime().version}


# Not /healthz: Cloud Run reserves some paths ending in "z".
@app.get("/health")
def healthz() -> dict:
    return {"status": "ok"}


@with_db_session
def _validate(task: DatasetTask, db_session=None) -> dict:
    return validate_dataset(task, get_runtime(), db_session)


@app.post("/tasks/validate-dataset")
def validate_dataset_task(request: ValidateDatasetRequest) -> dict:
    """Always 200: failures are recorded and re-queued by the worker, not Cloud Tasks.

    A plain `def`, so FastAPI runs it in a worker thread and the blocking JVM run does
    not stall the event loop. Cloud Run concurrency is 1, so there is one at a time.
    """
    # With the dash: mdb-18 must not match mdb-1826-...
    if not request.dataset_id.startswith(f"{request.feed_id}-"):
        return {
            "status": "error",
            "error": f"{request.feed_id} is not a prefix of {request.dataset_id}",
        }
    try:
        return _validate(DatasetTask(**request.model_dump()))
    except Exception as error:
        logging.exception("Validation of %s failed", request.dataset_id)
        return {"status": "error", "dataset": request.dataset_id, "error": repr(error)}


@with_db_session
def _validate_user_dataset(task: UserDatasetTask, db_session=None) -> dict:
    return validate_user_dataset(task, get_runtime(), db_session)


@app.post("/tasks/validate-user-dataset")
def validate_user_dataset_task(request: ValidateUserDatasetRequest) -> dict:
    """A Garage user's dataset, for its `garage_validation` user task. Always 200, as
    `/tasks/validate-dataset`: failures are recorded and re-queued by the worker."""
    try:
        return _validate_user_dataset(UserDatasetTask(**request.model_dump()))
    except Exception as error:
        logging.exception("Validation of user task %s failed", request.user_task_id)
        return {
            "status": "error",
            "user_task": request.user_task_id,
            "error": repr(error),
        }
