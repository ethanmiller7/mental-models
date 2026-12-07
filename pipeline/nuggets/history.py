"""Deterministic historical notes. This package never feeds the model."""

from collections import defaultdict
from datetime import timedelta
import re

from pipeline.common import day, instant, stamp
from pipeline.models.ratings import number
from pipeline.models.settings import SPORTS


def team_id(team):
    return str(team.get("id") or team.get("name") or "")


def result(game, team):
    score = game.get("score") or {}
    home, away = score.get("home"), score.get("away")
    if home is None or away is None:
        return None
    if team_id(game["home"]) == team:
        return (home > away) - (home < away)
    if team_id(game["away"]) == team:
        return (away > home) - (away < home)
    return None


def venue(game):
    value = game.get("venue") or {}
    if isinstance(value, dict):
        return str(value.get("id") or value.get("name") or "")
    return str(value)


def teams(game):
    return {team_id(game["home"]), team_id(game["away"])}


def weather(game):
    return game.get("weather") or (game.get("conditions") or {}).get("weather") or {}


def high_wind(game):
    source = weather(game)
    outdoor = source.get("outdoor") is True or str(source.get("roof")).lower() in {"outdoors", "open", "outdoor"}
    return outdoor and (number(source.get("wind_mph")) or 0) >= 15


def _player(row, player_id):
    return next((value for value in row.get("players", ()) if str(value.get("id")) == str(player_id)), {})


def _shot_volume(player):
    stats = player.get("stats") or {}
    minutes = number(stats.get("minutes"))
    attempts = number(stats.get("field_goals_attempted"))
    if minutes is None or minutes < 15 or attempts is None:
        return None
    return attempts * 36 / minutes


def _teammate_shots(rows, team, injuries, add):
    for injury in injuries:
        if str(injury.get("team_id")) != team or injury.get("play_probability") != 0 or not injury.get("id"):
            continue
        unavailable, active = [], []
        for row in rows:
            prior = _player(row, injury["id"])
            if prior.get("participated") is False:
                unavailable.append(row)
            elif prior.get("participated") is True:
                active.append(row)
        if len(unavailable) < 5 or len(active) < 10:
            continue
        candidates = {str(player["id"]): player for row in rows[:5] for player in row.get("players", ())
                      if player.get("id") and str(player.get("team_id")) == team
                      and str(player["id"]) != str(injury["id"]) and player.get("name")}
        for player_id, player in candidates.items():
            no_player = [(row, _shot_volume(_player(row, player_id))) for row in unavailable]
            with_player = [(row, _shot_volume(_player(row, player_id))) for row in active]
            absent = [(row, rate) for row, rate in no_player if rate is not None][:20]
            present = [(row, rate) for row, rate in with_player if rate is not None][:35]
            if len(absent) < 5 or len(present) < 10:
                continue
            low = sum(rate for _, rate in present) / len(present)
            high = sum(rate for _, rate in absent) / len(absent)
            if high - low < 3 or high < low * 1.25:
                continue
            sample = sorted([row for row, _ in absent + present], key=lambda row: row["start"], reverse=True)
            add(sample, f"{player['name']} averaged {high - low:.1f} more shots per 36 minutes "
                f"with {injury['name']} out.",
                70 + min(12, round(high - low)), "Archived player box scores")


def _past_finals(game, history, cutoff):
    sport = game["sport"]
    buffer = timedelta(hours=SPORTS[sport].final_buffer_hours)
    unique = {}
    for row in history:
        identifier = str(row.get("id") or "")
        if (not identifier or identifier == str(game["id"]) or row.get("sport", sport) != sport
                or row.get("status") != "final"):
            continue
        score = row.get("score") or {}
        if any(type(score.get(side)) not in (int, float) or number(score[side]) is None
               or score[side] < 0 for side in ("away", "home")):
            continue
        try:
            start = instant(row["start"])
            final_at = instant(row["final_at"]) if row.get("final_at") else start + buffer
            observed_at = instant(row["observed_at"]) if row.get("observed_at") else final_at
        except (KeyError, ValueError):
            continue
        ready = max(final_at, observed_at)
        if start >= cutoff or final_at < start or ready > cutoff:
            continue
        if identifier not in unique or ready > unique[identifier][1]:
            unique[identifier] = (start, ready, row)
    return [row for _, _, row in sorted(unique.values(), key=lambda entry: entry[0], reverse=True)]


def _recent_form(game, previous, cutoff, add):
    recent = [row for row in previous if instant(row["start"]) >= cutoff - timedelta(days=90)]
    candidates = []
    for team in (game["away"], game["home"]):
        who = team_id(team)
        rows = [row for row in recent if who in teams(row)][:5]
        if len(rows) < 3:
            continue
        outcomes = [result(row, who) for row in rows]
        record = f"{outcomes.count(1)}–{outcomes.count(-1)}"
        if ties := outcomes.count(0):
            record += f"–{ties}"
        margin = sum((row["score"]["home"] - row["score"]["away"])
                     * (1 if team_id(row["home"]) == who else -1) for row in rows) / len(rows)
        text = f"{team['name']} went {record} over the last {len(rows)} recorded games"
        if margin:
            text += f", with an average scoring margin of {margin:+.1f} points"
        candidates.append((rows, text, abs(margin)))
    if candidates:
        rows, text, _ = max(candidates, key=lambda candidate: (len(candidate[0]), candidate[2]))
        add(rows, f"{text}.", 30)


