"""Read-only Polymarket US sports markets, quotes, and authoritative payouts."""
from datetime import datetime, timezone
import math
import re
import unicodedata
from urllib.error import HTTPError
from urllib.parse import quote

from pipeline.common import SourceError

BASE = "https://gateway.polymarket.us"
LEAGUES = {"NFL": "nfl", "NBA": "nba", "CFB": "cfb", "CBB": "cbb",
           "MCBB": "cbb", "WCBB": "wcbb"}

NBA_PROPS = {
    "points": "points",
    "rebounds": "rebounds",
    "assists": "assists",
    "threes": "threes",
    "steals": "steals",
    "blocks": "blocks",
    "points_rebounds_assists": "pra",
    "double_double": "double_double",
    "triple_double": "triple_double",
}
NFL_PROPS = {
    "passing_yards": "passing_yards",
    "passing_attempts": "pass_attempts",
    "passing_completions": "pass_completions",
    "passing_touchdowns": "passing_tds",
    "interceptions_thrown": "interceptions_thrown",
    "rushing_yards": "rushing_yards",
    "rushing_attempts": "rushing_attempts",
    "receiving_yards": "receiving_yards",
    "receptions": "receptions",
    "scrimmage_yards": "scrimmage_yards",
    "longest_reception": "longest_reception",
    "touchdowns": "touchdowns_scored",
    "fantasy_points_ppr": "fantasy_ppr",
    "first_touchdown": "first_td",
    "team_first_touchdown": "team_first_td",
    "most_passing_yards": "most_passing_yards",
}
PROP_TYPES = {
    "NBA": {f"basketball_player_{raw}": family for raw, family in NBA_PROPS.items()},
    "NFL": {f"football_player_{raw}": family for raw, family in NFL_PROPS.items()},
}
BINARY_PROPS = {"double_double", "triple_double", "first_td", "team_first_td",
                "most_passing_yards"}
GAME_TYPES = {
    f"{sport}_team_full_game_{suffix}": family
    for sport in ("football", "basketball")
    for suffix, family in (("winner", "moneyline"), ("spread", "spread"), ("total", "total"))
}
GAME_TYPES["football_game_full_game_total"] = "total"
NOT_A_PREGAME_PRICE = {"CLOSED", "EXPIRED", "SETTLED", "HALTED",
                       "MARKET_STATE_CLOSED", "MARKET_STATE_EXPIRED",
                       "MARKET_STATE_SETTLED", "MARKET_STATE_HALTED",
                       "MARKET_STATUS_CLOSED", "MARKET_STATUS_RESOLVED",
                       "MARKET_STATUS_HALTED"}
MAIN_GROUPS = {"game-lines/spread/full-game": "spread",
               "game-lines/totals/full-game": "total"}
QUALITATIVE_NAME = r"(?:record|score|throw|finish|have|make|register|reach|get)"
NUMBER = r"([0-9]+(?:\.[0-9]+)?)"
FAMILY_TITLES = {
    "points": "Points", "rebounds": "Total Rebounds", "assists": "Assists",
    "threes": "Made 3-Pointers", "steals": "Steals", "blocks": "Blocks",
    "pra": "Points + Rebounds + Assists", "double_double": "Double-Double",
    "triple_double": "Triple-Double", "passing_yards": "Passing Yards",
    "pass_attempts": "Pass Attempts", "pass_completions": "Pass Completions",
    "passing_tds": "Passing Touchdowns", "interceptions_thrown": "Interceptions Thrown",
    "rushing_yards": "Rushing Yards", "rushing_attempts": "Rushing Attempts",
    "receiving_yards": "Receiving Yards", "receptions": "Receptions",
    "scrimmage_yards": "Scrimmage Yards", "longest_reception": "Longest Reception",
    "touchdowns_scored": "Touchdowns Scored", "fantasy_ppr": "Fantasy Points (PPR)",
    "first_td": "First TD Scorer", "team_first_td": "Team's First TD Scorer",
    "most_passing_yards": "Most Passing Yards",
}


def _number(value):
    if isinstance(value, dict):
        value = value.get("value")
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _probability(value):
    result = _number(value)
    if result is None or not 0 <= result <= 1:
        return None
    return result


