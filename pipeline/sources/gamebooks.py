"""Official NBA final boxes and NFL game-book participation evidence."""

from datetime import timedelta
from hashlib import sha256
import re
import subprocess
import unicodedata
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from pipeline.common import SourceError, instant, now, read_json, stamp, write_json

NBA_CDN = "https://statsdmz.nba.com/pdfs"
NFL_SITE = "https://www.nfl.com/games"
NBA_ABBR = {"WSH": "WAS", "UTAH": "UTA", "NO": "NOP", "SA": "SAS", "NY": "NYK", "GS": "GSW",
            "BRK": "BKN", "PHO": "PHX"}
NBA_STATS = ("field_goals_made", "field_goals_attempted", "threes", "threes_attempted", "free_throws_made",
             "free_throws_attempted", "offensive_rebounds", "defensive_rebounds", "rebounds", "assists",
             "personal_fouls", "steals", "turnovers", "blocks", "plus_minus", "points")
NBA_ROW = re.compile(r"^\s*(\d{1,3})\s+(.+?)\s{2,}(?:[FCG](?:-[FCG])?\s+)?(\d{1,2}:\d{2})\s+(.+)$")
NBA_DNP = re.compile(r"^\s*(\d{1,3})\s+(.+?)\s{2,}(?:DNP|NWT|DND)(?:\b|\s)")
NFL_BOOK = re.compile(r'https://static\.www\.nfl\.com/image/upload/[^"\\\s<>]+/[-a-f0-9]{36}\.pdf')
NFL_SHORT = re.compile(r"([A-Z][a-z]{0,3})\.\s*([A-Za-zÀ-ÖØ-öø-ÿ][\w.'’\-]+)(?:\s+(Jr\.|Sr\.|II|III|IV)\b)?")


def _pdf(command, data):
    if not data.startswith(b"%PDF") or len(data) > 12_000_000:
        raise ValueError("The game report did not contain a valid PDF")
    try:
        process = subprocess.run(command, input=data, capture_output=True, timeout=15, check=True)
    except (subprocess.SubprocessError, OSError) as exc:
        raise ValueError("The official PDF could not be read") from exc
    return process.stdout.decode("utf-8", "replace")


def pdf_text(data):
    return _pdf(["pdftotext", "-layout", "-", "-"], data)


def _name(value):
    ascii_value = unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]", "", ascii_value.casefold())


def _initial_names(value):
    words = str(value or "").strip().split()
    if len(words) < 2:
        return set()
    names = {f"{words[0][0]}{''.join(words[1:])}"}
    if len(words) > 2:
        names.add(f"{words[0][0]}{words[-1]}")
        names.add(f"{words[0][0]}{''.join(words[1:-1])}")
    return {_name(name) for name in names}


def _official_date(game):
    return instant(game["start"]).astimezone(ZoneInfo("America/New_York")).date()


