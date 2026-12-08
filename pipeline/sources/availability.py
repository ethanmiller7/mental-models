"""Publication-time-verified league and conference player availability."""

from datetime import datetime, timedelta
from functools import lru_cache
from html import unescape
import json
import re
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from pipeline.common import SourceError, instant, now, stamp

from .gamebooks import pdf_text

EASTERN = ZoneInfo("America/New_York")
CENTRAL = ZoneInfo("America/Chicago")
NFL_URL = "https://www.nfl.com/injuries/"
ESPN_NFL = "https://site.api.espn.com/apis/site/v2/sports/football/nfl/summary"
CONFERENCE_API = "https://app.hdintelligence.com/api/get-publish-public"
BIG_TEN_REPORT = "https://bigten.org/sports/2026/9/10/FB_Availability_Reports.aspx"
BIG_12_REPORT = "https://big12sports.com/sports/2025/8/21/availability-reporting.aspx"
CONFERENCE_REPORTS = {
    "CFB": {
        "8": ("SEC", "Football", "https://www.secsports.com/fbreports"),
        "5": ("B10", "Football", BIG_TEN_REPORT),
        "4": ("B12", "Football", BIG_12_REPORT),
    },
    "CBB": {
        "23": ("SEC", "Men's Basketball", "https://www.secsports.com/mbbreports"),
        "8": ("SEC", "Men's Basketball", "https://www.secsports.com/mbbreports"),
        "7": ("B12", "Men's Basketball", BIG_12_REPORT),
        "4": ("B12", "Men's Basketball", BIG_12_REPORT),
    },
    "WCBB": {
        "23": ("SEC", "Women's Basketball", "https://www.secsports.com/wbbreports"),
        "8": ("SEC", "Women's Basketball", "https://www.secsports.com/wbbreports"),
        "7": ("B12", "Women's Basketball", BIG_12_REPORT),
        "4": ("B12", "Women's Basketball", BIG_12_REPORT),
    },
}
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


def _entry(name, status, team, source, reported_at, *, player_id=None, position=None, reason=None):
    status, probabilities = _status(status)
    if not name or probabilities is None:
        return None
    play, limited = probabilities
    return {
        "id": str(player_id) if player_id else None, "name": name, "team_id": team["id"],
        "team": team["name"], "status": status, "source": source, "reported_at": reported_at,
        "position": position, "reason": reason, "play_probability": play,
        "limited_probability": limited,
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


def _conference_time(date, clock, zone):
    tz = {"CT": CENTRAL, "ET": EASTERN, "MT": ZoneInfo("America/Denver"),
          "PT": ZoneInfo("America/Los_Angeles")}.get(str(zone or "").upper())
    if not date or not clock or tz is None:
        return None
    try:
        return datetime.fromisoformat(f"{date}T{clock}").replace(tzinfo=tz)
    except ValueError:
        return None


def _conference_game(data, game, cutoff):
    start = instant(game["start"])
    aliases = {
        side: {name_key(game[side].get(key)) for key in ("name", "short_name", "location", "abbr")} - {""}
        for side in ("away", "home")
    }
    matches = []
    for raw in data.values():
        if not isinstance(raw, dict):
            continue
        footer = raw.get("footer") or {}
        zone = raw.get("conferenceTimeZone")
        scheduled = _conference_time(footer.get("date"), footer.get("time"), zone)
        posted = _conference_time(raw.get("publishDate"), raw.get("postedTime"), zone)
        if (
            not scheduled or not posted or abs(scheduled - start) > timedelta(minutes=30)
            or posted > cutoff or not timedelta() <= start - posted <= timedelta(days=5)
        ):
            continue
        teams = {}
        for document in raw.get("games") or []:
            names = {name_key(document.get(field)) for field in ("teamName", "teamDisplayName")} - {""}
            for side, accepted in aliases.items():
                if names & accepted and isinstance(document.get("rows"), list):
                    teams[side] = document["rows"]
        if set(teams) == {"away", "home"}:
            matches.append((posted, teams))
    if not matches:
        return None
    matches.sort(key=lambda pair: pair[0], reverse=True)
    return matches[0]


class Availability:
    def __init__(self, client):
        self.client = client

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

    @lru_cache(maxsize=8)
    def _conference(self, conference, sport):
        payload = json.dumps({"sport": sport, "organization": conference, "conference": conference}).encode()
        # The conference embeds this public report view. This POST takes
        # search parameters and reads the published report without an account.
        request = Request(CONFERENCE_API, data=payload, headers={
            "Content-Type": "application/json", "Accept": "application/json",
            "Referer": "https://app.hdintelligence.com/", "Origin": "https://app.hdintelligence.com",
            "User-Agent": "MentalModels/1.0 (public sports availability reports)",
        })
        try:
            with urlopen(request, timeout=9) as response:
                parsed = json.loads(response.read(8_000_001))
            return parsed if isinstance(parsed, dict) else {}
        except (HTTPError, URLError, TimeoutError, OSError, ValueError):
            return {}

    def _college(self, game, cutoff):
        conferences = CONFERENCE_REPORTS.get(game["sport"], {})
        memberships = {str(game[side].get("conference_id") or "") for side in ("away", "home")}
        reports = list(dict.fromkeys(conferences[member] for member in sorted(memberships) if member in conferences))
        if not reports and not memberships - {""}:
            reports = list(dict.fromkeys(conferences.values()))
        for conference, sport, source in reports:
            report = _conference_game(self._conference(conference, sport), game, cutoff)
            if report is None:
                continue
            posted, rosters = report
            injuries = []
            for side, roster in rosters.items():
                for row in roster:
                    if not isinstance(row, dict) or str(row.get("status")).casefold() == "available":
                        continue
                    raw = str(row.get("name") or "").strip()
                    player = re.sub(r"^(?:[A-Z][A-Z /-]{0,8}\s+)?#\d+\s+", "", raw)
                    item = _entry(player, row.get("status"), game[side], source, stamp(posted))
                    if item:
                        injuries.append(item)
            return injuries, _coverage("official", "Official conference availability report.", source,
                                       reported_at=stamp(posted),
                                       covered_team_ids=sorted(str(game[side]["id"]) for side in rosters))
        source = reports[0][2] if len(reports) == 1 else None
        return [], _coverage("pending", "No official conference availability report has been verified for this matchup.", source)
