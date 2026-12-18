"""Create GitHub issue and send Slack message for feed requests."""

import logging
import os
from dataclasses import dataclass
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
UPDATE_ISSUE_TITLE: Final[str] = "Feed Update"
SLACK_HEADER: Final[str] = "New Feed Added"
UPDATE_SLACK_HEADER: Final[str] = "Feed Update Requested"
FEED_PAGE_URL: Final[str] = "https://mobilitydatabase.org/feeds/{data_type}/{stable_id}"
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
# The GTFS Realtime entity type stored on a feed for each realtime URL field.
REALTIME_ENTITY_TYPES: Final[dict[str, str]] = {
    "trip_updates_url": "tu",
    "vehicle_positions_url": "vp",
    "service_alerts_url": "sa",
}


@dataclass(frozen=True)
class CurrentFeed:
    """The values of the feed an update request targets, as stored when the request was made."""

    stable_id: str
    data_type: str
    provider: Optional[str] = None
    producer_url: Optional[str] = None
    entity_types: tuple[str, ...] = ()
    country_code: Optional[str] = None
    subdivision_name: Optional[str] = None
    municipality: Optional[str] = None

    @property
    def page_url(self) -> str:
        return FEED_PAGE_URL.format(data_type=self.data_type, stable_id=self.stable_id)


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


def build_update_issue_title(request: CreateFeedRequest, current: CurrentFeed) -> str:
    provider = request.provider or current.provider or ""
    title = f"{UPDATE_ISSUE_TITLE}: {_text(provider)} ({current.stable_id})"
    if request.official_feed == "yes":
        title += " - Official Feed"
    return title


def build_issue_labels(request: CreateFeedRequest, current: Optional[CurrentFeed] = None) -> list[str]:
    labels = [FEED_SUBMISSION_LABEL]
    if request.location is not None:
        country_code = request.location.country_code
    else:
        country_code = current.country_code if current else None
    continent = get_continent_name(country_code) if country_code else None
    if continent:
        labels.append(continent.lower())
    return labels


def _location_name(request: CreateFeedRequest) -> str:
    location = request.location
    parts = [location.country_code.strip().upper(), location.subdivision_name, location.municipality]
    return ", ".join(_text(part) for part in parts if part)


def _current_location_name(current: CurrentFeed) -> str:
    parts = [current.country_code, current.subdivision_name, current.municipality]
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


def _update_url_rows(request: CreateFeedRequest, current: CurrentFeed) -> list[tuple[str, Optional[str], str]]:
    """Return (label, current URL, updated URL) for each URL the update changes."""
    if request.data_type == "gtfs":
        if not request.producer_url:
            return []
        return [(DATA_TYPE_LABELS["gtfs"], current.producer_url, request.producer_url)]
    realtime = request.realtime
    if realtime is None:
        return []
    rows = []
    for field, label in REALTIME_URL_LABELS:
        updated = getattr(realtime, field)
        if not updated:
            continue
        # A realtime feed stores one URL; it is the current URL of the entity types the feed serves.
        entity_type = REALTIME_ENTITY_TYPES.get(field)
        current_url = current.producer_url if entity_type in current.entity_types else None
        rows.append((label, current_url, updated))
    return rows


