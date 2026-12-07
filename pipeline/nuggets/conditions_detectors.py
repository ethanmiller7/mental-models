"""Broadcast-only environmental splits and same-game intersections."""

from collections import Counter
from datetime import timedelta
from math import asin, cos, isfinite, radians, sin, sqrt
import re
from statistics import mean, variance
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pipeline.common import instant


FOOTBALL = {"CFB", "NFL"}
SIDES = ("away", "home")
OUTDOORS = {"open", "outdoor", "outdoors", "retractable open", "open air"}
FIXED_ROOF = {"dome", "fixed dome", "indoors", "indoor"}
SCENARIOS = {
    "wind": "in winds of at least 15 mph",
    "cold": "at 32°F or colder",
    "heat": "at 85°F or hotter",
    "rain": "in rain",
    "snow": "in snow",
}
ABSENT = {"out", "doubtful", "inactive"}
LINE_POSITIONS = {"OL", "T", "G", "C", "OT", "OG", "LT", "LG", "RG", "RT"}
EASTERN = ZoneInfo("America/New_York")


def _at(value):
    if not value:
        return None
    try:
        return instant(value)
    except (TypeError, ValueError):
        return None


def _num(value):
    return value if type(value) in (int, float) and isfinite(value) else None


def _id(team):
    return str((team or {}).get("id") or "")


def _name(value):
    return re.sub(r"[^\w]", "", str(value or "").casefold())


def _weather(row):
    return row.get("weather") or (row.get("conditions") or {}).get("weather") or {}


def _venue(row):
    return row.get("venue") if isinstance(row.get("venue"), dict) else {}


def _outdoor(row, weather):
    venue = _venue(row)
    recorded = str(venue.get("roof") or "").strip().casefold()
    roof = str(weather.get("roof") or recorded).strip().casefold()
    if (recorded in FIXED_ROOF or recorded == "closed" or venue.get("indoor") is True) and roof in OUTDOORS:
        return bool(weather.get("roof_source")) and roof in {"open", "retractable open"} and recorded not in FIXED_ROOF
    if roof:
        return roof in OUTDOORS
    return weather.get("outdoor") is True


def _weather_flags(weather, *, forecast=False):
    wind, temperature = _num(weather.get("wind_mph")), _num(weather.get("temperature_f"))
    flags = {}
    if wind is not None and 0 <= wind <= 100:
        flags["wind"] = wind >= 15
    if temperature is not None and -50 <= temperature <= 125:
        flags.update(cold=temperature <= 32, heat=temperature >= 85)
    if forecast:
        text = str(weather.get("summary") or "").casefold()
        probability = _num(weather.get("precip_probability"))
        if probability is not None and .50 <= probability <= 1:
            snow = bool(re.search(r"\b(snow|flurries)\b", text))
            rain = bool(re.search(r"\b(rain|drizzle)\b", text) or not snow and re.search(r"\bshowers?\b", text))
            if rain:
                flags["rain"] = True
            if snow:
                flags["snow"] = True
    else:
        kind = str(weather.get("precip_type") or "").casefold()
        if kind in {"none", "dry", "rain", "snow", "mixed", "rain/snow"}:
            flags.update(rain=kind in {"rain", "mixed", "rain/snow"}, snow=kind in {"snow", "mixed", "rain/snow"})
        for flag in ("rain", "snow"):
            if type(weather.get(flag)) is bool:
                flags[flag] = weather[flag]
    return flags


def _forecast_flags(game, conditions, captured, kickoff):
    weather = conditions.get("weather") or _weather(game)
    if game["sport"] not in FOOTBALL or not _outdoor(game, weather):
        return {}
    issued, seen, target = (_at(weather.get(key)) for key in ("forecast_at", "observed_at", "forecast_for"))
    end = _at(weather.get("forecast_until")) or (target + timedelta(hours=1) if target else None)
    source = urlsplit(str(weather.get("source") or ""))
    if (source.scheme != "https" or source.hostname != "api.weather.gov"
            or not all((issued, seen, target, end)) or not issued <= seen <= captured < kickoff
            or not target <= kickoff < end or captured - seen > timedelta(hours=3)):
        return {}
    live_roof = str(weather.get("roof") or "").casefold()
    if live_roof in {"open", "retractable open"} and not weather.get("roof_source"):
        return {}
    return {key: value for key, value in _weather_flags(weather, forecast=True).items() if value}


