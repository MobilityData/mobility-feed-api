import uuid
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy.orm import Session

from feeds.impl.error_handling import raise_http_error, raise_http_validation_error
from feeds.impl.feed_request_notifications import create_feed_request_issue, notify_feed_request_slack
from feeds.impl.feed_request_validation import validate_feed_request
from feeds.impl.location_feeds import get_continent_name
from feeds_gen.apis.feed_requests_api_base import BaseFeedRequestsApi
from feeds_gen.models.create_feed_request import CreateFeedRequest
from feeds_gen.models.feed_request_created import FeedRequestCreated
from middleware.request_context import get_request_context
from shared.common.error_handling import (
    feed_request_body_missing,
    feed_request_github_issue_failed,
    feed_request_invalid,
    feed_request_store_failed,
    feed_request_update_not_supported,
)
from shared.common.github_issues import GithubIssueError
from shared.database.database import with_db_session
from shared.database_gen.sqlacodegen_models import FeedRequest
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
        """Store an add feed request, open its GitHub issue, then announce it on Slack."""
        user_id = require_user_id()
        user_email: Optional[str] = get_request_context().get("user_email")

        if create_feed_request is None:
            raise_http_validation_error(feed_request_body_missing)
        if create_feed_request.request_type != "add":
            raise_http_validation_error(feed_request_update_not_supported)
        errors = validate_feed_request(create_feed_request)
        if errors:
            raise_http_validation_error(feed_request_invalid.format("; ".join(errors)))

        created = self._store_feed_request(create_feed_request, user_id, user_email)
        # Only after the commit, so a rolled-back request is never announced.
        notify_feed_request_slack(created.id, create_feed_request, created.github_issue_url)
        return created

    @with_db_session
    def _store_feed_request(
        self,
        request: CreateFeedRequest,
        user_id: str,
        user_email: Optional[str],
        db_session: Session,
    ) -> FeedRequestCreated:
        """Insert the request and open its GitHub issue in one transaction.

        A GitHub failure raises before the commit, so the request is rolled back.
        """
        request_id = uuid.uuid4()
        created_at = datetime.now(timezone.utc)
        if request.location.country_code:
            request.location.country_code = request.location.country_code.strip().upper()
        feed_request = FeedRequest(
            id=request_id,
            request_type=request.request_type,
            status="pending",
            data_type=request.data_type,
            payload=request.to_dict(),
            user_id=user_id,
            user_email=user_email,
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
            continent_name = get_continent_name(db_session, request.location.country_code)
            github_issue_url = create_feed_request_issue(str(request_id), request, continent_name)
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

        self.logger.info("Stored feed request %s for user %s (issue: %s)", request_id, user_id, github_issue_url)
        return FeedRequestCreated(
            id=str(request_id),
            request_type=request.request_type,
            status="pending",
            github_issue_url=github_issue_url,
            created_at=created_at,
        )
