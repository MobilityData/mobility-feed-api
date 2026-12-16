import unittest
import uuid
from unittest.mock import MagicMock

from middleware.request_context import _request_context
from shared.database.users_database import UsersDatabase
from shared.users_database_gen.sqlacodegen_models import AppUser, FeatureFlag, UserFeatureFlag
from user_service.impl.feature_flags_api_impl import FeatureFlagsApiImpl
from user_service_gen.models.feature_flag import FeatureFlag as FeatureFlagModel


class TestGetDefaultUserFeatureFlags(unittest.TestCase):
    def setUp(self):
        self.api = FeatureFlagsApiImpl()
        self.mock_session = MagicMock()
        self.query = self.mock_session.query.return_value.filter.return_value.order_by.return_value

    def tearDown(self):
        _request_context.set({})

    def test_returns_defaults_for_every_value_type(self):
        self.query.all.return_value = [
            FeatureFlag(id="a_bool", name="A", value_type="boolean", default_value=True, disabled=False),
            FeatureFlag(id="b_str", name=None, value_type="string", default_value="x", disabled=False),
            FeatureFlag(id="c_num", name=None, value_type="numeric", default_value=3, disabled=False),
            FeatureFlag(id="d_arr", name=None, value_type="array", default_value=[1, 2], disabled=False),
            FeatureFlag(id="e_json", name=None, value_type="json", default_value={"k": "v"}, disabled=False),
        ]

        result = self.api.get_default_user_feature_flags(db_session=self.mock_session)

        self.mock_session.query.assert_called_once_with(FeatureFlag)
        self.assertTrue(all(isinstance(f, FeatureFlagModel) for f in result))
        self.assertEqual(
            [(f.id, f.value_type, f.value) for f in result],
            [
                ("a_bool", "boolean", True),
                ("b_str", "string", "x"),
                ("c_num", "numeric", 3),
                ("d_arr", "array", [1, 2]),
                ("e_json", "json", {"k": "v"}),
            ],
        )
        self.assertEqual(result[0].name, "A")

    def test_works_without_user_context(self):
        _request_context.set({})
        self.query.all.return_value = [
            FeatureFlag(id="flag", value_type="boolean", default_value=False, disabled=False),
        ]

        result = self.api.get_default_user_feature_flags(db_session=self.mock_session)

        self.assertEqual([(f.id, f.value) for f in result], [("flag", False)])
        self.mock_session.get.assert_not_called()

    def test_works_for_guest(self):
        _request_context.set({"user_id": "guest-uid", "is_guest": True})
        self.query.all.return_value = []

        self.assertEqual(self.api.get_default_user_feature_flags(db_session=self.mock_session), [])
        self.mock_session.add.assert_not_called()


def _reset_singleton():
    UsersDatabase.instance = None
    UsersDatabase.initialized = False


def test_get_default_user_feature_flags_db_backed(users_test_database_url):
    """Against the real users test DB: disabled flags are hidden and user overrides are ignored."""
    _reset_singleton()
    db = UsersDatabase()
    suffix = uuid.uuid4().hex
    enabled_id, disabled_id, user_id = f"test_enabled_{suffix}", f"test_disabled_{suffix}", f"uid-{suffix}"
    session = db.Session()
    try:
        session.add(FeatureFlag(id=enabled_id, value_type="boolean", default_value=False, disabled=False))
        session.add(FeatureFlag(id=disabled_id, value_type="boolean", default_value=True, disabled=True))
        session.add(AppUser(id=user_id, email=f"{user_id}@example.com"))
        session.flush()
        session.add(UserFeatureFlag(user_id=user_id, feature_flag_id=enabled_id, value=True))
        session.flush()
        _request_context.set({"user_id": user_id, "is_guest": False})

        result = FeatureFlagsApiImpl().get_default_user_feature_flags(db_session=session)

        by_id = {f.id: f for f in result}
        assert by_id[enabled_id].value is False
        assert disabled_id not in by_id
        assert [f.id for f in result] == sorted(f.id for f in result)
    finally:
        session.rollback()
        session.close()
        _reset_singleton()
        _request_context.set({})


if __name__ == "__main__":
    unittest.main()
