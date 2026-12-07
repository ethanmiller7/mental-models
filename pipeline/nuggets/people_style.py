"""Point-in-time personnel, officials, and matchup-style broadcast evidence."""

from collections import defaultdict
from datetime import datetime, timedelta
from statistics import mean, pstdev
import unicodedata
from urllib.parse import urlsplit

from pipeline.models.ratings import _team_pace, number, team_stats
from pipeline.models.settings import SPORTS
from pipeline.sources.historical import NFL_TEAM_IDS


SIDES = ("away", "home")
FOOTBALL = {"CFB", "NFL"}
OFFICIAL_MIN_SEASONS = 3
PRO_POPULATION = {"NBA": {str(value) for value in range(1, 31)}, "NFL": set(NFL_TEAM_IDS.values())}
OUT_STATUSES = {"out", "doubtful"}
PERSONAL_METRICS = {
    "points": ("points", 4.), "rebounds": ("rebounds", 1.5), "assists": ("assists", 1.5),
    "passing_yards": ("passing yards", 35.), "passing_tds": ("passing touchdowns", .55),
    "interceptions": ("interceptions", .55), "targets": ("targets", 2.),
}


def _time(value):
    try:
        observed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return observed if observed.utcoffset() is not None else None
    except (TypeError, ValueError, OverflowError):
        return None


def _name(value):
    decomposed = unicodedata.normalize("NFKD", str(value or "")).casefold()
    return "".join(ch for ch in decomposed if ch.isalnum())


def _key(team):
    return str((team or {}).get("id") or "")


def _person_id(person):
    return str(person.get("id") or person.get("player_id") or "")


def _same_person(first, second):
    one, two = _person_id(first), _person_id(second)
    if one and two and (one.isdecimal() == two.isdecimal()):
        return one == two
    name = _name(first.get("name") or first.get("player"))
    return bool(name and name == _name(second.get("name") or second.get("player")))


def _evidence_time(record, game, captured, age):
    if not isinstance(record, dict) or not record.get("source"):
        return None
    if (record.get("game_id") is not None and str(record["game_id"]) != str(game["id"])
            or record.get("scheduled_start") is not None and _time(record["scheduled_start"]) != _time(game["start"])):
        return None
    timestamps = [_time(record[field]) for field in ("published_at", "reported_at", "updated_at", "observed_at", "as_of")
                  if record.get(field)]
    if not timestamps or any(at is None or not timedelta(0) <= captured - at <= age for at in timestamps):
        return None
    return max(timestamps)


def _exact_fixture(record, game):
    return (str(record.get("game_id") or "") == str(game["id"])
            or bool(record.get("scheduled_start") and _time(record["scheduled_start"]) == _time(game["start"])))


def _same_window(game, row, captured, seasons=3):
    current_season, old_season = number(game.get("season")), number(row.get("season"))
    played = _time(row.get("start"))
    if played is None or not timedelta() < captured - played <= timedelta(days=366 * seasons):
        return False
    return current_season is None or old_season is None or current_season - seasons + 1 <= old_season <= current_season


def _opposite(side):
    return "home" if side == "away" else "away"


def _side(row, team):
    return next((side for side in SIDES if _key(row.get(side)) == team), None)


def _players(row, team):
    return [player for player in row.get("players") or () if isinstance(player, dict)
            and str(player.get("team_id") or "") == team]


def _player_box(row, team, player):
    boxes = [box for box in _players(row, team) if _same_person(player, box)]
    return boxes[0] if len(boxes) == 1 else None


def _points(row, side):
    return number((row.get("score") or {}).get(side))


def _unique(rows):
    return list({str(row["id"]): row for row in rows}.values())


