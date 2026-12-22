"""DB-backed tests for the Garage dataset endpoints, against the real test databases.

The access check and the bucket are mocked; the queries run for real, so the user scoping, the
expiry filter and the task state read from the tracker are tested against Postgres.
"""

import os
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError, OperationalError

from garage.impl.garage_api_impl import TASK_KIND_GARAGE
from main import app
from shared.common import user_data_storage
from shared.common.error_handling import user_dataset_conversion_failed, user_dataset_too_large
from shared.common.user_data_paths import upload_object_name
from shared.database.database import Database
from shared.database.users_database import UsersDatabase
from shared.database_gen.sqlacodegen_models import TaskExecutionLog
from shared.users_database_gen.sqlacodegen_models import AppUser, UserDataset, UserTask, UserTaskFile

# Test databases, matching the Liquibase targets in the CI "Run tests" job.
USERS_TEST_DATABASE_URL = "postgresql://postgres:postgres@localhost:54320/MobilityDatabaseUsersTest"
FEEDS_TEST_DATABASE_URL = "postgresql://postgres:postgres@localhost:54320/MobilityDatabaseTest"
SIGNED_UPLOAD = user_data_storage.SignedUpload(
    url="https://storage.googleapis.com/signed-put",
    method="PUT",
    headers={"Content-Type": "application/zip", "x-goog-content-length-range": "1,100"},
    expires_at=datetime(2030, 1, 1, tzinfo=timezone.utc),
)


def _reset_singletons():
    for database in (UsersDatabase, Database):
        database.instance = None
        database.initialized = False


@pytest.fixture
def db(monkeypatch):
    """Point the API at the test databases, and reset the singletons around the test."""
    monkeypatch.setenv("USERS_DATABASE_URL", os.getenv("TEST_USERS_DATABASE_URL", USERS_TEST_DATABASE_URL))
    monkeypatch.setenv("FEEDS_DATABASE_URL", os.getenv("TEST_FEEDS_DATABASE_URL", FEEDS_TEST_DATABASE_URL))
    _reset_singletons()
    try:
        yield UsersDatabase()
    finally:
        _reset_singletons()


@pytest.fixture
def make_user(db):
    """Creates users on demand and deletes them, with their datasets and tasks, after the test."""
    user_ids = []

    def make():
        user_id = f"user-{uuid.uuid4().hex}"
        with db.start_db_session() as session:
            session.add(AppUser(id=user_id, email=f"{user_id}@example.com"))
        user_ids.append(user_id)
        return user_id

    yield make
    with db.start_db_session() as session:
        session.query(AppUser).filter(AppUser.id.in_(user_ids)).delete(synchronize_session=False)


@pytest.fixture
def track(db):
    """Records a task's state in the tracker, as the worker would, and deletes it after the test."""
    task_ids = []

    def record(task_id, status, metadata=None, run_id="1", triggered_at=None):
        with Database().start_db_session() as session:
            session.add(
                TaskExecutionLog(
                    task_name=TASK_KIND_GARAGE,
                    entity_id=task_id,
                    run_id=run_id,
                    status=status,
                    metadata_=metadata,
                    error_message="Traceback: internal detail",
                    triggered_at=triggered_at or datetime.now(),
                )
            )
        task_ids.append(task_id)

    yield record
    with Database().start_db_session() as session:
        session.query(TaskExecutionLog).filter(TaskExecutionLog.entity_id.in_(task_ids)).delete(
            synchronize_session=False
        )


@pytest.fixture(autouse=True)
def retention_30_days(monkeypatch):
    monkeypatch.setenv("USER_DATA_RETENTION_DAYS", "30")


@pytest.fixture(autouse=True)
def datasets_bucket_name(monkeypatch):
    monkeypatch.setenv("USER_DATASETS_BUCKET_NAME", "user-datasets")


@pytest.fixture(autouse=True)
def garage_access():
    """Grant every caller the Garage flag; access itself is tested separately."""
    with patch("garage.impl.garage_access.UsersDatabase") as users_database, patch(
        "garage.impl.garage_access.feature_flag_enabled", return_value=True
    ):
        users_database.return_value.start_db_session.return_value.__enter__.return_value = MagicMock()
        yield


