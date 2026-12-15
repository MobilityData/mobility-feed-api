import json
import logging
import os
from typing import List

REFRESH_VIEW_TASK_EXECUTOR_BODY = json.dumps(
    {"task": "refresh_materialized_view", "payload": {"dry_run": False}}
).encode()


def create_refresh_materialized_view_task():
    from google.cloud import tasks_v2

    """
    Asynchronously refresh a materialized view.
    Ensures deduplication by generating a unique task name.

    Returns:
        dict: Response message and status code.
    """
    from google.protobuf import timestamp_pb2
    from datetime import datetime, timedelta

    try:
        logging.info("Creating materialized view refresh task.")
        now = datetime.now()

        # BOUNCE WINDOW: next :00 or :30
        minute = now.minute
        if minute < 30:
            bucket_time = now.replace(minute=30, second=0, microsecond=0)
        else:
            bucket_time = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)

        timestamp_str = bucket_time.strftime("%Y-%m-%d-%H-%M")
        task_name = f"refresh-materialized-view-{timestamp_str}"

        # Convert to protobuf timestamp
        proto_time = timestamp_pb2.Timestamp()
        proto_time.FromDatetime(bucket_time)

        # Cloud Tasks setup
        project = os.getenv("PROJECT_ID")
        queue = os.getenv("MATERIALIZED_VIEW_QUEUE")
        logging.debug("Queue name from env: %s", queue)
        gcp_region = os.getenv("GCP_REGION")
        environment_name = os.getenv("ENVIRONMENT")
        url = f"https://{gcp_region}-" f"{project}.cloudfunctions.net/" f"tasks_executor-{environment_name}"
        # Enqueue the task
        try:
            create_http_task_with_name(
                client=tasks_v2.CloudTasksClient(),
                body=REFRESH_VIEW_TASK_EXECUTOR_BODY,
                url=url,
                project_id=project,
                gcp_region=gcp_region,
                queue_name=queue,
                task_name=task_name,
                task_time=proto_time,
                http_method=tasks_v2.HttpMethod.POST,
            )
            logging.info("Scheduled refresh materialized view task for %s", task_name)
            return {"message": "Refresh task for %s scheduled." % task_name}, 200
        except Exception as e:
            if "ALREADY_EXISTS" in str(e):
                logging.info("Task already exists for %s, skipping.", task_name)

    except Exception as error:
        logging.error("Error enqueuing task: %s", error)
        return {"error": "Error enqueuing task: %s" % error}, 500


def create_web_revalidation_task(feed_stable_ids: List[str]) -> None:
    """
    Enqueue a Cloud Task to revalidate the website cache for specific feed pages.
    Uses time-bucketed task names for deduplication: multiple calls for the same
    feed within the same 30-minute window are collapsed into one task.

    Args:
        feed_stable_ids: List of feed stable IDs whose pages should be revalidated.
    """
    from google.cloud import tasks_v2
    from google.protobuf import timestamp_pb2
    from datetime import datetime, timedelta

    if not feed_stable_ids:
        return

    try:
        now = datetime.now()

        # BOUNCE WINDOW: next :00 or :30 (same pattern as materialized view refresh)
        minute = now.minute
        if minute < 30:
            bucket_time = now.replace(minute=30, second=0, microsecond=0)
        else:
            bucket_time = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)

        proto_time = timestamp_pb2.Timestamp()
        proto_time.FromDatetime(bucket_time)

        project = os.getenv("PROJECT_ID")
        queue = os.getenv("WEB_REVALIDATION_QUEUE")
        gcp_region = os.getenv("GCP_REGION")
        environment_name = os.getenv("ENVIRONMENT")
        url = f"https://{gcp_region}-{project}.cloudfunctions.net/" f"tasks_executor-{environment_name}"

        if not queue:
            logging.warning(
                "WEB_REVALIDATION_QUEUE not set; skipping revalidation for %s",
                feed_stable_ids,
            )
            return

        client = tasks_v2.CloudTasksClient()
        timestamp_str = bucket_time.strftime("%Y-%m-%d-%H-%M")

        for feed_stable_id in feed_stable_ids:
            task_name = f"revalidate-{feed_stable_id}-{timestamp_str}"
            body = json.dumps(
                {
                    "task": "revalidate_feed",
                    "payload": {"feed_stable_id": feed_stable_id},
                }
            ).encode()

            try:
                create_http_task_with_name(
                    client=client,
                    body=body,
                    url=url,
                    project_id=project,
                    gcp_region=gcp_region,
                    queue_name=queue,
                    task_name=task_name,
                    task_time=proto_time,
                    http_method=tasks_v2.HttpMethod.POST,
                )
                logging.info(
                    "Scheduled web revalidation task for feed %s (%s)",
                    feed_stable_id,
                    task_name,
                )
            except Exception as e:
                if "ALREADY_EXISTS" in str(e):
                    logging.info(
                        "Revalidation task already exists for %s, skipping.",
                        task_name,
                    )
                else:
                    logging.error(
                        "Error creating revalidation task for %s: %s",
                        feed_stable_id,
                        e,
                    )

    except Exception as error:
        logging.error("Error enqueuing revalidation tasks: %s", error)