def _observed_flags(row):
    weather = _weather(row)
    kind = str(weather.get("kind") or weather.get("type") or "").casefold()
    # The archive may include old snapshots of projected kickoff conditions.
    # An archived forecast still is not an observation of what happened.
    if (not weather.get("source") or not _outdoor(row, weather)
            or kind == "forecast" or weather.get("forecast_at") or weather.get("forecast_for")):
        return {}
    return _weather_flags(weather)


def _matches(row, team_id):
    return next((side for side in SIDES if _id(row.get(side)) == team_id), None)


def _result(row, side):
    score = row.get("score") or {}
    a, h = _num(score.get("away")), _num(score.get("home"))
    if a is None or h is None or not side:
        return None
    margin = (h - a) if side == "home" else (a - h)
    return (margin > 0) - (margin < 0)


def _record(category, key, subject, suffix, sample, reference=(), *, bonus=1, source=None):
    eligible = [(row, result) for row, side in sample if (result := _result(row, side)) is not None]
    if len(eligible) < 5:
        return None
    outcomes = Counter(result for _, result in eligible)
    wins, losses, ties = outcomes[1], outcomes[-1], outcomes[0]
    n = len(eligible)
    baseline_outcomes = [result for row, side in reference if (result := _result(row, side)) is not None]
    # Stabilize thin reference splits with four league-neutral observations.
    baseline = ((baseline_outcomes.count(1) + 2) / (len(baseline_outcomes) + 4))
    failure = ((baseline_outcomes.count(-1) + 2) / (len(baseline_outcomes) + 4))
    positive = wins / n - baseline >= losses / n - failure
    successes, expected = (wins, baseline) if positive else (losses, failure)
    if successes / n < .8 or successes / n - expected < .25:
        return None
    record = f"{wins}–{losses}" + (f"–{ties}" if ties else "")
    return {"category": category, "key": key, "text": f"{subject} went {record} {suffix}.",
            "rows": [row for row, _ in eligible], "successes": successes, "baseline": expected,
            "detail": f"{record} straight up", "live_bonus": bonus, **({"source": source} if source else {})}


def _historical_split(pairs, predicate):
    matched, comparison = [], []
    for row, side in pairs:
        state = predicate(row, side)
        if state is True:
            matched.append((row, side))
        elif state is False:
            comparison.append((row, side))
    return matched, comparison


def _continuous(key, subject, suffix, matched, comparison, rate, units, delta, *, source):
    observations = [[(row, value) for row, side in sample if (value := rate(row, side)) is not None]
                    for sample in (matched, comparison)]
    focus, usual = observations
    if len(focus) < 5 or len(usual) < 8:
        return None
    left, right = [value for _, value in focus], [value for _, value in usual]
    observed, baseline = mean(left), mean(right)
    spread = sqrt(variance(left) / len(left) + variance(right) / len(right))
    change = abs(observed - baseline)
    if change < delta or change / max(spread, delta / 3) < 2.5:
        return None
    pooled = sqrt((variance(left) * (len(left) - 1) + variance(right) * (len(right) - 1)) /
                  (len(left) + len(right) - 2))
    return {"category": "weather", "key": key,
            "text": f"{subject} averaged {observed:.1f} {units} {suffix}, against {baseline:.1f} in other recorded outdoor games.",
            "rows": [row for row, _ in focus], "effect": change / max(pooled, delta / 3),
            "detail": f"{len(focus)} matched games • {len(usual)} comparison games",
            "source": source, "live_bonus": 2.5}


def _points(row, side):
    return _num((row.get("score") or {}).get(side))


