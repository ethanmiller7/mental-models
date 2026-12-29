-- Mental Models V3.3 · $0-Hardened Multi-Sport D1 Schema

CREATE TABLE IF NOT EXISTS kv_state (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL,
  updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS public_record (
  rec_key TEXT PRIMARY KEY,
  date_iso TEXT NOT NULL,
  sport TEXT NOT NULL,
  market_cat TEXT NOT NULL,
  market_type TEXT NOT NULL,
  espn_id TEXT DEFAULT '',
  pm_slug TEXT DEFAULT '',
  matchup TEXT NOT NULL,
  pick_label TEXT NOT NULL,
  player_name TEXT DEFAULT '',
  stat_type TEXT DEFAULT '',
  side TEXT DEFAULT '',
  line_val REAL,
  tier_at_lock TEXT NOT NULL,
  signal_category TEXT DEFAULT 'FAVORITE_EDGE',
  model_prob REAL NOT NULL,
  entry_ask REAL NOT NULL,
  close_ask REAL,
  net_edge_at_lock REAL NOT NULL,
  features_json TEXT DEFAULT '{}',
  generation_num INTEGER NOT NULL DEFAULT 1,
  result TEXT NOT NULL DEFAULT 'Pending',
  final_score TEXT DEFAULT '',
  start_ms INTEGER NOT NULL DEFAULT 0,
  locked_at INTEGER NOT NULL,
  graded_at INTEGER,
  lock_reason TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_record_status ON public_record(result, date_iso);
CREATE INDEX IF NOT EXISTS idx_record_sport ON public_record(sport, result);

-- Unbiased Full-Slate Training Ledger: logs EVERY scheduled game (including PASS games)
-- so self-learning trains on 100% of completed games instead of selection-biased picks only.
CREATE TABLE IF NOT EXISTS training_games (
  train_key TEXT PRIMARY KEY,
  date_iso TEXT NOT NULL,
  sport TEXT NOT NULL,
  espn_id TEXT DEFAULT '',
  matchup TEXT NOT NULL,
  home_team TEXT NOT NULL,
  away_team TEXT NOT NULL,
  raw_home_prob REAL NOT NULL,
  cal_home_prob REAL NOT NULL,
  proj_home_margin REAL NOT NULL,
  pm_home_close REAL,
  features_json TEXT NOT NULL DEFAULT '{}',
  home_won INTEGER,
  actual_home_margin INTEGER,
  start_ms INTEGER NOT NULL DEFAULT 0,
  updated_at INTEGER NOT NULL,
  graded_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_train_sport_graded ON training_games(sport, graded_at);

CREATE TABLE IF NOT EXISTS model_generations (
  sport TEXT NOT NULL DEFAULT 'NBA',
  gen_num INTEGER NOT NULL,
  created_at INTEGER NOT NULL,
  settled_n INTEGER NOT NULL DEFAULT 0,
  model_brier REAL,
  poly_brier REAL,
  avg_clv REAL,
  weights_json TEXT NOT NULL,
  deltas_json TEXT NOT NULL DEFAULT '[]',
  summary TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (sport, gen_num)
);

CREATE TABLE IF NOT EXISTS category_calibration (
  cal_key TEXT PRIMARY KEY,
  sport TEXT NOT NULL,
  market_cat TEXT NOT NULL,
  sub_type TEXT NOT NULL,
  settled_n INTEGER NOT NULL DEFAULT 0,
  wins INTEGER NOT NULL DEFAULT 0,
  losses INTEGER NOT NULL DEFAULT 0,
  model_brier REAL,
  poly_brier REAL,
  avg_clv REAL,
  mkt_anchor_delta REAL NOT NULL DEFAULT 0,
  prob_bias REAL NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'LEARNING',
  updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cat_cal_sport ON category_calibration(sport, market_cat);
