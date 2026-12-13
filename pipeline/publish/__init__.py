"""Build a static dashboard and its public feeds from the forecast ledger."""

import math
import re
import shutil
from collections import defaultdict
from datetime import date
from hashlib import sha256
from pathlib import Path

from pipeline.common import COLLEGE_BASKETBALL, MATCHUP_TEAM_FIELDS, SPORTS, day, digest, instant, json_bytes, read_json, write_json
from pipeline.ledger.daily_play import daily_play_results
from pipeline.ledger.disagreements import disagreement_entries, disagreement_scorecard
from pipeline.ledger.flow_learning import archived_flow_entry, flow_learning
from pipeline.ledger.independent_trials import independent_trial_scorecard
from pipeline.ledger.journal import FREEZE_LEAD, Journal, game_key, ledger_rows
from pipeline.ledger.large_gaps import large_gap_entries, large_gap_scorecard
from pipeline.ledger.market_signals import market_signal_entries, market_signal_summary
from pipeline.ledger.metrics import GRADE_KEYS, health, model_winner_side, summary
from pipeline.ledger.news_movement import news_movement
from pipeline.ledger.observations import observation_summary
from pipeline.ledger.official_cohort import RESULT_MODEL_VERSIONS, current_official, sides_use_model
from pipeline.ledger.paper import after_cost_details, after_cost_paper_rows, paper_rows, paper_summary
from pipeline.ledger.prop_calibration import PROP_VERSIONS
from pipeline.ledger.propline_evidence import split_insight, with_private_splits
from pipeline.ledger.propline_vault import PropLineVault
from pipeline.ledger.rebuild_inputs import rebuild_input_report
from pipeline.ledger.rebuild_learning import rebuild_learning
from pipeline.ledger.split_learning import split_learning
from pipeline.models.joint_score import OFFICIAL_SCORE_VERSION
from pipeline.models.nba_minutes_shadow import nba_minutes_scorecard
from pipeline.models.nfl_active_shadow import FAMILIES as NFL_ACTIVE_FAMILIES, VERSION as NFL_ACTIVE_SHADOW_VERSION
from pipeline.models.nfl_starter_shadow import VERSION as NFL_STARTER_SHADOW_VERSION
from pipeline.models.postgame_rarity import postgame_rarity
from pipeline.models.prop_shadow import prop_shadow_scorecard
from pipeline.models.shadow import shadow_experiments, shadow_scorecard
from pipeline.nuggets.miner import SlateMiner
from pipeline.nuggets.presentation import load_nuggets, saved_nuggets
from pipeline.publish.prop_records import game_line_and_signal_records, prop_records
from pipeline.publish.splits_endpoint import configure_splits_endpoint
from pipeline.sources.availability import name_key
from pipeline.sources.sportsbook_splits import match_split_markets
from pipeline.stats import stats_path, valid_stats

SOURCE_SITE = Path(__file__).resolve().parents[2] / "site"
SCHEMA = 1
RESULT_ARCHIVE_VERSION = digest(RESULT_MODEL_VERSIONS)[:12]
GAME_FIELDS = (
    "id", "sport", "start", "actual_start", "status", "projection", "visuals", "weather",
    "injuries", "injury_coverage", "captured_at", "observed_at", "freeze", "pregame_inputs",
    "model_version", "model_members", "model_revision",
)
TEAM_FIELDS = ("id", "name", "abbr", "abbreviation", "logo", "logo_url")
MARKET_FIELDS = (
    "id", "slug", "url", "label", "family", "category", "player", "player_name", "main",
    "line", "home_line", "threshold", "rules", "settlement_rules", "description", "prop_status",
    "model_version", "model_members", "model_revision",
)
SIDE_FIELDS = ("id", "key", "label", "team_id", "line", "model", "face", "edge", "tier")
ROW_FIELDS = ("market_id", "market", "family", "category", "contract", "player", "model", "face", "edge", "tier", "actual", "grade",
              "record_kind", "main_line", "line_track", "skip_outcome", "model_version", "model_revision")
