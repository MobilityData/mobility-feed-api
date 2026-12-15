import unittest
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

from fastapi import HTTPException
from pydantic import ValidationError

from middleware.request_context import _request_context
from shared.db_models.app_user_impl import AppUserImpl
from shared.users_database_gen.sqlacodegen_models import (
    AppUser,
    FeatureFlag,
    NotificationSubscription,
    UserFeatureFlag,
)
import user_service.impl.subscription_helpers as helpers
from user_service.impl.users_api_impl import UsersApiImpl
from user_service_gen.models.create_notification_subscription_request import CreateNotificationSubscriptionRequest
from user_service_gen.models.update_notification_subscription_request import UpdateNotificationSubscriptionRequest

FIXED_NOW = datetime(2024, 1, 15, 12, 0, 0, tzinfo=timezone.utc)


def _make_user(announcements_active=None, **kwargs) -> AppUser:
    """``announcements_active`` adds an api.announcements subscription with that state (None: no subscription)."""
    defaults = dict(
        id="uid-123",
        email="user@example.com",
        full_name="Jane Doe",
        created_at=FIXED_NOW,
        updated_at=FIXED_NOW,
    )
    defaults.update(kwargs)
    user = AppUser(**{k: v for k, v in defaults.items() if k != "feature_flags"})
    user.user_feature_flags = defaults.get("feature_flags", [])
    if announcements_active is not None:
        user.notification_subscriptions = [
            NotificationSubscription(
                id="sub-ann",
                notification_type_id=helpers.ANNOUNCEMENTS_NOTIFICATION_TYPE_ID,
                active=announcements_active,
            )
        ]
    return user


def _mock_query_first(session, return_value, flags=None):
    """Dispatch session.query per model.

    AppUser query → .options().filter_by().first() returns `return_value`.
    FeatureFlag query → .order_by().all() returns `flags` (default []).
    """
    flags = flags if flags is not None else []
    user_q = MagicMock()
    user_q.options.return_value = user_q
    user_q.filter_by.return_value = user_q
    user_q.first.return_value = return_value

    flags_q = MagicMock()
    flags_q.filter.return_value = flags_q
    flags_q.order_by.return_value = flags_q
    flags_q.all.return_value = flags

    session.query.side_effect = lambda model: (flags_q if model is FeatureFlag else user_q)
    return user_q


def _set_context(user_id="uid-123", user_email="user@example.com", is_guest=False):
    _request_context.set({"user_id": user_id, "user_email": user_email, "is_guest": is_guest})


class TestGetUserMe(unittest.TestCase):
    def setUp(self):
        self.api = UsersApiImpl()
        self.mock_session = MagicMock()
        # The get_user hook calls the real apply_invited_email_grants against db_session
        # unless patched; on a plain MagicMock session that raises (not a query, so
        # _mock_query_first's dispatch doesn't cover it) and would be silently swallowed by
        # the hook's own broad except. Patch it explicitly so these tests exercise get_user's
        # own logic deterministically, not the exception-swallowing path.
        patcher = patch("user_service.impl.users_api_impl.apply_invited_email_grants", return_value=[])
        self.mock_apply_invited_email_grants = patcher.start()
        self.addCleanup(patcher.stop)

    def test_returns_existing_user(self):
        user = _make_user()
        _mock_query_first(self.mock_session, user)
        _set_context()

        result = self.api.get_user(db_session=self.mock_session)

        self.mock_session.add.assert_not_called()
        self.assertEqual(result.id, "uid-123")
        self.assertEqual(result.email, "user@example.com")
        self.assertEqual(result.full_name, "Jane Doe")
        self.assertFalse(result.is_registered_to_receive_api_announcements)
        # The claim hook only fires on account creation (see test_upserts_new_user_on_first_call)
        # - an existing user's invite, if any, was already granted immediately at CSV-import
        # time, so there is nothing left to check here on every call.
        self.mock_apply_invited_email_grants.assert_not_called()

    def test_claim_failure_on_creation_does_not_break_get_user(self):
        _mock_query_first(self.mock_session, None)
        _set_context()
        self.mock_apply_invited_email_grants.side_effect = RuntimeError("boom")

        result = self.api.get_user(db_session=self.mock_session)

        self.assertEqual(result.id, "uid-123")

    def test_upserts_new_user_on_first_call(self):
        _mock_query_first(self.mock_session, None)
        _set_context()

        result = self.api.get_user(db_session=self.mock_session)

        self.mock_session.add.assert_called_once()
        self.mock_session.flush.assert_called_once()
        added_user: AppUser = self.mock_session.add.call_args[0][0]
        self.assertEqual(added_user.id, "uid-123")
        self.assertEqual(added_user.email, "user@example.com")
        self.assertEqual(result.id, "uid-123")
        # The claim hook only fires here, on account creation.
        self.mock_apply_invited_email_grants.assert_called_once_with("uid-123", "user@example.com", self.mock_session)

    def test_raises_401_when_user_id_missing(self):
        _request_context.set({"user_id": None, "user_email": "user@example.com"})

        with self.assertRaises(HTTPException) as ctx:
            self.api.get_user(db_session=self.mock_session)

        self.assertEqual(ctx.exception.status_code, 401)

    def test_raises_401_when_context_empty(self):
        _request_context.set({})

        with self.assertRaises(HTTPException) as ctx:
            self.api.get_user(db_session=self.mock_session)

        self.assertEqual(ctx.exception.status_code, 401)

    def test_guest(self):
        _set_context(is_guest=True, user_id="uid-123")

        result = self.api.get_user(db_session=self.mock_session)

        self.mock_session.get.assert_not_called()
        self.mock_session.add.assert_not_called()
        self.assertEqual(result.id, "uid-123")

    def test_returns_active_flags_with_resolved_values(self):
        flag = FeatureFlag(
            id="beta_editor",
            name="Beta Editor",
            value_type="boolean",
            default_value=False,
            disabled=False,
            created_at=FIXED_NOW,
        )
        user = _make_user()
        _mock_query_first(self.mock_session, user, flags=[flag])
        _set_context()

        result = self.api.get_user(db_session=self.mock_session)

        self.assertEqual([f.id for f in result.features], ["beta_editor"])
        self.assertEqual(result.features[0].value, False)

    def test_disabled_flags_filtered_out_of_query(self):
        user = _make_user()
        _mock_query_first(self.mock_session, user, flags=[])
        _set_context()

        self.api.get_user(db_session=self.mock_session)

        # The user-facing query must exclude disabled flags.
        flags_q = self.mock_session.query(FeatureFlag)
        flags_q.filter.assert_called()


