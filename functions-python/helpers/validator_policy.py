#
#   MobilityData 2026
#
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#  You may obtain a copy of the License at
#
#        http://www.apache.org/licenses/LICENSE-2.0
#
#  Unless required by applicable law or agreed to in writing, software
#  distributed under the License is distributed on an "AS IS" BASIS,
#  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.
#
"""Which worker a GTFS validation belongs on.

Shared by whoever enqueues a validation and by the worker that re-queues one after it
runs out of resources, so both route with the same table.

The validator loads every table into its heap, so the measure is the dataset's total
uncompressed size, not its largest file. The volume only holds the archive and the
reports, which is why it stays small on every rung.

`vms_budget_bytes` here is the JVM heap each rung gets (memory - volume - non-heap
reserve), compared against the JVM's peak RSS when deciding a feed can move down. The
JVM reserves far more address space than it uses, so its VMS says nothing about fit.

The S bound comes from dev measurements; M and L are still a starting point.
They must match `local.gtfs_validator_sizes` in infra/functions-python/main.tf.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from shared.helpers.sizing import Measure, Size, Tier

MIB = 1024**2

MEASURE = Measure.TOTAL

SIZE_TIERS = (
    # 2Gi memory, 512Mi volume, 768Mi non-heap. On dev every feed up to 596MB fit,
    # at 55-91% of the heap: heap follows trip count more than bytes, and a feed
    # that does not fit escalates once.
    Tier(size=Size.S, max_bytes=600_000_000, vms_budget_bytes=768 * MIB),
    # 8Gi memory, 1Gi volume, 1Gi non-heap
    Tier(size=Size.M, max_bytes=1_000_000_000, vms_budget_bytes=6144 * MIB),
    # 16Gi memory, 2Gi volume, 1.5Gi non-heap: the web validator runs on 16Gi today.
    Tier(size=Size.L, max_bytes=None, vms_budget_bytes=12800 * MIB),
)

SIZE_CONFIG_NAMESPACE = "gtfs_validator"
SIZE_CONFIG_KEY = "size"

DOWNSIZE_STREAK = 3
DOWNSIZE_HEADROOM = 0.60

# Escalation is the whole ladder, s -> m -> l.
MAX_ATTEMPTS = 3

WORKER_BASE = "gtfs-validator"
QUEUE_PREFIX = "GTFS_VALIDATOR"

# Garage validations are tracked as `garage_validation` under this one run, whatever the
# validator version: the trigger that starts them cannot know the version, and the
# worker records it with each validation.
GARAGE_VALIDATION_RUN_ID = "garage_validation"

# Set in a Garage validation's tracking row when the user asks again after it failed for
# good: the attempts before it no longer count toward MAX_ATTEMPTS, so the new run gets
# the whole size ladder again. Carried over by every write that replaces the metadata.
ROUND_STARTED_KEY = "round_started_at"


def round_started_at(metadata: Optional[dict]) -> Optional[datetime]:
    """When the current round of a Garage validation started, or None for its first."""
    value = (metadata or {}).get(ROUND_STARTED_KEY)
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def round_metadata(metadata: Optional[dict]) -> dict:
    """The part of a row's metadata that must outlive a write replacing it."""
    value = (metadata or {}).get(ROUND_STARTED_KEY)
    return {ROUND_STARTED_KEY: value} if value is not None else {}
