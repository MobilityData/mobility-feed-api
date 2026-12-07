import threading
import unittest
from unittest import mock
from unittest.mock import MagicMock, patch
from datetime import datetime, timezone

from faker import Faker
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from shared.database.database import with_db_session
from shared.database_gen.sqlacodegen_models import (
    Feature,
    Gtfsdataset,
    Gtfsfeed,
    Validationreport,
)

from test_shared.test_utils.database_utils import default_db_url
from main import compute_validation_report_counters
from main import (
    read_json_report,
    get_feature,
    get_dataset,
    create_validation_report_entities,
    process_validation_report,
    populate_service_date,
)

faker = Faker()


class TestValidationReportProcessor(unittest.TestCase):
    @mock.patch("requests.get")
    def test_read_json_report_success(self, mock_get):
        """Test read_json_report function with a successful response."""
        mock_get.return_value = MagicMock(
            status_code=200, json=lambda: {"key": "value"}
        )
        json_report_url = "http://example.com/report.json"
        result, status = read_json_report(json_report_url)

        self.assertEqual(result, {"key": "value"})
        self.assertEqual(status, 200)
        mock_get.assert_called_once_with(json_report_url)

    @mock.patch("requests.get")
    def test_read_json_report_failure(self, mock_get):
        """Test read_json_report function handling a non-200 response."""
        mock_get.return_value = MagicMock(status_code=404).side_effect = Exception(
            "404 Not Found"
        )
        json_report_url = "http://example.com/nonexistent.json"

        with self.assertRaises(Exception):
            read_json_report(json_report_url)

    @with_db_session(db_url=default_db_url)
    def test_get_feature(self, db_session):
        """Test get_feature function."""
        feature_name = faker.word()
        feature = get_feature(feature_name, db_session)
        db_session.add(feature)
        db_session.flush()
        same_feature = get_feature(feature_name, db_session)

        self.assertIsInstance(feature, Feature)
        self.assertEqual(feature.name, feature_name)
        self.assertEqual(feature, same_feature)
        db_session.rollback()
        db_session.close()

    def test_get_feature_concurrent_creation(self):
        """Two sessions creating the same new feature both commit."""
        feature_name = faker.uuid4()
        engine = create_engine(default_db_url)
        errors = []

        def create_in_other_session():
            try:
                with Session(engine) as other:
                    other.add(get_feature(feature_name, other))
                    other.commit()
            except Exception as error:
                errors.append(error)

        try:
            with Session(engine) as first:
                first.add(get_feature(feature_name, first))
                thread = threading.Thread(target=create_in_other_session)
                thread.start()
                # The other session blocks on the uncommitted row until this commit.
                thread.join(timeout=1)
                first.commit()
            thread.join(timeout=10)
            self.assertFalse(thread.is_alive())
            self.assertEqual(errors, [])
        finally:
            with Session(engine) as cleanup:
                cleanup.query(Feature).filter(Feature.name == feature_name).delete()
                cleanup.commit()
            engine.dispose()

    @with_db_session(db_url=default_db_url)
    def test_get_dataset(self, db_session):
        """Test get_dataset function."""
        dataset_stable_id = faker.word()
        dataset = get_dataset(dataset_stable_id, db_session)
        self.assertIsNone(dataset)

        # Create GTFS Feed
        feed = Gtfsfeed(id=faker.word(), data_type="gtfs", stable_id=faker.word())
        # Create a new dataset
        dataset = Gtfsdataset(
            id=faker.word(),
            feed_id=feed.id,
            stable_id=dataset_stable_id,
        )
        try:
            db_session.add(feed)
            db_session.flush()
            db_session.add(dataset)
            db_session.flush()
            feed.latest_dataset_id = dataset.id
            returned_dataset = get_dataset(dataset_stable_id, db_session)
            self.assertIsNotNone(returned_dataset)
            self.assertEqual(returned_dataset, dataset)
        except Exception as e:
            db_session.rollback()
            db_session.close()
            raise e
        finally:
            db_session.rollback()
            db_session.close()

    @mock.patch("requests.get")
    @with_db_session(db_url=default_db_url)
    def test_create_validation_report_entities(self, mock_get, db_session):
        """Test create_validation_report_entities function."""
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: {
                "summary": {
                    "validatedAt": "2021-01-01T00:00:00Z",
                    "validatorVersion": "1.0",
                    "gtfsFeatures": ["stops", "routes"],
                },
                "notices": [
                    {"code": "notice_code", "severity": "ERROR", "totalNotices": 1}
                ],
            },
        )
        feed_stable_id = faker.word()
        dataset_stable_id = faker.word()

        # Create GTFS Feed
        feed = Gtfsfeed(id=faker.word(), data_type="gtfs", stable_id=feed_stable_id)
        # Create a new dataset
        dataset = Gtfsdataset(
            id=faker.word(), feed_id=feed.id, stable_id=dataset_stable_id
        )
        try:
            db_session.add(feed)
            db_session.flush()
            db_session.add(dataset)
            db_session.flush()
            feed.latest_dataset_id = dataset.id
            db_session.commit()
            create_validation_report_entities(feed_stable_id, dataset_stable_id, "1.0")

            # Validate that the validation report was created
            validation_report = (
                db_session.query(Validationreport)
                .filter(Validationreport.id == f"{dataset_stable_id}_1.0")
                .one_or_none()
            )
            self.assertIsNotNone(validation_report)
        except Exception as e:
            raise e
        finally:
            db_session.rollback()
            db_session.close()

    @mock.patch("requests.get")
    @with_db_session(db_url=default_db_url)
    def test_create_validation_report_entities_counts_only_new_report_notices(
        self, mock_get, db_session
    ):
        """Counters of a dataset's second report must not include the first report's notices."""

        def report(version, warning_code):
            return MagicMock(
                status_code=200,
                json=lambda: {
                    "summary": {
                        "validatedAt": "2021-01-01T00:00:00Z",
                        "validatorVersion": version,
                    },
                    "notices": [
                        {
                            "code": "error_code",
                            "severity": "ERROR",
                            "totalNotices": 189,
                        },
                        {
                            "code": warning_code,
                            "severity": "WARNING",
                            "totalNotices": 2,
                        },
                    ],
                },
            )

        mock_get.side_effect = [report("1.0", "warning_a"), report("2.0", "warning_b")]
        feed_stable_id = faker.uuid4()
        dataset_stable_id = faker.uuid4()
        feed = Gtfsfeed(id=faker.uuid4(), data_type="gtfs", stable_id=feed_stable_id)
        dataset = Gtfsdataset(
            id=faker.uuid4(), feed_id=feed.id, stable_id=dataset_stable_id
        )
        try:
            db_session.add(feed)
            db_session.flush()
            db_session.add(dataset)
            db_session.flush()
            feed.latest_dataset_id = dataset.id
            db_session.commit()
            create_validation_report_entities(feed_stable_id, dataset_stable_id, "1.0")
            create_validation_report_entities(feed_stable_id, dataset_stable_id, "2.0")

            validation_report = (
                db_session.query(Validationreport)
                .filter(Validationreport.id == f"{dataset_stable_id}_2.0")
                .one()
            )
            self.assertEqual(validation_report.total_error, 189)
            self.assertEqual(validation_report.unique_error_count, 1)
            self.assertEqual(validation_report.total_warning, 2)
            self.assertEqual(validation_report.unique_warning_count, 1)
        finally:
            db_session.rollback()
            db_session.close()

    @mock.patch("requests.get")
    def test_create_validation_report_entities_json_error1(self, mock_get):
        """Test create_validation_report_entities function with a JSON error."""
        mock_get.return_value = MagicMock(
            status_code=400,
            json=lambda: {
                "summary": {
                    "validatedAt": "2021-01-01T00:00:00Z",
                    "validatorVersion": "1.0",
                    "gtfsFeatures": ["stops", "routes"],
                },
                "notices": [
                    {"code": "notice_code", "severity": "ERROR", "totalNotices": 1}
                ],
            },
        )
        feed_stable_id = faker.word()
        dataset_stable_id = faker.word()
        _, status = create_validation_report_entities(
            feed_stable_id, dataset_stable_id, "1.0"
        )
        self.assertEqual(status, 400)

    @mock.patch("requests.get")
    def test_create_validation_report_entities_json_error2(self, mock_get):
        """Test create_validation_report_entities function with JSON parsing exception."""
        mock_get.return_value = MagicMock().side_effect = Exception(
            "Exception occurred"
        )
        feed_stable_id = faker.word()
        dataset_stable_id = faker.word()
        _, status = create_validation_report_entities(
            feed_stable_id, dataset_stable_id, "1.0"
        )
        self.assertEqual(status, 500)

    @mock.patch("requests.get")
    def test_create_validation_report_entities_missing_dataset(self, mock_get):
        """
        Test the create_validation_report_entities function when the dataset is not found in the DB
        """
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: {
                "summary": {
                    "validatedAt": "2021-01-01T00:00:00Z",
                    "validatorVersion": "1.0",
                    "gtfsFeatures": ["stops", "routes"],
                },
                "notices": [
                    {"code": "notice_code", "severity": "ERROR", "totalNotices": 1}
                ],
            },
        )
        feed_stable_id = faker.word()
        dataset_stable_id = "MISSING_ID"

        message, status = create_validation_report_entities(
            feed_stable_id, dataset_stable_id, "1.0"
        )
        self.assertEqual(500, status)
        self.assertEqual(
            "Error creating validation report entities: Dataset MISSING_ID not found.",
            message,
        )

    @patch("main.create_validation_report_entities")
    def test_process_validation_report(self, create_validation_report_entities_mock):
        request = MagicMock(
            get_json=MagicMock(
                return_value={
                    "dataset_id": faker.word(),
                    "feed_id": faker.word(),
                    "validator_version": "1.0",
                }
            )
        )
        process_validation_report(request)
        create_validation_report_entities_mock.assert_called_once()

    @patch("main.create_validation_report_entities")
    def test_process_validation_report_invalid_request(
        self, create_validation_report_entities_mock
    ):
        request = MagicMock(
            get_json=MagicMock(
                return_value={
                    "dataset_id": faker.word(),
                }
            )
        )
        __, status = process_validation_report(request)
        self.assertEqual(status, 400)
        create_validation_report_entities_mock.assert_not_called()

    def test_populate_service_date_valid_dates(self):
        """Test populate_service_date function with valid date values."""
        dataset = Gtfsdataset(
            id=faker.word(), feed_id=faker.word(), stable_id=faker.word()
        )
        json_report = {
            "summary": {
                "feedInfo": {
                    "feedServiceWindowStart": "2024-01-01",
                    "feedServiceWindowEnd": "2024-12-31",
                }
            }
        }

        populate_service_date(dataset, json_report)

        expected_range_start = datetime.strptime("2024-01-01", "%Y-%m-%d").replace(
            hour=0, minute=0, tzinfo=timezone.utc
        )
        expected_range_end = datetime.strptime("2024-12-31", "%Y-%m-%d").replace(
            hour=23, minute=59, tzinfo=timezone.utc
        )

        self.assertEqual(dataset.service_date_range_start, expected_range_start)
        self.assertEqual(dataset.service_date_range_end, expected_range_end)

    def test_populate_service_date_valid_empty_dates(self):
        """Test populate_service_date function."""
        dataset = Gtfsdataset(
            id=faker.word(), feed_id=faker.word(), stable_id=faker.word()
        )
        json_report = {
            "summary": {
                "feedInfo": {
                    "feedServiceWindowStart": "",
                    "feedServiceWindowEnd": "2024-12-31",
                }
            }
        }
        populate_service_date(dataset, json_report)
        self.assertEqual(dataset.service_date_range_start, None)
        self.assertEqual(dataset.service_date_range_end, None)

        json_report = {
            "summary": {
                "feedInfo": {
                    "feedServiceWindowStart": "2024-12-31",
                    "feedServiceWindowEnd": "",
                }
            }
        }
        populate_service_date(dataset, json_report)
        self.assertEqual(dataset.service_date_range_start, None)
        self.assertEqual(dataset.service_date_range_end, None)

        json_report = {
            "summary": {
                "feedInfo": {
                    "feedServiceWindowStart": "2024-12-31",
                    "feedServiceWindowEnd": None,
                }
            }
        }
        populate_service_date(dataset, json_report)
        self.assertEqual(dataset.service_date_range_start, None)
        self.assertEqual(dataset.service_date_range_end, None)

        json_report = {
            "summary": {
                "feedInfo": {
                    "feedServiceWindowStart": None,
                    "feedServiceWindowEnd": "2024-12-31",
                }
            }
        }
        populate_service_date(dataset, json_report)
        self.assertEqual(dataset.service_date_range_start, None)
        self.assertEqual(dataset.service_date_range_end, None)

    @with_db_session(db_url=default_db_url)
    def test_compute_validation_report_counters(self, db_session):
        """Test compute_validation_report_counters function."""
        # Mock the request object
        request = MagicMock()
        compute_validation_report_counters(request)
        validation_report = db_session.query(Validationreport).one()
        self.assertEqual(validation_report.total_info, 5)
        self.assertEqual(validation_report.total_warning, 3)
        self.assertEqual(validation_report.total_error, 3)
        self.assertEqual(validation_report.unique_info_count, 1)
        self.assertEqual(validation_report.unique_warning_count, 1)
        self.assertEqual(validation_report.unique_error_count, 2)

    @mock.patch("requests.get")
    @with_db_session(db_url=default_db_url)
    def test_create_validation_report_entities_missing_validator_version(
        self, mock_get, db_session
    ):
        """Test create_validation_report_entities function
        when the validator version is missing from the JSON report."""
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: {
                "summary": {
                    "validatedAt": "2021-01-01T00:00:00Z",
                    "gtfsFeatures": ["stops", "routes"],
                },
                "notices": [
                    {"code": "notice_code", "severity": "ERROR", "totalNotices": 1}
                ],
            },
        )
        feed_stable_id = faker.uuid4()
        dataset_stable_id = faker.uuid4()

        # Create GTFS Feed
        feed = Gtfsfeed(id=faker.uuid4(), data_type="gtfs", stable_id=feed_stable_id)
        # Create a new dataset
        dataset = Gtfsdataset(
            id=faker.uuid4(),
            feed_id=feed.id,
            stable_id=dataset_stable_id,
        )
        try:
            db_session.add(feed)
            db_session.flush()
            db_session.add(dataset)
            db_session.flush()
            feed.latest_dataset_id = dataset.id
            db_session.commit()
            create_validation_report_entities(feed_stable_id, dataset_stable_id, "1.0")

            # Validate that the validation report was created
            validation_report = (
                db_session.query(Validationreport)
                .filter(Validationreport.id == f"{dataset_stable_id}_1.0")
                .one_or_none()
            )
            self.assertIsNotNone(validation_report)
        except Exception as e:
            raise e
        finally:
            db_session.rollback()
            db_session.close()

    @mock.patch("requests.get")
    @with_db_session(db_url=default_db_url)
    def test_create_validation_report_entities_validation_report_exists(
        self, mock_get, db_session
    ):
        """Test create_validation_report_entities function
        when the validation report already exists."""
        version = "1.0"
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: {
                "summary": {
                    "validatedAt": "2021-01-01T00:00:00Z",
                    "gtfsFeatures": ["stops", "routes"],
                    "validatorVersion": version,
                },
                "notices": [
                    {"code": "notice_code", "severity": "ERROR", "totalNotices": 1}
                ],
            },
        )
        feed_stable_id = faker.word()
        dataset_stable_id = faker.word()
        report_id = f"{dataset_stable_id}_{version}"
        # Create GTFS Feed
        feed = Gtfsfeed(id=faker.word(), data_type="gtfs", stable_id=feed_stable_id)
        # Create a new dataset
        dataset = Gtfsdataset(
            id=faker.word(),
            feed_id=feed.id,
            stable_id=dataset_stable_id,
            validation_reports=[
                Validationreport(
                    id=report_id, validator_version="1.0", notices=[], features=[]
                )
            ],
        )

        try:
            db_session.add(feed)
            db_session.add(dataset)
            db_session.flush()
            feed.latest_dataset_id = dataset.id
            db_session.commit()
            # Validate that the validation report is already in the DB
            validation_report = (
                db_session.query(Validationreport)
                .filter(Validationreport.id == report_id)
                .one_or_none()
            )
            self.assertIsNotNone(validation_report)
            create_validation_report_entities(feed_stable_id, dataset_stable_id, "1.0")

            # Validate that the validation report remained in the DB
            validation_report = (
                db_session.query(Validationreport)
                .filter(Validationreport.id == report_id)
                .one_or_none()
            )
            self.assertIsNotNone(validation_report)
        except Exception as e:
            raise e
        finally:
            db_session.rollback()
            db_session.close()

    @staticmethod
    def _mock_report(mock_get, features, notices=None):
        mock_get.return_value = MagicMock(
            status_code=200,
            json=lambda: {
                "summary": {
                    "validatedAt": "2021-01-01T00:00:00Z",
                    "validatorVersion": "1.0",
                    "gtfsFeatures": features,
                },
                "notices": notices or [],
            },
        )

    @staticmethod
    def _create_feed_and_dataset(db_session):
        feed_stable_id = faker.uuid4()
        dataset_stable_id = faker.uuid4()
        feed = Gtfsfeed(id=faker.uuid4(), data_type="gtfs", stable_id=feed_stable_id)
        dataset = Gtfsdataset(
            id=faker.uuid4(), feed_id=feed.id, stable_id=dataset_stable_id
        )
        db_session.add(feed)
        db_session.flush()
        db_session.add(dataset)
        db_session.commit()
        return feed_stable_id, dataset_stable_id

    @staticmethod
    def _get_report(db_session, report_id):
        return (
            db_session.query(Validationreport)
            .filter(Validationreport.id == report_id)
            .one_or_none()
        )

    @mock.patch("requests.get")
    @with_db_session(db_url=default_db_url)
    def test_create_validation_report_entities_commit_failure(
        self, mock_get, db_session
    ):
        """A commit that fails for a reason a retry can fix returns 500."""
        self._mock_report(mock_get, ["stops"])
        try:
            feed_stable_id, dataset_stable_id = self._create_feed_and_dataset(
                db_session
            )
            with mock.patch.object(
                db_session,
                "commit",
                side_effect=OperationalError("COMMIT", {}, Exception("conn lost")),
            ):
                _, status = create_validation_report_entities(
                    feed_stable_id, dataset_stable_id, "1.0", db_session=db_session
                )
            self.assertEqual(status, 500)
            self.assertIsNone(self._get_report(db_session, f"{dataset_stable_id}_1.0"))
        finally:
            db_session.rollback()
            db_session.close()

    @mock.patch("requests.get")
    @with_db_session(db_url=default_db_url)
    def test_create_validation_report_entities_stored_concurrently(
        self, mock_get, db_session
    ):
        """A commit that fails because another run stored the report returns 200."""
        self._mock_report(mock_get, ["stops"])
        engine = create_engine(default_db_url)
        feed_stable_id, dataset_stable_id = self._create_feed_and_dataset(db_session)
        report_id = f"{dataset_stable_id}_1.0"
        try:

            def store_concurrently_then_fail():
                with Session(engine) as other:
                    other.add(Validationreport(id=report_id, validator_version="1.0"))
                    other.commit()
                raise Exception("duplicate key")

            with mock.patch.object(
                db_session, "commit", side_effect=store_concurrently_then_fail
            ):
                _, status = create_validation_report_entities(
                    feed_stable_id, dataset_stable_id, "1.0", db_session=db_session
                )
            self.assertEqual(status, 200)
        finally:
            db_session.rollback()
            with Session(engine) as cleanup:
                cleanup.query(Validationreport).filter(
                    Validationreport.id == report_id
                ).delete()
                cleanup.commit()
            engine.dispose()
            db_session.close()

    @mock.patch("requests.get")
    @with_db_session(db_url=default_db_url)
    def test_create_validation_report_entities_error_stores_nothing(
        self, mock_get, db_session
    ):
        """A malformed report stores nothing and is not retried."""
        # The notice has no "code", so building it fails after the report is attached.
        self._mock_report(
            mock_get, ["stops"], [{"severity": "ERROR", "totalNotices": 1}]
        )
        try:
            feed_stable_id, dataset_stable_id = self._create_feed_and_dataset(
                db_session
            )
            _, status = create_validation_report_entities(
                feed_stable_id, dataset_stable_id, "1.0"
            )
            self.assertEqual(status, 200)
            self.assertIsNone(self._get_report(db_session, f"{dataset_stable_id}_1.0"))
        finally:
            db_session.rollback()
            db_session.close()

    @mock.patch("requests.get")
    @with_db_session(db_url=default_db_url)
    def test_create_validation_report_entities_duplicate_features(
        self, mock_get, db_session
    ):
        """A feature listed twice is linked to the report once."""
        self._mock_report(mock_get, ["stops", "routes", "stops"])
        try:
            feed_stable_id, dataset_stable_id = self._create_feed_and_dataset(
                db_session
            )
            _, status = create_validation_report_entities(
                feed_stable_id, dataset_stable_id, "1.0"
            )
            self.assertEqual(status, 200)
            report = self._get_report(db_session, f"{dataset_stable_id}_1.0")
            self.assertEqual(
                sorted(feature.name for feature in report.features),
                ["routes", "stops"],
            )
        finally:
            db_session.rollback()
            db_session.close()

    @mock.patch("requests.get")
    @with_db_session(db_url=default_db_url)
    def test_create_validation_report_entities_permanent_commit_failure(
        self, mock_get, db_session
    ):
        """A commit rejected by a constraint returns 200 so it is not retried."""
        self._mock_report(mock_get, ["stops"])
        try:
            feed_stable_id, dataset_stable_id = self._create_feed_and_dataset(
                db_session
            )
            with mock.patch.object(
                db_session,
                "commit",
                side_effect=IntegrityError("COMMIT", {}, Exception("fk violation")),
            ):
                _, status = create_validation_report_entities(
                    feed_stable_id, dataset_stable_id, "1.0", db_session=db_session
                )
            self.assertEqual(status, 200)
            self.assertIsNone(self._get_report(db_session, f"{dataset_stable_id}_1.0"))
        finally:
            db_session.rollback()
            db_session.close()
