"""Publish deterministic, pregame-only broadcast anomalies from archived evidence."""

from collections import Counter, defaultdict
from datetime import timedelta
import logging
from math import exp, isfinite, lgamma, log, log10, log1p, sqrt
import re
import sqlite3

from pipeline.common import SPORTS, day, instant, read_json, stamp

from . import conditions_detectors, history_detectors, people_style
from .warehouse import read_fixture, read_history

LOG = logging.getLogger(__name__)
CATEGORIES = {"venue", "coach", "weather", "compound", "player", "injury", "schedule", "script", "ref", "style"}
GENERIC = re.compile(r"\blast (?:5|five) (?:recorded )?games\b|\benter with records of\b|\bseason averages?\b", re.I)
ALLOW_BONUS = {"weather", "injury", "coach", "compound", "player", "ref", "schedule"}
DETECTORS = (history_detectors.detect, conditions_detectors.detect, people_style.detect)
SIDES = ("away", "home")
MIN_TEAM_HISTORY = 5
SCAN_ERRORS = (ArithmeticError, AttributeError, KeyError, OSError, sqlite3.Error, TypeError, ValueError)


def _time(value):
    try:
        return instant(value) if value else None
    except (ValueError, TypeError, OverflowError):
        return None


def _season(row):
    value = str(row.get("season") or "")
    if len(value) == 4 and value.isdigit():
        return int(value)
    date = day(row["start"])
    return date.year + int(row.get("sport") in {"NBA", "CBB", "WCBB"} and date.month >= 8)


def _season_span(sport, seasons):
    def label(end_year):
        return f"{end_year - 1}–{end_year % 100:02d}" if sport in {"NBA", "CBB", "WCBB"} else str(end_year)

    first, last = label(seasons[0]), label(seasons[-1])
    return first if first == last else f"{first} to {last}" if sport in {"NBA", "CBB", "WCBB"} else f"{first}–{last}"


def _source_label(value):
    key = str(value or "").casefold()
    for match, label in (("nflverse", "nflverse"), ("wehoop", "wehoop"), ("hoopr", "hoopR"),
                         ("cfbfastr", "cfbfastR"), ("sportdataverse", "SportsDataverse"),
                         ("sportsdataverse", "SportsDataverse"), ("collegefootballdata", "CollegeFootballData"),
                         ("espn", "ESPN")):
        if match in key:
            return label
    return str(value) if value and not str(value).startswith("http") else "Verified game logs"


def _tail(n, k, baseline):
    log_factorial_n = lgamma(n + 1)
    log_b, log_q = log(baseline), log1p(-baseline)
    return min(1., sum(exp(log_factorial_n - lgamma(i + 1) - lgamma(n - i + 1)
                           + i * log_b + (n - i) * log_q) for i in range(k, n + 1)))


def _rank(candidate, game_id, history_by_id):
    category, text, key = (candidate.get(name) for name in ("category", "text", "key"))
    if category not in CATEGORIES or not isinstance(key, str) or not key or not isinstance(text, str):
        return None
    text = " ".join(text.split())
    if not text or GENERIC.search(text):
        return None
    identifiers = [str(row.get("id") or "") for row in candidate.get("rows", ())]
    if (len(identifiers) < (5 if category == "compound" else 4) or len(set(identifiers)) != len(identifiers)
            or game_id in identifiers or any(key not in history_by_id for key in identifiers)):
        return None
    rows = [history_by_id[key] for key in identifiers]
    n = len(rows)
    hits, baseline = candidate.get("successes"), candidate.get("baseline")
    effect = candidate.get("effect")
    if type(hits) is int and 0 <= hits <= n and type(baseline) in (int, float) and 0 < baseline < 1:
        if hits / n <= baseline:
            return None
        probability = _tail(n, hits, baseline)
        if probability > .08:
            return None
        shock = min(12., -log10(max(probability, 1e-12)))
    elif type(effect) in (int, float) and isfinite(effect) and abs(effect) >= .8:
        shock = min(12., abs(effect) * sqrt(n) / 2)
    else:
        return None
    dates = sorted(day(row["start"]).isoformat() for row in rows)
    seasons = sorted({_season(row) for row in rows})
    labels = sorted({_source_label(row.get("source")) for row in rows})
    detail = candidate.get("detail")
    source = str(candidate.get("source") or "")
    source = " + ".join([*([source] if source else []), *(label for label in labels if label.casefold() not in source.casefold())])
    raw_bonus = candidate.get("live_bonus", 0)
    bonus = (max(0., min(2., raw_bonus)) if category in ALLOW_BONUS
             and type(raw_bonus) in (int, float) and isfinite(raw_bonus) else 0.)
    score = shock + min(1.5, .25 * (len(seasons) - 1)) + bonus
    return score, key, frozenset(identifiers), {
        "category": category, "text": text, "n": n, "from": dates[0], "to": dates[-1],
        "seasons": _season_span(rows[0].get("sport"), seasons),
        "source": str(source), **({"detail": str(detail)} if detail else {}),
    }


