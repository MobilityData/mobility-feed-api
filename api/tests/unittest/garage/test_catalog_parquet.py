"""DB-backed tests for the Parquet state of catalog GTFS datasets, read from the builder's tracking row."""

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from garage.impl.catalog_parquet import PARQUET_TASK_NAME
from shared.common.error_handling import gtfs_dataset_not_found, parquet_conversion_not_started
from shared.database.database import Database
from shared.database_gen.sqlacodegen_models import TaskExecutionLog
from tests.unittest.garage.test_garage_datasets import (  # noqa: F401 - fixtures
    _headers,
    client,
    db,
    garage_access,
    make_user,
)

# Loaded into the test database by conftest's `test_database`.
DATASET = "dataset-1"
BASE_URL = "https://storage.googleapis.com/datasets/feed/dataset-1/parquet"


@pytest.fixture(autouse=True)
def catalog(test_database):
    """The catalog test data, which holds DATASET."""


@pytest.fixture
def track(db):  # noqa: F811
    """Records the builder's tracking row for DATASET, and deletes it after the test."""

    def record(status, metadata=None, error_message=None, triggered_at=None, run_id="core-1"):
        with Database().start_db_session() as session:
            session.add(
                TaskExecutionLog(
                    task_name=PARQUET_TASK_NAME,
                    entity_id=DATASET,
                    run_id=run_id,
                    status=status,
                    metadata_=metadata,
                    error_message=error_message,
                    # The database's clock is UTC.
                    triggered_at=triggered_at or _utc_now(),
                )
            )

    yield record
    with Database().start_db_session() as session:
        session.query(TaskExecutionLog).filter(
            TaskExecutionLog.task_name == PARQUET_TASK_NAME, TaskExecutionLog.entity_id == DATASET
        ).delete(synchronize_session=False)


@pytest.fixture
def request_catalog_conversion():
    with patch("garage.impl.conversion_requests.request_catalog_conversion") as request:
        yield request


def _utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _path(dataset_id=DATASET):
    return f"/v1/garage/gtfs_datasets/{dataset_id}/parquet"


def _expiry(days):
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()


class TestGetParquet:
    def test_never_converted_is_absent(self, db, make_user, track):  # noqa: F811
        response = client.get(_path(), headers=_headers(make_user()))

        assert response.status_code == 200
        assert response.json()["status"] == "absent"
        assert response.json()["id"] == DATASET

    def test_converted_is_ready_with_its_base_url(self, db, make_user, track):  # noqa: F811
        track("completed", metadata={"base_url": BASE_URL, "expires_at": _expiry(10)})

        body = client.get(_path(), headers=_headers(make_user())).json()

        assert body["status"] == "ready"
        assert body["base_url"] == BASE_URL
        assert body["expires_at"] is not None

    def test_expired_is_absent(self, db, make_user, track):  # noqa: F811
        track("completed", metadata={"base_url": BASE_URL, "expires_at": _expiry(-1)})

        assert client.get(_path(), headers=_headers(make_user())).json()["status"] == "absent"

    def test_converting_reports_its_progress(self, db, make_user, track):  # noqa: F811
        track("in_progress", metadata={"phase": "convert", "done": 3, "total": 10, "detail": "stop_times"})

        body = client.get(_path(), headers=_headers(make_user())).json()

        assert body["status"] == "preparing"
        assert (body["phase"], body["done"], body["total"], body["detail"]) == ("convert", 3, 10, "stop_times")

    def test_stalled_is_absent(self, db, make_user, track):  # noqa: F811
        track("in_progress", triggered_at=_utc_now() - timedelta(hours=2))

        assert client.get(_path(), headers=_headers(make_user())).json()["status"] == "absent"

    def test_failed_reports_why(self, db, make_user, track):  # noqa: F811
        track("failed", error_message="Not a GTFS feed")

        body = client.get(_path(), headers=_headers(make_user())).json()

        assert body["status"] == "failed"
        assert body["message"] == "Not a GTFS feed"

    def test_a_failure_being_retried_is_preparing(self, db, make_user, track):  # noqa: F811
        """The builder re-queued it on a larger worker, so the conversion is still under way."""
        track("failed", metadata={"final": False}, error_message="Memory limit exceeded")

        assert client.get(_path(), headers=_headers(make_user())).json()["status"] == "preparing"

    def test_a_retry_that_was_lost_is_absent(self, db, make_user, track):  # noqa: F811
        track("failed", metadata={"final": False}, triggered_at=_utc_now() - timedelta(hours=2))

        assert client.get(_path(), headers=_headers(make_user())).json()["status"] == "absent"

    def test_a_final_failure_is_failed(self, db, make_user, track):  # noqa: F811
        track("failed", metadata={"final": True}, error_message="Not a GTFS feed")

        assert client.get(_path(), headers=_headers(make_user())).json()["status"] == "failed"

    def test_the_newest_row_wins(self, db, make_user, track):  # noqa: F811
        track("failed", error_message="old", run_id="core-1")
        track("completed", metadata={"base_url": BASE_URL}, run_id="core-2")

        assert client.get(_path(), headers=_headers(make_user())).json()["status"] == "ready"

    def test_unknown_dataset_is_404(self, db, make_user):  # noqa: F811
        response = client.get(_path("no-such-dataset"), headers=_headers(make_user()))

        assert response.status_code == 404
        assert response.json()["detail"] == gtfs_dataset_not_found


class TestConvertParquet:
    def test_absent_asks_for_the_conversion(self, db, make_user, track, request_catalog_conversion):  # noqa: F811
        response = client.post(_path(), headers=_headers(make_user()))

        assert response.status_code == 200
        assert response.json()["status"] == "preparing"
        request_catalog_conversion.assert_called_once_with(DATASET)

    def test_failed_asks_again(self, db, make_user, track, request_catalog_conversion):  # noqa: F811
        track("failed", error_message="boom")

        assert client.post(_path(), headers=_headers(make_user())).json()["status"] == "preparing"
        request_catalog_conversion.assert_called_once_with(DATASET)

    def test_a_failure_being_retried_does_not_ask(self, db, make_user, track, request_catalog_conversion):  # noqa: F811
        track("failed", metadata={"final": False})

        assert client.post(_path(), headers=_headers(make_user())).json()["status"] == "preparing"
        request_catalog_conversion.assert_not_called()

    def test_ready_does_not_ask(self, db, make_user, track, request_catalog_conversion):  # noqa: F811
        track("completed", metadata={"base_url": BASE_URL})

        assert client.post(_path(), headers=_headers(make_user())).json()["status"] == "ready"
        request_catalog_conversion.assert_not_called()

    def test_converting_does_not_ask(self, db, make_user, track, request_catalog_conversion):  # noqa: F811
        track("triggered", metadata={"phase": "start"})

        assert client.post(_path(), headers=_headers(make_user())).json()["status"] == "preparing"
        request_catalog_conversion.assert_not_called()

    def test_a_request_that_cannot_be_sent_is_503(self, db, make_user, track, request_catalog_conversion):  # noqa: F811
        request_catalog_conversion.side_effect = RuntimeError("topic unavailable")

        response = client.post(_path(), headers=_headers(make_user()))

        assert response.status_code == 503
        assert response.json()["detail"] == parquet_conversion_not_started

    def test_unknown_dataset_is_404(self, db, make_user, request_catalog_conversion):  # noqa: F811
        assert client.post(_path("no-such-dataset"), headers=_headers(make_user())).status_code == 404
        request_catalog_conversion.assert_not_called()