def _nba_box(text, game):
    first = text.split("\f", maxsplit=1)[0]
    if "FINAL BOX" not in first or "NATIONAL BASKETBALL ASSOCIATION" not in first:
        return None
    date = _official_date(game)
    if not re.search(rf"\b{date:%B}\s+{date.day},\s+{date.year}\b", first, re.I):
        return None
    sides, side = set(), None
    rows, totals = [], {}
    for line in first.splitlines():
        if line.startswith(("VISITOR:", "HOME:")):
            side = "away" if line.startswith("VISITOR:") else "home"
            name = re.sub(r"\s+\(\d+-\d+\)\s*$", "", line.split(":", maxsplit=1)[1])
            if _name(game[side]["name"]) != _name(name):
                return None
            sides.add(side)
            continue
        if not side:
            continue
        if line.lstrip().startswith("SCORE BY PERIOD"):
            break
        team_totals = re.match(r"^\s*\d{3}:\d{2}\s+(.+)$", line)
        if team_totals:
            values = team_totals.group(1).split()
            if len(values) == len(NBA_STATS) and values[-1].isdigit():
                totals[side] = int(values[-1])
            continue
        played = NBA_ROW.match(line)
        missed = NBA_DNP.match(line)
        if not played and not missed:
            continue
        if played:
            jersey, name, minutes, raw = played.groups()
            values = raw.split()
            if len(values) != len(NBA_STATS) or not all(re.fullmatch(r"-?\d+", value) for value in values):
                continue
            stats = dict(zip(NBA_STATS, map(int, values), strict=True))
            minutes, seconds = map(int, minutes.split(":"))
            stats["minutes"] = round(minutes + seconds / 60, 3)
            participated = True
        else:
            jersey, name = missed.groups()
            stats, participated = {}, False
        rows.append({"name": name.strip(), "team_id": game[side]["id"], "jersey": jersey,
                     "stats": stats, "participated": participated})
    if len(sides) != 2 or len(totals) != 2 or not rows:
        return None
    if any(totals.get(side) != game.get("score", {}).get(side) for side in sides):
        return None
    for side in sides:
        team_id = game[side]["id"]
        team_rows = [row for row in rows if row["team_id"] == team_id and row["participated"]]
        if len(team_rows) < 5 or sum(row["stats"]["points"] for row in team_rows) != totals[side]:
            return None
    return rows


def _nba_first_issue(data, game, captured):
    try:
        info = _pdf(["pdfinfo", "-isodates", "-"], data)
        created = re.search(r"^CreationDate:\s+(\S+)", info, re.M)
        modified = re.search(r"^ModDate:\s+(\S+)", info, re.M)
        if not created or not modified:
            return None
        created, modified = instant(created.group(1)), instant(modified.group(1))
        start = instant(game["start"])
        final = instant(game["final_at"]) if game.get("final_at") else start + timedelta(hours=2)
    except (ValueError, TypeError):
        return None
    if created != modified or not start < created <= captured or captured - final > timedelta(hours=3):
        return None
    if not final - timedelta(minutes=10) <= created <= final + timedelta(minutes=90):
        return None
    return stamp(created)


def _nfl_url(game):
    kind = {1: "pre", 2: "reg", 3: "post"}.get(game.get("season_type"))
    if not kind or not game.get("season") or not game.get("week"):
        return None
    names = [str(game[side].get("name") or "").split() for side in ("away", "home")]
    if any(not name for name in names):
        return None
    away, home = [re.sub(r"[^a-z0-9]", "", name[-1].lower()) for name in names]
    return f"{NFL_SITE}/{away}-at-{home}-{int(game['season'])}-{kind}-{int(game['week'])}"


def _nfl_playtime(text, game):
    page = next((page for page in text.split("\f") if "Playtime Percentage" in page and
                 "Percent of playtime per player" in page), "")
    header = next((line for line in page.splitlines() if "Offense" in line and "Special Teams" in line), "")
    if header.count("Offense") != 2:
        return {}
    split = header.rfind("Offense") - header.find("Offense") - 4
    plays = {}
    for line in page.splitlines():
        for segment, side in ((line[:split], "away"), (line[split:], "home")):
            athlete = NFL_SHORT.match(segment.strip())
            if not athlete:
                continue
            suffix = athlete.group(3) or ""
            key = _name(f"{athlete.group(1)}{athlete.group(2)}{suffix}")
            counts = [int(count) for count in re.findall(r"\s+(\d+)\s+\d+%", segment)]
            if counts:
                plays[game[side]["id"], key] = {"snaps": sum(counts), "participated": sum(counts) > 0}
    first = text.split("\f", maxsplit=1)[0]
    for heading in ("Did Not Play", "Not Active"):
        group = re.search(rf"^.*{heading}\s+{heading}\s*$([\s\S]*?)(?=^.*(?:Not Active|Field Goals))", first, re.M)
        if group:
            lines = group.group().splitlines()
            split_inactives = lines[0].rfind(heading) - lines[0].find(heading)
            for line in lines[1:]:
                for segment, side in ((line[:split_inactives], "away"), (line[split_inactives:], "home")):
                    for athlete in NFL_SHORT.finditer(segment):
                        key = _name("".join(part or "" for part in athlete.groups()))
                        plays.setdefault((game[side]["id"], key), {"snaps": 0, "participated": False})
    return plays


