"""Count the preferred frozen contract for every archived player prop market."""

from json import dumps

from pipeline.ledger.metrics import GRADE_KEYS, TIERS
from pipeline.sources.polymarket import PROP_TYPES


PROP_TIERS = (*TIERS, "UNRATED")
SKIP_KEYS = {"good_skip": "good_skips", "would_have_hit": "would_have_hit"}
COUNT_KEYS = (*GRADE_KEYS.values(), "pending", *SKIP_KEYS.values())


def _record():
    return {
        "total": dict.fromkeys(COUNT_KEYS, 0),
        "by_tier": {tier: dict.fromkeys(COUNT_KEYS, 0) for tier in PROP_TIERS},
        "archive_paths_by_tier": {tier: set() for tier in PROP_TIERS},
    }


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


def _publish_paths(record):
    paths = record["archive_paths_by_tier"]
    record["archive_paths"] = sorted(set().union(*paths.values()), reverse=True)
    record["archive_paths_by_tier"] = {tier: sorted(paths[tier], reverse=True) for tier in PROP_TIERS}


def prop_records(archived_rows):
    records = {sport: _record() for sport in PROP_TYPES}
    stats = {sport: {family: _record() for family in sorted(set(types.values()))}
             for sport, types in PROP_TYPES.items()}
    markets = {}
    for archive_path, rows in archived_rows:
        for row in rows:
            sport = row["sport"]
            category = str(row.get("category") or "").lower()
            if sport not in records or not ("prop" in category or "player" in category or row.get("player")):
                continue
            family = str(row.get("family") or "other").lower()
            if family not in stats[sport]:
                stats[sport][family] = _record()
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
        sport = row["sport"]
        tier = str(row.get("tier")).upper().replace("_", " ").strip()
        if tier not in TIERS:
            tier = "UNRATED"
        _count(records[sport], tier, row, archive_path)
        _count(stats[sport][family], tier, row, archive_path)

    for sport, record in records.items():
        _publish_paths(record)
        record["tiers"] = list(PROP_TIERS)
        record["stats"] = []
        for family, stat in sorted(stats[sport].items()):
            _publish_paths(stat)
            record["stats"].append({"family": family, **stat})
    return records
