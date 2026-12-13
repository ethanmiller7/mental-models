"""Point-in-time collection, projection, freezing, and grading."""

from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import timedelta
from http.client import HTTPException
from itertools import zip_longest
import logging
import os
from time import sleep

from pipeline.common import COLLEGE_BASKETBALL, MATCHUP_TEAM_FIELDS, SPORTS, Http, day, instant, now, read_json, stamp, write_json
from pipeline.ledger.daily_play import TERMINAL_STATUSES, daily_grade, daily_plays, grade_daily_play, lock_daily_play
from pipeline.ledger.flow_learning import VERSION as FLOW_VERSION, archived_flow_entry, flow_forecast, flow_learning
from pipeline.ledger.independent_trials import trial_receipt
from pipeline.ledger.journal import FREEZE_LEAD, MAX_CANDIDATE_AGE, Journal, game_key, ledger_rows
from pipeline.ledger.metrics import fit_parameters, tier
from pipeline.ledger.observations import book_observation, event_observation, news_observation, observation_window, pregame_start
from pipeline.ledger.official_cohort import current_official
from pipeline.ledger.paper import depth_evidence, depth_targets, qualify_after_cost
from pipeline.ledger.prop_calibration import fit_prop_calibration, price_prop, prop_parameters
from pipeline.ledger.propline_evidence import FIELD as PRIVATE_PROPLINE_SPLITS, SOURCE as PROPLINE_SOURCE, read_private, save_private, with_private_splits
from pipeline.ledger.propline_vault import PropLineVault
from pipeline.ledger.rebuild_learning import VERSION as REBUILD_VERSION, rebuild_forecast, rebuild_learning
from pipeline.ledger.split_learning import VERSION as SPLIT_VERSION, split_forecast, split_learning
from pipeline.ledger.settlement import grade_market
from pipeline.models.joint_score import (
    InsufficientHistory, candidate_score_probabilities, forecast_game, prepare_official_score_blend, prepare_ratings,
)
from pipeline.models.nba_minutes_shadow import forecast_nba_minutes_shadow
from pipeline.models.nfl_active_shadow import forecast_nfl_active_shadow
from pipeline.models.nfl_starter_shadow import forecast_nfl_starter_shadow
from pipeline.models.official_props import blend_official_props, candidate_prop_probabilities
from pipeline.models.pregame_inputs import build_pregame_inputs
from pipeline.models.prop_shadow import forecast_prop_shadow
from pipeline.models.props import project_props
from pipeline.models.ratings import identity
from pipeline.models.rebuild_context import rebuild_context
from pipeline.models.rotation_preview import forecast_rotation_preview
from pipeline.models.shadow import forecast_shadow
from pipeline.pregame_backup import GitPregameBackup
from pipeline.sources.historical import fcs_supplement_team_ids
from pipeline.sources.polymarket import Polymarket
from pipeline.sources.propline import PropLineSplits
from pipeline.sources.sportsbook_splits import FRESHNESS as SPLIT_FRESHNESS, SportsbookSplits, betting_splits, match_split_markets

LOG = logging.getLogger(__name__)
PREGAME_WINDOW = timedelta(minutes=65)
BROAD_REFRESH_MAX_AGE = timedelta(minutes=15)
PREGAME_GUARD_WAIT = timedelta(minutes=8)
GRADE_BATCH = 40
GRADE_RETRY = timedelta(minutes=20)
PAPER_DEPTH_WORKERS = 8
PAPER_DEPTH_BATCH = 16
PAPER_DEPTH_TIMEOUT = 1.0
RESEARCH_BOOK_LIMIT = 5
LATE_PICK_BOOK_LIMIT = 3
LATE_AVAILABILITY_LIMIT = 12
NFL_ROLE_REFRESH_MAX_AGE = timedelta(minutes=10)
SCORE_REVISIONS = {"CBB": "college-pace-v1", "WCBB": "college-pace-v1", "NBA": "nba-availability-v1"}
FCS_COHORT = "FCS"
REBUILD_FITS = "rebuild_fits.json"
SPLIT_CAPTURE = "sportsbook_split_capture"


def _source(label, operation, *args, **kwargs):
    try:
        return operation(*args, **kwargs)
    except (RuntimeError, OSError, ValueError) as error:
        LOG.warning("%s unavailable: %s", label, error)
        return None


def _parallel(items, operation, workers=6):
    if not items:
        return {}
    with ThreadPoolExecutor(max_workers=min(workers, len(items))) as pool:
        future = {pool.submit(operation, item): key for key, item in items.items()}
        return {future[task]: task.result() for task in as_completed(future)}


def _latest_fits(report):
    return {"version": report["version"], "sports": {
        sport: {"groups": [{key: group[key] for key in ("category", "family", "revision", "latest_fit")}
                           for group in league["groups"] if group["latest_fit"]]}
        for sport, league in report["sports"].items()
    }}


def _enriched_history(team_games, players, recent, *, prefer_verified=False):
    boxes = defaultdict(list)
    for player in players or ():
        if player.get("game_id"):
            boxes[str(player["game_id"])].append(player)
    games = {str(game["id"]): game for game in team_games or ()}
    for game in recent:
        identifier = str(game["id"])
        games.setdefault(identifier, game)
        if prefer_verified and game.get("players"):
            prior = games[identifier]
            same_teams = all(str(game[side]["id"]) == str(prior[side]["id"]) for side in ("away", "home"))
            if same_teams and instant(game["start"]) == instant(prior["start"]):
                rows = {(str(row.get("team_id")), str(row.get("id"))): row for row in boxes[identifier]}
                for row in game["players"]:
                    key = str(row.get("team_id")), str(row.get("id"))
                    archive = rows.get(key, {})
                    rows[key] = {**archive, **row, "stats": {**(archive.get("stats") or {}), **(row.get("stats") or {})}}
                boxes[identifier] = list(rows.values())
                games[identifier] = {**prior, **game}
    return [{**game, "players": boxes.get(identifier) or game.get("players", [])}
            for identifier, game in games.items()]


def _injuries(conditions, tags):
    output = []
    for injury in conditions.get("injuries") or ():
        team = identity(injury.get("team_id") or injury.get("team"))
        keys = tuple(identity(injury.get(field)) for field in ("id", "player_id", "name"))
        match_keys = tuple((team, key) for key in keys if key) + keys
        applied = next((tags[key] for key in match_keys if key in tags), {})
        probability = applied.get("play_probability", injury.get("play_probability"))
        impact = applied.get("has_estimated_score_impact", False)
        tag = None
        if impact and probability is not None:
            tag = "Factored into model" if probability in {0, 1} else "Uncertain — model blends scenarios"
        output.append({**injury, "probability": probability, "factored": impact, "tag": tag,
                       **({"score_impact": applied["score_impact"]} if applied.get("score_impact") else {})})
    return output