def _headers(user_id):
    return {"x-goog-authenticated-user-id": f"accounts.google.com:{user_id}"}


def _add_dataset(db, user_id, filename="feed.zip", created_at=None):
    """Adds a dataset and its Garage task, as the upload does. Returns (dataset id, task id)."""
    created_at = created_at or datetime.now(timezone.utc)
    dataset = UserDataset(
        id=str(uuid.uuid4()),
        user_id=user_id,
        filename=filename,
        url="https://storage.googleapis.com/datasets/source.zip",
        size_bytes=1024,
        created_at=created_at,
    )
    task = UserTask(
        id=str(uuid.uuid4()), user_id=user_id, kind=TASK_KIND_GARAGE, created_at=created_at, datasets=[dataset]
    )
    dataset_id, task_id = dataset.id, task.id
    with db.start_db_session() as session:
        session.add(task)
    return dataset_id, task_id


def _add_task_files(db, task_id, files):
    """Records the task's output files as (filename, URL), as the worker does when the task completes."""
    with db.start_db_session() as session:
        session.add_all(
            UserTaskFile(task_id=task_id, filename=filename, url=url, size_bytes=1) for filename, url in files
        )


client = TestClient(app)


class TestUpload:
    def test_creates_dataset_and_garage_task_and_returns_signed_upload(self, db, make_user):
        user_id = make_user()
        with patch.object(user_data_storage, "sign_upload", return_value=SIGNED_UPLOAD) as sign_upload:
            response = client.post(
                "/v1/garage/datasets:upload",
                json={"filename": "my-feed.zip", "size_bytes": 2048},
                headers=_headers(user_id),
            )

        assert response.status_code == 201
        body = response.json()
        assert body["dataset"]["filename"] == "my-feed.zip"
        assert body["dataset"]["size_bytes"] == 2048
        assert body["dataset"]["status"] == "pending_upload"
        assert body["upload"]["signed_url"] == SIGNED_UPLOAD.url
        assert body["upload"]["method"] == "PUT"
        assert body["upload"]["headers"] == SIGNED_UPLOAD.headers
        sign_upload.assert_called_once_with(user_id, body["dataset"]["id"], 2048)
        with db.start_db_session() as session:
            dataset = session.get(UserDataset, body["dataset"]["id"])
            assert dataset.user_id == user_id
            assert (
                dataset.url == f"https://storage.googleapis.com/user-datasets/{upload_object_name(user_id, dataset.id)}"
            )
            assert [(task.kind, task.user_id) for task in dataset.tasks] == [(TASK_KIND_GARAGE, user_id)]

    def test_signing_failure_creates_nothing(self, db, make_user):
        user_id = make_user()
        failing_client = TestClient(app, raise_server_exceptions=False)
        with patch.object(user_data_storage, "sign_upload", side_effect=RuntimeError("IAM unavailable")):
            response = failing_client.post(
                "/v1/garage/datasets:upload",
                json={"filename": "my-feed.zip", "size_bytes": 2048},
                headers=_headers(user_id),
            )

        assert response.status_code == 500
        with db.start_db_session() as session:
            assert session.query(UserDataset).filter(UserDataset.user_id == user_id).count() == 0
            assert session.query(UserTask).filter(UserTask.user_id == user_id).count() == 0

    def test_size_not_allowed_is_413_and_creates_nothing(self, db, make_user):
        user_id = make_user()
        with patch.object(user_data_storage, "is_upload_size_allowed", return_value=False) as allowed, patch.object(
            user_data_storage, "sign_upload"
        ) as sign_upload:
            response = client.post(
                "/v1/garage/datasets:upload",
                json={"filename": "my-feed.zip", "size_bytes": 2048},
                headers=_headers(user_id),
            )

        assert response.status_code == 413
        assert response.json() == {"detail": user_dataset_too_large}
        allowed.assert_called_once_with(user_id, 2048)
        sign_upload.assert_not_called()
        with db.start_db_session() as session:
            assert session.query(UserDataset).filter(UserDataset.user_id == user_id).count() == 0


