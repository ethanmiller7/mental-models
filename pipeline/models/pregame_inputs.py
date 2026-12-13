"""Observed pregame input coverage, independent of forecast and grading decisions."""

from collections import Counter
from datetime import timedelta

from pipeline.common import stamp

from .ratings import _location, _team_pace, identity, number, score_pair, sport_name, stat_value, team_stats, timestamp
from .rebuild_context import _nba_roles
from .settings import SPORTS

SIDES = ("away", "home")
LINE_FAMILIES = {"moneyline": {"home", "away"}, "spread": {"home", "away"}, "total": {"over", "under"}}
FINAL_STATUSES = {"final", "completed", "status_final", "status_final_overtime"}
OFFICIALLY_IN = {"active", "available"}
OFFICIALLY_OUT = {"out", "inactive"}


def _time(value):
    try:
        return timestamp(value)
    except (ValueError, TypeError, OSError, OverflowError):
        return None


def _check(status, detail, *, sources=(), observed=None, **evidence):
    row = {"status": status, "detail": detail, **evidence}
    references = sorted({source for source in sources if isinstance(source, str) and source})
    if references:
        row["sources"] = references[:3]
    if observed is not None:
        row["observed_at"] = stamp(observed)
    return row


def _counts_status(counts):
    present = sum(bool(count) for count in counts)
    return "verified" if present == len(counts) else "partial" if present else "missing"


def _fixture_checks(game, start, captured):
    source = game.get("source")
    seen = _time(game.get("schedule_observed_at"))
    team_ids = [(game.get(side) or {}).get("id") for side in SIDES]
    has_fixture = bool(start and game.get("id") and all(team_ids) and str(team_ids[0]) != str(team_ids[1]))
    if seen is not None and seen > captured:
        status, detail = "conflicting", "The schedule was recorded after the forecast capture."
    elif source and seen is not None:
        status, detail = "verified", "Scheduled opponents and start were checked against the scoreboard."
    else:
        status, detail = "partial", "Scheduled opponents and start were recorded with incomplete source timing."
    schedule = (_check(status, detail, sources=(source,), observed=seen, scheduled_start=stamp(start))
                if has_fixture else _check("missing", "Scheduled opponents or start could not be verified."))
    venue = game.get("venue") or {}
    if has_fixture and (venue.get("name") or venue.get("id")):
        venue_detail = "Scheduled venue was checked against the scoreboard." if status == "verified" else detail
        venue_check = _check(status, venue_detail, sources=(source,), observed=seen, venue=venue.get("name"))
    else:
        venue_check = _check("missing", "No venue was recorded for the identified fixture.")
    return schedule, venue_check


def _match_histories(game, history, rules, cutoff):
    team_map = {identity(game.get(side)): side for side in SIDES if identity(game.get(side))}
    by_side = {side: {} for side in SIDES}
    for row in history or ():
        if (sport_name(row.get("sport", game["sport"])) != sport_name(game["sport"])
                or str(row.get("status", "")).lower() not in FINAL_STATUSES
                or not row.get("id") or str(row["id"]) == str(game.get("id"))):
            continue
        participants = [(team_map[team], side) for side in SIDES if (team := identity(row.get(side))) in team_map]
        if not participants:
            continue
        start = _time(row.get("start"))
        if start is None or start >= cutoff:
            continue
        final = _time(row["final_at"]) if row.get("final_at") else start + timedelta(hours=rules.final_buffer_hours)
        observed = _time(row["observed_at"]) if row.get("observed_at") else None
        if (final is None or not start <= final <= cutoff
                or (row.get("observed_at") and (observed is None or observed < start or observed > cutoff))
                or any(score is None or score < 0 for score in score_pair(row))):
            continue
        ready = max(final, observed or final)
        for current, historical in participants:
            previous = by_side[current].get(str(row["id"]))
            if previous is None or ready > previous[0]:
                by_side[current][str(row["id"])] = (ready, start, row, historical, observed)
    return {side: sorted(rows.values(), key=lambda record: record[1], reverse=True) for side, rows in by_side.items()}


