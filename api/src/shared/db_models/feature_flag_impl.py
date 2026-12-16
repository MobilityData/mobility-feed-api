from typing import Any

from shared.users_database_gen.sqlacodegen_models import FeatureFlag
from user_service_gen.models.feature_flag import FeatureFlag as FeatureFlagModel


class FeatureFlagImpl(FeatureFlagModel):
    """Converts a SQLAlchemy FeatureFlag ORM object to the User Service FeatureFlag model."""

    class Config:
        from_attributes = True

    @classmethod
    def from_orm(cls, flag: FeatureFlag | None, overrides: dict[str, Any] | None = None) -> FeatureFlagModel | None:
        """Builds the flag with the caller's override when it has a non-null one, else the default."""
        if not flag:
            return None
        override = (overrides or {}).get(flag.id)
        return cls(
            id=flag.id,
            name=flag.name,
            value_type=flag.value_type,
            value=override if override is not None else flag.default_value,
        )
