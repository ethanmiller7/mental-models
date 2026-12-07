"""Venue, coach, schedule and game-script notes from verified archived games."""

from collections import defaultdict
from datetime import timedelta
from itertools import chain
from math import asin, cos, radians, sin, sqrt
from statistics import mean
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pipeline.common import day, instant
from pipeline.models.ratings import number
from pipeline.sources.historical import NFL_GAMES

FOOTBALL = {"NFL", "CFB"}
SIDES = ("away", "home")
PERIODS = {"NFL": 4, "CFB": 4, "NBA": 4, "CBB": 2, "WCBB": 4}


def _identity(team):
    return str(team.get("id") or "")


def _side(row, who):
    return next((side for side in SIDES if _identity(row.get(side) or {}) == who), None)


def _other(side):
    return "home" if side == "away" else "away"


def _margin(row, side):
    score = row["score"]
    return score[side] - score[_other(side)]


def _context(row, side):
    team = row.get(side) or {}
    contexts = row.get("team_context") or {}
    return {**team, **(contexts.get(_identity(team)) or {}), **(contexts.get(side) or {})}


def _venue_id(row):
    venue = row.get("venue") or {}
    if not isinstance(venue, dict):
        return None
    if venue.get("id"):
        return str(venue["id"])
    if venue.get("name") and venue.get("city"):
        return tuple(str(venue.get(field) or "").casefold().strip() for field in ("name", "city", "state", "country"))
    return None


def _same_venue(first, second):
    first_id = _venue_id(first)
    if first_id is not None and first_id == _venue_id(second):
        return True
    # NFL archive stadium codes and ESPN venue IDs use different namespaces.
    # Require an unchanged explicit stadium name and the same actual home club.
    if first["sport"] != "NFL" or first.get("neutral") is not False or second.get("neutral") is not False:
        return False
    a, b = (row.get("venue") or {} for row in (first, second))
    return bool(isinstance(a, dict) and isinstance(b, dict) and a.get("name") and b.get("name")
                and a["name"].strip().casefold() == b["name"].strip().casefold()
                and _identity(first["home"]) == _identity(second["home"]))


def _signal(category, key, text, rows, successes, baseline=.5, *, source=None, detail=None, live_bonus=None):
    candidate = {"category": category, "key": key, "text": text, "rows": rows, "successes": successes,
                 "baseline": baseline}
    candidate.update({key: value for key, value in {"source": source, "detail": detail,
                                                     "live_bonus": live_bonus}.items() if value is not None})
    return candidate


def _record(category, key, name, context, sample, *, minimum=5, limit=20, source=None, live_bonus=None):
    recent = sample[:limit]
    if len(recent) < minimum:
        return None
    margins = [_margin(row, side) for row, side in recent]
    wins = sum(value > 0 for value in margins)
    losses = sum(value < 0 for value in margins)
    if max(wins, losses) / len(recent) < .75:
        return None
    ties = len(recent) - wins - losses
    tally = f"{wins}–{losses}" + (f"–{ties}" if ties else "")
    return _signal(category, key, f"{name} went {tally} {context} in the recorded games.",
                   [row for row, _ in recent], max(wins, losses), source=source,
                   detail=f"{tally} across {len(recent)} games", live_bonus=live_bonus)


def _run(rows, condition):
    run = []
    for row, side in rows:
        if not condition(_margin(row, side)):
            break
        run.append(row)
    return run


def _spread_cover_run(series_team):
    covered = []
    for row, side in series_team:
        closing = row.get("closing") or {}
        raw = closing.get("home_spread")
        spread = number(raw) if type(raw) in (int, float) and closing.get("source") == NFL_GAMES else None
        # The archive stores the handicap for the home team, so negate it for the away team.
        if spread is None or _margin(row, side) + (spread if side == "home" else -spread) <= 0:
            break
        covered.append(row)
    return covered


def _competitive_college_game(row):
    return (row.get("exhibition") is not True
            and str(row.get("season_type") or "").casefold() not in {"1", "preseason", "exhibition"})


