"""Explicit, timestamped starting-QB confirmations from official NFL club news."""

from datetime import datetime, timedelta
from html.parser import HTMLParser
import json
import re
from urllib.parse import urljoin, urlsplit

from pipeline.common import SourceError, now, stamp


# ESPN team identity, official host, and the nickname used in matchup articles.
CLUBS = {
    "1": ("www.atlantafalcons.com", "Falcons"), "2": ("www.buffalobills.com", "Bills"),
    "3": ("www.chicagobears.com", "Bears"), "4": ("www.bengals.com", "Bengals"),
    "5": ("www.clevelandbrowns.com", "Browns"), "6": ("www.dallascowboys.com", "Cowboys"),
    "7": ("www.denverbroncos.com", "Broncos"), "8": ("www.detroitlions.com", "Lions"),
    "9": ("www.packers.com", "Packers"), "10": ("www.tennesseetitans.com", "Titans"),
    "11": ("www.colts.com", "Colts"), "12": ("www.chiefs.com", "Chiefs"),
    "13": ("www.raiders.com", "Raiders"), "14": ("www.therams.com", "Rams"),
    "15": ("www.miamidolphins.com", "Dolphins"), "16": ("www.vikings.com", "Vikings"),
    "17": ("www.patriots.com", "Patriots"), "18": ("www.neworleanssaints.com", "Saints"),
    "19": ("www.giants.com", "Giants"), "20": ("www.newyorkjets.com", "Jets"),
    "21": ("www.philadelphiaeagles.com", "Eagles"), "22": ("www.azcardinals.com", "Cardinals"),
    "23": ("www.steelers.com", "Steelers"), "24": ("www.chargers.com", "Chargers"),
    "25": ("www.49ers.com", "49ers"), "26": ("www.seahawks.com", "Seahawks"),
    "27": ("www.buccaneers.com", "Buccaneers"), "28": ("www.commanders.com", "Commanders"),
    "29": ("www.panthers.com", "Panthers"), "30": ("www.jaguars.com", "Jaguars"),
    "33": ("www.baltimoreravens.com", "Ravens"), "34": ("www.houstontexans.com", "Texans"),
}
MAX_ARTICLES = 3
REQUEST_TIMEOUT = 4
ARTICLE_PATH = re.compile(r"/news/[a-z0-9][a-z0-9-]*/?")
JSON_LD = re.compile(r"<script\b[^>]*\btype=[\"']application/ld\+json[\"'][^>]*>(.*?)</script>", re.I | re.S)
NAME_PART = r"(?:[A-Z][a-z]+(?:[-’'][A-Za-z]+)*|(?:[A-Z]\.){1,3}|[A-Z]{2,3})"
FULL_NAME = rf"(?P<name>{NAME_PART} {NAME_PART}(?: (?:Jr\.?|Sr\.?|II|III|IV))?)"
CONFIRMED = re.compile(
    rf"\b{FULL_NAME} will (?:start at quarterback|get the start at quarterback|be the starting quarterback)\b"
)
RETRACTION = re.compile(
    rf"\b{FULL_NAME} (?:will not start|won[’']t start|is not starting|will be inactive|is inactive|"
    r"(?:has been|was|is) ruled out)\b"
)
QUALIFIER = re.compile(
    r"\b(?:if|unless|pending|assuming|could|might|may|possibly|reportedly|expected|would|should|projected|"
    r"unconfirmed|likely)\b", re.I
)


