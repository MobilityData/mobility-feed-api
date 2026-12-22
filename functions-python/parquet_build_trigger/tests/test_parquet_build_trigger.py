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
"""The trigger, against the real test databases. Storage and the task queue are faked."""

import base64
import io
import json
import os
import threading
import unittest
import uuid
import zipfile
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

from cloudevents.http import CloudEvent
from google.api_core.exceptions import NotFound

import main
from shared.common.user_data_paths import upload_object_name, user_storage_key
from shared.database.database import Database
from shared.database.users_database import UsersDatabase
from shared.database_gen.sqlacodegen_models import (
    Gtfsdataset,
    Gtfsfeed,
    TaskExecutionAttempt,
    TaskExecutionLog,
)
from shared.helpers.sizing import Size
from shared.users_database_gen.sqlacodegen_models import (
    AppUser,
    UserDataset,
    UserTask,
)

FEEDS_TEST_DATABASE_URL = os.getenv(
    "TEST_FEEDS_DATABASE_URL",
    "postgresql://postgres:postgres@localhost:54320/MobilityDatabaseTest",
)
USERS_TEST_DATABASE_URL = os.getenv(
    "TEST_USERS_DATABASE_URL",
    "postgresql://postgres:postgres@localhost:54320/MobilityDatabaseUsersTest",
)
UPLOADS = "user-datasets"


def _zip(*sizes):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for index, size in enumerate(sizes):
            archive.writestr(f"file{index}.txt", "x" * size)
    return buffer.getvalue()


class FakeBlob:
    def __init__(self, payload):
        self._payload = payload
        self.size = len(payload) if payload is not None else None

    def reload(self):
        if self._payload is None:
            raise NotFound("missing")

    def open(self, mode="rb", chunk_size=None):
        return io.BytesIO(self._payload)


def _event(payload, attributes=None):
    data = base64.b64encode(json.dumps(payload).encode()).decode()
    return CloudEvent(
        {"type": "google.cloud.pubsub.topic.v1.messagePublished", "source": "test"},
        {"message": {"data": data, "attributes": attributes or {}}},
    )


def _upload_event(user_id, dataset_id, bucket=UPLOADS):
    return _event(
        {"bucket": bucket, "name": upload_object_name(user_id, dataset_id)},
        {"eventType": "OBJECT_FINALIZE", "bucketId": bucket},
    )


def _reset():
    for database in (UsersDatabase, Database):
        database.instance = None
        database.initialized = False


class TestParseRequest(unittest.TestCase):
    def test_an_upload_names_the_dataset_and_its_owner(self):
        name = upload_object_name("user-1", "dataset-1")
        request = main.parse_request(
            {"bucket": UPLOADS, "name": name}, {"eventType": "OBJECT_FINALIZE"}, UPLOADS
        )
        self.assertEqual(
            request, main.UserDatasetRequest("dataset-1", user_storage_key("user-1"))
        )

    def test_an_api_request_names_the_dataset(self):
        self.assertEqual(
            main.parse_request({"user_dataset_id": "dataset-1"}, {}, UPLOADS),
            main.UserDatasetRequest("dataset-1"),
        )

    def test_a_catalog_request_names_the_dataset(self):
        self.assertEqual(
            main.parse_request({"gtfs_dataset_id": "mdb-1-2024"}, {}, UPLOADS),
            main.CatalogDatasetRequest("mdb-1-2024"),
        )

    def test_anything_else_is_ignored(self):
        key = user_storage_key("user-1")
        for message, attributes in (
            ({"user_dataset_id": 3}, {}),
            ({"gtfs_dataset_id": 3}, {}),
            ({"gtfs_dataset_id": ""}, {}),
            ({}, {}),
            (
                {"bucket": UPLOADS, "name": upload_object_name("u", "d")},
                {"eventType": "OBJECT_DELETE"},
            ),
            (
                {"bucket": "other", "name": upload_object_name("u", "d")},
                {"eventType": "OBJECT_FINALIZE"},
            ),
            (
                {"bucket": UPLOADS, "name": f"{key}/uploads/d/other.zip"},
                {"eventType": "OBJECT_FINALIZE"},
            ),
            (
                {"bucket": UPLOADS, "name": f"{key}/tasks/d/source.zip"},
                {"eventType": "OBJECT_FINALIZE"},
            ),
            (
                {"bucket": UPLOADS, "name": f"{key}/uploads/a/b/source.zip"},
                {"eventType": "OBJECT_FINALIZE"},
            ),
        ):
            with self.subTest(message=message, attributes=attributes):
                self.assertIsNone(main.parse_request(message, attributes, UPLOADS))


