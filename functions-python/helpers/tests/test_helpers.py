import hashlib
import os
import tempfile
import unittest
from unittest.mock import Mock, MagicMock
from unittest.mock import patch

import pytest
import urllib3_mock

from utils import (
    create_bucket,
    download_and_get_hash,
    download_url_content,
    detect_encoding,
)

responses = urllib3_mock.Responses("requests.packages.urllib3")
expected_user_agent = (
    "Mozilla/5.0 (Linux; Android 6.0; Nexus 5 Build/MRA58N) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Mobile Safari/537.36"
)


class TestHelpers(unittest.TestCase):
    @patch("google.cloud.storage.Client")
    def test_create_bucket(self, mock_storage_client):
        mock_bucket = Mock()
        mock_storage_client.return_value.lookup_bucket.return_value = None
        mock_storage_client.return_value.create_bucket.return_value = mock_bucket

        create_bucket("test-bucket")

        mock_storage_client.return_value.lookup_bucket.assert_called_once_with(
            "test-bucket"
        )
        mock_storage_client.return_value.create_bucket.assert_called_once_with(
            "test-bucket"
        )

    @patch("google.cloud.storage.Client")
    def test_create_bucket_already_exists(self, mock_storage_client):
        mock_bucket = Mock()
        mock_storage_client.return_value.lookup_bucket.return_value = {}
        mock_storage_client.return_value.create_bucket.return_value = mock_bucket

        create_bucket("test-bucket")

        mock_storage_client.return_value.lookup_bucket.assert_called_once_with(
            "test-bucket"
        )
        mock_storage_client.return_value.create_bucket.assert_not_called()

    @patch("shared.common.config_reader.get_config_value", return_value=None)
    def test_download_and_get_hash(self, mock_get_config):
        mock_binary_data = b"file content data"
        expected_hash = hashlib.sha256(mock_binary_data).hexdigest()
        file_path = "file_path"

        mock_response = MagicMock()
        mock_response.read.side_effect = [mock_binary_data, b""]
        mock_response.status = 200
        mock_response.__enter__.return_value = mock_response

        with patch("urllib3.PoolManager.request", return_value=mock_response):
            result = download_and_get_hash("test.com", file_path, "sha256")
            self.assertEqual(
                result,
                expected_hash,
                msg=f"Hash mismatch: got {result}," f" but expected {expected_hash}",
            )
            if os.path.exists(file_path):
                os.remove(file_path)

    @patch("shared.common.config_reader.get_config_value", return_value=None)
    def test_download_and_get_hash_auth_type_header(self, mock_get_config):
        """
        Test the download_and_get_hash function for authentication type 2 (headers).
        This test verifies that the download_and_get_hash function correctly handles authentication type 2,
        where the credentials are passed in the headers. It mocks the necessary components and checks that
        the request is made with the appropriate headers.
        """
        mock_binary_data = b"binary data for auth type 2"
        expected_hash = hashlib.sha256(mock_binary_data).hexdigest()
        file_path = "test_file.txt"
        url = "https://test.com"
        api_key_parameter_name = "Authorization"
        credentials = "Bearer token123"

        mock_response = MagicMock()
        mock_response.status = 200
        mock_response.read.side_effect = [mock_binary_data, b""]
        mock_response.__enter__.return_value = mock_response

        with patch(
            "urllib3.PoolManager.request", return_value=mock_response
        ) as mock_request:
            result_hash = download_and_get_hash(
                url=url,
                file_path=file_path,
                authentication_type=2,
                api_key_parameter_name=api_key_parameter_name,
                credentials=credentials,
            )

            self.assertEqual(
                result_hash,
                expected_hash,
                msg=f"Hash mismatch: got {result_hash},"
                f" but expected {expected_hash}",
            )

            mock_request.assert_called_with(
                "GET",
                url,
                preload_content=False,
                headers={
                    "User-Agent": expected_user_agent,
                    "Referer": url,
                    api_key_parameter_name: credentials,
                },
                redirect=True,
            )

            if os.path.exists(file_path):
                os.remove(file_path)

    @patch("shared.common.config_reader.get_config_value", return_value=None)
    def test_download_and_get_hash_auth_type_api_key(self, mock_get_config):
        """
        Test the download_and_get_hash function for authentication type 1 (API key).
        """
        mock_binary_data = b"binary data for auth type 1"
        expected_hash = hashlib.sha256(mock_binary_data).hexdigest()
        file_path = "test_file.txt"
        base_url = "https://test.com"
        api_key_parameter_name = "api_key"
        credentials = "key123"
        modified_url = f"{base_url}?{api_key_parameter_name}={credentials}"

        mock_response = MagicMock()
        mock_response.read.side_effect = [mock_binary_data, b""]
        mock_response.status = 200
        mock_response.release_conn = MagicMock()
        mock_response.__enter__.return_value = mock_response

        mock_http = MagicMock()
        mock_http.request.return_value = mock_response
        mock_http.__enter__.return_value = mock_http

        with patch("urllib3.PoolManager", return_value=mock_http):
            result_hash = download_and_get_hash(
                url=base_url,
                file_path=file_path,
                authentication_type=1,
                api_key_parameter_name=api_key_parameter_name,
                credentials=credentials,
            )

            self.assertEqual(
                result_hash,
                expected_hash,
                msg=f"Hash mismatch: got {result_hash}, but expected {expected_hash}",
            )

            mock_http.request.assert_called_with(
                "GET",
                modified_url,
                preload_content=False,
                headers={"User-Agent": expected_user_agent, "Referer": base_url},
                redirect=True,
            )

        if os.path.exists(file_path):
            os.remove(file_path)

    @patch("shared.common.config_reader.get_config_value", return_value=None)
    def test_download_and_get_hash_exception(self, mock_get_config):
        file_path = "test_file.txt"
        url = "https://test.com/"

        with patch(
            "urllib3.PoolManager.request", side_effect=Exception("Network error")
        ):
            with pytest.raises(Exception) as exec_info:
                download_and_get_hash(url, file_path, "sha256", 8192)
                self.assertEqual("Network error", str(exec_info.value))

        if os.path.exists(file_path):
            os.remove(file_path)

    @patch("requests.Session.get")
    def test_download_url_content_success(self, mock_get):
        expected_content = b"test content"
        mock_get.return_value = MagicMock(status_code=200, content=expected_content)

        result = download_url_content("https://example.com")
        self.assertEqual(
            result, expected_content, "Content should match the expected content"
        )

    @patch("requests.Session.get")
    def test_download_url_content_failure(self, mock_get):
        mock_get.side_effect = Exception("Failed to download")

        with self.assertRaises(Exception) as context:
            download_url_content("https://example.com")
        self.assertEqual(
            str(context.exception),
            "Failed to download",
            "Should raise the correct exception",
        )

    @patch.dict(
        os.environ,
        {
            "GOOGLE_APPLICATION_CREDENTIALS": "test",
        },
    )
    def test_create_http_task(self):
        from utils import create_http_task

        client = MagicMock()
        body = b"test"
        url = "test"
        create_http_task(client, body, url, "test", "test", "test")
        client.create_task.assert_called_once()

    @patch.dict(
        os.environ,
        {
            "PMTILES_BUILDER_QUEUE": "pmtiles-queue",
            "PROJECT_ID": "my-project",
            "GCP_REGION": "northamerica-northeast1",
            "ENVIRONMENT": "dev",
        },
        clear=False,
    )
    @patch("utils.create_http_task")
    @patch("google.cloud.tasks_v2.CloudTasksClient")
    def test_create_http_pmtiles_builder_task(
        self, mock_client_cls, mock_create_http_task
    ):
        from utils import create_http_pmtiles_builder_task
        import json

        client_instance = MagicMock()
        mock_client_cls.return_value = client_instance
        stable_id = "feed-456"
        dataset_stable_id = "dataset-def"
        create_http_pmtiles_builder_task(
            stable_id=stable_id, dataset_stable_id=dataset_stable_id
        )
        mock_client_cls.assert_called_once()
        self.assertEqual(mock_create_http_task.call_count, 1)
        args, _ = mock_create_http_task.call_args
        payload = json.loads(args[1].decode("utf-8"))
        self.assertEqual(
            payload,
            {"feed_stable_id": stable_id, "dataset_stable_id": dataset_stable_id},
        )
        self.assertEqual(
            args[2],
            "https://northamerica-northeast1-my-project.cloudfunctions.net/pmtiles-builder-dev",
        )
        self.assertEqual(args[3], "my-project")
        self.assertEqual(args[4], "northamerica-northeast1")
        self.assertEqual(args[5], "pmtiles-queue")