class _NewsLinks(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []
        self.anchor = None

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            fields = dict(attrs)
            self.anchor = fields.get("href", ""), [fields.get("aria-label") or ""]

    def handle_data(self, data):
        if self.anchor is not None:
            self.anchor[1].append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.anchor is not None:
            url, parts = self.anchor
            self.links.append((url, " ".join(parts)))
            self.anchor = None


def _aware(value):
    try:
        moment = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return moment if moment.utcoffset() is not None else None


def _club_url(link, host):
    try:
        parts = urlsplit(urljoin(f"https://{host}/", link))
    except ValueError:
        return None
    if parts.scheme != "https" or parts.netloc != host or not ARTICLE_PATH.fullmatch(parts.path):
        return None
    return f"https://{host}{parts.path.rstrip('/')}"


def _matchup(text, week, opponent):
    return (re.search(rf"\bweek[\s-]+{week}\b", text, re.I)
            and re.search(rf"\b{re.escape(opponent)}\b", text, re.I))


def _matchup_urls(html, host, week, opponent):
    parser = _NewsLinks()
    parser.feed(html)
    matches = {}
    for href, title in parser.links:
        url = _club_url(href, host)
        if not url or not _matchup(f"{url} {title}", week, opponent):
            continue
        # Prioritize personnel reports over general previews and game guides.
        if re.search(r"\b(?:injur\w*|inactives?|quarterback|qb|starter)\b", f"{url} {title}", re.I):
            matches[url] = True
        else:
            matches.setdefault(url, False)
    return sorted(matches, key=lambda link: not matches[link])[:MAX_ARTICLES]


def _article(html, url, host):
    for encoded in JSON_LD.findall(html):
        try:
            item = json.loads(encoded)
        except json.JSONDecodeError:
            continue
        if (isinstance(item, dict) and item.get("@type") == "NewsArticle"
                and isinstance(item.get("url"), str) and _club_url(item["url"], host) == url):
            return item
    return None


def _claims(body, pattern):
    # Restrict conditional language to the same sentence as the asserted role.
    for sentence in re.split(r"(?<![A-Z]\.)(?<!Jr\.)(?<!Sr\.)(?<=[.!?])\s+|\n+", body):
        if not QUALIFIER.search(sentence):
            yield from (match["name"] for match in pattern.finditer(sentence))


def _read(client, url, as_of):
    if now() > as_of:
        return "", None
    try:
        html = client.get_text(url, timeout=REQUEST_TIMEOUT, retry=False,
                               headers={"Accept": "text/html, application/xhtml+xml"})
    except (SourceError, OSError, ValueError):
        return "", None
    observed = now()
    return (html, observed) if observed <= as_of else ("", None)


def _club_confirmation(client, host, week, opponent, start, as_of):
    index, _ = _read(client, f"https://{host}/news/", as_of)
    declarations, withdrawals = [], []
    urls = _matchup_urls(index, host, week, opponent)
    if not urls:
        # The club-wide index can drop individual weekly reports before kickoff.
        urls = [f"https://{host}/news/injury-report-week-{week}-vs-{opponent.lower()}"]
    for url in urls:
        html, observed = _read(client, url, as_of)
        item = _article(html, url, host)
        if item is None or observed is None:
            continue
        headline, body = item.get("headline"), item.get("articleBody")
        if (not isinstance(headline, str) or not isinstance(body, str)
                or not _matchup(f"{url} {headline} {item.get('description') or ''}", week, opponent)):
            continue
        published, updated = _aware(item.get("datePublished")), _aware(item.get("dateModified"))
        if not published or not updated or not start - timedelta(days=7) <= published <= updated <= observed:
            continue
        declarations.extend((published, name, updated, observed, url) for name in _claims(body, CONFIRMED))
        withdrawals.extend((updated, name.casefold()) for name in _claims(body, RETRACTION))
    if not declarations:
        return None
    latest = max(item[0] for item in declarations)
    current = [item for item in declarations if item[0] == latest]
    if len({item[1].casefold() for item in current}) != 1:
        return None
    _, name, updated, observed, source = max(current, key=lambda item: item[2])
    if any(at >= latest and revoked == name.casefold() for at, revoked in withdrawals):
        return None
    return {"name": name, "source": source, "published_at": latest.isoformat(),
            "updated_at": updated.isoformat(), "observed_at": observed.isoformat()}


def fetch_confirmed_starters(client, game, as_of):
    """Read official club evidence. `as_of` is the last allowable observation time."""
    start, deadline = _aware(game.get("start")), _aware(as_of)
    week = game.get("week")
    if (game.get("sport") != "NFL" or game.get("status") != "upcoming"
            or game.get("season_type") not in (2, "2") or not game.get("id")
            or type(week) is not int or not 1 <= week <= 18
            or not start or not deadline or not now() <= deadline < start):
        return []
    teams = {side: str((game.get(side) or {}).get("id") or "") for side in ("home", "away")}
    if len(set(teams.values())) != 2 or any(team not in CLUBS for team in teams.values()):
        return []
    confirmed = []
    for side, opponent_side in (("home", "away"), ("away", "home")):
        team_id = teams[side]
        observation = _club_confirmation(client, CLUBS[team_id][0], week,
                                         CLUBS[teams[opponent_side]][1], start, deadline)
        if observation:
            confirmed.append({**observation, "team_id": team_id, "game_id": str(game["id"]),
                              "scheduled_start": stamp(start)})
    return confirmed
