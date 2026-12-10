"""Publication-time-verified league and conference player availability."""

from datetime import datetime, timedelta
from functools import lru_cache, partial
from html import unescape
import re
from threading import Lock
from time import monotonic
from zoneinfo import ZoneInfo

from pipeline.common import SourceError, instant, now, stamp

from .cfb_availability import cfp_availability
from .college_availability import CONFERENCE_REPORTS, documented_player_name, load_conference_report, match_conference_report
from .gamebooks import pdf_text

EASTERN = ZoneInfo("America/New_York")
NFL_URL = "https://www.nfl.com/injuries/"
ESPN_NFL = "https://site.api.espn.com/apis/site/v2/sports/football/nfl/summary"
HALF_GAME_ABSENCES = {"out (1st half)", "out (first half)", "out - (1st half)"}
CONFERENCE_CACHE_SECONDS = 90
NBA_ALIASES = {"WSH": "WAS", "UTAH": "UTA", "NO": "NOP", "SA": "SAS", "NY": "NYK",
               "GS": "GSW", "BKN": "BKN", "BRK": "BKN", "PHO": "PHX"}
STATUS = {
    "active": (1., 0.), "available": (1., 0.), "probable": (.9, .12),
    "questionable": (.55, .17), "doubtful": (.15, .06), "out": (0., 0.),
    "game time decision": (.5, .16), "inactive": (0., 0.),
    "injured reserve": (0., 0.), "suspension": (0., 0.), "suspended": (0., 0.),
    "out (1st half)": (1., 1.), "out (first half)": (1., 1.), "out - (1st half)": (1., 1.),
}
NBA_STATUSES = r"Game[ -]Time Decision|Questionable|Doubtful|Available|Probable|Out|Active"
REPORT_LINK = re.compile(
    r"https://ak-static\.cms\.nba\.com/referee/injury/Injury-Report_(\d{4}-\d{2}-\d{2})_(\d{2})_(\d{2})([AP]M)\.pdf"
)
NFL_TABLE = re.compile(
    r'd3-o-section-sub-title"><span>([^<]+)</span>.*?<table\b[^>]*d3-o-reports--detailed[^>]*>(.*?)</table>',
    re.S,
)


def name_key(value):
    return re.sub(r"[^\w]", "", str(value or "").casefold()).replace("_", "")


def _plain(value):
    return " ".join(unescape(re.sub(r"<[^>]*>", " ", str(value or ""))).split())


def _status(value):
    name = re.sub(r"game[ -]time", "Game Time", str(value or "").strip(), flags=re.I)
    return name, STATUS.get(name.casefold())


def _entry(name, status, team, source, reported_at, *, player_id=None, position=None, reason=None, college=False):
    status, probabilities = _status(status)
    if not name or probabilities is None:
        return None
    play, limited = probabilities
    return {
        "id": str(player_id) if player_id else None, "name": name, "team_id": team["id"],
        "team": team["name"], "status": status, "source": source, "reported_at": reported_at,
        "position": position, "reason": reason, "play_probability": play,
        "limited_probability": limited,
        **({"participation_fraction": .5} if college and status.casefold() in HALF_GAME_ABSENCES else {}),
    }


def _coverage(state, message, source=None, **evidence):
    return {"state": state, "message": message, "source": source, **evidence}


def _nba_pdf_links(html, cutoff):
    pairs = {}
    for match in REPORT_LINK.finditer(html):
        date, hour, minute, period = match.groups()
        published = datetime.strptime(f"{date} {hour}:{minute}{period}", "%Y-%m-%d %I:%M%p").replace(tzinfo=EASTERN)
        if timedelta() <= cutoff - published <= timedelta(hours=27):
            pairs[published] = match.group(0)
    return sorted(pairs.items(), reverse=True)


