import os
import unittest
from unittest.mock import call, patch

import faker
from requests import RequestException

from gbfs_data_processor import GBFSDataProcessor
from gbfs_utils import VALIDATOR_URL, VALIDATOR_TIMEOUT_SECONDS, VALIDATOR_USER_AGENT
from shared.database.database import with_db_session
from shared.database_gen.sqlacodegen_models import Gbfsfeed
from test_shared.test_utils.database_utils import (
    default_db_url,
    clean_testing_db,
)


def mock_fetch_gbfs_data(url):
    # Return different data based on the URL
    if "gbfs.json" in url:
        return {
            "data": {
                "feeds": [
                    {
                        "name": "system_information",
                        "url": "https://example.com/system_information.json",
                    },
                    {
                        "name": "vehicle_status",
                        "url": "https://example.com/vehicle_status.json",
                    },
                    {
                        "name": "gbfs_versions",
                        "url": "https://example.com/gbfs_versions.json",
                    },
                ]
            },
            "version": "2.2",
        }
    elif "gbfs_versions.json" in url:
        return {
            "data": {
                "versions": [
                    {"version": "2.2", "url": "https://example.com/2.2/gbfs.json"},
                    {"version": "2.1", "url": "https://example.com/2.1/gbfs.json"},
                ]
            }
        }
    else:
        # Default case: return an empty dictionary
        return {}


def vehicle_error(index: int) -> dict:
    path = f"#/data/vehicles/{index}/is_reserved"
    return {
        "keyword": "type",
        "instancePath": path,
        "schemaPath": "#/properties/data/properties/vehicles/items/properties/is_reserved",
        "message": f"{path}: expected type: Boolean, found: Integer",
    }


def validated_file(name, language=None, errors=None, system_errors=None):
    return {
        "name": name,
        "url": f"https://example.com/{language or 'x'}/{name}.json",
        "version": "2.2",
        "language": language,
        "errors": errors or [],
        "schema": {},
        "systemErrors": system_errors or [],
    }


VALIDATION_RESULT = {
    "summary": {
        "validatorVersion": "3.1.0",
        "files": [
            validated_file("gbfs"),
            validated_file(
                "gbfs_versions",
                "en",
                system_errors=[{"error": "HTTP_ERROR_404", "message": "Not found"}],
            ),
            validated_file(
                "system_information",
                "en",
                [
                    {
                        "keyword": "required",
                        "instancePath": "#/data",
                        "schemaPath": "#/properties/data",
                        "message": "#/data: required key [rental_apps] not found",
                    }
                ],
            ),
            validated_file(
                "vehicle_status", "en", [vehicle_error(0), vehicle_error(1)]
            ),
            validated_file("vehicle_status", "fr", [vehicle_error(0)]),
        ],
    }
}


def mock_get_request_metadata(*args, **kwargs):
    return {
        "latency": 100,
        "status_code": 200,
        "response_size_bytes": 1000,
    }


