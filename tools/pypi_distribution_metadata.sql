-- Dry-run this projection before any production query. Collapse the source's
-- wheel/sdist rows to one row per project version before transferring data. The
-- downstream importer applies PEP 440 ordering and intersects normalized names
-- with PyPI /simple/.
SELECT
  name,
  version,
  MIN(upload_time) AS upload_time,
  ARRAY_AGG(
    TO_JSON_STRING(requires_dist)
    ORDER BY ARRAY_LENGTH(requires_dist) DESC, upload_time DESC
    LIMIT 1
  )[OFFSET(0)] AS requires_dist
FROM `bigquery-public-data.pypi.distribution_metadata`
WHERE name IS NOT NULL
  AND version IS NOT NULL
GROUP BY name, version