def _recorded_college_final(row, sport, captured):
    if (not captured or row.get("sport") != sport or row.get("status") != "final"
            or row.get("verified_final") is False or not (row.get("source") or row.get("verified_final") is True)
            or not _competitive_college_game(row)):
        return False
    try:
        start = instant(row["start"])
        final = instant(row["final_at"]) if row.get("final_at") else start + timedelta(hours=4)
        observed = instant(row["observed_at"]) if row.get("observed_at") else final
    except (KeyError, TypeError, ValueError, OverflowError):
        return False
    score = row.get("score") or {}
    return (start < final <= captured and start < observed <= captured
            and all(type(score.get(side)) in (int, float) and number(score[side]) is not None and score[side] >= 0
                    for side in SIDES))


def _college_series_scope(game, team_games, conditions, captured):
    if game["sport"] not in {"CBB", "WCBB"} or not _competitive_college_game(game):
        return False, set()
    teams = {_identity(game[side]) for side in SIDES}
    membership = (conditions or {}).get("league_population") or {}
    if (membership.get("complete") is True and membership.get("source")
            and membership.get("sport") == game["sport"]
            and str(membership.get("season")) == str(game.get("season"))):
        try:
            observed = instant(membership["observed_at"])
        except (KeyError, TypeError, ValueError):
            pass
        else:
            verified = {str(identifier) for identifier in membership.get("team_ids", ())}
            if verified and captured and observed <= captured:
                return teams <= verified, verified
    # Archive context can establish that both exact IDs played conference
    # games. The resulting copy makes no division-membership claim.
    return all(any(row.get("conference_game") is True and _recorded_college_final(row, game["sport"], captured)
                   for row, _ in team_games[team]) for team in teams), set()


def _college_series_record(game, series_team, who):
    if len(_run(series_team, lambda margin: margin > 0)) >= 4:
        return None
    for window, minimum in ((10, 8), (7, 6)):
        sample = series_team[:window]
        if len(sample) != window:
            continue
        wins = sum(_margin(row, role) > 0 for row, role in sample)
        if wins >= minimum:
            side = _side(game, who)
            return _signal("venue", f"series-recent:{who}",
                           f"{game[side]['name']} won {wins} of the last {window} recorded meetings "
                           f"with {game[_other(side)]['name']}.",
                           [row for row, _ in sample], wins,
                           source="Archived head-to-head final scores")
    return None


def _college_series_cluster(game, series, history, membership, captured):
    recent = series[:4]
    if len(recent) != 4:
        return None
    margins = [abs(row["score"]["home"] - row["score"]["away"]) for row in recent]
    if margins.count(2) >= 3:
        matches = lambda margin: margin == 2
        label = "finished exactly two points apart"
    elif sum(1 <= margin <= 3 for margin in margins) >= 3:
        matches = lambda margin: 1 <= margin <= 3
        label = "were decided by three points or fewer"
    else:
        return None
    comparison = {
        str(row["id"]): abs(row["score"]["home"] - row["score"]["away"])
        for row in history if str(row.get("season")) == str(game.get("season"))
        and _recorded_college_final(row, game["sport"], captured)
        and (not membership or {_identity(row[side]) for side in SIDES} <= membership)
    }
    for row in series:
        comparison.pop(str(row["id"]), None)
    if len(comparison) < 100:
        return None
    baseline = sum(matches(margin) for margin in comparison.values()) / len(comparison)
    close = sum(matches(margin) for margin in margins)
    chance = 4 * baseline ** 3 * (1 - baseline) + baseline ** 4 if close == 3 else baseline ** 4
    if not 0 < baseline < 1 or chance > .025:
        return None
    latest = " That includes the three most recent meetings." if close == 3 and all(map(matches, margins[:3])) else ""
    count = "Three of the last four" if close == 3 else "All four of the latest"
    return _signal("venue", "series-close", f"{count} recorded meetings between "
                   f"{game['away']['name']} and {game['home']['name']} {label}.{latest}", recent, close,
                   baseline=baseline, source="Archived head-to-head and same-season final scores",
                   detail=f"The same margin pattern occurred in {baseline:.1%} of {len(comparison):,} other "
                          "recorded games from this sport and season.")