def _nba_report(text, game, source, published):
    kickoff = instant(game["start"]).astimezone(EASTERN)
    matchup = "@".join(NBA_ALIASES.get(str(game[side].get("abbr") or "").upper(),
                                      str(game[side].get("abbr") or "").upper())
                       for side in ("away", "home"))
    teams = {name_key(game[side]["name"]): game[side] for side in ("away", "home")}
    game_date, current_match, team = None, None, None
    present, pending, rows = set(), set(), []
    statuses = rf"^(.+?)\s{{2,}}({NBA_STATUSES})(?:\s{{2,}}(.*))?$"
    for line in text.splitlines():
        cells = re.split(r"\s{2,}", line.strip())
        if not cells or not cells[0]:
            continue
        if re.fullmatch(r"\d{2}/\d{2}/\d{4}", cells[0]):
            game_date = datetime.strptime(cells.pop(0), "%m/%d/%Y").date()
            current_match, team = None, None
        if cells and re.fullmatch(r"\d{1,2}:\d{2} \(ET\)", cells[0]):
            cells.pop(0)
        if cells and re.fullmatch(r"[A-Z]{2,4}@[A-Z]{2,4}", cells[0]):
            current_match, team = cells.pop(0), None
        if game_date != kickoff.date() or current_match != matchup or not cells:
            continue
        maybe_team = teams.get(name_key(cells[0]))
        if maybe_team:
            team = maybe_team
            present.add(team["id"])
            cells.pop(0)
        if not team:
            continue
        if any("NOT YET SUBMITTED" in cell for cell in cells):
            pending.add(team["id"])
            continue
        parsed = re.fullmatch(statuses, "  ".join(cells), re.I)
        if not parsed:
            continue
        player, status, reason = parsed.groups()
        if "," in player:
            last, first = player.split(",", maxsplit=1)
            player = f"{first.strip()} {last.strip()}"
        record = _entry(player, status, team, source, stamp(published), reason=reason)
        if record:
            rows.append(record)
    if not present:
        return None
    covered = present - pending
    complete = len(covered) == 2
    coverage = _coverage("official" if complete else "partial",
                         "NBA injury report" if complete else "NBA injury report is available for part of this matchup.",
                         source, reported_at=stamp(published), covered_team_ids=sorted(covered))
    return rows, coverage


def _nfl_matchup_inactives(html, game, source):
    headings = re.split(r"<h[2-4]\b[^>]*>(.*?)</h[2-4]>", html, flags=re.S | re.I)
    by_team = {key: game[side] for side in ("away", "home") for key in
               (name_key(game[side]["name"]), name_key(game[side]["name"].split()[-1]))}
    rows = []
    for idx in range(1, len(headings), 2):
        heading = name_key(_plain(headings[idx]))
        team = by_team.get(heading)
        if team is None:
            continue
        section = headings[idx + 1]
        listing = re.search(r"<ul\b[^>]*>(.*?)</ul>", section, re.S | re.I)
        if not listing:
            continue
        for info in re.findall(r"<li\b[^>]*>(.*?)</li>", listing.group(1), re.S | re.I):
            player = _plain(info)
            player = re.sub(r"^(?:QB|RB|FB|WR|TE|OT|OL|OG|LG|RG|LT|RT|C|G|T|DT|NT|DE|DL|LB|ILB|OLB|EDGE|CB|DB|S|FS|SS|K|P|LS)\s+", "", player, flags=re.I)
            player = re.sub(r"\s+\(emergency[^)]+\)\s*$", "", player, flags=re.I)
            item = _entry(player, "Inactive", team, source, stamp(now()))
            if item:
                rows.append(item)
    return rows


def _nfl_inactives_url(game):
    if not game.get("week") or not game.get("season") or int(game["week"]) not in range(1, 19):
        return None
    kickoff = instant(game["start"]).astimezone(EASTERN)
    base = f"https://www.nfl.com/news/"
    week = int(game["week"])
    if kickoff.weekday() == 6:
        return f"{base}nfl-week-{week}-inactives-players-ruled-out-sunday-{int(game['season'])}-season"
    if kickoff.weekday() not in {0, 3}:
        return None
    weekday = kickoff.strftime("%A").lower()
    teams = [re.sub(r"[^a-z0-9]+", "-", game[side]["name"].lower()).strip("-") for side in ("away", "home")]
    return f"{base}week-{week}-{weekday}-night-inactives-{teams[0]}-at-{teams[1]}"