FREEZE_FIELDS = ("status", "cutoff", "captured_at")
LINE_FAMILIES = {"moneyline": {"home", "away"}, "spread": {"home", "away"}, "total": {"over", "under"}}
SKIP_OUTCOMES = {"LOSS": "good_skip", "WIN": "would_have_hit"}
RESEARCH_PROP_STATUSES = {"calibration_pending", "large_edge_unverified", "quote_unavailable"}
PUBLIC_PROP_STATUSES = {None, "calibrated", "ensemble"}


def _fields(record, keys):
    return {key: record[key] for key in keys if record.get(key) is not None}


def _team(team):
    return _fields(team, TEAM_FIELDS) if isinstance(team, dict) else team


def _matchup_team(team, scheduled_team=None, *, prefer_schedule=False):
    if not isinstance(team, dict):
        return team
    if isinstance(scheduled_team, dict) and str(team.get("id")) == str(scheduled_team.get("id")):
        if prefer_schedule:
            updated = _fields(scheduled_team, ("record",))
            if "rank" in scheduled_team:
                updated["rank"] = scheduled_team["rank"]
            team = {**team, **updated}
        else:
            team = {**_fields(scheduled_team, MATCHUP_TEAM_FIELDS), **team}
    return _fields(team, (*TEAM_FIELDS, *MATCHUP_TEAM_FIELDS))


def _market(market, captured, cutoff, depth, selections, *, sport, pregame=False):
    sides = []
    market_id = str(market["id"])
    selected = selections.get(market_id, {})
    prop = market.get("category") == "player_props"
    status = market.get("prop_status")
    legacy_prop = prop and pregame and not status
    research_version = PROP_VERSIONS.get(sport) if prop and status in RESEARCH_PROP_STATUSES else None
    for side in market["sides"]:
        published = _fields(side, SIDE_FIELDS)
        if legacy_prop or (prop and status not in PUBLIC_PROP_STATUSES):
            for field in ("model", "edge", "tier"):
                published.pop(field, None)
        elif (captured and status in PUBLIC_PROP_STATUSES
              and (execution := after_cost_details(market, side, captured, cutoff, depth.get(market_id)))):
            execution["paper_selected"] = (selected.get("side") == side["key"]
                                           and execution["status"] != "insufficient")
            published["execution"] = execution
        if research_version is not None:
            forecasts = side.get("forecasts") or {}
            estimate = forecasts.get("prop_estimate")
            if forecasts.get("prop_version") == research_version and type(estimate) in (int, float) and 0 <= estimate <= 1:
                published["research_probability"] = estimate
        sides.append(published)
    published_market = dict(_fields(market, MARKET_FIELDS), sides=sides)
    if market.get("category") == "game_lines" and sides_use_model(market, OFFICIAL_SCORE_VERSION):
        published_market["model_version"] = OFFICIAL_SCORE_VERSION
    if legacy_prop:
        published_market["prop_status"] = "calibration_pending"
    return published_market


