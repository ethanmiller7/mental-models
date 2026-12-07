"""Keep already-published pregame cards on retained matchup pages."""

import argparse
from datetime import datetime
import json
from pathlib import Path
import sys

from pipeline.common import SPORTS, instant, read_json, write_json

SCHEMA = 1
PRESENTATION_PATH = Path("working", "broadcast_nuggets.json")
CARD_STATUSES = {"ready", "partial", "insufficient_history"}
CATEGORIES = {"venue", "coach", "weather", "compound", "player", "injury", "schedule", "script", "ref", "style"}
CARD_FIELDS = ("category", "text", "n", "seasons", "source", "from", "to", "detail")


def _timestamp(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return instant(parsed) if parsed.tzinfo else None
    except (ValueError, OverflowError):
        return None


def _identifier(value):
    return str(value) if type(value) in {int, str} and str(value).strip() else None


def _identity(game):
    sport, identifier = game.get("sport"), _identifier(game.get("id"))
    away, home = game.get("away"), game.get("home")
    if sport not in SPORTS or not identifier or not isinstance(away, dict) or not isinstance(home, dict):
        return None
    teams = [_identifier(away.get("id")), _identifier(home.get("id"))]
    start = game.get("start")
    if None in teams or teams[0] == teams[1] or not _timestamp(start):
        return None
    return f"{sport}/{identifier}", teams, start


def _pregame_at(game, as_of):
    scheduled = _timestamp(game.get("start"))
    actual = _timestamp(game.get("actual_start"))
    captured = _timestamp(as_of)
    if not scheduled or not captured or (game.get("actual_start") and not actual):
        return None
    return captured if captured < min(scheduled, actual or scheduled) else None


def _cards(value):
    if not isinstance(value, list) or not 1 <= len(value) <= 6:
        return None
    cleaned = []
    for card in value:
        if (not isinstance(card, dict) or not isinstance(card.get("category"), str)
                or card["category"] not in CATEGORIES or type(card.get("n")) is not int or card["n"] <= 0
                or any(not isinstance(card.get(key), str) or not card[key].strip()
                       for key in ("text", "seasons", "source"))):
            return None
        cleaned.append({key: card[key] for key in CARD_FIELDS if key == "n" or isinstance(card.get(key), str)})
    return cleaned


def load_nuggets(state):
    """Load the optional presentation cache independently of forecast state."""
    try:
        stored = read_json(Path(state) / PRESENTATION_PATH, {})
    except (OSError, ValueError):
        return {}
    if isinstance(stored, dict) and stored.get("schema") == SCHEMA and isinstance(stored.get("games"), dict):
        return stored["games"]
    return {}


def saved_nuggets(game, saved):
    """Return only cards for the exact matchup recorded before its start."""
    identity = _identity(game)
    if not identity:
        return None
    key, teams, start = identity
    snapshot = saved.get(key)
    if (not isinstance(snapshot, dict) or snapshot.get("team_ids") != teams or snapshot.get("start") != start
            or not _pregame_at(game, snapshot.get("nugget_as_of"))):
        return None
    cards = _cards(snapshot.get("nuggets"))
    status = snapshot.get("nugget_status")
    if not cards or not isinstance(status, str) or status not in CARD_STATUSES:
        return None
    return {"nuggets": cards, "nugget_as_of": snapshot["nugget_as_of"], "nugget_status": status}


def remember_nuggets(state, slate):
    """Checkpoint a successfully published slate without editing model receipts."""
    if not isinstance(slate, dict) or slate.get("schema") != SCHEMA or not isinstance(slate.get("games"), list):
        raise ValueError("Expected a published slate with schema 1 and a games list")
    old = load_nuggets(state)
    retained = {}
    for game in slate["games"]:
        identity = _identity(game) if isinstance(game, dict) else None
        if not identity:
            continue
        key, teams, start = identity
        snapshot = saved_nuggets(game, old)
        as_of = game.get("nugget_as_of")
        captured = _pregame_at(game, as_of)
        status = game.get("nugget_status")
        if (game.get("status") == "upcoming" and captured
                and (not snapshot or captured >= _timestamp(snapshot["nugget_as_of"]))):
            if status == "none" and game.get("nuggets") == []:
                snapshot = None
            elif isinstance(status, str) and status in CARD_STATUSES and (cards := _cards(game.get("nuggets"))):
                snapshot = {"nuggets": cards, "nugget_as_of": as_of, "nugget_status": status}
        if snapshot:
            retained[key] = {"start": start, "team_ids": teams, **snapshot}
    write_json(Path(state) / PRESENTATION_PATH, {"schema": SCHEMA, "games": retained})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    args = parser.parse_args()
    try:
        slate = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        remember_nuggets(args.state, slate)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
