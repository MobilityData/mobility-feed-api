import uuid
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy.orm import Session

from feeds.impl.error_handling import raise_http_error, raise_http_validation_error
from feeds.impl.feed_request_notifications import (
    CurrentFeed,
    create_feed_request_issue,
    notify_feed_request_slack,
)
from feeds.impl.feed_request_validation import validate_feed_request
from feeds_gen.apis.feed_requests_api_base import BaseFeedRequestsApi
from feeds_gen.models.create_feed_request import CreateFeedRequest
from feeds_gen.models.feed_request_created import FeedRequestCreated
from middleware.request_context import get_request_context
from shared.common.error_handling import (
    feed_request_body_missing,
    feed_request_feed_not_found,
    feed_request_github_issue_failed,
    feed_request_invalid,
    feed_request_store_failed,
)
from shared.common.github_issues import GithubIssueError
from shared.database.database import with_db_session
from shared.database_gen.sqlacodegen_models import Feed, FeedRequest, Gtfsrealtimefeed
from user_service.impl.identity import require_user_id
from utils.logger import get_logger


class FeedRequestsApiImpl(BaseFeedRequestsApi):
    """Implementation of the feed requests API.

    A feed request is stored as ``pending`` and changes no feed; it is reviewed in the
    operations API. Each request opens a GitHub issue and posts a Slack message.
    """

    def __init__(self) -> None:
        self.logger = get_logger(FeedRequestsApiImpl.__name__)

    def create_feed_request(self, create_feed_request: CreateFeedRequest) -> FeedRequestCreated:
        """Store an add or update feed request, open its GitHub issue, then announce it on Slack."""
        user_id = require_user_id()
        user_email: Optional[str] = get_request_context().get("user_email")

        if create_feed_request is None:
            raise_http_validation_error(feed_request_body_missing)
        errors = validate_feed_request(create_feed_request)
        if errors:
            raise_http_validation_error(feed_request_invalid.format("; ".join(errors)))

        current: Optional[CurrentFeed] = None
        if create_feed_request.request_type == "update":
            current = self._get_current_feed(
                create_feed_request.current_stable_id.strip(), create_feed_request.data_type
            )

        created = self._store_feed_request(create_feed_request, user_id, user_email, current)
        # Only after the commit, so a rolled-back request is never announced.
        notify_feed_request_slack(created.id, create_feed_request, created.github_issue_url, current)
        return created

    @with_db_session
    def _get_current_feed(self, stable_id: str, data_type: str, db_session: Session) -> CurrentFeed:
        """Return the published feed of type ``data_type`` that an update request targets.

        ``data_type`` is ``gtfs`` or ``gtfs_rt`` (the schema enum), so a GBFS feed is never matched.
        Raises 404 when there is no such feed, including when the feed exists with another data type.
        """
        feed: Optional[Feed] = (
            db_session.query(Feed)
            .filter(
                Feed.stable_id == stable_id,
                Feed.operational_status == "published",
                Feed.data_type == data_type,
            )
            .one_or_none()
        )
        if feed is None:
            raise_http_error(404, feed_request_feed_not_found.format(data_type, stable_id))

        entity_types: tuple[str, ...] = ()
        if feed.data_type == "gtfs_rt":
            realtime_feed = db_session.get(Gtfsrealtimefeed, feed.id)
            if realtime_feed is not None:
                entity_types = tuple(sorted(entity_type.name for entity_type in realtime_feed.entitytypes))
        location = feed.locations[0] if feed.locations else None
        return CurrentFeed(
            stable_id=feed.stable_id,
            data_type=feed.data_type,
            provider=feed.provider,
            producer_url=feed.producer_url,
            entity_types=entity_types,
            country_code=location.country_code if location else None,
            subdivision_name=location.subdivision_name if location else None,
            municipality=location.municipality if location else None,
        )

    @with_db_session
    def _store_feed_request(
        self,
        request: CreateFeedRequest,
        user_id: str,
        user_email: Optional[str],
        current: Optional[CurrentFeed],
        db_session: Session,
    ) -> FeedRequestCreated:
        """Insert the request and open its GitHub issue in one transaction.

        ``current`` is the targeted feed of an update request, and is None for an add request.
        A GitHub failure raises before the commit, so the request is rolled back.
        """
        request_id = uuid.uuid4()
        created_at = datetime.now(timezone.utc)
        if request.location is not None and request.location.country_code:
            request.location.country_code = request.location.country_code.strip().upper()
        if request.current_stable_id:
            request.current_stable_id = request.current_stable_id.strip()
        feed_request = FeedRequest(
            id=request_id,
            request_type=request.request_type,
            status="pending",
            data_type=request.data_type,
            payload=request.to_dict(),
            user_id=user_id,
            user_email=user_email,
            current_stable_id=current.stable_id if current else None,
            created_at=created_at,
            updated_at=created_at,
        )
        try:
            db_session.add(feed_request)
            db_session.flush()
        except Exception as error:
            self.logger.error("Could not insert feed request %s: %s", request_id, error)
            raise_http_error(500, feed_request_store_failed)

        try:
            github_issue_url = create_feed_request_issue(str(request_id), request, current)
        except GithubIssueError as error:
            self.logger.error("Could not create the GitHub issue for feed request %s: %s", request_id, error)
            raise_http_error(502, feed_request_github_issue_failed)
        feed_request.github_issue_url = github_issue_url

        try:
            db_session.commit()
        except Exception as error:
            # The issue exists but the request does not: log the URL so the issue can be closed.
            self.logger.error(
                "Could not commit feed request %s; its GitHub issue %s is orphaned: %s",
                request_id,
                github_issue_url,
                error,
            )
            raise_http_error(500, feed_request_store_failed)

        self.logger.info(
            "Stored %s feed request %s for user %s (feed: %s, issue: %s)",
            request.request_type,
            request_id,
            user_id,
            current.stable_id if current else None,
            github_issue_url,
        )
        return FeedRequestCreated(
            id=str(request_id),
            request_type=request.request_type,
            status="pending",
            github_issue_url=github_issue_url,
            created_at=created_at,
        )