class TestList:
    def test_returns_own_live_datasets_newest_first(self, db, make_user):
        user_id, other_user_id = make_user(), make_user()
        now = datetime.now(timezone.utc)
        older, _ = _add_dataset(db, user_id, "older", created_at=now - timedelta(days=2))
        newer, _ = _add_dataset(db, user_id, "newer", created_at=now - timedelta(days=1))
        _add_dataset(db, user_id, "expired", created_at=now - timedelta(days=31))
        _add_dataset(db, other_user_id, "not mine")

        response = client.get("/v1/garage/datasets", headers=_headers(user_id))

        assert response.status_code == 200
        assert [dataset["id"] for dataset in response.json()] == [newer, older]
        assert all(dataset["files"] is None for dataset in response.json())

    def test_status_comes_from_the_tracker(self, db, make_user, track):
        user_id = make_user()
        now = datetime.now(timezone.utc)
        pending, _ = _add_dataset(db, user_id, created_at=now - timedelta(minutes=4))
        triggered, triggered_task = _add_dataset(db, user_id, created_at=now - timedelta(minutes=3))
        running, running_task = _add_dataset(db, user_id, created_at=now - timedelta(minutes=2))
        ready, ready_task = _add_dataset(db, user_id, created_at=now - timedelta(minutes=1))
        failed, failed_task = _add_dataset(db, user_id, created_at=now)
        retrying, retrying_task = _add_dataset(db, user_id, created_at=now - timedelta(minutes=5))
        track(triggered_task, "triggered")
        track(running_task, "in_progress", metadata={"phase": "convert", "done": 2, "total": 5, "detail": "stops"})
        # A finished task keeps its last heartbeat; the API must not show it.
        track(ready_task, "completed", metadata={"phase": "convert", "done": 5, "total": 5, "detail": "trips"})
        track(failed_task, "failed", metadata={"phase": "convert", "detail": "stops", "final": True})
        track(retrying_task, "failed", metadata={"phase": "convert", "done": 1, "total": 5, "detail": "stops"})

        response = client.get("/v1/garage/datasets", headers=_headers(user_id))

        by_id = {dataset["id"]: dataset for dataset in response.json()}
        assert by_id[pending]["status"] == "pending_upload"
        assert by_id[triggered]["status"] == "running"
        assert by_id[triggered]["phase"] is None and by_id[triggered]["progress"] is None
        assert by_id[running]["status"] == "running"
        assert by_id[running]["phase"] == "convert" and by_id[running]["progress"] == 40
        assert (by_id[running]["done"], by_id[running]["total"], by_id[running]["detail"]) == (2, 5, "stops")
        assert by_id[ready]["status"] == "ready"
        assert by_id[ready]["phase"] is None and by_id[ready]["progress"] is None
        assert by_id[ready]["done"] is None and by_id[ready]["total"] is None and by_id[ready]["detail"] is None
        assert by_id[failed]["status"] == "failed"
        assert by_id[failed]["error"] == user_dataset_conversion_failed
        assert by_id[failed]["phase"] is None
        # Not final: waiting for a retry, and its last phase is stale.
        assert by_id[retrying]["status"] == "running" and by_id[retrying]["error"] is None
        assert by_id[retrying]["phase"] is None and by_id[retrying]["progress"] is None
        assert by_id[retrying]["done"] is None and by_id[retrying]["total"] is None
        assert by_id[retrying]["detail"] is None

    def test_unreadable_progress_is_left_out(self, db, make_user, track):
        user_id = make_user()
        dataset_id, task_id = _add_dataset(db, user_id)
        track(task_id, "in_progress", metadata={"phase": "convert", "done": "2", "total": -1, "detail": 3})

        dataset = client.get(f"/v1/garage/datasets/{dataset_id}", headers=_headers(user_id)).json()

        assert dataset["phase"] == "convert"
        assert dataset["done"] is None and dataset["total"] is None and dataset["detail"] is None
        assert dataset["progress"] is None

    def test_unknown_tracker_status_reads_as_running(self, db, make_user, track):
        user_id = make_user()
        _, task_id = _add_dataset(db, user_id)
        track(task_id, "some_future_status")

        response = client.get("/v1/garage/datasets", headers=_headers(user_id))

        assert response.status_code == 200
        assert response.json()[0]["status"] == "running"

    def test_latest_tracker_run_wins(self, db, make_user, track):
        user_id = make_user()
        _, task_id = _add_dataset(db, user_id)
        # The older run still heartbeats, which makes its triggered_at the newest: the newer run still wins.
        track(task_id, "in_progress", run_id="1", triggered_at=datetime.now() + timedelta(hours=1))
        track(task_id, "completed", run_id="2")

        response = client.get("/v1/garage/datasets", headers=_headers(user_id))

        assert response.json()[0]["status"] == "ready"

    def test_limit_and_offset(self, db, make_user):
        user_id = make_user()
        now = datetime.now(timezone.utc)
        ids = [_add_dataset(db, user_id, f"feed {i}", created_at=now - timedelta(minutes=i))[0] for i in range(3)]

        response = client.get("/v1/garage/datasets?limit=1&offset=1", headers=_headers(user_id))

        assert [dataset["id"] for dataset in response.json()] == [ids[1]]