def _market_view(market, game_values, prop_values, parameters, sport, *, official=False, score_revision=None):
    key = str(market["id"])
    prop = market["category"] == "player_props"
    props = prop_values.get(key, {}) if prop else {}
    if prop and official:
        official_sides = props.get("official_sides") or {}
        forecasts = {}
        for side in market["sides"]:
            name = side["key"]
            value = official_sides.get(name)
            values = {"raw": side.get("face")}
            if type(value) in (int, float) and 0 <= value <= 1:
                values.update(blend=value, model_version=props["official_version"],
                              independent=props.get("independent_sides", {}).get(name),
                              model_members=props.get("official_members"))
            forecasts[name] = values
        status = ("ensemble" if len(forecasts) == 2 and all("blend" in row for row in forecasts.values())
                  else "history_unavailable")
        if status != "ensemble":
            forecasts = {name: {"raw": row["raw"]} for name, row in forecasts.items()}
    elif prop:
        forecasts, status = price_prop(market, props, parameters, sport)
    else:
        forecasts = game_values.get(key, {})
    results = []
    for side in sorted(market["sides"], key=lambda value: not bool(value.get("long"))):
        values = forecasts.get(side["key"], {"raw": side.get("face")})
        model = values.get("blend")
        face = side.get("face")
        results.append({**side, "model": model, "edge": model - face if model is not None and face is not None else None,
                        "tier": tier(model, face), "forecasts": values})
    details = {
        name: props.get(name) for name in ("expected", "play_probability", "training_games", "reason", "history",
                                          "offensive_role_games", "expected_offensive_snaps")
    }
    if prop and official and props.get("official_expected") is not None:
        details["expected"] = props["official_expected"]
    view = {**market, "main": True, "sides": results}
    revision = score_revision
    if prop:
        revision = None
        view.update(prop_status=status, prop_projection=details)
        if status == "ensemble":
            view.update(model_version=props["official_version"], model_members=props["official_members"])
            revision = props.get("official_revision")
    if official and revision and results and all(side["model"] is not None for side in results):
        view["model_revision"] = revision
    return view


def _forecast_view(game, markets, conditions, history, calibration, captured, ratings, *, nfl_roles=None,
                   prop_history=None, prop_calibration=None, minutes_inputs=None, official=False,
                   specialists=None, quote_available=True, trial_inputs=None, score_revision=None):
    forecast = forecast_game(game, history, markets, conditions, captured, calibration,
                             ratings=ratings, official=official, specialists=specialists,
                             trial_inputs=trial_inputs) if ratings is not None else None
    displayed = {**game, "captured_at": stamp(captured), "injuries": _injuries(conditions, {}),
                 "injury_coverage": conditions.get("injury_coverage"), "weather": conditions.get("weather"),
                 "projection": None, "visuals": {}}
    prop_games = history if prop_history is None else prop_history
    props = project_props(game, markets, prop_games,
                         conditions, forecast["simulation"] if forecast else None, as_of=captured)
    if official:
        props = blend_official_props(game, markets, prop_games, props, captured, conditions=conditions)
    lines = {}
    if forecast:
        if minutes_inputs is not None:
            minutes_inputs["draws"] = forecast["simulation"]
        if trial_inputs is not None and game["sport"] in {"NBA", "NFL"}:
            trial_inputs["simulation"] = forecast["simulation"]
        lines = forecast["markets"]
        displayed.update({"projection": {**forecast["projected"], **{
            f"{key}_win": value for key, value in forecast["win"].items()
        }}, "independent_projection": forecast["independent_projected"], "visuals": forecast["visuals"],
            "training": {**{key: value for key, value in forecast["training"].items() if key != "injury_tags"},
                         "as_of": stamp(ratings.context_as_of)},
            "injuries": _injuries(conditions, forecast["training"].get("injury_tags", {}))})
        if official:
            displayed.update(model_version=forecast["model_version"], model_members=forecast["model_members"])
            score_revision = score_revision or SCORE_REVISIONS.get(game["sport"])
            if score_revision:
                displayed["model_revision"] = score_revision
    displayed["markets"] = [_market_view(market, lines, props, prop_calibration or {}, game["sport"], official=official,
                                        score_revision=score_revision)
                            for market in markets]
    try:
        coverage = build_pregame_inputs(game, history, conditions, captured, markets=markets if quote_available else None,
                                       training=displayed.get("training"), props=props, nfl_roles=nfl_roles)
    except (ArithmeticError, KeyError, OSError, RuntimeError, TypeError, ValueError) as error:
        LOG.warning("%s pregame input checklist unavailable: %s", game_key(game), error)
    else:
        displayed["pregame_inputs"] = coverage
    if game["sport"] == "NBA":
        try:
            rotation_preview = forecast_rotation_preview(game, conditions, history, captured)
        except (ArithmeticError, RuntimeError, TypeError, ValueError) as error:
            LOG.warning("%s rotation preview unavailable: %s", game_key(game), error)
        else:
            if rotation_preview:
                displayed["rotation_preview"] = rotation_preview
    if forecast:
        try:
            challenger = forecast_shadow(game, markets, conditions, history, calibration, captured, ratings, forecast,
                                         record_ensemble=not official)
        except (ArithmeticError, RuntimeError, TypeError, ValueError) as error:
            LOG.warning("%s input test unavailable: %s", game_key(game), error)
        else:
            if challenger:
                displayed["shadow"] = challenger
        try:
            prop_challenger = forecast_prop_shadow(game, markets, conditions, history, captured,
                                                   forecast["simulation"], displayed["markets"])
        except (ArithmeticError, RuntimeError, TypeError, ValueError) as error:
            LOG.warning("%s player prop input test unavailable: %s", game_key(game), error)
        else:
            if prop_challenger:
                displayed["prop_shadow"] = prop_challenger
        if game["sport"] == "NFL" and nfl_roles and nfl_roles.get("nfl_actives"):
            trial = _source(f"{game_key(game)} confirmed-active shadow", forecast_nfl_active_shadow,
                            game, {**conditions, **nfl_roles}, captured, displayed["markets"], props)
            if trial:
                displayed["nfl_active_shadow"] = trial
    return displayed


def _working_game(previous, game):
    if previous.get("start") != game["start"]:
        return game
    return {**previous, **game}


def _rating_histories(histories, games):
    by_cohort = {sport: rows[0] for sport, rows in histories.items()}
    if "CFB" not in by_cohort:
        return by_cohort, {}
    cfb = by_cohort["CFB"]
    teams = {season: fcs_supplement_team_ids(cfb, season) for season in
             {game.get("season") for game in games if game["sport"] == "CFB"}}
    by_cohort[FCS_COHORT] = cfb
    by_cohort["CFB"] = [game for game in cfb if game.get("fcs_schedule_supplement") is not True]
    return by_cohort, teams


def _rating_cohort(game, fcs_teams):
    sport = game["sport"]
    if sport == "CFB":
        teams = fcs_teams.get(game.get("season"), ())
        if all(str(game[side].get("id") or "") in teams for side in ("away", "home")):
            return FCS_COHORT
    return sport