def _venue_notes(game, team_games, series, *, history=(), conditions=None, captured=None):
    sport = game["sport"]
    away, home = (_identity(game[side]) for side in SIDES)
    college_scope, membership = _college_series_scope(game, team_games, conditions, captured)
    competitive = (list({str(row["id"]): row for row in series
                         if _recorded_college_final(row, sport, captured)}.values())
                   if college_scope else [])
    cluster = _college_series_cluster(game, competitive, history, membership, captured) if college_scope else None
    if cluster:
        yield cluster
    for side, who in zip(SIDES, (away, home), strict=True):
        name = game[side]["name"]
        series_team = [(row, _side(row, who)) for row in series]
        won = _run(series_team, lambda margin: margin > 0)
        if len(won) >= 4:
            yield _signal("venue", f"series-run:{who}", f"{name} won {len(won)} straight recorded meetings.",
                          won, len(won))
        elif college_scope:
            eligible = [(row, _side(row, who)) for row in competitive]
            if note := _college_series_record(game, eligible, who):
                yield note
        if sport == "NFL" and len(series_team) >= 5 and len(covered := _spread_cover_run(series_team)) >= 5:
            margins = [_margin(row, _side(row, who)) for row in covered]
            wins, losses = sum(margin > 0 for margin in margins), sum(margin < 0 for margin in margins)
            ties = len(covered) - wins - losses
            straight_up = f"{wins}–{losses}" + (f"–{ties}" if ties else "")
            yield _signal("venue", f"series-ats:{who}", f"{name} covered the archived closing spread in "
                          f"{len(covered)} straight recorded meetings with {game[_other(side)]['name']}.",
                          covered, len(covered), source="nflverse archived closing spreads and final scores",
                          detail=f"{straight_up} straight up in those meetings")
        series_venue = [(row, row_side) for row, row_side in series_team if _same_venue(game, row)]
        drought = _run(series_venue, lambda margin: margin <= 0)
        if len(drought) >= 5:
            prev_win = series_venue[len(drought)][0] if len(series_venue) > len(drought) else None
            detail = f"Last recorded win here on {day(prev_win['start']).isoformat()}" if prev_win else None
            yield _signal("venue", f"series-venue:{who}",
                          f"{name} went winless in its last {len(drought)} recorded meetings here.",
                          drought, len(drought), detail=detail, live_bonus=1.)
        elif note := _record("venue", f"series-venue:{who}", name, "against this opponent at this venue",
                            series_venue, live_bonus=1.):
            yield note
        if side != "home" or game.get("neutral") is not False:
            continue
        here = [(row, row_side) for row, row_side in team_games[who] if row_side == "home"
                and row.get("neutral") is False and _same_venue(game, row)]
        splits = [("home", "home games at this venue", here)]
        if game.get("conference_game") is True:
            splits.append(("conference-home", "conference home games at this venue",
                           [(row, row_side) for row, row_side in here if row.get("conference_game") is True]))
        if game.get("rivalry") is True or game.get("rivalry_game") is True:
            splits.append(("rivalry-home", "rivalry home games at this venue",
                           [(row, row_side) for row, row_side in here
                            if row.get("rivalry") is True or row.get("rivalry_game") is True]))
        if game.get("division_game") is True:
            splits.append(("division-home", "division home games at this venue",
                           [(row, row_side) for row, row_side in here if row.get("division_game") is True]))
        for split, text, rows in splits:
            run = _run(rows, lambda margin: margin > 0)
            if len(run) >= 5:
                yield _signal("venue", f"fortress:{who}:{split}",
                              f"{name} won {len(run)} straight recorded {text}.", run, len(run), live_bonus=1.)

    matchup = series[:12]
    if len(matchup) >= 5:
        limit = 3 if sport in FOOTBALL else 5
        margins = [_margin(row, _side(row, home)) for row in matchup]
        close = sum(abs(margin) <= limit for margin in margins)
        if not cluster and close / len(matchup) >= .75:
            yield _signal("venue", "series-close", f"{close} of the last {len(matchup)} recorded meetings "
                          f"finished within {limit} points.", matchup, close)
        for side, signed in (("home", margins), ("away", [-margin for margin in margins])):
            decisive = sum(margin > limit for margin in signed)
            if decisive / len(matchup) >= .75:
                yield _signal("venue", f"series-margin:{side}", f"{game[side]['name']} won {decisive} of the last "
                              f"{len(matchup)} recorded meetings by more than {limit} points.", matchup, decisive,
                              detail=f"Average margin {mean(signed):+.1f} points")

    scoped = [row for row in series if _same_venue(game, row)]
    for label, rows in (("series-totals", series), ("series-venue-totals", scoped)):
        totals = []
        for row in rows:
            closing = row.get("closing") or {}
            total = number(closing.get("total")) if closing.get("source") else None
            if total is not None and total > 0:
                totals.append((row, sum(row["score"][side] for side in SIDES) - total))
            if len(totals) == 12:
                break
        for direction, matched in (("over", sum(diff > 0 for _, diff in totals)),
                                   ("under", sum(diff < 0 for _, diff in totals))):
            if len(totals) >= 5 and matched / len(totals) >= .8:
                scope = " at this venue" if label == "series-venue-totals" else ""
                yield _signal("venue", label, f"{matched} of {len(totals)} recorded meetings{scope} went "
                              f"{direction} their archived closing totals.", [row for row, _ in totals], matched,
                              source="Archived closing game totals")


