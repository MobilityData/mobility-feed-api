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
"""Garage conversions: the builder's `{user_task_id}` request.

Storage, the users database and the tracker are faked; the archive is a real zip and is
really converted, as in test_main.
"""

import io
import json
import os
import shutil
import tempfile
import threading
import unittest
import zipfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import flask
import pytest

import main
import map_tiles
from gtfs_garage_core.tiles import find_tippecanoe
from shared.common.user_data_paths import task_files_prefix
from shared.helpers.sizing import Size
from test_main import FakeBlob, _zip_bytes

pytest.importorskip("duckdb")

USER = "user-1"
DATASET = "dataset-1"
TASK = "task-1"
OUTPUTS = "user-task-outputs"
PREFIX = task_files_prefix(USER, TASK)


class Store:
    """What the fake blobs report back to."""

    def __init__(self):
        self.uploaded = {}
        self.custom_times = {}
        self.events = []
        self.downloaded = []
        self.opened = []
        self.ranged = []
        self.deleted = []
        self.made_public = set()
        self.acl_error = None


class FakeOutputsBucket:
    def __init__(self, existing=()):
        self.name = OUTPUTS
        self.store = Store()
        self._existing = list(existing)

    def blob(self, name):
        return FakeBlob(name, self.store)

    def list_blobs(self, prefix):
        return [FakeBlob(n, self.store) for n in self._existing if n.startswith(prefix)]


class UserTaskTestCase(unittest.TestCase):
    archive = _zip_bytes()

    def setUp(self):
        self.outputs = FakeOutputsBucket()
        self.tracker = MagicMock()
        self.tracker.try_acquire.return_value = True
        self.tracker.attempts_since_success.return_value = 1
        self.session = MagicMock()
        self.source = MagicMock(return_value=(USER, DATASET))
        self.recorded = MagicMock()
        self.enqueue = MagicMock()
        self.delete_files = MagicMock(return_value=0)
        upload = FakeBlob("upload", Store(), self.archive)
        for target, value in (
            (main.user_data_storage, {"upload_blob": MagicMock(return_value=upload)}),
            (
                main.user_data_storage,
                {"task_outputs_bucket": MagicMock(return_value=self.outputs)},
            ),
            (main.user_data_storage, {"delete_task_files": self.delete_files}),
            (main, {"TaskExecutionTracker": MagicMock(return_value=self.tracker)}),
            (main, {"_user_task_source": self.source}),
            (main, {"_record_task_files": self.recorded}),
            (main, {"create_http_parquet_builder_user_task": self.enqueue}),
        ):
            for name, replacement in value.items():
                patcher = patch.object(target, name, replacement)
                patcher.start()
                self.addCleanup(patcher.stop)

    def build(self, service="parquet-builder-s-dev"):
        with patch.dict(os.environ, {"K_SERVICE": service, "ENVIRONMENT": "dev"}):
            return main.build_user_task(user_task_id=TASK, db_session=self.session)

    def fail_with(self, error, service="parquet-builder-s-dev"):
        with patch.object(main, "convert_table", side_effect=error):
            with self.assertRaises(type(error)):
                self.build(service)

    def failure_metadata(self):
        return [c.kwargs["metadata"] for c in self.tracker.mark_failed.call_args_list]


def _feed_bytes(members: dict) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for name, body in members.items():
            zf.writestr(name, body)
    return buffer.getvalue()


MAPPABLE_FEED = {
    "agency.txt": "agency_id,agency_name,agency_url,agency_timezone\n1,T,https://e.org,UTC\n",
    "routes.txt": "route_id,agency_id,route_short_name,route_type,route_color\nR1,1,1,3,FF0000\n",
    "trips.txt": "route_id,service_id,trip_id\nR1,WK,T1\n",
    "stop_times.txt": "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
    "T1,08:00:00,08:00:00,S1,1\nT1,08:05:00,08:05:00,S2,2\n",
    "stops.txt": "stop_id,stop_name,stop_lat,stop_lon\nS1,One,45.50,-73.50\nS2,Two,45.51,-73.52\n",
}


