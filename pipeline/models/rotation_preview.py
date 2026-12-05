"""NBA rotation projections for individually reported player absences."""

from collections import defaultdict
from datetime import timedelta
from math import floor, fsum

from pipeline.common import stamp

from .prop_shadow import _known, _nba_roles, _player_key
from .props import _clamp, _data_candidates, _history, _rotation_minutes, _team_fields, _team_side, box_value, number, timestamp

REGULATION = 48
TEAM_MINUTES = REGULATION * 5
MAX_SCENARIOS_PER_TEAM = 2
MIN_ROTATION_PLAYERS = 7
MAX_REPORT_AGE = timedelta(hours=27)
RECENT_HISTORY = timedelta(days=45)
STATUS_PLAY = {"active": 1, "available": 1, "probable": .9, "questionable": .55,
               "game time decision": .5, "doubtful": .15, "out": 0, "inactive": 0,
               "suspended": 0, "suspension": 0, "injured reserve": 0}
HEALTHY = {"active", "available"}


def _status(report):
    return " ".join(str(report.get("status") or "").casefold().replace("-", " ").split())


def _verified_reports(conditions, teams, captured):
    for report in conditions.get("injuries") or ():
        side = _team_side(report.get("team_id"), teams)
        seen = _known(report, captured)
        published = timestamp(report.get("published_at") or report.get("reported_at")) or seen
        if side and published and seen and captured - published <= MAX_REPORT_AGE and _status(report) in STATUS_PLAY:
            yield side, seen, report


def _match_reports(verified, models):
    by_name, by_id = defaultdict(list), defaultdict(list)
    for key, model in models.items():
        player_id, name = _player_key(model["latest"])
        side = model["side"]
        if player_id and name:
            by_id[side, player_id].append(key)
            by_name[side, name].append(key)
    matched = {}
    for side, seen, report in sorted(verified, key=lambda row: row[1], reverse=True):
        player_id, name = _player_key(report)
        options = by_id[side, player_id] if player_id else by_name[side, name]
        if len(options) == 1:
            matched.setdefault(options[0], (seen, report))
    return matched


def _availability(report):
    if not report:
        return 1.0
    status = _status(report)
    default = STATUS_PLAY[status]
    if default == 0 or status in HEALTHY:
        return float(default)
    play = number(report.get("play_probability"))
    play = default if play is None else _clamp(play, 0, 1)
    limited = _clamp(number(report.get("limited_probability")) or 0, 0, play)
    return play - .42 * limited


def _shot_rate(templates):
    boxes = [(box_value(row, "minutes"), box_value(row, "field_goals_attempted")) for row in templates]
    known = [(minutes, shots) for minutes, shots in boxes if minutes and shots is not None and 0 <= shots <= 1.75 * minutes]
    minutes = fsum(value for value, _ in known)
    if len(known) < 3 or minutes < 30:
        return None
    return fsum(shots for _, shots in known) / minutes


def _rounded_minutes(minutes):
    tenths = {key: floor(value * 10) for key, value in minutes.items()}
    remainder = TEAM_MINUTES * 10 - sum(tenths.values())
    by_fraction = sorted(minutes, key=lambda key: (-(minutes[key] * 10 - tenths[key]), key))
    for key in by_fraction[:remainder]:
        tenths[key] += 1
    return {key: value / 10 for key, value in tenths.items()}


def _scenario_minutes(side, roster, roles, focus):
    baseline = {**roster, focus: roles[focus]["minutes"]}
    available = {key: value for key, value in baseline.items() if value > 0}
    replacements = {key: value for key, value in available.items() if key != focus}
    if (len(replacements) < MIN_ROTATION_PLAYERS or fsum(available.values()) < 195
            or fsum(replacements.values()) < 175):
        return None

    teams = dict.fromkeys(available, side)
    complete = {"away": True, "home": True}
    plays = _rotation_minutes(available, teams, complete, REGULATION)
    sits = {key: value for key, value in plays.items() if key != focus}
    room = {key: min(6, REGULATION - value) for key, value in sits.items()
            if roles[focus]["position_group"] and roles[key]["position_group"] == roles[focus]["position_group"]}
    capacity = fsum(room.values())
    if capacity:
        fill = min(1, .65 * plays[focus] / capacity)
        for key, value in room.items():
            sits[key] += fill * value
    _rotation_minutes(sits, teams, complete, REGULATION)
    return _rounded_minutes(plays), _rounded_minutes({**sits, focus: 0})


def _player_output(plays, sits, models, roles):
    rows = []
    for key, minutes in plays.items():
        rate = _shot_rate(roles[key]["templates"])
        player = models[key]["latest"]
        rows.append({"player_id": str(player["id"]), "name": player["name"],
                     "plays": {"minutes": minutes, "shots": round(minutes * rate, 1) if rate is not None else None},
                     "sits": {"minutes": sits[key], "shots": round(sits[key] * rate, 1) if rate is not None else None}})
    return sorted(rows, key=lambda row: (-(row["sits"]["minutes"] - row["plays"]["minutes"]), row["name"]))


def forecast_rotation_preview(game, conditions, history, captured):
    """Project plays/sits rotation minutes from evidence available at capture."""
    start, captured = timestamp(game.get("start")), timestamp(captured)
    if game.get("sport") != "NBA" or not start or not captured or captured >= start:
        return None
    conditions = conditions or {}
    teams = _team_fields(game)
    verified = list(_verified_reports(conditions, teams, captured))
    if not any(_status(report) not in HEALTHY for _, _, report in verified):
        return None

    relevant = [record for record in history or () if (played := timestamp(record.get("start", record.get("date"))))
                and captured - RECENT_HISTORY <= played < captured]
    player_history, _, _ = _history(game, relevant, "NBA", captured)
    models, _ = _data_candidates(game, [], player_history, teams, {}, "NBA")
    models = {key: model for key, model in models.items() if all(_player_key(model["latest"]))}
    reports = _match_reports(verified, models)
    roles = _nba_roles(game, models, conditions, teams, captured)
    scenarios = []
    for side in ("away", "home"):
        roster = {key: role["minutes"] * _availability(reports.get(key, (None, None))[1]) for key, role in roles.items()
                  if models[key]["side"] == side}
        targets = [key for key in roster if key in reports and roles[key]["role"] == "starter"
                   and roles[key]["minutes"] >= 18 and _status(reports[key][1]) not in HEALTHY]
        count = 0
        for key in sorted(targets, key=lambda key: (-roles[key]["minutes"], key)):
            outcomes = _scenario_minutes(side, roster, roles, key)
            if outcomes is None:
                continue
            seen, report = reports[key]
            player = models[key]["latest"]
            scenarios.append({"player_id": str(player["id"]), "player": player["name"], "team": side,
                              "availability": report["status"], "observed_at": stamp(seen), "source": report["source"],
                              "players": _player_output(*outcomes, models, roles)})
            count += 1
            if count == MAX_SCENARIOS_PER_TEAM:
                break
    return {"scenarios": scenarios} if scenarios else None