def _coach(row, side):
    context = _context(row, side)
    raw = context.get("coach")
    identifier = context.get("coach_id")
    name = context.get("coach_name")
    if isinstance(raw, dict):
        identifier = identifier or raw.get("id")
        name = name or raw.get("name")
    elif isinstance(raw, str):
        name = name or raw
    if not isinstance(name, str) or len(name.split()) < 2:
        return None
    return str(identifier) if identifier else None, " ".join(name.split())


def _same_coach(first, second):
    return first and second and (first[0] == second[0] if first[0] and second[0]
                                 else first[1].casefold() == second[1].casefold())


def _rest(row, side):
    rest = number(_context(row, side).get("rest_days"))
    return rest if rest is not None and 0 <= rest <= 21 else None


def _coach_flags(row, side, *, captured=None, previous=None):
    context = _context(row, side)
    flags = set()
    rest = _rest(row, side)
    football = row["sport"] in FOOTBALL
    if rest is not None:
        if rest <= (4 if football else 1):
            flags.add("short rest")
        if football and rest >= 12:
            flags.add("after a long break")
    if context.get("off_bye") is True:
        flags.add("coming off a bye")
    if context.get("conference_opener") is True:
        flags.add("in conference openers")
    if row.get("prime_time") is True:
        flags.add("in prime-time games")
    if _ap_rank(row, _other(side), captured) is not None:
        flags.add("against AP-ranked opponents")
    prior_margin = number(context.get("prior_margin"))
    if prior_margin is None and previous and rest is not None:
        before, role = previous
        if before.get("season") == row.get("season") and (day(row["start"]) - day(before["start"])).days == rest:
            prior_margin = _margin(before, role)
    if prior_margin is not None and prior_margin < 0:
        flags.add("after a loss")
        if prior_margin <= -20:
            flags.add("after a loss by 20 or more points")
    lines = _pregame_lines(row, captured) if captured is not None else row.get("closing") or {}
    home_spread = number(lines.get("home_spread")) if lines.get("source") else None
    if home_spread is not None and home_spread > 0 and row.get("neutral") is False:
        flags.add("as a home underdog" if side == "home" else "as a road favorite")
    return flags


def _coach_notes(game, rows, captured):
    coaches = {side: _coach(game, side) for side in SIDES}
    if not any(coaches.values()):
        return
    previous, recent = {}, {}
    for row in chain(reversed(rows), (game,)):
        for role in SIDES:
            team = _identity(row[role])
            previous[str(row["id"]), role] = recent.get(team)
            recent[team] = row, role
    for side, coach in coaches.items():
        if not coach:
            continue
        who = coach[0] or coach[1].casefold()
        other = _other(side)
        opponent = _identity(game[other])
        career = []
        for row in rows:
            row_side = next((past for past in SIDES if _same_coach(coach, _coach(row, past))), None)
            if row_side:
                career.append((row, row_side))
        scopes = [
            ("career", "as head coach", career, 12),
            ("opponent", f"against {game[other]['name']}",
             [(row, role) for row, role in career if _identity(row[_other(role)]) == opponent], 5),
            ("venue", "at this venue", [(row, role) for row, role in career if _same_venue(game, row)], 6),
        ]
        if coaches[other]:
            scopes.append(("coach-matchup", f"against teams coached by {coaches[other][1]}",
                           [(row, role) for row, role in career if _same_coach(coaches[other], _coach(row, _other(role)))], 5))
        for flag in sorted(_coach_flags(game, side, captured=captured, previous=previous[str(game["id"]), side])):
            scopes.append((flag, "on short rest" if flag == "short rest" else flag,
                           [(row, role) for row, role in career
                            if flag in _coach_flags(row, role, previous=previous[str(row["id"]), role])], 5))
        for key, context, sample, minimum in scopes:
            if note := _record("coach", f"coach:{who}:{key}", coach[1], context, sample,
                               minimum=minimum, limit=None, source="Archived head-coach assignments and final scores"):
                yield note