def _game(game, frozen, vault=None):
    depth = {}
    captured = game.get("captured_at")
    cutoff = instant(game["start"]) - FREEZE_LEAD
    if frozen and frozen["scheduled_start"] == game["start"]:
        prepared = {**frozen["game"], "status": game["status"], "freeze": _fields(frozen, FREEZE_FIELDS)}
        captured = frozen.get("captured_at")
        cutoff = frozen.get("cutoff", cutoff)
        supplement = frozen.get("paper_depth") or {}
        if supplement.get("captured_at") == captured and supplement.get("scheduled_start") == frozen["scheduled_start"]:
            depth = supplement.get("quotes") or {}
        if game.get("actual_start"):
            prepared["actual_start"] = game["actual_start"]
        if frozen["status"] == "MISSED":
            for key in ("projection", "visuals", "captured_at", "rotation_preview", "model_version", "model_members", "model_revision"):
                prepared.pop(key, None)
    else:
        prepared = game
    markets = [market for market in prepared.get("markets", []) if market.get("main") is not False]
    selections = (prepared.get("after_cost") or {}).get("entries", {})
    pregame = prepared.get("status") == "upcoming"
    if prepared["sport"] in COLLEGE_BASKETBALL:
        schedule = {str(team["id"]): team for team in (game["away"], game["home"]) if isinstance(team, dict)}
        teams = {side: _matchup_team(team, schedule.get(str(team["id"])) if isinstance(team, dict) else None,
                                    prefer_schedule=pregame)
                 for side, team in (("away", prepared["away"]), ("home", prepared["home"]))}
    else:
        teams = {side: _matchup_team(prepared[side], game[side] if pregame else None) for side in ("away", "home")}
    published = dict(_fields(prepared, GAME_FIELDS), **teams,
                     markets=[_market(market, captured, cutoff, depth, selections, sport=prepared["sport"], pregame=pregame)
                              for market in markets])
    if splits := game.get("betting_splits") or prepared.get("betting_splits"):
        published["betting_splits"] = match_split_markets(splits, markets)
    if insight := split_insight(game, prepared if frozen else None, markets, vault):
        published["propline_split_insight"] = insight
    details = {}
    if (visuals := published.get("visuals")) and visuals.get("score_map"):
        details["score_map"] = visuals["score_map"]
        published["visuals"] = {key: value for key, value in visuals.items() if key != "score_map"}
    props = {str(original["id"]): data for original, shown in zip(markets, published["markets"], strict=True)
             if (data := _fields(original.get("prop_projection") or {},
                                 ("expected", "history") if shown.get("prop_status") in PUBLIC_PROP_STATUSES
                                 else ("history",)))}
    if props:
        details["props"] = props
    rotation_preview = prepared.get("rotation_preview")
    if prepared["sport"] == "NBA" and rotation_preview and rotation_preview.get("scenarios"):
        details["rotation_preview"] = rotation_preview
    return published, details


def _key(record):
    return record["sport"], str(record["game_id"])


def _college_availability_updates(game, frozen, observations):
    if game["sport"] not in {"CFB", *COLLEGE_BASKETBALL} or not frozen or frozen["status"] != "FROZEN":
        return []
    captured = instant(frozen["captured_at"])
    kickoff = instant(game["start"])
    if game.get("actual_start"):
        kickoff = min(kickoff, instant(game["actual_start"]))
    teams = {str(game[side]["id"]): game[side]["name"] for side in ("away", "home")}
    original = {(str(row.get("team_id")), name_key(row.get("name"))): row.get("status")
                for row in frozen["game"].get("injuries", ())}
    reports = defaultdict(list)
    for observation in observations:
        availability = observation.get("availability") or {}
        if availability.get("status") not in {"official", "partial"}:
            continue
        for row in availability.get("reports", ()):
            team, player = str(row.get("team_id")), name_key(row.get("player"))
            if team not in teams or not player or not all(row.get(field) for field in ("source", "status", "seen_at", "published_at")):
                continue
            try:
                seen, posted = instant(row["seen_at"]), instant(row["published_at"])
            except (ValueError, OverflowError):
                continue
            if captured < seen < kickoff and posted <= seen:
                reports[team, player].append((posted, row))
    updates = []
    for key, rows in sorted(reports.items()):
        latest = max(posted for posted, _ in rows)
        current = [row for posted, row in rows if posted == latest]
        row = current[0]
        status = row["status"].casefold()
        if any(item["status"].casefold() != status for item in current) or str(original.get(key)).casefold() == status:
            continue
        updates.append({"name": row["player"], "team": teams[key[0]], "status": row["status"],
                        "source": row["source"], "reported_at": row["published_at"]})
    return updates


