#
#   MobilityData 2023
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

import base64
import json
import logging
import os
import random
import uuid
import zipfile
import shutil
from dataclasses import dataclass
from datetime import datetime
from typing import Optional, List, Tuple

import functions_framework
from cloudevents.http import CloudEvent
from google.cloud import storage
from sqlalchemy import func
from sqlalchemy.orm import Session

from shared.common.availability_check_source import AvailabilityCheckSource
from shared.common.gcp_memory_utils import limit_gcp_memory
from shared.common.gcp_utils import (
    create_refresh_materialized_view_task,
    create_web_revalidation_task,
)
from shared.database.database import with_db_session
from shared.database_gen.sqlacodegen_models import Gtfsdataset, Gtfsfile, Gtfsfeed
from shared.dataset_service.main import DatasetTraceService, DatasetTrace, Status
from shared.helpers.cdn_cache import (
    LATEST_DATASET_CACHE_CONTROL,
    invalidate_cdn_cache,
    latest_dataset_object_name,
    latest_dataset_path,
)
from shared.helpers.logger import init_logger, get_logger
from shared.helpers.utils import (
    FeedDownloadError,
    build_availability_check,
    download_feed,
    get_external_ip,
    get_hash_from_file,
    download_from_gcs,
)
from pipeline_tasks import create_pipeline_tasks

init_logger()

working_dir = os.getenv("WORKING_DIR", "/tmp/in-memory")

# Limit the available memory of the process so if an OOM exception happens it can be handled properly by our code
limit_gcp_memory(working_dir)


@dataclass
class DatasetFile:
    """
    Dataset file information
    """

    stable_id: str
    extracted_files: List[Gtfsfile] = None
    file_sha256_hash: Optional[str] = None
    file_md5_hash: Optional[str] = None
    hosted_url: Optional[str] = None
    zipped_size: Optional[int] = None
    downloaded_at: Optional[datetime] = None


