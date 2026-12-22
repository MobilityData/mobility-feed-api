"""Per-user options, such as `garage.auto_validate`.

The tables are `preference` (the option, its type and default) and `user_preference` (a user's
value), both in the users database. An option gated by a feature flag is only available to users
for whom that flag is on; for anyone else it reads as its default and cannot be set.

Values are scalars: `boolean`, `string` or `numeric`. Each API exposes its options as named fields,
so nothing outside this module deals with namespaces and keys as data.
"""

import math
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy.dialects.postgresql import insert

from shared.users_database_gen.sqlacodegen_models import (
    FeatureFlag,
    Preference,
    UserFeatureFlag,
    UserPreference,
)


class UnknownPreferenceError(LookupError):
    """No preference is registered under this namespace and key."""


class PreferenceUnavailableError(PermissionError):
    """The preference is gated by a feature flag that is off for the user."""


class PreferenceTypeError(TypeError):
    """The value does not have the preference's type."""


def _preference(db_session, namespace: str, key: str) -> Preference:
    preference = db_session.get(Preference, (namespace, key))
    if preference is None:
        raise UnknownPreferenceError(f"No preference {namespace}.{key}")
    return preference


def _flag_on(db_session, user_id: str, flag_id: str) -> bool:
    """The user's override first, then the flag's default. A missing or disabled flag is off."""
    flag = db_session.get(FeatureFlag, flag_id)
    if flag is None or flag.disabled:
        return False
    override = db_session.get(UserFeatureFlag, (user_id, flag_id))
    value = override.value if override is not None and override.value is not None else flag.default_value
    return value is True


def _available(db_session, user_id: str, preference: Preference) -> bool:
    return preference.feature_flag_id is None or _flag_on(db_session, user_id, preference.feature_flag_id)


def _has_type(value: Any, value_type: str) -> bool:
    # bool is an int in Python, so it is checked apart from the numbers.
    if value_type == "boolean":
        return isinstance(value, bool)
    if value_type == "string":
        return isinstance(value, str)
    if value_type == "numeric":
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    return False


def is_available(db_session, user_id: str, namespace: str, key: str) -> bool:
    """Whether the user can use the preference."""
    return _available(db_session, user_id, _preference(db_session, namespace, key))


def get(db_session, user_id: str, namespace: str, key: str) -> Any:
    """The user's value, else the default. The default when the preference is unavailable to the user.

    A stored value of the wrong type, left by a change of the preference's type, reads as the default.
    """
    preference = _preference(db_session, namespace, key)
    if not _available(db_session, user_id, preference):
        return preference.default_value
    row = db_session.get(UserPreference, (user_id, namespace, key))
    if row is None or not _has_type(row.value, preference.value_type):
        return preference.default_value
    return row.value


def set(db_session, user_id: str, namespace: str, key: str, value: Any) -> None:  # noqa: A001
    """Store the user's value.

    Raises PreferenceTypeError for a value of the wrong type, PreferenceUnavailableError when the
    preference is unavailable to the user, and UnknownPreferenceError for an unregistered one.
    """
    preference = _preference(db_session, namespace, key)
    if not _available(db_session, user_id, preference):
        raise PreferenceUnavailableError(f"{namespace}.{key} is not available to the user")
    if not _has_type(value, preference.value_type):
        raise PreferenceTypeError(f"{namespace}.{key} must be {preference.value_type}")
    now = datetime.now(timezone.utc)
    statement = insert(UserPreference).values(
        user_id=user_id, namespace=namespace, key=key, value=value, updated_at=now
    )
    db_session.execute(
        statement.on_conflict_do_update(
            index_elements=[UserPreference.user_id, UserPreference.namespace, UserPreference.key],
            set_={"value": statement.excluded.value, "updated_at": now},
        )
    )


def get_if_available(db_session, user_id: str, namespace: str, key: str) -> Optional[Any]:
    """The user's value, or None when the preference is unavailable to the user."""
    preference = _preference(db_session, namespace, key)
    if not _available(db_session, user_id, preference):
        return None
    return get(db_session, user_id, namespace, key)
