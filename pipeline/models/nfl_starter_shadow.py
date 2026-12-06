"""Paper-only NFL pass-attempt forecasts conditional on an announced starter."""

from collections import defaultdict
from datetime import datetime, timedelta
from math import isclose, isfinite
from statistics import fmean
from urllib.parse import urlsplit

from pipeline.common import stamp
from pipeline.ledger.journal import FREEZE_LEAD, MAX_CANDIDATE_AGE

from .props import _protected, box_value, identity


VERSION = "nfl-starter-attempts-v1"
FAMILY = "pass_attempts"


def _time(value):
    try:
        at = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return at if at.tzinfo is not None else None


def _known_before(record, field, captured):
    seen = record.get(field)
    at = _time(seen)
    return seen is None or (at is not None and at <= captured)


def _season(at):
    return at.year - int(at.month < 4)


def _workloads(game, history, captured):
    eligible = defaultdict(list)
    oldest_season = _season(_time(game["start"])) - 1
    for prior in history or ():
        key = str(prior.get("id") or "")
        start = _time(prior.get("start"))
        week = prior.get("week")
        if (prior.get("sport") != "NFL" or not key or key == str(game["id"]) or not start
                or _season(start) < oldest_season
                or str(prior.get("status")).lower() not in {"final", "completed", "status_final", "status_final_overtime"}
                or prior.get("season_type") not in (None, 2, "2", "REG")
                or (week is not None and (type(week) not in (int, float) or not 1 <= week <= 18))
                or not _known_before(prior, "observed_at", captured)):
            continue
        final = _time(prior.get("final_at")) if prior.get("final_at") is not None else start + timedelta(hours=8)
        if final and start < final <= captured:
            eligible[key].append((start, prior))

    rows = []
    for key, fixtures in eligible.items():
        if len(fixtures) != 1:
            continue
        start, prior = fixtures[0]
        teams = {str((prior.get(side) or {}).get("id") or "") for side in ("away", "home")} - {""}
        for player in prior.get("players") or ():
            team = str(player.get("team_id") or "")
            player_id = str(player.get("id") or "")
            if (team not in teams or not player_id or player.get("position") != "QB"
                    or player.get("participated") is not True or not _known_before(player, "observed_at", captured)):
                continue
            attempts = box_value(player.get("stats") or {}, FAMILY)
            if attempts is not None and (not 0 <= attempts <= 100 or attempts % 1 != 0):
                continue
            rows.append({"game_id": key, "start": start, "team_id": team, "player_id": player_id,
                         "name": identity(player.get("name")), "attempts": attempts,
                         "starter": player.get("starter")})
    return sorted(rows, key=lambda row: (row["start"], row["game_id"]), reverse=True)


def _confirmations(game, conditions, start, captured, teams):
    by_team = defaultdict(dict)
    for evidence in conditions.get("nfl_starters") or ():
        team = str(evidence.get("team_id") or "")
        name = identity(evidence.get("name"))
        try:
            source = urlsplit(str(evidence.get("source") or ""))
        except ValueError:
            continue
        published = _time(evidence.get("published_at"))
        observed = _time(evidence.get("observed_at"))
        revised = evidence.get("updated_at", evidence.get("modified_at"))
        updated = _time(revised) if revised is not None else published
        if (team not in teams or not name or str(evidence.get("game_id")) != str(game["id"])
                or _time(evidence.get("scheduled_start")) != start or source.scheme != "https" or not source.hostname
                or not published or not observed or not updated or not published <= updated <= observed <= captured):
            continue
        last = by_team[team].get(name)
        if last is None or observed > _time(last["observed_at"]):
            by_team[team][name] = evidence
    return {team: next(iter(matches.values())) for team, matches in by_team.items() if len(matches) == 1}


def _inactive(evidence, conditions, captured):
    for report in conditions.get("injuries") or ():
        if (str(report.get("team_id")) != str(evidence["team_id"])
                or identity(report.get("name")) != identity(evidence["name"])
                or not report.get("source")):
            continue
        times = [_time(report[field]) for field in ("reported_at", "published_at", "observed_at") if report.get(field)]
        if times and all(at is not None and at <= captured for at in times):
            if str(report.get("status", "")).lower() in {"inactive", "out", "suspended", "injured reserve"}:
                return True
            if report.get("play_probability") == 0:
                return True
    return False


def _market_quote(market, captured):
    at = _time(market.get("quoted_at"))
    quote = market.get("quote") or {}
    sides = market.get("sides") or ()
    if (not at or not at <= captured <= at + timedelta(minutes=10)
            or market.get("quote_source") not in {"event_best_bid_offer", "market_best_bid_offer"}
            or quote.get("status") != "two_sided" or len(sides) != 2):
        return None
    indexed = {side.get("key"): side for side in sides}
    if set(indexed) != {"yes", "no"} or indexed["yes"].get("long") is not True or indexed["no"].get("long") is not False:
        return None
    yes = indexed["yes"]
    if (not _probability(yes.get("model")) or not _probability(yes.get("face"))
            or not 0 < yes["face"] < 1 or not _probability(indexed["no"].get("face"))
            or not isclose(yes["face"] + indexed["no"]["face"], 1, abs_tol=1e-9)
            or not _probability(quote.get("midpoint"))
            or not isclose(quote["midpoint"], yes["face"], abs_tol=1e-9)):
        return None
    return yes, at