def _binary(category, key, shown, control, text, *, source=None, gap=.22):
    events = sum(result for _, result in shown)
    reference = mean(result for _, result in control)
    difference = events / len(shown) - reference
    if abs(difference) < gap:
        return None
    # The miner scores a one-sided upper tail. Orient it to the unusual event
    # and avoid declaring a reference probability of exactly zero or one from
    # a finite control sample. Text still describes the measured split.
    positive = difference > 0
    hits = events if positive else len(shown) - events
    expected = reference if positive else 1 - reference
    baseline = expected if 0 < expected < 1 else (expected * len(control) + .5) / (len(control) + 1)
    return {"category": category, "key": key, "text": text(events, reference, difference),
            "rows": [row for row, _ in shown], "successes": hits, "baseline": baseline,
            "detail": f"Comparison sample: {len(control)} other tracked games.", "source": source}


def _change(category, key, shown, control, minimum, text, *, source=None):
    first, other = [value for _, value in shown], [value for _, value in control]
    difference = mean(first) - mean(other)
    scale = (pstdev(first + other) or minimum)
    effect = abs(difference) / max(scale, minimum / 2)
    if abs(difference) < minimum or effect < .8:
        return None
    return {"category": category, "key": key, "text": text(mean(first), mean(other), difference),
            "rows": [row for row, _ in shown], "effect": effect,
            "detail": f"Comparison sample: {len(control)} other tracked games.", "source": source}


def _starters(game, conditions, captured):
    teams = {_key(game[side]): side for side in SIDES}
    if game["sport"] in FOOTBALL:
        drafts = list(conditions.get("nfl_starters") or ())
        drafts.extend({"team_id": _key(game[side]), **row} for side, row in (conditions.get("starting_qbs") or {}).items()
                      if side in SIDES and isinstance(row, dict))
        by_team = defaultdict(list)
        for record in drafts:
            if not isinstance(record, dict) or str(record.get("team_id") or "") not in teams:
                continue
            seen = _evidence_time(record, game, captured, timedelta(days=7))
            if seen and _exact_fixture(record, game) and record.get("confirmed") is not False and record.get("name"):
                by_team[str(record["team_id"])].append((seen, record))
        for team, reports in by_team.items():
            latest = max(at for at, _ in reports)
            current = [record for at, record in reports if at == latest]
            if len({_name(record["name"]) for record in current}) == 1:
                yield teams[team], current[0], True, current[0]["source"]
        return
    by_team = defaultdict(list)
    for lineup in conditions.get("lineups") or ():
        if (not isinstance(lineup, dict) or lineup.get("confirmed") is not True or not _exact_fixture(lineup, game)
                or str(lineup.get("team_id") or "") not in teams):
            continue
        seen = _evidence_time(lineup, game, captured, timedelta(hours=18))
        roster = [item for item in lineup.get("starters") or () if isinstance(item, dict) and item.get("name") and _person_id(item)]
        if seen and len(roster) == len({_person_id(item) for item in roster}) == 5:
            by_team[str(lineup["team_id"])].append((seen, roster, lineup["source"]))
    for team, reports in by_team.items():
        latest = max(at for at, _, _ in reports)
        current = [(roster, source) for at, roster, source in reports if at == latest]
        if len({frozenset(_person_id(item) for item in roster) for roster, _ in current}) != 1:
            continue
        roster, source = current[0]
        for player in roster:
            yield teams[team], player, False, source


def _appearance(row, side, player, qb):
    team = row[side]
    box = _player_box(row, _key(team), player)
    if box and box.get("participated") is True and (not qb or box.get("starter") is True):
        return box.get("stats") or {}
    if qb and _same_person(player, {"id": team.get("qb_id"), "name": team.get("qb_name")}):
        return (box or {}).get("stats") or {}
    return None


def _venue(row):
    venue = row.get("venue") or {}
    return str(venue.get("id") or "") if isinstance(venue, dict) else ""


def _primetime(row):
    return row.get("primetime") is True or row.get("broadcast_slot") == "primetime"


