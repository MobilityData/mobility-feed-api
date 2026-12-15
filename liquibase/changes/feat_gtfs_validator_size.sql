-- Register the per-feed GTFS validation worker size key, as feat_parquet_builder_size.sql
-- does for the Parquet builder. Same value shapes: "s", "m" or "l", or an object with the
-- size, the source that set it and an optional "locked" flag. No default: a feed with no
-- row is routed by its measured size.
INSERT INTO config_key (namespace, key, description)
VALUES (
    'gtfs_validator',
    'size',
    'GTFS validation worker size for this feed: "s", "m" or "l", or an object of the same size with the source that set it and an optional "locked" flag.'
)
ON CONFLICT (namespace, key) DO NOTHING;
