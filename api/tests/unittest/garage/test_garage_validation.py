"""DB-backed tests for the Garage preferences and the validation of users' datasets."""

import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from garage.impl.validation import TASK_KIND_VALIDATION
from shared.common import user_data_storage
from shared.common.error_handling import (
    preference_not_permitted,
    preference_wrong_type,
    user_dataset_validation_failed,
    validation_not_permitted,
    validation_not_started,
)
from shared.common.user_task_state import TaskState
from shared.database.database import Database
from shared.database_gen.sqlacodegen_models import TaskExecutionLog
from shared.users_database_gen.sqlacodegen_models import (
    FeatureFlag,
    UserDataset,
    UserFeatureFlag,
    UserPreference,
    UserTask,
)
from tests.unittest.garage.test_garage_datasets import (  # noqa: F401 - fixtures
    SIGNED_UPLOAD,
    _add_dataset,
    _add_task_files,
    _headers,
    client,
    datasets_bucket_name,
    db,
    garage_access,
    make_user,
    retention_30_days,
)

FLAG = "garage_auto_validate"
JSON_URL = "https://storage.googleapis.com/outputs/k/tasks/t/report_9.0.1.json"
HTML_URL = "https://storage.googleapis.com/outputs/k/tasks/t/report_9.0.1.html"


@pytest.fixture
def flag(db):  # noqa: F811
    """Turns the validation flag on for the users given, and deletes it after the test."""

    def grant(*user_ids, value=True):
        with db.start_db_session() as session:
            if session.get(FeatureFlag, FLAG) is None:
                session.add(FeatureFlag(id=FLAG, value_type="boolean", default_value=False))
                session.flush()
            session.add_all(UserFeatureFlag(user_id=u, feature_flag_id=FLAG, value=value) for u in user_ids)

    yield grant
    with db.start_db_session() as session:
        session.query(FeatureFlag).filter(FeatureFlag.id == FLAG).delete(synchronize_session=False)


@pytest.fixture
def track_validation(db):  # noqa: F811
    task_ids = []

    def record(task_id, status, metadata=None, triggered_at=None):
        with Database().start_db_session() as session:
            session.add(
                TaskExecutionLog(
                    task_name=TASK_KIND_VALIDATION,
                    entity_id=task_id,
                    run_id="garage_validation",
                    status=status,
                    metadata_=metadata,
                    error_message="Traceback: internal detail",
                    triggered_at=triggered_at or datetime.now(timezone.utc).replace(tzinfo=None),
                )
            )
        task_ids.append(task_id)

    yield record
    with Database().start_db_session() as session:
        session.query(TaskExecutionLog).filter(TaskExecutionLog.entity_id.in_(task_ids)).delete(
            synchronize_session=False
        )


@pytest.fixture
def requests():
    with patch("garage.impl.garage_api_impl.conversion_requests.request_conversion") as conversion, patch(
        "garage.impl.garage_api_impl.conversion_requests.request_validation"
    ) as validation:
        yield conversion, validation


def _add_validation_task(db, dataset_id, user_id):  # noqa: F811
    with db.start_db_session() as session:
        dataset = session.get(UserDataset, dataset_id)
        task = UserTask(id=str(uuid.uuid4()), user_id=user_id, kind=TASK_KIND_VALIDATION, datasets=[dataset])
        session.add(task)
        task_id = task.id
    return task_id


def _upload(user_id, **body):
    with patch.object(user_data_storage, "sign_upload", return_value=SIGNED_UPLOAD):
        return client.post(
            "/v1/garage/datasets:upload",
            json={"filename": "feed.zip", "size_bytes": 2048, **body},
            headers=_headers(user_id),
        )


def _task_kinds(db, dataset_id):  # noqa: F811
    with db.start_db_session() as session:
        return sorted(task.kind for task in session.get(UserDataset, dataset_id).tasks)