def _players_context(game, history, conditions, captured):
    for side, player, qb, source in _starters(game, conditions, captured):
        opponent = game[_opposite(side)]
        opponent_id = _key(opponent)
        appearances, former_at = [], None
        for row in history:
            for played_side in SIDES:
                stats = _appearance(row, played_side, player, qb)
                if stats is None:
                    continue
                played_team = _key(row[played_side])
                other = _key(row[_opposite(played_side)])
                if played_team == opponent_id:
                    date = _time(row["start"])
                    former_at = max(date, former_at) if former_at else date
                if played_team and played_team != opponent_id and other:
                    appearances.append((row, stats, played_side, other))
                break
        venue = _venue(game)
        contexts = [("opponent", f"against {opponent['name']}", lambda item: item[3] == opponent_id)]
        if former_at:
            contexts[0] = ("former", f"against former team {opponent['name']}",
                           lambda item: item[3] == opponent_id and _time(item[0]["start"]) > former_at)
        if venue:
            contexts.append(("venue", f"at {game['venue'].get('name') or 'this venue'}", lambda item: _venue(item[0]) == venue))
        if _primetime(game):
            contexts.append(("primetime", "in primetime games", lambda item: _primetime(item[0])))
        metrics = ("passing_yards", "passing_tds", "interceptions") if qb else ("points", "rebounds", "assists")
        ident = _person_id(player) or _name(player["name"])
        for context, phrase, qualifies in contexts:
            subset = [row for row in appearances if qualifies(row)][:24]
            controls = [row for row in appearances if not qualifies(row)
                        and (context != "former" or row[3] != opponent_id)][:45]
            if len(subset) < 4 or len(controls) < 8:
                continue
            for metric in metrics:
                shown = [(row, value) for row, stats, _, _ in subset if (value := number(stats.get(metric))) is not None
                         and (metric == "passing_yards" or value >= 0)]
                control = [(row, value) for row, stats, _, _ in controls if (value := number(stats.get(metric))) is not None
                           and (metric == "passing_yards" or value >= 0)]
                if len(shown) < 4 or len(control) < 8:
                    continue
                unit, minimum = PERSONAL_METRICS[metric]
                note = _change("player", f"{ident}:{context}:{metric}", shown, control, minimum,
                               lambda value, typical, _: f"{player['name']} averaged {value:.1f} {unit} {phrase} "
                               f"over {len(shown)} games, compared with {typical:.1f} in other tracked games.", source=source)
                if note:
                    yield note
            if qb:
                shown_wins = [(row, int(_points(row, own) > _points(row, _opposite(own)))) for row, _, own, _ in subset]
                other_wins = [(row, int(_points(row, own) > _points(row, _opposite(own)))) for row, _, own, _ in controls]
                note = _binary("player", f"{ident}:{context}:qb_wins", shown_wins, other_wins,
                               lambda wins, baseline, _: f"Teams starting {player['name']} won {wins} of {len(shown_wins)} "
                               f"games {phrase}, compared with {baseline:.0%} in other tracked starts.", source=source)
                if note:
                    yield note


def _current_absences(game, conditions, captured):
    players = defaultdict(list)
    teams = {_key(game[side]) for side in SIDES}
    for report in conditions.get("injuries") or ():
        if not isinstance(report, dict) or not report.get("name"):
            continue
        team = str(report.get("team_id") or "")
        observed = _evidence_time(report, game, captured, timedelta(days=3))
        if team in teams and observed:
            players[team, _name(report["name"])].append((observed, report))
    for (team, _), reports in players.items():
        latest = max(observed for observed, _ in reports)
        current = [report for observed, report in reports if observed == latest]
        statuses = {str(report.get("status") or "").casefold().strip() for report in current}
        if len(statuses) == 1 and statuses <= OUT_STATUSES:
            yield team, current[0]


def _split_participation(history, team, person, sport):
    absent, active = [], []
    for row in history:
        side = _side(row, team)
        if side is None or (box := _player_box(row, team, person)) is None:
            continue
        status = box.get("participated")
        if status is False:
            absent.append((row, side))
        elif status is True:
            active.append((row, side))
    return absent[:28 if sport in FOOTBALL else 40], active[:45]