def _report_time(report):
    return _at(report.get("observed_at") or report.get("reported_at") or report.get("published_at"))


def _valid_live(report, game, team_id, captured, kickoff):
    seen = _report_time(report)
    claimed_game = report.get("game_id")
    claimed_start = report.get("scheduled_start")
    declared = [_at(report[field]) for field in ("published_at", "reported_at", "updated_at") if report.get(field)]
    return (bool(report.get("source")) and seen is not None and timedelta() <= captured - seen <= timedelta(days=3)
            and all(when is not None and when <= captured for when in declared)
            and (claimed_game is None or str(claimed_game) == str(game["id"]))
            and (claimed_start is None or _at(claimed_start) == kickoff)
            and (report.get("team_id") is None or str(report["team_id"]) == team_id))


def _live_entity(game, side, role, conditions, captured, kickoff):
    team = game[side]
    if role == "coach":
        report = (conditions.get("coaches") or {}).get(side) or team.get("coach")
        if not isinstance(report, dict):
            return None
    else:
        report = (conditions.get("starting_qbs") or {}).get(side)
        if not report:
            eligible = [entry for entry in conditions.get("nfl_starters") or ()
                        if str(entry.get("team_id")) == _id(team)
                        and _valid_live(entry, game, _id(team), captured, kickoff)]
            if len({_name(entry.get("name")) for entry in eligible}) != 1:
                return None
            report = max(eligible, key=_report_time)
    if isinstance(report, dict) and report.get("name") and _valid_live(report, game, _id(team), captured, kickoff):
        return report
    return None


def _entity_archive(history, role, report):
    name = _name(report.get("name"))
    entity_id = str(report.get("canonical_id") or report.get("gsis_id") or report.get("id") or "")
    matched, identifiers = [], set()
    for row in history:
        for side in SIDES:
            team = row.get(side) or {}
            value = team.get(role)
            if isinstance(value, dict):
                archived = _name(value.get("name"))
                known = str(value.get("id") or "")
            else:
                archived = _name(value or team.get(f"{role}_name"))
                known = str(team.get(f"{role}_id") or "")
            if (name and archived == name) or (entity_id and known == entity_id):
                if known:
                    identifiers.add(known)
                matched.append((row, side))
    # One known canonical identity must account for the matched career. Exact
    # normalized names support current club reports that do not carry GSIS IDs.
    return matched if len(identifiers) <= 1 else []


def _player_matches(player, report):
    identifier = str(report.get("id") or report.get("player_id") or report.get("gsis_id") or "")
    known = str(player.get("id") or "")
    if identifier and known:
        return identifier == known
    name = _name(report.get("name"))
    return bool(name) and _name(player.get("name")) == name


def _qb_rate(row, side, report):
    team = _id(row.get(side))
    players = [player for player in row.get("players") or ()
               if str(player.get("team_id") or "") == team and _player_matches(player, report)
               and player.get("participated") is not False]
    if len(players) != 1:
        return None
    stats = players[0].get("stats") or {}
    yards = _num(stats.get("passing_yards"))
    attempts = _num(stats.get("pass_attempts")) if "pass_attempts" in stats else _num(stats.get("passing_attempts"))
    return yards / attempts if yards is not None and attempts is not None and 0 < attempts <= 100 else None


def _environment_records(subject, prefix, pairs, active, *, role=None, report=None):
    for key, suffix in SCENARIOS.items():
        if key not in active:
            continue
        matched, comparison = _historical_split(pairs, lambda row, _side: _observed_flags(row).get(key))
        source = "NWS Forecast + historical weather"
        if result := _record("weather", f"{prefix}:{key}:record", subject, suffix, matched, comparison, bonus=3, source=source):
            yield result
        rate = (lambda row, side: _qb_rate(row, side, report)) if role == "qb" else _points
        units, delta = ("passing yards per attempt", 1.25) if role == "qb" else ("points per game", 6)
        if result := _continuous(f"{prefix}:{key}:production", subject, suffix, matched, comparison,
                                 rate, units, delta, source=source):
            yield result


