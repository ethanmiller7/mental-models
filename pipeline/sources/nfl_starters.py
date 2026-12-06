"""Explicit, timestamped starter and game-day active reports from NFL clubs."""

from datetime import datetime, timedelta
from html.parser import HTMLParser
import json
import re
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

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
MAX_ACTIVE_ARTICLES = 2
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
EASTERN = ZoneInfo("America/New_York")
INACTIVES_ARTICLE = re.compile(r"\binactives?\b", re.I)
PLAYER_NAME = rf"{NAME_PART}[’']? {NAME_PART}(?: (?:Jr\.?|Sr\.?|II|III|IV))?"
POSITION = r"(?:(?:QB|RB|FB|WR|TE|OL|OT|OG|G|C|DL|DE|DT|NT|EDGE|LB|OLB|ILB|CB|DB|S|FS|SS|K|P|LS)s?\s+)?"
PERSON = rf"{POSITION}{PLAYER_NAME}(?:\s+\([^()\n]+\))?"
NAMED_SUBJECT = rf"(?P<players>{PERSON}(?:(?:,\s*(?:and\s+)?|\s+and\s+){PERSON})*)"
ACTIVE = re.compile(
    rf"\b{NAMED_SUBJECT}\s+(?:(?:(?:is|are)\s+(?:(?:officially|also|all|both|now)\s+)*)active"
    r"|(?:all|both)\s+active|(?:also\s+)?will\s+play)\b"
)
INACTIVE = re.compile(
    rf"\b{NAMED_SUBJECT}\s+(?:(?:is|are)\s+(?:(?:officially|all|both|now)\s+)*"
    r"(?:inactive|not active|ruled out)|will\s+(?:be inactive|not play)|(?:was|were|has been|have been)\s+ruled out)\b"
)
LISTED_PLAYER = re.compile(rf"(?:^|,\s*(?:and\s+)?|\s+and\s+){POSITION}(?P<name>{PLAYER_NAME})(?:\s+\([^()\n]+\))?")
PAST_STATUS = re.compile(r"\b(?:last week|last Sunday|last game|previously|weeks? ago)\b", re.I)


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


def _active_urls(html, host, nickname, week, opponent, start):
    parser = _NewsLinks()
    parser.feed(html)
    date = start.astimezone(EASTERN).date()
    day_slug = f"{date.strftime('%b').lower()}-{date.day}-{date.year}"
    matches = []
    for href, title in parser.links:
        url = _club_url(href, host)
        text = f"{url} {title}"
        if (url and INACTIVES_ARTICLE.search(text)
                and (_matchup(text, week, opponent) or (day_slug in url
                     and re.search(rf"\b{re.escape(opponent)}\b", text, re.I)))):
            matches.append(url)
    # Some club indexes omit the game-day report even though its article is public.
    fallback = f"https://{host}/news/{nickname.lower()}-{opponent.lower()}-inactives-{day_slug}"
    return list(dict.fromkeys(matches + [fallback]))[:MAX_ACTIVE_ARTICLES]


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


def _sentences(body):
    return re.split(r"(?<![A-Z]\.)(?<!Jr\.)(?<!Sr\.)(?<=[.!?])\s+|\n+", body)


def _claims(body, pattern):
    # Restrict conditional language to the same sentence as the asserted role.
    for sentence in _sentences(body):
        if not QUALIFIER.search(sentence):
            yield from (match["name"] for match in pattern.finditer(sentence))


def _active_claims(body, pattern, opponent):
    for sentence in _sentences(body):
        if (QUALIFIER.search(sentence) or PAST_STATUS.search(sentence) or sentence.rstrip().endswith("?")
                or re.search(rf"\bfor\s+(?:the\s+)?{re.escape(opponent)}\b", sentence, re.I)):
            continue
        for declaration in pattern.finditer(sentence):
            yield from (player["name"] for player in LISTED_PLAYER.finditer(declaration["players"]))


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


def _club_articles(client, host, nickname, week, opponent, start, as_of, roles):
    index, _ = _read(client, f"https://{host}/news/", as_of)
    starter_urls = []
    if "starters" in roles:
        starter_urls = _matchup_urls(index, host, week, opponent)
        if not starter_urls:
            starter_urls = [f"https://{host}/news/injury-report-week-{week}-vs-{opponent.lower()}"]
    active_urls = _active_urls(index, host, nickname, week, opponent, start) if "actives" in roles else []
    urls = list(dict.fromkeys(starter_urls + active_urls))
    for url in urls:
        html, observed = _read(client, url, as_of)
        item = _article(html, url, host)
        if item is None or observed is None:
            continue
        headline, body = item.get("headline"), item.get("articleBody")
        if not isinstance(headline, str) or not isinstance(body, str):
            continue
        published, updated = _aware(item.get("datePublished")), _aware(item.get("dateModified"))
        if not published or not updated or not start - timedelta(days=7) <= published <= updated <= observed:
            continue
        yield item, {"source": url, "published_at": published.isoformat(), "updated_at": updated.isoformat(),
                     "observed_at": observed.isoformat()}, url in starter_urls


