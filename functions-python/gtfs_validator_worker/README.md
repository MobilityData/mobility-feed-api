# GTFS validator worker

**Patterns used:** [T-shirt sizing](../../docs/building-blocks/tshirt-sizing.md), [Task execution tracking](../../docs/building-blocks/task-execution-tracking.md), [Per-feed configuration](../../docs/building-blocks/README.md#per-feed-configuration)

Runs the gtfs-validator CLI on one stored dataset and publishes its reports. A container on
Cloud Run, as `gtfs-validator-{s,m,l}-<env>`, each fed by its own Cloud Tasks queue.

## Usage

`POST /tasks/validate-dataset`:

```json
{"feed_id": "mdb-1", "dataset_id": "mdb-1-202601010000", "bypass_db_update": false}
```

Writes `report_<version>.json`, `report_<version>.html` and `system_errors_<version>.json`
to `gs://<DATASETS_BUCKET_NAME>/<feed>/<dataset>/`, then queues `process-validation-report`.
When the validator exits with an error (an unreadable archive, for example), only
`system_errors_<version>.json` is published and nothing is queued, as the workflow does.
Skips datasets that already have all three files. Always answers 200: failures are
recorded in `task_execution_attempt` (`task_name` `gtfs_validation`, `run_id` the version).

`POST /tasks/validate-user-dataset`, for a dataset a user uploaded to the Garage:

```json
{"user_task_id": "3f1c2d9e-8b7a-4c5d-9e0f-1a2b3c4d5e6f", "variant_basis": "auto"}
```

Validates the upload's `source.zip` from the user datasets bucket and writes the same three
files to the task's folder in the user task outputs bucket, then records them in
`user_task_file`, so deleting the dataset removes them. No catalog database writes and no
`process-validation-report`. Does nothing when the task already has a report from this
version. Tracked in `task_execution_log` as `garage_validation`, run `garage_validation`,
entity the user task id, which is what the Garage API reads; the version is in the
metadata. Queued by `parquet_build_trigger`, on the upload's notification or the user's
request, on the size its total uncompressed size picks. A resource failure is re-queued one
size up; any other failure is final.

`GET /version` returns the validator version. `GET /health` returns ok.

## Worker sizes

Routed by the dataset's total uncompressed size.

| Size | Memory | JVM heap | Takes |
|---|---|---|---|
| s | 2Gi | 768MiB | under 600MB |
| m | 8Gi | 6GiB | 600MB to 1GB |
| l | 16Gi | 12.5GiB | 1GB and over |

- Out of memory or disk: the worker saves a `gtfs_validator/size` override one size up and
  re-queues the run there.
- After 3 runs whose peak RSS and size are both under 60% of the smaller size's heap and
  bound, the override moves back down.
- Heap follows trip count more than bytes. On dev, feeds up to 596MB fit s at 55-91% of the
  heap; a 1.4GB feed failed on s and used 1.8GiB on m.
- Change sizes in [`helpers/validator_policy.py`](../helpers/validator_policy.py) and
  `gtfs_validator_sizes` in `infra/functions-python/main.tf` together.

## Validator version

The jar is the GitHub release asset, pinned by URL and sha256 in the `Dockerfile`. The worker
refuses a `-SNAPSHOT` jar, so reports are only published for released versions.
