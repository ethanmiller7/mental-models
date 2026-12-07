from pipeline.publish import RESULT_MODEL_VERSIONS


def official_game(game):
    markets = []
    for market in game["markets"]:
        version = RESULT_MODEL_VERSIONS.get(market["category"])
        if version is None:
            markets.append(market)
            continue
        sides = [{**side, "forecasts": {**side.get("forecasts", {}), "model_version": version}}
                 for side in market["sides"]]
        markets.append({**market, "model_version": version, "sides": sides})
    return {**game, "model_version": RESULT_MODEL_VERSIONS["game_lines"], "markets": markets}
