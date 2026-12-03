import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from feeds_gen.apis.task_runs_api import router
from feeds_gen.models.extra_models import TokenModel
from feeds_gen.security_api import get_token_ApiKeyAuth
from feeds_operations.impl.task_runs_api_impl import TaskRunsApiImpl
from shared.database.database import with_db_session
from shared.database_gen.sqlacodegen_models import (
    Gtfsdataset,
    Gtfsfeed,
    TaskExecutionLog,
    TaskRun,
    Validationreport,
)
from shared.helpers.task_execution.task_names import TaskName
from shared.notifications.notification_constants import DISPATCH_RUN_TASK_NAME
from test_shared.test_utils.database_utils import default_db_url

VALIDATION_RUN_ID = uuid.UUID("22222222-0000-0000-0000-000000000001")
OLD_VALIDATION_RUN_ID = uuid.UUID("22222222-0000-0000-0000-000000000002")
PARQUET_RUN_ID = uuid.UUID("22222222-0000-0000-0000-000000000003")
VERSION = "9.0.0"


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@with_db_session(db_url=default_db_url)
def _seed(db_session=None):
    now = _now()
    db_session.add_all(
        [
            TaskRun(
                id=VALIDATION_RUN_ID,
                task_name=TaskName.GTFS_VALIDATION.value,
                run_id=VERSION,
                status="in_progress",
                total_count=10,
                params={"force_update": True},
                created_at=now - timedelta(hours=2),
            ),
            TaskRun(
                id=OLD_VALIDATION_RUN_ID,
                task_name=TaskName.GTFS_VALIDATION.value,
                run_id="8.0.1",
                status="completed",
                total_count=1,
                created_at=now - timedelta(days=200),
                completed_at=now - timedelta(days=199),
            ),
            TaskRun(
                id=PARQUET_RUN_ID,
                task_name=TaskName.PARQUET_GENERATION.value,
                run_id="1",
                status="in_progress",
                created_at=now - timedelta(days=1),
            ),
        ]
    )
    db_session.flush()

    def log(entity_id, status, completed_ago=None, **kwargs):
        return TaskExecutionLog(
            task_run_id=VALIDATION_RUN_ID,
            task_name=TaskName.GTFS_VALIDATION.value,
            run_id=VERSION,
            entity_id=entity_id,
            status=status,
            triggered_at=now - timedelta(hours=2),
            completed_at=(now - completed_ago if completed_ago is not None else None),
            **kwargs,
        )

    db_session.add_all(
        [
            log("ds-1", "completed", timedelta(minutes=10), metadata_={"notices": 2}),
            log("ds-2", "completed", timedelta(minutes=20), metadata_={"notices": 3}),
            log("ds-3", "completed", timedelta(hours=3)),
            log("ds-4", "failed", timedelta(minutes=5), error_message="timeout"),
            log("ds-5", "failed", timedelta(minutes=6), error_message="timeout"),
            log("ds-6", "failed", timedelta(minutes=7), error_message="no file"),
            log("ds-7", "triggered", execution_ref="executions/abc"),
            # Progress stored on a running entry must not be summed into results.
            TaskExecutionLog(
                task_run_id=VALIDATION_RUN_ID,
                task_name=TaskName.GTFS_VALIDATION.value,
                run_id=VERSION,
                entity_id="ds-8",
                status="in_progress",
                triggered_at=now - timedelta(minutes=1),
                metadata_={"notices": 100, "done": 1},
            ),
            TaskExecutionLog(
                task_run_id=OLD_VALIDATION_RUN_ID,
                task_name=TaskName.GTFS_VALIDATION.value,
                run_id="8.0.1",
                entity_id="ds-1",
                status="completed",
                triggered_at=now - timedelta(days=200),
                completed_at=now - timedelta(days=199),
            ),
        ]
    )
    db_session.commit()


@with_db_session(db_url=default_db_url)
def _clear(db_session=None):
    db_session.query(TaskExecutionLog).delete()
    db_session.query(TaskRun).delete()
    db_session.commit()


@pytest.fixture(autouse=True)
def task_runs():
    _clear()
    _seed()
    yield
    _clear()