class TestUserTaskMapTiles(UserTaskTestCase):
    archive = _feed_bytes(MAPPABLE_FEED)

    def map_metadata(self):
        return self.tracker.mark_completed.call_args.kwargs["metadata"]["map"]

    @unittest.skipUnless(find_tippecanoe(), "tippecanoe is not installed")
    def test_builds_the_tiles_beside_the_parquet_and_names_them_in_the_manifest(self):
        self.build()

        uploaded = self.outputs.store.uploaded
        for name in ("routes.pmtiles", "stops.pmtiles", "routes.json"):
            self.assertIn(f"{PREFIX}pmtiles/{name}", uploaded)
        manifest = json.loads(uploaded[f"{PREFIX}manifest.json"])
        self.assertEqual(manifest["map"]["routes"], "pmtiles/routes.pmtiles")
        self.assertEqual(manifest["map"]["stops"], "pmtiles/stops.pmtiles")
        self.assertEqual(
            (
                self.map_metadata()["route_features"],
                self.map_metadata()["stop_features"],
            ),
            (1, 2),
        )
        _, _, _, written = self.recorded.call_args.args
        self.assertIn(f"{PREFIX}pmtiles/stops.pmtiles", written)

    @unittest.skipUnless(find_tippecanoe(), "tippecanoe is not installed")
    def test_the_manifest_goes_up_after_the_tiles(self):
        self.build()

        uploads = [name for kind, name in self.outputs.store.events if kind == "upload"]
        self.assertEqual(uploads[-1], f"{PREFIX}manifest.json")

    def test_a_failed_tile_build_still_publishes_the_dataset(self):
        with patch.object(map_tiles, "build_map", side_effect=RuntimeError("boom")):
            result = self.build()

        self.assertEqual(result["status"], "success")
        uploaded = self.outputs.store.uploaded
        self.assertFalse([name for name in uploaded if "/pmtiles/" in name])
        self.assertIn(f"{PREFIX}stop_times.parquet", uploaded)
        self.assertNotIn("map", json.loads(uploaded[f"{PREFIX}manifest.json"]))
        self.assertEqual(self.map_metadata(), {"error": "RuntimeError: boom"})
        self.tracker.mark_failed.assert_not_called()

    def test_a_failed_tile_upload_still_publishes_the_dataset(self):
        def upload(bucket, dest_prefix, path, folder=""):
            if folder:
                raise OSError("upload refused")
            return original(bucket, dest_prefix, path, folder)

        def build_tiles(parquet, destination, **kwargs):
            destination.mkdir(parents=True)
            (destination / "stops.pmtiles").write_bytes(b"tiles")
            built = MagicMock(routes=None, stops="stops.pmtiles", routes_json=None)
            return map_tiles.TilesResult(tiles=built)

        original = main._upload
        with patch.object(main, "_upload", side_effect=upload), patch.object(
            main, "build_tiles", side_effect=build_tiles
        ):
            result = self.build()

        self.assertEqual(result["status"], "success")
        self.assertEqual(self.map_metadata(), {"error": "OSError: upload refused"})
        _, _, _, written = self.recorded.call_args.args
        self.assertFalse([name for name in written if "/pmtiles/" in name])

    def test_catalog_builds_do_not_build_tiles(self):
        with patch.object(main, "build_tiles") as build_tiles:
            main._convert_and_publish(
                bucket=self.outputs,
                dest_prefix="mdb-1/mdb-1-1/parquet",
                label="mdb-1-1",
                workdir=Path(self.tmp()),
                plan=main._plan_from_archive_blob(
                    FakeBlob("upload", Store(), self.archive), Path(self.tmp())
                ),
                progress=MagicMock(),
                logger=MagicMock(),
                upload=lambda path: main._upload(
                    self.outputs, "mdb-1/mdb-1-1/parquet", path
                ),
            )

        build_tiles.assert_not_called()
        self.assertFalse([n for n in self.outputs.store.uploaded if "pmtiles" in n])

    def tmp(self):
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        return directory


