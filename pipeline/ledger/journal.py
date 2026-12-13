"""Prospective snapshots and append-only game records."""

import re
from datetime import timedelta

from pipeline.common import day, digest, instant, read_json, stamp, write_json
from pipeline.ledger.metrics import model_winner_side, qualified_play_side
from pipeline.ledger.observations import OBSERVATION_VERSION, availability_key

FREEZE_LEAD = timedelta(minutes=15)
MAX_CANDIDATE_AGE = timedelta(minutes=20)
MOVEMENT_INTERVAL_SECONDS = 5 * 60
MAX_MOVEMENT_POINTS = 144


def game_key(game):
    return f'{game["sport"].lower()}/{safe_key(game["id"])}'


def safe_key(value):
    value = str(value)
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", value) or value in {".", ".."}:
        raise ValueError(f"Unsupported record identifier {value!r}")
    return value


def _chart_probability(value):
    if isinstance(value, (float, int)) and not isinstance(value, bool) and 0 <= value <= 1:
        return round(value, 6)
    return None


def _movement_slot(at):
    return int(instant(at).timestamp()) // MOVEMENT_INTERVAL_SECONDS


def validated_pregame_backup(game, envelope):
    """Accept only a complete backup for this exact scheduled pregame window."""
    if not isinstance(envelope, dict) or envelope.get("schema") != 1:
        return None
    candidate = envelope.get("candidate")
    if not isinstance(candidate, dict) or candidate.get("scheduled_start") != game["start"]:
        return None
    forecast = candidate.get("game")
    if (not isinstance(forecast, dict) or forecast.get("sport") != game["sport"]
            or str(forecast.get("id")) != str(game["id"]) or forecast.get("start") != game["start"]
            or forecast.get("status") != "upcoming" or not forecast.get("projection")):
        return None
    cutoff = instant(game["start"]) - FREEZE_LEAD
    try:
        captured, ready = instant(candidate.get("captured_at")), instant(candidate.get("ready_at"))
    except (TypeError, ValueError):
        return None
    return candidate if cutoff - MAX_CANDIDATE_AGE <= captured <= ready <= cutoff else None


