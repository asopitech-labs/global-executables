CREATE TABLE IF NOT EXISTS universe_view_daily (
  day TEXT NOT NULL,
  result TEXT NOT NULL CHECK (result = 'view'),
  count INTEGER NOT NULL CHECK (count > 0),
  PRIMARY KEY (day, result)
) WITHOUT ROWID;

CREATE TRIGGER IF NOT EXISTS prune_universe_view_daily
AFTER INSERT ON universe_view_daily
BEGIN
  DELETE FROM universe_view_daily WHERE day < date('now', '-90 days');
END;
