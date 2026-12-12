-- Dry-run this projection before any production query. The downstream importer
-- applies PEP 440 ordering and intersects normalized names with PyPI /simple/.
SELECT
  name,
  version,
  upload_time,
  requires_dist
FROM `bigquery-public-data.pypi.distribution_metadata`
WHERE name IS NOT NULL
  AND version IS NOT NULL