@pytest.fixture
def validation_reports():
    """mdb-40's latest dataset gets a 9.0.0 report, mdb-400's only an 8.0.1 one.

    Yields the coverage measured before seeding, so tests assert on the difference
    and don't depend on what else the shared test database holds.
    """
    baseline = TaskRunsApiImpl().get_task_run_validation_coverage(
        id=str(VALIDATION_RUN_ID)
    )

    @with_db_session(db_url=default_db_url)
    def seed(db_session=None):
        for feed_id, dataset_id, version in [
            ("mdb-40", "test-ds-40", VERSION),
            ("mdb-400", "test-ds-400", "8.0.1"),
        ]:
            dataset = Gtfsdataset(id=dataset_id, feed_id=feed_id, stable_id=dataset_id)
            report = Validationreport(
                id=f"report-{dataset_id}", validator_version=version
            )
            report.datasets = [dataset]
            db_session.add_all([dataset, report])
            db_session.flush()
            db_session.get(Gtfsfeed, feed_id).latest_dataset_id = dataset_id
        db_session.commit()

    @with_db_session(db_url=default_db_url)
    def clear(db_session=None):
        for feed_id in ("mdb-40", "mdb-400"):
            db_session.get(Gtfsfeed, feed_id).latest_dataset_id = None
        db_session.flush()
        db_session.query(Validationreport).filter(
            Validationreport.id.like("report-test-ds-%")
        ).delete(synchronize_session=False)
        db_session.query(Gtfsdataset).filter(Gtfsdataset.id.like("test-ds-%")).delete(
            synchronize_session=False
        )
        db_session.commit()

    seed()
    yield baseline
    clear()


def _error(fn, **kwargs) -> HTTPException:
    with pytest.raises(HTTPException) as exc:
        fn(**kwargs)
    return exc.value


def test_task_names_come_from_the_enum():
    names = TaskRunsApiImpl().list_task_names()
    assert [n.name for n in names] == [t.value for t in TaskName]
    assert all(n.label and n.description and n.run_id_meaning for n in names)


def test_dispatch_task_name_is_in_the_enum():
    # notification_constants lives in api/src/shared, which can't import the helpers
    # enum, so the two are tied together here.
    assert TaskName(DISPATCH_RUN_TASK_NAME) is TaskName.NOTIFICATIONS_DISPATCH_RUN


def test_list_runs_newest_first_with_counts():
    result = TaskRunsApiImpl().list_task_runs()
    assert result.total == 3
    assert [r.id for r in result.runs] == [
        str(VALIDATION_RUN_ID),
        str(PARQUET_RUN_ID),
        str(OLD_VALIDATION_RUN_ID),
    ]
    run = result.runs[0]
    assert run.counts.model_dump() == {
        "triggered": 1,
        "in_progress": 1,
        "completed": 3,
        "failed": 3,
        "pending": 2,
    }
    assert run.created_at.tzinfo is not None
    assert run.last_activity_at is not None
    assert result.runs[1].counts.pending == 0  # no total_count


