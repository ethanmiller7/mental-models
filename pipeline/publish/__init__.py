"""Build a static dashboard and its public feeds from the forecast ledger."""

import math
import shutil
from collections import defaultdict
from datetime import date
from pathlib import Path

from pipeline.common import SPORTS, digest, json_bytes, read_json, write_json
from pipeline.ledger.journal import Journal, game_key, ledger_rows
from pipeline.ledger.metrics import health, model_winner_side, summary
from pipeline.ledger.paper import paper_rows, paper_summary
from pipeline.models.shadow import shadow_scorecard

SOURCE_SITE = Path(__file__).resolve().parents[2] / "site"
SCHEMA = 1
GAME_FIELDS = (
    "id", "sport", "start", "actual_start", "status", "projection", "visuals", "weather",
    "injuries", "injury_coverage", "nuggets", "captured_at", "observed_at", "freeze",
)
TEAM_FIELDS = ("id", "name", "abbr", "abbreviation", "logo", "logo_url")
MARKET_FIELDS = (
    "id", "slug", "url", "label", "family", "category", "player", "player_name", "main",
    "line", "home_line", "threshold", "rules", "settlement_rules", "description",
)
SIDE_FIELDS = ("id", "key", "label", "team_id", "line", "model", "face", "edge", "tier")
ROW_FIELDS = ("market", "family", "category", "contract", "player", "model", "face", "edge", "tier", "actual", "grade",
              "record_kind")
FREEZE_FIELDS = ("status", "cutoff", "captured_at")
ASSISTANT_GAME_FIELDS = ("id", "sport", "start", "actual_start", "status", "away", "home", "projection",
                         "captured_at", "observed_at", "freeze", "injuries", "injury_coverage", "details")
ASSISTANT_MARKET_FIELDS = ("id", "slug", "url", "label", "family", "category", "player", "player_name",
                           "main", "line", "home_line", "threshold", "sides")


def _fields(record, keys):
    return {key: record[key] for key in keys if record.get(key) is not None}


def _team(team):
    return _fields(team, TEAM_FIELDS) if isinstance(team, dict) else team


def _market(market):
    return dict(_fields(market, MARKET_FIELDS), sides=[_fields(side, SIDE_FIELDS) for side in market["sides"]])


def _game(game, frozen):
    if frozen and frozen["scheduled_start"] == game["start"]:
        prepared = {**frozen["game"], "status": game["status"], "freeze": _fields(frozen, FREEZE_FIELDS)}
        if game.get("actual_start"):
            prepared["actual_start"] = game["actual_start"]
        if frozen["status"] == "MISSED":
            for key in ("projection", "visuals", "captured_at"):
                prepared.pop(key, None)
    else:
        prepared = game
    markets = [market for market in prepared.get("markets", []) if market.get("main") is not False]
    published = dict(_fields(prepared, GAME_FIELDS), away=_team(prepared["away"]), home=_team(prepared["home"]),
                     markets=[_market(market) for market in markets])
    details = {}
    if (visuals := published.get("visuals")) and visuals.get("score_map"):
        details["score_map"] = visuals["score_map"]
        published["visuals"] = {key: value for key, value in visuals.items() if key != "score_map"}
    props = {str(market["id"]): data for market in markets
             if (data := _fields(market.get("prop_projection") or {}, ("expected", "history")))}
    if props:
        details["props"] = props
    return published, details


def _key(record):
    return record["sport"], str(record["game_id"])


def _week(value):
    year, week, _ = date.fromisoformat(value).isocalendar()
    return f"{year}-W{week:02}"


def _score_pair(score):
    return isinstance(score, dict) and all(
        isinstance(score.get(side), (float, int)) and math.isfinite(score[side]) for side in ("away", "home")
    )


def _score_projection(projection, actual):
    if not (_score_pair(projection) and _score_pair(actual)):
        return None
    return {"model_margin": projection["home"] - projection["away"],
            "model_total": projection["home"] + projection["away"],
            "actual_margin": actual["home"] - actual["away"], "actual_total": actual["home"] + actual["away"]}


def _winner_record_key(frozen, grades):
    if frozen["status"] != "FROZEN" or grades.get("verified_final") is not True:
        return None
    side = model_winner_side(frozen["game"].get("projection"))
    actual = grades.get("actual")
    if side is None or not _score_pair(actual):
        return None
    opponent = "away" if side == "home" else "home"
    margin = actual[side] - actual[opponent]
    return "wins" if margin > 0 else "losses" if margin < 0 else "pushes"


