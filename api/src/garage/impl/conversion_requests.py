"""Asks for a dataset's conversion when the upload's own notification has not started it.

An upload to the datasets bucket notifies the parquet build requests topic, and the trigger
function subscribed to it starts the conversion. If that notification is lost or slow, the
dataset would wait for its upload forever, so the API publishes a request for the dataset to
the same topic when it sees the file is there. The trigger starts each conversion once,
however many requests arrive.
"""

import functools
import json
import logging
import os
import threading
import time
from datetime import datetime, timedelta, timezone

from google.cloud import pubsub_v1

from shared.common import user_data_storage

TOPIC_ENV = "PARQUET_BUILD_REQUESTS_TOPIC"
PUBLISH_TIMEOUT_SECONDS = 10
# The upload's own notification normally starts the conversion within seconds; asking before it
# has had the chance only adds messages.
NOTIFICATION_GRACE = timedelta(seconds=60)
# The web app polls every few seconds. One request per dataset in this long is enough, and keeps a
# trigger that is failing from being sent a new message on every poll.
REQUEST_INTERVAL_SECONDS = 120

_last_requested: dict = {}
_last_requested_lock = threading.Lock()


@functools.lru_cache(maxsize=1)
def _publisher() -> pubsub_v1.PublisherClient:
    return pubsub_v1.PublisherClient()


def request_conversion(user_id: str, dataset_id: str) -> bool:
    """Ask for the dataset's conversion if its file is uploaded. True when a request was sent.

    Never raises: the caller is reporting the dataset's status, which a failure here does
    not change.
    """
    topic = os.getenv(TOPIC_ENV)
    if not topic or _requested_recently(dataset_id):
        return False
    try:
        finished_at = user_data_storage.upload_finished_at(user_id, dataset_id)
        if finished_at is None or datetime.now(timezone.utc) - finished_at < NOTIFICATION_GRACE:
            return False
        _mark_requested(dataset_id)
        message = json.dumps({"user_dataset_id": dataset_id}).encode()
        _publisher().publish(topic, message).result(timeout=PUBLISH_TIMEOUT_SECONDS)
        return True
    except Exception:
        logging.exception("Could not request the conversion of dataset %s", dataset_id)
        return False


def _requested_recently(dataset_id: str) -> bool:
    """Whether this process asked for the dataset in the last REQUEST_INTERVAL_SECONDS."""
    with _last_requested_lock:
        last = _last_requested.get(dataset_id)
        return last is not None and time.monotonic() - last < REQUEST_INTERVAL_SECONDS


def _mark_requested(dataset_id: str) -> None:
    now = time.monotonic()
    with _last_requested_lock:
        # Forget old entries so the map stays as small as the datasets being polled.
        for key in [k for k, t in _last_requested.items() if now - t >= REQUEST_INTERVAL_SECONDS]:
            del _last_requested[key]
        _last_requested[dataset_id] = now
