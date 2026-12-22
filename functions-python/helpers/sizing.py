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
"""Routing a job to a worker sized for it.

A function provisioned for its worst case spends most of its life running trivial work.
Measured on `pmtiles-builder-prod`, 85% of invocations finish inside 30 seconds and
account for under 7% of the compute, while every one of them is billed at the memory the
largest feed needs. Deploying the same source as two differently sized functions and
choosing between them at enqueue time is what this module exists for.

The tier arithmetic is generic: the caller supplies the tiers and the measure.
`size_for_dataset` builds on it for the common case of a job whose weight is a GTFS
dataset, which is how every candidate function here is triggered.

Whether the *measure* transfers is a separate question per function. The largest single
uncompressed file is right for the Parquet builder because its volume holds one at a
time; a function bounded by something else wants `choose_size` with its own measure.

Two rules:

- **An unknown measure routes to the largest tier.** Sizes come from database columns
  that are nullable and were added without a backfill, so "I don't know" is a normal
  answer, and guessing small turns a missing row into an OOM.
- **An override decides on its own.** A configured size is the answer, whichever way it
  differs from the measurement. The measurement is a heuristic; someone who set the
  config has looked at the feed.
"""

from __future__ import annotations

import errno
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import TYPE_CHECKING, Callable, Iterable, Optional, Sequence

from sqlalchemy import func

from shared.common.config_reader import get_config_value
from shared.database_gen.sqlacodegen_models import Gtfsfile

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.orm import Session

# GTFS compresses roughly 5-15x. The low end is deliberate: overestimating what an
# archive expands to routes a job up a rung rather than down.
DEFAULT_COMPRESSION_RATIO = 5


class Basis(Enum):
    """Where a size came from, recorded so a change is legible afterwards."""

    MEASURED = "measured"
    OPERATOR = "operator"
    AUTO = "auto"
    # No measurement existed, so the largest tier was used as the safe default. Distinct
    # from MEASURED on purpose: both send a job to a size, but only one of them is
    # evidence. Reporting the fallback as "measured" tells an operator the dataset was
    # weighed and found large, when the truth is that it was never weighed at all - and
    # that is the case a person can fix, by recording the sizes.
    UNKNOWN = "unknown"


class FailureKind(Enum):
    """What ran out, when something did."""

    RESOURCE_MEMORY = "resource_memory"
    RESOURCE_DISK = "resource_disk"
    OTHER = "other"

    @property
    def is_resource(self) -> bool:
        return self is not FailureKind.OTHER


# Matched on the exception's class name rather than by importing the libraries that raise
# them, so this stays usable from any function without pulling in duckdb.
_MEMORY_TYPES = {"MemoryError", "OutOfMemoryException"}
_DISK_MARKERS = ("no space left on device", "errno 28")


def classify_failure(exc: BaseException) -> FailureKind:
    """What kind of exhaustion this failure was, if any.

    Reads the exception, not a stored message, because `str(MemoryError())` is the empty
    string - CPython raises a no-args singleton - so the failure the largest worker
    exists for is invisible once the message has been written to a column.
    """
    name = type(exc).__name__
    message = str(exc).lower()

    if isinstance(exc, OSError) and getattr(exc, "errno", None) == errno.ENOSPC:
        return FailureKind.RESOURCE_DISK
    # DuckDB reports a full spill directory as its own IOException, not an OSError.
    if any(marker in message for marker in _DISK_MARKERS):
        return FailureKind.RESOURCE_DISK
    if name in _MEMORY_TYPES or message.startswith("out of memory error"):
        return FailureKind.RESOURCE_MEMORY
    return FailureKind.OTHER


class Size(Enum):
    """Worker sizes, smallest first. `value` is the routing suffix."""

    S = "s"
    M = "m"
    L = "l"

    @classmethod
    def parse(cls, raw) -> Optional["Size"]:
        """A size from free-form config, or None when it is absent or unrecognised.

        Config values are operator-entered, so an unusable one must not be fatal - it
        falls back to the measured size rather than failing the request.
        """
        if raw is None:
            return None
        try:
            return cls(str(raw).strip().lower())
        except ValueError:
            logging.warning("Ignoring unrecognised size override %r", raw)
            return None


