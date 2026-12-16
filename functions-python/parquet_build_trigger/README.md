# Parquet Build Trigger

Starts the Parquet conversion of a dataset, once, and queues it on the
[Parquet Builder](../parquet_builder/README.md) worker sized for it: a dataset a user
uploaded to the Garage, or a catalog GTFS dataset a Garage user asked to browse.

Subscribed to the `parquet-build-requests-<env>` topic, which receives:

- **Upload notifications:** the user datasets bucket's `OBJECT_FINALIZE` events. Only
  `<user_key>/uploads/<dataset_id>/source.zip` is acted on, and only when `user_key` is
  the dataset owner's.
- **API requests:** `{"user_dataset_id": "..."}`, published by `GET
  /v1/garage/datasets/{id}` when the dataset is still waiting for its upload but the
  file is already in the bucket, so a lost notification cannot leave it waiting.
- **Catalog requests:** `{"gtfs_dataset_id": "..."}`, published by `POST
  /v1/garage/gtfs_datasets/{id}/parquet` when the dataset has no Parquet, or its Parquet
  failed, stalled or expired.

For each user dataset request it:

1. Loads the dataset and its newest `garage` task from the users database. Unknown,
   expired or another user's datasets are ignored.
2. Stops if the task already has a tracking row, under any converter version, unless
   that build has stalled.
3. Reads the largest uncompressed file from the zip's central directory, without
   downloading the zip, and picks the worker size with the builder's routing table.
4. Records the task as `triggered` with `TaskExecutionTracker.try_trigger`, queues the
   build, then commits. Of two requests at once, the second waits for the first and
   then does nothing; if queuing fails, the record is rolled back.

A build whose tracking row has not changed for 45 minutes has stalled: its worker died
without recording anything, or its queued task was lost. The next request restarts it,
one size up from the size it last ran on if it died while running, and records the stall
as a failed attempt. A build that stalled under an older converter version is restarted
under the current one. Once
the build's attempts are spent it is failed for good. The Garage API asks again for a
stalled dataset while the user has it open, at most once every two minutes per API
instance.

A message that can never be acted on is acknowledged. Any other error is raised, so
Pub/Sub redelivers the message.

For a catalog request it does what `POST /v1/operations/gtfs_datasets/{id}/parquet` does,
with the same sizing (`helpers/parquet_requests.py`): it stops if the dataset is converted
and not expired, or a build is running and not stalled; otherwise it records the dataset
as `triggered`, commits, and queues the build. The check and the record hold the row's
lock, so of two requests at once only one queues a build. If queuing fails, the dataset is marked
`failed` and the message is redelivered.

# GCP environment variables

- `FEEDS_DATABASE_URL`, `USERS_DATABASE_URL` (secrets)
- `USER_DATASETS_BUCKET_NAME`, `USER_DATA_SERVICE_ACCOUNT`, `USER_DATA_RETENTION_DAYS`
- `PARQUET_BUILDER_QUEUE_S`, `PARQUET_BUILDER_QUEUE_M`, `PARQUET_BUILDER_QUEUE_L`,
  `PROJECT_ID`, `GCP_REGION`, `ENVIRONMENT`: where builds are queued
- `DATASETS_BUCKET_NAME`: the catalog datasets bucket, read for an archive's size when
  the database has none

# Unit tests

```bash
scripts/api-tests.sh --folder functions-python/parquet_build_trigger
```

The tests use the local test databases (`docker-compose` `postgres-test`).

# Monitoring

- The function's error rate, and the age of the oldest unacknowledged message on the
  topic's subscription: a failing trigger is retried for the subscription's retention
  and then dropped.
- `task_execution_log` rows with `task_name = garage` that are `triggered` or
  `in_progress` for more than an hour, and `task_execution_attempt` rows with
  `failure_kind = stalled`.