def _history_evidence(records):
    rows = [record for side in SIDES for record in records[side]]
    observed = max((row[4] for row in rows if row[4]), default=None)
    sources = [row[2].get("source") or row[2].get("details_source") for row in rows]
    return sources, observed


def _history_check(records, training):
    counts = {side: len(records[side]) for side in SIDES}
    fit_counts = {side: (training.get("teams") or {}).get(side) for side in SIDES}
    evidence = {"archived_games": counts}
    if all(type(value) is int and value >= 0 for value in fit_counts.values()):
        evidence["fit_team_games"] = fit_counts
    if type(training.get("games")) is int:
        evidence["fit_league_games"] = training["games"]
    if fit_at := _time(training.get("fit_as_of")):
        evidence["fit_as_of"] = stamp(fit_at)
    sources, observed = _history_evidence(records)
    status = _counts_status(tuple(fit_counts[side] or counts[side] for side in SIDES))
    detail = "Pregame final scores or recorded rating samples are available for both teams."
    if status == "partial":
        detail = "Pregame final scores or recorded rating samples are available for one team."
    if status == "missing":
        detail = "The available archive and rating metadata contain no eligible team sample."
    return _check(status, detail, sources=sources, observed=observed, **evidence)


def _eligible_pace(row, side, rules):
    stats = team_stats(row, side)
    if rules.football:
        pace = stat_value(stats, "drives", "offensivedrives")
        return pace is not None and 4 <= pace <= 25
    pace = _team_pace(stats, rules)
    if pace is not None and not 38 <= pace <= 140:
        # Some basketball archives label a partial possession count as pace.
        # Check the full box-score components, as the pace shadow does.
        pace = _team_pace({key: value for key, value in stats.items() if key not in {"possessions", "poss", "pace"}}, rules)
    return pace is not None and 38 <= pace <= 140


def _pace_and_efficiency(game, records, rules, conditions, captured, training):
    pace_rows = {side: [] for side in SIDES}
    efficiency_rows = {side: [] for side in SIDES}
    stat_sources = {"pace": [], "efficiency": []}
    for side in SIDES:
        for row in records[side]:
            _, _, final, historical, _ = row
            own = final.get(historical) or {}
            source = own.get("advanced_stats_source") or final.get("source") or final.get("details_source")
            pace_known = _eligible_pace(final, historical, rules)
            if pace_known:
                pace_rows[side].append(row)
                stat_sources["pace"].append(source)
            other = "away" if historical == "home" else "home"
            stats = team_stats(final, historical)
            efficiency_known = (
                stat_value(stats, "passingepa", "rushingepa", "passingppa", "rushingppa",
                           "passingsuccessrate", "rushingsuccessrate", "successrate") is not None
                if rules.football
                else pace_known and _eligible_pace(final, other, rules)
            )
            if efficiency_known:
                efficiency_rows[side].append(row)
                stat_sources["efficiency"].append(source)

    pace_counts = {side: len(pace_rows[side]) for side in SIDES}
    pace_evidence = {"archived_games": pace_counts}
    if type(training.get("pace_games")) is int:
        pace_evidence["fit_league_games"] = training["pace_games"]
    pace_status = _counts_status(tuple(pace_counts.values()))
    _, pace_observed = _history_evidence(pace_rows)
    pace_label = "Drive counts" if rules.football else "Possession or box-score pace inputs"
    pace_detail = {
        "verified": f"{pace_label} recorded for both teams in the available archive.",
        "partial": f"{pace_label} recorded for one team in the available archive.",
        "missing": f"{pace_label} unavailable for these teams in the available archive.",
    }[pace_status]
    pace = _check(pace_status, pace_detail, sources=stat_sources["pace"], observed=pace_observed, **pace_evidence)

    counts = {side: len(efficiency_rows[side]) for side in SIDES}
    _, efficiency_observed = _history_evidence(efficiency_rows)
    status = _counts_status(tuple(counts.values()))
    detail = {
        "verified": "Historical efficiency inputs are available for both teams.",
        "partial": "Historical efficiency inputs are available for one team.",
        "missing": "No eligible efficiency inputs for these teams were found in the available archive.",
    }[status]
    snapshot = conditions.get("ratings") or {}
    if game["sport"] in {"CBB", "WCBB"} and snapshot.get("source"):
        observed = _time(snapshot.get("observed_at"))
        values = [(number((snapshot.get(side) or {}).get(key)), low, high)
                  for side in SIDES for key, low, high in (("offense", 50, 170), ("defense", 50, 170), ("tempo", 45, 100))]
        snapshot_check = ("conflicting" if observed and observed > captured else
                          "stale" if observed and (captured - observed).days > 21 else
                          "verified" if observed and all(value is not None and low <= value <= high
                                                          for value, low, high in values) else "partial")
        if snapshot_check == "verified":
            return pace, _check("verified", "Dated offense, defense and tempo ratings are available for both teams.",
                                sources=(snapshot["source"],), observed=observed, archived_games=counts)
        if status == "missing":
            return pace, _check(snapshot_check, "The efficiency snapshot is outside its usable time window or incomplete.",
                                sources=(snapshot["source"],), observed=observed, archived_games=counts)
        return pace, _check(status, detail, sources=stat_sources["efficiency"], observed=efficiency_observed,
                            archived_games=counts, snapshot_status=snapshot_check)
    return pace, _check(status, detail, sources=stat_sources["efficiency"], observed=efficiency_observed,
                        archived_games=counts)