def _key_injury_role(report, active, team, sport):
    if report.get("starter") is True and (sport in FOOTBALL or report.get("high_usage") is True):
        return True
    recent = [box for row, _ in active[:12] if (box := _player_box(row, team, report))]
    lineup = [box["starter"] for box in recent if type(box.get("starter")) is bool]
    if len(lineup) < 8 or sum(lineup) / len(lineup) < .7:
        return False
    if sport in FOOTBALL:
        return True
    def average(stat):
        values = [value for box in recent if (value := number((box.get("stats") or {}).get(stat))) is not None and value >= 0]
        return mean(values) if len(values) >= 8 else 0.

    return (average("minutes") >= (24 if sport == "NBA" else 22)
            and (average("field_goals_attempted") >= 8 or average("points") >= 10 or average("assists") >= 4))


def _injury_ripple(game, history, conditions, captured):
    football = game["sport"] in FOOTBALL
    for team, report in _current_absences(game, conditions, captured):
        name, source = report["name"], report["source"]
        club = next(game[side]["name"] for side in SIDES if _key(game[side]) == team)
        key = f"{team}:{_person_id(report) or _name(name)}"
        absent, active = _split_participation(history, team, report, game["sport"])
        if len(absent) < 5 or len(active) < 10 or not _key_injury_role(report, active, team, game["sport"]):
            continue
        missed_wins = [(row, int(_points(row, side) > _points(row, _opposite(side)))) for row, side in absent]
        played_wins = [(row, int(_points(row, side) > _points(row, _opposite(side)))) for row, side in active]
        note = _binary("injury", f"{key}:wins", missed_wins, played_wins,
                       lambda wins, baseline, _: f"{club} won {wins} of {len(absent)} games {name} missed, "
                       f"compared with {baseline:.0%} when {name} played.", source=source)
        if note:
            yield note
        for point_side, label in ((False, "scored"), (True, "allowed")):
            missed = [(row, _points(row, _opposite(side) if point_side else side)) for row, side in absent]
            played = [(row, _points(row, _opposite(side) if point_side else side)) for row, side in active]
            note = _change("injury", f"{key}:{label}", missed, played, 5 if football else 7,
                           lambda value, typical, _: f"{club} {label} {value:.1f} points per game "
                           f"in {len(missed)} games {name} missed, compared with {typical:.1f} when {name} played.", source=source)
            if note:
                yield note
        a_recent = [row for row in history if _side(row, team) is not None][:8]
        candidates = {_person_id(box): box for row in reversed(a_recent) for box in _players(row, team)
                      if box.get("participated") is True and _person_id(box) and box.get("name") and not _same_person(report, box)}
        jumps = []
        for teammate_id, teammate in sorted(candidates.items()):
            split_notes = []
            def values(entries, metric):
                return [(row, value) for row, _ in entries if (box := _player_box(row, team, teammate))
                        and box.get("participated") is True and (value := number((box.get("stats") or {}).get(metric))) is not None
                        and value >= 0]

            for metric in (("targets",) if football else ("points", "rebounds", "assists")):
                missed, played = values(absent, metric), values(active, metric)
                if (len(missed) < 5 or len(played) < 10
                        or mean(value for _, value in missed) <= mean(value for _, value in played)):
                    continue
                unit, minimum = PERSONAL_METRICS[metric]
                note = _change("injury", f"{key}:{teammate_id}:{metric}", missed, played, minimum,
                               lambda value, typical, _: f"{teammate['name']} averaged {value:.1f} {unit} per game "
                               f"in {len(missed)} games {name} missed, compared with {typical:.1f} when {name} played.", source=source)
                if note:
                    split_notes.append(note)
            if split_notes:
                jumps.append(max(split_notes, key=lambda item: item["effect"]))
        yield from sorted(jumps, key=lambda item: (-item["effect"], item["key"]))[:2]