class TestUserTaskWithoutStopPositions(UserTaskTestCase):
    def test_records_why_no_tiles_were_built(self):
        result = self.build()

        self.assertEqual(result["status"], "success")
        metadata = self.tracker.mark_completed.call_args.kwargs["metadata"]
        self.assertIn("error", metadata["map"])
        self.assertFalse([n for n in self.outputs.store.uploaded if "pmtiles" in n])


class TestSuccessfulUserTask(UserTaskTestCase):
    def test_writes_the_tables_and_manifest_to_the_task_folder(self):
        result = self.build()

        self.assertEqual(result["status"], "success")
        self.assertEqual(
            sorted(self.outputs.store.uploaded),
            [
                f"{PREFIX}agency.parquet",
                f"{PREFIX}manifest.json",
                f"{PREFIX}stops.parquet",
            ],
        )

    def test_outputs_are_neither_made_public_nor_given_an_expiry(self):
        """The bucket is readable by policy, and the retention purge deletes the files."""
        self.build()

        self.assertEqual(self.outputs.store.made_public, set())
        self.assertEqual(set(self.outputs.store.custom_times.values()), {None})

    def test_records_every_file_with_its_size_before_completing(self):
        order = MagicMock()
        order.attach_mock(self.recorded, "record")
        order.attach_mock(self.tracker.mark_completed, "complete")

        self.build()

        task_id, bucket, prefix, written = self.recorded.call_args.args
        self.assertEqual((task_id, bucket, prefix), (TASK, OUTPUTS, PREFIX))
        self.assertEqual(written.keys(), self.outputs.store.uploaded.keys())
        for name, size in written.items():
            self.assertEqual(size, len(self.outputs.store.uploaded[name]))
        self.assertEqual(
            [name for name, *_ in order.mock_calls], ["record", "complete"]
        )

    def test_is_tracked_as_the_garage_task(self):
        self.build()

        _, kwargs = main.TaskExecutionTracker.call_args
        self.assertEqual(kwargs["task_name"], "garage")
        self.assertEqual(kwargs["run_id"], main.PARQUET_CONVERTER_VERSION)
        metadata = self.tracker.mark_completed.call_args.kwargs["metadata"]
        self.assertEqual(metadata["phase"], main.PHASE_DONE)
        self.assertEqual(
            [table["name"] for table in metadata["tables"]], ["agency", "stops"]
        )

    def test_removes_files_a_previous_run_left(self):
        self.outputs._existing = [f"{PREFIX}old.parquet"]

        self.build()

        self.assertEqual(self.outputs.store.deleted, [f"{PREFIX}old.parquet"])

    def test_a_task_that_failed_for_good_is_not_run_again(self):
        """A late duplicate of its task must not turn a failure the user saw back into running."""
        self.tracker.try_acquire.return_value = False
        self.tracker.get_entity.return_value = MagicMock(
            status="failed", metadata_={"final": True}
        )

        result = self.build()

        self.assertEqual((result["status"], result["reason"]), ("skipped", "failed"))
        self.assertEqual(
            self.tracker.try_acquire.call_args.kwargs["final_failure_key"], "final"
        )
        self.assertEqual(self.outputs.store.uploaded, {})

    def test_heartbeats_record_the_worker_size(self):
        """The trigger restarts a stalled build one size up from this."""
        self.build(service="parquet-builder-m-dev")

        sizes = {
            c.kwargs["metadata"].get("size")
            for c in self.tracker.heartbeat.call_args_list
        }
        self.assertEqual(sizes, {"m"})

    def test_a_refused_claim_does_nothing(self):
        self.tracker.try_acquire.return_value = False

        result = self.build()

        self.assertEqual(result["status"], "skipped")
        self.assertEqual(self.outputs.store.uploaded, {})
        self.source.assert_not_called()


