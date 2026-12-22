import logging
import uuid
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from feeds.impl.error_handling import raise_http_error
from garage.impl import catalog_parquet, conversion_requests
from garage_gen.apis.garage_api_base import BaseGarageApi
from garage_gen.models.gtfs_dataset_parquet import GtfsDatasetParquet
from garage_gen.models.gtfs_dataset_parquet_status import GtfsDatasetParquetStatus
from garage_gen.models.signed_upload import SignedUpload
from garage_gen.models.upload_user_dataset_request import UploadUserDatasetRequest
from garage_gen.models.upload_user_dataset_response import UploadUserDatasetResponse
from garage_gen.models.user_dataset import UserDataset
from garage_gen.models.user_dataset_file import UserDatasetFile
from garage_gen.models.user_dataset_files import UserDatasetFiles
from garage_gen.models.user_dataset_pmtiles import UserDatasetPmtiles
from garage_gen.models.user_dataset_status import UserDatasetStatus
from shared.common.error_handling import (
    gtfs_dataset_not_found,
    parquet_conversion_not_started,
    request_body_required,
    user_dataset_conversion_failed,
    user_dataset_not_found,
    user_dataset_too_large,
)
from shared.common import user_data_storage, user_task_state
from shared.common.user_data_retention import expires_at, expiry_cutoff
from shared.common.user_task_state import (
    TRACKER_COMPLETED,
    TRACKER_FAILED,
    TRACKER_IN_PROGRESS,
    TRACKER_TRIGGERED,
    TaskState,
)
from shared.database.database import with_db_session
from shared.database.users_database import with_users_db_session
from shared.users_database_gen.sqlacodegen_models import UserDataset as UserDatasetOrm
from shared.users_database_gen.sqlacodegen_models import UserTask as UserTaskOrm
from shared.users_database_gen.sqlacodegen_models import UserTaskFile as UserTaskFileOrm
from shared.users_database_gen.sqlacodegen_models import t_user_task_dataset
from user_service.impl.identity import require_user_id

TASK_KIND_GARAGE = "garage"
# The Garage task's output: a manifest describing the dataset, and one Parquet file per GTFS table.
MANIFEST_FILE_NAME = "manifest.json"
PARQUET_SUFFIX = ".parquet"
# The map tiles the conversion builds beside the Parquet, when the feed has anything to draw.
ROUTES_PMTILES = "pmtiles/routes.pmtiles"
STOPS_PMTILES = "pmtiles/stops.pmtiles"

# How a Garage task's tracked state reads as the dataset's status. A task the tracker has no row
# for has not been triggered yet: its upload has not finished. A failed task is only failed for the
# user once the failure is final; until then it is waiting for a retry, so it is still running.
_STATUS_BY_TRACKER = {
    TRACKER_TRIGGERED: UserDatasetStatus.RUNNING,
    TRACKER_IN_PROGRESS: UserDatasetStatus.RUNNING,
    TRACKER_COMPLETED: UserDatasetStatus.READY,
}


