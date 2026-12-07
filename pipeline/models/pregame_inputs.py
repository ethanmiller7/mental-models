"""Observed pregame input coverage, independent of forecast and grading decisions."""

from collections import Counter
from datetime import timedelta

from pipeline.common import stamp

from .ratings import _location, _team_pace, identity, number, score_pair, sport_name, stat_value, team_stats, timestamp
from .settings import SPORTS

SIDES = ("away", "home")
LINE_FAMILIES = ("moneyline", "spread", "total")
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


def _fixture_checks(game, start):
    source = game.get("source")
    away, home = (identity(game.get(side)) for side in SIDES)
    if start and game.get("id") and away and home and away != home:
        schedule = _check(
            "verified" if source else "partial", "Scheduled opponents and start recorded.",
            sources=(source,), observed=_time(game.get("observed_at")), scheduled_start=stamp(start),
        )
    else:
        schedule = _check("missing", "Scheduled opponents or start could not be verified.", sources=(source,))
    venue = game.get("venue") or {}
    if venue.get("name") or venue.get("id"):
        venue_check = _check("verified" if source else "partial", "Scheduled venue recorded.", sources=(source,))
    else:
        venue_check = _check("missing", "No venue name or identifier was recorded.", sources=(source,))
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


def _rest_and_travel(game, start, records):
    recent = {side: records[side][0] if records[side] else None for side in SIDES}
    known = {side: number((game.get(side) or {}).get("rest_days")) for side in SIDES}
    rest = {}
    for side in SIDES:
        if known[side] is not None and known[side] >= 0:
            rest[side] = known[side]
        elif start and recent[side]:
            rest[side] = round((start - recent[side][1]).total_seconds() / 86400, 2)
    venue_known = _location(game) is not None
    travel = [side for side in SIDES if venue_known and recent[side] and _location(recent[side][2]) is not None]
    previous = {side: [record] if record else [] for side, record in recent.items()}
    sources, observed = _history_evidence(previous)
    sources.append(game.get("source"))
    return (
        _check(_counts_status(tuple(side in rest for side in SIDES)),
               "Rest interval evidence is available for the listed teams." if rest else "Rest intervals are not established.",
               sources=sources, observed=observed, rest_days=rest),
        _check(_counts_status(tuple(side in travel for side in SIDES)),
               "Current and previous venue coordinates are recorded for the listed teams."
               if travel else "No complete current and previous venue coordinate pair was recorded.",
               sources=sources, observed=observed, teams=travel),
    )


def _availability(game, conditions, captured):
    coverage = conditions.get("injury_coverage") or {}
    source = coverage.get("source")
    teams = {identity(game.get(side)) for side in SIDES} - {""}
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
    conflict = any(states & OFFICIALLY_IN and states & OFFICIALLY_OUT for _, states in verified.values())
    if conflict or (later and not verified and not untimed):
        status, detail = "conflicting", "Availability records disagree or were first seen after capture."
    elif coverage.get("state") == "official" and source:
        status, detail = "verified", "An official matchup report was recorded. Unlisted players are unconfirmed."
    elif verified or untimed or coverage.get("state") == "partial":
        status, detail = "partial", "Some availability reports are present. Other players remain unconfirmed."
    else:
        status, detail = "missing", "No verified availability report was recorded. Player status remains unknown."
    return _check(status, detail, sources=sources, observed=observed, dated_reports=len(verified),
                  untimed_reports=untimed, post_capture_reports=later)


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
        roof = _check("verified" if roof_source else "partial", f"Roof status recorded as {roof_state}.",
                      sources=(roof_source,), observed=seen)
    else:
        roof = _check("missing", "No open, outdoor or closed roof state was verified.", sources=(roof_source,))
    source = weather.get("source")
    weather_times = {}
    if issued:
        weather_times["forecast_at"] = stamp(issued)
    if target:
        weather_times["forecast_for"] = stamp(target)
    if conflicting or (issued and issued > captured):
        status, detail = "conflicting", "Weather or roof information conflicts with the pregame capture."
    elif roof_state == "closed" and roof["status"] == "verified":
        status, detail = "not_applicable", "The venue was reported closed to outdoor conditions."
    elif target and start and not target <= start < target + timedelta(hours=1):
        status, detail = "stale", "The recorded hourly forecast does not cover kickoff."
    else:
        wind, rain, gust, temperature = [number(weather.get(key)) for key in
                                        ("wind_mph", "precip_probability", "gust_mph", "temperature_f")]
        if source and target and wind is not None and wind >= 0 and rain is not None and 0 <= rain <= 1:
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
        complete = len(sides) == 2 and len({side.get("key") for side in sides if side.get("key")}) == 2 and all(
            price is not None and 0 <= price <= 1 for price in prices)
        quote_status = (market.get("quote") or {}).get("status")
        status = ("conflicting" if quote_status == "crossed" or (quoted and quoted > captured) else
                  "stale" if quoted and captured - quoted > timedelta(minutes=10) else
                  "verified" if complete and quoted else "partial" if complete or quote_status == "one_sided" else
                  "missing")
        entry = {"market_id": str(market["id"]), "status": status}
        if quote_status:
            entry["provider_status"] = quote_status
        if quoted is not None:
            entry["quoted_at"] = stamp(quoted)
        if (line := number(market.get("line"))) is not None:
            entry["line"] = line
        if category == "game_lines" and family in LINE_FAMILIES:
            lines[family] = entry
        elif category == "player_props":
            prop_quotes[entry["market_id"]] = status
    states = {entry["status"] for entry in lines.values()}
    if "conflicting" in states:
        status, detail = "conflicting", "An exact game-line quote had crossed prices or a time after capture."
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


