from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

from feeds.impl.feed_requests_api_impl import FeedRequestsApiImpl
from feeds_gen.models.feed_request_created import FeedRequestCreated
from middleware.request_context import _request_context
from shared.common.github_issues import GithubIssueError
from shared.database.database import Database
from shared.database_gen.sqlacodegen_models import FeedRequest
from tests.unittest.feed_requests.helpers import make_gtfs_request, make_gtfs_rt_request, seed_continents

IMPL = "feeds.impl.feed_requests_api_impl"
ISSUE_URL = "https://github.com/MobilityData/mobility-database-catalogs/issues/1"
USER_ID = "feed-request-user"


@pytest.fixture
def user_context():
    _request_context.set({"user_id": USER_ID, "user_email": "submitter@example.com", "is_guest": False})
    yield
    _request_context.set({})


def _created(github_issue_url=ISSUE_URL) -> FeedRequestCreated:
    return FeedRequestCreated(
        id="req-1",
        request_type="add",
        status="pending",
        github_issue_url=github_issue_url,
        created_at=datetime(2026, 12, 2, tzinfo=timezone.utc),
    )


# --- create_feed_request: auth, validation and orchestration (storage mocked) ---


def test_no_user_is_401():
    _request_context.set({})
    with pytest.raises(HTTPException) as error:
        FeedRequestsApiImpl().create_feed_request(make_gtfs_request())
    assert error.value.status_code == 401


def test_guest_is_403():
    _request_context.set({"user_id": "guest-1", "is_guest": True})
    try:
        with pytest.raises(HTTPException) as error:
            FeedRequestsApiImpl().create_feed_request(make_gtfs_request())
        assert error.value.status_code == 403
    finally:
        _request_context.set({})


def test_missing_body_is_422(user_context):
    with pytest.raises(HTTPException) as error:
        FeedRequestsApiImpl().create_feed_request(None)
    assert error.value.status_code == 422


def test_update_request_is_422(user_context):
    with pytest.raises(HTTPException) as error:
        FeedRequestsApiImpl().create_feed_request(make_gtfs_request(request_type="update", current_stable_id="mdb-1"))
    assert error.value.status_code == 422
    assert "not supported" in error.value.detail


@patch(f"{IMPL}.notify_feed_request_slack")
@patch.object(FeedRequestsApiImpl, "_store_feed_request")
def test_invalid_request_is_422_and_nothing_stored(mock_store, mock_slack, user_context):
    with pytest.raises(HTTPException) as error:
        FeedRequestsApiImpl().create_feed_request(make_gtfs_request(producer_url=None))
    assert error.value.status_code == 422
    assert "'producer_url' is required" in error.value.detail
    mock_store.assert_not_called()
    mock_slack.assert_not_called()


@patch(f"{IMPL}.notify_feed_request_slack")
@patch.object(FeedRequestsApiImpl, "_store_feed_request", return_value=_created())
def test_valid_request_is_stored_then_announced(mock_store, mock_slack, user_context):
    request = make_gtfs_request()

    result = FeedRequestsApiImpl().create_feed_request(request)

    assert result.status == "pending"
    mock_store.assert_called_once_with(request, USER_ID, "submitter@example.com")
    mock_slack.assert_called_once_with("req-1", request, ISSUE_URL)


@patch(f"{IMPL}.notify_feed_request_slack")
@patch.object(FeedRequestsApiImpl, "_store_feed_request", side_effect=HTTPException(status_code=502))
def test_slack_not_called_when_store_fails(_mock_store, mock_slack, user_context):
    with pytest.raises(HTTPException):
        FeedRequestsApiImpl().create_feed_request(make_gtfs_request())
    mock_slack.assert_not_called()


# --- _store_feed_request with a mocked session ---