class GarageApiImpl(BaseGarageApi):
    """
    Implementation of the `/v1/garage` endpoints.
    Access is checked by the `require_garage_access` dependency attached to the router before any of these
    run. Every query is scoped to the caller's user_id, so another user's dataset is reported as not found.

    Each uploaded dataset gets a `garage` user_task that converts it. The dataset's status, phase, progress and error
    come from that task's state in TaskExecutionTracker.
    """

    @with_users_db_session
    def get_user_datasets(self, limit: int, offset: int, db_session: Session) -> List[UserDataset]:
        rows = (
            _live_datasets(db_session, require_user_id())
            .order_by(UserDatasetOrm.created_at.desc(), UserDatasetOrm.id)
            .limit(limit)
            .offset(offset)
            .all()
        )
        task_ids = _garage_task_ids(db_session, [row.id for row in rows])
        states = user_task_state.task_states(TASK_KIND_GARAGE, list(task_ids.values()))
        return [_to_api(row, states.get(task_ids.get(row.id))) for row in rows]

    @with_users_db_session
    def upload_user_dataset(
        self, upload_user_dataset_request: UploadUserDatasetRequest, db_session: Session
    ) -> UploadUserDatasetResponse:
        user_id = require_user_id()
        # The generated route accepts a missing body even though the spec requires one.
        if upload_user_dataset_request is None:
            raise_http_error(422, request_body_required)
        size_bytes = upload_user_dataset_request.size_bytes
        if not user_data_storage.is_upload_size_allowed(user_id, size_bytes):
            raise_http_error(413, user_dataset_too_large)
        now = datetime.now(timezone.utc)
        dataset_id = str(uuid.uuid4())
        dataset = UserDatasetOrm(
            id=dataset_id,
            user_id=user_id,
            filename=upload_user_dataset_request.filename,
            url=user_data_storage.upload_url(user_id, dataset_id),
            size_bytes=size_bytes,
            created_at=now,
        )
        db_session.add(
            UserTaskOrm(
                id=str(uuid.uuid4()), user_id=user_id, kind=TASK_KIND_GARAGE, created_at=now, datasets=[dataset]
            )
        )
        db_session.flush()
        # Signed after the insert so a failed insert never hands out a URL; a failed signature
        # rolls the insert back.
        upload = user_data_storage.sign_upload(user_id, dataset.id, size_bytes)
        return UploadUserDatasetResponse(
            dataset=_to_api(dataset, None),
            upload=SignedUpload(
                signed_url=upload.url, method=upload.method, headers=upload.headers, expires_at=upload.expires_at
            ),
        )

    @with_users_db_session
    def get_user_dataset(self, id: str, db_session: Session) -> UserDataset:
        user_id = require_user_id()
        row = _live_datasets(db_session, user_id).filter(UserDatasetOrm.id == id).one_or_none()
        if row is None:
            raise_http_error(404, user_dataset_not_found)
        task_id = _garage_task_ids(db_session, [row.id]).get(row.id)
        state = user_task_state.task_states(TASK_KIND_GARAGE, [task_id]).get(task_id) if task_id else None
        if task_id and (state is None or state.stalled):
            # Not started as far as the tracker knows, or started and then stalled. If the file is
            # there, ask for the conversion again: the upload's notification may have been lost, or the
            # worker may have died without recording it. The web app polls this endpoint, and the
            # trigger starts or restarts each conversion once, however many requests arrive.
            conversion_requests.request_conversion(user_id, row.id)
        files = None
        if state is not None and state.status == TRACKER_COMPLETED:
            files = _garage_files(_task_files(db_session, task_id))
        return _to_api(row, state, files)

    @with_users_db_session
    def delete_user_dataset(self, id: str, db_session: Session) -> None:
        user_id = require_user_id()
        row = _live_datasets(db_session, user_id).filter(UserDatasetOrm.id == id).one_or_none()
        if row is None:
            raise_http_error(404, user_dataset_not_found)
        # The tasks that use the dataset go with it: they cannot run again without it. Locked until
        # the rows are deleted, as a worker locks its task before recording its files: a build that
        # finishes during the delete either records first, and its files are all deleted here, or
        # finds the task gone and deletes the files it wrote itself.
        task_ids = [
            task_id
            for (task_id,) in db_session.query(UserTaskOrm.id)
            .join(t_user_task_dataset, t_user_task_dataset.c.task_id == UserTaskOrm.id)
            .filter(t_user_task_dataset.c.dataset_id == row.id)
            .with_for_update(of=UserTaskOrm)
        ]
        # Files first: if deleting them fails, the rows stay and the delete can be retried. Deleting the
        # rows first would leave the outputs' public URLs working with nothing left to delete them by.
        for task_id in task_ids:
            user_data_storage.delete_task_files(user_id, task_id)
        user_data_storage.delete_dataset_upload(user_id, row.id)
        # Bulk deletes so the database cascades to user_task_dataset and user_task_file.
        db_session.query(UserTaskOrm).filter(UserTaskOrm.id.in_(task_ids)).delete(synchronize_session=False)
        db_session.query(UserDatasetOrm).filter(UserDatasetOrm.id == row.id).delete(synchronize_session=False)

    @with_db_session
    def get_gtfs_dataset_parquet(self, id: str, db_session: Session) -> GtfsDatasetParquet:
        if not catalog_parquet.dataset_exists(db_session, id):
            raise_http_error(404, gtfs_dataset_not_found)
        return catalog_parquet.parquet_state(db_session, id)

    @with_db_session
    def convert_gtfs_dataset_to_parquet(self, id: str, db_session: Session) -> GtfsDatasetParquet:
        if not catalog_parquet.dataset_exists(db_session, id):
            raise_http_error(404, gtfs_dataset_not_found)
        state = catalog_parquet.parquet_state(db_session, id)
        if state.status in (GtfsDatasetParquetStatus.READY, GtfsDatasetParquetStatus.PREPARING):
            return state
        # The trigger records the conversion as started within seconds; until then a poll still
        # reads `absent`, which the web app's viewer shows as preparing once it has asked.
        try:
            conversion_requests.request_catalog_conversion(id)
        except Exception:
            logging.exception("Could not request the Parquet conversion of %s", id)
            raise_http_error(503, parquet_conversion_not_started)
        return catalog_parquet.preparing(id)


