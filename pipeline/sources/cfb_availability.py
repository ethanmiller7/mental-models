"""Point-in-time availability from the College Football Playoff's public widget."""

from datetime import datetime, timedelta
from functools import lru_cache
import re
from zoneinfo import ZoneInfo

from pipeline.common import SourceError, instant, now, stamp


CFP_REPORTS = "https://collegefootballplayoff.com/reports"
# This is the public Published Reports GET used by the iframe on CFP_REPORTS.
CFP_WIDGET_REPORTS = "https://confinjrepxyz.hdintelligence-app.com/api/PV8l!ccfp"
LOOKBACK = timedelta(days=4)
MAX_KICKOFF_DIFFERENCE = timedelta(minutes=30)
CENTRAL = ZoneInfo("America/Chicago")
WIDGET_ZONES = {
    "CT": CENTRAL, "ET": ZoneInfo("America/New_York"), "MT": ZoneInfo("America/Denver"),
    "PT": ZoneInfo("America/Los_Angeles"),
}
SIDES = ("away", "home")
RANK_PREFIX = re.compile(r"^\s*#\d+\s+")
PLAYER_PREFIX = re.compile(r"^(?:[A-Z][A-Z /-]{0,8}\s+)?#?\d{1,3}\s+")
MIAMI_QUALIFIERS = {"miamifl", "miamiflorida", "miamioh", "miamiohio"}


def _name_key(value):
    return re.sub(r"[^\w]", "", RANK_PREFIX.sub("", str(value or "")).casefold()).replace("_", "")


def _team_keys(team):
    keys = {_name_key(team.get(field)) for field in ("name", "short_name", "location", "abbr")}
    # The playoff widget uses a state qualifier for the Hurricanes.
    if str(team.get("id")) == "2390":
        keys.update({"miamifl", "miamiflorida"})
    elif str(team.get("id")) == "193":
        keys.update({"miamioh", "miamiohio"})
    return keys - {""}


def _widget_time(date, time, zone):
    if not date or not time:
        return None
    try:
        local = datetime.fromisoformat(f"{date}T{time}")
    except ValueError:
        return None
    # The CFP widget renders its raw Central clocks one hour later as ET.
    return local if local.tzinfo is not None else local.replace(tzinfo=zone)


def _match_report(raw, game, aliases, cutoff):
    if not isinstance(raw, dict):
        return None
    label = raw.get("ReportType")
    if not isinstance(label, str) or not label.strip() or "pending" in label.casefold():
        return None
    footer = raw.get("footer")
    documents = raw.get("games")
    if not isinstance(footer, dict) or not isinstance(documents, list) or len(documents) != 2:
        return None
    zone_code = str(raw.get("conferenceTimeZone") or "CT").strip().upper()
    zone = WIDGET_ZONES.get(zone_code)
    if zone is None:
        return None
    kickoff = instant(game["start"])
    reported_start = _widget_time(footer.get("date"), footer.get("time"), zone)
    published = _widget_time(raw.get("publishDate"), raw.get("postedTime"), zone)
    if (not reported_start or not published or abs(reported_start - kickoff) > MAX_KICKOFF_DIFFERENCE
            or published > cutoff or not timedelta(0) < kickoff - published <= LOOKBACK):
        return None
    rosters = {}
    for document in documents:
        if not isinstance(document, dict) or not isinstance(document.get("rows"), list):
            return None
        names = {_name_key(document.get("teamName")), _name_key(document.get("teamDisplayName"))}
        if qualified := names & MIAMI_QUALIFIERS:
            names = qualified
        matching = [side for side in SIDES if names & aliases[side]]
        if len(matching) != 1 or matching[0] in rosters:
            return None
        rosters[matching[0]] = document["rows"]
    return published, label, rosters


def parse_cfp_availability(payload, game, cutoff, *, entry_factory, observed_at=None):
    """Interpret the latest published report for the exact pair and kickoff."""
    if not isinstance(payload, dict):
        return None
    kickoff = instant(game["start"])
    if cutoff >= kickoff or (observed_at is not None and observed_at >= kickoff):
        return None
    aliases = {side: _team_keys(game[side]) for side in SIDES}
    candidates = [match for raw in payload.values() if (match := _match_report(raw, game, aliases, cutoff))]
    if not candidates:
        return None
    published, label, rosters = max(candidates, key=lambda match: match[0])
    if any(at == published and (kind != label or rows != rosters) for at, kind, rows in candidates):
        return None

    entries, conflicted = {}, set()
    unresolved = 0
    for side, rows in rosters.items():
        for row in rows:
            if not isinstance(row, dict):
                unresolved += 1
                continue
            name = row.get("name")
            name = PLAYER_PREFIX.sub("", name.strip()) if isinstance(name, str) else ""
            status = row.get("status")
            if not status and str(name).casefold() in {"none", "none to report", "no players to report"}:
                continue
            item = (entry_factory(name, status, game[side], CFP_REPORTS, stamp(published))
                    if any(character.isalpha() for character in name) else None)
            if item is None:
                unresolved += 1
                continue
            if observed_at is not None:
                item["observed_at"] = stamp(observed_at)
            key = side, _name_key(name)
            if key in conflicted:
                unresolved += 1
                continue
            if key in entries and entries[key]["status"] != item["status"]:
                entries.pop(key)
                conflicted.add(key)
                unresolved += 1
                continue
            entries[key] = item

    coverage = {
        "state": "partial" if unresolved else "official",
        "message": ("Official playoff report contains unparsed player rows."
                    if unresolved else "Official College Football Playoff availability report."),
        "source": CFP_REPORTS, "reported_at": stamp(published), "report_type": label,
        "covered_team_ids": sorted(str(game[side]["id"]) for side in SIDES),
    }
    if observed_at is not None:
        coverage["observed_at"] = stamp(observed_at)
    if unresolved:
        coverage["unparsed_rows"] = unresolved
    return list(entries.values()), coverage


@lru_cache(maxsize=16)
def _published_reports(client, refresh_slot):
    payload = client.get_json(CFP_WIDGET_REPORTS, timeout=7, retry=False)
    return payload, now()


def cfp_availability(client, game, cutoff, *, entry_factory):
    """Fetch only when a postseason matchup could have a posted CFP report."""
    if game.get("sport") != "CFB" or str(game.get("season_type")) != "3":
        return None
    kickoff = instant(game["start"])
    if not timedelta(0) < kickoff - cutoff <= LOOKBACK:
        return None
    try:
        payload, observed_at = _published_reports(client, int(cutoff.timestamp()) // 120)
    except (SourceError, OSError, ValueError):
        return None
    return parse_cfp_availability(payload, game, cutoff, entry_factory=entry_factory, observed_at=observed_at)
