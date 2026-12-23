from unittest.mock import patch

import pytest

from feeds.impl import feed_request_notifications as notifications
from feeds.impl.feed_request_notifications import (
    build_issue_body,
    build_issue_labels,
    build_issue_title,
    build_slack_blocks,
    create_feed_request_issue,
    notify_feed_request_slack,
)
from tests.unittest.feed_requests.helpers import make_gtfs_request, make_gtfs_rt_request

REQUEST_ID = "3f2b8c9e-5a1d-4c7e-9b0a-2d6f1e8a7c43"
ISSUE_URL = "https://github.com/MobilityData/mobility-database-catalogs/issues/1"


@pytest.fixture
def clean_env(monkeypatch):
    for name in (
        notifications.NOTIFICATIONS_ENABLED_ENV,
        notifications.ISSUE_TITLE_PREFIX_ENV,
        notifications.GITHUB_TOKEN_ENV,
        notifications.GITHUB_REPO_ENV,
        notifications.SLACK_WEBHOOK_URL_ENV,
    ):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


@pytest.fixture
def enabled_env(clean_env):
    clean_env.setenv(notifications.NOTIFICATIONS_ENABLED_ENV, "true")
    return clean_env


@pytest.mark.parametrize("value, expected", [("true", True), (" TRUE ", True), ("false", False), ("", False)])
def test_notifications_enabled(clean_env, value, expected):
    clean_env.setenv(notifications.NOTIFICATIONS_ENABLED_ENV, value)
    assert notifications.notifications_enabled() is expected


def test_notifications_disabled_when_unset(clean_env):
    assert notifications.notifications_enabled() is False


def test_issue_title():
    assert build_issue_title(make_gtfs_request()) == "New Feed Added: Test Transit"
    assert build_issue_title(make_gtfs_request(official_feed="yes")) == "New Feed Added: Test Transit - Official Feed"
    assert build_issue_title(make_gtfs_request(official_feed="unsure")) == "New Feed Added: Test Transit"


def test_issue_title_with_prefix():
    assert build_issue_title(make_gtfs_request(), "[TEST-IGNORE]") == "[TEST-IGNORE] New Feed Added: Test Transit"


def test_issue_labels_include_continent():
    assert build_issue_labels("North America") == ["feed submission", "north america"]
    assert build_issue_labels("Europe") == ["feed submission", "europe"]
    assert build_issue_labels(None) == ["feed submission"]


def test_gtfs_issue_body():
    request = make_gtfs_request(
        name="Metro",
        authentication_type=1,
        authentication_info_url="https://example.com/keys",
        api_key_parameter_name="api_key",
        official_producer=True,
        official_feed="yes",
        license_url="https://creativecommons.org/licenses/by/4.0/",
        update_frequency="weekly",
    )
    assert build_issue_body(REQUEST_ID, request) == "\n".join(
        [
            "# Agency name/Transit Provider: Test Transit",
            "",
            "### Location",
            "CA, Quebec, Montreal",
            "",
            "## Details",
            "",
            "#### Data type",
            "gtfs",
            "",
            "#### Issue type",
            "New feed",
            "",
            "#### Name",
            "Metro",
            "",
            "## URLs",
            "| Feed | URL |",
            "|---|---|",
            "| GTFS Schedule | https://example.com/gtfs.zip |",
            "",
            "## Authentication",
            "#### Authentication type",
            "API key - 1",
            "",
            "#### Link to how to sign up for authentication credentials (API KEY)",
            "https://example.com/keys",
            "",
            "#### HTTP header or API key parameter name",
            "api_key",
            "",
            "## Additional details",
            "- Official producer: Yes",
            "- Official feed: Yes",
            "- License: https://creativecommons.org/licenses/by/4.0/",
            "- Update frequency: weekly",
            "",
            "## View more details",
            f"Feed request ID: `{REQUEST_ID}`",
            "",
        ]
    )


