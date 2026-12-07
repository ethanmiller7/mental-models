# Broadcast Anomaly Miner

The miner runs in Python on GitHub Actions. It publishes evidence-backed cards into the existing `nuggets` field. Forecast generation and immutable receipts run independently of the warehouse, pregame enrichment, and card ranking. The miner reads sports data and exact current Polymarket quotes when a rule needs the current favorite. It never changes forecast outputs or consumes model probabilities. Historical closing lines from the archive are used only for historical context and are labeled with their source.

## Stage A · Historical warehouse

`Mental Models Nugget Warehouse` runs weekly, when warehouse code lands on the default branch, and on demand. The default is 10 seasons per sport, with manual selections through 25. It restores the last verified database and refreshes the current partition, recently completed partitions when due, and missing or failed partitions. A failed download or schema check preserves the previously loaded partition. Integrity and nonempty final-game checks run before the database enters the default repository Actions cache. Standard public runners and the default evictable cache avoid a separate persistent-artifact quota.

| Table | Key | Stored evidence |
|---|---|---|
| `games` | Sport, season, game ID | Provider game ID, Central date, UTC start, status, two team IDs, scores, venue, and game context where supplied. Final and explicitly observed pregame fixture rows have separate statuses. |
| `team_boxes` | Sport, season, game ID, team ID | Original provider source and normalized volume, scoring, efficiency, and style fields. |
| `players` | Sport, season, game ID, team ID, player ID | Box scores, named identity, participation or starting status when explicit, and source. |
| `game_features` | Sport, season, game ID, dataset | Supplementary period scores, officials, and drive records, with independent provenance. |
| `venue_geography` | Venue ID, normalized venue name | Optional sourced CFBD coordinates, time zone, and supported surface data for an exact venue match. |
| `source_status` | Sport, season, dataset | Archive URL, last check, last successful load, accepted row count, and failure details. |

Game indexes support sport/date, event ID, and home or away team lookups. Team, player, and feature joins use game IDs. Full play-by-play files are unnecessary for the weekly refresh. Source adapters use nflverse and SportsDataverse archives for the supported football and basketball feeds. With a configured `CFBD_API_KEY`, venue enrichment makes at most one request per 30 days. Missing archived claims are never filled by analogy to a neighboring season or player.

## Stage B · Pregame scanner

Autopilot restores the warehouse after it persists forecasts and grading. The isolated fixture collector records explicitly pregame facts from exact ESPN events and the NBA official crew assignments. It requires matching event, teams, date, and pregame status. College style comparisons use the provider’s exact league-group membership only when the entire group is returned and the metric covers that population. The existing official availability reports, confirmed NFL starters, and kickoff-hour NWS data supply live evidence. A verified archived final can supplement the warehouse between weekly refreshes. The collector uses a bounded parallel batch and the miner shares history reads across the slate.

| Category | Historical evidence and present-day gate |
|---|---|
| Venue and series | Today’s opponent, exact building, or home conference role. Scores, margins, and documented historical lines determine qualifying streaks and totals. |
| Coaching | Exact pregame coach and opponent or venue. Situational splits use the applicable rest, previous outcome, role, time slot, or dated rank. |
| Weather and environment | Verified roof and kickoff-hour NWS forecast. Historical observations, player or coach identities, surface, and measured venue facts must match the specific condition. |
| Compound | Two or three known conditions for today and every historical game in the split. Each sample has at least five games. |
| Players and quarterbacks | Confirmed starters and explicit player/team IDs. Former-team notes use dated participation and prior results. |
| Injury ripple | Verified Out or Doubtful status today, a documented starter role, and explicit historical absence records. Basketball also requires substantial minutes and opportunity. Teammate increases use the same games and measured stat, with at most two teammates per absence. |
| Schedule | Actual dates, rest, and venue sequence. Geography, time zones, rivalries, rankings, and postseason context require evidence. |
| Game script | Exact scores, period totals that reconcile to the final, and verified overtime when the specific stat needs them. |
| Officials | Named pregame crew or lead referee with verified historical assignments. Totals splits require recorded historical totals. |
| Style | Exact complementary top and bottom ranks on measured metrics. College rankings require a verified current population and sufficient coverage for the metric. |

The ranker uses the one-sided binomial tail for binary splits and standardized differences for continuous splits, with bounded boosts for longer history and live relevance. These are editorial rankings. It rejects unknown or duplicated samples, filters generic recaps, deduplicates similar evidence, limits each category to two cards, and stops at six. Each card identifies the sample size, season range, and source. A matchup can show zero cards.

The free sources differ substantially by sport and season. Historical injury participation, college and NBA coach assignments, venue geography and altitude, historic precipitation, and historical closing lines outside the NFL can be sparse or unavailable. These detectors stay quiet when a required join is missing. A broad detector catalog increases what the engine can check; it does not certify that a particular source records every required input.

## Local verification

```sh
python -m pipeline.nuggets.warehouse --output state/cache/nuggets.sqlite --as-of 2026-12-07 --seasons 10
python -m pipeline.nuggets.fixtures --state state
python -m pipeline.run publish --state state --site dist
python -m pipeline.run validate --state state --site dist
python -m unittest discover -s tests -p 'test_anomaly*.py' -v
```

## Source references

- [nflverse game and stats data](https://github.com/nflverse/nflverse-data)
- [SportsDataverse release status](https://www.sportsdataverse.org/status)
- [NBA official referee assignments](https://official.nba.com/referee-assignments/)
- [National Weather Service API](https://www.weather.gov/documentation/services-web-api)