LARGEST = Size.L


@dataclass(frozen=True)
class Tier:
    """One row of a routing table: what this size accepts, and what it provides.

    `max_bytes` is the measure this rung takes, `None` for the catch-all, which must come
    last. `vms_budget_bytes` is the address space the worker actually has - optional,
    because routing does not need it; only a decision to move a job to a *different* rung
    does, and that has to compare observed use against what that other rung allows.
    """

    size: Size
    max_bytes: Optional[int]
    vms_budget_bytes: Optional[int] = None


def choose_size(
    measure: Optional[int],
    tiers: Sequence[Tier],
    override: Optional[Size] = None,
) -> Size:
    """Pick a worker size for a job whose weight is `measure` bytes.

    An `override` is returned as given and the measurement is not consulted.

    `measure` is whatever bounds the job - for a Parquet build, the largest single
    uncompressed file, because the volume holds one at a time. `None` means unknown,
    which routes to the largest tier.
    """
    if override is not None:
        return override

    if measure is None:
        return LARGEST

    for tier in tiers:
        if tier.max_bytes is None or measure < tier.max_bytes:
            return tier.size
    return LARGEST


def escalate(
    current: Optional[Size],
    tiers: Sequence[Tier],
    *,
    attempts: int,
    max_attempts: int,
) -> Optional[Size]:
    """The next rung up for a job that ran out of resources, or None to stop.

    None means stop, for any of three reasons: the attempt cap is spent, the job is
    already on the largest rung, or the current rung is unknown. All three are terminal,
    because the alternative is a loop that re-queues forever at real cost.
    """
    if attempts >= max_attempts:
        return None

    ladder = [tier.size for tier in tiers]
    if current is None or current not in ladder:
        return None

    index = ladder.index(current)
    if index + 1 >= len(ladder):
        return None
    return ladder[index + 1]


def demote(current: Optional[Size], tiers: Sequence[Tier]) -> Optional[Size]:
    """The rung below `current`, or None when there is none to go to.

    The mirror of `escalate`, without its attempt cap: coming down is never a retry of
    anything, so there is no loop to bound. It applies to the next job, not this one.
    """
    ladder = [tier.size for tier in tiers]
    if current is None or current not in ladder:
        return None

    index = ladder.index(current)
    if index == 0:
        return None
    return ladder[index - 1]


def tier_for(size: Size, tiers: Sequence[Tier]) -> Optional[Tier]:
    """The row of the routing table for this size, or None if it has none."""
    for tier in tiers:
        if tier.size is size:
            return tier
    return None


def fits_within(
    tier: Tier,
    *,
    peak_vms_bytes: Optional[int],
    largest_member_bytes: Optional[int],
    headroom: float,
) -> bool:
    """Whether one observed run would have fitted `tier`, with `headroom` to spare.

    Both axes, because a build can exhaust either one: address space, against what that
    rung allows, and the largest file it had to hold, against what that rung's volume
    accepts. `headroom` of 0.6 means each has to come in under 60% of the limit.

    An observation that is missing reads as "no". These numbers were added after the
    table existed, so an older attempt simply has nothing to say, and the direction that
    leaves a job where it is costs money while the other costs failed builds.
    """
    if not 0 < headroom <= 1:
        raise ValueError(f"headroom must be in (0, 1], got {headroom}")

    budget = tier.vms_budget_bytes
    if not peak_vms_bytes or not budget:
        return False
    if peak_vms_bytes >= budget * headroom:
        return False

    if not largest_member_bytes:
        return False
    # The catch-all rung accepts any file, so only the memory axis constrains it.
    if tier.max_bytes is not None and largest_member_bytes >= tier.max_bytes * headroom:
        return False

    return True