def _coordinate_pair(row):
    venue = row.get("venue") or {}
    if not isinstance(venue, dict):
        return None
    location = venue.get("coordinates") or venue
    lat = number(location.get("latitude", location.get("lat")))
    lon = number(location.get("longitude", location.get("lon")))
    return (lat, lon) if lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180 else None


def _miles(first, second):
    a, b = _coordinate_pair(first), _coordinate_pair(second)
    if a is None or b is None:
        return None
    lat, lon = map(radians, a)
    other_lat, other_lon = map(radians, b)
    arc = sin((lat - other_lat) / 2) ** 2 + cos(lat) * cos(other_lat) * sin((lon - other_lon) / 2) ** 2
    return 2 * 3959 * asin(sqrt(min(1, arc)))


def _zone(row):
    venue = row.get("venue") or {}
    label = (venue.get("timezone") or venue.get("time_zone")) if isinstance(venue, dict) else None
    try:
        return ZoneInfo(label) if label else None
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        return None


def _period_series(row):
    points = row.get("period_scores") or {}
    regulation = row.get("regulation_periods", PERIODS.get(row["sport"]))
    if type(regulation) is not int or regulation != PERIODS.get(row["sport"]):
        return None
    result = tuple(points.get(side) for side in SIDES)
    if any(not isinstance(values, (list, tuple)) or len(values) < regulation or
           any(type(value) is not int or value < 0 for value in values) or sum(values) != row["score"][side]
           for side, values in zip(SIDES, result, strict=True)) or len(result[0]) != len(result[1]):
        return None
    if len(result[0]) > regulation and sum(result[0][:regulation]) != sum(result[1][:regulation]):
        return None
    return {"away": result[0], "home": result[1]}, regulation


def _in_overtime(row):
    if type(row.get("overtime")) is bool and row.get("source"):
        return row["overtime"]
    result = _period_series(row)
    return bool(result and len(result[0]["home"]) > result[1])


def _ap_rank(row, side, cutoff=None):
    team = _context(row, side)
    value = team.get("ap_rank")
    if isinstance(value, dict):
        source, published = value.get("source"), value.get("observed_at") or value.get("published_at")
        value = value.get("rank")
    else:
        source, published = team.get("ap_rank_source"), team.get("ap_rank_observed_at")
    if not source or not published or type(value) is not int or not 1 <= value <= 25:
        return None
    try:
        time_limit = instant(row["start"])
        if cutoff is not None:
            time_limit = min(time_limit, instant(cutoff))
        return value if instant(published) <= time_limit else None
    except (TypeError, ValueError):
        return None


def _pregame_lines(row, captured):
    if (known := row.get("pregame_lines")) and known.get("source") and known.get("quoted_at"):
        if instant(known["quoted_at"]) <= captured:
            return known
    spreads = []
    for market in row.get("markets") or ():
        if (market.get("family") != "spread" or market.get("main") is False or market.get("regulation_only")
                or market.get("quote_source") not in {"event_best_bid_offer", "market_best_bid_offer"}
                or not market.get("quoted_at") or instant(market["quoted_at"]) > captured):
            continue
        line = number(market.get("line"))
        sides = {side["key"] for side in market.get("sides", ()) if number(side.get("face")) is not None}
        if line is not None and sides == set(SIDES):
            spreads.append(line)
    if len(spreads) == 1:
        return {"home_spread": spreads[0], "source": "Polymarket pregame main spread"}
    return {}


SCHEDULE_CONTEXT = {
    "3-in-4": "when playing at least three games in four calendar days",
    "4-in-6": "when playing at least four games in six calendar days",
    "back-to-back": "when playing on consecutive calendar days",
    "eastward-clock": "when starting before noon on their previous venue's clock after moving east at least two hours",
    "long-travel": "after a quick turnaround between venues at least 1,500 miles apart",
    "off-bye": "coming off a recorded bye",
    "off-long-rest": "after at least 12 rest days",
    "off-overtime": "after a close overtime game",
    "off-rivalry": "after a recorded rivalry game",
    "off-ranked-upset": "after beating an AP top-five opponent as a closing underdog",
    "road-trip": "in a fifth straight recorded road game",
    "rest-edge": "when they had at least two more rest days than their opponent",
    "short-week": "on a short week of four rest days or fewer",
    "thursday": "in Thursday games",
    "westward-clock": "when starting at or after 9 p.m. on their previous venue's clock after moving west at least two hours",
}