class TestUpdateUserMe(unittest.TestCase):
    def setUp(self):
        self.api = UsersApiImpl()
        self.mock_session = MagicMock()

    def _make_request(self, **kwargs):
        from user_service_gen.models.update_user_request import UpdateUserRequest

        return UpdateUserRequest(**kwargs)

    def test_updates_full_name(self):
        user = _make_user(full_name="Old Name")
        _mock_query_first(self.mock_session, user)
        _set_context()

        req = self._make_request(full_name="New Name")
        result = self.api.update_user(req, db_session=self.mock_session)

        self.assertEqual(user.full_name, "New Name")
        self.mock_session.flush.assert_called_once()
        self.assertEqual(result.full_name, "New Name")

    def test_opt_in_creates_subscription_and_syncs_brevo(self):
        """Flipping the flag false→true creates the announcements subscription and
        writes the contact to Brevo (the disconnect this fix closes)."""
        user = _make_user()
        user_q = _mock_query_first(self.mock_session, user)
        user_q.filter.return_value.one_or_none.return_value = None  # no existing sub
        _set_context()

        req = self._make_request(is_registered_to_receive_api_announcements=True)
        with patch.object(helpers, "add_contact_to_list") as add, patch.object(
            helpers, "get_announcements_list_id", return_value=42
        ):
            result = self.api.update_user(req, db_session=self.mock_session)

        self.assertTrue(result.is_registered_to_receive_api_announcements)
        add.assert_called_once()  # Brevo write-back happened
        self.assertEqual(add.call_args[0][:2], ("user@example.com", 42))
        # An explicit opt-in clears a previous Brevo unsubscribe.
        self.assertTrue(add.call_args.kwargs["resubscribe"])
        self.mock_session.add.assert_called_once()  # subscription row created
        sub = self.mock_session.add.call_args[0][0]
        self.assertIs(sub.user, user)
        self.assertTrue(sub.active)

    def test_opt_in_reactivates_disabled_subscription(self):
        user = _make_user(announcements_active=False)
        existing_sub = user.notification_subscriptions[0]
        user_q = _mock_query_first(self.mock_session, user)
        user_q.filter.return_value.one_or_none.return_value = existing_sub
        _set_context()

        req = self._make_request(is_registered_to_receive_api_announcements=True)
        with patch.object(helpers, "add_contact_to_list") as add, patch.object(
            helpers, "get_announcements_list_id", return_value=42
        ):
            result = self.api.update_user(req, db_session=self.mock_session)

        add.assert_called_once()
        self.mock_session.add.assert_not_called()
        self.assertTrue(existing_sub.active)
        self.assertTrue(result.is_registered_to_receive_api_announcements)

    def test_opt_out_deactivates_subscription_and_removes_from_brevo(self):
        """Flipping the flag true→false removes the contact from Brevo and
        disables the subscription."""
        user = _make_user(announcements_active=True)
        existing_sub = user.notification_subscriptions[0]
        user_q = _mock_query_first(self.mock_session, user)
        user_q.filter.return_value.one_or_none.return_value = existing_sub
        _set_context()

        req = self._make_request(is_registered_to_receive_api_announcements=False)
        with patch.object(helpers, "remove_contact_from_list") as rem, patch.object(
            helpers, "get_announcements_list_id", return_value=42
        ):
            result = self.api.update_user(req, db_session=self.mock_session)

        rem.assert_called_once_with("user@example.com", 42)
        self.assertFalse(existing_sub.active)
        self.assertFalse(result.is_registered_to_receive_api_announcements)

    def test_flag_unchanged_does_not_touch_brevo(self):
        """Re-sending the same flag value (or updating other fields) makes no
        Brevo call."""
        user = _make_user(announcements_active=True)
        _mock_query_first(self.mock_session, user)
        _set_context()

        req = self._make_request(is_registered_to_receive_api_announcements=True)
        with patch.object(helpers, "add_contact_to_list") as add, patch.object(
            helpers, "remove_contact_from_list"
        ) as rem:
            self.api.update_user(req, db_session=self.mock_session)

        add.assert_not_called()
        rem.assert_not_called()

    def test_opt_in_brevo_failure_raises_502(self):
        """A Brevo failure while flipping the flag surfaces as 502 (and, in real
        DB use, rolls the whole update back)."""
        import sib_api_v3_sdk

        user = _make_user()
        user_q = _mock_query_first(self.mock_session, user)
        user_q.filter.return_value.one_or_none.return_value = None
        _set_context()

        req = self._make_request(is_registered_to_receive_api_announcements=True)
        with patch.object(
            helpers, "add_contact_to_list", side_effect=sib_api_v3_sdk.rest.ApiException(status=500)
        ), patch.object(helpers, "get_announcements_list_id", return_value=42):
            with self.assertRaises(HTTPException) as ctx:
                self.api.update_user(req, db_session=self.mock_session)

        self.assertEqual(ctx.exception.status_code, 502)

    def test_partial_update_leaves_other_fields_unchanged(self):
        user = _make_user(full_name="Unchanged", announcements_active=True)
        _mock_query_first(self.mock_session, user)
        _set_context()

        req = self._make_request(full_name="Updated")
        result = self.api.update_user(req, db_session=self.mock_session)

        self.assertTrue(user.notification_subscriptions[0].active)
        self.assertTrue(result.is_registered_to_receive_api_announcements)

    def test_raises_404_when_user_not_found(self):
        _mock_query_first(self.mock_session, None)
        _set_context()

        req = self._make_request(full_name="Ghost")
        with self.assertRaises(HTTPException) as ctx:
            self.api.update_user(req, db_session=self.mock_session)

        self.assertEqual(ctx.exception.status_code, 404)

    def test_raises_401_when_user_id_missing(self):
        _request_context.set({"user_id": None, "user_email": "x@x.com"})

        req = self._make_request(full_name="X")
        with self.assertRaises(HTTPException) as ctx:
            self.api.update_user(req, db_session=self.mock_session)

        self.assertEqual(ctx.exception.status_code, 401)

    def test_guest_raises_403_on_update(self):
        _set_context(is_guest=True)

        req = self._make_request(full_name="Guest")
        with self.assertRaises(HTTPException) as ctx:
            self.api.update_user(req, db_session=self.mock_session)

        self.assertEqual(ctx.exception.status_code, 403)
        self.mock_session.query.assert_not_called()


class TestSyncUserAnnouncements(unittest.TestCase):
    def setUp(self):
        self.api = UsersApiImpl()
        self.mock_session = MagicMock()
        _set_context()

    def _sync(self, user, brevo_status=None, side_effect=None):
        _mock_query_first(self.mock_session, user)
        with patch.object(helpers, "get_announcements_list_id", return_value=42), patch.object(
            helpers,
            "get_contact_subscription_status",
            return_value=brevo_status,
            side_effect=side_effect,
        ) as status:
            result = self.api.sync_user_announcements(db_session=self.mock_session)
        return result, status

    def test_turns_off_when_unsubscribed_in_brevo(self):
        user = _make_user(announcements_active=True)

        result, status = self._sync(user, helpers.BrevoSubscriptionStatus.UNSUBSCRIBED)

        status.assert_called_once_with("user@example.com", 42)
        self.assertFalse(user.notification_subscriptions[0].active)
        self.assertFalse(result.is_registered_to_receive_api_announcements)
        self.mock_session.flush.assert_called_once()

    def test_leaves_a_subscribed_contact_on(self):
        user = _make_user(announcements_active=True)

        result, _ = self._sync(user, helpers.BrevoSubscriptionStatus.SUBSCRIBED)

        self.assertTrue(user.notification_subscriptions[0].active)
        self.assertTrue(result.is_registered_to_receive_api_announcements)
        self.mock_session.flush.assert_not_called()

    def test_leaves_a_contact_not_found_on(self):
        user = _make_user(announcements_active=True)

        result, _ = self._sync(user, helpers.BrevoSubscriptionStatus.NOT_FOUND)

        self.assertTrue(result.is_registered_to_receive_api_announcements)

    def test_never_turns_on_and_skips_brevo_when_already_off(self):
        user = _make_user(announcements_active=False)

        result, status = self._sync(user, helpers.BrevoSubscriptionStatus.SUBSCRIBED)

        status.assert_not_called()
        self.assertFalse(result.is_registered_to_receive_api_announcements)

    def test_brevo_failure_is_a_502(self):
        user = _make_user(announcements_active=True)

        with self.assertRaises(HTTPException) as ctx:
            self._sync(user, side_effect=RuntimeError("BREVO_API_KEY environment variable is not set"))

        self.assertEqual(ctx.exception.status_code, 502)
        self.assertTrue(user.notification_subscriptions[0].active)

    def test_unknown_user_is_a_404(self):
        with self.assertRaises(HTTPException) as ctx:
            self._sync(None)

        self.assertEqual(ctx.exception.status_code, 404)

    def test_guest_is_a_403(self):
        _set_context(is_guest=True)

        with self.assertRaises(HTTPException) as ctx:
            self._sync(_make_user(announcements_active=True))

        self.assertEqual(ctx.exception.status_code, 403)