def _week(value):
    year, week, _ = date.fromisoformat(value).isocalendar()
    return f"{year}-W{week:02}"


def _archive_path(sport, week):
    return f"data/results/{sport.lower()}/{RESULT_ARCHIVE_VERSION}/{week}.json"


def _score_pair(score):
    return isinstance(score, dict) and all(
        isinstance(score.get(side), (float, int)) and math.isfinite(score[side]) for side in ("away", "home")
    )


def _score_projection(projection, actual):
    if not (_score_pair(projection) and _score_pair(actual)):
        return None
    return {"model_margin": projection["home"] - projection["away"],
            "model_total": projection["home"] + projection["away"],
            "actual_margin": actual["home"] - actual["away"], "actual_total": actual["home"] + actual["away"]}


def _winner_record_key(frozen, grades):
    if frozen["status"] != "FROZEN" or grades.get("verified_final") is not True:
        return None
    side = model_winner_side(frozen["game"].get("projection"))
    actual = grades.get("actual")
    if side is None or not _score_pair(actual):
        return None
    opponent = "away" if side == "home" else "home"
    margin = actual[side] - actual[opponent]
    return "wins" if margin > 0 else "losses" if margin < 0 else "pushes"


def _above_half(value):
    return type(value) in (int, float) and .5 < value <= 1


def _mark_skip_outcome(row):
    if (row.get("tier") in {"PASS", "CAUTION"} and _above_half(row.get("model"))
            and (outcome := SKIP_OUTCOMES.get(row["grade"]))):
        row["skip_outcome"] = outcome
        return outcome
    return None


def _track_game_lines(frozen, rows, tracks):
    if frozen["status"] != "FROZEN":
        return
    game = frozen["game"]
    by_family = defaultdict(list)
    main_by_id = {}
    for market in game.get("markets", []):
        if market.get("family") in LINE_FAMILIES:
            main = market.get("main") is not False
            main_by_id[str(market["id"])] = main
            if main:
                by_family[market["family"]].append(market)
    by_id = {}
    for row in rows:
        by_id[row["id"]] = row
        market_id = row.get("market_id")
        if market_id in main_by_id:
            row["main_line"] = main_by_id[market_id]
    for family, markets in by_family.items():
        if len(markets) != 1:
            continue
        market, = markets
        if family == "moneyline":
            pick = model_winner_side(game.get("projection"))
        else:
            leaders = [side["key"] for side in market["sides"] if side.get("key") in LINE_FAMILIES[family]
                       and _above_half(side.get("model"))]
            pick = leaders[0] if len(leaders) == 1 else None
        if pick is None:
            continue
        row = by_id.get(f'{game["id"]}:{market["id"]}:{pick}')
        if row is None:
            continue
        row["line_track"] = True
        record = tracks[family]
        grade = GRADE_KEYS.get(row["grade"], "pending")
        record[grade] += 1
        record["settled"] += grade != "pending"
        record["games"] += 1
        outcome = _mark_skip_outcome(row)
        record["good_skips"] += outcome == "good_skip"
        record["would_have_hit"] += outcome == "would_have_hit"


def _mark_prop_skips(frozen, rows):
    game = frozen["game"]
    if frozen["status"] != "FROZEN" or game["sport"] not in {"NFL", "NBA"}:
        return
    main_props = {str(market["id"]) for market in game["markets"]
                  if market.get("category") == "player_props" and market.get("main") is not False}
    by_market = defaultdict(list)
    for row in rows:
        if row.get("market_id") in main_props and _above_half(row.get("model")):
            by_market[row["market_id"]].append(row)
    for candidates in by_market.values():
        highest = max(row["model"] for row in candidates)
        leaders = [row for row in candidates if row["model"] == highest]
        if len(leaders) == 1:
            _mark_skip_outcome(leaders[0])


