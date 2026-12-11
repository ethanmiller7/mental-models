"""Select forecasts from the current official game-line and prop engines."""

from pipeline.models.joint_score import OFFICIAL_SCORE_VERSION
from pipeline.models.official_props import VERSION as OFFICIAL_PROP_VERSION

RESULT_MODEL_VERSIONS = {"game_lines": OFFICIAL_SCORE_VERSION, "player_props": OFFICIAL_PROP_VERSION}


def sides_use_model(market, version):
    sides = market.get("sides") or ()
    return bool(sides) and all((side.get("forecasts") or {}).get("model_version") == version for side in sides)


def current_official(frozen):
    if frozen["status"] != "FROZEN":
        return None
    game = frozen["game"]
    official_game = game.get("model_version") == OFFICIAL_SCORE_VERSION
    markets = []
    for market in game.get("markets", ()):
        category = market.get("category")
        version = RESULT_MODEL_VERSIONS.get(category)
        belongs = (official_game if category == "game_lines" else
                   game["sport"] in {"NBA", "NFL"} and market.get("model_version") == OFFICIAL_PROP_VERSION)
        if version and belongs and sides_use_model(market, version):
            markets.append(market)
    if not official_game and not markets:
        return None
    result = {**game, "markets": markets}
    if not official_game:
        for field in ("projection", "independent_projection", "model_version", "model_members", "model_revision"):
            result.pop(field, None)
    return {**frozen, "game": result}
