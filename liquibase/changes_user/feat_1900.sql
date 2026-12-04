-- liquibase formatted sql

-- changeset MobilityData:feat_1900 runOnChange:true
-- comment: Add user_dataset, user_task, user_task_dataset and user_task_file: the datasets users upload, the tasks that process them and the tasks' output files

DROP TABLE IF EXISTS user_task_file, user_task_dataset, user_task, user_dataset;

-- A file a user uploaded.
CREATE TABLE IF NOT EXISTS user_dataset (
    id         TEXT PRIMARY KEY DEFAULT gen_random_uuid()::text,
    user_id    TEXT NOT NULL REFERENCES app_user(id) ON DELETE CASCADE,
    filename   TEXT NOT NULL CHECK (char_length(filename) BETWEEN 1 AND 200),
    -- The uploaded file's URL in the private datasets bucket.
    url        TEXT NOT NULL,
    size_bytes BIGINT NOT NULL CHECK (size_bytes > 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_user_dataset_user_created ON user_dataset (user_id, created_at DESC);

-- A unit of work a user started on one or more datasets, such as the Garage conversion. Its
-- execution state (status, progress, error) is in the feeds database's task_execution_log, with
-- task_name = kind and entity_id = id.
CREATE TABLE IF NOT EXISTS user_task (
    id         TEXT PRIMARY KEY DEFAULT gen_random_uuid()::text,
    user_id    TEXT NOT NULL REFERENCES app_user(id) ON DELETE CASCADE,
    kind       TEXT NOT NULL CHECK (kind IN ('garage')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_user_task_user ON user_task (user_id);

-- The datasets a task works on. A dataset can be used by several tasks. A dataset still used by a
-- task cannot be deleted: delete its tasks first. The check is deferred to commit so that deleting
-- a user, which cascades to both tables in no guaranteed order, still works.
CREATE TABLE IF NOT EXISTS user_task_dataset (
    task_id    TEXT NOT NULL REFERENCES user_task(id) ON DELETE CASCADE,
    dataset_id TEXT NOT NULL REFERENCES user_dataset(id) ON DELETE NO ACTION DEFERRABLE INITIALLY DEFERRED,
    PRIMARY KEY (task_id, dataset_id)
);
CREATE INDEX IF NOT EXISTS idx_user_task_dataset_dataset ON user_task_dataset (dataset_id);

-- The files a task wrote to the public task outputs bucket, recorded by the worker when the task
-- completes, so the API returns their URLs without listing the bucket.
CREATE TABLE IF NOT EXISTS user_task_file (
    task_id    TEXT NOT NULL REFERENCES user_task(id) ON DELETE CASCADE,
    -- The file's path relative to the task's output folder, such as stops.parquet.
    filename   TEXT NOT NULL,
    url        TEXT NOT NULL,
    size_bytes BIGINT NOT NULL CHECK (size_bytes >= 0),
    PRIMARY KEY (task_id, filename)
);
