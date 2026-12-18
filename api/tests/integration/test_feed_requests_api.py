# coding: utf-8
import pytest
from fastapi.testclient import TestClient

from feeds.impl import feed_request_notifications as notifications
from shared.database.database import Database
from shared.database_gen.sqlacodegen_models import FeedRequest

USER_ID = "feed-request-integration-user"
VALID_BODY = {
    "request_type": "add",
    "data_type": "gtfs",
    "provider": "Integration Transit",
    "location": {"country_code": "CA", "municipality": "Montreal"},
    "producer_url": "https://example.com/gtfs.zip",
    "license_url": "https://creativecommons.org/licenses/by/4.0/",
}


def _delete_requests() -> None:
    with Database().start_db_session() as session:
        session.query(FeedRequest).filter(FeedRequest.user_id == USER_ID).delete()


@pytest.fixture
def user_headers(client, monkeypatch):
    # No GitHub token or Slack webhook: the endpoint stores the request and skips both.
    for name in (notifications.GITHUB_TOKEN_ENV, notifications.SLACK_WEBHOOK_URL_ENV):
        monkeypatch.delenv(name, raising=False)
    _delete_requests()
    # The user id header is how a local or IAP-fronted request carries the user. An Authorization JWT
    # would be decoded against Google's public keys, which these tests must not fetch.
    yield {"x-goog-authenticated-user-id": f"accounts.google.com:{USER_ID}"}
    _delete_requests()


def test_create_feed_request(client: TestClient, user_headers):
    response = client.request("POST", "/v1/feeds/requests", headers=user_headers, json=VALID_BODY)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["request_type"] == "add"
    assert body["status"] == "pending"
    assert body["github_issue_url"] is None
    with Database().start_db_session() as session:
        stored = session.query(FeedRequest).filter(FeedRequest.user_id == USER_ID).one()
        assert str(stored.id) == body["id"]
        assert stored.payload["provider"] == "Integration Transit"


def test_create_feed_request_without_user_is_401(client: TestClient, user_headers):
    response = client.request("POST", "/v1/feeds/requests", json=VALID_BODY)
    assert response.status_code == 401


@pytest.mark.parametrize(
    "overrides",
    [
        {"data_type": "gbfs"},
        {"producer_url": None},
        {"location": {"country_code": "ZZ"}},
        {"license_url": None},
        {"provider": None},
        {"location": None},
        {"request_type": "update", "current_stable_id": "mdb-1"},
    ],
)
def test_create_feed_request_invalid_body_is_422(client: TestClient, user_headers, overrides):
    body = {key: value for key, value in {**VALID_BODY, **overrides}.items() if value is not None}
    response = client.request("POST", "/v1/feeds/requests", headers=user_headers, json=body)
    assert response.status_code == 422, response.text


UPDATE_BODY = {
    "request_type": "update",
    "current_stable_id": "mdb-1",
    "data_type": "gtfs",
    "producer_url": "https://example.com/new-gtfs.zip",
    "current_feed_url": "https://example.com/old-gtfs.zip",
}


def test_create_update_feed_request(client: TestClient, user_headers):
    response = client.request("POST", "/v1/feeds/requests", headers=user_headers, json=UPDATE_BODY)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["request_type"] == "update"
    assert body["status"] == "pending"
    with Database().start_db_session() as session:
        stored = session.query(FeedRequest).filter(FeedRequest.user_id == USER_ID).one()
        assert str(stored.id) == body["id"]
        assert stored.current_stable_id == "mdb-1"
        assert stored.payload == UPDATE_BODY


def test_create_update_feed_request_unknown_feed_is_404(client: TestClient, user_headers):
    body = {**UPDATE_BODY, "current_stable_id": "mdb-does-not-exist"}
    response = client.request("POST", "/v1/feeds/requests", headers=user_headers, json=body)
    assert response.status_code == 404, response.text


def test_create_update_feed_request_other_data_type_is_404(client: TestClient, user_headers):
    # mdb-1 is a GTFS feed, so there is no GTFS Realtime feed with that ID.
    body = {
        "request_type": "update",
        "current_stable_id": "mdb-1",
        "data_type": "gtfs_rt",
        "realtime": {"trip_updates_url": "https://e.com/tu"},
    }
    response = client.request("POST", "/v1/feeds/requests", headers=user_headers, json=body)
    assert response.status_code == 404, response.text
    with Database().start_db_session() as session:
        assert session.query(FeedRequest).filter(FeedRequest.user_id == USER_ID).count() == 0


@pytest.mark.parametrize(
    "overrides",
    [
        {"current_stable_id": None},
        {"producer_url": None},
        {"current_feed_url": "not a url"},
    ],
)
def test_create_update_feed_request_invalid_is_422(client: TestClient, user_headers, overrides):
    body = {key: value for key, value in {**UPDATE_BODY, **overrides}.items() if value is not None}
    response = client.request("POST", "/v1/feeds/requests", headers=user_headers, json=body)
    assert response.status_code == 422, response.text
    with Database().start_db_session() as session:
        assert session.query(FeedRequest).filter(FeedRequest.user_id == USER_ID).count() == 0