class Pipeline:
    def __init__(self, state, *, sports=None, markets=None, splits=None, clock=now):
        self.state = state
        self.clock = clock
        backup = GitPregameBackup() if os.getenv("MM_PREGAME_BACKUP") == "1" else None
        self.journal = Journal(state, pregame_backup=backup)
        self.slate_path = state / "working" / "slate.json"
        self.broad_refresh_path = state / "working" / "broad_refresh.json"
        self.retries_path = state / "working" / "settlement_retries.json"
        self.calibration_path = state / "working" / "calibration.json"
        self.calibration_audit_path = state / "working" / "calibration_audit.json"
        self.prop_calibration_path = state / "working" / "prop_calibration.json"
        client = Http()
        if sports is None:
            from pipeline.sources.sports import SportsSources

            sports = SportsSources(client, state / "cache", {
                "working_dir": state / "working", "cfbd_api_key": os.getenv("CFBD_API_KEY"),
            })
        self.sports = sports
        self.markets = markets if markets is not None else Polymarket(client)
        splits_url = os.getenv("MM_SPORTSBOOK_SPLITS_URL")
        self.splits = splits if splits is not None else (
            _source("Sportsbook split feed configuration", SportsbookSplits, None, splits_url,
                    os.getenv("MM_SPORTSBOOK_SPLITS_TOKEN")) if splits_url else None)
        self.propline_vault = PropLineVault.from_env()
        propline_key = os.getenv("MM_PROPLINE_API_KEY")
        self.propline = (_source("PropLine feed configuration", PropLineSplits,
                                 propline_key, state / "working" / "propline", vault=self.propline_vault, clock=self.clock)
                         if self.splits is None and self.propline_vault and propline_key else None)

    def _schedule(self, date, sports):
        return _parallel({sport: sport for sport in sports}, lambda sport: _source(
            f"{sport} schedule", self.sports.schedule, sport, date))

    def _backfill_basketball_matchup_teams(self, games, date):
        missing = defaultdict(dict)
        oldest = date - timedelta(days=3)
        for key, game in games.items():
            if game["sport"] not in COLLEGE_BASKETBALL:
                continue
            game_day = day(game["start"])
            if oldest <= game_day < date and any(
                field not in game[side] for side in ("away", "home") for field in MATCHUP_TEAM_FIELDS
            ):
                missing[game["sport"], game_day][key] = game

        schedules = _parallel({key: key for key in missing}, lambda key: _source(
            f"{key[0]} matchup records for {key[1]}", self.sports.schedule, *key), workers=4)
        for schedule_key, schedule in schedules.items():
            for scoreboard_game in schedule or ():
                game = missing[schedule_key].get(game_key(scoreboard_game))
                if not game:
                    continue
                teams = {str(scoreboard_game[side]["id"]): scoreboard_game[side] for side in ("away", "home")}
                for side in ("away", "home"):
                    team = game[side]
                    verified = teams.get(str(team["id"]), {})
                    game[side] = {**{field: verified[field] for field in MATCHUP_TEAM_FIELDS if field in verified}, **team}

    def _history(self, sport, date, tracked):
        team_games = _source(f"{sport} game history", self.sports.history, sport, date)
        player_source = getattr(self.sports, "player_history", None)
        players = _source(f"{sport} player history", player_source, sport, date) if callable(player_source) else []
        recent = [record for game in tracked if game["sport"] == sport
                  and (record := self.journal.at("verified_finals", game)) is not None]
        history = _enriched_history(team_games, players, recent, prefer_verified=sport in {"CFB", *COLLEGE_BASKETBALL})
        prop_source = getattr(self.sports, "prop_player_history", None) if sport == "NFL" else None
        prop_players = _source("NFL prop participation history", prop_source, sport, date) if prop_source else None
        prop_history = _enriched_history(team_games, prop_players, recent) if prop_players else None
        return history, self.clock(), prop_history

    def _quote(self, game, events, pre_cutoff, late_news=False):
        frozen = self.journal.at("frozen", game) if not pre_cutoff else None
        retained = [line["id"] for line in frozen["game"]["markets"]] if frozen else []
        options = {"retain_ids": retained} if retained else {}
        offered = (_source(f"{game_key(game)} Polymarket US lines", self.markets.markets_for_game, game, events, **options)
                   if events is not None else None)
        quote_at = self.clock()
        conditions = None
        if pre_cutoff:
            conditions = _source(f"{game_key(game)} conditions", self.sports.conditions, game)
        elif late_news and observation_window(game, quote_at) in {15, 5}:
            provider = getattr(self.sports, "availability_provider", None)
            if provider is not None:
                conditions = _source(f"{game_key(game)} late availability", provider.for_game, game)
        return offered, quote_at, conditions, self.clock()

    def _quotes(self, entries):
        event_sports = {game["sport"] for game, _ in entries.values()}
        event_lists = _parallel({sport: sport for sport in event_sports}, lambda sport: _source(
            f"{sport} Polymarket US events", self.markets.fetch_events, sport))
        quote_jobs = {}
        late_budget = LATE_AVAILABILITY_LIMIT
        for key, (game, pre_cutoff) in sorted(entries.items(),
                                            key=lambda item: (item[1][0]["sport"] not in {"NFL", "NBA"},
                                                              item[1][0]["start"], item[0])):
            quote_now = self.clock()
            start = instant(game["start"])
            if quote_now < start:
                before_freeze = pre_cutoff and quote_now <= start - FREEZE_LEAD
                late_news = not before_freeze and late_budget > 0 and observation_window(game, quote_now) in {15, 5}
                late_budget -= int(late_news)
                quote_jobs[key] = (game, event_lists[game["sport"]], before_freeze, late_news)
        return event_lists, _parallel(quote_jobs, lambda job: self._quote(*job))

    def _nfl_role_evidence(self, game):
        if game["sport"] != "NFL":
            return {}
        saved = read_json(self.journal.working("nfl_starter_evidence", game), {})
        if saved.get("scheduled_start") != game["start"]:
            return {}
        return {"nfl_starters": saved.get("reports") or [], "nfl_actives": saved.get("active_reports") or []}

    def _capture_nfl_role_evidence(self, entries, quotes):
        fetch = getattr(self.sports, "nfl_role_evidence", None)
        if not callable(fetch):
            return
        checked = self.clock()
        jobs = {}
        for key, (game, before_freeze) in entries.items():
            if not before_freeze or game["sport"] != "NFL":
                continue
            start = pregame_start(game)
            cutoff = start - FREEZE_LEAD
            if not start - PREGAME_WINDOW <= checked < cutoff:
                continue
            offered = quotes.get(key, (None,))[0] or ()
            if not any(market.get("category") == "player_props" for market in offered):
                continue
            path = self.journal.working("nfl_starter_evidence", game)
            saved = read_json(path, {})
            if (saved.get("scheduled_start") == game["start"] and saved.get("checked_at")
                    and "active_reports" in saved and checked - instant(saved["checked_at"]) < NFL_ROLE_REFRESH_MAX_AGE):
                continue
            jobs[key] = game, cutoff, path

        def read(job):
            game, cutoff, path = job
            if self.clock() >= cutoff:
                return
            reports = _source(f"{game_key(game)} NFL role evidence", fetch, game, cutoff) or {}
            observed = self.clock()
            if observed <= cutoff:
                write_json(path, {"scheduled_start": game["start"], "checked_at": stamp(observed),
                                  "reports": reports.get("starters") or [], "active_reports": reports.get("actives") or []})

        _parallel(jobs, read, workers=4)

    def _save_slate(self, previous, games, date, sources):
        keep_from = date - timedelta(days=3)
        retained = sorted((game for game in games.values() if day(game["start"]) >= keep_from),
                          key=lambda game: (game["start"], game["sport"], game["id"]))
        latest = {"games": retained, "date": str(date), "sources": sources}
        if {key: value for key, value in previous.items() if key != "generated_at"} != latest:
            write_json(self.slate_path, {**latest, "generated_at": stamp(self.clock())})

    def morning(self):
        self.refresh(warm_history=True)

    def _pregame_windows(self, checked, until):
        slate = read_json(self.slate_path, {})
        if slate.get("date") != str(day(checked)):
            return []
        windows = []
        for game in slate.get("games", ()):
            if game["status"] != "upcoming" or day(game["start"]) != day(checked):
                continue
            cutoff = pregame_start(game) - FREEZE_LEAD
            opens = cutoff - MAX_CANDIDATE_AGE
            if checked >= cutoff or opens > until or self.journal.at("frozen", game):
                continue
            candidate = read_json(self.journal.working("candidates", game), {})
            captured = candidate.get("captured_at")
            if candidate.get("scheduled_start") == game["start"] and captured and opens <= instant(captured) <= cutoff:
                continue
            windows.append((opens, game_key(game), game["start"]))
        return windows

    def pregame_guard(self, *, wait=sleep):
        """Use one bounded follow-up pass when a forecast window opens shortly."""
        checked = self.clock()
        windows = self._pregame_windows(checked, checked + PREGAME_GUARD_WAIT)
        if not windows:
            return
        delay = (min(opens for opens, _, _ in windows) - checked).total_seconds()
        if delay > 0:
            LOG.info("Waiting %.0f seconds for the next pregame forecast window", delay)
            wait(delay)
        checked = self.clock()
        targets = {key: start for _, key, start in self._pregame_windows(checked, checked)}
        if targets:
            LOG.info("Refreshing %d games that still need an eligible pregame forecast", len(targets))
            self.refresh(pregame_targets=targets)

    def refresh(self, *, active_only=False, warm_history=False, forecast_upcoming=True, pregame_targets=None):
        started = self.clock()
        date = day(started)
        previous = read_json(self.slate_path, {})
        games = {game_key(game): game for game in previous.get("games", ())}
        sources = {sport: dict(status) for sport, status in previous.get("sources", {}).items()}
        fresh = previous.get("date") == str(date)
        if pregame_targets is not None:
            active_only = True
        if active_only and forecast_upcoming and pregame_targets is None:
            last_broad = read_json(self.broad_refresh_path, {}).get("started_at")
            if not fresh or not last_broad or started - instant(last_broad) >= BROAD_REFRESH_MAX_AGE:
                LOG.info("Whole-slate refresh is due during a pregame check")
                active_only = False
        selected = SPORTS
        if active_only and fresh:
            selected = sorted({game["sport"] for key, game in games.items()
                               if self._near_game(game, started)
                               and (pregame_targets is None or pregame_targets.get(key) == game["start"])})
            if not selected:
                LOG.info("No games near the pregame or closing window")
                return
        schedules = self._schedule(date, selected)
        unconfirmed = set()
        for sport, schedule in schedules.items():
            status = sources.setdefault(sport, {})
            status["schedule"] = "available" if schedule is not None else "unavailable"
            if schedule is None:
                continue
            complete = getattr(schedule, "complete", True)
            incoming = {game_key(game): game for game in schedule}
            for key, game in list(games.items()):
                if (game["sport"] == sport and day(game["start"]) == date and game["status"] == "upcoming"
                        and key not in incoming and not self.journal.at("frozen", game)):
                    if complete:
                        del games[key]
                    else:
                        unconfirmed.add(key)
            for key, game in incoming.items():
                games[key] = _working_game(games.get(key, {}), game)
        if not active_only:
            self._backfill_basketball_matchup_teams(games, date)

        entries, forecast_sports = {}, set()
        for key, game in games.items():
            if key in unconfirmed:
                continue
            start = instant(game["start"])
            ready = day(start) == date and (not active_only or self._near_game(game, started))
            if pregame_targets is not None:
                cutoff = pregame_start(game) - FREEZE_LEAD
                ready = ready and pregame_targets.get(key) == game["start"] and cutoff - MAX_CANDIDATE_AGE <= started < cutoff
            pre_cutoff = started <= start - FREEZE_LEAD
            if started >= start - FREEZE_LEAD:
                self._mark_boundaries(game, started)
            if not ready or game["status"] != "upcoming" or started >= start or schedules.get(game["sport"]) is None:
                continue
            if not forecast_upcoming:
                continue
            entries[key] = (game, pre_cutoff)
            if pre_cutoff:
                forecast_sports.add(game["sport"])

        split_games = self._split_games(entries, started, active_only, pregame_targets)
        if self.propline is not None:
            for game, _ in entries.values():
                if self._in_split_window(game, started) and SPLIT_CAPTURE not in game:
                    game[SPLIT_CAPTURE] = "no_eligible_forecast"
        history_sports = set(SPORTS) if warm_history else forecast_sports
        recent = [game for game in games.values() if date - timedelta(days=3) <= day(game["start"]) <= date]
        with ThreadPoolExecutor(max_workers=2) as pool:
            history_task = pool.submit(_parallel, {sport: sport for sport in history_sports},
                                       lambda sport: self._history(sport, date, recent), 4)
            splits_task = pool.submit(self._sportsbook_snapshot, split_games) if split_games else None
            event_lists, quotes = self._quotes(entries)
            histories = history_task.result()
            split_feed, split_observed = splits_task.result() if splits_task is not None else (None, None)
        for sport, event_list in event_lists.items():
            sources.setdefault(sport, {})["polymarket_us"] = "available" if event_list is not None else "unavailable"
        for sport, (history, _, _) in histories.items():
            sources.setdefault(sport, {})["historical_games"] = len(history)

        fit_histories, fcs_teams = _rating_histories(histories, [entries[key][0] for key in quotes])
        candidate_inputs = {}
        rating_groups = defaultdict(list)
        for key, (offered, quote_at, conditions, conditions_at) in quotes.items():
            game, _ = entries[key]
            start = instant(game["start"])
            if offered is not None:
                self.journal.save_quote(game, offered, quote_at)
            if game["sport"] not in histories or (offered is None and game.get("markets")):
                continue
            _, history_at, _ = histories[game["sport"]]
            captured = max(conditions_at, history_at)
            if captured <= start - FREEZE_LEAD:
                cohort = _rating_cohort(game, fcs_teams)
                candidate_inputs[key] = (offered or [], conditions or {}, captured, cohort)
                rating_groups[cohort].append((game, captured))

        def fit(cohort):
            group = rating_groups[cohort]
            upcoming = [game for game, _ in group]
            history = fit_histories[cohort]
            as_of = min(captured for _, captured in group)
            try:
                ratings = prepare_ratings(upcoming, history, as_of)
            except InsufficientHistory as error:
                LOG.info("%s forecast unavailable: %s", cohort, error)
                return None, None
            specialists = _source(f"{cohort} official score specialists", prepare_official_score_blend,
                                  upcoming, history, as_of)
            return ratings, specialists

        ratings = _parallel({sport: sport for sport in rating_groups}, fit, workers=3)

        calibration = read_json(self.calibration_path, {})
        prop_calibration = read_json(self.prop_calibration_path, {})
        rebuild_path = self.slate_path.with_name(REBUILD_FITS)
        rebuild_fits = read_json(rebuild_path, {}) if candidate_inputs else {}
        if candidate_inputs and (rebuild_fits.get("version") != REBUILD_VERSION
                                 or rebuild_fits.get("market_flow", {}).get("version") != FLOW_VERSION
                                 or rebuild_fits.get("sportsbook_splits", {}).get("version") != SPLIT_VERSION
                                 or not rebuild_fits.get("sportsbook_splits", {}).get("split_and_move")):
            rebuild_fits = self._learn_rebuild(self.journal.scan("frozen"), rebuild_path)
        updated_count = 0
        forecasts = {}
        minutes_trials = []
        independent_trials = []
        # Record games with the nearest cutoff first. Each candidate carries the
        # latest actual input time even when simulation finishes later.
        for key in sorted(candidate_inputs, key=lambda key: pregame_start(entries[key][0])):
            offered, conditions, captured, cohort = candidate_inputs[key]
            game, _ = entries[key]
            sport = game["sport"]
            observed = {name: value for name, value in game.items()
                        if name not in {"projection", "independent_projection", "visuals", "markets", "training", "shadow",
                                        "prop_shadow", "nfl_starter_shadow", "nfl_active_shadow", "nba_minutes_shadow",
                                        "pregame_inputs", "prop_ensemble", "rotation_preview", "after_cost", "independent_trial",
                                        "rebuild_context", "rebuild_candidate", "flow_candidate", "flow_receipt_version",
                                        "split_candidate", PRIVATE_PROPLINE_SPLITS,
                                        "model_version", "model_members", "model_revision",
                                        "injuries", "weather", "injury_coverage", "nuggets",
                                        "freeze", "captured_at"}}
            nfl_roles = (_source(f"{game_key(game)} saved role evidence", self._nfl_role_evidence, game)
                         if sport == "NFL" else None)
            cutoff = pregame_start(game) - FREEZE_LEAD
            prop_trial_window = (sport in {"NBA", "NFL"} and cutoff - MAX_CANDIDATE_AGE <= captured <= cutoff
                                 and any(market.get("category") == "player_props" for market in offered))
            minutes_inputs = {} if sport == "NBA" and pregame_targets is None and prop_trial_window else None
            trial_inputs = {} if cutoff - MAX_CANDIDATE_AGE <= captured < cutoff and offered else None
            fitted_ratings, specialists = ratings[cohort]
            view = _forecast_view(observed, offered, conditions, fit_histories[cohort],
                                  calibration.get(sport, {}), captured, fitted_ratings, nfl_roles=nfl_roles,
                                  prop_history=histories[sport][2], prop_calibration=prop_parameters(prop_calibration, sport),
                                  minutes_inputs=minutes_inputs, official=True, specialists=specialists,
                                  quote_available=quotes[key][0] is not None, trial_inputs=trial_inputs,
                                  score_revision="fcs-schedule-v1" if cohort == FCS_COHORT else None)
            ready_at = self.clock()
            if pregame_targets is not None and ready_at > cutoff:
                continue
            if self.propline is not None and self._in_split_window(game, captured):
                view[SPLIT_CAPTURE] = "no_eligible_forecast"
            if ready_at <= cutoff:
                view["flow_receipt_version"] = FLOW_VERSION
                context = _source(f"{key} rebuild context", rebuild_context, observed, conditions, captured, nfl_roles)
                if context:
                    view["rebuild_context"] = context
                if candidate := rebuild_forecast(view, rebuild_fits, captured):
                    view["rebuild_candidate"] = candidate
                if trial_inputs is not None and view["projection"]:
                    if flow := _source(f"{key} market-flow test", self._flow_receipt, view, offered, conditions,
                                       quotes[key][1], quotes[key][3], rebuild_fits.get("market_flow", {}), captured):
                        view["flow_candidate"] = flow
                    observed_at = self._split_observed(split_feed, sport, split_observed)
                    self._capture_split_candidate(view, game, split_feed, observed_at, captured,
                                                  rebuild_fits.get("sportsbook_splits", {}))
            if PRIVATE_PROPLINE_SPLITS not in view:
                if prior_board := read_private(game, self.propline_vault).get("board"):
                    save_private(view, self.propline_vault, prior_board)
            if view["projection"]:
                forecasts[key] = (captured, ready_at, view)
                if ready_at <= cutoff:
                    view["after_cost"] = qualify_after_cost(view["markets"], captured, cutoff)
                    if sport == "NFL":
                        shadow_conditions = {**conditions, **(nfl_roles or {})}
                        trial = _source(f"{game_key(game)} starter shadow", forecast_nfl_starter_shadow,
                                        observed, shadow_conditions, histories[sport][0], captured, view["markets"])
                        if trial and self.clock() <= cutoff:
                            view["nfl_starter_shadow"] = trial
                else:
                    view.pop("shadow", None)
                    view.pop("prop_shadow", None)
                    view.pop("nfl_active_shadow", None)
            games[key] = view
            self.journal.save_candidate(game, view, captured, ready_at=self.clock())
            if minutes_inputs and view["projection"] and self.clock() < cutoff:
                minutes_trials.append((game, observed, offered, conditions, captured, cutoff, view, minutes_inputs["draws"]))
            if trial_inputs and view["projection"] and self.clock() < cutoff:
                independent_trials.append((game, observed, offered, conditions, captured, cutoff, view, trial_inputs, cohort))
            updated_count += bool(view["projection"])
            self._mark_boundaries(game, self.clock())
        # Give every eligible game its live receipt before running the NBA comparison.
        for game, observed, offered, conditions, captured, cutoff, view, draws in minutes_trials:
            if self.clock() >= cutoff:
                continue
            trial = _source(f"{game_key(game)} recent team minutes test", forecast_nba_minutes_shadow,
                            observed, offered, conditions, histories["NBA"][0], captured, draws, view["markets"])
            if trial and self.clock() <= cutoff:
                view["nba_minutes_shadow"] = trial
                self.journal.save_candidate(game, view, captured)
        try:
            self._capture_independent_trials(independent_trials, histories, rating_groups, fit_histories)
        except (ArithmeticError, KeyError, OSError, RuntimeError, TypeError, ValueError) as error:
            LOG.warning("Independent forecast comparison unavailable: %s", error)
        split_sports = set()
        for key, game in games.items():
            if key not in unconfirmed:
                self._mark_boundaries(game, self.clock())
            if split_feed is not None and key not in unconfirmed and game["status"] == "upcoming":
                observed_at = self._split_observed(split_feed, game["sport"], split_observed)
                board = betting_splits(game, split_feed, observed_at, as_of=self.clock())
                if board.get("status") == "verified":
                    if self.propline is not None:
                        save_private(game, self.propline_vault, board)
                    else:
                        game["betting_splits"] = board
                    split_sports.add(game["sport"])
        if splits_task is not None:
            for sport in {game["sport"] for game in split_games if self.propline is None or
                          (split_feed or {}).get("checks", {}).get(game["sport"], {}).get("status") != "throttled"}:
                sources.setdefault(sport, {})["sportsbook_splits"] = "verified" if sport in split_sports else "unavailable"
        if self.propline is not None:
            counts = defaultdict(Counter)
            for game in games.values():
                if (status := game.get(SPLIT_CAPTURE)) and day(game["start"]) == date:
                    counts[game["sport"]][status] += 1
            for sport in SPORTS:
                status = sources.setdefault(sport, {})
                if states := counts.get(sport):
                    status[SPLIT_CAPTURE] = {"date": str(date), "games": dict(states)}
                else:
                    status.pop(SPLIT_CAPTURE, None)
        self.journal.trim_working(started)
        self._save_slate(previous, games, date, sources)
        if not active_only and forecast_upcoming and any(schedule is not None for schedule in schedules.values()):
            checked = self.clock()
            write_json(self.broad_refresh_path, {"started_at": stamp(started), "checked_at": stamp(checked)})
            lock_daily_play(self.journal, (games[key] for key in candidate_inputs), checked)
        LOG.info("Refreshed %d upcoming projections from %d scheduled games", updated_count, len(games))
        research = []
        for key, (offered, quoted_at, conditions, conditions_at) in quotes.items():
            game, _ = entries[key]
            forecast = forecasts.get(key)
            forecast_capture, forecast_ready = forecast[:2] if forecast else (None, None)
            cutoff = pregame_start(game) - FREEZE_LEAD
            news = news_observation(game, offered, quoted_at, conditions, conditions_at, forecast, cutoff=cutoff)
            if news is not None:
                self.journal.record_observation(game, news)
            observation = event_observation(game, offered, quoted_at, conditions, conditions_at,
                                            forecast_capture, forecast_ready)
            if observation is not None:
                self.journal.record_observation(game, observation)
                if offered:
                    research.append((game, offered))
        if candidate_inputs or research:
            _source("Polymarket US paper depth supplement", self._capture_paper_depth,
                    [games[key] for key in candidate_inputs], research=research)
        _source("NFL role shadow evidence", self._capture_nfl_role_evidence, entries, quotes)

    @staticmethod
    def _in_split_window(game, observed):
        cutoff = pregame_start(game) - FREEZE_LEAD
        return cutoff - MAX_CANDIDATE_AGE <= observed < cutoff

    def _split_games(self, entries, started, active_only, pregame_targets):
        games = tuple(game for game, _ in entries.values())
        if self.splits is not None:
            return games
        # Autopilot already serializes and persists the shared poll clock.
        # The separate safety-backup workflow reuses the encrypted board.
        if self.propline is None or pregame_targets is not None:
            return ()
        if not active_only:
            return games
        near_sports = {game["sport"] for game in games if self._in_split_window(game, started)}
        return tuple(game for game in games if game["sport"] in near_sports)

    @staticmethod
    def _split_observed(feed, sport, fallback):
        checked = ((feed or {}).get("checks", {}).get(sport) or {}).get("observed_at")
        return instant(checked) if checked else fallback

    def _sportsbook_snapshot(self, games):
        if self.propline is not None:
            snapshot = _source("PropLine betting splits", self.propline.fetch,
                               tuple(sorted({game["sport"] for game in games})), games=games, report_failures=True)
            if snapshot is not None:
                LOG.info("PropLine verified DraftKings splits for %d scheduled fixtures", len(snapshot.get("fixtures", {})))
        else:
            snapshot = _source("Sportsbook betting splits", self.splits.fetch)
            if snapshot and snapshot.get("source") == PROPLINE_SOURCE:
                return None, None
        return snapshot, self.clock()

    def _capture_split_candidate(self, view, prior, feed, observed, captured, fit):
        if self.propline is not None:
            candidate_clock = max(captured, observed) if observed is not None else captured
            probe = (betting_splits(view, feed, observed, as_of=candidate_clock)
                     if self._in_split_window(view, candidate_clock) else {"status": "unavailable"})
            prior_board = read_private(prior, self.propline_vault).get("board")
            board = probe if probe["status"] == "verified" else None
            status = "stale_split" if (probe["status"] == "stale" or
                                      (feed or {}).get("checks", {}).get(view["sport"], {}).get("status") == "stale"
                                      ) else "missing_split"
            if board is None and prior_board:
                earlier_observed = instant(prior_board["observed_at"])
                candidate_clock = max(captured, earlier_observed)
                if (self._in_split_window(view, candidate_clock)
                        and timedelta(0) <= candidate_clock - earlier_observed <= SPLIT_FRESHNESS
                        and timedelta(0) <= candidate_clock - instant(prior_board["as_of"]) <= SPLIT_FRESHNESS):
                    board = match_split_markets(prior_board, view["markets"])
                else:
                    status = "stale_split"
            if board:
                # The marker declares this a single-book test in the in-memory
                # view. Neither the board nor the test inputs enter it in plaintext.
                trial = {**view, PRIVATE_PROPLINE_SPLITS: True, "betting_splits": board}
                candidate = split_forecast(trial, fit, captured, available_at=candidate_clock)
                save_private(view, self.propline_vault, board, candidate)
                matches = {row.get("match") for row in board["markets"]}
                status = ("candidate" if candidate else next(
                    (label for match, label in (("exact", "no_eligible_quote"), ("different_line", "different_line"),
                                                ("different_terms", "different_terms")) if match in matches),
                    "no_market_match"))
            view[SPLIT_CAPTURE] = status
            return
        board = None
        if feed is not None and observed <= captured:
            current = betting_splits(view, feed, observed, as_of=captured)
            if current.get("status") == "verified":
                board = current
        if board is None and view.get("betting_splits"):
            board = match_split_markets(view["betting_splits"], view["markets"])
        if board:
            view["betting_splits"] = board
            if candidate := split_forecast(view, fit, captured):
                view["split_candidate"] = candidate

    def _flow_receipt(self, view, offered, conditions, quoted_at, conditions_at, fit, captured):
        observations = list(self.journal.game_observations(view))
        if current := event_observation(view, offered, quoted_at, conditions, conditions_at):
            observations.append(current)
        return flow_forecast(view, observations, fit, captured)

    def _capture_independent_trials(self, trials, histories, rating_groups, fit_histories):
        # All live candidates are already saved. Record a comparison only if
        # it finishes before the same cutoff as the live forecast.
        specialists = {}
        for game, observed, markets, conditions, captured, cutoff, view, inputs, cohort in trials:
            if self.clock() >= cutoff:
                continue
            sport = game["sport"]
            if cohort not in specialists:
                group = rating_groups[cohort]
                specialists[cohort] = _source(f"{cohort} independent score test", prepare_official_score_blend,
                                               [game for game, _ in group], fit_histories[cohort],
                                               min(at for _, at in group), adjusted=True)
            scores = _source(f"{game_key(game)} independent score probabilities", candidate_score_probabilities,
                             observed, markets, specialists[cohort], inputs) or {}
            props = {}
            if sport in {"NBA", "NFL"} and self.clock() < cutoff:
                prop_history = histories[sport][2] or histories[sport][0]
                props = _source(f"{game_key(game)} independent player probabilities", candidate_prop_probabilities,
                                observed, markets, prop_history, conditions, captured,
                                inputs.get("simulation")) or {}
            ready = self.clock()
            if ready <= cutoff and (trial := trial_receipt(view["markets"], {**scores, **props}, captured, ready)):
                view["independent_trial"] = trial
                self.journal.save_candidate(game, view, captured, ready_at=ready)

    def _capture_paper_depth(self, games, *, research=()):
        fetch = getattr(self.markets, "fetch_bbo", None)
        if not callable(fetch):
            return
        observed = self.clock()
        selections, candidates = {}, {}
        for game, market in self._research_books(research, observed):
            slug = market["slug"]
            if slug in selections or len(selections) < RESEARCH_BOOK_LIMIT:
                selections.setdefault(slug, []).append((game, market, None, observed, pregame_start(game)))
        for game in sorted(games, key=lambda game: (game["start"], game["sport"], str(game["id"]))):
            cutoff = pregame_start(game) - FREEZE_LEAD
            if not cutoff - MAX_CANDIDATE_AGE <= observed < cutoff or game["status"] != "upcoming":
                continue
            candidate = read_json(self.journal.working("candidates", game))
            if not candidate or candidate["scheduled_start"] != game["start"]:
                continue
            captured = instant(candidate["captured_at"])
            if not cutoff - MAX_CANDIDATE_AGE <= captured <= observed or self.journal.at("frozen", game):
                continue
            key = game_key(game)
            candidates[key] = (game, candidate)
            saved = self.journal.candidate_paper_depth(game, candidate).get("quotes", {})
            policy = (candidate["game"].get("after_cost") or {}).get("entries", {})

            def priority(pair):
                market, side = pair
                return -policy.get(str(market["id"]), {}).get("net_edge", side.get("edge") or 0)

            for market, side in sorted(depth_targets(candidate, observed, cutoff), key=priority):
                identifier, slug = str(market["id"]), market["slug"]
                if identifier not in saved and (slug in selections or len(selections) < PAPER_DEPTH_BATCH):
                    selections.setdefault(slug, []).append((game, market, side, captured, cutoff))

        def lookup(slug):
            latest = self.clock()
            if not any(latest < selection[-1] for selection in selections[slug]):
                return None
            try:
                return _source(f"{slug} Polymarket US best bid and offer", fetch, slug, timeout=PAPER_DEPTH_TIMEOUT)
            except HTTPException as error:
                LOG.warning("%s Polymarket US best bid and offer unavailable: %s", slug, error)
                return None

        supplements = defaultdict(dict)
        for slug, bbo in _parallel({slug: slug for slug in selections}, lookup, workers=PAPER_DEPTH_WORKERS).items():
            if not bbo or not bbo.get("quoted_at"):
                continue
            try:
                received = instant(bbo["quoted_at"])
            except (TypeError, ValueError):
                continue
            if received > self.clock():
                continue
            observed_markets = set()
            for game, market, side, captured, cutoff in selections[slug]:
                key, market_id = game_key(game), str(market["id"])
                if (key, market_id) not in observed_markets:
                    observed_markets.add((key, market_id))
                    if observation := book_observation(game, market, bbo, received):
                        self.journal.record_observation(game, observation)
                if side is not None and (evidence := depth_evidence(market, side, bbo, captured, cutoff)) is not None:
                    supplements[key][market_id] = evidence
        for key, quotes in supplements.items():
            self.journal.save_paper_depth(*candidates[key], quotes)

    def _research_books(self, research, observed):
        picks, controls = [], defaultdict(list)
        for game, offered in sorted(research, key=lambda pair: (pair[0]["start"], game_key(pair[0]))):
            window = observation_window(game, observed)
            if window is None:
                continue
            frozen = self.journal.at("frozen", game)
            baseline = frozen["game"]["markets"] if frozen else offered
            retained = {str(market["id"]): market.get("slug") for market in baseline}
            comparable = [market for market in offered if market.get("slug") and
                          retained.get(str(market["id"])) == market["slug"]]
            if frozen and window in {15, 5} and observed >= instant(frozen["cutoff"]):
                policy = (frozen["game"].get("after_cost") or {}).get("entries", {})
                eligible = [market for market in comparable if str(market["id"]) in policy]
                eligible.sort(key=lambda market: -policy[str(market["id"])]["net_edge"])
                picks.extend((game, market) for market in eligible[:LATE_PICK_BOOK_LIMIT])
            main = {market["family"]: market for market in comparable
                    if market.get("family") in {"moneyline", "spread", "total"}}
            if main:
                # Each league gets a first look, even on large college slates.
                # Rotate the first control by fixture so every family gets sampled.
                by_family = [main[family] for family in ("moneyline", "spread", "total") if family in main]
                rotation = sum(ord(char) for char in str(game["id"])) % len(by_family)
                controls[game["sport"]].extend((game, market) for market in by_family[rotation:] + by_family[:rotation])
            props = [market for market in comparable if market.get("category") == "player_props" and market.get("main") is not False]
            if props and game["sport"] in {"NBA", "NFL"}:
                controls[game["sport"]].insert(1 if main else 0, (game, min(props, key=lambda market: str(market["id"]))))
        selected = picks[:LATE_PICK_BOOK_LIMIT]
        tracked = {(game_key(game), str(market["id"])) for game, market in selected}
        # Interleave leagues with the same five-book budget. Late selections keep priority.
        candidates = [[pair for pair in controls[sport] if (game_key(pair[0]), str(pair[1]["id"])) not in tracked]
                      for sport in SPORTS if sport in controls]
        selected.extend(pair for pairs in zip_longest(*candidates) for pair in pairs if pair is not None)
        return selected[:RESEARCH_BOOK_LIMIT]

    @staticmethod
    def _near_game(game, when):
        if game["status"] in {"canceled", "postponed"}:
            return False
        return -timedelta(minutes=30) <= instant(game["start"]) - when <= PREGAME_WINDOW

    def _mark_boundaries(self, game, observed):
        if instant(game["start"]) - FREEZE_LEAD <= observed and game["status"] not in {"canceled", "postponed"}:
            frozen = self.journal.freeze(game, observed)
            if frozen and self.propline is not None and (SPLIT_CAPTURE in game or frozen["recorded_at"] == stamp(observed)):
                if frozen["status"] == "MISSED":
                    game[SPLIT_CAPTURE] = "no_freeze"
                else:
                    state = frozen["game"].get(SPLIT_CAPTURE, "no_split_receipt")
                    game[SPLIT_CAPTURE] = "frozen" if state == "candidate" else state
        self.journal.close(game, observed)

    def grade(self):
        self.refresh(forecast_upcoming=False)
        checked = self.clock()
        slate = read_json(self.slate_path, {})
        latest = {game_key(game): game for game in slate.get("games", ())}
        retries = read_json(self.retries_path, {})
        pending = []
        frozen_records = list(self.journal.scan("frozen"))
        for frozen in frozen_records:
            game = frozen["game"]
            key = game_key(game)
            if instant(game["start"]) + timedelta(hours=1) > checked and latest.get(key, {}).get("status") not in {
                "final", "canceled", "postponed"
            }:
                continue
            grades = self.journal.grades(game) or {}
            settled = grades.get("markets", {})
            game_complete = grades.get("verified_final") or grades.get("status") == "canceled"
            if game_complete and all(str(row["id"]) in settled for row in game["markets"]):
                retries.pop(key, None)
                continue
            retry = retries.get(key, {})
            if "after" not in retry or instant(retry["after"]) <= checked:
                pending.append((retry.get("after", game["start"]), key, latest.get(key, game), frozen, settled))
        work = {key: (game, frozen, settled) for _, key, game, frozen, settled in sorted(pending)[:GRADE_BATCH]}
        finished = _parallel(work, lambda job: self._grade_game(*job), workers=5)
        counts = sum(value[0] for value in finished.values())
        for key, (_, complete) in finished.items():
            if complete:
                retries.pop(key, None)
            else:
                attempt = retries.get(key, {}).get("count", 0) + 1
                next_check = checked + GRADE_RETRY * min(48, 2 ** min(attempt - 1, 6))
                retries[key] = {"count": attempt, "after": stamp(next_check)}
        write_json(self.retries_path, retries)
        self._grade_daily_plays(latest, checked)
        path = self.slate_path.with_name(REBUILD_FITS)
        if counts or any(complete for _, complete in finished.values()) or read_json(path, {}).get("version") != REBUILD_VERSION:
            self._learn_rebuild(frozen_records, path)
        LOG.info("Recorded %d contract grades across %d reviewed games", counts, len(work))

    def _grade_daily_plays(self, latest, checked):
        path = self.retries_path.with_name("daily_play_retries.json")
        retries = read_json(path, {})
        pending = []
        for pick in daily_plays(self.journal):
            if daily_grade(self.journal, pick):
                retries.pop(pick["date"], None)
                continue
            fixture = {"sport": pick["sport"], "id": pick["game_id"]}
            status = latest.get(game_key(fixture), {}).get("status")
            if instant(pick["start"]) + timedelta(hours=1) > checked and status not in TERMINAL_STATUSES:
                continue
            retry = retries.get(pick["date"], {})
            if not retry or instant(retry["after"]) <= checked:
                pending.append((retry.get("after", pick["start"]), pick["date"], pick))
        for _, date_key, pick in sorted(pending)[:3]:
            grade = grade_daily_play(
                self.journal, pick,
                lambda game: _source(f"{game_key(game)} daily play final", self.sports.details, game),
                lambda slug: _source(f"{slug} daily play settlement", self.markets.fetch_settlement, slug),
                self.clock(),
            )
            if grade:
                retries.pop(date_key, None)
            else:
                attempts = retries.get(date_key, {}).get("attempts", 0) + 1
                retries[date_key] = {"attempts": attempts, "after": stamp(checked + GRADE_RETRY * min(48, 2 ** min(attempts - 1, 6)))}
        if retries or path.is_file():
            write_json(path, retries)

    def _learn_rebuild(self, frozen_records, path):
        def results():
            for frozen in frozen_records:
                if (official := current_official(frozen)) is not None:
                    game = official["game"]
                    if final := self.journal.at("verified_finals", game):
                        yield official, self.journal.grades(game), final

        entries = list(results())
        observed = self.clock()
        def archived_inputs():
            for frozen, grades, final in entries:
                quotes = (row for row in self.journal.game_observations(frozen["game"])
                          if row.get("kind") in {"event", "book"})
                if row := archived_flow_entry(frozen, grades, final, quotes):
                    yield row

        payload = _latest_fits(rebuild_learning(entries, observed=observed))
        payload["market_flow"] = _latest_fits(flow_learning(entries, observed=observed, training_entries=archived_inputs()))
        private_entries = with_private_splits(entries, self.propline_vault)
        split_report = split_learning(private_entries, observed=observed)
        payload["sportsbook_splits"] = {**_latest_fits(split_report),
                                         "split_and_move": _latest_fits(split_report["split_and_move"])}
        write_json(path, payload)
        return payload

    def _grade_game(self, latest, frozen, settled):
        game = frozen["game"]
        details = _source(f"{game_key(game)} official final", self.sports.details, latest)
        if not details or details.get("status") not in {"final", "canceled", "postponed"}:
            return 0, False
        if any(str(details[side]["id"]) != str(game[side]["id"]) for side in ("away", "home")):
            LOG.error("%s teams changed before settlement", game_key(game))
            return 0, False
        source_final = details.get("verified_final", False)
        if source_final:
            actual = {field: details["score"][field] for field in ("away", "home")}
            final_observed = stamp(self.clock())
            self.journal.record("grades", game, {"game_id": game["id"], "sport": game["sport"],
                                "verified_final": True, "status": "final", "recorded_at": final_observed, "actual": actual,
                                "source": details.get("details_source")})
            training_keys = ("id", "sport", "start", "status", "away", "home", "score", "neutral", "conference_game",
                             "venue", "season", "week", "season_type", "final_at", "players", "details_source")
            training = {key: details[key] for key in training_keys if key in details}
            self.journal.record("verified_finals", game, {**training, "observed_at": final_observed})
        if details.get("status") == "final" and not source_final:
            return 0, False

        def settle(market):
            outcome = grade_market(details, market, allow_verified_box=source_final)
            if outcome is None and market.get("slug"):
                official = _source(f"{market['id']} Polymarket US settlement", self.markets.fetch_settlement, market["slug"])
                if official is not None:
                    outcome = grade_market(details, market, official)
            return outcome

        unresolved = {str(market["id"]): market for market in game["markets"] if str(market["id"]) not in settled}
        grades = _parallel(unresolved, settle, workers=4)
        count = 0
        for outcome in grades.values():
            if outcome is not None:
                self.journal.record_market_grade(game, {**outcome, "recorded_at": stamp(self.clock())})
                count += 1
        complete = bool((source_final or details.get("status") == "canceled")
                        and len(settled) + count == len(game["markets"]))
        if complete and not source_final:
            self.journal.record("grades", game, {"game_id": game["id"], "sport": game["sport"],
                                "status": "canceled", "recorded_at": stamp(self.clock()), "actual": "Canceled",
                                "source": details.get("details_source")})
        return count, complete

    def audit(self):
        rows = []
        for frozen in self.journal.scan("frozen"):
            game = frozen["game"]
            rows.extend(ledger_rows(frozen, self.journal.grades(game), self.journal.at("closing", game)))
        old = read_json(self.calibration_path, {})
        prior_audits = read_json(self.calibration_audit_path, {})
        observed = self.clock()
        fitted, audits = fit_parameters([row for row in rows if row.get("category") != "player_props"
                                         and not row.get("forecasts", {}).get("model_version")],
                                        observed=observed, previous=old, previous_audits=prior_audits)
        props = fit_prop_calibration(rows, observed=observed, previous=read_json(self.prop_calibration_path, {}))
        write_json(self.calibration_path, fitted)
        write_json(self.calibration_audit_path, audits)
        write_json(self.prop_calibration_path, props)
        changes = sum(parameters != old.get(sport, {}).get(family)
                      for sport, groups in fitted.items() for family, parameters in groups.items())
        LOG.info("Audited %d frozen contract sides; updated %d sport/family calibration groups",
                 len(rows), changes)