class DatasetProcessor:
    def __init__(
        self,
        producer_url,
        feed_id,
        feed_stable_id,
        execution_id,
        latest_hash,
        bucket_name,
        authentication_type,
        api_key_parameter_name,
        public_hosted_datasets_url,
        dataset_stable_id=None,
        record_source: Optional[str] = None,
    ):
        self.logger = get_logger(DatasetProcessor.__name__, feed_stable_id)
        # Set for runs someone asked for by hand: the download outcome is then recorded
        # under this source whether it succeeds or fails, so they can read it back.
        self.record_source = record_source
        self.producer_url = producer_url
        self.bucket_name = bucket_name
        self.latest_hash = latest_hash
        self.feed_id = feed_id
        self.feed_stable_id = feed_stable_id
        self.execution_id = execution_id
        self.authentication_type = authentication_type
        self.api_key_parameter_name = api_key_parameter_name
        self.date = datetime.now().strftime("%Y%m%d%H%M")
        if self.authentication_type != 0:
            self.logger.info(
                "Getting feed credentials for feed %s", self.feed_stable_id
            )
            self.feed_credentials = self.get_feed_credentials(self.feed_stable_id)
            if self.feed_credentials is None:
                raise Exception(
                    f"Error getting feed credentials for feed {self.feed_stable_id}"
                )
        else:
            self.feed_credentials = None
        self.public_hosted_datasets_url = public_hosted_datasets_url

        self.init_status = None
        self.init_status_additional_data = None
        self.dataset_stable_id = dataset_stable_id

    @staticmethod
    def get_feed_credentials(feed_stable_id) -> str | None:
        """
        Gets the feed credentials from the environment variable
        """
        try:
            feeds_credentials = json.loads(os.getenv("FEEDS_CREDENTIALS", "{}"))
            return feeds_credentials.get(feed_stable_id, None)
        except Exception as e:
            get_logger(DatasetProcessor.__name__, feed_stable_id).error(
                f"Error getting feed credentials: {e}"
            )
            return None

    @staticmethod
    def create_dataset_stable_id(feed_stable_id, timestamp):
        """
        Creates a stable id for the dataset
        :param feed_stable_id: the feed's stable id
        :param timestamp: the timestamp of the dataset
        :return: the dataset's stable id
        """
        return f"{feed_stable_id}-{timestamp}"

    def download_content(self, temporary_file_path, feed_id):
        """
        Downloads the content of a URL and return the hash of the file
        """
        try:
            result = download_feed(
                self.producer_url,
                file_path=temporary_file_path,
                feed_id=feed_id,
                authentication_type=self.authentication_type,
                api_key_parameter_name=self.api_key_parameter_name,
                credentials=self.feed_credentials,
                logger=self.logger,
            )
        except FeedDownloadError as exc:
            if feed_id:
                self.record_download_diagnostics(
                    feed_id,
                    exc.diagnostics,
                    source=self.record_source
                    or AvailabilityCheckSource.DATASET_DOWNLOAD.value,
                )
            raise
        if feed_id and self.record_source:
            result.diagnostics.external_ip = get_external_ip()
            self.record_download_diagnostics(
                feed_id, result.diagnostics, source=self.record_source
            )
        file_hash = result.file_hash
        self.logger.info("hash is: %s", file_hash)
        is_zip = zipfile.is_zipfile(temporary_file_path)
        return file_hash, is_zip

    @with_db_session
    def record_download_diagnostics(
        self,
        feed_id,
        diagnostics,
        source: str = AvailabilityCheckSource.DATASET_DOWNLOAD.value,
        db_session: Session = None,
    ):
        """
        Stores the diagnostics of a download in gtfs_feed_availability_check: failed
        nightly downloads, and every run asked for by hand (dry or full) whatever its
        outcome.
        Never raises: a storage failure must not mask the original download error.
        """
        try:
            db_session.add(
                build_availability_check(diagnostics, feed_id=feed_id, source=source)
            )
            db_session.commit()
        except Exception as exc:
            self.logger.error("Could not store download diagnostics: %s", exc)

    def dry_run_download(self, feed_id, headers: Optional[dict] = None) -> bool:
        """
        Downloads the feed exactly as transfer_dataset does - same function, temp file
        and request - and records the diagnostics as a manual download. Nothing is
        uploaded and no dataset is created. headers, when given, replace the defaults.
        :return: whether the download succeeded
        """
        temp_file_path = self.generate_temp_filename()
        try:
            diagnostics = download_feed(
                self.producer_url,
                temp_file_path,
                feed_id=feed_id,
                authentication_type=self.authentication_type,
                api_key_parameter_name=self.api_key_parameter_name,
                credentials=self.feed_credentials,
                logger=self.logger,
                headers=headers,
            ).diagnostics
            # Failures already carry it; a success needs it too, to compare egress
            # with a test run from another service.
            diagnostics.external_ip = get_external_ip()
        except FeedDownloadError as exc:
            diagnostics = exc.diagnostics
        finally:
            if os.path.exists(temp_file_path):
                os.remove(temp_file_path)
        self.record_download_diagnostics(
            feed_id,
            diagnostics,
            source=AvailabilityCheckSource.DATASET_DOWNLOAD_MANUAL.value,
        )
        return diagnostics.success

    def upload_dataset_zip_to_storage(
        self,
        source_file_path,
        dataset_stable_id,
        public=True,
    ) -> Tuple[Optional[str], Optional[datetime]]:
        """
        Uploads the dataset zip file to GCP storage as latest.zip and versioned zip,
        asking the CDN to drop its cached latest.zip once latest.zip is replaced.
        Returns the MD5 hash (hex) of the uploaded file and the time the versioned zip
        was written, both as provided by GCS.
        """
        bucket = storage.Client().get_bucket(self.bucket_name)
        latest_path = latest_dataset_object_name(self.feed_stable_id)
        target_paths = [
            latest_path,
            f"{self.feed_stable_id}/{dataset_stable_id}/{dataset_stable_id}.zip",
        ]

        md5_hash_hex = None
        stored_at = None
        for target_path in target_paths:
            blob = bucket.blob(target_path)
            if target_path == latest_path:
                # Only latest.zip is served through the CDN.
                blob.cache_control = LATEST_DATASET_CACHE_CONTROL
            blob.upload_from_filename(source_file_path)
            if target_path == latest_path:
                # Right after the overwrite, so a later failure cannot leave the CDN
                # serving the previous latest.zip.
                self.invalidate_latest_dataset_cache()
            if public:
                blob.make_public()
            self.logger.info(f"Uploaded {blob.public_url}")
            if blob.md5_hash:
                md5_hash_hex = base64.b64decode(blob.md5_hash).hex()
            # The versioned zip is uploaded last, so its time is the one returned.
            stored_at = blob.time_created
        return md5_hash_hex, stored_at

    def invalidate_latest_dataset_cache(self):
        """
        Drops the CDN's cached latest.zip so clients get the new dataset within minutes
        rather than when the cached copy expires. A failure here must not fail the
        dataset processing: the cached copy still expires on its own (s-maxage).
        """
        try:
            invalidate_cdn_cache(latest_dataset_path(self.feed_stable_id))
        except Exception as e:
            self.logger.warning(
                "Could not invalidate the CDN cache for %s/latest.zip: %s",
                self.feed_stable_id,
                e,
            )

    def _extract_and_upload_single_file(
        self,
        zf: zipfile.ZipFile,
        member: zipfile.ZipInfo,
        bucket,
        dataset_stable_id: str,
        public: bool,
    ) -> Optional[Gtfsfile]:
        """
        Extract a single file from a ZIP archive, upload it to GCS, and clean up.

        :param zf: Open ZipFile object
        :param member: ZipInfo for the file to extract
        :param bucket: GCS bucket object
        :param dataset_stable_id: The dataset stable ID for the GCS path
        :param public: Whether to make the uploaded file public
        :return: A Gtfsfile object for the extracted file, or None if the member is a directory
        """

        # Build a unique temp path to avoid collisions across concurrent runs.
        # Replace '/' with '_' to flatten any subdirectory structure from the ZIP.
        temp_extracted_path = os.path.join(
            working_dir,
            f"{self.feed_stable_id}-{dataset_stable_id}-{member.filename.replace('/', '_')}",
        )

        try:
            self.logger.info(
                "Extracting %s to %s", member.filename, temp_extracted_path
            )
            with zf.open(member, "r") as src, open(temp_extracted_path, "wb") as dst:
                shutil.copyfileobj(src, dst)

            if not os.path.isfile(temp_extracted_path):
                return None

            # Upload to GCS under extracted/
            target_path = (
                f"{self.feed_stable_id}/{dataset_stable_id}/extracted/{member.filename}"
            )
            file_blob = bucket.blob(target_path)
            file_blob.upload_from_filename(temp_extracted_path)
            if public:
                file_blob.make_public()
            self.logger.info(
                "Uploaded extracted file %s to %s",
                member.filename,
                file_blob.public_url,
            )

            return Gtfsfile(
                id=str(uuid.uuid4()),
                file_name=member.filename,
                file_size_bytes=os.path.getsize(temp_extracted_path),
                hosted_url=file_blob.public_url if public else None,
                hash=get_hash_from_file(temp_extracted_path),
            )
        finally:
            # Remove the local temporary extracted file to free disk space
            try:
                if os.path.exists(temp_extracted_path):
                    os.remove(temp_extracted_path)
            except Exception as cleanup_err:
                self.logger.warning(
                    "Failed to remove temporary file %s: %s",
                    temp_extracted_path,
                    cleanup_err,
                )

    def extract_and_upload_files_from_zip(
        self,
        zip_file_path: str,
        dataset_stable_id: str,
        public: bool = True,
    ) -> List[Gtfsfile]:
        """
        Extract files one at a time from a ZIP archive and upload each to GCS.
        This minimizes local disk usage by extracting and uploading one file at a time,
        then deleting the temporary extracted file before moving to the next.

        :param zip_file_path: Path to the ZIP file
        :param dataset_stable_id: The dataset stable ID for the GCS path
        :param public: Whether to make the uploaded files public
        :return: List of Gtfsfile objects representing the extracted files
        """
        if not zipfile.is_zipfile(zip_file_path):
            self.logger.error("The file %s is not a valid ZIP file.", zip_file_path)
            raise ValueError("File is not a valid ZIP file.")

        bucket = storage.Client().get_bucket(self.bucket_name)
        extracted_files: List[Gtfsfile] = []

        with zipfile.ZipFile(zip_file_path, "r") as zf:
            for member in zf.infolist():
                if member.is_dir():
                    continue
                gtfs_file = self._extract_and_upload_single_file(
                    zf, member, bucket, dataset_stable_id, public
                )
                if gtfs_file is not None:
                    extracted_files.append(gtfs_file)

        return extracted_files

    def transfer_dataset(self, feed_id, public=True) -> DatasetFile or None:
        """
        Transfer a dataset from the provider url to the local disk then upload to the GCP bucket as
        <feed_stable_id>/latest.zip and
        <feed_stable_id>/<feed_stable_id>-<upload_datetime>.zip
        if the dataset hash is different from the latest dataset stored
        :return: the file hash and the hosted url as a tuple or None if no upload is required
        """
        temp_file_path = None
        try:
            self.logger.info("Accessing URL %s", self.producer_url)
            temp_file_path = self.generate_temp_filename()
            file_sha256_hash, is_zip = self.download_content(temp_file_path, feed_id)
            if not is_zip:
                self.logger.error(
                    "The downloaded file from %s is not a valid ZIP file.",
                    self.producer_url,
                )
                return None

            self.logger.info(
                f"[{self.feed_stable_id}] File hash is {file_sha256_hash}."
            )
            if self.latest_hash != file_sha256_hash:
                self.logger.info(
                    f"[{self.feed_stable_id}] Dataset has changed (hash {self.latest_hash}"
                    f"-> {file_sha256_hash}). Uploading new version."
                )

                dataset_stable_id = self.create_dataset_stable_id(
                    self.feed_stable_id, self.date
                )
                dataset_full_path = (
                    f"{self.feed_stable_id}/{dataset_stable_id}/{dataset_stable_id}.zip"
                )

                # Upload the zip file to GCS
                self.logger.info(
                    f"Creating file {self.feed_stable_id}/latest.zip in bucket {self.bucket_name}"
                )
                self.logger.info(
                    f"Creating file {dataset_full_path} in bucket {self.bucket_name}"
                )
                file_md5_hash, stored_at = self.upload_dataset_zip_to_storage(
                    temp_file_path,
                    dataset_stable_id,
                    public=public,
                )

                # Extract and upload files one at a time to minimize disk usage
                extracted_files = self.extract_and_upload_files_from_zip(
                    temp_file_path,
                    dataset_stable_id,
                    public=public,
                )

                return DatasetFile(
                    stable_id=dataset_stable_id,
                    file_sha256_hash=file_sha256_hash,
                    file_md5_hash=file_md5_hash,
                    hosted_url=f"{self.public_hosted_datasets_url}/{dataset_full_path}",
                    extracted_files=extracted_files,
                    zipped_size=(
                        os.path.getsize(temp_file_path)
                        if os.path.exists(temp_file_path)
                        else None
                    ),
                    downloaded_at=stored_at,
                )

            self.logger.info(
                f"[{self.feed_stable_id}] Datasets hash has not changed (hash {self.latest_hash} "
                f"-> {file_sha256_hash}). Not uploading it."
            )
        except Exception as e:
            self.logger.error(f"Error transferring dataset: {e}")
            raise e
        finally:
            if temp_file_path and os.path.exists(temp_file_path):
                os.remove(temp_file_path)
        return None

    @with_db_session
    def process_from_bucket(self, db_session, public=True) -> Optional[DatasetFile]:
        """Process an existing dataset from the GCP bucket and update related DB entities.

        To reduce local disk usage, we no longer unzip all files at once. Instead, we:
        - Download the dataset ZIP to a temporary local file.
        - Iterate over each member of the ZIP.
        - Extract a single file to a temporary path under WORKING_DIR.
        - Upload that file immediately to GCS and record it as a Gtfsfile.
        - Delete the local temporary extracted file before moving to the next one.
        """
        temp_zip_path = None
        try:
            temp_zip_path = self.generate_temp_filename()
            blob_file_path = f"{self.feed_stable_id}/{self.dataset_stable_id}/{self.dataset_stable_id}.zip"
            self.logger.info("Processing dataset from bucket: %s", blob_file_path)
            download_from_gcs(
                os.getenv("DATASETS_BUCKET_NAME"), blob_file_path, temp_zip_path
            )

            # Extract and upload files one at a time to minimize disk usage
            extracted_files = self.extract_and_upload_files_from_zip(
                temp_zip_path,
                self.dataset_stable_id,
                public=public,
            )

            dataset_file = DatasetFile(
                stable_id=self.dataset_stable_id,
                file_sha256_hash=self.latest_hash,
                hosted_url=f"{self.public_hosted_datasets_url}/{blob_file_path}",
                extracted_files=extracted_files,
                zipped_size=(
                    os.path.getsize(temp_zip_path)
                    if os.path.exists(temp_zip_path)
                    else None
                ),
            )

            dataset, latest = self.create_dataset_entities(
                dataset_file, skip_dataset_creation=True, db_session=db_session
            )
            if dataset and latest:
                self.logger.info(
                    "Creating pipeline tasks for latest dataset %s", dataset.stable_id
                )
                create_pipeline_tasks(dataset)
            elif dataset:
                self.logger.info(
                    "Dataset %s is not the latest, skipping pipeline tasks creation.",
                    dataset.stable_id,
                )
            else:
                raise ValueError("Dataset update failed, dataset is None.")
            return dataset_file
        finally:
            if temp_zip_path and os.path.exists(temp_zip_path):
                os.remove(temp_zip_path)

    def generate_temp_filename(self):
        """
        Generates a temporary filename
        """
        working_dir = os.getenv("WORKING_DIR", "/tmp/in-memory")
        temporary_file_path = (
            f"{working_dir}/{self.feed_stable_id}-{random.randint(0, 1000000)}.zip"
        )
        return temporary_file_path

    @with_db_session
    def create_dataset_entities(
        self,
        dataset_file: DatasetFile,
        db_session: Session,
        skip_dataset_creation=False,
    ):
        """
        Creates dataset entities in the database
        """
        try:
            # Check latest version of the dataset
            gtfs_feed: Gtfsfeed | None = (
                db_session.query(Gtfsfeed).filter_by(id=self.feed_id).one_or_none()
            )
            latest_dataset = gtfs_feed.latest_dataset
            if not latest_dataset:
                self.logger.info("No latest dataset found for feed.")

            dataset = None
            latest = True if latest_dataset is not None else False
            if not skip_dataset_creation:
                self.logger.info(
                    "Creating new dataset for feed with stable id %s.",
                    dataset_file.stable_id,
                )
                dataset = Gtfsdataset(
                    id=str(uuid.uuid4()),
                    feed_id=self.feed_id,
                    stable_id=dataset_file.stable_id,
                    bounding_box=None,
                    note=None,
                    hash=dataset_file.file_sha256_hash,
                    hash_md5=dataset_file.file_md5_hash,
                    downloaded_at=dataset_file.downloaded_at or func.now(),
                    hosted_url=dataset_file.hosted_url,
                    gtfsfiles=(
                        dataset_file.extracted_files
                        if dataset_file.extracted_files
                        else []
                    ),
                    zipped_size_bytes=dataset_file.zipped_size,
                    unzipped_size_bytes=self._get_unzipped_size(dataset_file),
                )
                db_session.add(dataset)
                # update the latest dataset relationship in the feed
                db_session.flush()
                gtfs_feed.latest_dataset = dataset
                latest = True
            elif skip_dataset_creation and latest_dataset:
                self.logger.info(
                    "Updating latest dataset for feed with stable id %s",
                    latest_dataset.stable_id,
                )
                latest_dataset.gtfsfiles = (
                    dataset_file.extracted_files if dataset_file.extracted_files else []
                )
                latest_dataset.zipped_size_bytes = dataset_file.zipped_size
                latest_dataset.unzipped_size_bytes = self._get_unzipped_size(
                    dataset_file
                )

            if latest_dataset and not skip_dataset_creation:
                db_session.add(latest_dataset)
            db_session.commit()
            self.logger.info("Dataset created successfully.")

            create_refresh_materialized_view_task()
            return latest_dataset if skip_dataset_creation else dataset, latest
        except Exception as e:
            raise Exception(f"Error creating dataset: {e}")

    @staticmethod
    def _get_unzipped_size(dataset_file):
        return (
            sum([ex.file_size_bytes for ex in dataset_file.extracted_files])
            if dataset_file.extracted_files
            else None
        )

    @with_db_session
    def process_from_producer_url(
        self, feed_id, db_session: Session
    ) -> Optional[DatasetFile]:
        """
        Process the dataset and store new version in GCP bucket if any changes are detected
        :return: the DatasetFile object created
        """
        dataset_file = self.transfer_dataset(feed_id)

        if dataset_file is None:
            self.logger.info(f"[{self.feed_stable_id}] No database update required.")
            return None
        dataset, _ = self.create_dataset_entities(dataset_file, db_session=db_session)
        create_pipeline_tasks(dataset)
        return dataset_file