class TestSubscriptions(unittest.TestCase):
    def setUp(self):
        self.api = UsersApiImpl()
        self.mock_session = MagicMock()
        _set_context()
        # These tests exercise create/update logic, not the feature-flag gate; enable it.
        gate_patcher = patch.object(UsersApiImpl, "_require_notifications_enabled", return_value=None)
        gate_patcher.start()
        self.addCleanup(gate_patcher.stop)
        # Feed existence is checked against the (separate) feeds DB; treat all feeds as valid here.
        feed_patcher = patch("user_service.impl.users_api_impl.find_unknown_feed_ids", return_value=[])
        feed_patcher.start()
        self.addCleanup(feed_patcher.stop)
        # Feed metadata is resolved from the feeds DB; default to none resolved in these tests.
        meta_patcher = patch("user_service.impl.users_api_impl.resolve_feed_metadata", return_value={})
        meta_patcher.start()
        self.addCleanup(meta_patcher.stop)
        # Opting in to a notification clears the user's Brevo transactional block; never call Brevo.
        unblock_patcher = patch("user_service.impl.users_api_impl.clear_transactional_block")
        self.clear_block = unblock_patcher.start()
        self.addCleanup(unblock_patcher.stop)

    def _make_sub(self, **kwargs):
        from shared.users_database_gen.sqlacodegen_models import NotificationSubscription as Orm

        defaults = dict(
            id="sub-1",
            user_id="uid-123",
            notification_type_id="feed.published",
            active=True,
            created_at=FIXED_NOW,
            # NOT NULL with DB defaults: a real row always carries them, but server_default
            # only fires on INSERT, not on a hand-built object.
            cadence="weekly",
            digest=True,
        )
        defaults.update(kwargs)
        return Orm(**defaults)

    # ── list ──
    def test_get_user_subscriptions_returns_user_subs(self):
        sub = self._make_sub()
        query = self.mock_session.query.return_value
        # The list query eager-loads feeds via .options(selectinload(...)).
        query.options.return_value.filter.return_value.order_by.return_value.all.return_value = [sub]

        result = self.api.get_user_subscriptions(db_session=self.mock_session)

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].id, "sub-1")
        self.assertEqual(result[0].notification_id, "feed.published")
        # A non feed-scoped subscription reports no feeds.
        self.assertIsNone(result[0].feeds)

    def test_get_user_subscriptions_guest_403(self):
        _set_context(is_guest=True)
        with self.assertRaises(HTTPException) as ctx:
            self.api.get_user_subscriptions(db_session=self.mock_session)
        self.assertEqual(ctx.exception.status_code, 403)

    # ── create ──
    def test_create_unknown_type_400(self):
        self.mock_session.get.return_value = None  # NotificationType lookup
        with self.assertRaises(HTTPException) as ctx:
            self.api.create_user_subscription(
                CreateNotificationSubscriptionRequest(notification_id="nope"), db_session=self.mock_session
            )
        self.assertEqual(ctx.exception.status_code, 400)

    def test_create_non_announcement_no_brevo(self):
        from shared.users_database_gen.sqlacodegen_models import NotificationType

        self.mock_session.get.side_effect = lambda model, key: (
            NotificationType(id="feed.published") if model is NotificationType else _make_user()
        )
        self.mock_session.query.return_value.filter.return_value.one_or_none.return_value = None

        with patch.object(helpers, "add_contact_to_list") as add:
            result = self.api.create_user_subscription(
                CreateNotificationSubscriptionRequest(notification_id="feed.published"), db_session=self.mock_session
            )

        add.assert_not_called()
        self.mock_session.add.assert_called_once()
        self.assertTrue(result.active)
        self.assertEqual(result.notification_id, "feed.published")
        # Subscribing is an opt-in to notification emails: the transactional block is cleared.
        self.clear_block.assert_called_once_with("user@example.com", "uid-123")

    def test_create_announcement_syncs_brevo(self):
        from shared.users_database_gen.sqlacodegen_models import NotificationType

        self.mock_session.get.side_effect = lambda model, key: (
            NotificationType(id="api.announcements") if model is NotificationType else _make_user()
        )
        self.mock_session.query.return_value.filter.return_value.one_or_none.return_value = None

        with patch.object(helpers, "add_contact_to_list") as add, patch.object(
            helpers, "get_announcements_list_id", return_value=42
        ):
            result = self.api.create_user_subscription(
                CreateNotificationSubscriptionRequest(notification_id="api.announcements"), db_session=self.mock_session
            )

        add.assert_called_once()
        self.assertEqual(add.call_args[0][0], "user@example.com")
        self.assertEqual(add.call_args[0][1], 42)
        self.assertEqual(result.notification_id, "api.announcements")
        # Announcements are Brevo campaigns, not transactional emails.
        self.clear_block.assert_not_called()

    def test_create_idempotent_reactivates_existing(self):
        from shared.users_database_gen.sqlacodegen_models import NotificationType

        existing = self._make_sub(notification_type_id="feed.published", active=False)
        self.mock_session.get.side_effect = lambda model, key: (
            NotificationType(id="feed.published") if model is NotificationType else _make_user()
        )
        self.mock_session.query.return_value.filter.return_value.one_or_none.return_value = existing

        result = self.api.create_user_subscription(
            CreateNotificationSubscriptionRequest(notification_id="feed.published"), db_session=self.mock_session
        )

        self.assertTrue(existing.active)
        self.mock_session.add.assert_not_called()
        self.assertEqual(result.id, "sub-1")

    # ── create: feed-scoped (issue #1778) ──
    def test_create_feed_scoped_persists_feed_ids(self):
        from shared.users_database_gen.sqlacodegen_models import NotificationType

        self.mock_session.get.side_effect = lambda model, key: (
            NotificationType(id="feed.url_updated") if model is NotificationType else _make_user()
        )
        self.mock_session.query.return_value.filter.return_value.one_or_none.return_value = None

        result = self.api.create_user_subscription(
            CreateNotificationSubscriptionRequest(notification_id="feed.url_updated", feed_ids=["mdb-2", "mdb-1"]),
            db_session=self.mock_session,
        )

        self.mock_session.add.assert_called_once()
        added_sub = self.mock_session.add.call_args[0][0]
        # Both feeds are attached to the new subscription's join collection.
        self.assertEqual({f.feed_stable_id for f in added_sub.notification_subscription_feeds}, {"mdb-1", "mdb-2"})
        # Response feeds are sorted by id and deduped.
        self.assertEqual([f.feed_id for f in result.feeds], ["mdb-1", "mdb-2"])

    def test_create_feed_scoped_returns_resolved_feed_metadata(self):
        from shared.users_database_gen.sqlacodegen_models import NotificationType

        self.mock_session.get.side_effect = lambda model, key: (
            NotificationType(id="feed.url_updated") if model is NotificationType else _make_user()
        )
        self.mock_session.query.return_value.filter.return_value.one_or_none.return_value = None

        metadata = {"mdb-1": {"data_type": "gtfs", "provider": "MTA", "feed_name": "Subway"}}
        with patch("user_service.impl.users_api_impl.resolve_feed_metadata", return_value=metadata):
            result = self.api.create_user_subscription(
                CreateNotificationSubscriptionRequest(notification_id="feed.url_updated", feed_ids=["mdb-1", "mdb-2"]),
                db_session=self.mock_session,
            )

        by_id = {f.feed_id: f for f in result.feeds}
        self.assertEqual(set(by_id), {"mdb-1", "mdb-2"})
        self.assertEqual(
            (by_id["mdb-1"].data_type, by_id["mdb-1"].provider, by_id["mdb-1"].feed_name), ("gtfs", "MTA", "Subway")
        )
        # A feed with no resolved metadata (e.g. deleted) still appears with null fields.
        self.assertEqual(
            (by_id["mdb-2"].data_type, by_id["mdb-2"].provider, by_id["mdb-2"].feed_name), (None, None, None)
        )

    def test_create_feed_scoped_dedupes_feed_ids(self):
        from shared.users_database_gen.sqlacodegen_models import NotificationType

        self.mock_session.get.side_effect = lambda model, key: (
            NotificationType(id="feed.coverage") if model is NotificationType else _make_user()
        )
        self.mock_session.query.return_value.filter.return_value.one_or_none.return_value = None

        result = self.api.create_user_subscription(
            CreateNotificationSubscriptionRequest(notification_id="feed.coverage", feed_ids=["mdb-1", "mdb-1"]),
            db_session=self.mock_session,
        )

        self.assertEqual([f.feed_id for f in result.feeds], ["mdb-1"])

    def test_create_feed_scoped_rejects_unknown_feed_ids(self):
        from shared.users_database_gen.sqlacodegen_models import NotificationType

        self.mock_session.get.side_effect = lambda model, key: (
            NotificationType(id="feed.url_updated") if model is NotificationType else _make_user()
        )
        self.mock_session.query.return_value.filter.return_value.one_or_none.return_value = None

        with patch("user_service.impl.users_api_impl.find_unknown_feed_ids", return_value=["mdba-100"]):
            with self.assertRaises(HTTPException) as ctx:
                self.api.create_user_subscription(
                    CreateNotificationSubscriptionRequest(notification_id="feed.url_updated", feed_ids=["mdba-100"]),
                    db_session=self.mock_session,
                )

        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("mdba-100", ctx.exception.detail)
        self.mock_session.add.assert_not_called()

    def test_create_feed_scoped_requires_feed_ids(self):
        from shared.users_database_gen.sqlacodegen_models import NotificationType

        self.mock_session.get.side_effect = lambda model, key: (
            NotificationType(id="feed.url_availability") if model is NotificationType else _make_user()
        )

        for req in (
            CreateNotificationSubscriptionRequest(notification_id="feed.url_availability"),
            CreateNotificationSubscriptionRequest(notification_id="feed.url_availability", feed_ids=[]),
        ):
            with self.assertRaises(HTTPException) as ctx:
                self.api.create_user_subscription(req, db_session=self.mock_session)
            self.assertEqual(ctx.exception.status_code, 400)
        self.mock_session.add.assert_not_called()

    def test_create_non_scoped_rejects_feed_ids(self):
        from shared.users_database_gen.sqlacodegen_models import NotificationType

        self.mock_session.get.side_effect = lambda model, key: (
            NotificationType(id="feed.published") if model is NotificationType else _make_user()
        )

        with self.assertRaises(HTTPException) as ctx:
            self.api.create_user_subscription(
                CreateNotificationSubscriptionRequest(notification_id="feed.published", feed_ids=["mdb-1"]),
                db_session=self.mock_session,
            )
        self.assertEqual(ctx.exception.status_code, 400)
        self.mock_session.add.assert_not_called()

    def test_create_feed_scoped_merges_into_existing_feeds(self):
        from shared.users_database_gen.sqlacodegen_models import (
            NotificationType,
            NotificationSubscriptionFeed as FeedOrm,
        )

        existing = self._make_sub(notification_type_id="feed.url_updated", active=False)
        existing.notification_subscription_feeds.append(FeedOrm(feed_stable_id="mdb-old"))
        self.mock_session.get.side_effect = lambda model, key: (
            NotificationType(id="feed.url_updated") if model is NotificationType else _make_user()
        )
        self.mock_session.query.return_value.filter.return_value.one_or_none.return_value = existing

        result = self.api.create_user_subscription(
            CreateNotificationSubscriptionRequest(notification_id="feed.url_updated", feed_ids=["mdb-new"]),
            db_session=self.mock_session,
        )

        self.mock_session.add.assert_not_called()
        self.assertTrue(existing.active)
        # The existing feed is kept and the new one is merged in, not replaced.
        self.assertEqual({f.feed_stable_id for f in existing.notification_subscription_feeds}, {"mdb-old", "mdb-new"})
        self.assertEqual([f.feed_id for f in result.feeds], ["mdb-new", "mdb-old"])

    # ── delivery preferences: cadence and digest ──
    def _notification_type(self, type_id):
        """Wire the NotificationType lookup and the AppUser lookup for a create call."""
        from shared.users_database_gen.sqlacodegen_models import NotificationType

        self.mock_session.get.side_effect = lambda model, key: (
            NotificationType(id=type_id) if model is NotificationType else _make_user()
        )

    def test_create_new_subscription_defaults_to_weekly_digest(self):
        """A new row carries the documented defaults without a DB round-trip.

        They are set explicitly rather than left to the column's server_default, which only
        materializes on INSERT - the object the response is built from would otherwise
        serialize None.
        """
        self._notification_type("feed.published")
        self.mock_session.query.return_value.filter.return_value.one_or_none.return_value = None

        result = self.api.create_user_subscription(
            CreateNotificationSubscriptionRequest(notification_id="feed.published"), db_session=self.mock_session
        )

        self.assertEqual(result.cadence, "weekly")
        self.assertTrue(result.digest)

    def test_create_applies_supplied_preferences(self):
        self._notification_type("feed.published")
        self.mock_session.query.return_value.filter.return_value.one_or_none.return_value = None

        result = self.api.create_user_subscription(
            CreateNotificationSubscriptionRequest(notification_id="feed.published", cadence="daily", digest=False),
            db_session=self.mock_session,
        )

        self.assertEqual(result.cadence, "daily")
        self.assertFalse(result.digest)

    def test_create_rejects_immediate_cadence(self):
        """`immediate` is not exposed: no scheduler dispatches it (see docs/notifications.md
        Future Work)."""
        with self.assertRaises(ValidationError):
            CreateNotificationSubscriptionRequest(notification_id="feed.published", cadence="immediate")

    def test_create_rejects_an_unknown_cadence(self):
        with self.assertRaises(ValidationError):
            CreateNotificationSubscriptionRequest(notification_id="feed.published", cadence="hourly")

    def test_repeat_create_without_preferences_leaves_them_alone(self):
        """The upsert trap: a POST that only adds a feed must not reset a stored preference.

        This is why neither request schema declares an OpenAPI `default` - the generator would
        materialize it into the model and an omitted field would arrive as 'weekly'.
        """
        existing = self._make_sub(notification_type_id="feed.published", cadence="daily", digest=False)
        self._notification_type("feed.published")
        self.mock_session.query.return_value.filter.return_value.one_or_none.return_value = existing

        result = self.api.create_user_subscription(
            CreateNotificationSubscriptionRequest(notification_id="feed.published"), db_session=self.mock_session
        )

        self.assertEqual(existing.cadence, "daily")
        self.assertFalse(existing.digest)
        self.assertEqual(result.cadence, "daily")

    def test_repeat_create_with_preferences_updates_them(self):
        existing = self._make_sub(notification_type_id="feed.published", cadence="weekly", digest=True)
        self._notification_type("feed.published")
        self.mock_session.query.return_value.filter.return_value.one_or_none.return_value = existing

        self.api.create_user_subscription(
            CreateNotificationSubscriptionRequest(notification_id="feed.published", cadence="daily", digest=False),
            db_session=self.mock_session,
        )

        self.assertEqual(existing.cadence, "daily")
        self.assertFalse(existing.digest)

    def test_create_rejects_preferences_for_announcements(self):
        """api.announcements is delivered through Brevo and skipped by every dispatch run, so
        a cadence on it would never be read."""
        self._notification_type("api.announcements")
        self.mock_session.query.return_value.filter.return_value.one_or_none.return_value = None

        with self.assertRaises(HTTPException) as ctx:
            self.api.create_user_subscription(
                CreateNotificationSubscriptionRequest(notification_id="api.announcements", cadence="daily"),
                db_session=self.mock_session,
            )
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("cadence and digest are not supported", ctx.exception.detail)

    def test_update_changes_each_preference_independently(self):
        sub = self._make_sub(notification_type_id="feed.published", cadence="weekly", digest=True)
        self.mock_session.get.side_effect = lambda model, key: (
            sub if "Subscription" in model.__name__ else _make_user()
        )

        self.api.update_user_subscription(
            "sub-1", UpdateNotificationSubscriptionRequest(cadence="daily"), db_session=self.mock_session
        )
        self.assertEqual(sub.cadence, "daily")
        self.assertTrue(sub.digest, "digest was not supplied, so it is untouched")

        self.api.update_user_subscription(
            "sub-1", UpdateNotificationSubscriptionRequest(digest=False), db_session=self.mock_session
        )
        self.assertEqual(sub.cadence, "daily", "cadence was not supplied, so it is untouched")
        self.assertFalse(sub.digest)

    def test_update_rejects_preferences_for_announcements(self):
        sub = self._make_sub(notification_type_id="api.announcements")
        self.mock_session.get.side_effect = lambda model, key: (
            sub if "Subscription" in model.__name__ else _make_user()
        )

        with self.assertRaises(HTTPException) as ctx:
            self.api.update_user_subscription(
                "sub-1", UpdateNotificationSubscriptionRequest(digest=False), db_session=self.mock_session
            )
        self.assertEqual(ctx.exception.status_code, 400)

    def test_update_that_empties_a_feed_scoped_subscription_still_deletes_it(self):
        """The delete short-circuits before preferences are applied; supplying one alongside
        the last remove_feed_ids must not resurrect the row."""
        from shared.users_database_gen.sqlacodegen_models import NotificationSubscriptionFeed as FeedOrm

        sub = self._make_sub(notification_type_id="feed.url_updated")
        sub.notification_subscription_feeds.append(FeedOrm(feed_stable_id="mdb-1"))
        self.mock_session.get.side_effect = lambda model, key: (
            sub if "Subscription" in model.__name__ else _make_user()
        )

        self.api.update_user_subscription(
            "sub-1",
            UpdateNotificationSubscriptionRequest(remove_feed_ids=["mdb-1"], cadence="daily"),
            db_session=self.mock_session,
        )

        self.mock_session.delete.assert_called_once_with(sub)

    def test_list_reports_the_stored_preferences(self):
        sub = self._make_sub(cadence="daily", digest=False)
        query = self.mock_session.query.return_value
        query.options.return_value.filter.return_value.order_by.return_value.all.return_value = [sub]

        result = self.api.get_user_subscriptions(db_session=self.mock_session)

        self.assertEqual(result[0].cadence, "daily")
        self.assertFalse(result[0].digest)

    # ── update ──
    def test_update_reactivating_clears_the_transactional_block(self):
        sub = self._make_sub(notification_type_id="feed.published", active=False)
        self.mock_session.get.side_effect = lambda model, key: (
            sub if "Subscription" in model.__name__ else _make_user()
        )

        self.api.update_user_subscription(
            "sub-1", UpdateNotificationSubscriptionRequest(active=True), db_session=self.mock_session
        )

        self.assertTrue(sub.active)
        self.clear_block.assert_called_once_with("user@example.com", "uid-123")

    def test_update_deactivating_leaves_the_transactional_block(self):
        sub = self._make_sub(notification_type_id="feed.published", active=True)
        self.mock_session.get.side_effect = lambda model, key: (
            sub if "Subscription" in model.__name__ else _make_user()
        )

        self.api.update_user_subscription(
            "sub-1", UpdateNotificationSubscriptionRequest(active=False), db_session=self.mock_session
        )

        self.clear_block.assert_not_called()

    def test_update_deactivate_announcement_removes_brevo(self):
        sub = self._make_sub(notification_type_id="api.announcements", active=True)
        self.mock_session.get.side_effect = lambda model, key: (
            sub if "Subscription" in model.__name__ else _make_user()
        )

        with patch.object(helpers, "remove_contact_from_list") as rem, patch.object(
            helpers, "get_announcements_list_id", return_value=42
        ):
            result = self.api.update_user_subscription(
                "sub-1", UpdateNotificationSubscriptionRequest(active=False), db_session=self.mock_session
            )

        rem.assert_called_once_with("user@example.com", 42)
        self.assertFalse(result.active)

    def test_update_not_owned_404(self):
        other = self._make_sub(user_id="someone-else")
        self.mock_session.get.return_value = other
        with self.assertRaises(HTTPException) as ctx:
            self.api.update_user_subscription(
                "sub-1", UpdateNotificationSubscriptionRequest(active=False), db_session=self.mock_session
            )
        self.assertEqual(ctx.exception.status_code, 404)

    # ── update: remove_feed_ids ──
    def test_update_remove_feed_ids_removes_specified_feed(self):
        from shared.users_database_gen.sqlacodegen_models import NotificationSubscriptionFeed as FeedOrm

        sub = self._make_sub(notification_type_id="feed.url_updated")
        sub.notification_subscription_feeds.extend([FeedOrm(feed_stable_id="mdb-1"), FeedOrm(feed_stable_id="mdb-2")])
        self.mock_session.get.return_value = sub

        result = self.api.update_user_subscription(
            "sub-1",
            UpdateNotificationSubscriptionRequest(remove_feed_ids=["mdb-1"]),
            db_session=self.mock_session,
        )

        self.assertEqual({f.feed_stable_id for f in sub.notification_subscription_feeds}, {"mdb-2"})
        self.assertEqual([f.feed_id for f in result.feeds], ["mdb-2"])

    def test_update_remove_feed_ids_is_noop_for_id_not_present(self):
        from shared.users_database_gen.sqlacodegen_models import NotificationSubscriptionFeed as FeedOrm

        sub = self._make_sub(notification_type_id="feed.url_updated")
        sub.notification_subscription_feeds.append(FeedOrm(feed_stable_id="mdb-1"))
        self.mock_session.get.return_value = sub

        result = self.api.update_user_subscription(
            "sub-1",
            UpdateNotificationSubscriptionRequest(remove_feed_ids=["mdb-999"]),
            db_session=self.mock_session,
        )

        self.assertEqual({f.feed_stable_id for f in sub.notification_subscription_feeds}, {"mdb-1"})
        self.assertEqual([f.feed_id for f in result.feeds], ["mdb-1"])

    def test_update_remove_feed_ids_rejects_non_feed_scoped_type(self):
        sub = self._make_sub(notification_type_id="api.announcements")
        self.mock_session.get.return_value = sub

        with self.assertRaises(HTTPException) as ctx:
            self.api.update_user_subscription(
                "sub-1",
                UpdateNotificationSubscriptionRequest(remove_feed_ids=["mdb-1"]),
                db_session=self.mock_session,
            )
        self.assertEqual(ctx.exception.status_code, 400)

    def test_update_remove_feed_ids_deletes_subscription_when_emptied(self):
        from shared.users_database_gen.sqlacodegen_models import NotificationSubscriptionFeed as FeedOrm

        sub = self._make_sub(notification_type_id="feed.url_updated")
        sub.notification_subscription_feeds.append(FeedOrm(feed_stable_id="mdb-1"))
        self.mock_session.get.return_value = sub

        result = self.api.update_user_subscription(
            "sub-1",
            UpdateNotificationSubscriptionRequest(remove_feed_ids=["mdb-1"]),
            db_session=self.mock_session,
        )

        # A feed-scoped subscription can't exist with no feeds, so removing the last feed
        # deletes it entirely instead of leaving an empty subscription behind.
        self.mock_session.delete.assert_called_once_with(sub)
        self.assertEqual(result.id, "sub-1")
        self.assertIsNone(result.feeds)

    # ── delete ──
    def test_delete_announcement_disables_instead_of_delete(self):
        sub = self._make_sub(notification_type_id="api.announcements")
        self.mock_session.get.side_effect = lambda model, key: (
            sub if "Subscription" in model.__name__ else _make_user()
        )

        with patch.object(helpers, "remove_contact_from_list") as rem, patch.object(
            helpers, "get_announcements_list_id", return_value=42
        ):
            self.api.delete_user_subscription("sub-1", db_session=self.mock_session)

        rem.assert_called_once_with("user@example.com", 42)
        self.mock_session.delete.assert_not_called()
        self.assertFalse(sub.active)
        import urllib3

        sub = self._make_sub(notification_type_id="api.announcements")
        self.mock_session.get.side_effect = lambda model, key: (
            sub if "Subscription" in model.__name__ else _make_user()
        )

        with patch.object(
            helpers,
            "remove_contact_from_list",
            side_effect=urllib3.exceptions.MaxRetryError(None, "url", reason="unreachable"),
        ), patch.object(helpers, "get_announcements_list_id", return_value=42):
            with self.assertRaises(HTTPException) as ctx:
                self.api.delete_user_subscription("sub-1", db_session=self.mock_session)

        self.assertEqual(ctx.exception.status_code, 502)
        self.mock_session.delete.assert_not_called()
        self.assertTrue(sub.active)

    def test_delete_non_announcement_no_brevo(self):
        sub = self._make_sub(notification_type_id="feed.published")
        self.mock_session.get.return_value = sub

        with patch.object(helpers, "remove_contact_from_list") as rem:
            self.api.delete_user_subscription("sub-1", db_session=self.mock_session)

        rem.assert_not_called()
        # ORM delete is used; passive_deletes lets the DB ON DELETE CASCADE remove notification_log rows.
        self.mock_session.delete.assert_called_once_with(sub)

    def test_delete_not_found_404(self):
        self.mock_session.get.return_value = None
        with self.assertRaises(HTTPException) as ctx:
            self.api.delete_user_subscription("missing", db_session=self.mock_session)
        self.assertEqual(ctx.exception.status_code, 404)

    def test_brevo_failure_raises_502(self):
        import sib_api_v3_sdk
        from shared.users_database_gen.sqlacodegen_models import NotificationType

        self.mock_session.get.side_effect = lambda model, key: (
            NotificationType(id="api.announcements") if model is NotificationType else _make_user()
        )
        self.mock_session.query.return_value.filter.return_value.one_or_none.return_value = None

        with patch.object(
            helpers, "add_contact_to_list", side_effect=sib_api_v3_sdk.rest.ApiException(status=500)
        ), patch.object(helpers, "get_announcements_list_id", return_value=42):
            with self.assertRaises(HTTPException) as ctx:
                self.api.create_user_subscription(
                    CreateNotificationSubscriptionRequest(notification_id="api.announcements"),
                    db_session=self.mock_session,
                )
        self.assertEqual(ctx.exception.status_code, 502)