class TestParquetBuilderTask(unittest.TestCase):
    """The enqueue is what the Operations API records `preparing` on the strength of."""

    ENV = {
        "PARQUET_BUILDER_QUEUE_S": "parquet-queue-s",
        "PARQUET_BUILDER_QUEUE_M": "parquet-queue-m",
        "PARQUET_BUILDER_QUEUE_L": "parquet-queue-l",
        "PROJECT_ID": "my-project",
        "GCP_REGION": "northamerica-northeast1",
        "ENVIRONMENT": "dev",
    }

    @patch.dict(os.environ, ENV, clear=False)
    @patch("shared.common.gcp_utils.create_http_task_with_name")
    @patch("google.cloud.tasks_v2.CloudTasksClient")
    def test_sends_the_build_request(self, mock_client_cls, mock_create_task):
        from utils import create_http_parquet_builder_task
        import json

        mock_client_cls.return_value = MagicMock()

        create_http_parquet_builder_task("mdb-1210", "mdb-1210-202402121801")

        _, kwargs = mock_create_task.call_args
        self.assertEqual(
            json.loads(kwargs["body"].decode("utf-8")),
            {
                "feed_stable_id": "mdb-1210",
                "dataset_stable_id": "mdb-1210-202402121801",
                "force": False,
                "retention_days": None,
                # The routing decision travels with the task so the builder can record
                # why it ran where it did, without re-deriving it.
                "variant_basis": None,
                "override": None,
            },
        )
        self.assertEqual(
            kwargs["url"],
            "https://northamerica-northeast1-my-project.cloudfunctions.net/"
            "parquet-builder-l-dev",
        )
        self.assertEqual(kwargs["queue_name"], "parquet-queue-l")

    @patch.dict(os.environ, ENV, clear=False)
    @patch("shared.common.gcp_utils.create_http_task_with_name")
    @patch("google.cloud.tasks_v2.CloudTasksClient")
    def test_the_task_is_unnamed_so_a_retry_is_never_deduplicated_away(
        self, mock_client_cls, mock_create_task
    ):
        """A name stays reserved after the task completes, so a retry looks like a
        duplicate and is dropped."""
        from utils import create_http_parquet_builder_task

        mock_client_cls.return_value = MagicMock()

        create_http_parquet_builder_task("mdb-1210", "mdb-1210-202402121801")

        _, kwargs = mock_create_task.call_args
        self.assertIsNone(kwargs["task_name"])
        self.assertTrue(kwargs["raise_on_error"])

    @patch.dict(os.environ, ENV, clear=False)
    @patch("shared.common.gcp_utils.create_http_task_with_name")
    @patch("google.cloud.tasks_v2.CloudTasksClient")
    def test_a_failed_enqueue_reaches_the_caller(
        self, mock_client_cls, mock_create_task
    ):
        """Silence here would leave the dataset reporting `preparing` forever."""
        from utils import create_http_parquet_builder_task

        mock_client_cls.return_value = MagicMock()
        mock_create_task.side_effect = RuntimeError("queue unavailable")

        with self.assertRaises(RuntimeError):
            create_http_parquet_builder_task("mdb-1210", "mdb-1210-202402121801")

    @patch.dict(
        os.environ,
        {k: v for k, v in ENV.items() if k != "PARQUET_BUILDER_QUEUE_L"},
        clear=True,
    )
    @patch("shared.common.gcp_utils.create_http_task_with_name")
    @patch("google.cloud.tasks_v2.CloudTasksClient")
    def test_no_queue_configured_is_a_logged_no_op(
        self, mock_client_cls, mock_create_task
    ):
        """Local runs have no queue; the builder is invoked by hand there."""
        from utils import create_http_parquet_builder_task

        mock_client_cls.return_value = MagicMock()

        create_http_parquet_builder_task("mdb-1210", "mdb-1210-202402121801")

        mock_create_task.assert_not_called()

    @patch.dict(os.environ, ENV, clear=False)
    @patch("shared.common.gcp_utils.create_http_task_with_name")
    @patch("google.cloud.tasks_v2.CloudTasksClient")
    def test_each_size_has_its_own_queue_and_target(
        self, mock_client_cls, mock_create_task
    ):
        """Separate queues are the point: large builds must not fill the dispatch
        slots in front of small ones."""
        from utils import create_http_parquet_builder_task
        from sizing import Size

        mock_client_cls.return_value = MagicMock()

        for size, queue, target in (
            (Size.S, "parquet-queue-s", "parquet-builder-s-dev"),
            (Size.M, "parquet-queue-m", "parquet-builder-m-dev"),
            (Size.L, "parquet-queue-l", "parquet-builder-l-dev"),
        ):
            with self.subTest(size=size):
                mock_create_task.reset_mock()
                create_http_parquet_builder_task("mdb-1210", "mdb-1210-1", size=size)

                _, kwargs = mock_create_task.call_args
                self.assertEqual(kwargs["queue_name"], queue)
                self.assertTrue(kwargs["url"].endswith(target), kwargs["url"])

    @patch.dict(os.environ, ENV, clear=False)
    @patch("shared.common.gcp_utils.create_http_task_with_name")
    @patch("google.cloud.tasks_v2.CloudTasksClient")
    def test_a_user_task_goes_to_the_same_workers(
        self, mock_client_cls, mock_create_task
    ):
        from utils import create_http_parquet_builder_user_task
        from sizing import Size
        import json

        mock_client_cls.return_value = MagicMock()

        create_http_parquet_builder_user_task(
            "task-1", size=Size.S, variant_basis="auto"
        )

        _, kwargs = mock_create_task.call_args
        self.assertEqual(
            json.loads(kwargs["body"].decode("utf-8")),
            {"user_task_id": "task-1", "variant_basis": "auto"},
        )
        self.assertEqual(kwargs["queue_name"], "parquet-queue-s")
        self.assertTrue(kwargs["url"].endswith("parquet-builder-s-dev"))
        self.assertTrue(kwargs["raise_on_error"])

    @patch.dict(
        os.environ,
        {k: v for k, v in ENV.items() if k != "PARQUET_BUILDER_QUEUE_L"},
        clear=True,
    )
    @patch("shared.common.gcp_utils.create_http_task_with_name")
    @patch("google.cloud.tasks_v2.CloudTasksClient")
    def test_a_user_task_without_a_queue_raises(
        self, mock_client_cls, mock_create_task
    ):
        """The trigger has recorded the task as started; skipping would strand it."""
        from utils import create_http_parquet_builder_user_task

        with self.assertRaises(RuntimeError):
            create_http_parquet_builder_user_task("task-1")
        mock_create_task.assert_not_called()

    @patch.dict(os.environ, ENV, clear=False)
    @patch("shared.common.gcp_utils.create_http_task_with_name")
    @patch("google.cloud.tasks_v2.CloudTasksClient")
    def test_no_size_routes_to_the_largest(self, mock_client_cls, mock_create_task):
        """A caller that has not measured anything must not land on a worker that
        cannot finish the job."""
        from utils import create_http_parquet_builder_task

        mock_client_cls.return_value = MagicMock()

        create_http_parquet_builder_task("mdb-1210", "mdb-1210-1")

        _, kwargs = mock_create_task.call_args
        self.assertEqual(kwargs["queue_name"], "parquet-queue-l")