def _official_assignment(game, conditions, captured):
    for field in ("officials", "referee"):
        report = conditions.get(field)
        if not isinstance(report, dict) or report.get("confirmed") is not True or not _exact_fixture(report, game):
            continue
        if not _evidence_time(report, game, captured, timedelta(days=3)):
            continue
        if field == "referee" and report.get("name"):
            return field, (_name(report["name"]),), f"referee {report['name']}", report["source"]
        if members := _crew(report):
            return field, members, "this exact officiating crew", report["source"]
    roster = conditions.get("officials")
    if not isinstance(roster, (list, tuple)) or not roster:
        return None
    if not all(isinstance(report, dict) and _exact_fixture(report, game)
               and _evidence_time(report, game, captured, timedelta(days=3))
               and (_fixture_official_source(report["source"]) or report.get("confirmed") is True)
               for report in roster):
        return None
    if game["sport"] == "NFL":
        referees = [report for report in roster if _name(report.get("role") or report.get("position")) in {"referee", "r"}
                    and report.get("name")]
        if len(referees) == 1:
            referee = referees[0]
            return "referee", (_name(referee["name"]),), f"referee {referee['name']}", referee["source"]
    elif game["sport"] == "NBA" and len(roster) == 3 and (members := _crew(roster)):
        return "officials", members, "this exact officiating crew", roster[0]["source"]
    return None


def _fixture_official_source(value):
    source = urlsplit(str(value))
    return source.scheme == "https" and source.hostname in {"official.nba.com", "site.api.espn.com"}


def _crew(value):
    if isinstance(value, dict):
        value = value.get("members")
    if not isinstance(value, (list, tuple)) or len(value) < 2:
        return ()
    names = [_name(member.get("name") if isinstance(member, dict) else member) for member in value]
    return tuple(sorted(names)) if all(names) and len(set(names)) == len(names) else ()


def _past_official(row, kind):
    value = row.get(kind)
    if kind == "officials":
        return _crew(value)
    name = _name(value.get("name") if isinstance(value, dict) else value)
    return (name,) if name else ()


def _closing_total(row):
    closing = row.get("closing") or {}
    market_total = number(closing.get("total"))
    return market_total if market_total is not None and market_total > 0 and closing.get("source") else None


def _totals_side(rows):
    result = []
    for row in rows:
        actual = sum(_points(row, side) for side in SIDES)
        line = _closing_total(row)
        if line is not None and actual != line:
            result.append((row, int(actual > line)))
    return result


def _officials(game, history, conditions, captured):
    assignment = _official_assignment(game, conditions, captured)
    if not assignment:
        return
    kind, identity, name, source = assignment
    matched, other = [], []
    for row in history:
        existing = _past_official(row, kind)
        if existing == identity:
            matched.append(row)
        elif existing:
            other.append(row)
    seasons = {number(row.get("season")) for row in matched} - {None}
    other = [row for row in other if number(row.get("season")) in seasons]
    if len(seasons) < OFFICIAL_MIN_SEASONS or len(matched) < 24 or len(other) < 60:
        return
    shown, controls = _totals_side(matched), _totals_side(other)
    if (len(shown) >= 24 and len(controls) >= 60
            and len({number(row.get("season")) for row, _ in shown} - {None}) >= OFFICIAL_MIN_SEASONS):
        note = _binary("ref", f"{kind}:{':'.join(identity)}:archived_overs", shown, controls,
                       lambda wins, rate, _: f"Games assigned to {name} went over the archived closing total "
                       f"in {wins} of {len(shown)} decisive games, compared with {rate:.0%} for other assignments.",
                       source=source)
        if note:
            note["detail"] += " Historical closing totals are archive context. Pushes are excluded."
            yield note
    with_official = [(row, sum(_points(row, side) for side in SIDES)) for row in matched]
    other_officials = [(row, sum(_points(row, side) for side in SIDES)) for row in other]
    note = _change("ref", f"{kind}:{':'.join(identity)}:points", with_official, other_officials,
                   6 if game["sport"] in FOOTBALL else 10,
                   lambda value, usual, _: f"Games assigned to {name} averaged {value:.1f} combined points over "
                   f"{len(with_official)} tracked games across {len(seasons)} seasons, versus {usual:.1f} for other assignments.",
                   source=source)
    if note:
        yield note
    metric, fields, label, minimum = (("penalties", ("penalties",), "penalties", 2) if game["sport"] in FOOTBALL else
                                      ("personalfouls", ("fouls", "personalfouls"), "personal fouls", 4))

    def fouls(rows):
        output = []
        for row in rows:
            values = [_stat(team_stats(row, side), *fields) for side in SIDES]
            if all(value is not None for value in values):
                output.append((row, sum(values)))
        return output

    with_official, other_officials = fouls(matched), fouls(other)
    if (len(with_official) >= 24 and len(other_officials) >= 60
            and len({number(row.get("season")) for row, _ in with_official} - {None}) >= OFFICIAL_MIN_SEASONS):
        note = _change("ref", f"{kind}:{':'.join(identity)}:{metric}", with_official, other_officials, minimum,
                       lambda value, usual, _: f"Games assigned to {name} averaged {value:.1f} combined {label} over "
                       f"{len(with_official)} tracked games, versus {usual:.1f} for other assignments.", source=source)
        if note:
            yield note


