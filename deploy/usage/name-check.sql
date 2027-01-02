CREATE TABLE IF NOT EXISTS name_check_daily (
  day TEXT NOT NULL,
  result TEXT NOT NULL CHECK (result IN ('collision', 'clear_in_index', 'unknown', 'error')),
  campaign TEXT NOT NULL CHECK (campaign IN ('launch', 'weekly', 'other', 'untagged')),
  count INTEGER NOT NULL CHECK (count > 0),
  PRIMARY KEY (day, result, campaign)
) WITHOUT ROWID;

CREATE TRIGGER IF NOT EXISTS prune_name_check_daily
AFTER INSERT ON name_check_daily
BEGIN
  DELETE FROM name_check_daily WHERE day < date('now', '-90 days');
END;