class TestSchema:
    def test_a_dataset_used_by_a_task_cannot_be_deleted(self, db, make_user):
        dataset_id, _ = _add_dataset(db, make_user())
        with pytest.raises(IntegrityError):
            with db.start_db_session() as session:
                session.query(UserDataset).filter(UserDataset.id == dataset_id).delete()

    def test_deleting_a_user_deletes_their_datasets_and_tasks(self, db, make_user):
        user_id = make_user()
        dataset_id, task_id = _add_dataset(db, user_id)
        with db.start_db_session() as session:
            session.query(AppUser).filter(AppUser.id == user_id).delete()
        with db.start_db_session() as session:
            assert session.get(UserDataset, dataset_id) is None
            assert session.get(UserTask, task_id) is None


@pytest.fixture
def request_conversion():
    with patch("garage.impl.garage_api_impl.conversion_requests.request_conversion") as request:
        yield request


class TestGetRequestsConversion:
    def test_a_dataset_waiting_for_its_upload_asks_for_its_conversion(self, db, make_user, request_conversion):
        user_id = make_user()
        dataset_id, _ = _add_dataset(db, user_id)

        client.get(f"/v1/garage/datasets/{dataset_id}", headers=_headers(user_id))

        request_conversion.assert_called_once_with(user_id, dataset_id)

    def test_a_stalled_dataset_asks_again(self, db, make_user, track, request_conversion):
        user_id = make_user()
        dataset_id, task_id = _add_dataset(db, user_id)
        track(task_id, "in_progress", triggered_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=1))

        response = client.get(f"/v1/garage/datasets/{dataset_id}", headers=_headers(user_id))

        assert response.json()["status"] == "running"
        request_conversion.assert_called_once_with(user_id, dataset_id)

    def test_a_final_failure_does_not_ask_again(self, db, make_user, track, request_conversion):
        user_id = make_user()
        dataset_id, task_id = _add_dataset(db, user_id)
        track(
            task_id,
            "failed",
            metadata={"final": True},
            triggered_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=1),
        )

        client.get(f"/v1/garage/datasets/{dataset_id}", headers=_headers(user_id))

        request_conversion.assert_not_called()

    def test_a_started_dataset_does_not(self, db, make_user, track, request_conversion):
        user_id = make_user()
        dataset_id, task_id = _add_dataset(db, user_id)
        # The database's clock is UTC.
        track(task_id, "triggered", triggered_at=datetime.now(timezone.utc).replace(tzinfo=None))

        client.get(f"/v1/garage/datasets/{dataset_id}", headers=_headers(user_id))

        request_conversion.assert_not_called()