def select_cards(candidates, game, history):
    """Reject weak or unsupported candidates, then cap each category at two."""
    history_by_id = {str(row["id"]): row for row in history}
    scored = [result for candidate in candidates if (result := _rank(candidate, str(game["id"]), history_by_id))]
    scored.sort(key=lambda row: (-row[0], -row[3]["n"], row[1], row[3]["text"]))
    used, headlines, categories, kept = set(), set(), Counter(), []
    fingerprints = defaultdict(list)
    for _, key, evidence, note in scored:
        category = note["category"]
        headline = re.sub(r"\W+", "", note["text"].casefold())
        if (categories[category] == 2 or key in used or headline in headlines
                or any(len(evidence & prior) / len(evidence | prior) >= .9 for prior in fingerprints[category])):
            continue
        used.add(key)
        headlines.add(headline)
        categories[category] += 1
        fingerprints[category].append(evidence)
        kept.append(note)
        if len(kept) == 6:
            break
    return kept


def _eligible_archive(rows, sport, captured):
    selected = {}
    # Date-only archive scores need a conservative end-of-game delay.
    buffer = timedelta(hours=5 if sport in {"NFL", "CFB"} else 4)
    for row in rows:
        identifier = str(row.get("id") or "")
        if (not identifier or row.get("sport") != sport or row.get("status") != "final"
                or row.get("verified_final") is False or not (row.get("source") or row.get("verified_final") is True)):
            continue
        score = row.get("score") or {}
        if any(type(score.get(side)) not in (int, float) or not isfinite(score[side]) or score[side] < 0
               or not (row.get(side) or {}).get("id") for side in ("away", "home")):
            continue
        start = _time(row.get("start"))
        if not start or start >= captured:
            continue
        final = _time(row.get("final_at")) if row.get("final_at") else start + buffer
        observed = _time(row.get("observed_at")) if row.get("observed_at") else final
        if not final or not observed or not start < final <= captured or not start < observed <= captured:
            continue
        selected[identifier] = row
    return sorted(selected.values(), key=lambda row: (instant(row["start"]), str(row["id"])), reverse=True)


def _as_of_game(game, captured):
    start = _time(game.get("start"))
    actual = _time(game.get("actual_start"))
    return bool(game.get("status") == "upcoming" and start and captured < min(start, actual or start))


def build_nuggets(game, history, conditions, captured):
    """Run every detector with the same bounded, point-in-time evidence."""
    candidates = []
    complete = True
    for detector in DETECTORS:
        try:
            candidates.extend(detector(game, history, conditions, captured))
        except SCAN_ERRORS as exc:
            complete = False
            LOG.warning("%s anomaly detector unavailable for %s: %s", detector.__module__, game.get("id"), exc)
    return select_cards(candidates, game, history), complete


