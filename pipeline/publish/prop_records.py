"""Summarize frozen result records by market, tier, and forecast signal."""

from json import dumps
from math import inf

from pipeline.common import SPORTS
from pipeline.ledger.metrics import GRADE_KEYS, TIERS
from pipeline.sources.polymarket import PROP_TYPES


RESULT_TIERS = (*TIERS, "UNRATED")
SKIP_KEYS = {"good_skip": "good_skips", "would_have_hit": "would_have_hit"}
COUNT_KEYS = (*GRADE_KEYS.values(), "pending", *SKIP_KEYS.values())
SIGNALS = ("caution", "negative_edge_favorite", "positive_edge_underdog")
TOUCHDOWN_SCORER_FAMILIES = {"first_td", "team_first_td", "touchdowns_scored"}
MAIN_PROP_PRICE_LIMIT = .90


def _record():
    return {
        "total": dict.fromkeys(COUNT_KEYS, 0),
        "by_tier": {tier: dict.fromkeys(COUNT_KEYS, 0) for tier in RESULT_TIERS},
        "archive_paths_by_tier": {tier: set() for tier in RESULT_TIERS},
    }


def _group(families):
    return {**_record(), "stats": {family: _record() for family in families}}


def _prop_group(families):
    families = set(families)
    return {**_group(families), "main": _group(families - TOUCHDOWN_SCORER_FAMILIES)}


def _tier(row):
    tier = str(row.get("tier")).upper().replace("_", " ").strip()
    return tier if tier in TIERS else "UNRATED"


def _prop_family(row):
    category = str(row.get("category") or "").lower()
    if row["sport"] in PROP_TYPES and ("prop" in category or "player" in category or row.get("player")):
        return str(row.get("family") or "other").lower()
    return None


def _count(record, tier, row, archive_path):
    outcome = str(row.get("grade")).upper()
    grade = None if outcome == "NO FORECAST" else GRADE_KEYS.get(outcome, "pending")
    skip = SKIP_KEYS.get(row.get("skip_outcome"))
    for bucket in (record["total"], record["by_tier"][tier]):
        if grade:
            bucket[grade] += 1
        if skip:
            bucket[skip] += 1
    record["archive_paths_by_tier"][tier].add(archive_path)


def _count_group(group, family, tier, row, archive_path):
    _count(group, tier, row, archive_path)
    _count(group["stats"][family], tier, row, archive_path)


def _count_prop_group(group, family, tier, row, archive_path):
    _count_group(group, family, tier, row, archive_path)
    price = row.get("face")
    # Keep in step with inMainPropRecord in site/js/results.mjs.
    if family not in TOUCHDOWN_SCORER_FAMILIES and type(price) in (int, float) and 0 < price < MAIN_PROP_PRICE_LIMIT:
        main = group["main"]
        if family not in main["stats"]:
            main["stats"][family] = _record()
        _count_group(main, family, tier, row, archive_path)


def _publish_paths(record):
    paths = record["archive_paths_by_tier"]
    record["archive_paths"] = sorted(set().union(*paths.values()), reverse=True)
    record["archive_paths_by_tier"] = {tier: sorted(paths[tier], reverse=True) for tier in RESULT_TIERS}


def _publish_group(group):
    _publish_paths(group)
    group["tiers"] = list(RESULT_TIERS)
    stats = []
    for family, stat in sorted(group["stats"].items()):
        _publish_paths(stat)
        stats.append({"family": family, **stat})
    group["stats"] = stats
    if "main" in group:
        group["main"] = _publish_group(group["main"])
    return group


def prop_records(archived_rows):
    records = {sport: _prop_group(types.values()) for sport, types in PROP_TYPES.items()}
    markets = {}
    for archive_path, rows in archived_rows:
        for row in rows:
            sport = row["sport"]
            family = _prop_family(row)
            if family is None:
                continue
            stats = records[sport]["stats"]
            if family not in stats:
                stats[family] = _record()
            model = row.get("model")
            if type(model) not in (int, float) or not 0 <= model <= 1:
                continue
            if row.get("market_id") is not None:
                identity = (str(row["market_id"]),)
            else:
                player = row.get("player")
                if isinstance(player, dict) and player.get("name") is not None:
                    player = player["name"]
                identity = (dumps(player, separators=(",", ":")), family, row.get("market"))
            key = (sport, str(row["game_id"]), *identity)
            previous = markets.get(key)
            # Keep in step with preferredProps in site/js/results.mjs.
            if previous is None or model > previous[0]["model"]:
                markets[key] = (row, family, archive_path, False)
            elif model == previous[0]["model"] and row.get("contract") != previous[0].get("contract"):
                markets[key] = (*previous[:3], True)

    for row, family, archive_path, tied in markets.values():
        if tied:
            continue
        _count_prop_group(records[row["sport"]], family, _tier(row), row, archive_path)

    return {sport: _publish_group(record) for sport, record in records.items()}


def _signals(row, tier):
    model = row.get("model")
    if type(model) not in (float, int) or not 0 <= model <= 1:
        return
    if tier == "CAUTION":
        yield "caution"
    edge = row.get("edge")
    if type(edge) not in (float, int) or not -inf < edge < inf:
        return
    if model > .5 and edge < 0:
        yield "negative_edge_favorite"
    elif model < .5 and edge > 0:
        yield "positive_edge_underdog"


def game_line_and_signal_records(archived_rows, line_families):
    lines = {sport: _group(line_families) for sport in SPORTS}
    signals = {sport: {"lines": {signal: _group(line_families) for signal in SIGNALS}} for sport in SPORTS}
    for sport, types in PROP_TYPES.items():
        signals[sport]["props"] = {signal: _prop_group(types.values()) for signal in SIGNALS}

    for archive_path, rows in archived_rows:
        for row in rows:
            sport = row["sport"]
            family = _prop_family(row)
            is_prop = family is not None
            if is_prop:
                groups = signals[sport]["props"]
                for group in groups.values():
                    if family not in group["stats"]:
                        group["stats"][family] = _record()
            elif row.get("main_line"):
                family = row["family"]
                groups = signals[sport]["lines"]
            else:
                continue
            tier = _tier(row)
            if row.get("main_line") and row.get("line_track"):
                _count_group(lines[sport], family, tier, row, archive_path)
            for signal in _signals(row, tier):
                if is_prop:
                    _count_prop_group(groups[signal], family, tier, row, archive_path)
                else:
                    _count_group(groups[signal], family, tier, row, archive_path)

    return {sport: _publish_group(record) for sport, record in lines.items()}, {
        sport: {mode: {signal: _publish_group(record) for signal, record in groups.items()}
                for mode, groups in modes.items()}
        for sport, modes in signals.items()
    }
