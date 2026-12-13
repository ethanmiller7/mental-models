"""Keep PropLine research receipts private and expose only matchup insights."""

from collections import defaultdict

from pipeline.ledger.large_gaps import _time
from pipeline.sources.sportsbook_splits import match_split_markets


SOURCE = "PropLine · DraftKings"
FIELD = "propline_private"
PRIMARY = {"moneyline": "home", "spread": "home", "total": "over"}
OTHER = {"home": "away", "over": "under"}


def read_private(game, vault):
    return (vault.open(game, game.get(FIELD)) or {}) if vault is not None and game.get(FIELD) else {}


def save_private(game, vault, board, candidate=None):
    payload = {"board": board, "candidate": candidate}
    game[FIELD] = vault.seal(game, payload, previous=game.get(FIELD))


def with_private_splits(entries, vault):
    for frozen, grades, final in entries:
        game = frozen["game"]
        private = read_private(game, vault)
        if private.get("board") and private.get("candidate"):
            game = {**game, "betting_splits": private["board"], "split_candidate": private["candidate"]}
            frozen = {**frozen, "game": game}
        yield frozen, grades, final


def split_insight(game, frozen_game, markets, vault):
    """Publish direction, provenance and time, without ticket or handle shares."""
    if game.get("status") != "upcoming":
        return None
    boards = [read_private(view, vault).get("board") for view in (game, frozen_game) if view]
    valid = [board for board in boards if board and board.get("source") == SOURCE
             and board.get("status") == "verified" and _time(board.get("as_of"))]
    if not valid:
        return None
    board = max(valid, key=lambda item: _time(item["as_of"]))
    by_family = defaultdict(list)
    for row in match_split_markets(board, markets)["markets"]:
        if row.get("kind") == "book" and row.get("provider_id") == "draftkings":
            by_family[row["family"]].append(row)
    markets = []
    for family, rows in by_family.items():
        if len(rows) != 1:
            continue
        row = rows[0]
        primary = PRIMARY[family]
        side = next(side for side in row["sides"] if side["key"] == primary)
        gap = side["handle"] - side["tickets"]
        direction = (primary if gap > 0 else OTHER[primary]) if abs(gap) >= .05 - 1e-12 else None
        markets.append({"family": family, "market_id": row["matched_market_id"], "match": row["match"],
                        "as_of": row["as_of"], "side": direction})
    return {"source": SOURCE, "as_of": board["as_of"], "markets": markets}