def _travel_venue(game, captured):
    venue = game.get("venue") or {}
    if not isinstance(venue, dict):
        return None
    source = venue.get("source") or game.get("details_source") or game.get("source")
    if not isinstance(source, str) or not source.strip():
        return None
    reported = venue.get("observed_at") or game.get("schedule_observed_at") or game.get("observed_at")
    observed = _time(reported) if reported else None
    if reported and (observed is None or observed > captured):
        return None
    location = {key: venue[key] for key in ("id", "name", "city", "state", "country") if venue.get(key)}
    if not (location.get("id") or location.get("name")):
        return None
    if (point := _location(game)) is not None and -90 <= point[0] <= 90 and -180 <= point[1] <= 180:
        location["coordinates"] = list(point)
    if "coordinates" not in location and not (location.get("city") and location.get("state")):
        return None
    if observed is not None:
        location["observed_at"] = stamp(observed)
    return {**location, "source": source}


def _rest_and_travel(game, start, records, captured):
    season = number(game.get("season"))
    season_records = {
        side: [record for record in records[side] if season is None or number(record[2].get("season")) == season]
        for side in SIDES
    }
    recent = {side: rows[0] if rows else None for side, rows in season_records.items()}
    known = {side: number((game.get(side) or {}).get("rest_days")) for side in SIDES}
    rest = {}
    for side in SIDES:
        if known[side] is not None and known[side] >= 0:
            rest[side] = known[side]
        elif start and recent[side]:
            rest[side] = round((start - recent[side][1]).total_seconds() / 86400, 2)
    previous = {side: [record] if record else [] for side, record in recent.items()}
    sources, observed = _history_evidence(previous)
    sources.append(game.get("source"))
    venue = _travel_venue(game, captured)
    locations = {}
    if venue:
        for side in SIDES:
            rows = season_records[side]
            if not rows or (len(rows) > 1 and rows[1][1] == rows[0][1]):
                continue
            prior = recent[side][2]
            if prior_venue := _travel_venue(prior, captured):
                locations[side] = {"previous_game_id": str(prior["id"]), "previous_start": stamp(rows[0][1]),
                                   "previous": prior_venue, "current": venue}
    travel_status = _counts_status(tuple(side in locations for side in SIDES))
    travel_detail = {
        "verified": "Prior and current game venue locations are recorded for both teams this season.",
        "partial": "Prior and current game venue locations are recorded for one team this season.",
        "missing": "No team has a sourced location for both its prior and current game venue this season.",
    }[travel_status]
    travel_venues = [pair[end] for pair in locations.values() for end in ("previous", "current")]
    travel_sources = [venue["source"] for venue in travel_venues]
    travel_observed = max((_time(venue["observed_at"]) for venue in travel_venues if "observed_at" in venue),
                          default=None)
    return (
        _check(_counts_status(tuple(side in rest for side in SIDES)),
               "Rest inputs use eligible records from the current season." if rest else
               "Rest intervals could not be established from this season's archive.",
               sources=sources, observed=observed, rest_days=rest),
        _check(travel_status, travel_detail, sources=travel_sources, observed=travel_observed,
               teams=list(locations), venues=locations),
    )