class TestCreateHttpTaskWithName(unittest.TestCase):
    def _call(self, client, **kwargs):
        from shared.common.gcp_utils import create_http_task_with_name
        from google.cloud import tasks_v2

        return create_http_task_with_name(
            client=client,
            body=b"{}",
            url="https://example.test/f",
            project_id="my-project",
            gcp_region="northamerica-northeast1",
            queue_name="a-queue",
            task_name=None,
            task_time=None,
            http_method=tasks_v2.HttpMethod.POST,
            **kwargs,
        )

    def test_errors_are_swallowed_by_default(self):
        client = MagicMock()
        client.create_task.side_effect = RuntimeError("queue unavailable")

        self._call(client)

    def test_raise_on_error_propagates(self):
        client = MagicMock()
        client.create_task.side_effect = RuntimeError("queue unavailable")

        with self.assertRaises(RuntimeError):
            self._call(client, raise_on_error=True)

    def test_an_existing_task_is_never_an_error(self):
        """The task this one duplicates is already queued, which is the point."""
        client = MagicMock()
        client.create_task.side_effect = RuntimeError("Requested entity already exists")

        self._call(client, raise_on_error=True)


class TestDetectEncoding(unittest.TestCase):
    def test_utf8_encoding(self):
        with tempfile.NamedTemporaryFile(delete=False, mode="w", encoding="utf-8") as f:
            f.write("\ufeff")  # Write BOM
            f.write("col1,col2\nval1,val2\n")
            fname = f.name
        enc = detect_encoding(fname)
        self.assertEqual(enc, "utf-8-sig")
        os.remove(fname)

    # Add a non-ASCII character (e.g., é, ü, ñ) to the test data
    def test_utf8_encoding_non_ascii(self):
        with tempfile.NamedTemporaryFile(delete=False, mode="w", encoding="utf-8") as f:
            f.write("col1,col2\nval1,valü2\n")  # ü is non-ASCII
            fname = f.name
        enc = detect_encoding(fname)
        self.assertEqual(enc, "utf-8-sig")
        os.remove(fname)

    def test_latin1_encoding(self):
        # Use a longer string with several Latin-1 characters
        latin1_text = "col1,col2\nvalñ,valö,valü,valé,valà,valç,valø\n"
        with tempfile.NamedTemporaryFile(
            delete=False, mode="w", encoding="latin1"
        ) as f:
            f.write(latin1_text)
            fname = f.name
        enc = detect_encoding(fname)
        # Multiple encodings can represent Latin-1 characters, this is a safe considering changes in the OS
        # and charset_normalizer library
        self.assertIn(
            enc, ["latin_1", "iso-8859-1", "windows-1252", "latin1", "cp1250"]
        )
        os.remove(fname)

    def test_encoding_detection_failure(self):
        # Write some random bytes that charset_normalizer can't detect
        with tempfile.NamedTemporaryFile(delete=False, mode="wb") as f:
            f.write(b"\x00\x01\x02\x03\x04")
            fname = f.name
        enc = detect_encoding(fname)
        self.assertEqual(enc, "utf-8-sig")
        os.remove(fname)