def build_update_issue_body(request_id: str, request: CreateFeedRequest, current: CurrentFeed) -> str:
    """Return the markdown body of the GitHub issue for an update feed request.

    Only the fields the request changes are listed. Contact emails are left out on purpose:
    the issue is public.
    """
    provider = request.provider or current.provider or ""
    location = _location_name(request) if request.location is not None else _current_location_name(current)
    lines = [
        f"# Agency name/Transit Provider: {_text(provider)}",
        "",
        "### Location",
        location,
        "",
        "## Details",
        "",
        "#### Data type",
        request.data_type,
        "",
        "#### Issue type",
        "Feed update",
        "",
        "#### Feed",
        f"[{current.stable_id}]({current.page_url})",
    ]
    if request.name:
        lines += ["", "#### Name", _text(request.name)]

    url_rows = _update_url_rows(request, current)
    # The submitter's view of the current URL only matters to a reviewer when it differs from ours.
    reported_url = request.current_feed_url.strip() if request.current_feed_url else None
    show_reported_url = bool(reported_url) and reported_url != (current.producer_url or "").strip()
    if url_rows or show_reported_url:
        lines += ["", "## URLs"]
    if url_rows:
        lines += ["| Feed | Current URL | Updated URL |", "|---|---|---|"]
        lines += [f"| {label} | {_cell(old)} | {_cell(new)} |" for label, old, new in url_rows]
    if show_reported_url:
        if url_rows:
            lines.append("")
        lines += ["#### Current URL reported by the submitter", _text(reported_url)]

    if request.authentication_type is not None or request.authentication_info_url or request.api_key_parameter_name:
        lines += ["", "## Authentication"]
        if request.authentication_type is not None:
            lines += ["#### Authentication type", AUTHENTICATION_TYPE_LABELS[request.authentication_type]]
        if request.authentication_info_url:
            lines += [
                "",
                "#### Link to how to sign up for authentication credentials (API KEY)",
                _text(request.authentication_info_url),
            ]
        if request.api_key_parameter_name:
            lines += ["", "#### HTTP header or API key parameter name", _text(request.api_key_parameter_name)]

    details = []
    if request.provider:
        details.append(f"- Transit provider: {_text(request.provider)}")
    if request.location is not None:
        details.append(f"- Location: {_location_name(request)}")
    if request.official_feed:
        details.append(f"- Official feed: {OFFICIAL_FEED_LABELS.get(request.official_feed, 'Not specified')}")
    if request.license_url:
        details.append(f"- License: {_text(request.license_url)}")
    if request.empty_license_usage:
        details.append(f"- Usage without a license: {_text(request.empty_license_usage)}")
    if request.update_frequency:
        details.append(f"- Update frequency: {_text(request.update_frequency)}")
    if request.data_producer_email:
        details.append("- Data producer email: changed (see the feed request)")
    if details:
        lines += ["", "## Requested changes", *details]

    lines += ["", "## View more details", f"Feed request ID: `{request_id}`", ""]
    return "\n".join(lines)


def build_slack_blocks(
    request_id: str,
    request: CreateFeedRequest,
    github_issue_url: Optional[str],
    current: Optional[CurrentFeed] = None,
) -> list[dict]:
    """Return the Slack Block Kit blocks announcing a new feed request.

    ``current`` is the targeted feed for an update request. Rich text elements are shown
    literally by Slack, so user text needs no escaping.
    """
    official_suffix = SLACK_OFFICIAL_SUFFIX if request.official_feed == "yes" else ""
    if current is not None:
        header = UPDATE_SLACK_HEADER + official_suffix
        provider = (request.provider or current.provider or "").strip()
        summary = (
            f"  An update was requested for feed {current.stable_id}: {provider} "
            f"({DATA_TYPE_LABELS[request.data_type]})"
        )
    else:
        header = SLACK_HEADER + official_suffix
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
    request_id: str, request: CreateFeedRequest, current: Optional[CurrentFeed] = None
) -> Optional[str]:
    """Open the GitHub issue for a feed request and return its URL.

    ``current`` is the targeted feed for an update request, and selects the update issue format.
    Returns None without calling GitHub when no token is configured.

    :raises GithubIssueError: if a token is configured and GitHub does not create the issue.
    """
    token = os.getenv(GITHUB_TOKEN_ENV)
    if not token:
        logging.warning("%s is not set; skipping the GitHub issue for feed request %s.", GITHUB_TOKEN_ENV, request_id)
        return None
    repo = os.getenv(GITHUB_REPO_ENV) or DEFAULT_GITHUB_REPO
    if current is not None:
        title = build_update_issue_title(request, current)
        body = build_update_issue_body(request_id, request, current)
    else:
        title = build_issue_title(request)
        body = build_issue_body(request_id, request)
    return create_github_issue(
        repo=repo,
        token=token,
        title=title,
        body=body,
        labels=build_issue_labels(request, current),
    )


def notify_feed_request_slack(
    request_id: str,
    request: CreateFeedRequest,
    github_issue_url: Optional[str],
    current: Optional[CurrentFeed] = None,
) -> bool:
    """Post the Slack message for a stored feed request. Never raises."""
    try:
        blocks = build_slack_blocks(request_id, request, github_issue_url, current)
    except Exception as error:  # A notification must never fail a stored request.
        logging.error("Could not build the Slack message for feed request %s: %s", request_id, error)
        return False
    if current is not None:
        text = f"{UPDATE_SLACK_HEADER}: {current.stable_id}"
    else:
        text = f"{SLACK_HEADER}: {request.provider.strip()}"
    return post_slack_webhook(os.getenv(SLACK_WEBHOOK_URL_ENV), blocks, text=text)