def _schedule_flags(row, side, past):
    football = row["sport"] in FOOTBALL
    game_day = day(row["start"])
    flags = set()
    rest = _rest(row, side)
    other_rest = _rest(row, _other(side))
    if football and game_day.weekday() == 3:
        flags.add("thursday")
    if rest is not None and other_rest is not None and rest - other_rest >= 2:
        flags.add("rest-edge")
    if football and _context(row, side).get("off_bye") is True:
        flags.add("off-bye")
    elif football and rest is not None and rest >= 12:
        flags.add("off-long-rest")
    if football and rest is not None and rest <= 4:
        flags.add("short-week")
    if not past:
        return flags

    previous, previous_side = past[0]
    gap = (game_day - day(previous["start"])).days
    if not football:
        if gap == 1:
            flags.add("back-to-back")
        if len(past) >= 2 and (game_day - day(past[1][0]["start"])).days <= 3:
            flags.add("3-in-4")
        if len(past) >= 3 and (game_day - day(past[2][0]["start"])).days <= 5:
            flags.add("4-in-6")
    if side == "away" and row.get("neutral") is False and len(past) >= 5:
        latest = [earlier_side == "away" and earlier.get("neutral") is False for earlier, earlier_side in past[:5]]
        if all(latest[:4]) and not latest[4] and (game_day - day(past[3][0]["start"])).days <= (42 if football else 20):
            flags.add("road-trip")

    if 0 <= gap <= (7 if football else 3) and not _same_venue(row, previous):
        distance = _miles(previous, row)
        if distance is not None and distance >= 1500:
            flags.add("long-travel")
        current_zone, previous_zone = _zone(row), _zone(previous)
        if current_zone is not None and previous_zone is not None:
            start = instant(row["start"])
            before, now = start.astimezone(previous_zone), start.astimezone(current_zone)
            shift = (now.utcoffset() - before.utcoffset()).total_seconds() / 3600
            if shift >= 2 and before.hour < 12:
                flags.add("eastward-clock")
            if shift <= -2 and before.hour >= 21:
                flags.add("westward-clock")

    if 0 <= gap <= (10 if football else 5):
        if _in_overtime(previous) and abs(_margin(previous, previous_side)) <= (8 if football else 5):
            flags.add("off-overtime")
        if previous.get("rivalry") is True or previous.get("rivalry_game") is True:
            flags.add("off-rivalry")
        if _margin(previous, previous_side) > 0:
            rank = _ap_rank(previous, _other(previous_side))
            closing = previous.get("closing") or {}
            home_spread = number(closing.get("home_spread")) if closing.get("source") else None
            if rank and rank <= 5 and home_spread is not None and home_spread * (1 if previous_side == "home" else -1) > 0:
                flags.add("off-ranked-upset")
    return flags


def _regular_monday_night(row):
    if row["sport"] != "NFL" or row.get("neutral") is not False:
        return False
    season_type = str(row.get("game_type") or row.get("season_type") or "").upper()
    if season_type not in {"REG", "2"}:
        return False
    kickoff = instant(row["start"]).astimezone(ZoneInfo("America/New_York"))
    return kickoff.weekday() == 0 and kickoff.hour >= 19


def _monday_night_notes(game, team_games):
    if not _regular_monday_night(game):
        return
    for side, setting in (("away", "road"), ("home", "home")):
        team = game[side]
        who = _identity(team)
        sample = [(row, role) for row, role in team_games[who] if role == side and _regular_monday_night(row)]
        for outcome, sign in (("won", 1), ("lost", -1)):
            run = _run(sample, lambda margin: margin * sign > 0)
            if len(run) >= 5:
                yield _signal("schedule", f"schedule:{who}:monday-night:{side}",
                              f"{team['name']} have {outcome} {len(run)} straight recorded Monday night {setting} games.",
                              run, len(run), detail="NFL regular season", live_bonus=1.)