def first_known(*candidates: Optional[int]) -> Optional[int]:
    """The first candidate that is a usable positive size, or None.

    Size columns are nullable and can be zero for a dataset whose files were never
    recorded, so a plain `or` chain would let a 0 through as a real measurement and
    route the job to the smallest worker.
    """
    for candidate in candidates:
        if candidate:
            try:
                value = int(candidate)
            except (TypeError, ValueError):
                continue
            if value > 0:
                return value
    return None


def queue_env_var(prefix: str, size: Size) -> str:
    """The env var naming the Cloud Tasks queue for this size, e.g. `..._QUEUE_L`."""
    return f"{prefix}_QUEUE_{size.value.upper()}"


def function_name(base: str, size: Size, environment: str) -> str:
    """The deployed function name for this size, e.g. `parquet-builder-l-dev`."""
    return f"{base}-{size.value}-{environment}"


def describe(tiers: Iterable[Tier]) -> str:
    """A routing table in one line, for the log that records why a size was chosen."""
    return ", ".join(
        (
            f"{tier.size.value}<{tier.max_bytes}"
            if tier.max_bytes
            else f"{tier.size.value}:rest"
        )
        for tier in tiers
    )


class Measure(Enum):
    """What a job's weight is read as.

    The Parquet builder holds one file at a time, so its largest file bounds it. The
    GTFS validator loads every table into its heap, so the dataset's total does.
    """

    LARGEST_FILE = "largest file"
    TOTAL = "total"


def total_file_bytes(db_session: "Session", dataset) -> Optional[int]:
    """The sum of the dataset's uncompressed files, or None if unrecorded."""
    try:
        return (
            db_session.query(func.sum(Gtfsfile.file_size_bytes))
            .filter(Gtfsfile.gtfs_dataset_id == dataset.id)
            .scalar()
        )
    except Exception as error:
        logging.warning("Could not measure %s: %s", dataset.stable_id, error)
        return None


def largest_file_bytes(db_session: "Session", dataset) -> Optional[int]:
    """The biggest single uncompressed file in the dataset, or None if unrecorded.

    One indexed aggregate on `gtfsfile`, which carries an index on `gtfs_dataset_id`.
    Returns None rather than 0 for a dataset with no file rows, so the caller can tell
    "no files recorded" from "files recorded, all empty".
    """
    try:
        return (
            db_session.query(func.max(Gtfsfile.file_size_bytes))
            .filter(Gtfsfile.gtfs_dataset_id == dataset.id)
            .scalar()
        )
    except Exception as error:
        logging.warning("Could not measure %s: %s", dataset.stable_id, error)
        return None


def measure_dataset(
    db_session: "Session",
    dataset,
    compression_ratio: int = DEFAULT_COMPRESSION_RATIO,
    archive_bytes: Optional[Callable[[], Optional[int]]] = None,
    by: Measure = Measure.LARGEST_FILE,
) -> tuple[Optional[int], str]:
    """How heavy a dataset is, and which rung of the fallback produced the answer.

    The size columns are nullable and were added without a backfill, so a dataset
    processed before #1284 has none of them. Each rung is a worse approximation than the
    one above, and all of them err upwards: `unzipped_size_bytes` is the sum rather than
    the maximum, and the compressed estimate uses the low end of the ratio.

    `archive_bytes` is the last rung: a callable returning the stored archive's own size.
    Nothing in the database knowing how big a dataset is does not mean nobody does - the
    file is sitting in the bucket with its size in the object metadata, and reading it is
    one request. Without this rung a 540 KB feed routes to the largest worker purely
    because a column was never backfilled, which is the expensive way to be wrong.

    It is a callable, not a number, so the lookup only happens when the cheaper rungs
    have all missed, and optional so this module stays free of any storage dependency.
    """
    if by is Measure.TOTAL:
        total = total_file_bytes(db_session, dataset)
        if total:
            return int(total), "file total"
    else:
        largest = largest_file_bytes(db_session, dataset)
        if largest:
            return int(largest), "largest file"

    total = first_known(getattr(dataset, "unzipped_size_bytes", None))
    if total:
        return total, "unzipped total"

    zipped = first_known(getattr(dataset, "zipped_size_bytes", None))
    if zipped:
        return zipped * compression_ratio, "estimated from the archive"

    if archive_bytes is not None:
        try:
            stored = first_known(archive_bytes())
        except Exception as error:
            logging.warning("Could not read the stored archive's size: %s", error)
            stored = None
        if stored:
            return stored * compression_ratio, "estimated from the stored archive"

    return None, "unknown"