def _make_feed_row(feed_stable_id, subscription_id="sub-1", **kwargs):
    from shared.users_database_gen.sqlacodegen_models import NotificationSubscriptionFeed as FeedRowOrm

    defaults = dict(subscription_id=subscription_id, feed_stable_id=feed_stable_id, created_at=FIXED_NOW)
    defaults.update(kwargs)
    return FeedRowOrm(**defaults)


def _mock_feed_group_rows(session, rows):
    """Wire the `.join().filter().order_by().all()` chain used by the unfiltered (list) query."""
    session.query.return_value.join.return_value.filter.return_value.order_by.return_value.all.return_value = rows


def _mock_feed_group_rows_filtered(session, rows):
    """Wire the `.join().filter().filter().order_by().all()` chain used by the feed_stable_id-filtered query."""
    chain = session.query.return_value.join.return_value.filter.return_value.filter.return_value
    chain.order_by.return_value.all.return_value = rows


class TestSubscriptionFeedGroups(unittest.TestCase):
    """GET /v1/user/subscriptions/feeds and GET /v1/user/subscriptions/feeds/{id}."""

    def setUp(self):
        self.api = UsersApiImpl()
        self.mock_session = MagicMock()
        _set_context()
        meta_patcher = patch("user_service.impl.users_api_impl.resolve_feed_metadata", return_value={})
        meta_patcher.start()
        self.addCleanup(meta_patcher.stop)

    def _make_sub(self, **kwargs):
        from shared.users_database_gen.sqlacodegen_models import NotificationSubscription as Orm

        defaults = dict(
            id="sub-1",
            user_id="uid-123",
            notification_type_id="feed.url_updated",
            active=True,
            created_at=FIXED_NOW,
            cadence="weekly",
            digest=True,
        )
        defaults.update(kwargs)
        return Orm(**defaults)

    # ── list ──
    def test_get_user_subscription_feeds_empty(self):
        _mock_feed_group_rows(self.mock_session, [])

        result = self.api.get_user_subscription_feeds(db_session=self.mock_session)

        self.assertEqual(result, [])

    def test_get_user_subscription_feeds_single_feed(self):
        sub = self._make_sub()
        row = _make_feed_row("mdb-1", subscription_id=sub.id)
        _mock_feed_group_rows(self.mock_session, [(row, sub)])

        result = self.api.get_user_subscription_feeds(db_session=self.mock_session)

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].feed_id, "mdb-1")
        self.assertEqual(len(result[0].subscriptions), 1)
        self.assertEqual(result[0].subscriptions[0].id, "sub-1")
        self.assertEqual(result[0].subscriptions[0].notification_id, "feed.url_updated")

    def test_get_user_subscription_feeds_groups_by_feed(self):
        sub1 = self._make_sub(id="sub-1")
        sub2 = self._make_sub(id="sub-2", notification_type_id="feed.coverage")
        rows = [
            (_make_feed_row("mdb-1", subscription_id="sub-1"), sub1),
            (_make_feed_row("mdb-2", subscription_id="sub-2"), sub2),
        ]
        _mock_feed_group_rows(self.mock_session, rows)

        result = self.api.get_user_subscription_feeds(db_session=self.mock_session)

        self.assertEqual([g.feed_id for g in result], ["mdb-1", "mdb-2"])
        self.assertEqual(result[0].subscriptions[0].id, "sub-1")
        self.assertEqual(result[1].subscriptions[0].id, "sub-2")

    def test_get_user_subscription_feeds_subscription_targets_multiple_feeds(self):
        sub = self._make_sub()
        rows = [
            (_make_feed_row("mdb-1", subscription_id=sub.id), sub),
            (_make_feed_row("mdb-2", subscription_id=sub.id), sub),
        ]
        _mock_feed_group_rows(self.mock_session, rows)

        result = self.api.get_user_subscription_feeds(db_session=self.mock_session)

        self.assertEqual([g.feed_id for g in result], ["mdb-1", "mdb-2"])
        self.assertEqual(result[0].subscriptions[0].id, sub.id)
        self.assertEqual(result[1].subscriptions[0].id, sub.id)

    def test_get_user_subscription_feeds_includes_inactive(self):
        sub = self._make_sub(active=False)
        row = _make_feed_row("mdb-1", subscription_id=sub.id)
        _mock_feed_group_rows(self.mock_session, [(row, sub)])

        result = self.api.get_user_subscription_feeds(db_session=self.mock_session)

        self.assertFalse(result[0].subscriptions[0].active)

    def test_get_user_subscription_feeds_resolves_feed_metadata(self):
        sub = self._make_sub()
        row = _make_feed_row("mdb-1", subscription_id=sub.id)
        _mock_feed_group_rows(self.mock_session, [(row, sub)])

        with patch(
            "user_service.impl.users_api_impl.resolve_feed_metadata",
            return_value={"mdb-1": {"data_type": "gtfs", "provider": "Test Transit", "feed_name": "Test Feed"}},
        ):
            result = self.api.get_user_subscription_feeds(db_session=self.mock_session)

        self.assertEqual(result[0].data_type, "gtfs")
        self.assertEqual(result[0].provider, "Test Transit")
        self.assertEqual(result[0].feed_name, "Test Feed")

    def test_get_user_subscription_feeds_guest_403(self):
        _set_context(is_guest=True)
        with self.assertRaises(HTTPException) as ctx:
            self.api.get_user_subscription_feeds(db_session=self.mock_session)
        self.assertEqual(ctx.exception.status_code, 403)

    # ── by id ──
    def test_get_user_subscription_feed_by_id_returns_group(self):
        sub = self._make_sub()
        row = _make_feed_row("mdb-1", subscription_id=sub.id)
        _mock_feed_group_rows_filtered(self.mock_session, [(row, sub)])

        result = self.api.get_user_subscription_feed_by_id("mdb-1", db_session=self.mock_session)

        self.assertEqual(result.feed_id, "mdb-1")
        self.assertEqual(len(result.subscriptions), 1)
        self.assertEqual(result.subscriptions[0].id, "sub-1")

    def test_get_user_subscription_feed_by_id_404_when_no_rows(self):
        _mock_feed_group_rows_filtered(self.mock_session, [])

        with self.assertRaises(HTTPException) as ctx:
            self.api.get_user_subscription_feed_by_id("mdb-999", db_session=self.mock_session)

        self.assertEqual(ctx.exception.status_code, 404)

    def test_get_user_subscription_feed_by_id_guest_403(self):
        _set_context(is_guest=True)
        with self.assertRaises(HTTPException) as ctx:
            self.api.get_user_subscription_feed_by_id("mdb-1", db_session=self.mock_session)
        self.assertEqual(ctx.exception.status_code, 403)


