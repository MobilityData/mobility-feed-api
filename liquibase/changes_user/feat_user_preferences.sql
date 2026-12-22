-- liquibase formatted sql

-- changeset MobilityData:feat_user_preferences_tables
-- comment: Add preference and user_preference: per-user options with a default, following feature_flag and user_feature_flag

-- An option a user can set, such as garage.auto_validate. Scalar values only.
CREATE TABLE preference (
    namespace       TEXT NOT NULL,
    key             TEXT NOT NULL,
    description     TEXT,
    value_type      TEXT NOT NULL DEFAULT 'boolean'
                        CHECK (value_type IN ('boolean','string','numeric')),
    default_value   JSONB NOT NULL,
    -- The option is only available to users for whom this feature flag is on; NULL means always.
    -- Plain text, not a foreign key: flags are created through the Operations API, not Liquibase.
    feature_flag_id TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (namespace, key),
    CHECK (jsonb_typeof(default_value) = CASE value_type WHEN 'numeric' THEN 'number' ELSE value_type END)
);

-- A user's value for an option. No row means the user has the default.
CREATE TABLE user_preference (
    user_id    TEXT NOT NULL REFERENCES app_user(id) ON DELETE CASCADE,
    namespace  TEXT NOT NULL,
    key        TEXT NOT NULL,
    value      JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, namespace, key),
    FOREIGN KEY (namespace, key) REFERENCES preference(namespace, key) ON DELETE CASCADE
);

-- changeset MobilityData:feat_user_preferences_garage_auto_validate
-- comment: Register garage.auto_validate, gated by the garage_auto_validate feature flag
-- Validates every dataset the user uploads to the Garage unless the upload says otherwise. The
-- garage_auto_validate flag is created through the Operations API; until then the option is unavailable.
INSERT INTO preference (namespace, key, description, value_type, default_value, feature_flag_id)
VALUES (
    'garage',
    'auto_validate',
    'Validate each dataset uploaded to the Garage with the GTFS validator.',
    'boolean',
    'false',
    'garage_auto_validate'
)
ON CONFLICT (namespace, key) DO NOTHING;

-- changeset MobilityData:feat_user_task_garage_validation runAlways:true
-- comment: Allow user tasks of kind garage_validation: the GTFS validation of a Garage dataset
-- A new changeset rather than an edit of feat_1900, which is runOnChange and recreates user_task with
-- only the 'garage' kind. runAlways, so the check is put back after any such rerun; it is idempotent.
ALTER TABLE user_task DROP CONSTRAINT IF EXISTS user_task_kind_check;
ALTER TABLE user_task ADD CONSTRAINT user_task_kind_check CHECK (kind IN ('garage', 'garage_validation'));