def _player_roles(game, props, prop_quotes, nfl_roles, captured):
    if game["sport"] not in {"NBA", "NFL"}:
        return _check("not_applicable", "This sport does not publish player props.")
    entries = {key: (props or {}).get(key) or {} for key in prop_quotes}
    supported = sum(bool(value.get("sides")) and (number(value.get("training_games")) or 0) > 0
                    for value in entries.values())
    status = "verified" if supported and supported == len(entries) else "partial" if supported else "missing"
    detail = ("Player projection and training evidence are available for the counted prop markets."
              if supported else "No offered prop market had both a player projection and a recorded training sample."
              if entries else "No exact prop markets were returned.")
    evidence = {"offered_markets": len(entries), "priced_markets": sum(value == "verified" for value in prop_quotes.values()),
                "markets_with_projection_history": supported}
    missing = Counter(value["reason"] for value in entries.values() if value.get("reason"))
    if missing:
        evidence["projection_reasons"] = dict(missing.most_common(5))
    if game["sport"] == "NBA":
        return _check(status, detail, **evidence)
    roles = nfl_roles or {}
    role_counts = {}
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
    if any(role_counts.values()) and status == "missing":
        status, detail = "partial", "Official NFL role reports were recorded. Prop projection evidence is unavailable."
    return _check(status, detail, sources=role_sources, observed=max(role_times, default=None),
                  official_reports=role_counts, **evidence)


def build_pregame_inputs(game, history, conditions, captured, *, markets=None, training=None, props=None, nfl_roles=None):
    """Summarize identifiable evidence captured for a game, without gating forecasts."""
    captured = timestamp(captured)
    conditions = conditions or {}
    training = training or {}
    start = _time(game.get("start"))
    rules = SPORTS[game["sport"]]
    histories = _match_histories(game, history, rules, min(captured, start) if start else captured)
    schedule, venue = _fixture_checks(game, start)
    pace, efficiency = _pace_and_efficiency(game, histories, rules, conditions, captured, training)
    rest, travel = _rest_and_travel(game, start, histories)
    quotes, prop_quotes = _market_evidence(markets, captured)
    return {
        "captured_at": stamp(captured),
        "checks": {
            "schedule": schedule, "venue": venue, "team_history": _history_check(histories, training),
            "pace": pace, "efficiency": efficiency, "availability": _availability(game, conditions, captured),
            "rest": rest, "travel": travel, **_weather_and_roof(game, start, conditions, captured),
            "quotes": quotes, "player_roles": _player_roles(game, props, prop_quotes, nfl_roles, captured),
        },
    }
