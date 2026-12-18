"""Create GitHub issue and send Slack message for feed requests.
"""

import logging
import os
from typing import Final, Optional

from feeds_gen.models.create_feed_request import CreateFeedRequest
from shared.common.continents import get_continent_name
from shared.common.github_issues import create_github_issue
from shared.common.slack import post_slack_webhook

GITHUB_TOKEN_ENV: Final[str] = "FEED_REQUEST_GITHUB_TOKEN"
GITHUB_REPO_ENV: Final[str] = "FEED_REQUEST_GITHUB_REPO"
SLACK_WEBHOOK_URL_ENV: Final[str] = "FEED_REQUEST_SLACK_WEBHOOK_URL"
DEFAULT_GITHUB_REPO: Final[str] = "MobilityData/mobility-database-catalogs"

FEED_SUBMISSION_LABEL: Final[str] = "feed submission"
ISSUE_TITLE: Final[str] = "New Feed Added"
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
    return " ".join(value.split()).replace("@", "@​")


def _cell(value: Optional[str]) -> str:
    """Make a URL safe to put in a markdown table cell."""
    if not value:
        return "—"
    return " ".join(value.split()).replace("|", "\\|")


def _yes_no(value: Optional[bool]) -> str:
    if value is None:
        return "Not specified"
    return "Yes" if value else "No"


def build_issue_title(request: CreateFeedRequest) -> str:
    title = f"{ISSUE_TITLE}: {_text(request.provider)}"
    if request.official_feed == "yes":
        title += " - Official Feed"
    return title


def build_issue_labels(request: CreateFeedRequest) -> list[str]:
    labels = [FEED_SUBMISSION_LABEL]
    continent = get_continent_name(request.location.country_code)
    if continent:
        labels.append(continent.lower())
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

    Contact emails are left out on purpose: the issue is public.
    """
    lines = [
        f"# Agency name/Transit Provider: {_text(request.provider)}",
        "",
        "### Location",
        _location_name(request),
        "",
        "## Details",
        "",
        "#### Data type",
        request.data_type,
        "",
        "#### Issue type",
        "New feed",
    ]
    if request.name:
        lines += ["", "#### Name", _text(request.name)]

    lines += ["", "## URLs", "| Feed | URL |", "|---|---|"]
    lines += [f"| {label} | {_cell(url)} |" for label, url in _url_rows(request)]

    authentication_type = request.authentication_type or 0
    lines += ["", "## Authentication", "#### Authentication type", AUTHENTICATION_TYPE_LABELS[authentication_type]]
    if request.authentication_info_url:
        lines += [
            "",
            "#### Link to how to sign up for authentication credentials (API KEY)",
            _text(request.authentication_info_url),
        ]
    if request.api_key_parameter_name:
        lines += ["", "#### HTTP header or API key parameter name", _text(request.api_key_parameter_name)]

    lines += [
        "",
        "## Additional details",
        f"- Official producer: {_yes_no(request.official_producer)}",
        f"- Official feed: {OFFICIAL_FEED_LABELS.get(request.official_feed or '', 'Not specified')}",
        f"- License: {_text(request.license_url) or 'Not specified'}",
    ]
    if request.empty_license_usage:
        lines.append(f"- Usage without a license: {_text(request.empty_license_usage)}")
    if request.update_frequency:
        lines.append(f"- Update frequency: {_text(request.update_frequency)}")
    if request.unofficial_description:
        lines.append(f"- Unofficial feed description: {_text(request.unofficial_description)}")

    lines += ["", "## View more details", f"Feed request ID: `{request_id}`", ""]
    return "\n".join(lines)


def build_slack_blocks(request_id: str, request: CreateFeedRequest, github_issue_url: Optional[str]) -> list[dict]:
    """Return the Slack Block Kit blocks announcing a new feed request.

    Rich text elements are shown literally by Slack, so user text needs no escaping.
    """
    header = SLACK_HEADER + (SLACK_OFFICIAL_SUFFIX if request.official_feed == "yes" else "")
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


def create_feed_request_issue(request_id: str, request: CreateFeedRequest) -> Optional[str]:
    """Open the GitHub issue for a feed request and return its URL.

    Returns None without calling GitHub when no token is configured.

    :raises GithubIssueError: if a token is configured and GitHub does not create the issue.
    """
    token = os.getenv(GITHUB_TOKEN_ENV)
    if not token:
        logging.warning("%s is not set; skipping the GitHub issue for feed request %s.", GITHUB_TOKEN_ENV, request_id)
        return None
    repo = os.getenv(GITHUB_REPO_ENV) or DEFAULT_GITHUB_REPO
    return create_github_issue(
        repo=repo,
        token=token,
        title=build_issue_title(request),
        body=build_issue_body(request_id, request),
        labels=build_issue_labels(request),
    )


def notify_feed_request_slack(request_id: str, request: CreateFeedRequest, github_issue_url: Optional[str]) -> bool:
    """Post the Slack message for a stored feed request. Never raises."""
    try:
        blocks = build_slack_blocks(request_id, request, github_issue_url)
    except Exception as error:  # A notification must never fail a stored request.
        logging.error("Could not build the Slack message for feed request %s: %s", request_id, error)
        return False
    return post_slack_webhook(
        os.getenv(SLACK_WEBHOOK_URL_ENV),
        blocks,
        text=f"{SLACK_HEADER}: {request.provider.strip()}",
    )