def _archive(journal, frozen_records, observations, actual_starts, vault=None):
    rows = []
    frozen_rows = []
    execution_rows = []
    after_cost_rows = []
    disagreement_rows = []
    gap_rows = []
    shadow_entries = []
    prop_trials = []
    minutes_trials = []
    starter_trials = []
    active_trials = []
    independent_trials = []
    rebuild_entries = []
    signal_entries = []
    flow_seeds = []
    forecasts = defaultdict(list)
    independent = defaultdict(list)
    archives = defaultdict(lambda: defaultdict(list))
    winner_records = defaultdict(lambda: {"wins": 0, "losses": 0, "pushes": 0})
    line_tracks = {sport: {family: dict.fromkeys((*GRADE_KEYS.values(), "pending", "settled", "games",
                                                "good_skips", "would_have_hit"), 0)
                           for family in LINE_FAMILIES} for sport in SPORTS}
    closing = {_key(row): row for row in journal.scan("closing")}
    evidence = defaultdict(list)
    for observation in observations:
        if observation.get("kind") in {"event", "book"}:
            evidence[(*_key(observation), observation["scheduled_start"])].append(observation)
    for frozen in sorted(frozen_records, key=lambda row: (row["scheduled_start"], str(row["game_id"])), reverse=True):
        game = frozen["game"]
        sport = game["sport"]
        grades = journal.grades(game) or {}
        final = journal.at("verified_finals", game)
        rebuild_entries.append((frozen, grades, final))
        winner_key = _winner_record_key(frozen, grades)
        if winner_key:
            winner_records[sport][winner_key] += 1
        last_quote = closing.get(_key(frozen))
        game_rows = ledger_rows(frozen, grades, last_quote)
        _track_game_lines(frozen, game_rows, line_tracks[sport])
        _mark_prop_skips(frozen, game_rows)
        rows.extend(game_rows)
        disagreement_rows.extend(disagreement_entries(frozen, grades))
        gap_rows.extend(large_gap_entries(frozen, grades))
        execution_rows.extend(paper_rows(frozen, grades, last_quote))
        game_key_at_start = (*_key(frozen), frozen["scheduled_start"])
        game_evidence = evidence.get(game_key_at_start, ())
        actual_start = actual_starts.get(game_key_at_start)
        if archived := archived_flow_entry(frozen, grades, final, game_evidence):
            flow_seeds.append(archived)
        after_cost_rows.extend(after_cost_paper_rows(frozen, grades, last_quote,
                                                   book_observations=[row for row in game_evidence if row.get("book")],
                                                   actual_start=actual_start))
        signal_entries.extend(market_signal_entries(frozen, grades, game_evidence, closing=last_quote,
                                                   actual_start=actual_start, verified_final=final))
        if game.get("shadow"):
            shadow_entries.append((frozen, game_rows))
        if game.get("prop_shadow"):
            prop_trials.append((frozen, game_rows))
        if game.get("nba_minutes_shadow"):
            minutes_trials.append((frozen, game_rows))
        if game.get("nfl_starter_shadow"):
            starter_trials.append((frozen, game_rows))
        if game.get("nfl_active_shadow"):
            active_trials.append((frozen, game_rows))
        if game.get("independent_trial"):
            independent_trials.append((frozen, grades, final))
        for by_sport, key in ((forecasts, "projection"), (independent, "independent_projection")):
            projection = _score_projection(game.get(key), grades.get("actual"))
            if projection is not None:
                by_sport[sport].append(projection)
        entry = {"id": str(game["id"]), "start": frozen["scheduled_start"], "date": frozen["date"],
                 "away": _team(game["away"]), "home": _team(game["home"]),
                 "rows": [_fields(row, ROW_FIELDS) for row in game_rows]}
        if frozen["status"] == "FROZEN":
            entry.update(_fields(game, ("model_version", "model_members", "model_revision")))
        if rarity := postgame_rarity(frozen, grades):
            entry["postgame_rarity"] = rarity
        week = _week(frozen["date"])
        archives[sport][week].append(entry)
        if frozen["status"] == "FROZEN":
            frozen_rows.append((_archive_path(sport, week), game_rows))

    metrics = health(rows, forecasts)
    for sport, audit in health([], independent).items():
        if sport in metrics:
            metrics[sport]["forecasts"]["independent"].update(
                {field: audit[field] for field in ("margin_mae", "total_mae", "score_sample")})
    prop_tests = prop_shadow_scorecard(prop_trials) + nba_minutes_scorecard(minutes_trials) + prop_shadow_scorecard(
        starter_trials, field="nfl_starter_shadow", version=NFL_STARTER_SHADOW_VERSION, families={"pass_attempts"},
        binary_only=True,
    ) + prop_shadow_scorecard(
        active_trials, field="nfl_active_shadow", version=NFL_ACTIVE_SHADOW_VERSION, families=NFL_ACTIVE_FAMILIES,
        binary_only=True,
    )
    line_records, result_signals = game_line_and_signal_records(frozen_rows, LINE_FAMILIES)
    index = {"schema": SCHEMA, "summary": summary(rows), "winner_records": winner_records, "health": metrics,
                      "prop_records": prop_records(frozen_rows), "line_records": line_records, "result_signals": result_signals,
                      "game_line_tracks": line_tracks, "disagreements": disagreement_scorecard(disagreement_rows),
                      "large_gaps": large_gap_scorecard(gap_rows),
                      "shadow": shadow_scorecard(shadow_entries), "shadow_experiments": shadow_experiments(shadow_entries),
                      "independent_trials": independent_trial_scorecard(independent_trials),
                      "prop_shadow": prop_tests, "paper_execution": paper_summary(execution_rows),
                      "after_cost": paper_summary(after_cost_rows, stress=True)}
    flow = flow_learning(rebuild_entries, training_entries=flow_seeds)
    splits = split_learning(with_private_splits(rebuild_entries, vault))
    return archives, index, rebuild_learning(rebuild_entries), market_signal_summary(signal_entries), flow, splits