def _probability(value):
    return type(value) in (int, float) and isfinite(value) and 0 <= value <= 1


def _target_markets(markets):
    for market in markets:
        line = market.get("line")
        if (market.get("category") == "player_props" and market.get("family") == FAMILY and market.get("main") is True
                and market.get("id") and market.get("operator") == "ge" and type(line) in (int, float)
                and isfinite(line) and 0 < line <= 100 and line % 1 == 0
                and not market.get("regulation_only") and not market.get("split_on_tie") and not _protected(market)):
            yield market


def _personal_workload(history, evidence, market, captured):
    name = identity(evidence["name"])
    team = str(evidence["team_id"])
    ids = {row["player_id"] for row in history if row["name"] == name}
    if market.get("player_id"):
        ids &= {str(market["player_id"])}
    current_ids = {row["player_id"] for row in history if row["name"] == name and row["team_id"] == team}
    if len(ids) > 1:
        ids &= current_ids
    if len(ids) != 1:
        return None
    player_id, = ids
    personal = [row for row in history if row["player_id"] == player_id]
    if len({row["game_id"] for row in personal}) != len(personal):
        return None
    if any(not isinstance(row["starter"], bool) for row in personal):
        return None
    starts = [row for row in personal if row["starter"]]
    samples = [row for row in personal if row["attempts"] is not None][:50]
    same_team = [row for row in samples if row["team_id"] == team]
    if len(same_team) >= 4:
        samples = same_team
    if len(samples) < 2 or len(starts) > 3 or any(row["attempts"] is None for row in starts):
        return None
    weights = [_personal_weight(row, captured) for row in samples]
    if fmean((row["attempts"] for row in samples), weights=weights) > 18:
        return None
    return samples, starts


def _personal_weight(row, captured):
    return 0.5 ** ((captured - row["start"]).total_seconds() / (150 * 86_400))


def _team_workload(history, team):
    starts = defaultdict(list)
    for row in history:
        if row["team_id"] == team and row["starter"] is True:
            starts[row["game_id"]].append(row)
    team_sample = [rows[0] for rows in starts.values() if len(rows) == 1 and rows[0]["attempts"] is not None][:8]
    return team_sample if len(team_sample) >= 4 else []


def forecast_nfl_starter_shadow(game, conditions, history, captured, live_markets):
    """Use verified starter workloads alongside the unchanged live prop forecast."""
    start = _time(game.get("start"))
    captured = _time(captured)
    if (game.get("sport") != "NFL" or not game.get("id") or game.get("status") not in (None, "upcoming")
            or not start or not captured or not start - FREEZE_LEAD - MAX_CANDIDATE_AGE <= captured <= start - FREEZE_LEAD):
        return None
    markets = list(_target_markets(live_markets or ()))
    if not markets:
        return None
    teams = {side: str((game.get(side) or {}).get("id") or "") for side in ("away", "home")}
    if not all(teams.values()) or len(set(teams.values())) != 2:
        return None
    conditions = conditions or {}
    verified = _confirmations(game, conditions, start, captured, set(teams.values()))
    result = {"version": VERSION, "captured_at": stamp(captured), "markets_seen": len(markets), "markets": {}}
    if not verified:
        return result
    historical_rows = _workloads(game, history, captured)
    for market in markets:
        team = teams.get(market.get("player_team"))
        evidence = verified.get(team)
        quote = _market_quote(market, captured)
        if (not evidence or not quote or identity(market.get("player_name")) != identity(evidence["name"])
                or _inactive(evidence, conditions, captured)):
            continue
        personal = _personal_workload(historical_rows, evidence, market, captured)
        team_sample = _team_workload(historical_rows, team)
        if not personal or not team_sample:
            continue
        samples, starts = personal
        weights = [0.5 ** (index / 4) for index in range(len(team_sample))]
        line = market["line"]
        team_expected = fmean((row["attempts"] for row in team_sample), weights=weights)
        team_probability = fmean((row["attempts"] >= line for row in team_sample), weights=weights)
        expected, probability = team_expected, team_probability
        if starts:
            personal_weights = [_personal_weight(row, captured) for row in starts]
            fraction = len(starts) / (len(starts) + 4)
            expected = (1 - fraction) * team_expected + fraction * fmean((row["attempts"] for row in starts), weights=personal_weights)
            probability = (1 - fraction) * team_probability + fraction * fmean((row["attempts"] >= line for row in starts), weights=personal_weights)
        side, quoted_at = quote
        market_id = str(market["id"])
        result["markets"][market_id] = {
            "side": side["key"], "family": FAMILY, "line": line, "quoted_at": stamp(quoted_at),
            "challenger": probability, "live": side["model"], "polymarket": side["face"],
            "calibrated_midpoint": (side.get("forecasts") or {}).get("recalibrated"),
            "conditional_on_starting": True, "expected_attempts": expected, "player_name": evidence["name"],
            "sample_games": len(samples), "prior_starts": len(starts), "team_volume_games": len(team_sample),
            "starter_evidence": evidence,
        }
    return result
