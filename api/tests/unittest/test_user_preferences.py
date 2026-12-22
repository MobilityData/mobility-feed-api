"""DB-backed tests for the user preference store, against the users test database."""

import uuid

import pytest
from sqlalchemy.exc import IntegrityError

from shared.common import user_preferences
from shared.users_database_gen.sqlacodegen_models import (
    FeatureFlag,
    Preference,
    UserFeatureFlag,
    UserPreference,
)
from tests.unittest.garage.test_garage_datasets import db, make_user  # noqa: F401 - fixtures


@pytest.fixture
def namespace(db):  # noqa: F811
    """A namespace of its own for the test's preferences, and a flag of its own, deleted after."""
    name = f"test-{uuid.uuid4().hex}"
    yield name
    with db.start_db_session() as session:
        session.query(Preference).filter(Preference.namespace == name).delete(synchronize_session=False)
        session.query(FeatureFlag).filter(FeatureFlag.id == name).delete(synchronize_session=False)


def _add_preference(db, namespace, key, value_type, default, flag=None):  # noqa: F811
    with db.start_db_session() as session:
        session.add(
            Preference(namespace=namespace, key=key, value_type=value_type, default_value=default, feature_flag_id=flag)
        )


def _add_flag(db, flag_id, default=False, disabled=False, user_id=None, value=None):  # noqa: F811
    with db.start_db_session() as session:
        if session.get(FeatureFlag, flag_id) is None:
            session.add(FeatureFlag(id=flag_id, value_type="boolean", default_value=default, disabled=disabled))
            session.flush()
        if user_id is not None:
            session.add(UserFeatureFlag(user_id=user_id, feature_flag_id=flag_id, value=value))


class TestGet:
    def test_the_default_until_the_user_sets_a_value(self, db, make_user, namespace):  # noqa: F811
        user_id = make_user()
        _add_preference(db, namespace, "limit", "numeric", 10)
        with db.start_db_session() as session:
            assert user_preferences.get(session, user_id, namespace, "limit") == 10
            user_preferences.set(session, user_id, namespace, "limit", 2.5)
        with db.start_db_session() as session:
            assert user_preferences.get(session, user_id, namespace, "limit") == 2.5

    def test_setting_again_replaces_the_value(self, db, make_user, namespace):  # noqa: F811
        user_id = make_user()
        _add_preference(db, namespace, "name", "string", "a")
        with db.start_db_session() as session:
            user_preferences.set(session, user_id, namespace, "name", "b")
            user_preferences.set(session, user_id, namespace, "name", "c")
        with db.start_db_session() as session:
            assert user_preferences.get(session, user_id, namespace, "name") == "c"
            assert session.query(UserPreference).filter(UserPreference.user_id == user_id).count() == 1

    def test_unknown_preference(self, db, make_user, namespace):  # noqa: F811
        user_id = make_user()
        with db.start_db_session() as session:
            with pytest.raises(user_preferences.UnknownPreferenceError):
                user_preferences.get(session, user_id, namespace, "missing")

    def test_a_stored_value_of_another_type_reads_as_the_default(self, db, make_user, namespace):  # noqa: F811
        user_id = make_user()
        _add_preference(db, namespace, "on", "boolean", False)
        with db.start_db_session() as session:
            session.add(UserPreference(user_id=user_id, namespace=namespace, key="on", value="yes"))
        with db.start_db_session() as session:
            assert user_preferences.get(session, user_id, namespace, "on") is False

    def test_garage_auto_validate_is_registered_off(self, db, make_user):  # noqa: F811
        with db.start_db_session() as session:
            preference = session.get(Preference, ("garage", "auto_validate"))
            assert (preference.value_type, preference.default_value) == ("boolean", False)
            assert preference.feature_flag_id == "garage_auto_validate"
            assert session.get(FeatureFlag, "garage_auto_validate") is None


class TestFlagGating:
    @pytest.mark.parametrize(
        "flag, expected",
        [
            (None, False),  # the flag does not exist
            ({"default": False}, False),
            ({"default": True}, True),
            ({"default": True, "disabled": True}, False),
            ({"default": False, "override": True}, True),
            ({"default": True, "override": False}, False),
            ({"default": True, "override": None}, True),
        ],
    )
    def test_available_only_when_the_flag_is_on(self, db, make_user, namespace, flag, expected):  # noqa: F811
        user_id = make_user()
        _add_preference(db, namespace, "on", "boolean", False, flag=namespace)
        with db.start_db_session() as session:
            session.add(UserPreference(user_id=user_id, namespace=namespace, key="on", value=True))
        if flag is not None:
            _add_flag(
                db,
                namespace,
                default=flag["default"],
                disabled=flag.get("disabled", False),
                user_id=user_id if "override" in flag else None,
                value=flag.get("override"),
            )
        with db.start_db_session() as session:
            assert user_preferences.is_available(session, user_id, namespace, "on") is expected
            # The user's value only counts while the preference is available.
            assert user_preferences.get(session, user_id, namespace, "on") is expected
            assert user_preferences.get_if_available(session, user_id, namespace, "on") == (True if expected else None)

    def test_an_unavailable_preference_cannot_be_set(self, db, make_user, namespace):  # noqa: F811
        user_id = make_user()
        _add_preference(db, namespace, "on", "boolean", False, flag=namespace)
        with db.start_db_session() as session:
            with pytest.raises(user_preferences.PreferenceUnavailableError):
                user_preferences.set(session, user_id, namespace, "on", True)


class TestTypes:
    @pytest.mark.parametrize(
        "value_type, good, bad",
        [
            ("boolean", [True, False], [1, 0, "true", None, 1.0]),
            ("string", ["", "x"], [1, True, None]),
            ("numeric", [0, -3, 2.5], [True, "1", None, float("nan"), float("inf")]),
        ],
    )
    def test_set_checks_the_type(self, db, make_user, namespace, value_type, good, bad):  # noqa: F811
        user_id = make_user()
        default = {"boolean": False, "string": "", "numeric": 0}[value_type]
        _add_preference(db, namespace, "value", value_type, default)
        with db.start_db_session() as session:
            for value in good:
                user_preferences.set(session, user_id, namespace, "value", value)
                assert user_preferences.get(session, user_id, namespace, "value") == value
            for value in bad:
                with pytest.raises(user_preferences.PreferenceTypeError):
                    user_preferences.set(session, user_id, namespace, "value", value)

    def test_the_default_must_have_the_type(self, db, namespace):  # noqa: F811
        with pytest.raises(IntegrityError):
            _add_preference(db, namespace, "value", "numeric", "10")

    def test_only_scalar_types(self, db, namespace):  # noqa: F811
        with pytest.raises(IntegrityError):
            _add_preference(db, namespace, "value", "json", {})