def test_validator_task_without_its_queue_raises():
    from shared.helpers.sizing import Size
    from utils import create_http_gtfs_validator_task

    with patch.dict(os.environ, {}, clear=True):
        with pytest.raises(RuntimeError, match="GTFS_VALIDATOR_QUEUE_M"):
            create_http_gtfs_validator_task("mdb-1", "mdb-1-202601010000", Size.M)


def test_validator_user_task_goes_to_the_user_dataset_route_of_its_size():
    import json

    from shared.helpers.sizing import Size
    from utils import create_http_gtfs_validator_user_task

    env = {
        "GTFS_VALIDATOR_QUEUE_L": "queue-l",
        "ENVIRONMENT": "dev",
        "PROJECT_ID": "p",
        "PROJECT_NUMBER": "123",
        "GCP_REGION": "r",
    }
    with patch.dict(os.environ, env, clear=True), patch(
        "google.cloud.tasks_v2.CloudTasksClient"
    ), patch("shared.common.gcp_utils.create_http_task_with_name") as create:
        create_http_gtfs_validator_user_task("task-1", Size.L, variant_basis="auto")

    kwargs = create.call_args.kwargs
    assert kwargs["queue_name"] == "queue-l"
    assert kwargs["url"] == (
        "https://gtfs-validator-l-dev-123.r.run.app/tasks/validate-user-dataset"
    )
    assert kwargs["oidc_audience"] == "https://gtfs-validator-l-dev-123.r.run.app"
    assert json.loads(kwargs["body"]) == {
        "user_task_id": "task-1",
        "variant_basis": "auto",
    }


def test_validator_user_task_without_its_queue_raises():
    from shared.helpers.sizing import Size
    from utils import create_http_gtfs_validator_user_task

    with patch.dict(os.environ, {}, clear=True):
        with pytest.raises(RuntimeError, match="GTFS_VALIDATOR_QUEUE_S"):
            create_http_gtfs_validator_user_task("task-1", Size.S)