def test_gtfs_rt_issue_body_lists_only_given_urls():
    request = make_gtfs_rt_request(
        realtime={"trip_updates_url": "https://example.com/tu", "reference_schedule_url": "https://example.com/gtfs"},
        license_url=None,
        empty_license_usage="Free to use",
    )
    body = build_issue_body(REQUEST_ID, request)
    assert "| GTFS Realtime - Trip Updates | https://example.com/tu |" in body
    assert "| Related GTFS Schedule | https://example.com/gtfs |" in body
    assert "Vehicle Positions" not in body
    assert "Service Alerts" not in body
    assert "### Location\nUS\n" in body
    assert "#### Authentication type\nNone - 0" in body
    assert "- Official producer: Not specified" in body
    assert "- License: Not specified" in body
    assert "- Usage without a license: Free to use" in body
    assert "#### Name" not in body


def test_issue_body_neutralizes_user_markdown():
    request = make_gtfs_request(
        provider="Evil\n# Injected heading @someone",
        producer_url="https://example.com/a|b",
        unofficial_description="line one\n\n- line two",
    )
    body = build_issue_body(REQUEST_ID, request)
    assert "\n# Injected" not in body
    assert "@someone" not in body
    assert "@​someone" in body
    assert "https://example.com/a\\|b" in body
    assert "- Unofficial feed description: line one - line two" in body


def test_issue_body_leaves_out_contact_emails():
    request = make_gtfs_request(data_producer_email="producer@example.com", user_interview_email="me@example.com")
    body = build_issue_body(REQUEST_ID, request)
    assert "producer@example.com" not in body
    assert "me@example.com" not in body


def test_slack_blocks_official_with_issue():
    blocks = build_slack_blocks(REQUEST_ID, make_gtfs_request(official_feed="yes"), ISSUE_URL)
    assert blocks[0] == {
        "type": "header",
        "text": {"type": "plain_text", "text": "New Feed Added \N{SMALL BLUE DIAMOND} Official Source", "emoji": True},
    }
    summary = blocks[1]["elements"][0]["elements"]
    assert summary[0] == {"type": "emoji", "name": "inbox_tray"}
    assert summary[1]["text"] == "  A new feed request was submitted: Test Transit (GTFS Schedule, CA)"
    links = blocks[2]["elements"][0]["elements"]
    assert links == [
        {"type": "emoji", "name": "github-logo"},
        {"type": "link", "url": ISSUE_URL, "text": " View Issue ", "style": {"bold": True}},
        {"type": "text", "text": f"  Request ID: {REQUEST_ID}"},
    ]


def test_slack_blocks_unofficial_without_issue():
    blocks = build_slack_blocks(REQUEST_ID, make_gtfs_rt_request(), None)
    assert blocks[0]["text"]["text"] == "New Feed Added"
    assert "(GTFS Realtime, US)" in blocks[1]["elements"][0]["elements"][1]["text"]
    assert blocks[2]["elements"][0]["elements"] == [{"type": "text", "text": f"  Request ID: {REQUEST_ID}"}]


def test_slack_blocks_with_prefix():
    blocks = build_slack_blocks(REQUEST_ID, make_gtfs_request(official_feed="yes"), None, "[TEST-IGNORE]")
    assert blocks[0]["text"]["text"] == "[TEST-IGNORE] New Feed Added \N{SMALL BLUE DIAMOND} Official Source"


@patch("feeds.impl.feed_request_notifications.create_github_issue")
def test_create_feed_request_issue_skips_when_disabled(mock_create, clean_env):
    clean_env.setenv(notifications.GITHUB_TOKEN_ENV, "tok")
    assert create_feed_request_issue(REQUEST_ID, make_gtfs_request(), "North America") is None
    mock_create.assert_not_called()


@patch("feeds.impl.feed_request_notifications.create_github_issue")
def test_create_feed_request_issue_skips_without_token(mock_create, enabled_env):
    assert create_feed_request_issue(REQUEST_ID, make_gtfs_request(), "North America") is None
    mock_create.assert_not_called()