class TestGbfsDataProcessor(unittest.TestCase):
    def setUp(self):
        clean_testing_db()
        self.faker = faker.Faker()
        self.stable_id = "test_stable_id"
        self.feed_id = self.faker.uuid4(cast_to=str)
        self.processor = GBFSDataProcessor(
            stable_id=self.stable_id, feed_id=self.feed_id
        )

    @with_db_session(db_url=default_db_url)
    @patch("gbfs_data_processor.create_http_task")
    @patch("gbfs_data_processor.tasks_v2")
    @patch(
        "gbfs_data_processor.GBFSEndpoint.get_request_metadata",
        side_effect=mock_get_request_metadata,
    )
    @patch("google.cloud.storage.Client")
    @patch("gbfs_data_processor.fetch_gbfs_data", side_effect=mock_fetch_gbfs_data)
    @patch("requests.post")
    @patch("requests.get")
    @patch.dict(
        os.environ,
        {
            "FEEDS_DATABASE_URL": default_db_url,
            "GOOGLE_APPLICATION_CREDENTIALS": "test",
        },
    )
    def test_fetch_gbfs_files(
        self, _, mock_post, __, mock_cloud_storage_client, ___, ____, _____, db_session
    ):
        autodiscovery_url = "http://example.com/gbfs.json"
        # Add GBFS feed to the database
        gbfs_feed = Gbfsfeed(
            id=self.feed_id,
            operator=self.faker.company(),
            operator_url=self.faker.url(),
            stable_id=self.stable_id,
            auto_discovery_url=autodiscovery_url,
            status="active",
            operational_status="published",
        )
        session = db_session
        session.add(gbfs_feed)
        session.commit()
        (
            mock_cloud_storage_client.return_value.bucket.return_value.blob.return_value
        ).public_url = self.faker.url()
        with patch("logging.info"), patch("logging.error"), patch("logging.warning"):
            mock_post.return_value.json.return_value = VALIDATION_RESULT
            self.processor.process_gbfs_data(
                autodiscovery_url, extract_geolocation=True
            )
            gbfs_feed = (
                session.query(Gbfsfeed)
                .filter_by(stable_id=self.stable_id)
                .one_or_none()
            )

            # Validate versions
            self.assertEqual(len(gbfs_feed.gbfsversions), 3)
            versions = [version.version for version in gbfs_feed.gbfsversions]
            # Validate that autodiscovery url endpoint is added to all versions
            for gbfs_version in gbfs_feed.gbfsversions:
                assert any(
                    endpoint.name == "gbfs" for endpoint in gbfs_version.gbfsendpoints
                )
            self.assertIn("2.2", versions)
            self.assertIn("2.1", versions)

            self.assertCountEqual(
                mock_post.call_args_list,
                [
                    call(
                        VALIDATOR_URL,
                        json={"feedUrl": url},
                        headers={"User-Agent": VALIDATOR_USER_AGENT},
                        timeout=VALIDATOR_TIMEOUT_SECONDS,
                    )
                    for url in (
                        autodiscovery_url,
                        "https://example.com/2.2/gbfs.json",
                        "https://example.com/2.1/gbfs.json",
                    )
                ],
            )
            for gbfs_version in gbfs_feed.gbfsversions:
                (report,) = gbfs_version.gbfsvalidationreports
                self.assertEqual(report.validator_version, "3.1.0")
                # One error repeated in the fr copy is counted once.
                self.assertEqual(report.total_errors_count, 3)
                notices = sorted(
                    (n.gbfs_file, n.schema_path, n.count, n.message)
                    for n in report.gbfsnotices
                )
                self.assertEqual(
                    notices,
                    [
                        (
                            "system_information",
                            "#/properties/data",
                            1,
                            "required key [rental_apps] not found",
                        ),
                        (
                            "vehicle_status",
                            "#/properties/data/properties/vehicles/items/properties/is_reserved",
                            2,
                            "expected type: Boolean, found: Integer",
                        ),
                    ],
                )
                features = {e.name for e in gbfs_version.gbfsendpoints if e.is_feature}
                # gbfs_versions failed to load, so it is not a feature.
                self.assertEqual(features, {"vehicle_status"})

            # A later run whose validation fails keeps the features found before.
            mock_post.side_effect = RequestException("validator down")
            GBFSDataProcessor(
                stable_id=self.stable_id, feed_id=self.feed_id
            ).process_gbfs_data(autodiscovery_url, extract_geolocation=False)
            session.expire_all()
            for gbfs_version in gbfs_feed.gbfsversions:
                self.assertEqual(
                    {e.name for e in gbfs_version.gbfsendpoints if e.is_feature},
                    {"vehicle_status"},
                )

    @with_db_session(db_url=default_db_url)
    @patch("gbfs_data_processor.create_http_task")
    @patch("gbfs_data_processor.tasks_v2")
    @patch(
        "gbfs_data_processor.GBFSEndpoint.get_request_metadata",
        side_effect=mock_get_request_metadata,
    )
    @patch("google.cloud.storage.Client")
    @patch("gbfs_data_processor.fetch_gbfs_data", side_effect=mock_fetch_gbfs_data)
    @patch("requests.post")
    @patch("requests.get")
    @patch.dict(
        os.environ,
        {
            "FEEDS_DATABASE_URL": default_db_url,
            "GOOGLE_APPLICATION_CREDENTIALS": "test",
        },
    )
    def test_process_gbfs_data_skip_geolocation(
        self,
        _,
        mock_post,
        __,
        mock_cloud_storage_client,
        ___,
        mock_tasks,
        mock_create_http_task,
        db_session,
    ):
        """Test that trigger_location_extraction is not called when extract_geolocation=False."""
        autodiscovery_url = "http://example.com/gbfs.json"
        gbfs_feed = Gbfsfeed(
            id=self.feed_id,
            operator=self.faker.company(),
            operator_url=self.faker.url(),
            stable_id=self.stable_id,
            auto_discovery_url=autodiscovery_url,
            status="active",
            operational_status="published",
        )
        session = db_session
        session.add(gbfs_feed)
        session.commit()
        (
            mock_cloud_storage_client.return_value.bucket.return_value.blob.return_value
        ).public_url = self.faker.url()
        with patch("logging.info"), patch("logging.error"), patch("logging.warning"):
            mock_post.return_value.json.return_value = {
                "summary": {"validatorVersion": "3.1.0", "files": []}
            }
            self.processor.process_gbfs_data(
                autodiscovery_url, extract_geolocation=False
            )
        mock_create_http_task.assert_not_called()

    @patch("google.cloud.storage.Client")
    @patch("requests.post")
    def test_no_report_when_no_file_could_be_loaded(self, mock_post, mock_storage):
        from gbfs_utils import GBFSVersion

        self.processor.gbfs_versions = [
            GBFSVersion("2.2", "https://example.com/2.2/gbfs.json", "autodiscovery")
        ]
        mock_post.return_value.json.return_value = {
            "summary": {
                "validatorVersion": "3.1.0",
                "files": [
                    validated_file(
                        "gbfs",
                        system_errors=[
                            {"error": "CONNECTION_ERROR", "message": "timeout"}
                        ],
                    )
                ],
            }
        }
        self.processor.validate_gbfs_feed_versions()
        self.assertEqual(self.processor.validation_reports, {})
        mock_storage.return_value.bucket.return_value.blob.assert_not_called()

    @patch("google.cloud.storage.Client")
    @patch("requests.post")
    @patch("gbfs_utils.VALIDATOR_AUDIENCE", "https://validator.run.app")
    @patch("gbfs_utils.id_token.fetch_id_token")
    def test_no_validation_without_id_token(
        self, mock_fetch_id_token, mock_post, mock_storage
    ):
        from google.auth.exceptions import DefaultCredentialsError
        from gbfs_utils import GBFSVersion

        mock_fetch_id_token.side_effect = DefaultCredentialsError("no credentials")
        self.processor.gbfs_versions = [
            GBFSVersion("2.2", "https://example.com/2.2/gbfs.json", "autodiscovery")
        ]
        self.processor.validate_gbfs_feed_versions()
        mock_post.assert_not_called()
        self.assertEqual(self.processor.validation_reports, {})