def _feed_files(state):
    journal = Journal(state)
    vault = PropLineVault.from_env()
    slate = read_json(state / "working" / "slate.json", {})
    slate_games = slate.get("games", [])
    miner = SlateMiner(state, slate.get("generated_at"), journal.scan("verified_finals") if slate_games else ())
    pregame_nuggets = load_nuggets(state)
    frozen_records = list(journal.scan("frozen"))
    saved = {_key(frozen): frozen for frozen in frozen_records}
    oldest_slate_day = min((day(game["start"]) for game in slate_games), default=slate.get("date"))
    observations = list(journal.scan_observations(news_since=oldest_slate_day))
    observations_by_game = defaultdict(list)
    for observation in observations:
        observations_by_game[(*_key(observation), observation["scheduled_start"])].append(observation)
    games = []
    actual_starts = {}
    nugget_coverage = {sport: {} for sport in SPORTS}
    for game in sorted(slate_games, key=lambda row: (row["start"], row["sport"], str(row["id"]))):
        key = game["sport"], str(game["id"])
        frozen = saved.get(key)
        if frozen and frozen["scheduled_start"] != game["start"]:
            frozen = None
        if game.get("actual_start"):
            actual_starts[(*key, game["start"])] = game["actual_start"]
        published, details = _game(game, frozen, vault)
        cards, scan_status, nugget_as_of = miner.scan(game)
        if scan_status == "not_scanned" and game["status"] in {"live", "final"}:
            if previous := saved_nuggets(game, pregame_nuggets):
                cards, scan_status, nugget_as_of = previous["nuggets"], previous["nugget_status"], previous["nugget_as_of"]
        published.update(nuggets=cards, nugget_status=scan_status)
        if nugget_as_of:
            published["nugget_as_of"] = nugget_as_of
        if game["status"] == "upcoming" and game["sport"] in nugget_coverage:
            coverage = nugget_coverage[game["sport"]]
            coverage[scan_status] = coverage.get(scan_status, 0) + 1
        game_observations = observations_by_game.get((*key, game["start"]), ())
        if availability_updates := _college_availability_updates(game, frozen, game_observations):
            published["injury_updates"] = availability_updates
        if news := news_movement(game, frozen, game_observations):
            details["news_movement"] = news
        if movement := journal.movement(game):
            details["movement"] = movement
        if game["status"] == "final":
            final = journal.at("grades", game) or {}
            if details.get("score_map") and final.get("verified_final") is True and _score_pair(final.get("actual")):
                details["final_score"] = final["actual"]
            if frozen and (rarity := postgame_rarity(frozen, final)):
                details["postgame_rarity"] = rarity
        if details:
            path = f"data/matchups/{game_key(game)}.json"
            bundle = {"schema": SCHEMA, "sport": game["sport"], "id": str(game["id"]), **details}
            version = digest(bundle)
            published["details"] = {"path": path, "version": version,
                                    "visuals": any(details.get(key) for key in ("score_map", "movement", "postgame_rarity")),
                                    **({"rotation": True} if details.get("rotation_preview") else {}),
                                    **({"news": True} if details.get("news_movement") else {})}
            yield path, {**bundle, "version": version}
        games.append(published)
    broad_refresh = read_json(state / "working" / "broad_refresh.json", {})
    yield "data/refresh.json", {"schema": SCHEMA, **_fields(broad_refresh, ("started_at", "checked_at"))}
    results = [current for frozen in frozen_records if (current := current_official(frozen)) is not None]
    result_games = {(*_key(row), row["scheduled_start"]) for row in results}
    result_observations = [row for row in observations if (*_key(row), row["scheduled_start"]) in result_games]
    archives, index, learning, market_signals, flow, splits = _archive(journal, results, result_observations, actual_starts, vault)
    inputs = rebuild_input_report(slate_games, frozen_records, generated_at=slate.get("generated_at"),
                                  checked_at=broad_refresh.get("checked_at"))
    sources = slate.get("sources", {})
    split_capture = {sport: sources[sport]["sportsbook_split_capture"] for sport in SPORTS
                     if sources.get(sport, {}).get("sportsbook_split_capture")}
    rebuild = {"mode": "active", "as_of": inputs["as_of"], "inputs": inputs,
               "learning": learning, "market": market_signals, "market_flow": flow, "sportsbook_splits": splits,
               "split_capture": split_capture}
    rebuild_overview = {"mode": rebuild["mode"], "as_of": rebuild["as_of"],
                        "market_games": market_signals["totals"]["games"],
                        "freeze": inputs["freeze_window"],
                        "sports": {sport: _fields(learning["sports"][sport],
                                                  ("matched_games", "evaluated_games", "candidate_games", "prospective_games"))
                                   for sport in SPORTS}}
    daily = daily_play_results(journal)
    today = slate.get("date")
    yield "data/slate.json", {"schema": SCHEMA, "generated_at": slate.get("generated_at"), "games": games,
                              "checked_at": broad_refresh.get("checked_at"), "rebuild": rebuild_overview,
                              "daily_play": next((row for row in daily["plays"] if row["date"] == today), None),
                              "sources": sources, "nugget_coverage": nugget_coverage}
    index["rebuild"] = {"schema": SCHEMA, **rebuild}
    index["daily_plays"] = daily
    index["model_versions"] = RESULT_MODEL_VERSIONS
    index["observations"] = observation_summary(result_observations, results)
    index["archives"] = {sport: [] for sport in SPORTS}
    for sport in SPORTS:
        for week, archive_games in sorted(archives[sport].items(), reverse=True):
            path = _archive_path(sport, week)
            bundle = {"schema": SCHEMA, "sport": sport, "games": archive_games}
            yield path, bundle
            index["archives"][sport].append({"path": path, "version": digest(bundle),
                                              "entries": sum(len(game["rows"]) for game in archive_games)})
    yield "data/results.json", index
    for sport in SPORTS:
        stats = read_json(stats_path(state, sport))
        if valid_stats(stats, sport):
            yield f"data/stats/{sport.lower()}.json", stats