def _road(row, side):
    return side == "away" if row.get("neutral") is False else None


def _profile(pairs):
    # Latest non-neutral home games at the same identified venue, with a
    # minimum repeated record, establish a current home environment.
    home = (row for row, side in reversed(pairs) if side == "home" and row.get("neutral") is False)
    latest = next(home, None)
    if not latest:
        return {}, False, False, None
    target = _venue(latest)
    identity = target.get("id") or target.get("name")
    if not identity:
        return {}, False, False, None
    continuous = [latest]
    for row in home:
        if (_venue(row).get("id") or _venue(row).get("name")) != identity:
            break
        continuous.append(row)
    if len(continuous) < 5:
        return {}, False, False, None
    recent = continuous[:8]
    domed = all(str(_venue(row).get("roof") or "").casefold() in FIXED_ROOF for row in recent)
    warm = len(recent) >= 8 and all(_observed_flags(row).get("cold") is False for row in recent) and (
        sum((_num(_weather(row).get("temperature_f")) or -100) >= 70 for row in recent) >= 7
    )
    return target, domed, warm, _at(continuous[-1].get("start"))


def _elevation(venue):
    value = _num(venue.get("elevation_ft"))
    if value is None and (meters := _num(venue.get("elevation_m"))) is not None:
        value = meters * 3.28084
    return value if value is not None and -1500 <= value <= 15000 else None


def _surface(row):
    value = str(_venue(row).get("surface") or "").casefold()
    if value in {"grass", "natural grass"}:
        return "grass"
    if value in {"turf", "artificial", "artificial turf", "fieldturf", "synthetic"}:
        return "artificial turf"
    return None


def _zone(venue):
    name = venue.get("timezone") or venue.get("time_zone") or venue.get("tz")
    try:
        return ZoneInfo(name) if isinstance(name, str) else None
    except (ValueError, ZoneInfoNotFoundError):
        return None


def _distance(first, second):
    a, b = (_num(first.get(long, first.get(short))) for long, short in (("latitude", "lat"), ("longitude", "lon")))
    c, d = (_num(second.get(long, second.get(short))) for long, short in (("latitude", "lat"), ("longitude", "lon")))
    if None in (a, b, c, d) or max(abs(a), abs(c)) > 90 or max(abs(b), abs(d)) > 180:
        return None
    value = sin(radians(c - a) / 2) ** 2 + cos(radians(a)) * cos(radians(c)) * sin(radians(d - b) / 2) ** 2
    return 2 * 3959 * asin(sqrt(min(1, value)))


def _travel_series(pairs, current, side):
    result = {}
    for (earlier, _), (later, later_side) in zip(pairs, [*pairs[1:], (current, side)]):
        origin, destination = _venue(earlier), _venue(later)
        previous, start = _at(earlier.get("start")), _at(later.get("start"))
        if not previous or not start or previous >= start:
            continue
        first, second = _zone(origin), _zone(destination)
        hours = (start - previous).total_seconds() / 3600
        road = _road(later, later_side)
        context = {"road": road, "miles": _distance(origin, destination)}
        if first and second:
            offset = abs((start.astimezone(second).utcoffset() - start.astimezone(first).utcoffset()).total_seconds())
            context["zones"] = offset / 3600
            local_days = (start.astimezone(second).date() - previous.astimezone(first).date()).days
            context["b2b"] = local_days == 1 and 10 <= hours <= 34
        if second:
            context["thursday_short"] = start.astimezone(second).weekday() == 3 and 60 <= hours <= 106
        result[str(later["id"])] = context
    return result


