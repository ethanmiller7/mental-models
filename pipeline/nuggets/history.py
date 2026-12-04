"""Deterministic historical notes. This package never feeds the model."""

from collections import defaultdict

from pipeline.common import day, instant
from pipeline.models.ratings import number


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
            add(sample, f"{player['name']} took {high:.1f} shots per 36 minutes in {len(absent)} games "
                f"{injury['name']} sat out, compared with {low:.1f} in {len(present)} games they played together.",
                70 + min(12, round(high - low)), "Archived player box scores")


def build_nuggets(game, history, conditions, as_of):
    current = teams(game)
    cutoff = instant(as_of)
    previous = sorted((row for row in history
                       if row.get("start") and row.get("id") != game["id"]
                       and instant(row.get("observed_at") or row.get("final_at") or row["start"]) < cutoff
                       and row.get("status") == "final"
                       and (row.get("score") or {}).get("home") is not None),
                      key=lambda row: row["start"], reverse=True)
    notes = []

    def add(rows, text, rank, source="Historical final scores"):
        if rows:
            notes.append({"text": text, "n": len(rows), "from": str(day(rows[-1]["start"])),
                          "to": str(day(rows[0]["start"])), "rank": rank, "source": source})

    def streak(rows, who, label):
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
            add(run, f"{label} has {word} {len(run)} straight in this spot.",
                70 + min(15, len(run)))

    head_to_head = [row for row in previous if teams(row) == current]
    venue_head = [row for row in head_to_head if venue(game) and venue(row) == venue(game)]
    for candidate in (game["away"], game["home"]):
        who = team_id(candidate)
        name = candidate["name"]
        if who == team_id(game["away"]):
            streak(head_to_head, who, f"{name} in this matchup")
        if venue_head and len(venue_head) < len(head_to_head):
            streak(venue_head, who, f"{name} against this opponent at this venue")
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
                split(rest_rows[:20], who, f"{name} on {idle} calendar day{'s' if idle != 1 else ''} of turnaround after traveling", add, 55)
        if game.get("neutral"):
            neutral = [row for row in team_games if row.get("neutral")][:16]
            split(neutral, who, f"{name} at neutral venues", add, 49)
        if high_wind(conditions):
            in_wind = [row for row in team_games if high_wind(row)][:20]
            split(in_wind, who, f"{name} outdoors in at least 15 mph wind", add, 65)
            wind_road = [row for row in in_wind if team_id(row["away"]) == who and not row.get("neutral")]
            if team_id(game["away"]) == who and not game.get("neutral"):
                split(wind_road, who, f"{name} as a visitor in at least 15 mph wind", add, 75)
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
    output, seen = [], set()
    for note in sorted(notes, key=lambda item: (-item["rank"], -item["n"], item["text"])):
        if note["text"] not in seen:
            output.append(note)
            seen.add(note["text"])
    return output[:6]


def split(rows, team, context, add, rank):
    counts = defaultdict(int)
    for row in rows:
        counts[result(row, team)] += 1
    sample = counts[1] + counts[-1] + counts[0]
    if sample >= 5 and max(counts[1], counts[-1]) / sample >= .8:
        ties = f"–{counts[0]}" if counts[0] else ""
        add(rows, f"{context} has gone {counts[1]}–{counts[-1]}{ties} in its last {sample} games in this spot.",
            rank + round(10 * max(counts[1], counts[-1]) / sample))