def _time(value):
    if isinstance(value, datetime) and value.tzinfo:
        return value.astimezone(timezone.utc)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return datetime.fromtimestamp(value / 1000 if value > 10_000_000_000 else value, timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if not isinstance(value, str):
        return None
    value = re.sub(r"(\.\d{6})\d+", r"\1", value.replace("Z", "+00:00"))
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed.astimezone(timezone.utc) if parsed.tzinfo else None


def _observed_at():
    return datetime.now(timezone.utc).isoformat()


def _team_tokens(team):
    if isinstance(team, str):
        team = {"name": team}
    names = set()
    abbreviations = set()
    for key, value in (team or {}).items():
        if not isinstance(value, str):
            continue
        value = re.sub(r"\s*\((?:W|Women|M|Men)\)\s*$", "", value, flags=re.I)
        normalized = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
        normalized = re.sub(r"[^a-z0-9]", "", normalized.lower().replace("&", "and"))
        if key in {"name", "displayName", "shortDisplayName", "shortName", "safeName",
                   "short_name", "alias", "mascot", "location", "nickname", "team_name"} and len(normalized) >= 4:
            names.add(normalized)
        if key in {"abbr", "abbreviation", "displayAbbreviation", "code"} and len(normalized) >= 2:
            abbreviations.add(normalized)
    return names, abbreviations


def _team_score(left, right):
    left_names, left_abbrs = _team_tokens(left)
    right_names, right_abbrs = _team_tokens(right)
    if left_names & right_names:
        return 8 + max(map(len, left_names & right_names)) / 100
    if left_abbrs & right_abbrs:
        return 6 + max(map(len, left_abbrs & right_abbrs)) / 100
    if any(len(a) >= 6 and len(b) >= 6 and (a.startswith(b) or b.startswith(a))
           for a in left_names for b in right_names):
        return 4
    return 0


def _event_teams(event):
    teams = event.get("teams") or ()
    if len(teams) == 2:
        return teams
    for market in event.get("markets") or ():
        if GAME_TYPES.get(_type(market)) == "moneyline":
            teams = [side.get("team") for side in market.get("marketSides") or ()]
            if len(teams) == 2 and all(teams):
                return teams
    return ()


def match_event(game, events):
    """Match only an unambiguous same-league, near-time pair of teams."""
    start = _time(game.get("start") or game.get("start_time"))
    if not start:
        return None
    league = LEAGUES.get(str(game.get("sport") or "").upper())
    eligible = []
    for event in events:
        if not event.get("id") or event.get("closed") or event.get("hidden") or event.get("ended"):
            continue
        event_league = (event.get("primaryTag") or {}).get("league") or {}
        if league and event_league.get("slug") and event_league["slug"] != league:
            continue
        event_start = _time(event.get("startTime") or event.get("startDate"))
        if not event_start:
            continue
        seconds_apart = abs((start - event_start).total_seconds())
        if seconds_apart > 6 * 3600:
            continue
        teams = _event_teams(event)
        if not teams:
            continue
        first, second = teams
        home, away = game.get("home"), game.get("away")
        orientations = (
            (_team_score(home, first), _team_score(away, second)),
            (_team_score(home, second), _team_score(away, first)),
        )
        score = max((sum(pair) for pair in orientations if all(pair)), default=0)
        if score:
            eligible.append((score, seconds_apart, event))
    eligible.sort(key=lambda candidate: (-candidate[0], candidate[1]))
    if not eligible or len(eligible) > 1 and eligible[0][:2] == eligible[1][:2]:
        return None
    return eligible[0][2]


def _type(market):
    return str(market.get("sportsMarketType") or "").lower()


def _quotes(bid_value, ask_value):
    bid, ask = _probability(bid_value), _probability(ask_value)
    if bid in (None, 0) or ask in (None, 1) or bid > ask:
        has_bid, has_ask = bid not in (None, 0), ask not in (None, 1)
        if has_bid and has_ask:
            status = "crossed"
        else:
            status = "one_sided" if has_bid or has_ask else "unavailable"
        return {"bid": bid, "ask": ask, "midpoint": None, "status": status}
    return {"bid": bid, "ask": ask, "midpoint": (bid + ask) / 2, "status": "two_sided"}


def _team_key(source_team, game):
    home_score = _team_score(source_team, game.get("home"))
    away_score = _team_score(source_team, game.get("away"))
    if home_score == away_score:
        return None
    return "home" if home_score > away_score else "away"


def _market_sides(raw, game, family, quotes):
    sides = []
    for item in raw.get("marketSides") or ():
        is_long = item.get("long")
        side_id = item.get("id")
        if not isinstance(is_long, bool) or side_id is None:
            continue
        label = str(item.get("description") or "").strip()
        team = item.get("team") or {}
        team_key = _team_key(team, game)
        line = None
        if family == "total":
            key = label.lower()
            line = _number(raw.get("line"))
            if key not in {"over", "under"} or line is None:
                continue
            label = f"{label} {line:g}"
        elif family in {"moneyline", "spread"}:
            if not team_key:
                continue
            key = team_key
            if family == "spread":
                line = _number(label)
                if line is None:
                    signed = _number(raw.get("line"))
                    if signed is None:
                        continue
                    line = signed if is_long else -signed
                label = f"{(game.get(team_key) or {}).get('name') or team_key.title()} {line:+g}"
        else:
            key = "yes" if is_long else "no"
            if label.lower() != key:
                continue
            label = label.title()

        mid, bid, ask = quotes["midpoint"], quotes["bid"], quotes["ask"]
        sides.append({
            "id": str(side_id), "key": key, "label": label, "long": is_long, "line": line,
            "face": mid if mid is None or is_long else 1 - mid,
            "bid": bid if is_long else (round(1 - ask, 10) if ask is not None else None),
            "ask": ask if is_long else (round(1 - bid, 10) if bid is not None else None),
            "tradable": item.get("tradable") is not False,
            "team_id": str(item["teamId"]) if item.get("teamId") else None,
            "team_key": team_key,
        })
    if len(sides) != 2 or len({side["long"] for side in sides}) != 2 or len(
        {side["key"] for side in sides}
    ) != 2:
        return []
    return sorted(sides, key=lambda side: not side["long"])


def _condition(raw, rules, family):
    if family in BINARY_PROPS:
        return "yes", None
    line = _number(raw.get("line"))
    question = str(raw.get("question") or "")
    slug = str(raw.get("slug") or "")
    operator = None
    criterion = re.split(r"\b(?:in the|during the)\b", rules, maxsplit=1, flags=re.I)[0]
    for text in (criterion, question):
        inclusive = re.search(
            rf"(?:\bat least\s+{NUMBER}|{NUMBER}\s*(?:\+|or more\b))", text, re.I
        )
        strict = re.search(rf"\b(?:more than|strictly over|over|above)\s+{NUMBER}", text, re.I)
        match = inclusive or strict
        if match:
            stated = _number(next(group for group in match.groups() if group is not None))
            if line is not None and stated != line:
                return None, None
            line = stated
            operator = "ge" if inclusive else "gt"
            break
    suffix = re.search(r"-(gte|gt)([0-9]+(?:pt[0-9]+|\.[0-9]+)?)$", slug)
    if suffix:
        stated = _number(suffix.group(2).replace("pt", "."))
        if line is not None and stated != line:
            return None, None
        line = stated
        encoded_operator = {"gte": "ge", "gt": "gt"}[suffix.group(1)]
        if operator is not None and operator != encoded_operator:
            return None, None
        operator = encoded_operator
    if line is None or operator is None or line <= 0:
        return None, None
    if family != "fantasy_ppr" and not line.is_integer():
        return None, None
    return operator, int(line) if line.is_integer() else line


def _prop_player(raw):
    subject = raw.get("subject") or {}
    player_name = subject.get("displayName") or subject.get("name")
    if not player_name:
        question = str(raw.get("question") or "")
        match = re.match(rf"^Will\s+(.+?)\s+{QUALITATIVE_NAME}\b", question, re.I)
        if match:
            player_name = match.group(1).strip()
    player_id = raw.get("subjectId") or subject.get("id")
    return player_name, str(player_id) if player_id is not None else None


def _exact_terms(rules, family):
    """Return the stated payout when regulation ends tied or a line lands exactly."""
    if family not in {"moneyline", "spread", "total"}:
        return {}
    equality = r"\b(?:tie|tied|draw)\b" if family == "moneyline" else (
        r"\b(?:push|equal(?:s|ed)?|exact(?:ly)?|land(?:s|ed)? on)\b"
    )
    for sentence in re.split(r"(?<=[.!?])\s+", rules):
        if not re.search(equality, sentence, re.I):
            continue
        if re.search(r"\b50 cents\b|\$0?\.50\b", sentence, re.I):
            if family == "moneyline":
                return {"tie_payout": 0.5}
            return {"exact_payout": 0.5, "exact_rule": "push"}
        if "last fair market price" in sentence.lower():
            return {"exact_rule": "fair_market"}
    # Integer totals using explicitly binary, strictly-over language settle to
    # No at equality unless a distinct equality settlement is written.
    if family == "total" and re.search(r"settle to yes if\b[^.!?]+\bover\s+\d", rules, re.I):
        return {"exact_payout": 0.0, "exact_rule": "no"}
    return {}


def _market(raw, game, family, category, observed_at):
    market_id, slug = raw.get("id"), raw.get("slug")
    statuses = {str(raw.get(key) or "").upper() for key in ("ep3Status", "state", "status")}
    if (not market_id or not slug or raw.get("closed") or raw.get("hidden")
            or raw.get("active") is False or statuses & NOT_A_PREGAME_PRICE):
        return None
    text_parts = dict.fromkeys(raw.get(key) for key in ("description", "rulesDisclaimer")
                             if isinstance(raw.get(key), str) and raw[key].strip())
    rules = "\n\n".join(text_parts)
    if not rules:
        return None

    quotes = _quotes(raw.get("bestBidQuote"), raw.get("bestAskQuote"))
    sides = _market_sides(raw, game, family, quotes)
    if not sides:
        return None

    line = None
    if family == "spread":
        home = next(side for side in sides if side["key"] == "home")
        away = next(side for side in sides if side["key"] == "away")
        if home["line"] != -away["line"]:
            return None
        line = home["line"]
    elif family == "total":
        line = _number(raw.get("line"))
    label = {"moneyline": "Winner", "spread": "Point Spread", "total": "Over/Under"}.get(family)
    result = {
        "id": str(market_id), "slug": str(slug), "family": family, "category": category,
        "line": line, "label": label, "title": raw.get("title"), "question": raw.get("question"),
        "sides": sides, "rules": rules, "provider_line": _number(raw.get("line")),
        "quote": quotes, "quoted_at": observed_at, "quote_source": "event_best_bid_offer",
        "minimum_trade_qty": _number(raw.get("minimumTradeQty")),
        "open_interest": _number(raw.get("openInterest")), "volume": _number(raw.get("volume")),
        "includes_overtime": bool(re.search(r"overtime (?:is )?included", rules, re.I)),
        "regulation_only": bool(re.search(r"overtime (?:is )?(?:excluded|not included)|regulation (?:time )?only", rules, re.I)),
        "protected": bool(re.search(
            r"protected settlement|\(protected\)|"
            r"(?:first half|second half)[^.!?]{0,360}last fair market price",
            rules, re.I | re.S
        )),
        "fair_market_settlement": "last fair market price" in rules.lower(),
        "official_nba_first_game_book": bool(re.search(r"first official (?:NBA )?game\s*book", rules, re.I)),
        **_exact_terms(rules, family),
    }
    if category == "player_props":
        operator, threshold = _condition(raw, rules, family)
        player_name, player_id = _prop_player(raw)
        if operator is None or not player_name:
            return None
        prop_label = FAMILY_TITLES[family]
        if threshold is not None:
            prop_label = (f"{threshold:g}+ " if operator == "ge" else f"Over {threshold:g} ") + prop_label
        result.update({
            "line": threshold, "operator": operator, "label": prop_label, "stat": family,
            "player_id": player_id, "player_name": player_name,
            "player_team": sides[0]["team_key"],
            "no_participation_rule": "fair_market" if re.search(
                r"(?:participat\w*|take\w* (?:the court|at least one snap))"
                r"[^.!?]{0,430}last fair market price", rules, re.I
            ) else None,
            "split_on_tie": family == "most_passing_yards" and bool(re.search(
                r"divided by the number of tied players", rules, re.I
            )),
            "fractional_ppr": family == "fantasy_ppr",
        })
    return result


def _main_markers(event):
    state = event.get("eventState") or (event.get("metadata") or {}).get("gameState") or {}
    markers = {"spread": _number(state.get("mainSpreadLine")),
               "total": _number(state.get("mainTotalLine"))}
    for groups, id_key in ((state.get("marketGroupStats"), "marketGroupId"),
                           (event.get("marketGroups"), "id")):
        for group in groups or ():
            family = MAIN_GROUPS.get(group.get(id_key))
            if family and markers[family] is None:
                markers[family] = _number(group.get("line"))
    return markers


def _primary_ids(event):
    primary = set()
    for market in event.get("markets") or ():
        if market.get("isMainLine") is True or market.get("isPrimaryLine") is True:
            primary.add(str(market.get("id")))
    for group in event.get("marketGroups") or ():
        if group.get("id") not in MAIN_GROUPS:
            continue
        ids = group.get("marketIds") or ()
        if len(ids) == 1:
            primary.add(str(ids[0]))
    return primary


def _main_line(candidates, marker, primary_ids):
    if not candidates:
        return None
    primary = [market for market in candidates if market["id"] in primary_ids]
    if len(primary) == 1:
        eligible = primary
        selection = "polymarket_primary_market"
    elif marker is not None:
        eligible = [market for market in candidates if market["provider_line"] == marker]
        selection = "polymarket_main_line"
        if len(eligible) != 1:
            return None
    elif len(candidates) == 1:
        eligible = candidates
        selection = "single_listed_full_game_line"
    else:
        return None

    market = eligible[0]
    market["selection"] = selection
    return market


def _market_rank(market):
    midpoint = market["quote"]["midpoint"]
    spread = market["quote"]["ask"] - market["quote"]["bid"] if midpoint is not None else math.inf
    distance = abs(midpoint - 0.5) if midpoint is not None else math.inf
    return (round(distance, 12), round(spread, 12), -(market.get("volume") or 0), market["slug"])


def _market_path(slug, operation):
    return f"{BASE}/v1/markets/{quote(str(slug), safe='')}/{operation}"


class Polymarket:
    """Load live Polymarket United States market data through a shared HTTP client."""

    def __init__(self, client):
        self.client = client

    def fetch_events(self, sport):
        """Return the active-season league directory, including markets listed for future hours."""
        league = LEAGUES[sport.upper()]
        result = []
        seen = set()
        limit = 100
        offset = 0
        while True:
            payload = self.client.get_json(f"{BASE}/v2/leagues/{league}/events",
                                           {"limit": limit, "offset": offset})
            page = payload.get("events") if isinstance(payload, dict) else None
            if not isinstance(page, list):
                raise ValueError(f"Missing Polymarket US events array for {league}")
            response_league = (payload.get("league") or {}).get("slug")
            if response_league is not None and response_league != league:
                raise ValueError(f"Mismatched Polymarket US league response for {league}")
            unique = {str(event["id"]): event for event in page if isinstance(event, dict) and event.get("id")}
            fresh = [event for event_id, event in unique.items() if event_id not in seen]
            result.extend(fresh)
            seen.update(str(event["id"]) for event in fresh)
            if not fresh or len(page) < limit:
                return result
            offset += len(page)

    def markets_for_game(self, game, events, include_props=True, *, retain_ids=()):
        """Return an exact matched game's public main markets with pregame book prices."""
        sport = str(game["sport"]).upper()
        event = match_event(game, events)
        if event is None:
            return []
        event_id = quote(str(event["id"]), safe="")
        payload = self.client.get_json(f"{BASE}/v1/events/{event_id}", {"groups": "true"})
        observed_at = _observed_at()
        detail = payload.get("event") if isinstance(payload, dict) else None
        if not isinstance(detail, dict) or str(detail.get("id")) != str(event["id"]):
            raise ValueError(f"Mismatched Polymarket US event detail for {event_id}")
        if detail.get("live") or detail.get("ended") or detail.get("closed"):
            return []
        state = detail.get("eventState") or (detail.get("metadata") or {}).get("gameState") or {}
        if state.get("live") or state.get("ended"):
            return []

        game_lines = {"moneyline": [], "spread": [], "total": []}
        markers = _main_markers(detail)
        list_markers = _main_markers(event)
        primary_ids = _primary_ids(detail) | _primary_ids(event)
        props = {}
        retained = {}
        retain_ids = {str(identifier) for identifier in retain_ids}
        prop_types = PROP_TYPES.get(sport, {})
        for raw in detail.get("markets") or ():
            kind = _type(raw)
            retain = str(raw.get("id")) in retain_ids
            market = None
            if kind in GAME_TYPES:
                family = GAME_TYPES[kind]
                market = _market(raw, game, family, "game_lines", observed_at)
                if market:
                    game_lines[family].append(market)
            elif kind in prop_types and (include_props or retain):
                family = prop_types[kind]
                market = _market(raw, game, family, "player_props", observed_at)
                if market and include_props:
                    key = (market["player_name"].casefold(), market["player_team"] or "", family)
                    props.setdefault(key, []).append(market)
            if retain and market:
                retained[market["id"]] = market
        chosen = []
        for family, candidates in game_lines.items():
            marker = markers.get(family)
            if marker is None:
                marker = list_markers.get(family)
            market = _main_line(candidates, marker, primary_ids)
            if market:
                chosen.append(market)
        for key in sorted(props):
            listed = props[key]
            priced = [prop for prop in listed if prop["quote"]["midpoint"] is not None]
            prop = min(priced, key=_market_rank) if priced else listed[0] if len(listed) == 1 else None
            if prop is None:
                continue
            prop["selection"] = ("listed_player_contract" if prop["line"] is None or not priced
                                 else "player_rung_closest_to_even")
            chosen.append(prop)
        selected_ids = {market["id"] for market in chosen}
        for identifier in sorted(retained.keys() - selected_ids):
            market = retained[identifier]
            market["selection"] = "frozen_exact_contract"
            chosen.append(market)
        for market in chosen:
            market["event_id"] = str(event["id"])
        return chosen

    def fetch_bbo(self, slug, *, timeout=None):
        """Return signed long-side BBO and a UTC observation time."""
        options = {"timeout": timeout, "retry": False} if timeout is not None else {}
        payload = self.client.get_json(_market_path(slug, "bbo"), **options)
        data = payload.get("marketData") if isinstance(payload, dict) else None
        if not isinstance(data, dict) or data.get("marketSlug", str(slug)) != str(slug):
            raise ValueError(f"Missing or mismatched Polymarket US quote for {slug}")
        quotes = _quotes(data.get("bestBid"), data.get("bestAsk"))
        state = data.get("state")
        if str(state or "").upper() in NOT_A_PREGAME_PRICE:
            quotes.update(midpoint=None, status="unavailable")
        return {
            **quotes, "quoted_at": _observed_at(), "state": state, "market_slug": data.get("marketSlug"),
            "bid_depth": _number(data.get("bidDepth")), "ask_depth": _number(data.get("askDepth")),
            "bid_shares": _number(data.get("bidShares")), "ask_shares": _number(data.get("askShares")),
            "source": "market_best_bid_offer",
        }

    def fetch_history(self, slug, start, end):
        """Return display-price history with source timestamps, always bounded by end."""
        beginning, cutoff = _time(start), _time(end)
        if not beginning or not cutoff or not 0 < (cutoff - beginning).total_seconds() <= 86400:
            raise ValueError("Polymarket US history requires a UTC window of up to 24 hours")
        payload = self.client.get_json(f"{BASE}/v1/price-history", {
            "symbol": str(slug), "timestamp.startTimestamp": int(beginning.timestamp()),
            "timestamp.endTimestamp": int(cutoff.timestamp()), "fidelity": 1,
        })
        history = payload.get("history") if isinstance(payload, dict) else None
        if not isinstance(history, list):
            raise ValueError(f"Missing Polymarket US price history array for {slug}")
        observed = []
        for sample in history:
            timestamp = _time(sample.get("timestamp"))
            if timestamp is None or not beginning <= timestamp <= cutoff:
                continue
            long, short = _probability(sample.get("longPrice")), _probability(sample.get("shortPrice"))
            midpoint = _quotes(round(1 - short, 10), long)["midpoint"] if short is not None else None
            observed.append({
                "timestamp": timestamp.isoformat(), "long_display": long, "short_display": short,
                "midpoint": midpoint, "source": "historical_display_price",
            })
        return sorted(observed, key=lambda sample: sample["timestamp"])

    def fetch_settlement(self, slug):
        """Return the official long-side cash payout when settlement is available."""
        try:
            payload = self.client.get_json(_market_path(slug, "settlement"))
        except (HTTPError, SourceError) as error:
            status = getattr(error, "code", None) or getattr(error.__cause__, "code", None)
            if status != 404:
                raise
            return None
        if not isinstance(payload, dict) or payload.get("slug", str(slug)) != str(slug):
            raise ValueError(f"Invalid Polymarket US settlement response for {slug}")
        return _probability(payload.get("settlement"))