def _availability(game, conditions, captured):
    coverage = conditions.get("injury_coverage") or {}
    source = coverage.get("source")
    teams = {identity((game.get(side) or {}).get("id")) for side in SIDES} - {""}
    covered = {identity(team) for team in (coverage.get("covered_team_ids") or ())} & teams
    official_time = _time(coverage.get("observed_at") or coverage.get("reported_at"))
    reports = [report for report in conditions.get("injuries") or () if report.get("source")
               and identity(report.get("team_id")) in teams and (report.get("id") or report.get("name"))]
    verified = {}
    untimed = later = 0
    for report in reports:
        observed = _time(report.get("observed_at") or report.get("published_at") or report.get("reported_at"))
        if observed is None:
            untimed += 1
            continue
        if observed > captured:
            later += 1
            continue
        key = identity(report.get("team_id")), identity(report.get("name") or report.get("id"))
        previous = verified.get(key)
        state = str(report.get("status", "")).strip().lower()
        if previous is None or observed > previous[0]:
            verified[key] = observed, {state}
        elif observed == previous[0]:
            previous[1].add(state)
    sources = [source, *(report.get("source") for report in reports)]
    observed = max((record[0] for record in verified.values()), default=None)
    if official_time is not None and official_time <= captured:
        observed = max(observed or official_time, official_time)
    conflict = any(states & OFFICIALLY_IN and states & OFFICIALLY_OUT for _, states in verified.values())
    if conflict or (official_time is not None and official_time > captured) or (later and not verified and not untimed):
        status, detail = "conflicting", "Availability records disagree or were first seen after capture."
    elif (coverage.get("state") == "official" and source and official_time is not None
          and len(teams) == 2 and covered == teams and not later):
        status, detail = "verified", "A timely official report covers both teams. Unlisted players remain unconfirmed."
    elif verified or untimed or covered or coverage.get("state") in {"partial", "official"}:
        status, detail = "partial", "The available evidence does not establish timely official coverage for both teams."
    else:
        status, detail = "missing", coverage.get("message") or "No verified availability report was recorded."
        detail += " Player status remains unknown."
    return _check(status, detail, sources=sources, observed=observed, dated_reports=len(verified),
                  covered_teams=len(covered), untimed_reports=untimed, post_capture_reports=later)


def _weather_and_roof(game, start, conditions, captured):
    if game["sport"] not in {"CFB", "NFL"}:
        return {key: _check("not_applicable", "Football-only input.") for key in ("roof", "weather")}
    weather = conditions.get("weather") or {}
    seen = _time(weather.get("observed_at"))
    issued = _time(weather.get("forecast_at"))
    target = _time(weather.get("forecast_for"))
    roof_state = str(weather.get("roof") or "").lower()
    venue_state = str((game.get("venue") or {}).get("roof") or "").lower()
    roof_source = weather.get("roof_source") or game.get("source") or weather.get("source")
    conflicting = bool(seen and seen > captured)
    outdoor_states = {"open", "outdoor", "outdoors"}
    if ((venue_state == "closed" and roof_state in outdoor_states)
            or (roof_state == "closed" and venue_state in outdoor_states)):
        conflicting = True
    if conflicting:
        roof = _check("conflicting", "Roof sources disagree or the report was first seen after capture.", sources=(roof_source,))
    elif roof_state in {"closed", *outdoor_states}:
        roof_verified = roof_source and seen is not None
        roof = _check("verified" if roof_verified else "partial", f"Roof status recorded as {roof_state}.",
                      sources=(roof_source,), observed=seen)
    else:
        roof = _check("missing", "No open, outdoor or closed roof state was verified.", sources=(roof_source,))
    source = weather.get("source")
    weather_times = {}
    if issued:
        weather_times["forecast_at"] = stamp(issued)
    if target:
        weather_times["forecast_for"] = stamp(target)
    if conflicting or (issued and issued > (seen or captured)):
        status, detail = "conflicting", "Weather or roof information conflicts with the pregame capture."
    elif roof_state == "closed" and roof["status"] == "verified":
        status, detail = "not_applicable", "The venue was reported closed to outdoor conditions."
    elif target and start and not target <= start < target + timedelta(hours=1):
        status, detail = "stale", "The recorded hourly forecast does not cover kickoff."
    else:
        wind, rain, gust, temperature = [number(weather.get(key)) for key in
                                        ("wind_mph", "precip_probability", "gust_mph", "temperature_f")]
        if (source and start and target and seen and issued and wind is not None
                and wind >= 0 and rain is not None and 0 <= rain <= 1):
            status, detail = "verified", "Kickoff-hour wind and precipitation forecasts were recorded."
        elif any(value is not None for value in (wind, rain, gust, temperature)):
            status, detail = "partial", "Only some verifiable kickoff weather details were recorded."
        else:
            status, detail = "missing", "No kickoff weather forecast values were recorded."
    return {"roof": roof, "weather": _check(status, detail, sources=(source,), observed=seen, **weather_times)}