def _stat(stats, *fields):
    return next((value for field in fields if (value := number(stats.get(field))) is not None and value >= 0), None)


def _ratio(numerator, denominator):
    if numerator is None or denominator is None or not 0 <= numerator <= denominator or denominator <= 0:
        return None
    return 100 * numerator / denominator


def _add(one, two):
    return None if one is None or two is None else one + two


def _basketball_pace(stats, rules):
    aliases = ("possessions", "poss", "pace")
    direct = _stat(stats, *aliases)
    if direct is not None and 38 <= direct <= 140:
        return direct
    # Older warehouses may still carry `sc_poss` under `possessions`.
    # Use the available box-score components when that value is implausible.
    components = {field: value for field, value in stats.items()
                  if field not in aliases and (numeric := number(value)) is not None and numeric >= 0}
    estimated = _team_pace(components, rules)
    return estimated if estimated is not None and 38 <= estimated <= 140 else None


def _basketball_stats(own, other, rules):
    pace = _basketball_pace(own, rules)
    other_pace = _basketball_pace(other, rules)
    return {
        "pace": pace,
        "threes": _ratio(_stat(own, "threesattempted", "threepointfieldgoalsattempted"), _stat(own, "fieldgoalsattempted")),
        "threes_allowed": _ratio(_stat(other, "threesattempted", "threepointfieldgoalsattempted"), _stat(other, "fieldgoalsattempted")),
        "offensive_glass": _ratio(_stat(own, "offensiverebounds"), _add(_stat(own, "offensiverebounds"), _stat(other, "defensiverebounds"))),
        "offensive_glass_allowed": _ratio(_stat(other, "offensiverebounds"), _add(_stat(other, "offensiverebounds"), _stat(own, "defensiverebounds"))),
        "giveaways": _ratio(_stat(own, "turnovers", "totalturnovers"), pace),
        "takeaways": _ratio(_stat(other, "turnovers", "totalturnovers"), other_pace),
        # A free-throw-to-shot ratio can exceed 100% in a real game, unlike shares of possessions.
        "fta": _per_100(_stat(own, "freethrowsattempted"), _stat(own, "fieldgoalsattempted")),
        "fta_allowed": _per_100(_stat(other, "freethrowsattempted"), _stat(other, "fieldgoalsattempted")),
    }


def _per_100(numerator, denominator):
    return 100 * numerator / denominator if numerator is not None and denominator else None