def _site_files():
    files = {}
    for path in sorted(SOURCE_SITE.rglob("*")):
        relative = path.relative_to(SOURCE_SITE)
        if path.is_symlink() or any(part.startswith(".") for part in relative.parts):
            raise ValueError(f"Unexpected static asset {relative}")
        if path.is_file():
            files[relative] = path.read_bytes()

    modules = {path: content for path, content in files.items() if path.parts[0] == "js"}
    # Relative imports must resolve within the same release even when browsers have older modules cached.
    revision = digest({path.as_posix(): sha256(content).hexdigest() for path, content in modules.items()})[:16]
    bundle = Path("js", f"bundle-{revision}")
    for path, content in modules.items():
        files[bundle / path.relative_to("js")] = content

    index_path = Path("index.html")
    index = configure_splits_endpoint(files.pop(index_path))
    index = index.replace(b'src="./js/app.mjs"', f'src="./{bundle.as_posix()}/app.mjs"'.encode(), 1)
    for path, content in files.items():
        if path.parts[0] == "assets" and path.suffix == ".css":
            href = f"./{path.as_posix()}"
            index = index.replace(f'href="{href}"'.encode(), f'href="{href}?v={sha256(content).hexdigest()[:16]}"'.encode())
    files[index_path] = index
    return files, bundle


