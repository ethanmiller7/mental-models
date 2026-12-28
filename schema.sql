-- Mental Models V3.2 · Audited Multi-Sport D1 Schema

CREATE TABLE IF NOT EXISTS kv_state (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL,
  updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS matchups (
  game_key TEXT PRIMARY KEY,
  date_iso TEXT NOT NULL,
  sport TEXT NOT NULL,
  espn_id TEXT DEFAULT '',
  start_ms INTEGER NOT NULL DEFAULT 0,
  time_str TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'pre',
  away_team TEXT NOT NULL,
  home_team TEXT NOT NULL,
  away_abbr TEXT DEFAULT '',
  home_abbr TEXT DEFAULT '',
  away_logo TEXT DEFAULT '',
  home_logo TEXT DEFAULT '',
  away_record TEXT DEFAULT '',
  home_record TEXT DEFAULT '',
  away_score INTEGER,
  home_score INTEGER,
  venue TEXT DEFAULT '',
  pm_event_slug TEXT DEFAULT '',
  meta_json TEXT DEFAULT '{}',
  updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_matchups_date ON matchups(date_iso, sport, start_ms);

CREATE TABLE IF NOT EXISTS signals (
  sig_key TEXT PRIMARY KEY,
  game_key TEXT NOT NULL,
  date_iso TEXT NOT NULL,
  sport TEXT NOT NULL,
  market_cat TEXT NOT NULL,
  market_type TEXT NOT NULL,
  matchup TEXT NOT NULL,
  away_team TEXT NOT NULL,
  home_team TEXT NOT NULL,
  away_logo TEXT DEFAULT '',
  home_logo TEXT DEFAULT '',
  pick_label TEXT NOT NULL,
  player_name TEXT DEFAULT '',
  stat_type TEXT DEFAULT '',
  line_val REAL,
  side TEXT DEFAULT '',
  pm_slug TEXT DEFAULT '',
  model_prob REAL NOT NULL,
  pm_ask REAL,
  pm_bid REAL,
  pm_spread REAL,
  base_edge REAL NOT NULL DEFAULT -9,
  tier TEXT NOT NULL DEFAULT 'PASS',
  dist_type TEXT NOT NULL DEFAULT 'normal',
  proj_mu REAL,
  proj_sigma REAL,
  factors_json TEXT DEFAULT '[]',
  whatif_json TEXT DEFAULT 'null',
  shock_tag TEXT DEFAULT '',
  start_ms INTEGER NOT NULL DEFAULT 0,
  time_str TEXT DEFAULT '',
  is_started INTEGER NOT NULL DEFAULT 0,
  updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_signals_date ON signals(date_iso, sport, is_started);
CREATE INDEX IF NOT EXISTS idx_signals_game ON signals(game_key);

CREATE TABLE IF NOT EXISTS shocks (
  shock_key TEXT PRIMARY KEY,
  date_iso TEXT NOT NULL,
  sport TEXT NOT NULL,
  game_key TEXT NOT NULL,
  matchup TEXT NOT NULL,
  team TEXT NOT NULL,
  team_logo TEXT DEFAULT '',
  opp_logo TEXT DEFAULT '',
  player_name TEXT NOT NULL,
  position TEXT DEFAULT '',
  status TEXT NOT NULL,
  severity TEXT NOT NULL DEFAULT 'MEDIUM',
  spread_delta REAL NOT NULL DEFAULT 0,
  ml_delta REAL NOT NULL DEFAULT 0,
  summary TEXT NOT NULL,
  teammates_json TEXT DEFAULT '[]',
  linked_sig_key TEXT DEFAULT '',
  updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_shocks_date ON shocks(date_iso, sport);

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