# Marks a value the builder wrote for itself. Anything without it was set by a person.
SOURCE_AUTO = "auto"
SOURCE_OPERATOR = "operator"


@dataclass(frozen=True)
class Override:
    """A configured size for a feed: what it is, who set it, and whether it may move."""

    size: Optional[Size] = None
    source: Optional[str] = None
    locked: bool = False


def size_override(
    db_session: "Session", feed, namespace: str, key: str = "size"
) -> Override:
    """The size configured for this feed, or an empty `Override`.

    One row per feed holds every case. Three accepted shapes:

    - a bare `"l"` is a person's, and may be moved;
    - `{"size": "l", "source": "auto"}` is the builder's own, and may be moved;
    - `{"size": "l", "locked": true}` is held, and may not.

    All three decide the routing outright. `source` is only a record of who wrote the
    value last. It used to decide whether the builder could overwrite the row, which
    meant inferring an operator's intent from the fact of their authorship; `locked` is
    that intent stated, so it is chosen rather than guessed at.

    The bare form is what a human writing SQL by hand produces, so it is the one that
    needs no ceremony.
    """
    try:
        raw = get_config_value(namespace, key, feed_id=feed.id, db_session=db_session)
    except Exception as error:
        logging.warning(
            "Could not read the size override for %s: %s", feed.stable_id, error
        )
        return Override()

    if isinstance(raw, dict):
        return Override(
            size=Size.parse(raw.get("size")),
            # The builder always stamps its own source, so a hand-written object that
            # omits it is a person's - which is now the common case, since `locked` can
            # only be expressed in the object form.
            source=raw.get("source") or SOURCE_OPERATOR,
            # Anything but a true boolean reads as unlocked. Config values are entered by
            # hand, and a typo must not quietly freeze a feed where nothing can move it.
            locked=raw.get("locked") is True,
        )
    size = Size.parse(raw)
    return Override(size=size, source=SOURCE_OPERATOR if size else None)


@dataclass(frozen=True)
class Routing:
    """A sizing decision: what to run on, and where that came from."""

    size: Size
    basis: Basis


def size_for_dataset(
    db_session: "Session",
    feed,
    dataset,
    *,
    tiers: Sequence[Tier],
    namespace: str,
    key: str = "size",
    compression_ratio: int = DEFAULT_COMPRESSION_RATIO,
    archive_bytes: Optional[Callable[[], Optional[int]]] = None,
    by: Measure = Measure.LARGEST_FILE,
) -> Routing:
    """Which worker should handle this dataset, and where that came from.

    An override decides; otherwise the measurement picks a tier. Nothing else.

    The override is absolute whoever wrote it. A person's is obvious enough. The
    builder's own is absolute too, because the alternative - weighing it against the
    measurement so a grown feed can overtake it - only changes the outcome when the
    measurement is larger, and that case already resolves itself: the build fails and the
    escalation moves it up. One wasted build is not worth a second code path.

    `source` is carried for the record, not to change the decision.
    """
    override = size_override(db_session, feed, namespace, key)
    if override.size is not None:
        basis = Basis.AUTO if override.source == SOURCE_AUTO else Basis.OPERATOR
        logging.info(
            "Routing %s to %s: %s%s override on feed %s",
            dataset.stable_id,
            override.size.value,
            "locked " if override.locked else "",
            basis.value,
            feed.stable_id,
        )
        return Routing(size=override.size, basis=basis)

    measure, how = measure_dataset(
        db_session, dataset, compression_ratio, archive_bytes=archive_bytes, by=by
    )
    size = choose_size(measure, tiers)

    if measure is None:
        logging.warning(
            "No recorded size for %s (%s); routing to %s. Run the "
            "rebuild_missing_dataset_files task to record them.",
            dataset.stable_id,
            how,
            size.value,
        )
    else:
        logging.info(
            "Routing %s to %s: %s bytes by %s, table [%s]",
            dataset.stable_id,
            size.value,
            measure,
            how,
            describe(tiers),
        )
    return Routing(
        size=size, basis=Basis.MEASURED if measure is not None else Basis.UNKNOWN
    )


