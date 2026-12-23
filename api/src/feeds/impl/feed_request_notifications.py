"""Create GitHub issue and send Slack message for feed requests.

Both are opt-in: they run only when ``FEED_REQUEST_NOTIFICATIONS_ENABLED`` is ``true`` (prod), so other
environments cannot open issues or post messages by mistake. ``FEED_REQUEST_ISSUE_TITLE_PREFIX`` marks the
issues and messages of non-prod environments (e.g. ``[TEST-IGNORE]``) when they are enabled for a test.
"""

import logging
import os
from typing import Final, Optional

from jinja2 import Environment, FileSystemLoader, StrictUndefined

import shared.notifications as notifications_package
from feeds_gen.models.create_feed_request import CreateFeedRequest
from shared.common.github_issues import create_github_issue
from shared.common.slack import post_slack_webhook

NOTIFICATIONS_ENABLED_ENV: Final[str] = "FEED_REQUEST_NOTIFICATIONS_ENABLED"
ISSUE_TITLE_PREFIX_ENV: Final[str] = "FEED_REQUEST_ISSUE_TITLE_PREFIX"
GITHUB_TOKEN_ENV: Final[str] = "FEED_REQUEST_GITHUB_TOKEN"
# Not set by the deployment; lets a local run target a sandbox repository.
GITHUB_REPO_ENV: Final[str] = "FEED_REQUEST_GITHUB_REPO"
SLACK_WEBHOOK_URL_ENV: Final[str] = "FEED_REQUEST_SLACK_WEBHOOK_URL"
DEFAULT_GITHUB_REPO: Final[str] = "MobilityData/mobility-database-catalogs"

FEED_SUBMISSION_LABEL: Final[str] = "feed submission"
ISSUE_TITLE: Final[str] = "New Feed Added"
ISSUE_TEMPLATE: Final[str] = "feed_request_issue.md.j2"
SLACK_HEADER: Final[str] = "New Feed Added"
SLACK_OFFICIAL_SUFFIX: Final[str] = " \N{SMALL BLUE DIAMOND} Official Source"

DATA_TYPE_LABELS: Final[dict[str, str]] = {"gtfs": "GTFS Schedule", "gtfs_rt": "GTFS Realtime"}
AUTHENTICATION_TYPE_LABELS: Final[dict[int, str]] = {0: "None - 0", 1: "API key - 1", 2: "HTTP header - 2"}
REALTIME_URL_LABELS: Final[tuple[tuple[str, str], ...]] = (
    ("trip_updates_url", "GTFS Realtime - Trip Updates"),
    ("vehicle_positions_url", "GTFS Realtime - Vehicle Positions"),
    ("service_alerts_url", "GTFS Realtime - Service Alerts"),
    ("reference_schedule_url", "Related GTFS Schedule"),
)
OFFICIAL_FEED_LABELS: Final[dict[str, str]] = {"yes": "Yes", "no": "No", "unsure": "Unsure"}


def _text(value: Optional[str]) -> str:
    """Make user text safe to put on one markdown line.

    Collapses line breaks, so user text cannot start a heading or a list, and breaks
    ``@`` mentions with a zero-width space, so a submission cannot notify GitHub users.
    """
    if value is None:
        return ""
    return " ".join(value.split()).replace("@", "@\u200b")


def _cell(value: Optional[str]) -> str:
    """Make a URL safe to put in a markdown table cell."""
    if not value:
        return "\u2014"
    return " ".join(value.split()).replace("|", "\\|")


# The issue body is markdown, not HTML: no autoescape. User text is escaped by the `text` and `cell` filters.
_issue_env = Environment(
    loader=FileSystemLoader(os.path.join(os.path.dirname(notifications_package.__file__), "templates")),
    autoescape=False,
    trim_blocks=True,
    lstrip_blocks=True,
    keep_trailing_newline=True,
    undefined=StrictUndefined,
)
_issue_env.filters["text"] = _text
_issue_env.filters["cell"] = _cell


def notifications_enabled() -> bool:
    """Whether feed requests open GitHub issues and post Slack messages in this environment."""
    return os.getenv(NOTIFICATIONS_ENABLED_ENV, "").strip().lower() == "true"


def title_prefix() -> str:
    """The marker put before issue titles and Slack headers, e.g. ``[TEST-IGNORE]``; empty in prod."""
    return os.getenv(ISSUE_TITLE_PREFIX_ENV, "").strip()


def _with_prefix(text: str, prefix: str) -> str:
    return f"{prefix} {text}" if prefix else text


def _yes_no(value: Optional[bool]) -> str:
    if value is None:
        return "Not specified"
    return "Yes" if value else "No"


def build_issue_title(request: CreateFeedRequest, prefix: str = "") -> str:
    title = f"{ISSUE_TITLE}: {_text(request.provider)}"
    if request.official_feed == "yes":
        title += " - Official Feed"
    return _with_prefix(title, prefix)