def _confirmed_starter(articles, week, opponent):
    declarations, withdrawals = [], []
    for item, evidence, starter_source in articles:
        published, updated = _aware(evidence["published_at"]), _aware(evidence["updated_at"])
        if not starter_source or not _matchup(f"{evidence['source']} {item['headline']} {item.get('description') or ''}", week, opponent):
            continue
        declarations.extend((published, name, updated, evidence) for name in _claims(item["articleBody"], CONFIRMED))
        withdrawals.extend((updated, name.casefold()) for name in _claims(item["articleBody"], RETRACTION))
    if not declarations:
        return None
    latest = max(item[0] for item in declarations)
    current = [item for item in declarations if item[0] == latest]
    if len({item[1].casefold() for item in current}) != 1:
        return None
    _, name, _, evidence = max(current, key=lambda item: item[2])
    if any(at >= latest and revoked == name.casefold() for at, revoked in withdrawals):
        return None
    return {**evidence, "name": name}


def _confirmed_actives(articles, nickname, week, opponent, start):
    declarations, withdrawals = {}, {}
    for item, evidence, _ in articles:
        headline = item["headline"]
        description = item.get("description") or ""
        body = item["articleBody"]
        published, updated = _aware(evidence["published_at"]), _aware(evidence["updated_at"])
        matchup_context = f"{headline} {description} {body[:700]}"
        if (published.astimezone(EASTERN).date() != start.astimezone(EASTERN).date()
                or not INACTIVES_ARTICLE.search(f"{evidence['source']} {headline}")
                or not re.search(rf"\b{re.escape(nickname)}\b", matchup_context, re.I)
                or not _matchup(matchup_context, week, opponent)):
            continue
        # Club headings can carry a positive activation absent from a body listing inactives.
        claim_text = f"{headline.split('|', 1)[0]}\n{description}\n{body}"
        for name in _active_claims(claim_text, ACTIVE, opponent):
            key = re.sub(r"[^\w]", "", name.casefold())
            if key not in declarations or updated > _aware(declarations[key]["updated_at"]):
                declarations[key] = {**evidence, "name": name}
        for name in _active_claims(claim_text, INACTIVE, opponent):
            key = re.sub(r"[^\w]", "", name.casefold())
            withdrawals[key] = max(updated, withdrawals.get(key, updated))
    return [report for key, report in sorted(declarations.items())
            if key not in withdrawals or withdrawals[key] < _aware(report["updated_at"])]


def _fetch_confirmations(client, game, as_of, roles):
    confirmed = {role: [] for role in roles}
    start, deadline = _aware(game.get("start")), _aware(as_of)
    week = game.get("week")
    if (game.get("sport") != "NFL" or game.get("status") != "upcoming"
            or game.get("season_type") not in (2, "2") or not game.get("id")
            or type(week) is not int or not 1 <= week <= 18
            or not start or not deadline or not now() <= deadline < start):
        return confirmed
    teams = {side: str((game.get(side) or {}).get("id") or "") for side in ("home", "away")}
    if len(set(teams.values())) != 2 or any(team not in CLUBS for team in teams.values()):
        return confirmed
    for side, opponent_side in (("home", "away"), ("away", "home")):
        team_id = teams[side]
        host, nickname = CLUBS[team_id]
        opponent = CLUBS[teams[opponent_side]][1]
        articles = list(_club_articles(client, host, nickname, week, opponent, start, deadline, roles))
        fixture = {"team_id": team_id, "game_id": str(game["id"]), "scheduled_start": stamp(start)}
        if "starters" in roles and (starter := _confirmed_starter(articles, week, opponent)):
            confirmed["starters"].append({**starter, **fixture})
        if "actives" in roles:
            confirmed["actives"].extend({**report, **fixture} for report in
                                         _confirmed_actives(articles, nickname, week, opponent, start))
    return confirmed


def fetch_nfl_role_evidence(client, game, as_of):
    """Read both kinds of official evidence within the same pregame request budget."""
    return _fetch_confirmations(client, game, as_of, ("starters", "actives"))


def fetch_confirmed_starters(client, game, as_of):
    """Read official starter evidence. `as_of` is the observation deadline."""
    return _fetch_confirmations(client, game, as_of, ("starters",))["starters"]


def fetch_confirmed_actives(client, game, as_of):
    """Read explicit same-day active confirmations from official club reports."""
    return _fetch_confirmations(client, game, as_of, ("actives",))["actives"]