def _market_evidence(markets, captured):
    offers = [market for market in markets or () if market.get("id") and market.get("main") is not False]
    lines = {}
    prop_quotes = {}
    for market in offers:
        family = market.get("family")
        category = market.get("category")
        if category not in {"game_lines", "player_props"}:
            continue
        quoted = _time(market.get("quoted_at"))
        sides = market.get("sides") or []
        prices = [number(side.get("face")) for side in sides]
        keys = {side.get("key") for side in sides}
        line = number(market.get("line"))
        exact_terms = (category != "game_lines" or (keys == LINE_FAMILIES.get(family) and
                       (family == "moneyline" or line is not None)))
        complete = len(sides) == 2 and len(keys - {None, ""}) == 2 and exact_terms and all(
            price is not None and 0 <= price <= 1 for price in prices)
        quote_status = (market.get("quote") or {}).get("status")
        status = ("conflicting" if quote_status == "crossed" or (quoted and quoted > captured) else
                  "stale" if quoted and captured - quoted > timedelta(minutes=10) else
                  "verified" if complete and quoted and quote_status == "two_sided" else
                  "partial" if sides or quote_status == "one_sided" else "missing")
        entry = {"market_id": str(market["id"]), "status": status}
        if quote_status:
            entry["provider_status"] = quote_status
        if quoted is not None:
            entry["quoted_at"] = stamp(quoted)
        if line is not None:
            entry["line"] = line
        if category == "game_lines" and family in LINE_FAMILIES:
            previous = lines.get(family)
            if previous is None:
                lines[family] = entry
            elif previous != entry:
                ids = previous.get("market_ids") or [previous["market_id"]]
                lines[family] = {"status": "conflicting", "market_ids": sorted(set(ids + [entry["market_id"]]))}
        elif category == "player_props":
            prop_quotes[entry["market_id"]] = status
    states = {entry["status"] for entry in lines.values()}
    if "conflicting" in states:
        status, detail = "conflicting", "A game line had inconsistent terms, crossed prices, or a time after capture."
    elif states == {"stale"}:
        status, detail = "stale", "The matched game-line quotes were more than 10 minutes old."
    elif len(lines) == len(LINE_FAMILIES) and states == {"verified"}:
        status, detail = "verified", "Exact moneyline, spread and total midpoint quotes were recorded."
    elif lines:
        status, detail = "partial", "Some exact game lines are missing, stale, or missing a quote timestamp."
    else:
        status, detail = "missing", "The quote feed did not return data." if markets is None else "No matched main game lines were returned."
    lines = {family: lines.get(family, {"status": "missing"}) for family in LINE_FAMILIES}
    return _check(status, detail, sources=("Polymarket US",), markets=lines), prop_quotes