class Gamebooks:
    def __init__(self, client, working_dir):
        self.client = client
        self.directory = working_dir / "gamebooks"

    def _capture_nba(self, game):
        day = _official_date(game).strftime("%Y%m%d")
        codes = [re.sub(r"[^A-Z]", "", str(game[side].get("abbr") or "").upper()) for side in ("away", "home")]
        if any(not (2 <= len(code) <= 4) for code in codes):
            return None
        slug = "".join(NBA_ABBR.get(code, code) for code in codes)
        url = f"{NBA_CDN}/{day}/{day}_{slug}_book.pdf"
        data = self.client.get_bytes(url)
        captured = now()
        text = pdf_text(data)
        players = _nba_box(text, game)
        if not players:
            return None
        issued = _nba_first_issue(data, game, captured)
        return {"source": url, "sha256": sha256(data).hexdigest(), "captured_at": stamp(captured),
                "issued_at": issued, "first_issue_verified": bool(issued), "players": players}

    def _capture_nfl(self, game):
        url = _nfl_url(game)
        if not url:
            return None
        html = self.client.get_text(url)
        matches = set(NFL_BOOK.findall(html))
        if len(matches) != 1:
            return None
        source = matches.pop()
        if urlsplit(source).hostname != "static.www.nfl.com":
            return None
        data = self.client.get_bytes(source)
        text = pdf_text(data)
        first = text.split("\f", maxsplit=1)[0]
        for side, label in (("away", "VISITOR"), ("home", "HOME")):
            row = re.search(rf"^\s*{label}:\s+(.+?)\s{{2,}}(.+)$", first, re.M)
            if not row or _name(row.group(1)) != _name(game[side]["name"]) or not row.group(2).split():
                return None
            if row.group(2).split()[-1] != str(int(game["score"][side])):
                return None
        plays = _nfl_playtime(text, game)
        return {"source": source, "sha256": sha256(data).hexdigest(), "captured_at": stamp(now()),
                "participation": {f"{team}:{player}": data for (team, player), data in plays.items()}}

    def enrich(self, game):
        sport = game.get("sport")
        if sport not in {"NBA", "NFL"}:
            return
        game_id = str(game.get("id") or "")
        if not game_id.isascii() or not game_id.isdecimal():
            return
        path = self.directory / f"{sport}-{game_id}.json"
        try:
            captured = read_json(path)
            if not captured:
                captured = self._capture_nba(game) if sport == "NBA" else self._capture_nfl(game)
                if not captured:
                    return
                write_json(path, captured)
        except (SourceError, ValueError, TypeError, KeyError, OSError):
            return
        game["gamebook"] = {key: value for key, value in captured.items() if key not in {"players", "participation"}}
        if sport == "NBA":
            verified = captured.get("first_issue_verified") is True
            game["nba_first_gamebook_verified"] = verified
            existing = {(row["team_id"], _name(row["name"])): row for row in game["players"]}
            if verified:
                book_rows = [{**existing.get((row["team_id"], _name(row["name"])), {}),
                              **row, "from_first_gamebook": True} for row in captured["players"]]
                book_keys = {(row["team_id"], _name(row["name"])) for row in book_rows}
                game["players"] = book_rows + [row for key, row in existing.items() if key not in book_keys]
        else:
            game["nfl_official_gamebook"] = True
            lookup = captured.get("participation") or {}
            for player in game["players"]:
                names = _initial_names(player.get("name"))
                evidence = [lookup[f"{player['team_id']}:{name}"] for name in names
                            if f"{player['team_id']}:{name}" in lookup]
                if len(evidence) != 1:
                    continue
                if evidence[0]["participated"] or not player.get("participated"):
                    player["participated"] = evidence[0]["participated"]
                    player["stats"]["snaps"] = evidence[0]["snaps"]
                    player["snaps_complete"] = True