def set_size_override(
    db_session: "Session", feed, size: Size, namespace: str, key: str = "size"
) -> None:
    """Record the size this feed should use from now on, so the next run starts there.

    Written as an object so the row says the builder set it rather than a person. Both
    forms decide outright; the source is kept for the record.

    Written to `config_value_feed`, which has no foreign key to `feed` and requires both
    `feed_id` and a NOT NULL `feed_stable_id`, so both are supplied. `updated_at` has a
    server default on insert only and is set explicitly on the update path.
    """
    from sqlalchemy.dialects.postgresql import insert

    from shared.database_gen.sqlacodegen_models import ConfigValueFeed

    now = datetime.now(timezone.utc)
    value = {"size": size.value, "source": SOURCE_AUTO}
    statement = (
        insert(ConfigValueFeed)
        .values(
            feed_id=feed.id,
            feed_stable_id=feed.stable_id,
            namespace=namespace,
            key=key,
            value=value,
            updated_at=now,
        )
        .on_conflict_do_update(
            index_elements=["feed_id", "namespace", "key"],
            set_={"value": value, "updated_at": now},
        )
    )
    db_session.execute(statement)
    logging.info("Feed %s pinned to the %s worker", feed.stable_id, size.value)


def clear_size_override(
    db_session: "Session", feed, namespace: str, key: str = "size"
) -> bool:
    """Remove this feed's size override. Returns whether a row went.

    A locked override stays. Everything else goes, whoever wrote it: authorship records
    who set the value last, it is not a claim on the row.
    """
    from shared.database_gen.sqlacodegen_models import ConfigValueFeed

    if size_override(db_session, feed, namespace, key).locked:
        return False

    db_session.query(ConfigValueFeed).filter(
        ConfigValueFeed.feed_id == feed.id,
        ConfigValueFeed.namespace == namespace,
        ConfigValueFeed.key == key,
    ).delete(synchronize_session=False)
    logging.info("Cleared the size override on %s", feed.stable_id)
    return True


def record_size_override(
    db_session: "Session",
    feed,
    dataset,
    size: Size,
    *,
    tiers: Sequence[Tier],
    namespace: str,
    key: str = "size",
    compression_ratio: int = DEFAULT_COMPRESSION_RATIO,
    by: Measure = Measure.LARGEST_FILE,
) -> bool:
    """Persist `size` for this feed, unless the measurement already routes there.

    An override that agrees with the measurement changes no decision, and carries a cost:
    it pins the feed, so the feed stops following its own data. A feed that shrinks keeps
    paying for a worker it no longer needs, and the row has to be found and removed by
    hand before it can. Storing one only where it disagrees keeps the table to the feeds
    that are genuinely exceptions, and lets a feed leave the list on its own.

    A locked override is left exactly as it is. This is the only place either direction
    writes, so enforcing the lock here means no caller can move a locked feed by reaching
    for the write path directly.

    Returns whether a row is now stored.
    """
    existing = size_override(db_session, feed, namespace, key)
    if existing.locked:
        logging.info(
            "Not moving %s to %s: it is locked to %s",
            feed.stable_id,
            size.value,
            existing.size.value if existing.size else "an unreadable size",
        )
        return True

    measured, _ = measure_dataset(db_session, dataset, compression_ratio, by=by)
    if choose_size(measured, tiers) == size:
        logging.info(
            "Not overriding %s to %s: it is already measured there",
            feed.stable_id,
            size.value,
        )
        clear_size_override(db_session, feed, namespace, key)
        return False

    set_size_override(db_session, feed, size, namespace, key)
    return True