class Availability:
    def __init__(self, client):
        self.client = client
        self._conference_locks = {feed: Lock() for sources in CONFERENCE_REPORTS.values() for feed in sources.values()}
        self._conference_cache = {}

    @lru_cache(maxsize=4)
    def _text(self, url):
        return self.client.get_text(url)

    @lru_cache(maxsize=5)
    def _pdf(self, url):
        return pdf_text(self.client.get_bytes(url))

    def _nba(self, game, cutoff):
        season = int(game.get("season") or instant(game["start"]).astimezone(EASTERN).year)
        source = f"https://official.nba.com/nba-injury-report-{season - 1}-{season % 100:02d}-season/"
        for published, url in _nba_pdf_links(self._text(source), cutoff)[:3]:
            try:
                parsed = _nba_report(self._pdf(url), game, url, published)
            except (SourceError, OSError, ValueError):
                continue
            if parsed:
                return parsed
        return [], _coverage("pending", "The NBA has not published a verified report for this matchup.", source)

    def _nfl(self, game, cutoff):
        source = f"{ESPN_NFL}?event={game['id']}"
        rows = {}
        teams = {str(game[side]["id"]): game[side] for side in ("away", "home")}
        covered = set()
        observed = None
        try:
            official = self._text(NFL_URL)
            observed = stamp(now())
            title = re.search(r"<title>[^<]*Week\s+(\d+)\s+of the\s+(\d{4})\s+Season", official, re.I)
            if title and int(title.group(1)) == game.get("week") and int(title.group(2)) == game.get("season"):
                for name, table in NFL_TABLE.findall(official):
                    heading = name_key(_plain(name))
                    matches = [team for team in teams.values() if heading and heading in {
                        name_key(team["name"]), name_key(team["name"].split()[-1]),
                    }]
                    if len(matches) != 1:
                        continue
                    team, = matches
                    covered.add(str(team["id"]))
                    for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", table, re.S):
                        fields = [_plain(value) for value in re.findall(r"<td\b[^>]*>(.*?)</td>", row, re.S)]
                        if len(fields) == 5:
                            player, position, reason, practice, status = fields
                            item = _entry(player, status, team, NFL_URL, stamp(cutoff), position=position, reason=reason)
                            if item:
                                rows[team["id"], name_key(player)] = item
        except (SourceError, OSError, ValueError):
            pass
        try:
            data = self.client.get_json(ESPN_NFL, {"event": game["id"]})
            if str((data.get("header") or {}).get("id")) == str(game["id"]):
                for group in data.get("injuries", []):
                    team = teams.get(str((group.get("team") or {}).get("id")))
                    if not team:
                        continue
                    for injury in group.get("injuries", []):
                        published = injury.get("date")
                        if not published or not timedelta() <= cutoff - instant(published) <= timedelta(days=7):
                            continue
                        player = injury.get("athlete") or {}
                        name = player.get("displayName")
                        key = team["id"], name_key(name)
                        item = _entry(name, injury.get("status"), team, source, published,
                                      player_id=player.get("id"), position=(player.get("position") or {}).get("abbreviation"),
                                      reason=(injury.get("details") or {}).get("type"))
                        if item and (key not in rows or item["status"].lower() in {"inactive", "active"}):
                            rows[key] = item
        except (SourceError, OSError, ValueError):
            pass
        link = _nfl_inactives_url(game)
        if link and game.get("season_type") in {2, "2"} and 0 <= (instant(game["start"]) - cutoff).total_seconds() <= 10800:
            try:
                for item in _nfl_matchup_inactives(self._text(link), game, link):
                    rows[item["team_id"], name_key(item["name"])] = item
            except (SourceError, OSError, ValueError):
                pass
        complete = covered == set(teams)
        return list(rows.values()), _coverage(
            "official" if complete else "partial" if covered or rows else "pending",
            "NFL week injury report covers both teams." if complete else
            "Availability reports cover part of this matchup." if covered or rows else
            "No verified game availability reports are available yet.",
            NFL_URL if covered else source,
            observed_at=observed if covered else None, covered_team_ids=sorted(covered),
        )

    def for_game(self, game):
        cutoff = now()
        try:
            if game["sport"] == "NBA":
                rows, coverage = self._nba(game, cutoff)
            elif game["sport"] == "NFL":
                rows, coverage = self._nfl(game, cutoff)
            else:
                rows, coverage = self._college(game, cutoff)
        except (SourceError, OSError, ValueError):
            rows, coverage = [], _coverage("unavailable", "The official availability feed is temporarily unavailable.")
        rows.sort(key=lambda row: (row["team_id"], row["play_probability"], row["name"]))
        return {"injuries": rows, "injury_coverage": coverage}

    def _conference(self, feed):
        with self._conference_locks[feed]:
            cached = self._conference_cache.get(feed)
            if cached and monotonic() - cached[0] < CONFERENCE_CACHE_SECONDS:
                return cached[1]
            try:
                data = load_conference_report(feed)
            except SourceError:
                data = None
            self._conference_cache[feed] = monotonic(), data
            return data

    def _college(self, game, cutoff):
        if game["sport"] == "CFB":
            playoff = cfp_availability(self.client, game, cutoff, entry_factory=partial(_entry, college=True))
            if playoff is not None:
                return playoff
        conferences = CONFERENCE_REPORTS.get(game["sport"], {})
        memberships = {str(game[side].get("conference_id") or "") for side in ("away", "home")}
        reports = list(dict.fromkeys(conferences[member] for member in sorted(memberships) if member in conferences))
        if not reports and not memberships - {""}:
            reports = list(dict.fromkeys(conferences.values()))
        if not reports:
            return [], _coverage("unavailable", "No supported official conference feed covers this matchup.")
        source = reports[0].source if len(reports) == 1 else None
        failed = []
        for feed in reports:
            data = self._conference(feed)
            if data is None:
                failed.append(feed)
                continue
            report = match_conference_report(data, game, cutoff, feed.timezone)
            if report is None:
                continue
            posted, rosters = report
            injuries = []
            covered_team_ids = []
            for side, roster in rosters.items():
                by_player = {}
                conflicts = set()
                complete = True
                for row in roster:
                    player = documented_player_name(row.get("name")) if isinstance(row, dict) else ""
                    if (isinstance(row, dict) and not row.get("status")
                            and player.casefold() in {"none", "none to report", "no players to report"}):
                        continue
                    item = (_entry(player, row.get("status"), game[side], feed.source, stamp(posted), college=True)
                            if any(char.isalpha() for char in player) else None)
                    if item is None:
                        complete = False
                        continue
                    key = name_key(player)
                    if key in by_player and by_player[key]["status"].casefold() != item["status"].casefold():
                        conflicts.add(key)
                    by_player[key] = item
                injuries.extend(item for key, item in by_player.items() if key not in conflicts)
                if complete and not conflicts:
                    covered_team_ids.append(str(game[side]["id"]))
            official = len(covered_team_ids) == 2
            return injuries, _coverage("official" if official else "partial",
                                       "Official conference availability report." if official else
                                       "Some entries could not be verified from the conference report.",
                                       feed.source, reported_at=stamp(posted), covered_team_ids=sorted(covered_team_ids))
        if len(failed) == len(reports):
            return [], _coverage("unavailable", "The official conference availability feed is temporarily unavailable.", source)
        return [], _coverage("pending", "No official conference availability report has been verified for this matchup.", source)