def _pregame_records(game, cutoff):
    source = game.get("source")
    if not source or game.get("status") != "upcoming" or cutoff >= instant(game["start"]):
        return []
    away, home = game["away"], game["home"]
    records = [team.get("record") for team in (away, home)]
    if any(not isinstance(record, str) or not re.fullmatch(r"[0-9]+-[0-9]+(?:-[0-9]+)?", record)
           for record in records) or not any(int(part) for record in records for part in record.split("-")):
        return []
    away_record, home_record = (record.replace("-", "–") for record in records)
    return [{"text": f"{away['name']} and {home['name']} enter with records of {away_record} and {home_record}.",
             "rank": 20, "source": source, "as_of": stamp(cutoff)}]


def build_nuggets(game, history, conditions, as_of):
    current = teams(game)
    cutoff = min(instant(as_of), instant(game["start"]))
    previous = _past_finals(game, history, cutoff)
    notes = []

    def add(rows, text, rank, source="Historical final scores"):
        if rows:
            notes.append({"text": text, "n": len(rows), "from": str(day(rows[-1]["start"])),
                          "to": str(day(rows[0]["start"])), "rank": rank, "source": source})

    def streak(rows, who, name, context):
        if not rows:
            return
        last = result(rows[0], who)
        if last in {0, None}:
            return
        run = []
        for row in rows:
            if result(row, who) != last:
                break
            run.append(row)
        if len(run) >= 4:
            word = "won" if last > 0 else "lost"
            add(run, f"{name} {word} {len(run)} straight meetings{context}.",
                70 + min(15, len(run)))

    head_to_head = [row for row in previous if teams(row) == current]
    venue_head = [row for row in head_to_head if venue(game) and venue(row) == venue(game)]
    for candidate in (game["away"], game["home"]):
        who = team_id(candidate)
        name = candidate["name"]
        if who == team_id(game["away"]):
            streak(head_to_head, who, name, "")
        if venue_head and len(venue_head) < len(head_to_head):
            streak(venue_head, who, name, " at this venue")
        team_games = [row for row in previous if who in teams(row)]
        if not team_games:
            continue
        idle = (day(game["start"]) - day(team_games[0]["start"])).days
        if idle <= 1:
            rest_rows = []
            for earlier, next_earlier in zip(team_games, team_games[1:]):
                gap = (day(earlier["start"]) - day(next_earlier["start"])).days
                if (gap == idle and team_id(earlier["away"]) == who
                        and venue(earlier) and venue(next_earlier)
                        and venue(earlier) != venue(next_earlier)):
                    rest_rows.append(earlier)
            if team_id(game["away"]) == who and venue(game) != venue(team_games[0]):
                rest = "after playing the day before" if idle == 1 else "after playing earlier the same day"
                split(rest_rows[:20], who, name, f"on the road {rest} at a different venue", add, 55)
        if game.get("neutral"):
            neutral = [row for row in team_games if row.get("neutral")][:16]
            split(neutral, who, name, "at neutral venues", add, 49)
        if high_wind(conditions):
            in_wind = [row for row in team_games if high_wind(row)][:20]
            split(in_wind, who, name, "outdoors in winds of 15 mph or more", add, 65)
            wind_road = [row for row in in_wind if team_id(row["away"]) == who and not row.get("neutral")]
            if team_id(game["away"]) == who and not game.get("neutral"):
                split(wind_road, who, name, "on the road in winds of 15 mph or more", add, 75)
        if game["sport"] == "NBA":
            _teammate_shots(team_games, who, conditions.get("injuries") or (), add)

    if head_to_head:
        narrow = [row for row in head_to_head[:12]
                  if abs(row["score"]["home"] - row["score"]["away"]) <=
                  (3 if game["sport"] in {"NFL", "CFB"} else 5)]
        if len(narrow) >= 5 and len(narrow) / len(head_to_head[:12]) >= .75:
            threshold = 3 if game["sport"] in {"NFL", "CFB"} else 5
            sample = head_to_head[:12]
            add(sample, f"{len(narrow)} of the last {len(sample)} meetings finished within {threshold} points.",
                61)
    if not notes:
        _recent_form(game, previous, cutoff, add)
    if not notes:
        return _pregame_records(game, cutoff)
    output, seen = [], set()
    for note in sorted(notes, key=lambda item: (-item["rank"], -item["n"], item["text"])):
        if note["text"] not in seen:
            output.append(note)
            seen.add(note["text"])
    return output[:6]


def split(rows, team, name, context, add, rank):
    counts = defaultdict(int)
    for row in rows:
        counts[result(row, team)] += 1
    sample = counts[1] + counts[-1] + counts[0]
    if sample >= 5 and max(counts[1], counts[-1]) / sample >= .8:
        ties = f"–{counts[0]}" if counts[0] else ""
        add(rows, f"{name} is {counts[1]}–{counts[-1]}{ties} {context} in the games tracked.",
            rank + round(10 * max(counts[1], counts[-1]) / sample))