@patch("feeds.impl.feed_request_notifications.create_github_issue", return_value=ISSUE_URL)
def test_create_feed_request_issue_uses_default_repo(mock_create, enabled_env):
    enabled_env.setenv(notifications.GITHUB_TOKEN_ENV, "tok")

    assert create_feed_request_issue(REQUEST_ID, make_gtfs_request(), "North America") == ISSUE_URL

    kwargs = mock_create.call_args.kwargs
    assert kwargs["repo"] == "MobilityData/mobility-database-catalogs"
    assert kwargs["token"] == "tok"
    assert kwargs["title"] == "New Feed Added: Test Transit"
    assert kwargs["labels"] == ["feed submission", "north america"]
    assert REQUEST_ID in kwargs["body"]


@patch("feeds.impl.feed_request_notifications.create_github_issue", return_value=ISSUE_URL)
def test_create_feed_request_issue_prefixes_title(mock_create, enabled_env):
    enabled_env.setenv(notifications.GITHUB_TOKEN_ENV, "tok")
    enabled_env.setenv(notifications.ISSUE_TITLE_PREFIX_ENV, " [TEST-IGNORE] ")
    create_feed_request_issue(REQUEST_ID, make_gtfs_request(), None)
    kwargs = mock_create.call_args.kwargs
    assert kwargs["title"] == "[TEST-IGNORE] New Feed Added: Test Transit"
    assert kwargs["labels"] == ["feed submission"]


@patch("feeds.impl.feed_request_notifications.create_github_issue", return_value=ISSUE_URL)
def test_create_feed_request_issue_uses_configured_repo(mock_create, enabled_env):
    enabled_env.setenv(notifications.GITHUB_TOKEN_ENV, "tok")
    enabled_env.setenv(notifications.GITHUB_REPO_ENV, "MobilityData/sandbox")
    create_feed_request_issue(REQUEST_ID, make_gtfs_request(), "North America")
    assert mock_create.call_args.kwargs["repo"] == "MobilityData/sandbox"


@patch("feeds.impl.feed_request_notifications.post_slack_webhook", return_value=True)
def test_notify_feed_request_slack_posts_to_configured_webhook(mock_post, enabled_env):
    enabled_env.setenv(notifications.SLACK_WEBHOOK_URL_ENV, "https://hooks.slack.example/x")

    assert notify_feed_request_slack(REQUEST_ID, make_gtfs_request(), ISSUE_URL) is True

    args, kwargs = mock_post.call_args
    assert args[0] == "https://hooks.slack.example/x"
    assert args[1][0]["type"] == "header"
    assert args[1][0]["text"]["text"] == "New Feed Added"
    assert kwargs["text"] == "New Feed Added: Test Transit"


@patch("feeds.impl.feed_request_notifications.post_slack_webhook", return_value=True)
def test_notify_feed_request_slack_prefixes_header(mock_post, enabled_env):
    enabled_env.setenv(notifications.ISSUE_TITLE_PREFIX_ENV, "[TEST-IGNORE]")
    notify_feed_request_slack(REQUEST_ID, make_gtfs_request(), ISSUE_URL)
    args, kwargs = mock_post.call_args
    assert args[1][0]["text"]["text"] == "[TEST-IGNORE] New Feed Added"
    assert kwargs["text"] == "[TEST-IGNORE] New Feed Added: Test Transit"


@patch("feeds.impl.feed_request_notifications.post_slack_webhook")
def test_notify_feed_request_slack_skips_when_disabled(mock_post, clean_env):
    clean_env.setenv(notifications.SLACK_WEBHOOK_URL_ENV, "https://hooks.slack.example/x")
    assert notify_feed_request_slack(REQUEST_ID, make_gtfs_request(), ISSUE_URL) is False
    mock_post.assert_not_called()


@patch("feeds.impl.feed_request_notifications.post_slack_webhook")
@patch("feeds.impl.feed_request_notifications.build_slack_blocks", side_effect=KeyError("boom"))
def test_notify_feed_request_slack_never_raises(_mock_build, mock_post, enabled_env):
    assert notify_feed_request_slack(REQUEST_ID, make_gtfs_request(), ISSUE_URL) is False
    mock_post.assert_not_called()
