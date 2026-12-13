"""Push current matchup splits to the private display cache after capture."""

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import json
import logging
import os
from pathlib import Path
import re
from urllib.error import HTTPError
from urllib.parse import parse_qs, quote, urlsplit
from urllib.request import Request, build_opener

from pipeline.common import SPORTS, json_bytes, now, read_json
from pipeline.ledger.journal import Journal
from pipeline.ledger.propline_evidence import SOURCE, read_private
from pipeline.ledger.propline_vault import PropLineVault
from pipeline.publish import _game
from pipeline.publish.splits_endpoint import display_origin
from pipeline.sources.sportsbook_splits import FRESHNESS, FAMILIES, _NoRedirect, _iso, _time


LOG = logging.getLogger(__name__)
MAX_PAYLOAD_BYTES = 512_000
JWT = re.compile(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+){2}")
MATCHUP_ID = re.compile(r"[0-9]{1,30}")


def _identity(game):
    sport, identifier = game.get("sport"), str(game.get("id", ""))
    start = _time(game.get("start"))
    teams = tuple(str((game.get(side) or {}).get("id", "")) for side in ("home", "away"))
    if not (sport in SPORTS and start and all(MATCHUP_ID.fullmatch(i) for i in (identifier, *teams))
            and teams[0] != teams[1]):
        return None
    return sport, identifier, start, *teams


def _matched_rows(public, public_as_of, board, checked, start):
    observed = _time(board.get("observed_at"))
    if (board.get("status") != "verified" or board.get("source") != SOURCE or observed is None
            or _time(board.get("as_of")) != public_as_of):
        return
    if not observed <= checked or not observed < start:
        return
    for row in board.get("markets", ()):
        family = row.get("family")
        as_of = _time(row.get("as_of"))
        view = public.get(family)
        sides = row.get("reported_sides")
        if (row.get("provider_id") != "draftkings" or row.get("kind") != "book" or not sides
                or view is None or not as_of or as_of != _time(view.get("as_of"))
                or as_of > observed or checked - as_of > FRESHNESS):
            continue
        yield {"family": family, "line": row["line"], "as_of": _iso(as_of), "sides": sides,
               "match": view["match"], "market_id": view["market_id"]}


def display_boards(working, released, journal, vault, checked):
    """Select individual, advertised market rows from a verified private capture."""
    games = {_identity(game): game for game in working.get("games", ()) if game.get("status") == "upcoming"}
    books = defaultdict(dict)
    for shown in released.get("games", ()):
        key = _identity(shown)
        if key is None or key not in games or shown.get("status") != "upcoming":
            continue
        sport, identifier, start, home, away = key
        insight = shown.get("propline_split_insight") or {}
        insight_at = _time(insight.get("as_of"))
        if insight.get("source") != SOURCE or insight_at is None or not checked < start:
            continue
        public = {row["family"]: row for row in insight.get("markets", ()) if row.get("family") in FAMILIES}
        game = games[key]
        frozen = journal.at("frozen", game) or {}
        views = (game, frozen.get("game"))
        rows = {}
        for view in views:
            if not view or _identity(view) != key:
                continue
            board = read_private(view, vault).get("board") or {}
            for row in _matched_rows(public, insight_at, board, checked, start):
                rows.setdefault(row["family"], row)
        if rows:
            books[sport][identifier] = {"sport": sport, "game_id": identifier, "start": _iso(start),
                                       "home_id": home, "away_id": away, "source": SOURCE,
                                       "markets": list(rows.values())}
    return books


def _matchup_views(working, journal, vault, checked):
    views = []
    for game in working.get("games", ()):
        if game.get("status") != "upcoming" or not (start := _time(game.get("start"))) or start <= checked:
            continue
        frozen = journal.at("frozen", game)
        if frozen and frozen.get("scheduled_start") != game["start"]:
            frozen = None
        if game.get("propline_private") or (frozen and frozen["game"].get("propline_private")):
            view, _ = _game(game, frozen, vault)
            views.append(view)
    return {"games": views}


def _github_id_token(opener, audience):
    address = os.getenv("ACTIONS_ID_TOKEN_REQUEST_URL", "")
    credential = os.getenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "")
    try:
        url = urlsplit(address)
        if (url.scheme != "https" or not url.hostname or not url.hostname.endswith(".actions.githubusercontent.com")
                or url.username is not None or url.password is not None or url.port not in (None, 443)
                or url.fragment or not url.path or "audience" in parse_qs(url.query, keep_blank_values=True)
                or not re.fullmatch(r"[!-~]{1,12000}", credential)):
            return None
        separator = "&" if url.query else "?"
        request = Request(f"{address}{separator}audience={quote(audience, safe='')}", headers={"Accept": "application/json"})
        request.add_unredirected_header("Authorization", f"Bearer {credential}")
        with opener.open(request, timeout=4) as response:
            token = json.loads(response.read(16_001)).get("value")
        return token if isinstance(token, str) and len(token) < 12_000 and JWT.fullmatch(token) else None
    except (OSError, TypeError, ValueError, AttributeError):
        return None


def _upload(opener, origin, token, sport, fixtures):
    body = json_bytes({"fixtures": fixtures})
    if len(body) > MAX_PAYLOAD_BYTES:
        LOG.warning("PropLine display board for %s exceeded its request limit", sport)
        return
    request = Request(f"{origin}/v1/ingest/{sport}", data=body, method="PUT", headers={
        "Content-Type": "application/json", "User-Agent": "MentalModels/1.0",
    })
    request.add_unredirected_header("Authorization", f"Bearer {token}")
    try:
        with opener.open(request, timeout=4) as response:
            LOG.info("PropLine display cache acknowledged %s (%d eligible matchups, HTTP %d)",
                     sport, len(fixtures), response.status)
    except HTTPError as error:
        LOG.warning("PropLine display cache rejected %s (HTTP %d)", sport, error.code)
    except (OSError, ValueError):
        LOG.warning("PropLine display cache is unreachable for %s", sport)


def publish_display_cache(state, site=None):
    configured_url = os.getenv("MM_PROPLINE_DISPLAY_URL", "")
    if not configured_url:
        return
    origin = display_origin(configured_url)
    vault = PropLineVault.from_env()
    if origin is None or vault is None:
        LOG.warning("PropLine display cache configuration is incomplete")
        return
    checked = now()
    try:
        working = read_json(state / "working" / "slate.json", {})
        journal = Journal(state)
        matched = (read_json(site / "data" / "slate.json", {}) if site
                   else _matchup_views(working, journal, vault, checked))
        boards = display_boards(working, matched, journal, vault, checked)
    except (OSError, ValueError, TypeError, KeyError):
        LOG.warning("PropLine display cache could not read verified matchup captures")
        return
    if boards:
        opener = build_opener(_NoRedirect())
        token = _github_id_token(opener, origin)
        if token is None:
            LOG.warning("PropLine display cache could not authenticate this GitHub Actions job")
            return
        with ThreadPoolExecutor(max_workers=len(SPORTS)) as workers:
            list(workers.map(lambda item: _upload(opener, origin, token, *item), boards.items()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--site", type=Path)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    publish_display_cache(args.state, args.site)


if __name__ == "__main__":
    main()