def _live_favorite(game, conditions, captured):
    favorites = set()
    for market in conditions.get("markets") or game.get("markets") or ():
        stamp = _at(market.get("quoted_at"))
        if (market.get("main") is False or market.get("id") is None or market.get("regulation_only") is True
                or market.get("family") != "moneyline" or not stamp or not timedelta() <= captured - stamp <= timedelta(minutes=10)
                or market.get("quote_source") not in {"event_best_bid_offer", "market_best_bid_offer"}
                or (market.get("quote") or {}).get("status") != "two_sided"):
            continue
        faces = {side.get("key"): _num(side.get("face")) for side in market.get("sides") or ()}
        home, away = faces.get("home"), faces.get("away")
        if home is not None and away is not None and 0 < min(home, away) <= max(home, away) < 1 and abs(home + away - 1) < 1e-6:
            favorites.add("home" if home > .5 else "away" if away > .5 else None)
    return next(iter(favorites)) if len(favorites) == 1 else None


def _historical_favorite(row, side):
    closing = row.get("closing") or {}
    spread = _num(closing.get("home_spread"))
    if spread is None or spread == 0 or not closing.get("source"):
        return None
    return (spread < 0) == (side == "home")


def _night(row):
    start = _at(row.get("start"))
    return start.astimezone(EASTERN).hour >= 19 if start else None


def _intersection(*states):
    return all(states) if all(state is not None for state in states) else None


def _injury_reports(row, conditions, team_id, captured=None, kickoff=None):
    entries = conditions.get("injuries") or (row.get("conditions") or {}).get("injuries") or row.get("injuries") or ()
    latest = {}
    for report in entries:
        if str(report.get("team_id") or "") != team_id or not report.get("source"):
            continue
        if captured is not None and not _valid_live(report, row, team_id, captured, kickoff):
            continue
        seen = _report_time(report)
        if not seen or (captured is None and (start := _at(row.get("start"))) and not timedelta() <= start - seen <= timedelta(days=3)):
            continue
        key = _name(report.get("name")) or str(report.get("id") or "")
        if not key:
            continue
        state = str(report.get("status") or "").casefold()
        if key not in latest or seen > latest[key][0]:
            latest[key] = (seen, report, {state})
        elif seen == latest[key][0]:
            latest[key][2].add(state)
    return [report for _, report, states in latest.values() if len(states) == 1]


def _documented_starter(report):
    return report.get("starter") is True or str(report.get("role") or "").casefold() in {"starter", "key starter"}


def _line_absences(reports, *, upcoming):
    statuses = ABSENT if upcoming else {"out", "inactive"}
    return sum(_documented_starter(report) and str(report.get("position") or "").upper() in LINE_POSITIONS
               and str(report.get("status") or "").casefold() in statuses for report in reports)


def _participation(row, team_id, report):
    players = [player for player in row.get("players") or ()
               if str(player.get("team_id") or "") == team_id and _player_matches(player, report)]
    if len(players) == 1 and type(players[0].get("participated")) is bool:
        return players[0]["participated"]
    return None


def _key_starter(report, team_id, pairs):
    if _documented_starter(report):
        return True
    return sum(any(str(player.get("team_id") or "") == team_id and _player_matches(player, report)
                   and player.get("starter") is True and player.get("participated") is True
                   for player in row.get("players") or ()) for row, _ in pairs[-12:]) >= 5


def _early_body_clock(row, origin):
    start = _at(row.get("start"))
    coast, destination = _zone(origin), _zone(_venue(row))
    if not start or not coast or not destination:
        return None
    home_body = start.astimezone(coast)
    local = start.astimezone(destination)
    hours_east = (local.utcoffset() - home_body.utcoffset()).total_seconds() / 3600
    return hours_east >= 2 and home_body.hour < 11