def _football_stats(own, other):
    own_sacks, other_sacks = _stat(own, "sacksallowed", "sackssuffered"), _stat(other, "sacksallowed", "sackssuffered")
    return {
        "sacks_allowed": _ratio(own_sacks, _add(_stat(own, "passattempts"), own_sacks)),
        "sack_rate": _ratio(other_sacks, _add(_stat(other, "passattempts"), other_sacks)),
        "pressures_allowed": _ratio(_stat(own, "pressuresallowed"), _stat(own, "dropbacks")),
        "pressure_rate": _ratio(_stat(other, "pressuresallowed"), _stat(other, "dropbacks")),
        "red_zone": _ratio(_stat(own, "redzonetds"), _stat(own, "redzonetrips")),
        "red_zone_allowed": _ratio(_stat(other, "redzonetds"), _stat(other, "redzonetrips")),
        "explosive": _stat(own, "explosiveplays20"), "explosive_allowed": _stat(other, "explosiveplays20"),
        "giveaways": _add(_stat(own, "interceptions"), _stat(own, "fumbleslost")),
        "takeaways": _add(_stat(other, "interceptions"), _stat(other, "fumbleslost")),
    }


# Each side of a comparison has its own competitive ordering. Defensive
# allowance ranks from low to high. At one end of a clash, opportunity and
# opponent vulnerability point the same way.
BASKETBALL_CLASHES = (
    ("pace", "pace", True, True, "estimated possessions per game", "estimated possessions per game", ""),
    ("threes", "threes_allowed", True, False, "three-point attempt share", "three-point attempt share allowed", "%"),
    ("offensive_glass", "offensive_glass_allowed", True, False, "offensive rebound rate", "offensive rebound rate allowed", "%"),
    ("takeaways", "giveaways", True, False, "turnovers forced per 100 possessions", "turnovers committed per 100 possessions", ""),
    ("fta", "fta_allowed", True, False, "free-throw attempts per 100 shots", "free-throw attempts allowed per 100 shots", ""),
)
FOOTBALL_CLASHES = (
    ("sack_rate", "sacks_allowed", True, False, "sack rate", "sack rate allowed", "%"),
    ("pressure_rate", "pressures_allowed", True, False, "pressure rate", "pressure rate allowed", "%"),
    ("red_zone", "red_zone_allowed", True, False, "red-zone touchdown rate", "red-zone touchdown rate allowed", "%"),
    ("explosive", "explosive_allowed", True, False, "20+ yard plays per game", "20+ yard plays allowed per game", ""),
    ("takeaways", "giveaways", True, False, "takeaways per game", "giveaways per game", ""),
)


def _population(game, season, conditions, captured):
    ids = {_key(row[side]) for row in season for side in SIDES} - {""}
    report = conditions.get("league_population")
    if (isinstance(report, dict) and report.get("complete") is True and report.get("sport") == game["sport"]
            and number(report.get("season")) == number(game.get("season"))
            and _evidence_time(report, game, captured, timedelta(days=370))):
        expected = {str(team) for team in report.get("team_ids") or ()} - {""}
        return expected if len(expected) >= 20 and expected <= ids else set()
    expected = PRO_POPULATION.get(game["sport"], set())
    return expected if expected and expected <= ids else set()


def _rank(ratings, who, high):
    value = ratings[who]
    ahead = sum((other > value if high else other < value) and not _near(value, other) for other in ratings.values())
    equal = sum(_near(value, other) for other in ratings.values())
    return ahead + 1, equal


def _near(first, other):
    return abs(first - other) < 1e-9


def _rank_label(rank, tied, total):
    return f"{'tied ' if tied > 1 else ''}No. {rank} of {total}"


