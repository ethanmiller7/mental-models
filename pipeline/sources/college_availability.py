"""Read the public game-day reports embedded by college conferences."""

from datetime import datetime, timedelta
import json
import re
import unicodedata
from urllib.error import URLError
from urllib.request import Request, urlopen
from typing import NamedTuple
from zoneinfo import ZoneInfo

from pipeline.common import SourceError, instant


class ConferenceFeed(NamedTuple):
    conference: str
    sport: str
    source: str
    endpoint: str | None = None
    timezone: str | None = None


HDI_HOST = "https://app.hdintelligence.com"
PAR_HOST = "https://par.hdintelligence-app.com"
BIG_12_REPORT = "https://big12sports.com/sports/2025/8/21/availability-reporting.aspx"
BIG_TEN_REPORT = "https://bigten.org/sports/2026/9/10/FB_Availability_Reports.aspx"

CONFERENCE_REPORTS = {
    "CFB": {
        "8": ConferenceFeed("SEC", "Football", "https://www.secsports.com/fbreports"),
        "5": ConferenceFeed("B10", "Football", BIG_TEN_REPORT),
        "4": ConferenceFeed("B12", "Football", BIG_12_REPORT),
        "1": ConferenceFeed("ACC", "Football", "https://theacc.com/sports/2025/8/28/availability-reporting-football.aspx"),
    },
    "CBB": {
        "3": ConferenceFeed("A10", "Men's Basketball",
                            "https://atlantic10.com/sports/2025/12/3/availability-reporting-mbb-current.aspx"),
        "23": ConferenceFeed("SEC", "Men's Basketball", "https://www.secsports.com/mbbreports"),
        "18": ConferenceFeed("MVC", "Men's Basketball", "https://mvc-sports.com/sports/2025/12/27/MBB_1227251036.aspx"),
        "8": ConferenceFeed("B12", "Men's Basketball", BIG_12_REPORT),
        "2": ConferenceFeed("ACC", "Men's Basketball", "https://theacc.com/sports/2025/12/29/availability-reporting-mbb.aspx"),
        "4": ConferenceFeed("BE", "Men's Basketball", "https://www.bigeast.com/sports/2025/11/26/2526_mbb_availability_reports.aspx",
                            PAR_HOST + "/api/53PV8lI$h8Embb", "ET"),
    },
    "WCBB": {
        "3": ConferenceFeed("A10", "Women's Basketball",
                            "https://atlantic10.com/sports/2025/12/3/availability-reporting-wbb-current.aspx"),
        "23": ConferenceFeed("SEC", "Women's Basketball", "https://www.secsports.com/wbbreports"),
        "18": ConferenceFeed("MVC", "Women's Basketball", "https://mvc-sports.com/sports/2025/12/27/WBB_1227250758.aspx"),
        "8": ConferenceFeed("B12", "Women's Basketball", BIG_12_REPORT),
        "2": ConferenceFeed("ACC", "Women's Basketball", "https://theacc.com/sports/2025/11/14/availability-reporting-wbb.aspx"),
        "4": ConferenceFeed("BE", "Women's Basketball", "https://www.bigeast.com/sports/2025/11/25/2526_wbb_availability_reports.aspx",
                            PAR_HOST + "/api/53PV8lI$h8Ewbb", "ET"),
    },
}
ZONES = {
    "CT": ZoneInfo("America/Chicago"),
    "ET": ZoneInfo("America/New_York"),
    "MT": ZoneInfo("America/Denver"),
    "PT": ZoneInfo("America/Los_Angeles"),
}
PUBLISHED_REPORTS = {
    "initial report", "update report", "updated report", "gameday report", "game day report", "final report",
    "availability report",
}
SIDES = ("away", "home")


def load_conference_report(feed):
    """Use the unauthenticated request made by each public report widget."""
    headers = {"Accept": "application/json", "User-Agent": "MentalModels/1.0 (public sports availability reports)"}
    if feed.endpoint:
        request = Request(feed.endpoint, headers=headers)
    else:
        payload = json.dumps({"sport": feed.sport, "organization": feed.conference,
                              "conference": feed.conference}).encode()
        request = Request(HDI_HOST + "/api/get-publish-public", data=payload, headers={
            **headers, "Content-Type": "application/json", "Referer": HDI_HOST + "/", "Origin": HDI_HOST,
        })
    try:
        with urlopen(request, timeout=9) as response:
            payload = response.read(8_000_001)
        if len(payload) > 8_000_000:
            raise SourceError("Conference availability report exceeds size limit.")
        parsed = json.loads(payload)
    except (URLError, OSError, ValueError) as error:
        raise SourceError("Conference availability report could not be read.") from error
    if not isinstance(parsed, dict):
        raise SourceError("Conference availability report format is invalid.")
    return parsed


def _school_key(value):
    normalized = unicodedata.normalize("NFKD", str(value or ""))
    letters = "".join(c for c in normalized.casefold() if c.isalnum())
    return letters


def _conference_time(date, clock, zone):
    timezone = ZONES.get(str(zone or "").upper())
    if not date or not clock or timezone is None:
        return None
    try:
        local = datetime.fromisoformat(f"{date}T{clock}")
    except ValueError:
        return None
    if local.tzinfo is not None:
        return None
    first = local.replace(tzinfo=timezone, fold=0)
    second = local.replace(tzinfo=timezone, fold=1)
    return first if first.utcoffset() == second.utcoffset() else None


def _match_teams(report, game):
    aliases = {
        side: {_school_key(game[side].get(key)) for key in ("name", "short_name", "location", "abbr")} - {""}
        for side in SIDES
    }
    documents = report.get("games")
    if not isinstance(documents, list) or len(documents) != 2:
        return None
    teams = {}
    for document in documents:
        if not isinstance(document, dict) or not isinstance(document.get("rows"), list):
            return None
        names = {_school_key(document.get(field)) for field in ("teamName", "teamDisplayName")} - {""}
        matches = [side for side, accepted in aliases.items() if names & accepted]
        if len(matches) != 1 or matches[0] in teams:
            return None
        teams[matches[0]] = document["rows"]
    return teams


def match_conference_report(data, game, cutoff, default_timezone=None):
    """Choose the newest published report with two exact teams and the exact tipoff."""
    start = instant(game["start"])
    matches = []
    for raw in data.values():
        if not isinstance(raw, dict) or str(raw.get("ReportType", "")).strip().casefold() not in PUBLISHED_REPORTS:
            continue
        footer = raw.get("footer")
        if not isinstance(footer, dict):
            continue
        zone = raw.get("conferenceTimeZone") or default_timezone
        scheduled = _conference_time(footer.get("date"), footer.get("time"), zone)
        posted = _conference_time(raw.get("publishDate"), raw.get("postedTime"), zone)
        if scheduled != start or not posted or posted > cutoff or not timedelta() <= start - posted <= timedelta(days=5):
            continue
        if (teams := _match_teams(raw, game)) is not None:
            matches.append((posted, teams))
    if not matches:
        return None
    latest = max(posted for posted, _ in matches)
    versions = [teams for posted, teams in matches if posted == latest]
    return (latest, versions[0]) if all(teams == versions[0] for teams in versions) else None


def documented_player_name(value):
    """Remove report-only uniform prefixes and preserve the source's full name."""
    raw = str(value or "").strip()
    return re.sub(r"^(?:[A-Z][A-Z /-]{0,8}\s+)?#\s*\d+\s+", "", raw)