class TestSubscriptionGate(unittest.TestCase):
    """The isNotificationsEnabled feature flag gates POST/PATCH subscriptions."""

    def setUp(self):
        self.api = UsersApiImpl()
        self.mock_session = MagicMock()
        _set_context()

    def _configure_gate(self, *, default=False, disabled=False, has_override=False, override_value=None):
        from shared.users_database_gen.sqlacodegen_models import (
            FeatureFlag,
            NotificationType,
            UserFeatureFlag,
        )

        flag = FeatureFlag(id="isNotificationsEnabled", value_type="boolean", default_value=default, disabled=disabled)
        override = (
            UserFeatureFlag(user_id="uid-123", feature_flag_id="isNotificationsEnabled", value=override_value)
            if has_override
            else None
        )

        def _get(model, key):
            if model is FeatureFlag:
                return flag
            if model is UserFeatureFlag:
                return override
            if model is NotificationType:
                return NotificationType(id="feed.published")
            return _make_user()

        self.mock_session.get.side_effect = _get
        self.mock_session.query.return_value.filter.return_value.one_or_none.return_value = None

    def _create(self):
        return self.api.create_user_subscription(
            CreateNotificationSubscriptionRequest(notification_id="feed.published"), db_session=self.mock_session
        )

    def test_create_denied_when_default_false(self):
        self._configure_gate(default=False)
        with self.assertRaises(HTTPException) as ctx:
            self._create()
        self.assertEqual(ctx.exception.status_code, 403)
        self.mock_session.add.assert_not_called()

    def test_create_allowed_when_default_true(self):
        self._configure_gate(default=True)
        result = self._create()
        self.assertEqual(result.notification_id, "feed.published")
        self.mock_session.add.assert_called_once()

    def test_create_allowed_with_user_override_true(self):
        self._configure_gate(default=False, has_override=True, override_value=True)
        self.assertEqual(self._create().notification_id, "feed.published")

    def test_create_denied_with_user_override_false(self):
        self._configure_gate(default=True, has_override=True, override_value=False)
        with self.assertRaises(HTTPException) as ctx:
            self._create()
        self.assertEqual(ctx.exception.status_code, 403)

    def test_create_allowed_when_flag_disabled_but_granted(self):
        # `disabled` only hides the flag from the consumer profile; it must NOT block a granted
        # user from subscribing (backend-only concern).
        self._configure_gate(default=False, disabled=True, has_override=True, override_value=True)
        self.assertEqual(self._create().notification_id, "feed.published")
        self.mock_session.add.assert_called_once()

    def test_create_denied_when_flag_missing(self):
        from shared.users_database_gen.sqlacodegen_models import FeatureFlag, NotificationType

        def _get(model, key):
            if model is FeatureFlag:
                return None
            if model is NotificationType:
                return NotificationType(id="feed.published")
            return _make_user()

        self.mock_session.get.side_effect = _get
        with self.assertRaises(HTTPException) as ctx:
            self._create()
        self.assertEqual(ctx.exception.status_code, 403)

    def test_update_denied_when_default_false(self):
        self._configure_gate(default=False)
        with self.assertRaises(HTTPException) as ctx:
            self.api.update_user_subscription(
                "sub-1", UpdateNotificationSubscriptionRequest(active=False), db_session=self.mock_session
            )
        self.assertEqual(ctx.exception.status_code, 403)
        self.mock_session.delete.assert_not_called()

    def test_delete_denied_when_default_false(self):
        self._configure_gate(default=False)
        with self.assertRaises(HTTPException) as ctx:
            self.api.delete_user_subscription("sub-1", db_session=self.mock_session)
        self.assertEqual(ctx.exception.status_code, 403)
        self.mock_session.delete.assert_not_called()