def _archive(journal, frozen_records):
    rows = []
    execution_rows = []
    shadow_entries = []
    forecasts = defaultdict(list)
    independent = defaultdict(list)
    archives = defaultdict(lambda: defaultdict(list))
    winner_records = defaultdict(lambda: {"wins": 0, "losses": 0, "pushes": 0})
    closing = {_key(row): row for row in journal.scan("closing")}
    for frozen in sorted(frozen_records, key=lambda row: (row["scheduled_start"], str(row["game_id"])), reverse=True):
        game = frozen["game"]
        sport = game["sport"]
        grades = journal.grades(game) or {}
        winner_key = _winner_record_key(frozen, grades)
        if winner_key:
            winner_records[sport][winner_key] += 1
        last_quote = closing.get(_key(frozen))
        game_rows = ledger_rows(frozen, grades, last_quote)
        rows.extend(game_rows)
        execution_rows.extend(paper_rows(frozen, grades, last_quote))
        if game.get("shadow"):
            shadow_entries.append((frozen, game_rows))
        for by_sport, key in ((forecasts, "projection"), (independent, "independent_projection")):
            projection = _score_projection(game.get(key), grades.get("actual"))
            if projection is not None:
                by_sport[sport].append(projection)
        entry = {"id": str(game["id"]), "start": frozen["scheduled_start"], "date": frozen["date"],
                 "away": _team(game["away"]), "home": _team(game["home"]),
                 "rows": [_fields(row, ROW_FIELDS) for row in game_rows]}
        archives[sport][_week(frozen["date"])].append(entry)

    metrics = health(rows, forecasts)
    for sport, audit in health([], independent).items():
        if sport in metrics:
            metrics[sport]["forecasts"]["independent"].update(
                {field: audit[field] for field in ("margin_mae", "total_mae", "score_sample")})
    return archives, {"schema": SCHEMA, "summary": summary(rows), "winner_records": winner_records, "health": metrics,
                      "shadow": shadow_scorecard(shadow_entries), "paper_execution": paper_summary(execution_rows)}


def _feed_files(state):
    journal = Journal(state)
    slate = read_json(state / "working" / "slate.json", {})
    frozen_records = list(journal.scan("frozen"))
    saved = {_key(frozen): frozen for frozen in frozen_records}
    games = []
    for game in sorted(slate.get("games", []), key=lambda row: (row["start"], row["sport"], str(row["id"]))):
        key = game["sport"], str(game["id"])
        published, details = _game(game, saved.get(key))
        if movement := journal.movement(game):
            details["movement"] = movement
        if details.get("score_map") and game["status"] == "final":
            final = journal.at("grades", game) or {}
            if final.get("verified_final") is True and _score_pair(final.get("actual")):
                details["final_score"] = final["actual"]
        if details:
            path = f"data/matchups/{game_key(game)}.json"
            bundle = {"schema": SCHEMA, "sport": game["sport"], "id": str(game["id"]), **details}
            version = digest(bundle)
            published["details"] = {"path": path, "version": version,
                                    "visuals": bool(details.get("score_map") or details.get("movement"))}
            yield path, {**bundle, "version": version}
        games.append(published)
        assistant_game = {**_fields(published, ASSISTANT_GAME_FIELDS),
                          "markets": [_fields(market, ASSISTANT_MARKET_FIELDS) for market in published["markets"]]}
        yield f"data/wayumsin/{game_key(game)}.json", {"schema": SCHEMA, "game": assistant_game,
                                                     "generatedAt": slate.get("generated_at")}
    yield "data/slate.json", {"schema": SCHEMA, "generated_at": slate.get("generated_at"), "games": games,
                              "sources": slate.get("sources", {})}
    archives, index = _archive(journal, frozen_records)
    index["archives"] = {sport: [] for sport in SPORTS}
    for sport in SPORTS:
        for week, archive_games in sorted(archives[sport].items(), reverse=True):
            path = f"data/results/{sport.lower()}/{week}.json"
            bundle = {"schema": SCHEMA, "sport": sport, "games": archive_games}
            yield path, bundle
            index["archives"][sport].append({"path": path, "version": digest(bundle),
                                              "entries": sum(len(game["rows"]) for game in archive_games)})
    yield "data/results.json", index


def _site_files():
    for path in sorted(SOURCE_SITE.rglob("*")):
        relative = path.relative_to(SOURCE_SITE)
        if path.is_symlink() or any(part.startswith(".") for part in relative.parts):
            raise ValueError(f"Unexpected static asset {relative}")
        if path.is_file():
            yield relative, path


def publish(state, site):
    state, site = Path(state).resolve(), Path(site).resolve()
    _check_destination(state, site)
    for relative, source in _site_files():
        target = site / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    for relative, data in _feed_files(state):
        target = site / relative
        write_json(target, data)


def _check_destination(state, site):
    if any(site == root or site in root.parents or root in site.parents for root in (SOURCE_SITE, state)):
        raise ValueError("Publish destination must be separate from the state and static source directories")
    if any(path.is_symlink() for path in site.rglob("*")):
        raise ValueError("Publish destination contains a symbolic link")


def validate(state, site):
    state, site = Path(state).resolve(), Path(site).resolve()
    _check_destination(state, site)
    assets = ((relative, source.read_bytes()) for relative, source in _site_files())
    feeds = ((relative, json_bytes(data)) for relative, data in _feed_files(state))
    expected = set()
    for files in (assets, feeds):
        for relative, content in files:
            path = site / relative
            if not path.is_file() or path.read_bytes() != content:
                raise ValueError(f"Missing or invalid published file {relative}")
            expected.add(path)
    actual = {path for path in site.rglob("*") if path.is_file()}
    required = {site / name for name in ("index.html", "assets/site.css", "assets/favicon.svg", "js/app.mjs")}
    if actual != expected or not required <= actual:
        raise ValueError("Published site has missing or unexpected files")