def record_trace(
    execution_id, stable_id, status, dataset_file, error_message, trace_service
):
    """
    Record the trace in the datastore
    """
    get_logger("record_trace", stable_id if stable_id else "UNKNOWN").info(
        f"Recording trace in execution: [{execution_id}] with status: [{status}]"
    )
    trace = DatasetTrace(
        trace_id=None,
        stable_id=stable_id,
        status=status,
        execution_id=execution_id,
        file_sha256_hash=dataset_file.file_sha256_hash if dataset_file else None,
        hosted_url=dataset_file.hosted_url if dataset_file else None,
        error_message=error_message,
        timestamp=datetime.now(),
    )
    trace_service.save(trace)


def process_dry_run(json_payload: dict) -> str:
    """
    Handles a dry-run message: one download through the nightly code path, with its
    diagnostics recorded and nothing else. Skips the execution trace on purpose, so a
    dry run never counts against the nightly job's maximum executions.
    """
    stable_id = json_payload["feed_stable_id"]
    logger = get_logger("process_dataset", stable_id)
    processor = DatasetProcessor(
        json_payload["producer_url"],
        json_payload["feed_id"],
        stable_id,
        json_payload["execution_id"],
        None,
        os.getenv("DATASETS_BUCKET_NAME"),
        int(json_payload["authentication_type"]),
        json_payload["api_key_parameter_name"],
        os.getenv("PUBLIC_HOSTED_DATASETS_URL"),
    )
    success = processor.dry_run_download(
        json_payload["feed_id"], headers=json_payload.get("headers")
    )
    logger.info("Dry run download %s", "succeeded" if success else "failed")
    return "Dry run completed."


