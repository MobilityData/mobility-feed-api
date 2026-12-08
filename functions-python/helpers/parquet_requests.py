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
"""Starting the Parquet build of a catalog GTFS dataset, shared by everything that can ask.

The Operations API starts builds for operators, and parquet_build_trigger starts them for
the Garage API's users. Both read the dataset's tracking row the same way and route the
build to the same worker size, so a dataset is never sized or expired differently
depending on who asked.
"""

import logging
import os
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy.orm import Session

from shared.helpers.parquet_policy import (
    COMPRESSION_RATIO,
    SIZE_CONFIG_KEY,
    SIZE_CONFIG_NAMESPACE,
    SIZE_TIERS,
)
from shared.helpers.sizing import Basis, Routing, size_for_dataset


def is_expired(metadata: dict) -> bool:
    """True once the set has passed the expiry its build recorded.

    The objects are deleted by the bucket's lifecycle rule, on GCS's own schedule and
    with no promptness guarantee, so the row cannot be trusted to disappear with them.
    Reading the expiry here is what makes the dataset report `absent` on the date and
    rebuild on the next request. Rows written without an expiry never expire.
    """
    raw = metadata.get("expires_at")
    if not raw:
        return False
    try:
        expires_at = datetime.fromisoformat(raw)
    except (TypeError, ValueError):
        logging.warning("Ignoring unparsable expires_at %r", raw)
        return False
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return expires_at <= datetime.now(timezone.utc)


def stored_archive_bytes(feed_stable_id: str, dataset_stable_id: str):
    """The archive object's own size, as the last rung of the measurement.

    Only called when the database has no size for the dataset at all. That happens for
    anything processed before the size columns existed, and the consequence without this
    is severe out of proportion to the cause: a 540 KB feed routed to the 16Gi worker
    because a column was never backfilled. The object is right there with its size in its
    metadata, so one request answers it.

    The builder resolves the archive the same way (`_archive_size`), which is why this
    does not need its own notion of where a dataset lives.
    """

    def read() -> Optional[int]:
        bucket_name = os.getenv("DATASETS_BUCKET_NAME")
        if not bucket_name:
            return None
        from google.cloud import storage

        blob = (
            storage.Client()
            .bucket(bucket_name)
            .get_blob(f"{feed_stable_id}/{dataset_stable_id}/{dataset_stable_id}.zip")
        )
        return int(blob.size) if blob and blob.size else None

    return read


def size_for(db_session: Session, feed, dataset) -> Routing:
    """Which worker should build this dataset, and why.

    A thin wrapper over the shared helper: everything here is the Parquet builder's own
    policy - its bands, its config namespace - and none of the mechanism.
    """
    return size_for_dataset(
        db_session,
        feed,
        dataset,
        tiers=SIZE_TIERS,
        namespace=SIZE_CONFIG_NAMESPACE,
        key=SIZE_CONFIG_KEY,
        compression_ratio=COMPRESSION_RATIO,
        archive_bytes=stored_archive_bytes(feed.stable_id, dataset.stable_id),
    )


def enqueue_sizing(routing: Routing) -> dict:
    """The sizing arguments for `create_http_parquet_builder_task`, flattened."""
    return {
        "size": routing.size,
        "variant_basis": routing.basis.value,
        # Only an override is an override. Both of the other bases are the routing
        # deciding for itself, whether or not it had a measurement to decide on.
        "override": (
            routing.size.value
            if routing.basis in (Basis.OPERATOR, Basis.AUTO)
            else None
        ),
    }