def build_issue_labels(continent_name: Optional[str]) -> list[str]:
    """The issue labels: the submission label, plus the continent of the feed's country when it is known."""
    labels = [FEED_SUBMISSION_LABEL]
    if continent_name:
        labels.append(continent_name.lower())
    return labels


def _location_name(request: CreateFeedRequest) -> str:
    location = request.location
    parts = [location.country_code.strip().upper(), location.subdivision_name, location.municipality]
    return ", ".join(_text(part) for part in parts if part)


def _url_rows(request: CreateFeedRequest) -> list[tuple[str, Optional[str]]]:
    if request.data_type == "gtfs":
        return [(DATA_TYPE_LABELS["gtfs"], request.producer_url)]
    realtime = request.realtime
    if realtime is None:
        return []
    return [(label, getattr(realtime, field)) for field, label in REALTIME_URL_LABELS if getattr(realtime, field)]


def build_issue_body(request_id: str, request: CreateFeedRequest) -> str:
    """Return the markdown body of the GitHub issue for an add feed request.

    The layout is in ``shared/notifications/templates/feed_request_issue.md.j2``.
    """
    return _issue_env.get_template(ISSUE_TEMPLATE).render(
        request_id=request_id,
        provider=request.provider,
        location=_location_name(request),
        data_type=request.data_type,
        name=request.name,
        url_rows=_url_rows(request),
        authentication_type=AUTHENTICATION_TYPE_LABELS[request.authentication_type or 0],
        authentication_info_url=request.authentication_info_url,
        api_key_parameter_name=request.api_key_parameter_name,
        official_producer=_yes_no(request.official_producer),
        official_feed=OFFICIAL_FEED_LABELS.get(request.official_feed or "", "Not specified"),
        license_url=request.license_url,
        empty_license_usage=request.empty_license_usage,
        update_frequency=request.update_frequency,
        unofficial_description=request.unofficial_description,
    )


def build_slack_blocks(
    request_id: str, request: CreateFeedRequest, github_issue_url: Optional[str], prefix: str = ""
) -> list[dict]:
    """Return the Slack Block Kit blocks announcing a new feed request.

    Rich text elements are shown literally by Slack, so user text needs no escaping.
    """
    header = _with_prefix(SLACK_HEADER, prefix) + (SLACK_OFFICIAL_SUFFIX if request.official_feed == "yes" else "")
    summary = (
        f"  A new feed request was submitted: {request.provider.strip()} "
        f"({DATA_TYPE_LABELS[request.data_type]}, {request.location.country_code.strip().upper()})"
    )
    links: list[dict] = []
    if github_issue_url:
        links += [
            {"type": "emoji", "name": "github-logo"},
            {"type": "link", "url": github_issue_url, "text": " View Issue ", "style": {"bold": True}},
        ]
    links.append({"type": "text", "text": f"  Request ID: {request_id}"})
    return [
        {"type": "header", "text": {"type": "plain_text", "text": header, "emoji": True}},
        {
            "type": "rich_text",
            "elements": [
                {
                    "type": "rich_text_section",
                    "elements": [{"type": "emoji", "name": "inbox_tray"}, {"type": "text", "text": summary}],
                }
            ],
        },
        {"type": "rich_text", "elements": [{"type": "rich_text_section", "elements": links}]},
    ]


def create_feed_request_issue(
    request_id: str, request: CreateFeedRequest, continent_name: Optional[str] = None
) -> Optional[str]:
    """Open the GitHub issue for a feed request and return its URL.

    Returns None without calling GitHub when notifications are disabled or no token is configured.

    :raises GithubIssueError: if GitHub is called and does not create the issue.
    """
    if not notifications_enabled():
        logging.info("Feed request notifications are disabled; no GitHub issue for feed request %s.", request_id)
        return None
    token = os.getenv(GITHUB_TOKEN_ENV)
    if not token:
        logging.warning("%s is not set; skipping the GitHub issue for feed request %s.", GITHUB_TOKEN_ENV, request_id)
        return None
    repo = os.getenv(GITHUB_REPO_ENV) or DEFAULT_GITHUB_REPO
    return create_github_issue(
        repo=repo,
        token=token,
        title=build_issue_title(request, title_prefix()),
        body=build_issue_body(request_id, request),
        labels=build_issue_labels(continent_name),
    )


def notify_feed_request_slack(request_id: str, request: CreateFeedRequest, github_issue_url: Optional[str]) -> bool:
    """Post the Slack message for a stored feed request. Never raises."""
    if not notifications_enabled():
        return False
    prefix = title_prefix()
    try:
        blocks = build_slack_blocks(request_id, request, github_issue_url, prefix)
    except Exception as error:  # A notification must never fail a stored request.
        logging.error("Could not build the Slack message for feed request %s: %s", request_id, error)
        return False
    return post_slack_webhook(
        os.getenv(SLACK_WEBHOOK_URL_ENV),
        blocks,
        text=_with_prefix(f"{SLACK_HEADER}: {request.provider.strip()}", prefix),
    )