def _compounds(game, side, pairs, conditions, captured, kickoff, active, qb, history, origin, era):
    team_id = _id(game[side])
    name = game[side]["name"]
    live_reports = _injury_reports(game, conditions, team_id, captured, kickoff)
    if game["sport"] in FOOTBALL and active and _line_absences(live_reports, upcoming=True) >= 2:
        opportunities = _entity_archive(history, "qb", qb) if qb else pairs
        subject = qb["name"] + "'s team" if qb else name
        for flag in active:
            def matching(row, row_side):
                actual = _observed_flags(row).get(flag)
                if actual is not True:
                    return actual
                records = _injury_reports(row, {}, _id(row[row_side]))
                # A game outside the split needs proven lineup coverage. Silence
                # about a historical line is insufficient to assert health.
                if _line_absences(records, upcoming=False) >= 2:
                    return True
                return None
            sample, comparison = _historical_split(opportunities, matching)
            if result := _record("compound", f"{team_id}:ol:{flag}", subject,
                                 f"{SCENARIOS[flag]} while missing at least two offensive line starters",
                                 sample, comparison, bonus=4, source="NWS Forecast + official availability + game archives"):
                yield result

    travel = _travel_series(pairs, game, side)
    today = travel.get(str(game["id"]), {})
    combinations = (
        ("b2b", "zones", "on road back-to-backs after crossing at least two time zones"),
        ("b2b", "miles", "on road back-to-backs after a trip of at least 1,000 miles"),
    ) if game["sport"] not in FOOTBALL else (
        ("thursday_short", "miles", "on short-rest Thursday road games after trips of at least 1,000 miles"),
    )
    for rest, transit, label in combinations:
        threshold = 2 if transit == "zones" else 1000
        def matches(row, _):
            data = travel.get(str(row["id"]), {})
            distance = data.get(transit)
            return _intersection(data.get("road"), data.get(rest), distance >= threshold if distance is not None else None)
        if today and matches(game, side):
            sample, comparison = _historical_split(pairs, matches)
            if result := _record("compound", f"{team_id}:travel:{rest}:{transit}", name,
                                 label, sample, comparison, bonus=3, source="Historical schedules + venue records"):
                yield result

    role = _live_favorite(game, conditions, captured)
    road_favorite = _road(game, side) is True and role == side
    home_underdog = _road(game, side) is False and role == "away"
    if road_favorite or home_underdog:
        description = "road favorite" if road_favorite else "home underdog"
        role_key = "road-favorite" if road_favorite else "home-underdog"
        calendar = [("night", "in games starting at 7 p.m. ET or later", _night)]
        if era and road_favorite:
            calendar.append(("body-clock", "starting before 11 a.m. on its home clock after crossing at least two time zones east",
                             lambda row: _early_body_clock(row, origin) if _at(row.get("start")) >= era else None))
        weather = [(flag, SCENARIOS[flag], lambda row, flag=flag: _observed_flags(row).get(flag)) for flag in active]
        for flag, label, test in [*calendar, *weather]:
            if flag in {"night", "body-clock"} and test(game) is not True:
                continue
            def matches(row, s):
                road, favored = _road(row, s), _historical_favorite(row, s)
                return _intersection(road is road_favorite, favored is road_favorite, test(row)) if (
                    road is not None and favored is not None) else None
            sample, comparison = _historical_split(pairs, matches)
            if result := _record("compound", f"{team_id}:{role_key}:{flag}", name,
                                 f"as a {description} {label}", sample, comparison, bonus=3,
                                 source="Polymarket pregame quote + historical closing lines" + (" + NWS Forecast" if flag in active else "")):
                yield result

    if _road(game, side) is True or game.get("neutral") is False and side == "home":
        location = "on the road" if side == "away" else "at home"
        recent = [(row, s) for row, s in pairs if kickoff - _at(row.get("start")) <= timedelta(days=1096)]
        for report in live_reports:
            if (not report.get("name") or str(report.get("status") or "").casefold() not in ABSENT
                    or not _key_starter(report, team_id, recent)):
                continue
            def missing(row, historical_side):
                value = _participation(row, team_id, report)
                located = _road(row, historical_side)
                return _intersection(located == (side == "away") if located is not None else None,
                                     not value if value is not None else None)
            sample, comparison = _historical_split(recent, missing)
            if result := _record("compound", f"{team_id}:without:{_name(report['name'])}:{side}", name,
                                 f"{location} without {report['name']}", sample, comparison, bonus=3,
                                 source="Official availability + historical player participation"):
                yield result