class Journal:
    def __init__(self, root, *, pregame_backup=None):
        self.root = root
        self.pregame_backup = pregame_backup

    def path(self, kind, game):
        return self.root / "ledger" / kind / f"{game_key(game)}.json"

    def working(self, kind, game):
        return self.root / "working" / kind / f"{game_key(game)}.json"

    def record(self, kind, game, payload):
        return self._record(self.path(kind, game), payload)

    @staticmethod
    def _record(path, payload):
        if path.exists():
            Journal._read_record(path)
            return read_json(path)
        doc = {"schema": 1, "payload": payload, "sha256": digest(payload)}
        write_json(path, doc)
        return doc

    def record_market_grade(self, game, grade):
        identifier = safe_key(grade["market_id"])
        path = self.root / "ledger" / "market_grades" / game_key(game) / f"{identifier}.json"
        return self._record(path, grade)["payload"]

    def grades(self, game):
        existing = self.at("grades", game) or {}
        market_grades = dict(existing.get("markets") or {})
        for path in (self.root / "ledger" / "market_grades" / game_key(game)).glob("*.json"):
            grade = self._read_record(path)
            market_grades[grade["market_id"]] = grade
        return {**existing, "markets": market_grades} if existing or market_grades else None

    @staticmethod
    def _read_record(path):
        doc = read_json(path)
        if doc is None:
            return None
        if doc.get("sha256") != digest(doc.get("payload")):
            raise ValueError(f"Recorded digest differs for {path.name}")
        return doc["payload"]

    def at(self, kind, game):
        return self._read_record(self.path(kind, game))

    def scan(self, kind):
        for path in sorted((self.root / "ledger" / kind).glob("*/*.json")):
            yield self._read_record(path)

    def record_observation(self, game, observation):
        if observation["scheduled_start"] != game["start"]:
            raise ValueError("Pregame evidence must match the scheduled matchup")
        directory = self._observation_directory(game)
        observed = instant(observation["observed_at"])
        identifier = observed.strftime("%Y%m%dT%H%M%S%f")
        if observation["kind"] == "book":
            identifier += "-" + digest(observation["book"])[:12]
        path = directory / f"{safe_key(observation['kind'])}-{identifier}.json"
        availability = observation.get("availability") or {}
        reports = availability.get("reports", ())
        if reports and not path.exists():
            first_seen = {availability_key(report): instant(report["seen_at"]) for report in reports}
            for item in (*directory.glob("event-*.json"), *directory.glob("news-*.json")):
                previous = self._read_record(item).get("availability") or {}
                for report in previous.get("reports", ()):
                    key = availability_key(report)
                    if key in first_seen:
                        first_seen[key] = min(first_seen[key], instant(report.get("first_seen_at") or report["seen_at"]))
            rows = []
            for report in reports:
                seen = first_seen[availability_key(report)]
                first_seen_at = seen.isoformat() if observation["kind"] == "news" else stamp(seen)
                rows.append({**report, "first_seen_at": first_seen_at})
            observation = {**observation, "availability": {**availability, "reports": rows}}
        return self._record(path, observation)["payload"]

    def _observation_directory(self, game):
        return (self.root / "ledger" / "observations" / str(day(game["start"])) /
                game_key(game) / stamp(instant(game["start"])).replace(":", ""))

    def game_observations(self, game):
        for path in sorted(self._observation_directory(game).glob("*.json")):
            yield self._read_record(path)

    def scan_observations(self, *, since=None, news_since=None):
        for date in sorted((self.root / "ledger" / "observations").glob("????-??-??")):
            if since is not None and date.name < str(since):
                continue
            skip_news = news_since is not None and date.name < str(news_since)
            for path in sorted(date.glob("*/*/*/*.json")):
                if skip_news and path.name.startswith("news-"):
                    continue
                yield self._read_record(path)

    def _save_movement(self, game, track, values, captured):
        path = self.working("movement", game)
        saved = read_json(path, {})
        if saved.get("scheduled_start") != game["start"]:
            saved = {"scheduled_start": game["start"]}
        points = saved.setdefault(track, [])
        point = [stamp(captured), *(_chart_probability(values.get(team)) for team in ("home", "away"))]
        if not points and point[1:] == [None, None]:
            return
        if points:
            last = points[-1]
            if point[0] < last[0]:
                return
            if _movement_slot(point[0]) == _movement_slot(last[0]):
                points.pop()
        points.append(point)
        saved[track] = points[-MAX_MOVEMENT_POINTS:]
        write_json(path, saved)

    def movement(self, game):
        saved = read_json(self.working("movement", game), {})
        if saved.get("scheduled_start") != game["start"]:
            return {}
        start = instant(game["start"])
        if game.get("actual_start"):
            start = min(start, instant(game["actual_start"]))
        result = {}
        for track in ("model", "polymarket"):
            points = [point for point in saved.get(track, []) if instant(point[0]) < start]
            if points:
                result[track] = points
        return result

    def save_quote(self, game, markets, captured):
        start = instant(game["start"])
        if captured >= start or game.get("status") != "upcoming":
            return
        summary = {str(market["id"]): {side["key"]: side["face"] for side in market["sides"]
                                      if side.get("face") is not None} for market in markets}
        quotes = {key: value for key, value in summary.items() if value}
        path = self.working("close_quotes", game)
        previous = read_json(path, {})
        if previous.get("scheduled_start") != game["start"]:
            previous = {}
        timestamp = stamp(captured)
        for key, value in quotes.items():
            latest = previous.setdefault("quotes", {})
            prior = latest.get(key)
            quote = {"captured_at": timestamp, "sides": value}
            if not prior or timestamp >= prior["captured_at"]:
                latest[key] = quote
            if captured >= start - MAX_CANDIDATE_AGE:
                recent = previous.setdefault("recent", {}).setdefault(key, {})
                if prior and instant(prior["captured_at"]) >= start - MAX_CANDIDATE_AGE:
                    recent[prior["captured_at"]] = prior["sides"]
                recent[timestamp] = value
        if previous:
            previous["scheduled_start"] = game["start"]
            write_json(path, previous)
        winner = next((market for market in markets if market.get("family") == "moneyline"
                       and market.get("main") is not False and not market.get("regulation_only")), None)
        self._save_movement(game, "polymarket", summary.get(str(winner["id"]), {}) if winner else {}, captured)

    def save_candidate(self, game, displayed, captured, *, ready_at=None):
        cutoff = instant(game["start"]) - FREEZE_LEAD
        if (captured > cutoff or (ready_at is not None and not captured <= ready_at <= cutoff)
                or game["status"] != "upcoming" or not displayed.get("projection")):
            return
        value = {"captured_at": stamp(captured), "scheduled_start": game["start"], "game": displayed}
        if ready_at is not None:
            value["ready_at"] = stamp(ready_at)
        path = self.working("candidates", game)
        prior = read_json(path, {})
        if prior.get("scheduled_start") != game["start"] or value["captured_at"] >= prior["captured_at"]:
            write_json(path, value)
            projection = displayed["projection"]
            self._save_movement(game, "model", {team: projection.get(f"{team}_win") for team in ("home", "away")}, captured)

    def candidate_paper_depth(self, game, candidate):
        saved = read_json(self.working("paper_depth", game), {})
        if saved.get("candidate_sha256") != digest(candidate):
            return {}
        return saved

    def save_paper_depth(self, game, candidate, quotes):
        if not quotes or candidate != read_json(self.working("candidates", game)):
            return
        prior = self.candidate_paper_depth(game, candidate)
        write_json(self.working("paper_depth", game), {
            "scheduled_start": candidate["scheduled_start"], "captured_at": candidate["captured_at"],
            "candidate_sha256": digest(candidate), "quotes": {**prior.get("quotes", {}), **quotes},
        })

    def freeze(self, game, observed):
        start = instant(game["start"])
        cutoff = start - FREEZE_LEAD
        prior = self.at("frozen", game)
        if prior or observed < cutoff:
            return prior
        candidate = read_json(self.working("candidates", game))
        valid = (candidate and candidate["scheduled_start"] == game["start"]
                 and cutoff - MAX_CANDIDATE_AGE <= instant(candidate["captured_at"]) <= cutoff)
        backup = None
        if not valid and self.pregame_backup is not None:
            envelope = self.pregame_backup(game_key(game), observed)
            if captured := validated_pregame_backup(game, envelope):
                candidate, backup, valid = captured, envelope, True
        payload = {"game_id": game["id"], "sport": game["sport"], "date": str(day(start)),
                   "scheduled_start": game["start"], "cutoff": stamp(cutoff),
                   "recorded_at": stamp(observed), "status": "FROZEN" if valid else "MISSED",
                   "captured_at": candidate["captured_at"] if valid else None,
                   "observation_version": OBSERVATION_VERSION,
                   "game": candidate["game"] if valid else {**game, "markets": []}}
        if valid and (supplement := self.candidate_paper_depth(game, candidate)):
            payload["paper_depth"] = supplement
        if backup is not None:
            payload["capture_source"] = "pregame_backup"
            supplement = backup.get("paper_depth")
            if isinstance(supplement, dict) and supplement.get("candidate_sha256") == digest(candidate):
                payload["paper_depth"] = supplement
        return self.record("frozen", game, payload)["payload"]

    def close(self, game, observed):
        start = instant(game["start"])
        if observed < start or self.at("closing", game):
            return
        saved = read_json(self.working("close_quotes", game), {})
        if saved.get("scheduled_start") != game["start"]:
            return
        actual = game.get("actual_start")
        if actual:
            start = min(start, instant(actual))
        quotes = {}
        for key, latest in saved.get("quotes", {}).items():
            observations = {**saved.get("recent", {}).get(key, {}),
                            latest["captured_at"]: latest["sides"]}
            eligible = [time for time in observations if start - FREEZE_LEAD <= instant(time) < start]
            if eligible:
                timestamp = max(eligible)
                quotes[key] = {"captured_at": timestamp, "sides": observations[timestamp]}
        if quotes:
            self.record("closing", game, {"game_id": game["id"], "sport": game["sport"],
                                          "close_boundary": stamp(start), "quotes": quotes})

    def trim_working(self, seen_at):
        oldest = day(seen_at) - timedelta(days=3)
        for kind in ("candidates", "close_quotes", "movement", "paper_depth", "nfl_starter_evidence"):
            for path in (self.root / "working" / kind).glob("*/*.json"):
                value = read_json(path, {})
                starts = value.get("scheduled_start")
                if starts and day(starts) < oldest:
                    path.unlink()