@functions_framework.cloud_event
def process_dataset(cloud_event: CloudEvent):
    """
    Pub/Sub function entry point that processes a single dataset
    :param cloud_event: GCP Cloud Event with the format
    {
        "message": {
            "data":
            {
                execution_id,
                producer_url,
                feed_stable_id,
                feed_id,
                dataset_stable_id,
                dataset_hash,
                authentication_type,
                authentication_info_url,
                api_key_parameter_name
            }
        }
    }
    """
    logging.info("Function Started")
    stable_id = "UNKNOWN"
    execution_id = "UNKNOWN"
    bucket_name = os.getenv("DATASETS_BUCKET_NAME")

    try:
        #  Extract data from message
        logging.info(f"Cloud Event: {cloud_event}")
        data = base64.b64decode(cloud_event.data["message"]["data"]).decode()
        json_payload = json.loads(data)
        logging.info(
            f"[{json_payload['feed_stable_id']}] JSON Payload: {json.dumps(json_payload)}"
        )
        stable_id = json_payload["feed_stable_id"]
        execution_id = json_payload["execution_id"]
    except Exception as e:
        error_message = f"[{stable_id}] Error parsing message: [{e}]"
        logging.error(error_message)
        logging.error(f"Function completed with error:{error_message}")
        return

    if json_payload.get("dry_run"):
        try:
            return process_dry_run(json_payload)
        except Exception as e:
            error_message = f"[{stable_id}] Dry run failed: [{type(e).__name__}]: {e}"
            logging.error(error_message)
            return error_message

    try:
        try:
            maximum_executions = int(os.getenv("MAXIMUM_EXECUTIONS", "1"))
        except (ValueError, TypeError):
            maximum_executions = 1
        public_hosted_datasets_url = os.getenv("PUBLIC_HOSTED_DATASETS_URL")
        trace_service = None
        dataset_file: DatasetFile = None
        error_message = None
        logger = get_logger("process_dataset", stable_id)
        logger.info(f"JSON Payload: {json.dumps(json_payload)}")

        trace_service = DatasetTraceService()
        trace = trace_service.get_by_execution_and_stable_ids(execution_id, stable_id)
        logger.info(f"Dataset trace: {trace}")
        executions = len(trace) if trace else 0
        logger.info(
            f"Dataset executed times={executions}/{maximum_executions} "
            f"in execution=[{execution_id}] "
        )

        if executions > 0:
            if executions >= maximum_executions:
                error_message = (
                    f"Function already executed maximum times "
                    f"in execution: [{execution_id}]"
                )
                logger.error(error_message)
                return error_message

        processor = DatasetProcessor(
            json_payload["producer_url"],
            json_payload["feed_id"],
            stable_id,
            execution_id,
            json_payload["dataset_hash"],
            bucket_name,
            int(json_payload["authentication_type"]),
            json_payload["api_key_parameter_name"],
            public_hosted_datasets_url,
            json_payload.get("dataset_stable_id"),
            record_source=json_payload.get("record_source"),
        )
        if json_payload.get("use_bucket_latest", False):
            dataset_file = processor.process_from_bucket()
        else:
            dataset_file = processor.process_from_producer_url(json_payload["feed_id"])
        # Trigger website cache revalidation for the updated feed
        if dataset_file is not None:
            try:
                create_web_revalidation_task([stable_id])
            except Exception as revalidation_error:
                logger.warning(
                    "Failed to enqueue web revalidation task for %s: %s",
                    stable_id,
                    revalidation_error,
                )
    except Exception as e:
        # This makes sure the logger is initialized
        logger = get_logger("process_dataset", stable_id if stable_id else "UNKNOWN")
        logger.error(e)
        error_message = (
            f"Error execution: [{execution_id}] error: [{type(e).__name__}]: {e}"
        )
        logger.error(error_message)
        logger.error(f"Function completed with error:{error_message}")
    finally:
        logger = get_logger("process_dataset", stable_id if stable_id else "UNKNOWN")
        if stable_id and execution_id:
            status = (
                Status.PUBLISHED if dataset_file is not None else Status.NOT_PUBLISHED
            )
            if error_message:
                status = Status.FAILED
            record_trace(
                execution_id,
                stable_id,
                status,
                dataset_file,
                error_message,
                trace_service,
            )
        else:
            logger.error(
                f"Function completed with errors, missing stable={stable_id} or execution_id={execution_id}"
            )
            return f"Function completed with errors, missing stable={stable_id} or execution_id={execution_id}"
    logger.info(
        "Function %s in execution: %s",
        execution_id,
        "successfully completed" if not error_message else "Failed",
    )
    return "Completed." if error_message is None else error_message