class TestPreferences:
    def test_left_out_when_the_flag_is_off(self, db, make_user):  # noqa: F811
        user_id = make_user()
        response = client.get("/v1/garage/preferences", headers=_headers(user_id))
        assert response.status_code == 200
        assert response.json() == {}

    def test_the_default_when_the_flag_is_on(self, db, make_user, flag):  # noqa: F811
        user_id = make_user()
        flag(user_id)
        assert client.get("/v1/garage/preferences", headers=_headers(user_id)).json() == {"auto_validate": False}

    def test_patch_sets_and_returns_the_preferences(self, db, make_user, flag):  # noqa: F811
        user_id = make_user()
        flag(user_id)
        response = client.patch("/v1/garage/preferences", json={"auto_validate": True}, headers=_headers(user_id))
        assert response.status_code == 200
        assert response.json() == {"auto_validate": True}
        assert client.get("/v1/garage/preferences", headers=_headers(user_id)).json() == {"auto_validate": True}

    def test_an_empty_patch_changes_nothing(self, db, make_user, flag):  # noqa: F811
        user_id = make_user()
        flag(user_id)
        response = client.patch("/v1/garage/preferences", json={}, headers=_headers(user_id))
        assert response.json() == {"auto_validate": False}

    def test_patch_without_the_flag_is_403(self, db, make_user):  # noqa: F811
        user_id = make_user()
        response = client.patch("/v1/garage/preferences", json={"auto_validate": True}, headers=_headers(user_id))
        assert response.status_code == 403
        assert response.json() == {"detail": preference_not_permitted.format("auto_validate")}
        with db.start_db_session() as session:
            assert session.query(UserPreference).filter(UserPreference.user_id == user_id).count() == 0

    def test_null_is_400(self, db, make_user, flag):  # noqa: F811
        user_id = make_user()
        flag(user_id)
        response = client.patch("/v1/garage/preferences", json={"auto_validate": None}, headers=_headers(user_id))
        assert response.status_code == 400
        assert response.json() == {"detail": preference_wrong_type.format("auto_validate", "boolean")}

    def test_a_value_that_does_not_match_the_schema_is_422(self, db, make_user, flag):  # noqa: F811
        user_id = make_user()
        flag(user_id)
        response = client.patch("/v1/garage/preferences", json={"auto_validate": "yes"}, headers=_headers(user_id))
        assert response.status_code == 422


class TestUpload:
    def test_no_validation_by_default(self, db, make_user):  # noqa: F811
        response = _upload(make_user())
        assert response.status_code == 201
        assert response.json()["dataset"]["validation"] is None
        assert _task_kinds(db, response.json()["dataset"]["id"]) == ["garage"]

    def test_validate_adds_a_validation_task(self, db, make_user, flag):  # noqa: F811
        user_id = make_user()
        flag(user_id)
        response = _upload(user_id, validate=True)
        assert response.status_code == 201
        assert response.json()["dataset"]["validation"] == {
            "status": "pending",
            "validator_version": None,
            "report_json_url": None,
            "report_html_url": None,
            "error": None,
        }
        assert _task_kinds(db, response.json()["dataset"]["id"]) == ["garage", TASK_KIND_VALIDATION]

    def test_validate_without_the_flag_is_403_and_creates_nothing(self, db, make_user):  # noqa: F811
        user_id = make_user()
        response = _upload(user_id, validate=True)
        assert response.status_code == 403
        assert response.json() == {"detail": validation_not_permitted}
        with db.start_db_session() as session:
            assert session.query(UserDataset).filter(UserDataset.user_id == user_id).count() == 0

    def test_auto_validate_decides_when_validate_is_not_given(self, db, make_user, flag):  # noqa: F811
        user_id = make_user()
        flag(user_id)
        client.patch("/v1/garage/preferences", json={"auto_validate": True}, headers=_headers(user_id))
        assert _task_kinds(db, _upload(user_id).json()["dataset"]["id"]) == ["garage", TASK_KIND_VALIDATION]
        assert _task_kinds(db, _upload(user_id, validate=False).json()["dataset"]["id"]) == ["garage"]

    def test_auto_validate_is_ignored_once_the_flag_is_off(self, db, make_user, flag):  # noqa: F811
        user_id = make_user()
        flag(user_id)
        client.patch("/v1/garage/preferences", json={"auto_validate": True}, headers=_headers(user_id))
        with db.start_db_session() as session:
            session.get(UserFeatureFlag, (user_id, FLAG)).value = False
        assert _task_kinds(db, _upload(user_id).json()["dataset"]["id"]) == ["garage"]