class TestAdminSummaryGate(unittest.TestCase):
    """admin.event_summary additionally requires the isAdminSummarySubscriptionEnabled flag."""

    ADMIN_TYPE = "admin.event_summary"

    def setUp(self):
        self.api = UsersApiImpl()
        self.mock_session = MagicMock()
        _set_context()

    def _configure(self, *, notifications=True, admin=True, sub=None):
        """Wire get() to resolve both gate flags (enabled per args) and, optionally, a subscription."""
        from shared.users_database_gen.sqlacodegen_models import (
            FeatureFlag,
            NotificationSubscription as Orm,
            NotificationType,
            UserFeatureFlag,
        )

        flags = {
            "isNotificationsEnabled": FeatureFlag(
                id="isNotificationsEnabled", value_type="boolean", default_value=notifications, disabled=False
            ),
            "isAdminSummarySubscriptionEnabled": FeatureFlag(
                id="isAdminSummarySubscriptionEnabled", value_type="boolean", default_value=admin, disabled=False
            ),
        }

        def _get(model, key):
            if model is FeatureFlag:
                return flags.get(key)
            if model is UserFeatureFlag:
                return None
            if model is NotificationType:
                return NotificationType(id=key)
            if model is Orm:
                return sub
            return _make_user()

        self.mock_session.get.side_effect = _get
        self.mock_session.query.return_value.filter.return_value.one_or_none.return_value = None

    def _create(self, notification_id):
        return self.api.create_user_subscription(
            CreateNotificationSubscriptionRequest(notification_id=notification_id), db_session=self.mock_session
        )

    def test_create_admin_allowed_when_admin_flag_true(self):
        self._configure(notifications=True, admin=True)
        self.assertEqual(self._create(self.ADMIN_TYPE).notification_id, self.ADMIN_TYPE)

    def test_create_admin_denied_when_admin_flag_false(self):
        self._configure(notifications=True, admin=False)
        with self.assertRaises(HTTPException) as ctx:
            self._create(self.ADMIN_TYPE)
        self.assertEqual(ctx.exception.status_code, 403)
        self.mock_session.add.assert_not_called()

    def test_create_admin_denied_when_notifications_flag_false(self):
        # The general gate runs first, so it fails even with the admin flag on.
        self._configure(notifications=False, admin=True)
        with self.assertRaises(HTTPException) as ctx:
            self._create(self.ADMIN_TYPE)
        self.assertEqual(ctx.exception.status_code, 403)

    def test_create_non_admin_type_ignores_admin_flag(self):
        # A non-admin type is unaffected by the admin flag being off.
        self._configure(notifications=True, admin=False)
        self.assertEqual(self._create("feed.published").notification_id, "feed.published")

    def test_update_admin_denied_when_admin_flag_false(self):
        from shared.users_database_gen.sqlacodegen_models import NotificationSubscription as Orm

        sub = Orm(
            id="sub-1",
            user_id="uid-123",
            notification_type_id=self.ADMIN_TYPE,
            active=True,
            created_at=FIXED_NOW,
            cadence="weekly",
            digest=True,
        )
        self._configure(notifications=True, admin=False, sub=sub)
        with self.assertRaises(HTTPException) as ctx:
            self.api.update_user_subscription(
                "sub-1", UpdateNotificationSubscriptionRequest(active=False), db_session=self.mock_session
            )
        self.assertEqual(ctx.exception.status_code, 403)


