import json
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from garage.impl import conversion_requests

TOPIC = "projects/p/topics/parquet-build-requests-dev"
LONG_AGO = datetime.now(timezone.utc) - timedelta(minutes=5)


@pytest.fixture
def publisher():
    publisher = MagicMock()
    with patch.object(conversion_requests, "_publisher", return_value=publisher):
        yield publisher


@pytest.fixture(autouse=True)
def topic(monkeypatch):
    monkeypatch.setenv(conversion_requests.TOPIC_ENV, TOPIC)
    conversion_requests._last_requested.clear()
    yield
    conversion_requests._last_requested.clear()


def _uploaded(finished_at):
    return patch.object(conversion_requests.user_data_storage, "upload_finished_at", return_value=finished_at)


def test_publishes_a_request_when_the_file_is_uploaded(publisher):
    with _uploaded(LONG_AGO) as finished:
        assert conversion_requests.request_conversion("user-1", "dataset-1") is True

    finished.assert_called_once_with("user-1", "dataset-1")
    topic_path, data = publisher.publish.call_args.args
    assert topic_path == TOPIC
    assert json.loads(data) == {"user_dataset_id": "dataset-1"}
    publisher.publish.return_value.result.assert_called_once()


def test_publishes_nothing_before_the_upload(publisher):
    with _uploaded(None):
        assert conversion_requests.request_conversion("user-1", "dataset-1") is False
    publisher.publish.assert_not_called()


def test_leaves_a_fresh_upload_to_its_notification(publisher):
    with _uploaded(datetime.now(timezone.utc)):
        assert conversion_requests.request_conversion("user-1", "dataset-1") is False
    publisher.publish.assert_not_called()


def test_asks_once_per_interval_however_often_it_is_polled(publisher):
    with _uploaded(LONG_AGO):
        assert conversion_requests.request_conversion("user-1", "dataset-1") is True
        assert conversion_requests.request_conversion("user-1", "dataset-1") is False
        assert conversion_requests.request_conversion("user-1", "dataset-2") is True
    assert publisher.publish.call_count == 2

    with patch.object(conversion_requests.time, "monotonic", return_value=10**9), _uploaded(LONG_AGO):
        assert conversion_requests.request_conversion("user-1", "dataset-1") is True
    assert set(conversion_requests._last_requested) == {"dataset-1"}


def test_without_a_topic_does_nothing(monkeypatch, publisher):
    monkeypatch.delenv(conversion_requests.TOPIC_ENV, raising=False)
    with _uploaded(LONG_AGO) as finished:
        assert conversion_requests.request_conversion("user-1", "dataset-1") is False
    finished.assert_not_called()


def test_a_failure_never_reaches_the_caller(publisher):
    publisher.publish.return_value.result.side_effect = TimeoutError()
    with _uploaded(LONG_AGO):
        assert conversion_requests.request_conversion("user-1", "dataset-1") is False