def _style(game, history, conditions, captured):
    year = number(game.get("season"))
    if year is None:
        return
    season = [row for row in history if number(row.get("season")) == year
              and str(row.get("season_type") or "").casefold() not in {"1", "preseason", "exhibition"}]
    population = _population(game, season, conditions, captured)
    if not all(_key(game[side]) in population for side in SIDES):
        return
    required = 4 if len(population) <= 40 else 6
    tier = 5 if len(population) <= 40 else 10
    football = game["sport"] in FOOTBALL
    metrics = FOOTBALL_CLASHES if football else BASKETBALL_CLASHES
    rules = SPORTS[game["sport"]]
    samples = defaultdict(lambda: defaultdict(list))
    for row in season:
        if not all(_key(row[side]) in population for side in SIDES):
            continue
        stats = {side: team_stats(row, side) for side in SIDES}
        for side in SIDES:
            own, other = stats[side], stats[_opposite(side)]
            values = _football_stats(own, other) if football else _basketball_stats(own, other, rules)
            team = _key(row[side])
            for label, value in values.items():
                if value is None:
                    continue
                samples[label, "overall"][team].append((row, value))
                if row.get("neutral") is False:
                    samples[label, side][team].append((row, value))

    rankings = {group: {team: mean(value for _, value in games) for team, games in groups.items()}
                for group, groups in samples.items() if all(len(groups.get(team, ())) >= required for team in population)}
    for first, second, high_first, high_second, first_label, second_label, unit in metrics:
        for side in SIDES:
            other_side = _opposite(side)
            first_id, second_id = _key(game[side]), _key(game[other_side])
            for mode in (("role", "overall") if game.get("neutral") is False else ("overall",)):
                keys = ((first, side), (second, other_side)) if mode == "role" else ((first, "overall"), (second, "overall"))
                left, right = (rankings.get(key) for key in keys)
                if left is None or right is None:
                    continue
                first_rank, first_tied = _rank(left, first_id, high_first)
                second_rank, second_tied = _rank(right, second_id, high_second)
                league_count = len(population)
                if first_rank + first_tied - 1 > tier or second_rank <= league_count - tier:
                    continue
                labels = (("on the road" if side == "away" else "at home"),
                          ("on the road" if other_side == "away" else "at home")) if mode == "role" else ("this season", "this season")
                first_value, second_value = left[first_id], right[second_id]
                left_effect = abs(first_value - mean(left.values())) / (pstdev(left.values()) or 1)
                right_effect = abs(second_value - mean(right.values())) / (pstdev(right.values()) or 1)
                first_rows, second_rows = samples[keys[0]][first_id], samples[keys[1]][second_id]
                yield {"category": "style", "key": f"{first}:{second}:{first_id}:{second_id}",
                       "text": (f"{game[side]['name']} are {_rank_label(first_rank, first_tied, league_count)} in {first_label} "
                                f"{labels[0]} ({first_value:.1f}{unit}). {game[other_side]['name']} are "
                                f"{_rank_label(second_rank, second_tied, league_count)} in {second_label} {labels[1]} ({second_value:.1f}{unit})."),
                       "rows": _unique(row for row, _ in first_rows + second_rows), "effect": min(left_effect, right_effect),
                       "detail": (f"Ranked among all {league_count} eligible teams with at least {required} measured games per team. "
                                  f"Matchup teams have {len(first_rows)} and {len(second_rows)} measured games. "
                                  "Rates are averaged game by game."),
                       "source": "Verified same-season team box scores"}
                break


def detect(game, history, conditions, captured):
    """Return observed anomalies supported by verified pregame and final-game evidence."""
    captured, start = _time(captured), _time(game.get("start"))
    if not captured or not start or captured >= start or game.get("sport") not in SPORTS:
        return
    history = sorted(_unique(row for row in history if row.get("id") and str(row["id"]) != str(game["id"])
                             and row.get("sport", game["sport"]) == game["sport"] and _same_window(game, row, captured)
                             and all(_key(row.get(side)) and (value := _points(row, side)) is not None and value >= 0
                                     for side in SIDES)),
                     key=lambda row: _time(row["start"]), reverse=True)
    conditions = conditions or {}
    yield from _players_context(game, history, conditions, captured)
    yield from _injury_ripple(game, history, conditions, captured)
    yield from _officials(game, history, conditions, captured)
    yield from _style(game, history, conditions, captured)