class TestGet:
    def test_returns_own_dataset_without_files_until_ready(self, db, make_user):
        user_id = make_user()
        dataset_id, _ = _add_dataset(db, user_id, "mine.zip")
        response = client.get(f"/v1/garage/datasets/{dataset_id}", headers=_headers(user_id))

        assert response.status_code == 200
        assert response.json()["filename"] == "mine.zip"
        assert response.json()["status"] == "pending_upload"
        created_at = datetime.fromisoformat(response.json()["created_at"])
        assert datetime.fromisoformat(response.json()["expires_at"]) == created_at + timedelta(days=30)
        assert response.json()["files"] is None

    def test_ready_dataset_returns_its_manifest_and_parquet_urls(self, db, make_user, track):
        user_id = make_user()
        dataset_id, task_id = _add_dataset(db, user_id)
        track(task_id, "completed")
        _add_task_files(
            db,
            task_id,
            [
                ("stops.parquet", "https://storage.googleapis.com/stops"),
                ("manifest.json", "https://storage.googleapis.com/manifest"),
                ("notes.txt", "https://storage.googleapis.com/notes"),
                ("agency.parquet", "https://storage.googleapis.com/agency"),
            ],
        )
        response = client.get(f"/v1/garage/datasets/{dataset_id}", headers=_headers(user_id))

        assert response.status_code == 200
        assert response.json()["status"] == "ready"
        assert response.json()["files"] == {
            "manifest_url": "https://storage.googleapis.com/manifest",
            "files": [
                {"filename": "agency.parquet", "url": "https://storage.googleapis.com/agency"},
                {"filename": "stops.parquet", "url": "https://storage.googleapis.com/stops"},
            ],
            "pmtiles": None,
        }

    def test_ready_dataset_returns_its_map_tile_urls(self, db, make_user, track):
        user_id = make_user()
        dataset_id, task_id = _add_dataset(db, user_id)
        track(task_id, "completed")
        _add_task_files(
            db,
            task_id,
            [
                ("manifest.json", "https://storage.googleapis.com/manifest"),
                ("stops.parquet", "https://storage.googleapis.com/stops"),
                ("pmtiles/routes.json", "https://storage.googleapis.com/routes-json"),
                ("pmtiles/routes.pmtiles", "https://storage.googleapis.com/routes-tiles"),
                ("pmtiles/stops.pmtiles", "https://storage.googleapis.com/stops-tiles"),
            ],
        )
        response = client.get(f"/v1/garage/datasets/{dataset_id}", headers=_headers(user_id))

        files = response.json()["files"]
        assert files["pmtiles"] == {
            "routes_url": "https://storage.googleapis.com/routes-tiles",
            "stops_url": "https://storage.googleapis.com/stops-tiles",
        }
        assert [f["filename"] for f in files["files"]] == ["stops.parquet"]

    def test_a_feed_without_route_lines_has_stop_tiles_only(self, db, make_user, track):
        user_id = make_user()
        dataset_id, task_id = _add_dataset(db, user_id)
        track(task_id, "completed")
        _add_task_files(
            db,
            task_id,
            [
                ("manifest.json", "https://storage.googleapis.com/manifest"),
                ("pmtiles/stops.pmtiles", "https://storage.googleapis.com/stops-tiles"),
            ],
        )
        response = client.get(f"/v1/garage/datasets/{dataset_id}", headers=_headers(user_id))

        assert response.json()["files"]["pmtiles"] == {
            "routes_url": None,
            "stops_url": "https://storage.googleapis.com/stops-tiles",
        }

    def test_ready_dataset_without_manifest_has_no_files(self, db, make_user, track):
        user_id = make_user()
        dataset_id, task_id = _add_dataset(db, user_id)
        track(task_id, "completed")
        _add_task_files(db, task_id, [("stops.parquet", "https://storage.googleapis.com/stops")])
        response = client.get(f"/v1/garage/datasets/{dataset_id}", headers=_headers(user_id))

        assert response.status_code == 200
        assert response.json()["files"] is None

    def test_another_users_dataset_is_404(self, db, make_user):
        user_id, other_user_id = make_user(), make_user()
        dataset_id, _ = _add_dataset(db, other_user_id)

        response = client.get(f"/v1/garage/datasets/{dataset_id}", headers=_headers(user_id))

        assert response.status_code == 404

    def test_expired_dataset_is_404(self, db, make_user):
        user_id = make_user()
        dataset_id, _ = _add_dataset(db, user_id, created_at=datetime.now(timezone.utc) - timedelta(days=31))

        response = client.get(f"/v1/garage/datasets/{dataset_id}", headers=_headers(user_id))

        assert response.status_code == 404

    def test_unknown_dataset_is_404(self, db, make_user):
        response = client.get(f"/v1/garage/datasets/{uuid.uuid4()}", headers=_headers(make_user()))
        assert response.status_code == 404