if __name__ == "__main__":
    unittest.main()


class TestAppUserImpl(unittest.TestCase):
    def test_from_orm_none_returns_none(self):
        self.assertIsNone(AppUserImpl.from_orm(None))

    def test_from_orm_maps_all_fields(self):
        now = datetime(2024, 1, 15, 12, 0, 0, tzinfo=timezone.utc)
        user = AppUser(
            id="uid-1",
            email="a@b.com",
            full_name="Alice",
            legacy_org_name="Acme Transit",
            email_verified=True,
            created_at=now,
            updated_at=now,
        )
        user.notification_subscriptions = [
            NotificationSubscription(notification_type_id=helpers.ANNOUNCEMENTS_NOTIFICATION_TYPE_ID, active=True)
        ]
        profile = AppUserImpl.from_orm(user)
        self.assertEqual(profile.id, "uid-1")
        self.assertEqual(profile.email, "a@b.com")
        self.assertEqual(profile.full_name, "Alice")
        self.assertEqual(profile.legacy_org_name, "Acme Transit")
        self.assertTrue(profile.email_verified)
        self.assertTrue(profile.is_registered_to_receive_api_announcements)
        self.assertEqual(profile.created_at, now)
        self.assertEqual(profile.updated_at, now)

    def test_from_orm_announcements_needs_active_announcements_subscription(self):
        cases = [
            ([], False),
            ([(helpers.ANNOUNCEMENTS_NOTIFICATION_TYPE_ID, False)], False),
            ([("feed.url_updated", True)], False),
            ([("feed.url_updated", True), (helpers.ANNOUNCEMENTS_NOTIFICATION_TYPE_ID, True)], True),
        ]
        for subs, expected in cases:
            with self.subTest(subs=subs):
                user = AppUser(id="uid-1", email="a@b.com", created_at=FIXED_NOW, updated_at=FIXED_NOW)
                user.notification_subscriptions = [
                    NotificationSubscription(notification_type_id=type_id, active=active) for type_id, active in subs
                ]
                self.assertEqual(AppUserImpl.from_orm(user).is_registered_to_receive_api_announcements, expected)

    def test_from_orm_resolves_user_override_and_default(self):
        now = datetime(2024, 1, 15, 12, 0, 0, tzinfo=timezone.utc)
        flag = FeatureFlag(
            id="beta_editor",
            name="Beta Editor",
            description="Enables the beta editor",
            value_type="boolean",
            default_value=False,
            created_at=now,
        )
        user_flag = UserFeatureFlag(user_id="uid-2", feature_flag_id=flag.id, value=True, assigned_at=now)
        user_flag.feature_flag = flag
        user = AppUser(id="uid-2", email="b@b.com", created_at=now, updated_at=now)
        user.user_feature_flags = [user_flag]

        profile = AppUserImpl.from_orm(user, [flag])

        self.assertEqual(len(profile.features), 1)
        self.assertEqual(profile.features[0].id, "beta_editor")
        self.assertEqual(profile.features[0].name, "Beta Editor")
        self.assertEqual(profile.features[0].value_type, "boolean")
        # User override (True) wins over the default (False)
        self.assertEqual(profile.features[0].value, True)

    def test_from_orm_returns_all_flags_with_defaults_when_user_has_none(self):
        now = datetime(2024, 1, 15, 12, 0, 0, tzinfo=timezone.utc)
        flag = FeatureFlag(
            id="beta_editor",
            name="Beta Editor",
            value_type="boolean",
            default_value=False,
            created_at=now,
        )
        user = AppUser(id="uid-3", email="c@b.com", created_at=now, updated_at=now)
        user.user_feature_flags = []

        profile = AppUserImpl.from_orm(user, [flag])

        # Flag is returned even though the user has no override; value is the default
        self.assertEqual(len(profile.features), 1)
        self.assertEqual(profile.features[0].id, "beta_editor")
        self.assertEqual(profile.features[0].value, False)

    def test_from_orm_empty_when_no_flags_exist(self):
        now = datetime(2024, 1, 15, 12, 0, 0, tzinfo=timezone.utc)
        user = AppUser(id="uid-4", email="d@b.com", created_at=now, updated_at=now)
        user.user_feature_flags = []

        profile = AppUserImpl.from_orm(user, [])

        self.assertEqual(profile.features, [])


class TestClearTransactionalBlock(unittest.TestCase):
    def test_unblocks_the_email(self):
        with patch.object(helpers, "unblock_transactional_contact", return_value=True) as unblock:
            helpers.clear_transactional_block("user@example.com", "uid-1")
        unblock.assert_called_once_with("user@example.com")

    def test_a_brevo_failure_does_not_raise(self):
        import sib_api_v3_sdk

        with patch.object(
            helpers, "unblock_transactional_contact", side_effect=sib_api_v3_sdk.rest.ApiException(status=500)
        ):
            helpers.clear_transactional_block("user@example.com", "uid-1")

    def test_brevo_not_configured_does_not_raise(self):
        with patch.object(helpers, "unblock_transactional_contact", side_effect=RuntimeError("no key")):
            helpers.clear_transactional_block("user@example.com", "uid-1")

    def test_no_email_skips_brevo(self):
        with patch.object(helpers, "unblock_transactional_contact") as unblock:
            helpers.clear_transactional_block("", "uid-1")
        unblock.assert_not_called()
