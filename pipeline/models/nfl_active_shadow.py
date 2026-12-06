"""Isolate pregame active confirmation from a prop's existing workload forecast."""

from collections import defaultdict
from datetime import timedelta
from math import isclose, isfinite
from urllib.parse import urlsplit

from pipeline.common import stamp
from pipeline.ledger.journal import FREEZE_LEAD, MAX_CANDIDATE_AGE
from pipeline.ledger.observations import pregame_start
from pipeline.sources.nfl_starters import CLUBS

from .nfl_starter_shadow import _market_quote, _probability, _time
from .props import _protected, _settles_fair, identity


VERSION = "nfl-confirmed-active-v1"
FAMILIES = frozenset({
    "pass_attempts", "pass_completions", "passing_yards", "passing_tds", "interceptions_thrown",
    "rushing_attempts", "rushing_yards", "receptions", "receiving_yards", "scrimmage_yards",
    "longest_reception", "touchdowns_scored", "fantasy_ppr",
})
UNCERTAIN = {"questionable", "doubtful", "game time decision"}
INACTIVE = {"inactive", "out", "suspended", "suspension", "injured reserve", "ir"}
WEEKLY_REPORT = "https://www.nfl.com/injuries"
# Existing outputs round playing mass to five digits and conditional chance to six.
MIXTURE_TOLERANCE = 6e-6


def _official_article(source, team):
    try:
        parsed = urlsplit(source)
    except (TypeError, ValueError):
        return False
    club = CLUBS.get(team)
    return bool(club and parsed.scheme == "https" and parsed.netloc == club[0]
                and parsed.path.startswith("/news/"))


def _confirmed_actives(game, conditions, start, captured, teams):
    confirmed = {}
    for report in conditions.get("nfl_actives") or ():
        if not isinstance(report, dict):
            continue
        team = str(report.get("team_id") or "")
        name = identity(report.get("name"))
        published = _time(report.get("published_at"))
        observed = _time(report.get("observed_at"))
        updated = _time(report.get("updated_at", report.get("published_at")))
        source = str(report.get("source") or "")
        if (team not in teams or not name or str(report.get("game_id")) != str(game["id"])
                or _time(report.get("scheduled_start")) != start
                or str(report.get("status", "active")).strip().casefold() != "active"
                or not _official_article(source, team) or not published or not observed or not updated
                or not start - timedelta(days=1) <= published <= updated <= observed <= captured):
            continue
        key = team, name
        if key not in confirmed or updated > confirmed[key][0]:
            confirmed[key] = updated, report
    return confirmed


def _status(report):
    return " ".join(str(report.get("status") or "").casefold().replace("-", " ").split())


def _stale_uncertain(reports, active_at, captured):
    uncertain = False
    for report in reports:
        status = _status(report)
        if status in INACTIVE or report.get("play_probability") == 0:
            return False
        source = report.get("source")
        if not isinstance(source, str) or not source:
            continue
        timestamps = [_time(report[field]) for field in ("reported_at", "published_at", "observed_at")
                      if report.get(field)]
        if not timestamps or any(moment is None or moment > captured for moment in timestamps):
            continue
        if status in {"active", "available"}:
            return False
        if status in UNCERTAIN:
            publication = _time(report.get("published_at") or report.get("reported_at"))
            # The weekly NFL table stamps when it was fetched, even for a days-old designation.
            weekly_table = source.rstrip("/") == WEEKLY_REPORT and not report.get("published_at")
            if publication and publication > active_at and not weekly_table:
                return False
            if weekly_table or publication:
                uncertain = True
    return uncertain


def _contract(market):
    line = market.get("line")
    return (market.get("category") == "player_props" and market.get("family") in FAMILIES
            and market.get("main") is True and market.get("id") and market.get("operator") == "ge"
            and type(line) in (int, float) and isfinite(line) and line > 0 and line % 1 == 0
            and not market.get("regulation_only") and not market.get("split_on_tie")
            and _settles_fair(market) and not _protected(market))


def forecast_nfl_active_shadow(game, conditions, captured, live_markets, prop_values):
    """Remove stale nonparticipation mass for the shadow forecast using the same workload draws."""
    start = _time(game.get("start"))
    captured = _time(captured)
    if (game.get("sport") != "NFL" or not game.get("id") or game.get("status") not in (None, "upcoming")
            or not start or not captured):
        return None
    cutoff = pregame_start(game) - FREEZE_LEAD
    if not cutoff - MAX_CANDIDATE_AGE <= captured <= cutoff:
        return None
    markets = [market for market in live_markets or () if _contract(market)]
    if not markets:
        return None

    teams = {side: str((game.get(side) or {}).get("id") or "") for side in ("home", "away")}
    if not all(teams.values()) or len(set(teams.values())) != 2:
        return None
    conditions = conditions or {}
    result = {"version": VERSION, "captured_at": stamp(captured), "markets_seen": len(markets), "markets": {}}
    actives = _confirmed_actives(game, conditions, start, captured, set(teams.values()))
    if not actives:
        return result

    injuries = defaultdict(list)
    for report in conditions.get("injuries") or ():
        if isinstance(report, dict):
            injuries[str(report.get("team_id") or ""), identity(report.get("name"))].append(report)

    for market in markets:
        key = teams.get(market.get("player_team")), identity(market.get("player_name"))
        if key not in actives:
            continue
        active_at, evidence = actives[key]
        if not _stale_uncertain(injuries[key], active_at, captured):
            continue
        if evidence.get("player_id") and market.get("player_id") and str(evidence["player_id"]) != str(market["player_id"]):
            continue
        quote = _market_quote(market, captured)
        if not quote:
            continue
        side, quoted_at = quote
        market_id = str(market["id"])
        original = (prop_values or {}).get(market_id) or {}
        playing = original.get("play_probability")
        conditional = original.get("yes_probability_given_play")
        uncalibrated = (original.get("sides") or {}).get(side["key"])
        if (not _probability(playing) or not 0 < playing < 1 or not _probability(conditional)
                or not _probability(uncalibrated) or not isclose(side["model"], uncalibrated, rel_tol=0, abs_tol=1e-9)):
            continue
        fair_dnp_mixture = playing * conditional + (1 - playing) * side["face"]
        if not isclose(uncalibrated, fair_dnp_mixture, rel_tol=0, abs_tol=MIXTURE_TOLERANCE):
            continue
        result["markets"][market_id] = {
            "side": side["key"], "family": market["family"], "line": market["line"], "quoted_at": stamp(quoted_at),
            "challenger": conditional, "live": side["model"], "polymarket": side["face"],
            "calibrated_midpoint": (side.get("forecasts") or {}).get("recalibrated"),
            "player_name": evidence["name"], "modeled_play_probability": playing,
            "conditional_on_playing": True, "active_evidence": evidence,
        }
    return result