class TestValidationState:
    def _get(self, user_id, dataset_id):
        return client.get(f"/v1/garage/datasets/{dataset_id}", headers=_headers(user_id)).json()["validation"]

    def test_null_without_a_validation_task(self, db, make_user, requests):  # noqa: F811
        user_id = make_user()
        dataset_id, _ = _add_dataset(db, user_id)
        assert self._get(user_id, dataset_id) is None

    @pytest.mark.parametrize(
        "status, metadata, expected",
        [
            ("triggered", None, "pending"),
            ("in_progress", None, "running"),
            ("failed", {"final": False}, "running"),
        ],
    )
    def test_status_comes_from_the_tracker(
        self, db, make_user, track_validation, requests, status, metadata, expected  # noqa: F811
    ):
        user_id = make_user()
        dataset_id, _ = _add_dataset(db, user_id)
        task_id = _add_validation_task(db, dataset_id, user_id)
        track_validation(task_id, status, metadata)
        assert self._get(user_id, dataset_id)["status"] == expected

    def test_a_final_failure_has_a_generic_error(self, db, make_user, track_validation, requests):  # noqa: F811
        user_id = make_user()
        dataset_id, _ = _add_dataset(db, user_id)
        task_id = _add_validation_task(db, dataset_id, user_id)
        track_validation(task_id, "failed", {"final": True})
        assert self._get(user_id, dataset_id) == {
            "status": "failed",
            "validator_version": None,
            "report_json_url": None,
            "report_html_url": None,
            "error": user_dataset_validation_failed,
        }

    def test_completed_has_the_report_urls(self, db, make_user, track_validation, requests):  # noqa: F811
        user_id = make_user()
        dataset_id, _ = _add_dataset(db, user_id)
        task_id = _add_validation_task(db, dataset_id, user_id)
        track_validation(task_id, "completed")
        _add_task_files(
            db,
            task_id,
            [
                ("report_9.0.1.html", HTML_URL),
                ("report_9.0.1.json", JSON_URL),
                ("system_errors_9.0.1.json", "https://storage.googleapis.com/x"),
            ],
        )
        expected = {
            "status": "completed",
            "validator_version": "9.0.1",
            "report_json_url": JSON_URL,
            "report_html_url": HTML_URL,
            "error": None,
        }
        assert self._get(user_id, dataset_id) == expected
        listed = client.get("/v1/garage/datasets", headers=_headers(user_id)).json()
        assert [d["validation"] for d in listed] == [expected]

    def test_a_validation_never_started_asks_for_it(self, db, make_user, track_validation, requests):  # noqa: F811
        conversion, _ = requests
        user_id = make_user()
        dataset_id, garage_task_id = _add_dataset(db, user_id)
        _add_validation_task(db, dataset_id, user_id)
        with patch("garage.impl.garage_api_impl.user_task_state.task_states") as states:
            states.side_effect = lambda kind, ids: ({garage_task_id: _completed()} if kind == "garage" else {})
            client.get(f"/v1/garage/datasets/{dataset_id}", headers=_headers(user_id))
        conversion.assert_called_once_with(user_id, dataset_id)


def _completed():
    return TaskState(status="completed", phase=None, progress=None, final_failure=False)