class TestLargestMember(unittest.TestCase):
    def test_a_zip_whose_directory_cannot_be_decoded_is_sized_by_its_length(self):
        """Seen with a UTF-8-flagged name that is not UTF-8; it must not loop on retries."""
        blob = FakeBlob(_zip(10))
        with patch.object(
            main.zipfile,
            "ZipFile",
            side_effect=UnicodeDecodeError("utf-8", b"", 0, 1, "x"),
        ):
            self.assertEqual(main._largest_member_bytes(blob), blob.size)

    def test_reads_the_largest_uncompressed_file(self):
        self.assertEqual(main._largest_member_bytes(FakeBlob(_zip(10, 5000, 30))), 5000)

    def test_nothing_uploaded(self):
        self.assertIsNone(main._largest_member_bytes(FakeBlob(None)))

    def test_a_file_that_is_not_a_zip_is_sized_by_its_length(self):
        self.assertEqual(main._largest_member_bytes(FakeBlob(b"not a zip")), 9)


class TriggerTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._env = patch.dict(
            os.environ,
            {
                "FEEDS_DATABASE_URL": FEEDS_TEST_DATABASE_URL,
                "USERS_DATABASE_URL": USERS_TEST_DATABASE_URL,
                "USER_DATASETS_BUCKET_NAME": UPLOADS,
                "USER_DATA_RETENTION_DAYS": "30",
            },
        )
        cls._env.start()
        _reset()
        try:
            with UsersDatabase().start_db_session() as session:
                session.query(UserTask.id).limit(1).all()
            with Database().start_db_session() as session:
                session.query(TaskExecutionLog.id).limit(1).all()
        except (
            Exception
        ) as error:  # pragma: no cover - depends on the local environment
            cls._env.stop()
            _reset()
            raise unittest.SkipTest(f"test databases unavailable: {error}")

    @classmethod
    def tearDownClass(cls):
        cls._env.stop()
        _reset()

    def setUp(self):
        self.user_id = f"user-{uuid.uuid4().hex}"
        self.dataset_id = str(uuid.uuid4())
        self.task_id = str(uuid.uuid4())
        self.make_dataset()
        self.blob = FakeBlob(_zip(100))
        self.enqueue = MagicMock()
        for name, replacement in (("upload_blob", MagicMock(return_value=self.blob)),):
            patcher = patch.object(main.user_data_storage, name, replacement)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(
            main, "create_http_parquet_builder_user_task", self.enqueue
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        with UsersDatabase().start_db_session() as session:
            session.query(AppUser).filter(AppUser.id == self.user_id).delete(
                synchronize_session=False
            )
        with Database().start_db_session() as session:
            for model in (TaskExecutionLog, TaskExecutionAttempt):
                session.query(model).filter(model.entity_id == self.task_id).delete(
                    synchronize_session=False
                )

    def make_dataset(self, created_at=None):
        created_at = created_at or datetime.now(timezone.utc)
        with UsersDatabase().start_db_session() as session:
            session.add(AppUser(id=self.user_id, email=f"{self.user_id}@example.com"))
            session.flush()
            dataset = UserDataset(
                id=self.dataset_id,
                user_id=self.user_id,
                filename="feed.zip",
                url="https://example.org/feed.zip",
                size_bytes=10,
                created_at=created_at,
            )
            session.add(
                UserTask(
                    id=self.task_id,
                    user_id=self.user_id,
                    kind="garage",
                    created_at=created_at,
                    datasets=[dataset],
                )
            )

    def rows(self):
        with Database().start_db_session() as session:
            return [
                (row.task_name, row.run_id, row.status, row.metadata_)
                for row in session.query(TaskExecutionLog).filter(
                    TaskExecutionLog.entity_id == self.task_id
                )
            ]


class TestStartsOnce(TriggerTestCase):
    def test_an_upload_starts_the_conversion(self):
        self.assertEqual(
            main.parquet_build_trigger(_upload_event(self.user_id, self.dataset_id)),
            "started",
        )

        self.enqueue.assert_called_once()
        self.assertEqual(self.enqueue.call_args.args, (self.task_id,))
        self.assertEqual(self.enqueue.call_args.kwargs["size"], Size.S)
        self.assertEqual(
            self.rows(),
            [("garage", main.PARQUET_CONVERTER_VERSION, "triggered", {"size": "s"})],
        )

    def test_an_api_request_starts_the_conversion(self):
        self.assertEqual(
            main.parquet_build_trigger(_event({"user_dataset_id": self.dataset_id})),
            "started",
        )
        self.enqueue.assert_called_once()

    def test_a_large_file_goes_to_a_large_worker(self):
        with patch.object(main, "_largest_member_bytes", return_value=2_000_000_000):
            main.parquet_build_trigger(_upload_event(self.user_id, self.dataset_id))

        self.assertEqual(self.enqueue.call_args.kwargs["size"], Size.L)

    def test_a_repeated_request_starts_nothing(self):
        event = _upload_event(self.user_id, self.dataset_id)
        main.parquet_build_trigger(event)

        self.assertEqual(main.parquet_build_trigger(event), "already started")
        self.enqueue.assert_called_once()

    def track_old_version(self, status, metadata=None, age=timedelta(hours=1)):
        with Database().start_db_session() as session:
            session.add(
                TaskExecutionLog(
                    task_name="garage",
                    entity_id=self.task_id,
                    run_id="core-1",
                    status=status,
                    metadata_=metadata,
                    triggered_at=_utc_now() - age,
                    completed_at=(
                        _utc_now() - age if status in ("completed", "failed") else None
                    ),
                )
            )

    def test_a_task_tracked_under_another_converter_version_is_not_restarted(self):
        for status, metadata, age in (
            ("completed", None, timedelta(hours=1)),
            ("failed", {"final": True}, timedelta(hours=1)),
            ("in_progress", None, timedelta(minutes=5)),
        ):
            with self.subTest(status=status):
                self.tearDown()
                self.make_dataset()
                self.track_old_version(status, metadata, age)

                self.assertEqual(
                    main.parquet_build_trigger(
                        _event({"user_dataset_id": self.dataset_id})
                    ),
                    "already started",
                )
                self.enqueue.assert_not_called()

    def test_a_build_stalled_under_another_converter_version_restarts(self):
        """Otherwise a version bump leaves it stalled for good."""
        self.track_old_version("in_progress", metadata={"size": "s"})

        self.assertEqual(
            main.parquet_build_trigger(_event({"user_dataset_id": self.dataset_id})),
            "restarted",
        )

        self.assertEqual(self.enqueue.call_args.kwargs["size"], Size.M)
        self.assertIn(
            ("garage", main.PARQUET_CONVERTER_VERSION, "triggered", {"size": "m"}),
            self.rows(),
        )
        with Database().start_db_session() as session:
            attempts = session.query(TaskExecutionAttempt).filter(
                TaskExecutionAttempt.entity_id == self.task_id,
                TaskExecutionAttempt.run_id == main.PARQUET_CONVERTER_VERSION,
            )
            self.assertEqual([a.failure_kind for a in attempts], ["stalled"])
        self.assertEqual(
            main.parquet_build_trigger(_event({"user_dataset_id": self.dataset_id})),
            "already started",
        )

    def test_an_upload_and_a_request_at_once_start_one_build(self):
        results = []
        barrier = threading.Barrier(2)
        events = [
            _upload_event(self.user_id, self.dataset_id),
            _event({"user_dataset_id": self.dataset_id}),
        ]

        def handle(event):
            try:
                barrier.wait(timeout=10)
                results.append(main.parquet_build_trigger(event))
            except Exception as error:  # pragma: no cover - surfaced via the assert
                results.append(error)

        threads = [threading.Thread(target=handle, args=(e,)) for e in events]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)

        self.assertEqual(sorted(results), ["already started", "started"], results)
        self.enqueue.assert_called_once()

    def test_a_failed_enqueue_leaves_the_task_startable(self):
        """Pub/Sub redelivers the message, and the next attempt must be free to start it."""
        self.enqueue.side_effect = RuntimeError("queue unavailable")
        event = _upload_event(self.user_id, self.dataset_id)

        with self.assertRaises(RuntimeError):
            main.parquet_build_trigger(event)
        self.assertEqual(self.rows(), [])

        self.enqueue.side_effect = None
        self.assertEqual(main.parquet_build_trigger(event), "started")


