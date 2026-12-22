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
from unittest.mock import patch

from fastapi.testclient import TestClient

import main
from dataset_task import ValidatorRuntime
from runtime.budget import HeapBudget

RUNTIME = ValidatorRuntime(
    jar_path="cli.jar",
    version="9.0.1",
    volume_path="/tmp",
    budget=HeapBudget(None, None, None),
)

client = TestClient(main.app)


def test_version_has_the_web_validator_shape():
    with patch.object(main, "get_runtime", return_value=RUNTIME):
        assert client.get("/version").json() == {"version": "9.0.1"}


def test_rejects_a_dataset_of_another_feed():
    response = client.post(
        "/tasks/validate-dataset", json={"feed_id": "mdb-2", "dataset_id": "mdb-1-x"}
    )
    assert response.status_code == 200
    assert response.json()["status"] == "error"


def test_a_feed_id_must_be_a_whole_prefix():
    """mdb-18 must not accept a dataset of mdb-1826."""
    response = client.post(
        "/tasks/validate-dataset",
        json={"feed_id": "mdb-18", "dataset_id": "mdb-1826-202601010000"},
    )
    assert response.json()["status"] == "error"


def test_health():
    assert client.get("/health").json() == {"status": "ok"}


def test_runs_the_dataset_task():
    with patch.object(main, "_validate", return_value={"status": "success"}) as run:
        response = client.post(
            "/tasks/validate-dataset",
            json={
                "feed_id": "mdb-1",
                "dataset_id": "mdb-1-x",
                "bypass_db_update": True,
            },
        )
    assert response.json() == {"status": "success"}
    task = run.call_args.args[0]
    assert task.bypass_db_update is True


def test_unexpected_errors_are_still_200():
    with patch.object(main, "_validate", side_effect=RuntimeError("db down")):
        response = client.post(
            "/tasks/validate-dataset",
            json={"feed_id": "mdb-1", "dataset_id": "mdb-1-x"},
        )
    assert response.status_code == 200
    assert response.json()["status"] == "error"


def test_runs_the_user_dataset_task():
    with patch.object(
        main, "_validate_user_dataset", return_value={"status": "success"}
    ) as run:
        response = client.post(
            "/tasks/validate-user-dataset",
            json={"user_task_id": "task-1", "variant_basis": "auto"},
        )
    assert response.status_code == 200
    assert response.json() == {"status": "success"}
    task = run.call_args.args[0]
    assert (task.user_task_id, task.variant_basis) == ("task-1", "auto")


def test_user_dataset_errors_are_still_200():
    with patch.object(
        main, "_validate_user_dataset", side_effect=RuntimeError("db down")
    ):
        response = client.post(
            "/tasks/validate-user-dataset", json={"user_task_id": "task-1"}
        )
    assert response.status_code == 200
    assert response.json()["status"] == "error"
    assert response.json()["user_task"] == "task-1"
