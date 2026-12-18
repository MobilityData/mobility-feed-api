"""Tests for the shared GitHub, Slack and continent helpers."""

import logging
from unittest.mock import MagicMock, patch

import pytest
import requests

from shared.common.continents import get_continent_name
from shared.common.github_issues import GithubIssueError, create_github_issue
from shared.common.slack import post_slack_webhook

WEBHOOK_URL = "https://hooks.slack.example/services/T000/B000/XXXX"


def _response(status_code: int, json_body=None, text: str = "") -> MagicMock:
    response = MagicMock()
    response.status_code = status_code
    response.text = text
    response.json.return_value = json_body
    return response


@pytest.mark.parametrize(
    "country_code, expected",
    [
        ("CA", "North America"),
        ("ca", "North America"),
        (" fr ", "Europe"),
        ("BR", "South America"),
        ("NA", "Africa"),  # Namibia, not the North America continent code
        ("JP", "Asia"),
        ("AU", "Oceania"),
        ("AQ", "Antarctica"),
        ("ZZ", None),
        ("", None),
        (None, None),
    ],
)
def test_get_continent_name(country_code, expected):
    assert get_continent_name(country_code) == expected


@patch("shared.common.github_issues.requests.post")
def test_create_github_issue_returns_url(mock_post):
    mock_post.return_value = _response(201, {"html_url": "https://github.com/o/r/issues/1"})

    url = create_github_issue("o/r", "tok", "Title", "Body", labels=("a", "b"))

    assert url == "https://github.com/o/r/issues/1"
    args, kwargs = mock_post.call_args
    assert args[0] == "https://api.github.com/repos/o/r/issues"
    assert kwargs["json"] == {"title": "Title", "body": "Body", "labels": ["a", "b"]}
    assert kwargs["headers"]["Authorization"] == "Bearer tok"
    assert kwargs["timeout"] > 0


@patch("shared.common.github_issues.requests.post")
def test_create_github_issue_raises_on_error_status(mock_post):
    mock_post.return_value = _response(422, text="Validation Failed")
    with pytest.raises(GithubIssueError, match="HTTP 422"):
        create_github_issue("o/r", "tok", "Title", "Body")


@patch("shared.common.github_issues.requests.post")
def test_create_github_issue_raises_on_network_error(mock_post):
    mock_post.side_effect = requests.ConnectionError("boom")
    with pytest.raises(GithubIssueError, match="ConnectionError"):
        create_github_issue("o/r", "tok", "Title", "Body")


@patch("shared.common.github_issues.requests.post")
def test_create_github_issue_raises_without_html_url(mock_post):
    mock_post.return_value = _response(201, {})
    with pytest.raises(GithubIssueError, match="html_url"):
        create_github_issue("o/r", "tok", "Title", "Body")


@patch("shared.common.github_issues.requests.post")
def test_create_github_issue_raises_on_invalid_json(mock_post):
    response = _response(201)
    response.json.side_effect = ValueError("not json")
    mock_post.return_value = response
    with pytest.raises(GithubIssueError, match="invalid JSON"):
        create_github_issue("o/r", "tok", "Title", "Body")


@patch("shared.common.slack.requests.post")
def test_post_slack_webhook_skips_without_url(mock_post):
    assert post_slack_webhook(None, [{"type": "divider"}]) is False
    assert post_slack_webhook("", [{"type": "divider"}]) is False
    mock_post.assert_not_called()


@patch("shared.common.slack.requests.post")
def test_post_slack_webhook_sends_blocks_and_text(mock_post):
    mock_post.return_value = _response(200, text="ok")

    assert post_slack_webhook(WEBHOOK_URL, [{"type": "divider"}], text="Fallback") is True

    args, kwargs = mock_post.call_args
    assert args[0] == WEBHOOK_URL
    assert kwargs["json"] == {"blocks": [{"type": "divider"}], "text": "Fallback"}


@patch("shared.common.slack.requests.post")
def test_post_slack_webhook_logs_error_status_without_raising(mock_post, caplog):
    mock_post.return_value = _response(500, text="server error")
    with caplog.at_level(logging.ERROR):
        assert post_slack_webhook(WEBHOOK_URL, []) is False
    assert "HTTP 500" in caplog.text
    assert WEBHOOK_URL not in caplog.text


@patch("shared.common.slack.requests.post")
def test_post_slack_webhook_never_logs_url_on_network_error(mock_post, caplog):
    mock_post.side_effect = requests.ConnectionError(f"cannot reach {WEBHOOK_URL}")
    with caplog.at_level(logging.ERROR):
        assert post_slack_webhook(WEBHOOK_URL, []) is False
    assert "ConnectionError" in caplog.text
    assert WEBHOOK_URL not in caplog.text
