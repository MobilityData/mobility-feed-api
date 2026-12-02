-- Recompute GTFS validation report counters from each report's own notices.
-- They previously also summed notices from the dataset's earlier reports.
-- Reports without stored notices are left untouched.
WITH counts AS (
    SELECT
        n.validation_report_id AS id,
        COALESCE(SUM(n.total_notices) FILTER (WHERE n.severity = 'ERROR'), 0) AS total_error,
        COALESCE(SUM(n.total_notices) FILTER (WHERE n.severity = 'WARNING'), 0) AS total_warning,
        COALESCE(SUM(n.total_notices) FILTER (WHERE n.severity = 'INFO'), 0) AS total_info,
        COUNT(DISTINCT n.notice_code) FILTER (WHERE n.severity = 'ERROR') AS unique_error_count,
        COUNT(DISTINCT n.notice_code) FILTER (WHERE n.severity = 'WARNING') AS unique_warning_count,
        COUNT(DISTINCT n.notice_code) FILTER (WHERE n.severity = 'INFO') AS unique_info_count
    FROM notice n
    WHERE EXISTS (
        SELECT 1 FROM validationreportgtfsdataset g
        WHERE g.validation_report_id = n.validation_report_id
    )
    GROUP BY n.validation_report_id
)
UPDATE validationreport vr
SET
    total_error = c.total_error,
    total_warning = c.total_warning,
    total_info = c.total_info,
    unique_error_count = c.unique_error_count,
    unique_warning_count = c.unique_warning_count,
    unique_info_count = c.unique_info_count
FROM counts c
WHERE vr.id = c.id
  AND (
      vr.total_error IS DISTINCT FROM c.total_error
      OR vr.total_warning IS DISTINCT FROM c.total_warning
      OR vr.total_info IS DISTINCT FROM c.total_info
      OR vr.unique_error_count IS DISTINCT FROM c.unique_error_count
      OR vr.unique_warning_count IS DISTINCT FROM c.unique_warning_count
      OR vr.unique_info_count IS DISTINCT FROM c.unique_info_count
  );

REFRESH MATERIALIZED VIEW CONCURRENTLY feedsearch;