def _schedule_notes(game, team_games):
    yield from _monday_night_notes(game, team_games)
    for side in SIDES:
        team = game[side]
        who = _identity(team)
        past = team_games[who][:80]
        flags = _schedule_flags(game, side, past[:5])
        if not flags:
            continue
        matches = defaultdict(list)
        for i, (row, row_side) in enumerate(past):
            for flag in flags.intersection(_schedule_flags(row, row_side, past[i + 1:i + 6])):
                matches[flag].append((row, row_side))
        for flag, sample in sorted(matches.items()):
            if note := _record("schedule", f"schedule:{who}:{flag}", team["name"], SCHEDULE_CONTEXT[flag], sample,
                               source="Archived schedules, venues and final scores", live_bonus=1.):
                yield note


def _script_notes(game, team_games):
    sport = game["sport"]
    score_limit = 8 if sport in FOOTBALL else 3
    for side in SIDES:
        team = game[side]
        who = _identity(team)
        name = team["name"]
        games = team_games[who][:40]
        one_score = [(row, role) for row, role in games if abs(_margin(row, role)) <= score_limit]
        if note := _record("script", f"script:{who}:close", name, f"in games decided by {score_limit} points or fewer",
                           one_score, source="Archived final scores"):
            yield note

        sampled = []
        for row, role in games:
            series = _period_series(row)
            if series:
                periods, regulation = series
                margins = [a - b for a, b in zip(periods[role], periods[_other(role)], strict=True)]
                sampled.append((row, role, margins, regulation))
        overtime = [(row, role) for row, role in games if _in_overtime(row)]
        if note := _record("script", f"script:{who}:overtime", name, "in overtime games", overtime,
                           source="Verified overtime records and final scores"):
            yield note

        recent = sampled[:16]
        first = "first half" if sport == "CBB" else "first quarter"
        led = sum(margins[0] > 0 for _, _, margins, _ in recent)
        trailed = sum(margins[0] < 0 for _, _, margins, _ in recent)
        strongest = max(led, trailed)
        if len(recent) >= 6 and strongest / len(recent) >= .8:
            word = "led" if led > trailed else "trailed"
            yield _signal("script", f"script:{who}:start", f"{name} {word} after the {first} in "
                          f"{strongest} of {len(recent)} games with recorded period scores.",
                          [row for row, *_ in recent], strongest, source="Archived period scores")

        stages = [("halftime", PERIODS[sport] // 2)]
        if sport != "CBB":
            stages.append(("the end of the third quarter", 3))
        for label, period in stages:
            outcomes = [(row, _margin(row, role), sum(margins[:period])) for row, role, margins, _ in sampled]
            for scenario, sign in (("comeback", 1), ("collapse", -1)):
                attempts = [(row, final * sign) for row, final, entering in outcomes if entering * sign < 0][:16]
                reversals = sum(final > 0 for _, final in attempts)
                if len(attempts) >= 5 and reversals / len(attempts) >= .75:
                    direction = "won after trailing" if sign > 0 else "lost after leading"
                    yield _signal("script", f"script:{who}:{scenario}:{period}",
                                  f"{name} {direction} at {label} in {reversals} of {len(attempts)} recorded games "
                                  "in that situation.", [row for row, _ in attempts], reversals,
                                  source="Archived period scores and final scores")


def detect(game, history, conditions, captured):
    """Yield notes only from comparable records and verifiable pregame contexts."""
    captured = instant(captured)
    if game.get("status") != "upcoming" or game["sport"] not in PERIODS or captured >= instant(game["start"]):
        return
    today = {_identity(game[side]) for side in SIDES}
    if len(today) != 2 or "" in today:
        return
    team_games = defaultdict(list)
    series = []
    for row in history:
        participants = {_identity(row[side]) for side in SIDES}
        if participants == today:
            series.append(row)
        for who in participants.intersection(today):
            team_games[who].append((row, _side(row, who)))

    def newest(row):
        return instant(row["start"]), str(row["id"])

    series.sort(key=newest, reverse=True)
    for rows in team_games.values():
        rows.sort(key=lambda sample: newest(sample[0]), reverse=True)
    yield from _venue_notes(game, team_games, series, history=history, conditions=conditions, captured=captured)
    if any(_coach(game, side) for side in SIDES):
        yield from _coach_notes(game, sorted(history, key=newest, reverse=True), captured)
    yield from _schedule_notes(game, team_games)
    yield from _script_notes(game, team_games)