def test_list_runs_filters():
    api = TaskRunsApiImpl()
    by_task = api.list_task_runs(task_name="gtfs_validation")
    assert {r.run_id for r in by_task.runs} == {VERSION, "8.0.1"}

    by_status = api.list_task_runs(status="completed")
    assert [r.run_id for r in by_status.runs] == ["8.0.1"]

    recent = api.list_task_runs(
        created_after=(datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
    )
    assert recent.total == 2

    page = api.list_task_runs(limit=1, offset=1)
    assert page.total == 3 and len(page.runs) == 1
    assert page.runs[0].id == str(PARQUET_RUN_ID)


def test_list_runs_rejects_unknown_task_name_and_status():
    api = TaskRunsApiImpl()
    assert _error(api.list_task_runs, task_name="gtfs_validaton").status_code == 400
    assert _error(api.list_task_runs, status="done").status_code == 400
    assert _error(api.list_task_runs, created_after="yesterday").status_code == 400


def test_get_run_detail():
    run = TaskRunsApiImpl().get_task_run(id=str(VALIDATION_RUN_ID))
    assert run.run_id == VERSION
    assert run.params == {"force_update": True}
    assert run.completed_last_hour == 2
    # 10 - 3 completed - 3 failed = 4 remaining at 2 per hour.
    assert run.estimated_seconds_remaining == 7200
    assert [(e.error_message, e.count) for e in run.top_errors] == [
        ("timeout", 2),
        ("no file", 1),
    ]
    assert run.metadata_summary == {"notices": 5}


def test_finished_run_has_no_estimate():
    run = TaskRunsApiImpl().get_task_run(id=str(OLD_VALIDATION_RUN_ID))
    assert run.estimated_seconds_remaining is None
    assert run.counts.completed == 1


def test_get_run_not_found():
    api = TaskRunsApiImpl()
    assert _error(api.get_task_run, id=str(uuid.uuid4())).status_code == 404
    assert _error(api.get_task_run, id="not-a-uuid").status_code == 404


def test_list_entities():
    api = TaskRunsApiImpl()
    all_entries = api.list_task_run_entities(id=str(VALIDATION_RUN_ID))
    assert all_entries.total == 8
    # Most recently changed first: ds-8 was triggered a minute ago.
    assert all_entries.entities[0].entity_id == "ds-8"

    failed = api.list_task_run_entities(id=str(VALIDATION_RUN_ID), status="failed")
    assert {e.entity_id for e in failed.entities} == {"ds-4", "ds-5", "ds-6"}
    assert all(e.error_message for e in failed.entities)

    one = api.list_task_run_entities(id=str(VALIDATION_RUN_ID), entity_id="ds-7")
    assert [e.execution_ref for e in one.entities] == ["executions/abc"]

    assert (
        _error(
            api.list_task_run_entities, id=str(VALIDATION_RUN_ID), status="done"
        ).status_code
        == 400
    )


def test_validation_coverage(validation_reports):
    baseline = validation_reports
    coverage = TaskRunsApiImpl().get_task_run_validation_coverage(
        id=str(VALIDATION_RUN_ID)
    )

    def active(c):
        return next(
            (
                (s.latest_datasets, s.with_report)
                for s in c.by_feed_status
                if s.feed_status == "active"
            ),
            (0, 0),
        )

    assert coverage.validator_version == VERSION
    # Both seeded feeds are active; only mdb-40's dataset has a 9.0.0 report.
    assert coverage.latest_datasets - baseline.latest_datasets == 2
    assert coverage.with_report - baseline.with_report == 1
    assert active(coverage)[0] - active(baseline)[0] == 2
    assert active(coverage)[1] - active(baseline)[1] == 1


def test_validation_coverage_only_for_validation_runs():
    error = _error(
        TaskRunsApiImpl().get_task_run_validation_coverage, id=str(PARQUET_RUN_ID)
    )
    assert error.status_code == 400


@with_db_session(db_url=default_db_url)
def _set_total_count(run_id, total, db_session=None):
    db_session.get(TaskRun, run_id).total_count = total
    db_session.commit()


def test_estimate_survives_a_resumed_dispatch():
    # A resumed rebuild calls start_run again with only the datasets still missing,
    # overwriting total_count with a number below what is already tracked.
    _set_total_count(VALIDATION_RUN_ID, 2)
    run = TaskRunsApiImpl().get_task_run(id=str(VALIDATION_RUN_ID))
    assert run.counts.pending == 0
    # 1 triggered + 1 in progress left at 2 completions per hour.
    assert run.estimated_seconds_remaining == 3600


@with_db_session(db_url=default_db_url)
def _add_run(task_name, run_id, db_session=None):
    db_session.add(
        TaskRun(id=uuid.uuid4(), task_name=task_name, run_id=run_id, status="completed")
    )
    db_session.commit()


def test_runs_of_unknown_tasks_are_listed_but_not_filterable():
    # A name no longer in the enum, e.g. from a branch deployed to dev.
    _add_run("notifications_dispatch", "legacy-1")
    api = TaskRunsApiImpl()
    assert "notifications_dispatch" in {r.task_name for r in api.list_task_runs().runs}
    error = _error(api.list_task_runs, task_name="notifications_dispatch")
    assert error.status_code == 400


def test_created_bounds_include_after_and_exclude_before():
    api = TaskRunsApiImpl()
    old = next(r for r in api.list_task_runs().runs if r.run_id == "8.0.1")
    at = old.created_at.isoformat()
    assert "8.0.1" in {r.run_id for r in api.list_task_runs(created_after=at).runs}
    assert "8.0.1" not in {r.run_id for r in api.list_task_runs(created_before=at).runs}


def test_sub_resources_of_unknown_run_are_not_found():
    api = TaskRunsApiImpl()
    unknown = str(uuid.uuid4())
    assert _error(api.list_task_run_entities, id=unknown).status_code == 404
    assert _error(api.get_task_run_validation_coverage, id=unknown).status_code == 404


def test_routes():
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_token_ApiKeyAuth] = lambda: TokenModel(sub="test")
    client = TestClient(app)

    names = client.get("/v1/operations/task_names")
    assert names.status_code == 200
    assert names.json()[0]["name"] == "gtfs_validation"

    runs = client.get(
        "/v1/operations/task_runs", params={"task_name": "parquet_generation"}
    )
    assert runs.status_code == 200
    assert runs.json()["runs"][0]["id"] == str(PARQUET_RUN_ID)

    assert (
        client.get(f"/v1/operations/task_runs/{VALIDATION_RUN_ID}").status_code == 200
    )
    entities = client.get(
        f"/v1/operations/task_runs/{VALIDATION_RUN_ID}/entities",
        params={"status": "triggered"},
    )
    assert entities.json()["total"] == 1
    assert (
        client.get("/v1/operations/task_runs", params={"task_name": "nope"}).status_code
        == 400
    )