def publish(state, site):
    state, site = Path(state).resolve(), Path(site).resolve()
    _check_destination(state, site)
    assets, bundle = _site_files()
    for relative, content in assets.items():
        target = site / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    published_archives = set()
    for relative, data in _feed_files(state):
        target = site / relative
        write_json(target, data)
        if relative.startswith("data/results/"):
            published_archives.add(target)
    for sport in SPORTS:
        archive_dir = site / "data" / "results" / sport.lower()
        for path in archive_dir.rglob("*.json"):
            prefix = path.parent.relative_to(archive_dir).parts
            if (not prefix or len(prefix) == 1 and re.fullmatch(r"[0-9a-f]{12}", prefix[0])) and re.fullmatch(
                    r"\d{4}-W\d{2}\.json", path.name) and path.is_file() and path not in published_archives:
                path.unlink()
    for directory in (site / "js").glob("bundle-*"):
        if directory.name != bundle.name and directory.is_dir() and re.fullmatch(r"bundle-[0-9a-f]{16}", directory.name):
            shutil.rmtree(directory)


def _check_destination(state, site):
    if any(site == root or site in root.parents or root in site.parents for root in (SOURCE_SITE, state)):
        raise ValueError("Publish destination must be separate from the state and static source directories")
    if any(path.is_symlink() for path in site.rglob("*")):
        raise ValueError("Publish destination contains a symbolic link")


def validate(state, site):
    state, site = Path(state).resolve(), Path(site).resolve()
    _check_destination(state, site)
    assets, bundle = _site_files()
    feeds = ((relative, json_bytes(data)) for relative, data in _feed_files(state))
    expected = set()
    for files in (assets.items(), feeds):
        for relative, content in files:
            path = site / relative
            if not path.is_file() or path.read_bytes() != content:
                raise ValueError(f"Missing or invalid published file {relative}")
            expected.add(path)
    actual = {path for path in site.rglob("*") if path.is_file()}
    required = {site / name for name in ("index.html", "assets/site.css", "assets/favicon.svg", "js/app.mjs")}
    required.add(site / bundle / "app.mjs")
    if actual != expected or not required <= actual:
        raise ValueError("Published site has missing or unexpected files")
