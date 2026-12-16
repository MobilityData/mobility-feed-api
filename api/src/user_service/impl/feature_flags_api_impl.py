#
#   MobilityData 2026
#
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#   You may obtain a copy of the License at
#
#        http://www.apache.org/licenses/LICENSE-2.0
#
#  Unless required by applicable law or agreed to in writing, software
#  distributed under the License is distributed on an "AS IS" BASIS,
#  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.
#
from typing import List

from shared.common.feature_flags import active_feature_flags
from shared.database.users_database import with_users_db_session
from shared.db_models.feature_flag_impl import FeatureFlagImpl
from user_service_gen.apis.feature_flags_api_base import BaseFeatureFlagsApi
from user_service_gen.models.feature_flag import FeatureFlag


class FeatureFlagsApiImpl(BaseFeatureFlagsApi):
    """Implementation of the User Service feature flags API."""

    @with_users_db_session
    def get_default_user_feature_flags(self, db_session=None) -> List[FeatureFlag]:
        """Returns every active flag at its default value.

        Deliberately ignores the request context: signed-out visitors (guest tokens or no end-user
        identity) need the same values, and a caller-independent response can be cached.
        """
        return [FeatureFlagImpl.from_orm(flag) for flag in active_feature_flags(db_session)]