class TestFailedUserTask(UserTaskTestCase):
    def test_a_deleted_task_fails_for_good(self):
        self.source.return_value = None

        with self.assertRaises(main.UserTaskGone):
            self.build()

        self.assertEqual(self.failure_metadata(), [{"final": True}])
        self.enqueue.assert_not_called()

    def test_an_unreadable_upload_fails_for_good(self):
        self.archive_blob = FakeBlob("upload", Store(), b"not a zip")
        main.user_data_storage.upload_blob.return_value = self.archive_blob

        with self.assertRaises(Exception):
            self.build()

        self.assertEqual(self.failure_metadata(), [{"final": True}])
        self.enqueue.assert_not_called()

    def test_running_out_of_memory_retries_one_size_up(self):
        order = MagicMock()
        order.attach_mock(self.tracker.mark_failed, "fail")
        order.attach_mock(self.enqueue, "enqueue")

        self.fail_with(MemoryError())

        self.assertEqual(self.failure_metadata(), [{"final": False, "size": "m"}])
        self.enqueue.assert_called_once()
        attempt = self.tracker.record_attempt.call_args.kwargs
        self.assertEqual(attempt["escalated_to"], "m")
        self.assertEqual(self.enqueue.call_args.args, (TASK,))
        self.assertEqual(self.enqueue.call_args.kwargs["size"], Size.M)
        # The next worker's claim is only granted on a failed row.
        self.assertEqual([name for name, *_ in order.mock_calls], ["fail", "enqueue"])

    def test_running_out_of_memory_on_the_largest_worker_is_final(self):
        self.fail_with(MemoryError(), service="parquet-builder-l-dev")

        self.assertEqual(self.failure_metadata(), [{"final": True}])
        self.enqueue.assert_not_called()

    def test_a_retry_that_cannot_be_queued_becomes_final(self):
        self.enqueue.side_effect = RuntimeError("queue unavailable")

        self.fail_with(MemoryError())

        self.assertEqual(
            self.failure_metadata(),
            [{"final": False, "size": "m"}, {"final": True}],
        )

    def test_the_output_of_a_task_deleted_while_it_ran_is_removed(self):
        self.source.side_effect = [(USER, DATASET), None]

        self.fail_with(ValueError("boom"))

        self.delete_files.assert_called_once_with(USER, TASK)

    def test_the_output_of_a_live_task_is_kept(self):
        self.fail_with(ValueError("boom"))

        self.delete_files.assert_not_called()


class TestHandlerRoutesUserTasks(unittest.TestCase):
    def _call(self, payload):
        with flask.Flask(__name__).test_request_context(json=payload):
            return main.build_parquet_handler(flask.request)

    def test_a_user_task_request_builds_the_user_task(self):
        with patch.object(
            main, "build_user_task", return_value={"status": "success"}
        ) as build:
            self.assertEqual(self._call({"user_task_id": TASK})["status"], "success")
        build.assert_called_once_with(user_task_id=TASK, variant_basis=None)

    def test_a_failed_user_task_still_answers_200(self):
        with patch.object(main, "build_user_task", side_effect=ValueError("boom")):
            self.assertEqual(self._call({"user_task_id": TASK})["status"], "error")

    def test_a_malformed_user_task_id_is_refused(self):
        with patch.object(main, "build_user_task") as build:
            self.assertEqual(self._call({"user_task_id": 3})["status"], "error")
        build.assert_not_called()


USERS_TEST_DATABASE_URL = os.getenv(
    "TEST_USERS_DATABASE_URL",
    "postgresql://postgres:postgres@localhost:54320/MobilityDatabaseUsersTest",
)