# How many feed ids ride in one revalidation request.
WEB_REVALIDATION_CHUNK_SIZE = 50


def create_web_revalidation_batch_tasks(
    feed_stable_ids: List[str],
    dedup_key: str,
    chunk_size: int = WEB_REVALIDATION_CHUNK_SIZE,
) -> int:
    """
    Enqueue Cloud Tasks to revalidate the website cache for many feed pages at once.

    The batch counterpart to `create_web_revalidation_task`, which enqueues one task per feed
    and dedupes each on a 30-minute time bucket. That shape suits a single feed reacting to its
    own dataset; it does not suit a nightly job that can change hundreds at once.

    Deduplication is by caller-supplied identity rather than by clock: `dedup_key` names the
    unit of work that may be redelivered (a seal run's batch, say), so replaying it produces the
    same task names and Cloud Tasks refuses the duplicates. Tasks are scheduled immediately -
    the bounce window exists to collapse repeat calls for one feed, and a run-scoped key has
    nothing to collapse.

    Args:
        feed_stable_ids: Feed stable IDs whose pages should be revalidated. Every one of them is
            enqueued; there is no cap, because leaving a page stale is the bug this exists to
            fix.
        dedup_key: Identifies the work being enqueued, e.g. f"{run_id}-{batch_id}". Must be
            unique per logical unit of work and stable across its retries.
        chunk_size: Feed ids per task.

    Returns:
        The number of tasks enqueued.
    """
    from google.cloud import tasks_v2

    if not feed_stable_ids:
        return 0

    project = os.getenv("PROJECT_ID")
    queue = os.getenv("WEB_REVALIDATION_QUEUE")
    gcp_region = os.getenv("GCP_REGION")
    environment_name = os.getenv("ENVIRONMENT")

    if not queue:
        logging.warning(
            "WEB_REVALIDATION_QUEUE not set; skipping revalidation of %d feed(s)",
            len(feed_stable_ids),
        )
        return 0

    url = f"https://{gcp_region}-{project}.cloudfunctions.net/" f"tasks_executor-{environment_name}"
    ids = list(feed_stable_ids)
    chunks = [ids[start : start + chunk_size] for start in range(0, len(ids), chunk_size)]

    try:
        client = tasks_v2.CloudTasksClient()
        for index, chunk in enumerate(chunks):
            task_name = f"revalidate-batch-{dedup_key}-{index:04d}"
            body = json.dumps(
                {
                    "task": "revalidate_feed",
                    "payload": {"feed_stable_ids": chunk},
                }
            ).encode()
            # `create_http_task_with_name` logs and swallows its own errors, including the
            # already-exists case a redelivery produces, so one bad chunk cannot cost the rest.
            create_http_task_with_name(
                client=client,
                body=body,
                url=url,
                project_id=project,
                gcp_region=gcp_region,
                queue_name=queue,
                task_name=task_name,
                task_time=None,
                http_method=tasks_v2.HttpMethod.POST,
            )
        logging.info(
            "Scheduled %d web revalidation task(s) for %d feed(s) (dedup_key=%s)",
            len(chunks),
            len(ids),
            dedup_key,
        )
        return len(chunks)
    except Exception as error:
        logging.error("Error enqueuing batched revalidation tasks: %s", error)
        return 0


def create_http_task_with_name(
    client: any,  # tasks_v2.CloudTasksClient
    body: bytes,
    url: str,
    project_id: str,
    gcp_region: str,
    queue_name: str,
    task_name: str,
    task_time,
    http_method: any,  # tasks_v2.HttpMethod
    timeout_s: int = 1800,  # 30 minutes
    raise_on_error: bool = False,
    oidc_audience: str | None = None,
):
    """Creates a GCP Cloud Task.

    `raise_on_error` is for callers that record state on the strength of the enqueue.
    Off by default: the original callers are fire-and-forget.

    `oidc_audience` defaults to the full URL. A Cloud Run service checks it against its
    own URL, so a target with a path needs the service URL passed here.
    """
    from google.cloud import tasks_v2
    from google.protobuf import duration_pb2

    token = tasks_v2.OidcToken(
        service_account_email=os.getenv("SERVICE_ACCOUNT_EMAIL"),
        audience=oidc_audience,
    )

    parent = client.queue_path(project_id, gcp_region, queue_name)
    logging.info("Queue parent path: %s", parent)

    task = tasks_v2.Task(
        # If task_name is provided, it will be used; otherwise, a unique name will be generated.
        # This is useful for deduplication purposes.
        name=f"{parent}/tasks/{task_name}" if task_name else None,
        schedule_time=task_time,
        http_request=tasks_v2.HttpRequest(
            url=url,
            http_method=http_method,
            oidc_token=token,
            body=body,
            headers={"Content-Type": "application/json"},
        ),
        dispatch_deadline=duration_pb2.Duration(seconds=timeout_s),
    )
    try:
        client.create_task(parent=parent, task=task)
        logging.info("Task created with task_name: %s", task_name)
    except Exception as e:
        if "Requested entity already exists" in str(e):
            logging.info("Task already exists for %s, skipping.", task_name)
        else:
            logging.error("Error creating task: %s", e)
            if raise_on_error:
                raise
