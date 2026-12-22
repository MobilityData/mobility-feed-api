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
"""The Garage user dataset adapter, with storage, the databases and the CLI faked."""

import io
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from datetime import datetime

import pytest

import user_dataset_task
from dataset_task import ValidatorRuntime
from runtime.budget import HeapBudget
from runtime.cli_runner import RunResult, ValidatorFailed
from shared.common.user_data_paths import task_files_prefix
from shared.helpers.sizing import Size
from user_dataset_task import UserDatasetTask, UserTaskGone, validate_user_dataset

TASK = "task-1"
USER = "user-1"
DATASET = "dataset-1"
VERSION = "9.0.1"
PREFIX = task_files_prefix(USER, TASK)


def _zip_bytes() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("stops.txt", "a" * 100)
        archive.writestr("trips.txt", "b" * 50)
    return buffer.getvalue()


class FakeBucket:
    name = "outputs"

    def __init__(self):
        self.uploaded = []

    def blob(self, name):
        bucket = self
        blob = MagicMock()
        blob.name = name

        def upload(path, **kwargs):
            assert "predefined_acl" not in kwargs
            bucket.uploaded.append(name)

        blob.upload_from_filename.side_effect = upload
        return blob


@pytest.fixture
def runtime(tmp_path):
    return ValidatorRuntime(
        jar_path="cli.jar",
        version=VERSION,
        volume_path=str(tmp_path),
        budget=HeapBudget(cgroup_limit_bytes=None, volume_bytes=None, heap_bytes=None),
    )


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("K_SERVICE", "gtfs-validator-s-dev")
    monkeypatch.setenv("WORKDIR_ROOT", str(tmp_path))


@pytest.fixture
def tracker():
    with patch.object(user_dataset_task, "TaskExecutionTracker") as cls:
        instance = cls.return_value
        instance.try_acquire.return_value = True
        instance.attempts_since_success.return_value = 0
        instance.get_entity.return_value = SimpleNamespace(
            status="in_progress", metadata_=None
        )
        yield instance


@pytest.fixture
def storage():
    """The user data buckets: the upload downloads as a small zip."""
    bucket = FakeBucket()
    upload = MagicMock()
    upload.download_to_filename.side_effect = lambda path: Path(path).write_bytes(
        _zip_bytes()
    )
    with patch.object(
        user_dataset_task.user_data_storage, "task_outputs_bucket", return_value=bucket
    ), patch.object(
        user_dataset_task.user_data_storage, "upload_blob", return_value=upload
    ) as upload_blob, patch.object(
        user_dataset_task.user_data_storage, "delete_task_files"
    ) as delete_files:
        yield SimpleNamespace(
            bucket=bucket, upload_blob=upload_blob, delete_files=delete_files
        )


@pytest.fixture
def users_db():
    """The users database: the task's source, its recorded files, and what is recorded."""
    with patch.object(
        user_dataset_task, "_user_task_source", return_value=(USER, DATASET)
    ) as source, patch.object(
        user_dataset_task, "_recorded_files", return_value=set()
    ) as recorded, patch.object(
        user_dataset_task, "_record_task_files"
    ) as record:
        yield SimpleNamespace(source=source, recorded=recorded, record=record)


def _successful_run(**kwargs):
    out = kwargs["work_dir"] / "output"
    out.mkdir(parents=True, exist_ok=True)
    files = {}
    for name in ("report.json", "report.html", "system_errors.json"):
        (out / name).write_text("{}")
        files[name] = out / name
    return RunResult(version=VERSION, output_dir=out, files=files, peak_rss_bytes=10)


def _call(runtime, run=_successful_run):
    with patch.object(
        user_dataset_task, "run_validator", side_effect=run
    ) as runner, patch.object(
        user_dataset_task, "create_http_gtfs_validator_user_task"
    ) as requeue:
        result = validate_user_dataset(UserDatasetTask(TASK), runtime, MagicMock())
    return result, runner, requeue


def test_publishes_the_reports_to_the_task_folder_and_records_them(
    env, runtime, tracker, storage, users_db
):
    result, runner, _ = _call(runtime)

    assert result["status"] == "success"
    storage.upload_blob.assert_called_once_with(USER, DATASET)
    assert runner.call_args.kwargs["input_path"].name == "source.zip"
    assert storage.bucket.uploaded == [
        f"{PREFIX}report_{VERSION}.html",
        f"{PREFIX}system_errors_{VERSION}.json",
        f"{PREFIX}report_{VERSION}.json",
    ]
    task_id, bucket_name, written = users_db.record.call_args.args
    assert (task_id, bucket_name) == (TASK, "outputs")
    assert written == {
        f"report_{VERSION}.json": (f"{PREFIX}report_{VERSION}.json", 2),
        f"report_{VERSION}.html": (f"{PREFIX}report_{VERSION}.html", 2),
        f"system_errors_{VERSION}.json": (f"{PREFIX}system_errors_{VERSION}.json", 2),
    }
    tracker.mark_completed.assert_called_once_with(
        TASK, metadata={"validator_version": VERSION}
    )
    attempt = tracker.record_attempt.call_args.kwargs
    assert (attempt["status"], attempt["variant"]) == ("completed", "s")
    assert attempt["metadata"]["measure_bytes"] == 150


def test_tracked_under_one_run_whatever_the_version(env, runtime, storage, users_db):
    with patch.object(user_dataset_task, "TaskExecutionTracker") as cls:
        cls.return_value.try_acquire.return_value = True
        _call(runtime)
    assert cls.call_args.kwargs["task_name"] == "garage_validation"
    assert cls.call_args.kwargs["run_id"] == "garage_validation"