def ledger_rows(frozen, grades, closing):
    game = frozen["game"]
    payload = (grades or {})
    base = {"game_id": game["id"], "date": frozen["date"], "start": frozen["scheduled_start"],
            "sport": game["sport"], "away": game["away"], "home": game["home"],
            "freeze": {key: frozen[key] for key in ("status", "cutoff", "captured_at")},
            "game_status": payload.get("status", game["status"])}
    closing_markets = (closing or {}).get("quotes", {})
    output = []
    winner = model_winner_side(game.get("projection")) if frozen["status"] == "FROZEN" else None
    for market in game["markets"]:
        identifier = str(market["id"])
        play = qualified_play_side(market) if frozen["status"] == "FROZEN" else None
        actual_grade = payload.get("markets", {}).get(identifier, {})
        last = closing_markets.get(identifier, {}).get("sides", {})
        for index, side in enumerate(market["sides"]):
            settled = actual_grade.get("sides", {}).get(side["key"], {})
            grade = settled.get("grade", "PENDING")
            payout = settled.get("payout")
            price = side.get("ask")
            entry_return = (payout / price - 1 if payout is not None and price and price > 0
                            else 0.0 if grade == "VOID" and price else None)
            late = last.get(side["key"])
            delta = late - side["face"] if late is not None and side.get("face") is not None else None
            record_kind = None
            if side["key"] == play:
                record_kind = "play"
            if market["family"] == "moneyline" and market.get("main") is not False and side["key"] == winner:
                record_kind = "winner"
            forecasts = side.get("forecasts", {})
            output.append({**base, "id": f"{game['id']}:{identifier}:{side['key']}",
                           "market_id": identifier, "primary": index == 0,
                           "record_kind": record_kind,
                           "family": market["family"], "category": market["category"],
                           "market": market["label"], "contract": side.get("label") or market["label"],
                           "player": market.get("player_name"), "model": side.get("model"),
                           "face": side.get("face"), "entry_price": price, "edge": side.get("edge"),
                           "tier": side.get("tier"), "forecasts": forecasts,
                           **({"model_version": forecasts["model_version"]} if forecasts.get("model_version") else {}),
                           **({"model_revision": market["model_revision"]} if market.get("model_revision") else {}),
                           "actual": actual_grade.get("actual", payload.get("actual")),
                           "grade": grade, "payout": payout, "roi": entry_return, "clv": delta,
                           "grade_source": actual_grade.get("source"),
                           "settled_at": actual_grade.get("recorded_at") or (
                               payload.get("recorded_at") if actual_grade.get("source") == "verified_final_score" else None
                           )})
    if output:
        return output
    return [{**base, "id": f"{game['id']}:coverage", "category": "game_lines", "market": "Game",
             "contract": "Freeze missed" if frozen["status"] == "MISSED" else "No verified Polymarket line",
             "actual": payload.get("actual"), "grade": "NO FORECAST" if payload.get("actual") else "PENDING"}]
