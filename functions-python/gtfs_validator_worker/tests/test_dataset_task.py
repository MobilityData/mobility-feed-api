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
"""The dataset adapter, with storage, the database and the CLI faked."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

import dataset_task
from dataset_task import DatasetTask, ValidatorRuntime, report_names, validate_dataset
from runtime.budget import HeapBudget
from runtime.cli_runner import RunResult
from shared.helpers.sizing import Override, Size

FEED = "mdb-1"
DATASET = "mdb-1-202601010000"
VERSION = "9.0.1"


class FakeBucket:
    def __init__(self, existing=()):
        self.existing = set(existing)
        self.uploaded = {}

    def blob(self, name):
        bucket = self
        blob = MagicMock()
        blob.name = name
        blob.exists.side_effect = lambda: name in bucket.existing

        def upload(path, predefined_acl=None):
            bucket.uploaded[name] = predefined_acl

        def download(path):
            Path(path).write_bytes(b"zip")

        blob.upload_from_filename.side_effect = upload
        blob.download_to_filename.side_effect = download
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
    monkeypatch.setenv("DATASETS_BUCKET_NAME", "datasets")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("K_SERVICE", "gtfs-validator-s-dev")
    monkeypatch.setenv("WORKDIR_ROOT", str(tmp_path))


@pytest.fixture
def tracker():
    with patch.object(dataset_task, "TaskExecutionTracker") as cls:
        instance = cls.return_value
        instance.try_acquire.return_value = True
        instance.attempts_since_success.return_value = 0
        yield instance


def _successful_run(**kwargs):
    out = kwargs["work_dir"] / "output"
    out.mkdir(parents=True, exist_ok=True)
    files = {}
    for name in ("report.json", "report.html", "system_errors.json"):
        (out / name).write_text("{}")
        files[name] = out / name
    return RunResult(version=VERSION, output_dir=out, files=files, peak_rss_bytes=10)


def _patches(bucket, run=_successful_run):
    return (
        patch.object(dataset_task.storage, "Client"),
        patch.object(dataset_task, "run_validator", side_effect=run),
        patch.object(dataset_task, "create_http_process_validation_report_task"),
        patch.object(dataset_task, "create_http_gtfs_validator_task"),
        patch.object(dataset_task, "_dataset_row", return_value=None),
    )


def _call(bucket, runtime, payload, run=_successful_run):
    client, runner, report_task, validator_task, _ = _patches(bucket, run)
    with client as client_cls, runner, report_task as report, validator_task as requeue:
        client_cls.return_value.get_bucket.return_value = bucket
        with patch.object(dataset_task, "_dataset_row", return_value=None):
            result = validate_dataset(payload, runtime, MagicMock())
    return result, report, requeue


def test_report_names_match_the_workflow():
    assert report_names("9.0.1") == {
        "report.json": "report_9.0.1.json",
        "report.html": "report_9.0.1.html",
        "system_errors.json": "system_errors_9.0.1.json",
    }


def test_publishes_reports_and_hands_off(env, runtime, tracker):
    bucket = FakeBucket()
    result, report, _ = _call(bucket, runtime, DatasetTask(FEED, DATASET))

    assert result["status"] == "success"
    assert bucket.uploaded == {
        f"{FEED}/{DATASET}/report_{VERSION}.json": "publicRead",
        f"{FEED}/{DATASET}/report_{VERSION}.html": "publicRead",
        f"{FEED}/{DATASET}/system_errors_{VERSION}.json": "publicRead",
    }
    assert list(bucket.uploaded)[-1].endswith(f"report_{VERSION}.json")
    report.assert_called_once_with(FEED, DATASET, VERSION)
    # process-validation-report marks the dataset completed, not the worker.
    tracker.mark_completed.assert_not_called()
    assert tracker.record_attempt.call_args.kwargs["variant"] == "s"


def test_a_stale_completed_row_is_released_before_claiming(env, runtime, tracker):
    _call(FakeBucket(), runtime, DatasetTask(FEED, DATASET))
    tracker.release_for_retry.assert_called_once_with(DATASET)


def test_a_failed_hand_off_does_not_mark_the_run_failed(env, runtime, tracker):
    client, runner, report_task, validator_task, _ = _patches(FakeBucket())
    with client as client_cls, runner, report_task as report, validator_task:
        client_cls.return_value.get_bucket.return_value = FakeBucket()
        report.side_effect = RuntimeError("queue down")
        with patch.object(dataset_task, "_dataset_row", return_value=None):
            result = validate_dataset(DatasetTask(FEED, DATASET), runtime, MagicMock())

    assert result["status"] == "error"
    tracker.mark_failed.assert_not_called()
    statuses = [c.kwargs["status"] for c in tracker.record_attempt.call_args_list]
    assert statuses == ["completed"]


def test_bypass_db_update_completes_without_hand_off(env, runtime, tracker):
    result, report, _ = _call(
        FakeBucket(), runtime, DatasetTask(FEED, DATASET, bypass_db_update=True)
    )
    assert result["status"] == "success"
    report.assert_not_called()
    tracker.mark_completed.assert_called_once_with(DATASET)


def test_existing_reports_skip_validation(env, runtime, tracker):
    existing = [f"{FEED}/{DATASET}/{name}" for name in report_names(VERSION).values()]
    result, report, _ = _call(FakeBucket(existing), runtime, DatasetTask(FEED, DATASET))
    assert result["status"] == "skipped"
    report.assert_called_once_with(FEED, DATASET, VERSION)
    tracker.try_acquire.assert_not_called()


def test_refused_claim_is_skipped(env, runtime, tracker):
    tracker.try_acquire.return_value = False
    result, report, _ = _call(FakeBucket(), runtime, DatasetTask(FEED, DATASET))
    assert result["status"] == "skipped"
    report.assert_not_called()


def test_out_of_memory_escalates(env, runtime, tracker):
    feed = SimpleNamespace(id="f", stable_id=FEED)
    dataset = SimpleNamespace(feed=feed, stable_id=DATASET)

    def oom(**kwargs):
        raise MemoryError("JVM heap exhausted (exit 3)")

    client, runner, report_task, validator_task, _ = _patches(FakeBucket(), oom)
    with client as client_cls, runner, report_task as report, validator_task as requeue:
        client_cls.return_value.get_bucket.return_value = FakeBucket()
        with patch.object(
            dataset_task, "_dataset_row", return_value=dataset
        ), patch.object(
            dataset_task, "measure_dataset", return_value=(1, "")
        ), patch.object(
            dataset_task, "size_override", return_value=Override()
        ), patch.object(
            dataset_task, "record_size_override"
        ):
            result = validate_dataset(DatasetTask(FEED, DATASET), runtime, MagicMock())

    assert result["status"] == "error"
    report.assert_not_called()
    tracker.mark_failed.assert_called_once()
    assert requeue.call_args.kwargs["size"] is Size.M
    attempt = tracker.record_attempt.call_args.kwargs
    assert attempt["status"] == "failed"
    assert attempt["escalated_to"] == "m"
    assert attempt["failure_kind"] == "resource_memory"


def test_other_failure_does_not_escalate(env, runtime, tracker):
    def crash(**kwargs):
        raise RuntimeError("bad zip")

    result, report, requeue = _call(
        FakeBucket(), runtime, DatasetTask(FEED, DATASET), run=crash
    )
    assert result["status"] == "error"
    requeue.assert_not_called()
    assert tracker.record_attempt.call_args.kwargs["failure_kind"] == "other"


def _oom_run(runtime, record_override, session):
    feed = SimpleNamespace(id="f", stable_id=FEED)
    dataset = SimpleNamespace(feed=feed, stable_id=DATASET)

    def oom(**kwargs):
        raise MemoryError("JVM heap exhausted (exit 3)")

    client, runner, report_task, validator_task, _ = _patches(FakeBucket(), oom)
    with client as client_cls, runner, report_task, validator_task as requeue:
        client_cls.return_value.get_bucket.return_value = FakeBucket()
        with patch.object(
            dataset_task, "_dataset_row", return_value=dataset
        ), patch.object(
            dataset_task, "measure_dataset", return_value=(1, "")
        ), patch.object(
            dataset_task, "size_override", return_value=Override()
        ), patch.object(
            dataset_task, "record_size_override", side_effect=record_override
        ):
            result = validate_dataset(DatasetTask(FEED, DATASET), runtime, session)
    return result, requeue


def test_failure_is_committed_before_the_bigger_worker_is_queued(env, runtime, tracker):
    calls = []
    session = MagicMock()
    session.commit.side_effect = lambda: calls.append("commit")
    tracker.mark_failed.side_effect = lambda *a, **k: calls.append("mark_failed")

    def record(*args, **kwargs):
        calls.append("override")

    _, requeue = _oom_run(runtime, record, session)

    requeue.assert_called_once()
    failed = calls.index("mark_failed")
    assert calls[failed + 1] == "commit"
    assert calls.index("override") > failed + 1


def test_a_failed_escalation_still_records_the_failure(env, runtime, tracker):
    session = MagicMock()

    def record(*args, **kwargs):
        raise RuntimeError("config_key missing")

    result, requeue = _oom_run(runtime, record, session)

    assert result["status"] == "error"
    requeue.assert_not_called()
    tracker.mark_failed.assert_called_once()
    attempt = tracker.record_attempt.call_args.kwargs
    assert attempt["status"] == "failed"
    assert attempt["escalated_to"] is None
    assert attempt["failure_kind"] == "resource_memory"
    session.rollback.assert_called()
    assert session.method_calls[-1] == ("commit", (), {})


def _unreadable(**kwargs):
    from runtime.cli_runner import ValidatorFailed

    out = kwargs["work_dir"] / "output"
    out.mkdir(parents=True, exist_ok=True)
    files = {}
    for name in ("report.json", "report.html", "system_errors.json"):
        (out / name).write_text("{}")
        files[name] = out / name
    error = ValidatorFailed("Validator exited with 255: not a ZIP archive")
    error.run_result = RunResult(version=VERSION, output_dir=out, files=files)
    raise error


def test_a_failed_run_publishes_only_its_system_errors(env, runtime, tracker):
    bucket = FakeBucket()
    result, report, requeue = _call(
        bucket, runtime, DatasetTask(FEED, DATASET), run=_unreadable
    )
    assert result["status"] == "error"
    assert list(bucket.uploaded) == [f"{FEED}/{DATASET}/system_errors_{VERSION}.json"]
    report.assert_not_called()
    requeue.assert_not_called()
    assert tracker.record_attempt.call_args.kwargs["status"] == "failed"
