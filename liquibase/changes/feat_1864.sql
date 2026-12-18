-- Feed requests submitted by contributors through the public API.
-- A request is stored as `pending` and does not create or change any feed: an `add` request
-- creates the feed and an `update` request changes it only once a reviewer
-- approves it in the operations API.
CREATE TYPE feed_request_type AS ENUM (
    'add',
    'update'
);

CREATE TYPE feed_request_status AS ENUM (
    'pending',
    'approved',
    'rejected'
);

CREATE TABLE IF NOT EXISTS feed_request (
    id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    request_type     feed_request_type   NOT NULL,
    status           feed_request_status NOT NULL DEFAULT 'pending',
    data_type        datatype            NOT NULL,

    -- The submitted request body
    payload          JSONB NOT NULL,

    user_id          TEXT NOT NULL,
    user_email       TEXT,

    -- NULL for an add request until it is approved; required for an update request.
    feed_id          VARCHAR(255),

    github_issue_url TEXT,

    reviewed_by      TEXT,
    reviewed_at      TIMESTAMPTZ,
    review_comments    TEXT,

    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),

    CONSTRAINT feed_request_feed_id_fkey
        FOREIGN KEY (feed_id)
        REFERENCES feed(id)
        ON DELETE SET NULL,
    CONSTRAINT feed_request_data_type_check
        CHECK (data_type IN ('gtfs', 'gtfs_rt')),
    CONSTRAINT feed_request_update_has_feed_check
        CHECK (request_type <> 'update' OR feed_id IS NOT NULL)
);

CREATE INDEX IF NOT EXISTS idx_feed_request_status_type
    ON feed_request (status, request_type);

CREATE INDEX IF NOT EXISTS idx_feed_request_feed_id
    ON feed_request (feed_id);

CREATE INDEX IF NOT EXISTS idx_feed_request_user_id
    ON feed_request (user_id);