class TestStartsNothing(TriggerTestCase):
    def test_before_the_file_is_uploaded(self):
        self.blob._payload = None

        self.assertEqual(
            main.parquet_build_trigger(_event({"user_dataset_id": self.dataset_id})),
            "not uploaded",
        )
        self.assertEqual(self.rows(), [])

    def test_for_an_upload_under_another_users_folder(self):
        self.assertEqual(
            main.parquet_build_trigger(_upload_event("someone-else", self.dataset_id)),
            "ignored",
        )
        self.enqueue.assert_not_called()

    def test_for_an_unknown_dataset(self):
        self.assertEqual(
            main.parquet_build_trigger(_event({"user_dataset_id": str(uuid.uuid4())})),
            "ignored",
        )

    def test_for_an_expired_dataset(self):
        with UsersDatabase().start_db_session() as session:
            session.query(UserDataset).filter(UserDataset.id == self.dataset_id).update(
                {"created_at": datetime.now(timezone.utc) - timedelta(days=31)}
            )

        self.assertEqual(
            main.parquet_build_trigger(_event({"user_dataset_id": self.dataset_id})),
            "ignored",
        )

    def test_for_a_message_that_is_not_a_request(self):
        self.assertEqual(main.parquet_build_trigger(_event({"other": 1})), "ignored")
        self.assertEqual(
            main.parquet_build_trigger(
                CloudEvent(
                    {"type": "t", "source": "s"}, {"message": {"data": "bm90IGpzb24="}}
                )
            ),
            "ignored",
        )