def test_a_report_from_this_version_is_not_made_again(
    env, runtime, tracker, storage, users_db
):
    users_db.recorded.return_value = {
        f"report_{VERSION}.json",
        f"report_{VERSION}.html",
        f"system_errors_{VERSION}.json",
    }
    result, runner, _ = _call(runtime)
    assert result["reason"] == "reports exist"
    runner.assert_not_called()
    tracker.mark_completed.assert_called_once_with(
        TASK, metadata={"validator_version": VERSION}
    )


def test_a_report_from_another_version_is_replaced(
    env, runtime, tracker, storage, users_db
):
    users_db.recorded.return_value = {"report_8.0.0.json", "system_errors_8.0.0.json"}
    result, runner, _ = _call(runtime)
    assert result["status"] == "success"
    runner.assert_called_once()


def test_a_refused_claim_is_skipped(env, runtime, tracker, storage, users_db):
    tracker.try_acquire.return_value = False
    tracker.get_entity.return_value = SimpleNamespace(status="failed")
    result, runner, _ = _call(runtime)
    assert (result["status"], result["reason"]) == ("skipped", "failed")
    runner.assert_not_called()


def test_a_deleted_task_fails_for_good_without_running(
    env, runtime, tracker, storage, users_db
):
    users_db.source.return_value = None
    result, runner, _ = _call(runtime)
    assert result["reason"] == "gone"
    runner.assert_not_called()
    assert tracker.mark_failed.call_args.kwargs["metadata"] == {"final": True}


def test_a_validator_error_publishes_only_the_system_errors_and_fails_for_good(
    env, runtime, tracker, storage, users_db
):
    def unreadable(**kwargs):
        out = kwargs["work_dir"] / "output"
        out.mkdir(parents=True, exist_ok=True)
        (out / "system_errors.json").write_text("{}")
        error = ValidatorFailed("Validator exited with 1")
        error.run_result = RunResult(
            version=VERSION,
            output_dir=out,
            files={"system_errors.json": out / "system_errors.json"},
        )
        raise error

    result, _, requeue = _call(runtime, unreadable)

    assert result["status"] == "error"
    assert storage.bucket.uploaded == [f"{PREFIX}system_errors_{VERSION}.json"]
    assert list(users_db.record.call_args.args[2]) == [f"system_errors_{VERSION}.json"]
    assert tracker.mark_failed.call_args.kwargs["metadata"] == {"final": True}
    requeue.assert_not_called()


def test_system_errors_of_a_deleted_dataset_are_removed(
    env, runtime, tracker, storage, users_db
):
    def unreadable(**kwargs):
        out = kwargs["work_dir"] / "output"
        out.mkdir(parents=True, exist_ok=True)
        (out / "system_errors.json").write_text("{}")
        error = ValidatorFailed("Validator exited with 1")
        error.run_result = RunResult(
            version=VERSION,
            output_dir=out,
            files={"system_errors.json": out / "system_errors.json"},
        )
        raise error

    users_db.record.side_effect = UserTaskGone("gone")

    result, _, _ = _call(runtime, unreadable)

    assert result["status"] == "error"
    storage.delete_files.assert_called_once_with(USER, TASK)


def test_a_new_round_escalates_from_its_own_attempts(
    env, runtime, tracker, storage, users_db
):
    started = "2026-12-22T10:00:00+00:00"
    tracker.get_entity.return_value = SimpleNamespace(
        status="in_progress", metadata_={"size": "s", "round_started_at": started}
    )

    def oom(**kwargs):
        raise MemoryError("JVM heap exhausted (exit 3)")

    _call(runtime, oom)

    assert tracker.attempts_since_success.call_args.kwargs["since"] == (
        datetime.fromisoformat(started)
    )
    assert tracker.mark_failed.call_args.kwargs["metadata"] == {
        "final": False,
        "size": "m",
        "round_started_at": started,
    }


def test_out_of_memory_requeues_one_size_up(env, runtime, tracker, storage, users_db):
    def oom(**kwargs):
        raise MemoryError("JVM heap exhausted (exit 3)")

    result, _, requeue = _call(runtime, oom)

    assert result["status"] == "error"
    assert tracker.mark_failed.call_args.kwargs["metadata"] == {
        "final": False,
        "size": "m",
    }
    requeue.assert_called_once_with(TASK, size=Size.M, variant_basis="auto")
    assert tracker.record_attempt.call_args.kwargs["escalated_to"] == "m"


def test_a_failed_requeue_makes_the_failure_final(
    env, runtime, tracker, storage, users_db
):
    def oom(**kwargs):
        raise MemoryError("JVM heap exhausted (exit 3)")

    with patch.object(
        user_dataset_task, "run_validator", side_effect=oom
    ), patch.object(
        user_dataset_task,
        "create_http_gtfs_validator_user_task",
        side_effect=RuntimeError("queue down"),
    ):
        validate_user_dataset(UserDatasetTask(TASK), runtime, MagicMock())

    finals = [c.kwargs["metadata"]["final"] for c in tracker.mark_failed.call_args_list]
    assert finals == [False, True]


def test_a_task_deleted_while_it_ran_has_its_output_removed(
    env, runtime, tracker, storage, users_db
):
    users_db.record.side_effect = UserTaskGone("gone")
    result, _, requeue = _call(runtime)
    assert result["status"] == "error"
    storage.delete_files.assert_called_once_with(USER, TASK)
    requeue.assert_not_called()