def _player_roles(game, props, prop_quotes, nfl_roles, captured, conditions):
    if game["sport"] not in {"NBA", "NFL"}:
        return _check("not_applicable", "This sport does not publish player props.")
    entries = {key: (props or {}).get(key) or {} for key in prop_quotes}
    supported = sum(bool(value.get("sides")) and (number(value.get("training_games")) or 0) > 0
                    for value in entries.values())
    priced = sum(value == "verified" for value in prop_quotes.values())
    status = "verified" if supported and supported == priced == len(entries) else "partial" if supported else "missing"
    detail = (f"{supported} of {len(entries)} offered props have projection history. "
              f"{priced} have verified quotes." if entries else "No exact prop markets were returned.")
    evidence = {"offered_markets": len(entries), "priced_markets": priced,
                "markets_with_projection_history": supported}
    missing = Counter(value["reason"] for value in entries.values() if value.get("reason"))
    if missing:
        evidence["projection_reasons"] = dict(missing.most_common(5))
    if game["sport"] == "NBA":
        matched = _nba_roles(conditions.get("nba_roles") or {}, {identity(game.get(side)) for side in SIDES},
                             str(game.get("id")), _time(game.get("start")), captured)
        if not matched:
            return _check(status, detail, **evidence)
        teams = len(matched["starters"])
        detail += f" Confirmed NBA starting lineups cover {teams} of 2 teams."
        return _check(status if status != "missing" else "partial", detail, sources=(matched["source"],),
                      observed=_time(matched["observed_at"]), confirmed_lineup_teams=teams, **evidence)
    roles = nfl_roles or {}
    role_counts, role_teams = {}, {}
    role_sources = []
    role_times = []
    team_ids = {identity(game.get(side)) for side in SIDES}
    for label in ("starters", "actives"):
        qualified = set()
        raw = roles.get(f"nfl_{label}") or roles.get(label)
        if label == "starters":
            raw = raw or roles.get("reports")
        else:
            raw = raw or roles.get("active_reports")
        for report in raw or ():
            observed = _time(report.get("observed_at"))
            team = identity(report.get("team_id"))
            if (not report.get("source") or not observed or observed > captured or team not in team_ids
                    or str(report.get("game_id")) != str(game.get("id"))
                    or _time(report.get("scheduled_start")) != _time(game.get("start"))):
                continue
            if player := identity(report.get("id") or report.get("name")):
                qualified.add((team, player))
                role_sources.append(report["source"])
                role_times.append(observed)
        role_counts[label] = len(qualified)
        role_teams[label] = len({team for team, _ in qualified})
    if status == "verified" and any(count < 2 for count in role_teams.values()):
        status = "partial"
    elif any(role_counts.values()) and status == "missing":
        status = "partial"
    detail += (f" Official NFL reports cover {role_counts['starters']} starter confirmations "
               f"and {role_counts['actives']} active-player confirmations.")
    return _check(status, detail, sources=role_sources, observed=max(role_times, default=None),
                  official_reports=role_counts, official_report_teams=role_teams, **evidence)


def build_pregame_inputs(game, history, conditions, captured, *, markets=None, training=None, props=None, nfl_roles=None):
    """Summarize identifiable evidence captured for a game, without gating forecasts."""
    captured = timestamp(captured)
    conditions = conditions or {}
    training = training or {}
    start = _time(game.get("start"))
    rules = SPORTS[game["sport"]]
    histories = _match_histories(game, history, rules, min(captured, start) if start else captured)
    schedule, venue = _fixture_checks(game, start, captured)
    pace, efficiency = _pace_and_efficiency(game, histories, rules, conditions, captured, training)
    rest, travel = _rest_and_travel(game, start, histories, captured)
    quotes, prop_quotes = _market_evidence(markets, captured)
    return {
        "captured_at": stamp(captured),
        "checks": {
            "schedule": schedule, "venue": venue, "team_history": _history_check(histories, training),
            "pace": pace, "efficiency": efficiency, "availability": _availability(game, conditions, captured),
            "rest": rest, "travel": travel, **_weather_and_roof(game, start, conditions, captured),
            "quotes": quotes, "player_roles": _player_roles(game, props, prop_quotes, nfl_roles, captured, conditions),
        },
    }