class SlateMiner:
    """Share sport history across slate games while fetching player rows by team."""

    def __init__(self, state, as_of, verified_finals=()):
        self.state = state
        self.captured = _time(as_of)
        self.path = state / "cache" / "nuggets.sqlite"
        self.available = self.path.is_file()
        self.fixtures, fixtures_readable = self._read_cache("nugget-fixtures.json")
        self.populations, populations_readable = self._read_cache("nugget-populations.json")
        self.context_readable = fixtures_readable and populations_readable
        self.finals = defaultdict(list)
        self.history = {}
        self.archive_available = {}
        self.team_counts = {}
        for row in verified_finals:
            self.finals[row.get("sport")].append(row)

    def _read_cache(self, name):
        try:
            data = read_json(self.state / "cache" / name, {})
            if isinstance(data, dict):
                return data, True
        except (OSError, ValueError) as exc:
            LOG.warning("Broadcast input %s unavailable: %s", name, exc)
            return {}, False
        LOG.warning("Broadcast input %s is not an object", name)
        return {}, False

    def _sport_history(self, sport):
        if sport not in self.history:
            try:
                archive = read_history(self.path, sport, self.captured, include_players=False) if self.available else []
            except SCAN_ERRORS as exc:
                LOG.warning("Broadcast history unavailable for %s: %s", sport, exc)
                archive = []
            covered = {str(row["id"]) for row in archive}
            late = [row for row in self.finals[sport] if str(row.get("id")) not in covered]
            history = _eligible_archive([*archive, *late], sport, self.captured)
            self.history[sport] = history
            self.archive_available[sport] = any(str(row["id"]) in covered for row in history)
            self.team_counts[sport] = Counter(str(row[side]["id"]) for row in history for side in SIDES)
        return self.history[sport]

    def scan(self, game):
        """Return publishable cards, the scan outcome, and its pregame timestamp."""
        captured = self.captured
        sport = game.get("sport")
        if game.get("status") != "upcoming" or sport not in SPORTS:
            return [], "not_scanned", None
        if not captured or not _time(game.get("start")) or (game.get("actual_start") and not _time(game["actual_start"])):
            return [], "unavailable", None
        if not _as_of_game(game, captured):
            return [], "not_scanned", None
        try:
            history = self._sport_history(sport)
            if not history:
                return [], "unavailable", None
            teams = [str(game[side]["id"]) for side in SIDES]
            has_team_history = all(self.team_counts[sport][team] >= MIN_TEAM_HISTORY for team in teams)
            archive_ok = self.archive_available[sport]
            player_history_ok = True
            if archive_ok:
                try:
                    with_players = {str(row["id"]): row for row in read_history(self.path, sport, captured, team_ids=teams)}
                    history = [with_players.get(str(row["id"]), row) for row in history]
                except SCAN_ERRORS as exc:
                    player_history_ok = False
                    LOG.warning("Broadcast player history unavailable for %s: %s", game.get("id"), exc)
            game, conditions, captured, context_ok = self._context(game, read_archive=archive_ok)
            cards, detectors_ok = build_nuggets(game, history, conditions, captured)
            as_of = stamp(captured)
            if not all((archive_ok, player_history_ok, context_ok, detectors_ok)):
                return cards, "partial" if cards else "unavailable", as_of if cards else None
            if not has_team_history:
                return cards, "partial" if cards else "insufficient_history", as_of
            return cards, "ready" if cards else "none", as_of
        except SCAN_ERRORS as exc:
            LOG.warning("Broadcast anomalies unavailable for %s: %s", game.get("id"), exc)
            return [], "unavailable", None

    def _context(self, game, *, read_archive):
        game = {**game}
        captured = self.captured
        complete = self.context_readable
        conditions = {
            "weather": game.get("weather") or {}, "injuries": game.get("injuries") or (),
            "lineups": game.get("lineups") or (), "officials": game.get("officials") or (),
        }
        population = self.populations.get(f"{game['sport']}:{game.get('season')}") or {}
        observed = _time(population.get("observed_at"))
        if observed and abs(captured - observed) <= timedelta(minutes=25) and _as_of_game(game, observed):
            conditions["league_population"] = population
            captured = max(captured, observed)
        live = self.fixtures.get(f"{game['sport']}:{game['id']}") or {}
        observed = _time(live.get("observed_at"))
        if (live.get("start") == game["start"] and observed and _as_of_game(game, observed)
                and abs(captured - observed) <= timedelta(minutes=25)):
            captured = max(captured, observed)
            for side in ("away", "home"):
                if live.get(side):
                    game[side] = {**game[side], **live[side]}
                    if live[side].get("coach"):
                        conditions.setdefault("coaches", {})[side] = {"name": live[side]["coach"],
                            "source": live["source"], "observed_at": stamp(observed), "team_id": game[side]["id"]}
            if live.get("venue"):
                game["venue"] = {**(game.get("venue") or {}), **{k: v for k, v in live["venue"].items() if v is not None}}
            if live.get("officials"):
                conditions["officials"] = live["officials"]
                game["officials"] = live["officials"]
        if read_archive:
            try:
                fixture = read_fixture(self.path, game["sport"], str(game["id"]), captured)
            except SCAN_ERRORS as exc:
                LOG.warning("Broadcast fixture archive unavailable for %s: %s", game.get("id"), exc)
                fixture, complete = None, False
            if fixture and _time(fixture.get("start")) == _time(game["start"]):
                for side in ("away", "home"):
                    verified = fixture.get(side) or {}
                    if str(verified.get("id")) == str(game[side]["id"]):
                        game[side] = {**{key: verified[key] for key in ("coach", "coach_id", "rest_days")
                                          if verified.get(key) is not None}, **game[side]}
                        if verified.get("coach") and fixture.get("source") and fixture.get("observed_at"):
                            conditions.setdefault("coaches", {}).setdefault(side, {"name": verified["coach"],
                                "source": fixture["source"], "observed_at": fixture["observed_at"], "team_id": verified["id"]})
                for field in ("division_game", "rivalry", "primetime"):
                    if fixture.get(field) is True:
                        game[field] = True
                self._archive_venue(game, fixture)
                for field in ("officials", "referee", "starting_qbs"):
                    if fixture.get(field) and not conditions.get(field):
                        conditions[field] = fixture[field]
                if not game.get("officials") and (fixture.get("officials") or fixture.get("referee")):
                    game["officials"] = fixture.get("officials") or fixture.get("referee")
        if game["sport"] == "NFL":
            path = self.state / "working" / "nfl_starter_evidence" / "nfl" / f"{game['id']}.json"
            evidence = read_json(path, {})
            if evidence.get("scheduled_start") == game["start"]:
                conditions["nfl_starters"] = evidence.get("reports") or ()
                conditions["nfl_actives"] = evidence.get("active_reports") or ()
        return game, conditions, captured, complete

    @staticmethod
    def _archive_venue(game, fixture):
        current, archived = game.get("venue") or {}, fixture.get("venue") or {}
        current_name = re.sub(r"\W+", "", str(current.get("name") or "").casefold())
        archive_name = re.sub(r"\W+", "", str(archived.get("name") or "").casefold())
        # nflverse stadium IDs are not ESPN venue IDs. The exact fixture
        # and corroborated venue name supply a safe crosswalk for this game.
        if current_name and current_name == archive_name and archived.get("id"):
            game["venue"] = {**archived, **current, "id": archived["id"]}