def _utc_now():
    """The tracker's timestamps are naive, in the database's UTC."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class TestRestartsStalledBuilds(TriggerTestCase):
    def track(self, status, age=timedelta(hours=1), metadata=None):
        with Database().start_db_session() as session:
            session.add(
                TaskExecutionLog(
                    task_name="garage",
                    entity_id=self.task_id,
                    run_id=main.PARQUET_CONVERTER_VERSION,
                    status=status,
                    metadata_=metadata,
                    triggered_at=_utc_now() - age,
                )
            )

    def attempts(self):
        with Database().start_db_session() as session:
            return [
                (row.status, row.failure_kind)
                for row in session.query(TaskExecutionAttempt).filter(
                    TaskExecutionAttempt.entity_id == self.task_id
                )
            ]

    def request(self):
        return main.parquet_build_trigger(_event({"user_dataset_id": self.dataset_id}))

    def test_a_build_that_died_while_running_restarts_one_size_up(self):
        self.track("in_progress", metadata={"phase": "convert"})

        self.assertEqual(self.request(), "restarted")

        self.assertEqual(self.enqueue.call_args.kwargs["size"], Size.M)
        [(_, _, status, metadata)] = self.rows()
        self.assertEqual(status, "triggered")
        self.assertEqual(metadata, {"size": "m", "restarted_from": "in_progress"})
        self.assertEqual(self.attempts(), [("failed", "stalled")])

    def test_a_restart_escalates_from_the_size_it_last_ran_on(self):
        """A small archive that keeps stalling must reach the largest worker."""
        self.track("in_progress", metadata={"phase": "convert", "size": "m"})

        self.assertEqual(self.request(), "restarted")

        self.assertEqual(self.enqueue.call_args.kwargs["size"], Size.L)

    def test_a_lost_escalation_restarts_on_the_size_it_was_sent_to(self):
        self.track("failed", metadata={"final": False, "size": "m"})

        self.assertEqual(self.request(), "restarted")

        self.assertEqual(self.enqueue.call_args.kwargs["size"], Size.M)

    def test_a_build_that_was_never_dispatched_restarts(self):
        self.track("triggered")

        self.assertEqual(self.request(), "restarted")
        self.assertEqual(self.enqueue.call_args.kwargs["size"], Size.S)

    def test_a_lost_retry_restarts(self):
        self.track("failed", metadata={"final": False})

        self.assertEqual(self.request(), "restarted")

    def test_a_build_that_is_still_running_is_left_alone(self):
        self.track("in_progress", age=timedelta(minutes=5))

        self.assertEqual(self.request(), "already started")
        self.enqueue.assert_not_called()

    def test_finished_builds_are_left_alone(self):
        for status, metadata in (("completed", None), ("failed", {"final": True})):
            with self.subTest(status=status):
                self.tearDown()
                self.make_dataset()
                self.track(status, metadata=metadata)

                self.assertEqual(self.request(), "already started")
                self.enqueue.assert_not_called()

    def test_a_build_out_of_attempts_fails_for_good(self):
        with Database().start_db_session() as session:
            for _ in range(main.MAX_ATTEMPTS - 1):
                session.add(
                    TaskExecutionAttempt(
                        task_name="garage",
                        entity_id=self.task_id,
                        run_id=main.PARQUET_CONVERTER_VERSION,
                        attempt=1,
                        status="failed",
                        started_at=datetime.now(timezone.utc),
                        finished_at=datetime.now(timezone.utc),
                    )
                )
        self.track("in_progress")

        self.assertEqual(self.request(), "failed")

        self.enqueue.assert_not_called()
        [(_, _, status, metadata)] = self.rows()
        self.assertEqual((status, metadata), ("failed", {"final": True}))

    def test_a_failed_restart_enqueue_leaves_it_stalled(self):
        self.track("triggered")
        self.enqueue.side_effect = RuntimeError("queue unavailable")

        with self.assertRaises(RuntimeError):
            self.request()

        [(_, _, status, _)] = self.rows()
        self.assertEqual(status, "triggered")
        self.assertEqual(self.attempts(), [])
        self.enqueue.side_effect = None
        self.assertEqual(self.request(), "restarted")

    def test_two_requests_at_once_restart_once(self):
        self.track("in_progress")
        results = []
        barrier = threading.Barrier(2)

        def handle():
            try:
                barrier.wait(timeout=10)
                results.append(self.request())
            except Exception as error:  # pragma: no cover - surfaced via the assert
                results.append(error)

        threads = [threading.Thread(target=handle) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)

        self.assertEqual(sorted(results), ["already started", "restarted"], results)
        self.enqueue.assert_called_once()


class TestCatalogDatasets(unittest.TestCase):
    """A Garage user asked to browse a catalog dataset: start its build unless it is converted or under way."""

    @classmethod
    def setUpClass(cls):
        TriggerTestCase.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        TriggerTestCase.tearDownClass.__func__(cls)

    def setUp(self):
        suffix = uuid.uuid4().hex[:12]
        self.feed_id, self.feed_stable_id = str(uuid.uuid4()), f"test-feed-{suffix}"
        self.dataset_stable_id = f"{self.feed_stable_id}-202401010000"
        with Database().start_db_session() as session:
            session.add(
                Gtfsfeed(
                    id=self.feed_id,
                    stable_id=self.feed_stable_id,
                    data_type="gtfs",
                    producer_url="https://example.org/gtfs.zip",
                    authentication_type="0",
                    status="active",
                )
            )
            session.flush()
            session.add(
                Gtfsdataset(
                    id=str(uuid.uuid4()),
                    feed_id=self.feed_id,
                    stable_id=self.dataset_stable_id,
                    hosted_url="https://example.org/dataset.zip",
                )
            )
        self.enqueue = MagicMock()
        patcher = patch.object(main, "create_http_parquet_builder_task", self.enqueue)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        with Database().start_db_session() as session:
            for model in (TaskExecutionLog, TaskExecutionAttempt):
                session.query(model).filter(
                    model.entity_id == self.dataset_stable_id
                ).delete(synchronize_session=False)
            session.query(Gtfsdataset).filter(
                Gtfsdataset.feed_id == self.feed_id
            ).delete(synchronize_session=False)
            session.query(Gtfsfeed).filter(Gtfsfeed.id == self.feed_id).delete(
                synchronize_session=False
            )

    def track(self, status, metadata=None, triggered_at=None, completed_at=None):
        with Database().start_db_session() as session:
            session.add(
                TaskExecutionLog(
                    task_name=main.CATALOG_TASK_NAME,
                    entity_id=self.dataset_stable_id,
                    run_id=main.PARQUET_CONVERTER_VERSION,
                    status=status,
                    metadata_=metadata,
                    triggered_at=triggered_at or _utc_now(),
                    completed_at=completed_at,
                )
            )

    def row(self):
        with Database().start_db_session() as session:
            row = (
                session.query(TaskExecutionLog)
                .filter(TaskExecutionLog.entity_id == self.dataset_stable_id)
                .one()
            )
            session.expunge(row)
            return row

    def race(self):
        results = []
        barrier = threading.Barrier(2)

        def handle():
            try:
                barrier.wait(timeout=10)
                results.append(self.trigger())
            except Exception as error:  # pragma: no cover - surfaced via the assert
                results.append(error)

        threads = [threading.Thread(target=handle) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        return sorted(results, key=str)

    def status(self):
        with Database().start_db_session() as session:
            return [
                row.status
                for row in session.query(TaskExecutionLog).filter(
                    TaskExecutionLog.entity_id == self.dataset_stable_id
                )
            ]

    def trigger(self, dataset_stable_id=None):
        return main.parquet_build_trigger(
            _event({"gtfs_dataset_id": dataset_stable_id or self.dataset_stable_id})
        )

    def test_an_unconverted_dataset_is_queued_and_marked_triggered(self):
        self.assertEqual(self.trigger(), "started")

        args, kwargs = self.enqueue.call_args
        self.assertEqual(args, (self.feed_stable_id, self.dataset_stable_id))
        self.assertTrue(kwargs["require_queue"])
        self.assertEqual(kwargs["size"], Size.L)
        self.assertEqual(self.status(), ["triggered"])

    def test_a_converted_dataset_is_left_alone(self):
        expires = (datetime.now(timezone.utc) + timedelta(days=5)).isoformat()
        self.track("completed", {"base_url": "https://x", "expires_at": expires})

        self.assertEqual(self.trigger(), "already converted")
        self.enqueue.assert_not_called()

    def test_an_expired_dataset_is_converted_again(self):
        expires = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        self.track("completed", {"base_url": "https://x", "expires_at": expires})

        self.assertEqual(self.trigger(), "started")
        self.enqueue.assert_called_once()

    def test_a_running_build_is_left_alone(self):
        self.track("in_progress")

        self.assertEqual(self.trigger(), "already started")
        self.enqueue.assert_not_called()

    def test_a_stalled_build_is_started_again(self):
        self.track("in_progress", triggered_at=_utc_now() - timedelta(hours=2))

        self.assertEqual(self.trigger(), "started")
        self.enqueue.assert_called_once()

    def test_a_failed_build_is_started_again(self):
        self.track("failed")

        self.assertEqual(self.trigger(), "started")
        self.assertEqual(self.status(), ["triggered"])

    def test_a_failure_being_retried_is_left_alone(self):
        """The builder re-queued it on a larger worker; a second build would race it."""
        self.track("failed", {"final": False}, completed_at=_utc_now())

        self.assertEqual(self.trigger(), "already started")
        self.enqueue.assert_not_called()

    def test_a_retry_that_was_lost_is_started_again(self):
        self.track(
            "failed", {"final": False}, completed_at=_utc_now() - timedelta(hours=2)
        )

        self.assertEqual(self.trigger(), "started")
        self.enqueue.assert_called_once()

    def fail_attempts(self, count, finished_at):
        with Database().start_db_session() as session:
            for attempt in range(1, count + 1):
                session.add(
                    TaskExecutionAttempt(
                        task_name=main.CATALOG_TASK_NAME,
                        entity_id=self.dataset_stable_id,
                        run_id=main.PARQUET_CONVERTER_VERSION,
                        attempt=attempt,
                        status="failed",
                        started_at=finished_at,
                        finished_at=finished_at,
                    )
                )

    def test_a_dataset_that_keeps_failing_is_not_rebuilt_on_every_request(self):
        self.fail_attempts(main.MAX_ATTEMPTS, _utc_now() - timedelta(minutes=5))
        self.track("failed", {"final": True}, completed_at=_utc_now())

        self.assertEqual(self.trigger(), "retries spent")
        self.enqueue.assert_not_called()
        self.assertEqual(self.status(), ["failed"])

    def test_a_dataset_out_of_retries_is_tried_again_after_the_cool_down(self):
        long_ago = _utc_now() - main.CATALOG_RETRY_COOLDOWN - timedelta(hours=1)
        self.fail_attempts(main.MAX_ATTEMPTS, long_ago)
        self.track("failed", {"final": True}, completed_at=long_ago)

        self.assertEqual(self.trigger(), "started")
        self.enqueue.assert_called_once()

    def test_a_failure_under_the_cap_is_started_again(self):
        self.fail_attempts(main.MAX_ATTEMPTS - 1, _utc_now())
        self.track("failed", {"final": True}, completed_at=_utc_now())

        self.assertEqual(self.trigger(), "started")

    def test_a_rebuild_restarts_the_row_clock(self):
        """Otherwise the rebuild still reads as stalled, and is queued again."""
        long_ago = _utc_now() - timedelta(days=3)
        expires = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        self.track(
            "completed",
            {"expires_at": expires},
            triggered_at=long_ago,
            completed_at=long_ago,
        )

        self.assertEqual(self.trigger(), "started")

        row = self.row()
        self.assertEqual(row.status, "triggered")
        self.assertIsNone(row.completed_at)
        self.assertGreater(row.triggered_at, long_ago)
        self.assertEqual(self.trigger(), "already started")
        self.enqueue.assert_called_once()

    def test_two_requests_for_an_unconverted_dataset_queue_one_build(self):
        self.assertEqual(self.race(), ["already started", "started"])
        self.enqueue.assert_called_once()

    def test_two_requests_for_a_failed_build_queue_one_build(self):
        self.track("failed", completed_at=_utc_now() - timedelta(hours=2))

        self.assertEqual(self.race(), ["already started", "started"])
        self.enqueue.assert_called_once()

    def test_an_unknown_dataset_is_ignored(self):
        self.assertEqual(self.trigger("no-such-dataset"), "ignored")
        self.enqueue.assert_not_called()

    def test_a_failed_enqueue_marks_the_build_failed_and_is_redelivered(self):
        self.enqueue.side_effect = RuntimeError("no queue")

        with self.assertRaises(RuntimeError):
            self.trigger()
        self.assertEqual(self.status(), ["failed"])


class TestValidation(TriggerTestCase):
    """A dataset with a `garage_validation` task is validated alongside its conversion."""

    def setUp(self):
        super().setUp()
        self.validation_id = str(uuid.uuid4())
        with UsersDatabase().start_db_session() as session:
            dataset = session.get(UserDataset, self.dataset_id)
            session.add(
                UserTask(
                    id=self.validation_id,
                    user_id=self.user_id,
                    kind="garage_validation",
                    datasets=[dataset],
                )
            )
        self.validate = MagicMock()
        patcher = patch.object(
            main, "create_http_gtfs_validator_user_task", self.validate
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        super().tearDown()
        with Database().start_db_session() as session:
            for model in (TaskExecutionLog, TaskExecutionAttempt):
                session.query(model).filter(
                    model.entity_id == self.validation_id
                ).delete(synchronize_session=False)

    def validation_row(self):
        with Database().start_db_session() as session:
            row = (
                session.query(TaskExecutionLog)
                .filter(TaskExecutionLog.entity_id == self.validation_id)
                .one_or_none()
            )
            return (row.run_id, row.status, row.metadata_) if row else None

    def track(self, status, metadata=None, idle=timedelta(0)):
        tracker = main.TaskExecutionTracker(
            task_name="garage_validation",
            run_id="garage_validation",
            db_session=None,
        )
        with Database().start_db_session() as session:
            tracker.db_session = session
            tracker.start_run()
            tracker.mark_triggered(self.validation_id, metadata=metadata)
            session.query(TaskExecutionLog).filter(
                TaskExecutionLog.entity_id == self.validation_id
            ).update(
                {
                    "status": status,
                    "triggered_at": datetime.now(timezone.utc).replace(tzinfo=None)
                    - idle,
                },
                synchronize_session=False,
            )

    def request(self, validate=False):
        payload = {"user_dataset_id": self.dataset_id}
        if validate:
            payload["validate"] = True
        return main.parquet_build_trigger(_event(payload))

    def test_an_upload_starts_the_conversion_and_the_validation(self):
        self.assertEqual(
            main.parquet_build_trigger(_upload_event(self.user_id, self.dataset_id)),
            "started",
        )
        self.enqueue.assert_called_once()
        self.validate.assert_called_once()
        self.assertEqual(self.validate.call_args.args, (self.validation_id,))
        self.assertEqual(self.validate.call_args.kwargs["size"], Size.S)
        self.assertEqual(
            self.validation_row(), ("garage_validation", "triggered", {"size": "s"})
        )

    def test_sized_by_the_total_uncompressed_size(self):
        with patch.object(
            main, "_archive_bytes", return_value=(500_000_000, 800_000_000)
        ):
            self.request()
        self.assertEqual(self.validate.call_args.kwargs["size"], Size.M)

    def test_a_started_validation_is_not_started_again(self):
        self.request()
        self.request()
        self.validate.assert_called_once()

    def test_a_finished_validation_is_left_alone_without_the_users_request(self):
        self.track("completed")
        self.request()
        self.validate.assert_not_called()

    def test_the_users_request_validates_again(self):
        self.track("completed")
        self.assertEqual(self.request(validate=True), "restarted")
        self.validate.assert_called_once()
        self.enqueue.assert_not_called()
        self.assertEqual(self.validation_row()[1], "triggered")

    def test_the_users_request_retries_a_final_failure(self):
        self.track("failed", metadata={"final": True})
        self.assertEqual(self.request(validate=True), "restarted")
        self.validate.assert_called_once()

    def test_the_users_request_leaves_a_running_validation_alone(self):
        self.track("in_progress")
        self.assertEqual(self.request(validate=True), "already started")
        self.validate.assert_not_called()

    def test_a_stalled_validation_restarts_one_size_up(self):
        self.track("in_progress", metadata={"size": "s"}, idle=timedelta(hours=2))
        self.request()
        self.assertEqual(self.validate.call_args.kwargs["size"], Size.M)

    def test_a_validation_that_keeps_stalling_fails_for_good(self):
        for _ in range(main.validator_policy.MAX_ATTEMPTS):
            self.track("in_progress", metadata={"size": "s"}, idle=timedelta(hours=2))
            self.request()
        self.assertEqual(
            self.validate.call_count, main.validator_policy.MAX_ATTEMPTS - 1
        )
        _, status, metadata = self.validation_row()
        self.assertEqual((status, metadata), ("failed", {"final": True}))

    def start_validation(self):
        """The validation's own outcome; a plain request returns the conversion's."""
        return main.start_user_dataset_validation(
            main.UserDatasetRequest(self.dataset_id)
        )

    def attempts(self):
        with Database().start_db_session() as session:
            return (
                session.query(TaskExecutionAttempt)
                .filter(TaskExecutionAttempt.entity_id == self.validation_id)
                .count()
            )

    def test_a_validation_waiting_in_the_queue_is_sent_again_without_counting(self):
        for _ in range(main.validator_policy.MAX_ATTEMPTS + 1):
            self.track("triggered", metadata={"size": "m"}, idle=timedelta(hours=2))
            self.assertEqual(self.start_validation(), "requeued")
        self.assertEqual(
            self.validate.call_count, main.validator_policy.MAX_ATTEMPTS + 1
        )
        self.assertEqual(
            {call.kwargs["size"] for call in self.validate.call_args_list}, {Size.M}
        )
        self.assertEqual(self.attempts(), 0)
        self.assertEqual(self.validation_row()[1], "triggered")

    def test_the_users_request_after_a_final_failure_starts_a_new_round(self):
        for _ in range(main.validator_policy.MAX_ATTEMPTS):
            self.track("in_progress", metadata={"size": "s"}, idle=timedelta(hours=2))
            self.request()
        self.assertEqual(self.validation_row()[1], "failed")

        self.assertEqual(self.request(validate=True), "restarted")
        metadata = self.validation_row()[2]
        self.assertIn(main.validator_policy.ROUND_STARTED_KEY, metadata)

        # A stall in the new round is its first, not one more than the cap.
        self.track("in_progress", metadata=metadata, idle=timedelta(hours=2))
        self.assertEqual(self.start_validation(), "restarted")
        _, status, after = self.validation_row()
        self.assertEqual(status, "triggered")
        self.assertEqual(
            after[main.validator_policy.ROUND_STARTED_KEY],
            metadata[main.validator_policy.ROUND_STARTED_KEY],
        )

    def test_nothing_before_the_upload(self):
        self.blob._payload = None
        self.assertEqual(self.request(validate=True), "not uploaded")
        self.validate.assert_not_called()

    def test_a_failed_enqueue_leaves_the_validation_startable(self):
        self.validate.side_effect = RuntimeError("queue down")
        with self.assertRaises(RuntimeError):
            self.request(validate=True)
        self.assertIsNone(self.validation_row())
        self.validate.side_effect = None
        self.assertEqual(self.request(validate=True), "started")


class TestValidationRequests(unittest.TestCase):
    def test_a_validation_request_names_the_dataset(self):
        request = main.parse_request(
            {"user_dataset_id": "d", "validate": True}, {}, UPLOADS
        )
        self.assertEqual(request, main.UserDatasetRequest("d", revalidate=True))

    def test_a_plain_request_does_not_revalidate(self):
        request = main.parse_request({"user_dataset_id": "d"}, {}, UPLOADS)
        self.assertFalse(request.revalidate)

    def test_a_dataset_without_a_validation_task(self):
        with patch.object(main, "_user_task", return_value=None):
            self.assertEqual(
                main.start_user_dataset_validation(
                    main.UserDatasetRequest("d"), db_session=MagicMock()
                ),
                "no validation",
            )

    def test_the_archive_total(self):
        self.assertEqual(
            main._archive_bytes(FakeBlob(_zip(10, 5000, 30))), (5000, 5040)
        )