class TestValidate:
    def _validate(self, user_id, dataset_id):
        return client.post(f"/v1/garage/datasets/{dataset_id}:validate", headers=_headers(user_id))

    @pytest.fixture
    def uploaded(self):
        with patch.object(user_data_storage, "upload_finished_at", return_value=datetime.now(timezone.utc)) as done:
            yield done

    def test_creates_a_validation_task_and_asks_for_it(self, db, make_user, flag, requests, uploaded):  # noqa: F811
        _, validation = requests
        user_id = make_user()
        flag(user_id)
        dataset_id, _ = _add_dataset(db, user_id)
        response = self._validate(user_id, dataset_id)
        assert response.status_code == 200
        assert response.json()["validation"]["status"] == "pending"
        assert _task_kinds(db, dataset_id) == ["garage", TASK_KIND_VALIDATION]
        validation.assert_called_once_with(dataset_id)

    def test_asks_again_after_a_completed_validation(
        self, db, make_user, flag, requests, uploaded, track_validation  # noqa: F811
    ):
        _, validation = requests
        user_id = make_user()
        flag(user_id)
        dataset_id, _ = _add_dataset(db, user_id)
        task_id = _add_validation_task(db, dataset_id, user_id)
        track_validation(task_id, "completed")
        self._validate(user_id, dataset_id)
        validation.assert_called_once_with(dataset_id)
        assert _task_kinds(db, dataset_id) == ["garage", TASK_KIND_VALIDATION]

    def test_a_validation_under_way_is_left_alone(
        self, db, make_user, flag, requests, uploaded, track_validation  # noqa: F811
    ):
        _, validation = requests
        user_id = make_user()
        flag(user_id)
        dataset_id, _ = _add_dataset(db, user_id)
        task_id = _add_validation_task(db, dataset_id, user_id)
        track_validation(task_id, "in_progress")
        assert self._validate(user_id, dataset_id).json()["validation"]["status"] == "running"
        validation.assert_not_called()

    def test_a_stalled_validation_is_asked_for_again(
        self, db, make_user, flag, requests, uploaded, track_validation  # noqa: F811
    ):
        _, validation = requests
        user_id = make_user()
        flag(user_id)
        dataset_id, _ = _add_dataset(db, user_id)
        task_id = _add_validation_task(db, dataset_id, user_id)
        track_validation(
            task_id, "in_progress", triggered_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=2)
        )
        self._validate(user_id, dataset_id)
        validation.assert_called_once_with(dataset_id)

    def test_before_the_upload_the_notification_starts_it(self, db, make_user, flag, requests):  # noqa: F811
        _, validation = requests
        user_id = make_user()
        flag(user_id)
        dataset_id, _ = _add_dataset(db, user_id)
        with patch.object(user_data_storage, "upload_finished_at", return_value=None):
            assert self._validate(user_id, dataset_id).status_code == 200
        validation.assert_not_called()
        assert _task_kinds(db, dataset_id) == ["garage", TASK_KIND_VALIDATION]

    def test_a_failed_request_is_503(self, db, make_user, flag, requests, uploaded):  # noqa: F811
        _, validation = requests
        validation.side_effect = RuntimeError("Pub/Sub down")
        user_id = make_user()
        flag(user_id)
        dataset_id, _ = _add_dataset(db, user_id)
        response = self._validate(user_id, dataset_id)
        assert response.status_code == 503
        assert response.json() == {"detail": validation_not_started}

    def test_without_the_flag_is_403(self, db, make_user, requests):  # noqa: F811
        user_id = make_user()
        dataset_id, _ = _add_dataset(db, user_id)
        response = self._validate(user_id, dataset_id)
        assert response.status_code == 403
        assert _task_kinds(db, dataset_id) == ["garage"]

    def test_another_users_dataset_is_404(self, db, make_user, flag, requests):  # noqa: F811
        owner, other = make_user(), make_user()
        flag(owner, other)
        dataset_id, _ = _add_dataset(db, owner)
        assert self._validate(other, dataset_id).status_code == 404
        assert _task_kinds(db, dataset_id) == ["garage"]


class TestDelete:
    def test_deletes_the_validation_task_and_its_files(self, db, make_user):  # noqa: F811
        user_id = make_user()
        dataset_id, garage_task_id = _add_dataset(db, user_id)
        validation_task_id = _add_validation_task(db, dataset_id, user_id)
        _add_task_files(db, validation_task_id, [("report_9.0.1.json", JSON_URL)])
        with patch.object(user_data_storage, "delete_task_files") as delete_files, patch.object(
            user_data_storage, "delete_dataset_upload"
        ):
            assert client.delete(f"/v1/garage/datasets/{dataset_id}", headers=_headers(user_id)).status_code == 204
        assert sorted(call.args[1] for call in delete_files.call_args_list) == sorted(
            [garage_task_id, validation_task_id]
        )
        with db.start_db_session() as session:
            assert session.query(UserTask).filter(UserTask.user_id == user_id).count() == 0