@patch(f"{IMPL}.create_feed_request_issue", return_value=ISSUE_URL)
def test_store_inserts_pending_add_request(mock_issue):
    session = MagicMock()
    request = make_gtfs_request(location={"country_code": "ca"})

    result = FeedRequestsApiImpl()._store_feed_request(request, USER_ID, "submitter@example.com", db_session=session)

    stored: FeedRequest = session.add.call_args.args[0]
    assert stored.request_type == "add"
    assert stored.status == "pending"
    assert stored.data_type == "gtfs"
    assert stored.user_id == USER_ID
    assert stored.user_email == "submitter@example.com"
    assert stored.github_issue_url == ISSUE_URL
    assert stored.payload["provider"] == "Test Transit"
    assert stored.payload["location"]["country_code"] == "CA"
    assert "realtime" not in stored.payload
    session.flush.assert_called_once()
    session.commit.assert_called_once()
    assert result.id == str(stored.id)
    assert result.github_issue_url == ISSUE_URL
    assert mock_issue.call_args.args[0] == str(stored.id)


@patch(f"{IMPL}.create_feed_request_issue", side_effect=GithubIssueError("HTTP 401"))
def test_store_github_failure_is_502_without_commit(_mock_issue):
    session = MagicMock()
    with pytest.raises(HTTPException) as error:
        FeedRequestsApiImpl()._store_feed_request(make_gtfs_request(), USER_ID, None, db_session=session)
    assert error.value.status_code == 502
    session.commit.assert_not_called()


@patch(f"{IMPL}.create_feed_request_issue")
def test_store_insert_failure_is_500_without_issue(mock_issue):
    session = MagicMock()
    session.flush.side_effect = RuntimeError("db down")
    with pytest.raises(HTTPException) as error:
        FeedRequestsApiImpl()._store_feed_request(make_gtfs_request(), USER_ID, None, db_session=session)
    assert error.value.status_code == 500
    mock_issue.assert_not_called()


@patch(f"{IMPL}.create_feed_request_issue", return_value=ISSUE_URL)
def test_store_commit_failure_logs_orphan_issue(_mock_issue, caplog):
    session = MagicMock()
    session.commit.side_effect = RuntimeError("commit failed")
    with pytest.raises(HTTPException) as error:
        FeedRequestsApiImpl()._store_feed_request(make_gtfs_request(), USER_ID, None, db_session=session)
    assert error.value.status_code == 500
    assert ISSUE_URL in caplog.text


# --- Full flow against the test database ---


def _count_requests(user_id: str) -> int:
    with Database().start_db_session() as session:
        return session.query(FeedRequest).filter(FeedRequest.user_id == user_id).count()


def _delete_requests(user_id: str) -> None:
    with Database().start_db_session() as session:
        session.query(FeedRequest).filter(FeedRequest.user_id == user_id).delete()


@pytest.fixture
def db_user_context(test_database):
    user_id = f"{USER_ID}-db"
    seed_continents()
    _request_context.set({"user_id": user_id, "user_email": None, "is_guest": False})
    _delete_requests(user_id)
    yield user_id
    _delete_requests(user_id)
    _request_context.set({})


@patch(f"{IMPL}.notify_feed_request_slack")
@patch(f"{IMPL}.create_feed_request_issue", return_value=ISSUE_URL)
def test_db_request_is_persisted(mock_issue, mock_slack, db_user_context):
    result = FeedRequestsApiImpl().create_feed_request(make_gtfs_rt_request())

    # The continent label comes from the continent tables: US is in North America.
    assert mock_issue.call_args.args[2] == "North America"

    with Database().start_db_session() as session:
        stored = session.query(FeedRequest).filter(FeedRequest.user_id == db_user_context).one()
        assert str(stored.id) == result.id
        assert stored.status == "pending"
        assert stored.request_type == "add"
        assert stored.data_type == "gtfs_rt"
        assert stored.github_issue_url == ISSUE_URL
        assert stored.payload["realtime"]["trip_updates_url"] == "https://example.com/tu"
    mock_slack.assert_called_once()


@patch(f"{IMPL}.notify_feed_request_slack")
@patch(f"{IMPL}.create_feed_request_issue", side_effect=GithubIssueError("HTTP 500"))
def test_db_github_failure_rolls_back(_mock_issue, mock_slack, db_user_context):
    with pytest.raises(HTTPException) as error:
        FeedRequestsApiImpl().create_feed_request(make_gtfs_request())
    assert error.value.status_code == 502
    assert _count_requests(db_user_context) == 0
    mock_slack.assert_not_called()