def _live_datasets(db_session: Session, user_id: str):
    """The user's datasets that have not expired.

    An expired dataset is gone from the API on its expiry date, before its files and row are deleted,
    so a user never sees a dataset that is being purged.
    """
    return db_session.query(UserDatasetOrm).filter(
        UserDatasetOrm.user_id == user_id,
        UserDatasetOrm.created_at > expiry_cutoff(),
    )


def _garage_task_ids(db_session: Session, dataset_ids: List[str]) -> Dict[str, str]:
    """The id of each dataset's `garage` task, keyed by dataset id. The newest wins if there are several."""
    if not dataset_ids:
        return {}
    rows = (
        db_session.query(t_user_task_dataset.c.dataset_id, UserTaskOrm.id)
        .join(UserTaskOrm, UserTaskOrm.id == t_user_task_dataset.c.task_id)
        .filter(t_user_task_dataset.c.dataset_id.in_(dataset_ids), UserTaskOrm.kind == TASK_KIND_GARAGE)
        .order_by(UserTaskOrm.created_at, UserTaskOrm.id)
        .all()
    )
    return {dataset_id: task_id for dataset_id, task_id in rows}


def _task_files(db_session: Session, task_id: str) -> List[Tuple[str, str]]:
    """The task's output files as (filename, URL), sorted by filename."""
    rows = (
        db_session.query(UserTaskFileOrm.filename, UserTaskFileOrm.url)
        .filter(UserTaskFileOrm.task_id == task_id)
        .order_by(UserTaskFileOrm.filename)
        .all()
    )
    return [(filename, url) for filename, url in rows]


def _garage_files(task_files: List[Tuple[str, str]]) -> Optional[UserDatasetFiles]:
    """The manifest, Parquet files and map tiles of a Garage task's output, or None until the manifest exists."""
    urls = dict(task_files)
    if MANIFEST_FILE_NAME not in urls:
        return None
    routes, stops = urls.get(ROUTES_PMTILES), urls.get(STOPS_PMTILES)
    return UserDatasetFiles(
        manifest_url=urls[MANIFEST_FILE_NAME],
        files=[
            UserDatasetFile(filename=filename, url=url)
            for filename, url in task_files
            if filename.endswith(PARQUET_SUFFIX)
        ],
        pmtiles=UserDatasetPmtiles(routes_url=routes, stops_url=stops) if routes or stops else None,
    )


def _status(state: Optional[TaskState]) -> UserDatasetStatus:
    if state is None:
        return UserDatasetStatus.PENDING_UPLOAD
    if state.final_failure:
        return UserDatasetStatus.FAILED
    # A status the tracker may add later reads as running rather than failing the request.
    return _STATUS_BY_TRACKER.get(state.status, UserDatasetStatus.RUNNING)


def _to_api(row: UserDatasetOrm, state: Optional[TaskState], files: Optional[UserDatasetFiles] = None) -> UserDataset:
    status = _status(state)
    # The phase and progress of a failed attempt are stale while it waits for a retry.
    reporting = status == UserDatasetStatus.RUNNING and state.status != TRACKER_FAILED
    return UserDataset(
        id=row.id,
        filename=row.filename,
        status=status,
        phase=state.phase if reporting else None,
        progress=state.progress if reporting else None,
        done=state.done if reporting else None,
        total=state.total if reporting else None,
        detail=state.detail if reporting else None,
        # The tracker's error message is the worker's raw exception, not meant for users.
        error=user_dataset_conversion_failed if status == UserDatasetStatus.FAILED else None,
        size_bytes=row.size_bytes,
        created_at=row.created_at,
        expires_at=expires_at(row.created_at),
        files=files,
    )