class TestUsersDatabase(unittest.TestCase):
    """The two users database queries, against the real test database."""

    @classmethod
    def setUpClass(cls):
        from shared.database.users_database import UsersDatabase

        UsersDatabase.instance = None
        UsersDatabase.initialized = False
        try:
            cls.db = UsersDatabase(users_database_url=USERS_TEST_DATABASE_URL)
            with cls.db.start_db_session() as session:
                session.execute(main.UserTask.__table__.select().limit(1))
        except (
            Exception
        ) as error:  # pragma: no cover - depends on the local environment
            UsersDatabase.instance = None
            UsersDatabase.initialized = False
            raise unittest.SkipTest(f"users test database unavailable: {error}")

    @classmethod
    def tearDownClass(cls):
        from shared.database.users_database import UsersDatabase

        UsersDatabase.instance = None
        UsersDatabase.initialized = False

    def setUp(self):
        from shared.users_database_gen.sqlacodegen_models import AppUser, UserDataset

        self.user_id = f"user-{uuid.uuid4().hex}"
        self.task_id = str(uuid.uuid4())
        self.dataset_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc)
        with self.db.start_db_session() as session:
            session.add(AppUser(id=self.user_id, email=f"{self.user_id}@example.com"))
            session.flush()
            dataset = UserDataset(
                id=self.dataset_id,
                user_id=self.user_id,
                filename="feed.zip",
                url="https://example.org/feed.zip",
                size_bytes=10,
                created_at=now,
            )
            session.add(
                main.UserTask(
                    id=self.task_id,
                    user_id=self.user_id,
                    kind="garage",
                    created_at=now,
                    datasets=[dataset],
                )
            )

    def tearDown(self):
        from shared.users_database_gen.sqlacodegen_models import AppUser

        with self.db.start_db_session() as session:
            session.query(AppUser).filter(AppUser.id == self.user_id).delete(
                synchronize_session=False
            )

    def _files(self):
        with self.db.start_db_session() as session:
            return sorted(
                (row.filename, row.url, row.size_bytes)
                for row in session.query(main.UserTaskFile).filter(
                    main.UserTaskFile.task_id == self.task_id
                )
            )

    def test_finds_the_owner_and_dataset_of_a_task(self):
        self.assertEqual(
            main._user_task_source(self.task_id), (self.user_id, self.dataset_id)
        )

    def test_an_unknown_task_has_no_source(self):
        self.assertIsNone(main._user_task_source(str(uuid.uuid4())))

    def test_records_the_files_relative_to_the_task_folder(self):
        prefix = task_files_prefix(self.user_id, self.task_id)
        main._record_task_files(
            self.task_id, OUTPUTS, prefix, {f"{prefix}stops.parquet": 5}
        )
        main._record_task_files(
            self.task_id,
            OUTPUTS,
            prefix,
            {f"{prefix}manifest.json": 2, f"{prefix}stops.parquet": 7},
        )

        base = f"https://storage.googleapis.com/{OUTPUTS}/{prefix}"
        self.assertEqual(
            self._files(),
            [
                ("manifest.json", f"{base}manifest.json", 2),
                ("stops.parquet", f"{base}stops.parquet", 7),
            ],
            "a rerun replaces the files of the previous run",
        )

    def test_recording_files_of_a_deleted_task_fails(self):
        with self.assertRaises(main.UserTaskGone):
            main._record_task_files(str(uuid.uuid4()), OUTPUTS, "p/", {"p/a": 1})

    def test_recording_waits_for_a_delete_under_way_and_finds_the_task_gone(self):
        """The API's delete locks the task before removing its files."""
        results = []
        prefix = task_files_prefix(self.user_id, self.task_id)

        def record():
            try:
                main._record_task_files(
                    self.task_id, OUTPUTS, prefix, {f"{prefix}a": 1}
                )
                results.append("recorded")
            except Exception as error:
                results.append(error)

        with self.db.start_db_session() as session:
            session.query(main.UserTask).filter(
                main.UserTask.id == self.task_id
            ).with_for_update().one()
            thread = threading.Thread(target=record)
            thread.start()
            thread.join(timeout=1)
            self.assertTrue(thread.is_alive(), "recording must wait for the delete")
            session.query(main.UserTask).filter(
                main.UserTask.id == self.task_id
            ).delete(synchronize_session=False)
        thread.join(timeout=10)

        self.assertEqual(len(results), 1, results)
        self.assertIsInstance(results[0], main.UserTaskGone)