@pytest.fixture
def storage():
    """The bucket deletions, mocked; each returns how many objects it deleted."""
    with patch.object(user_data_storage, "delete_task_files", return_value=1) as delete_task_files, patch.object(
        user_data_storage, "delete_dataset_upload", return_value=1
    ) as delete_dataset_upload:
        yield delete_task_files, delete_dataset_upload


class TestDelete:
    def test_deletes_the_dataset_its_tasks_and_their_files(self, db, make_user, storage):
        delete_task_files, delete_dataset_upload = storage
        user_id = make_user()
        dataset_id, task_id = _add_dataset(db, user_id)
        kept_dataset_id, kept_task_id = _add_dataset(db, user_id)
        _add_task_files(db, task_id, [("stops.parquet", "https://storage.googleapis.com/stops")])

        response = client.delete(f"/v1/garage/datasets/{dataset_id}", headers=_headers(user_id))

        assert response.status_code == 204
        delete_task_files.assert_called_once_with(user_id, task_id)
        delete_dataset_upload.assert_called_once_with(user_id, dataset_id)
        with db.start_db_session() as session:
            assert session.get(UserDataset, dataset_id) is None
            assert session.get(UserTask, task_id) is None
            assert session.query(UserTaskFile).filter(UserTaskFile.task_id == task_id).count() == 0
            assert session.get(UserDataset, kept_dataset_id) is not None
            assert session.get(UserTask, kept_task_id) is not None
        assert client.get(f"/v1/garage/datasets/{dataset_id}", headers=_headers(user_id)).status_code == 404

    def test_the_tasks_are_locked_while_their_files_are_deleted(self, db, make_user, storage):
        """A worker locks its task before recording its files, so it cannot record any mid-delete."""
        delete_task_files, _ = storage
        user_id = make_user()
        dataset_id, task_id = _add_dataset(db, user_id)
        locked = []

        def try_lock(*_):
            with db.start_db_session() as other:
                try:
                    other.query(UserTask.id).filter(UserTask.id == task_id).with_for_update(nowait=True).one()
                    locked.append(False)
                except OperationalError:
                    locked.append(True)
            return 1

        delete_task_files.side_effect = try_lock

        response = client.delete(f"/v1/garage/datasets/{dataset_id}", headers=_headers(user_id))

        assert response.status_code == 204
        assert locked == [True]

    def test_storage_failure_keeps_the_rows_so_the_delete_can_be_retried(self, db, make_user, storage):
        delete_task_files, _ = storage
        delete_task_files.side_effect = RuntimeError("GCS unavailable")
        user_id = make_user()
        dataset_id, task_id = _add_dataset(db, user_id)
        failing_client = TestClient(app, raise_server_exceptions=False)

        response = failing_client.delete(f"/v1/garage/datasets/{dataset_id}", headers=_headers(user_id))

        assert response.status_code == 500
        with db.start_db_session() as session:
            assert session.get(UserDataset, dataset_id) is not None
            assert session.get(UserTask, task_id) is not None

    @pytest.mark.parametrize("owner", ["other user", "expired", "unknown"])
    def test_a_dataset_the_user_cannot_see_is_404_and_untouched(self, db, make_user, storage, owner):
        delete_task_files, delete_dataset_upload = storage
        user_id = make_user()
        if owner == "other user":
            dataset_id, _ = _add_dataset(db, make_user())
        elif owner == "expired":
            dataset_id, _ = _add_dataset(db, user_id, created_at=datetime.now(timezone.utc) - timedelta(days=31))
        else:
            dataset_id = str(uuid.uuid4())

        response = client.delete(f"/v1/garage/datasets/{dataset_id}", headers=_headers(user_id))

        assert response.status_code == 404
        delete_task_files.assert_not_called()
        delete_dataset_upload.assert_not_called()
        if owner != "unknown":
            with db.start_db_session() as session:
                assert session.get(UserDataset, dataset_id) is not None