def detect(game, history, conditions, captured):
    """Yield only conditions that are true for this matchup before its start."""
    captured, kickoff = _at(captured), _at(game.get("start"))
    actual_start = _at(game.get("actual_start"))
    if not captured or not kickoff or captured >= min(kickoff, actual_start or kickoff) or game.get("status") != "upcoming":
        return
    conditions = conditions or {}
    active = _forecast_flags(game, conditions, captured, kickoff)
    rows = sorted((row for row in history if row.get("sport") == game.get("sport")
                   and row.get("status") == "final" and row.get("source") and row.get("id")
                   and str(row["id"]) != str(game["id"])
                   and (start := _at(row.get("start"))) and start < captured),
                  key=lambda row: _at(row["start"]))
    current_venue = _venue(game)
    for side in SIDES:
        team = game.get(side) or {}
        team_id = _id(team)
        if not team_id or not team.get("name"):
            continue
        pairs = [(row, previous_side) for row in rows if (previous_side := _matches(row, team_id))]
        if not pairs:
            continue
        name = team["name"]
        qb = _live_entity(game, side, "qb", conditions, captured, kickoff) if active else None
        if active:
            yield from _environment_records(name, team_id, pairs, active)
            for role in ("qb", "coach"):
                entity = qb if role == "qb" else _live_entity(game, side, role, conditions, captured, kickoff)
                if entity:
                    career = _entity_archive(rows, role, entity)
                    subject = entity["name"] + "'s team" if role == "coach" else entity["name"]
                    yield from _environment_records(subject, f"{role}:{_name(entity['name'])}", career, active,
                                                    role=role, report=entity)
        origin, domed, warm, era = _profile(pairs)
        current_era = [(row, past_side) for row, past_side in pairs if era and _at(row.get("start")) >= era]
        if _road(game, side) is True and (domed or warm):
            context = "a fixed-roof home team" if domed else "a team with a warm home schedule"
            road_era = [(row, past_side) for row, past_side in current_era if _road(row, past_side) is True]
            for flag in sorted(active.keys() & {"wind", "cold", "rain", "snow"}):
                sample, comparison = _historical_split(road_era, lambda row, _: _observed_flags(row).get(flag))
                if result := _record("weather", f"{team_id}:climate:{flag}", name,
                                     f"on outdoor road trips {SCENARIOS[flag]}, as {context}",
                                     sample, comparison, bonus=2, source="NWS Forecast + historical venues and weather"):
                    yield result
                if result := _continuous(f"{team_id}:climate:{flag}:production", name,
                                         f"on road trips {SCENARIOS[flag]}", sample, comparison, _points,
                                         "points per game", 6, source="NWS Forecast + historical venues and weather"):
                    yield result
        home_height, current_height = _elevation(origin), _elevation(current_venue)
        if (_road(game, side) is True and home_height is not None and home_height <= 1000
                and current_height is not None and current_height >= 4000):
            def at_altitude(row, previous_side):
                height = _elevation(_venue(row))
                return _intersection(_road(row, previous_side), height >= 4000 if height is not None else None)
            sample, comparison = _historical_split(
                [(row, past_side) for row, past_side in current_era if _road(row, past_side) is True], at_altitude)
            if result := _record("weather", f"{team_id}:altitude", name, "on the road at 4,000 feet or higher",
                                 sample, comparison, bonus=2, source="Historical schedules + verified venue elevations"):
                yield result
        surface = _surface(game)
        if game["sport"] in FOOTBALL and surface:
            sample, comparison = _historical_split(
                pairs, lambda row, _: known == surface if (known := _surface(row)) is not None else None)
            if len(comparison) >= 8 and (result := _record(
                    "weather", f"{team_id}:surface:{surface}", name, f"on {surface}", sample,
                    comparison, bonus=1.5, source="Historical schedules + recorded playing surfaces")):
                yield result
        yield from _compounds(game, side, pairs, conditions, captured, kickoff, active, qb, rows, origin, era)
