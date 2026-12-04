"""Settlements for immutable, exact Polymarket US contracts."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
import re
from zoneinfo import ZoneInfo

from ..models.props import box_value, clears, identity, is_yes, number, timestamp


GAME_FAMILIES = {"moneyline", "spread", "total"}


def _price(value):
    if isinstance(value, bool):
        return None
    try:
        result = Decimal(str(value))
        return result if result.is_finite() and 0 <= result <= 1 else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def _score(game):
    result = game.get("score") or {}
    return (
        number(result.get("away", (game.get("away") or {}).get("score"))),
        number(result.get("home", (game.get("home") or {}).get("score"))),
    )


def _game_outcome(game, market):
    if market.get("regulation_only"):
        score = game.get("regulation_score") or {}
        away, home = number(score.get("away")), number(score.get("home"))
    else:
        away, home = _score(game)
    if away is None or home is None:
        return None, None, None
    family = market.get("family")
    line = number(market.get("line"))
    home_margin = home - away
    actual = {"away": int(away), "home": int(home)}
    if family == "moneyline":
        if home_margin == 0:
            return actual, None, "tie"
        return actual, {"home": int(home_margin > 0), "away": int(home_margin < 0)}, None
    if line is None:
        return actual, None, None
    if family == "spread":
        gap = home_margin + line
        if gap == 0:
            return actual, None, "push"
        return actual, {"home": int(gap > 0), "away": int(gap < 0)}, None
    if family == "total":
        total = home + away
        actual["total"] = int(total)
        if total == line:
            return actual, None, "push"
        return actual, {"over": int(total > line), "under": int(total < line)}, None
    return actual, None, None


def _find_player(game, market):
    player_id = str(market.get("player_id") or "")
    name = identity(market.get("player_name"))
    side = market.get("player_team")
    team_id = str((game.get(side) or {}).get("id") or "") if side in {"home", "away"} else ""
    players = [player for player in game.get("players") or ()
               if not team_id or str(player.get("team_id") or "") == team_id]
    if name:
        players = [player for player in players if identity(player.get("name")) == name]
    if player_id:
        matches = [player for player in players if str(player.get("id") or "") == player_id]
        if len(matches) == 1:
            return matches[0]
    if name and len(players) == 1:
        return players[0]
    return None


def _participation(player, sport):
    if isinstance(player.get("participated"), bool):
        return player["participated"]
    stats = player.get("stats") or {}
    if sport == "NBA":
        minutes = box_value(stats, "minutes", for_grade=True)
        if minutes is not None and minutes > 0:
            return True
        # 0:00 in a displayed stat line is rounded, whereas an explicit DNP
        # and actual game-book entry evidence are decisive.
        return None
    snaps = box_value(stats, "snaps", for_grade=True)
    if snaps is not None and (snaps > 0 or player.get("snaps_complete")):
        return snaps > 0
    positive_stats = ("pass_attempts", "rushing_attempts", "receptions", "targets")
    if any((box_value(stats, key, for_grade=True) or 0) > 0 for key in positive_stats):
        return True
    return None


def _first_gamebook_needed(game, market, sport):
    if sport != "NBA":
        return False
    if market.get("official_nba_first_game_book"):
        return True
    start = timestamp(game.get("start") or game.get("date"))
    if start is None:
        return True
    return start.astimezone(ZoneInfo("America/New_York")).date().isoformat() >= "2026-11-16"


def _first_nba_box(game, player):
    return bool(game.get("nba_first_gamebook_verified")) and (
        bool(player.get("from_first_gamebook")) or bool(game.get("players_from_first_gamebook"))
    )


def _td_scorer(play, players):
    if play.get("touchdown_scorer") is not None:
        candidate = play["touchdown_scorer"]
        if isinstance(candidate, dict):
            return candidate.get("id"), candidate.get("name")
        return str(candidate), None
    text = str(play.get("text") or play.get("shortText") or "")
    prefix = re.split(r"\s+[-−]?\d+\s+(?:Yd|Yard)", text, maxsplit=1, flags=re.I)[0]
    target = identity(prefix)
    matches = [player for player in players if identity(player.get("name")) == target]
    if len(matches) == 1:
        return matches[0].get("id"), matches[0].get("name")
    participants = play.get("participants") or ()
    for participant in participants:
        role = str(participant.get("type") or participant.get("role") or "").lower()
        athlete = participant.get("athlete") or {}
        if role in {"scorer", "touchdownscorer", "receiver", "rusher", "returner"}:
            return athlete.get("id"), athlete.get("displayName") or athlete.get("name")
    return None


def _is_touchdown(play):
    if isinstance(play.get("touchdown"), bool):
        return play["touchdown"]
    category = str((play.get("type") or {}).get("text") or "")
    details = play.get("scoringType") or {}
    scoring_type = str(details.get("displayName") or details.get("name") or "")
    return "touchdown" in f"{category} {scoring_type}".lower()


def _ordered_scoring_plays(game):
    plays = game.get("scoring_plays")
    if not isinstance(plays, list):
        return None
    sequenced = []
    for index, play in enumerate(plays):
        period = number((play.get("period") or {}).get("number"))
        clock = number((play.get("clock") or {}).get("value"))
        if period is None or clock is None:
            if game.get("scoring_plays_complete"):
                return plays
            return None
        sequenced.append((period, -clock, index, play))
    ordered = [item[3] for item in sorted(sequenced)]
    if game.get("scoring_plays_complete"):
        return ordered
    final = _score(game)
    if not game.get("verified_final") or None in final:
        return None
    previous = (0, 0)
    for play in ordered:
        current = (number(play.get("awayScore")), number(play.get("homeScore")))
        if None in current:
            return None
        change = tuple(score - prior for score, prior in zip(current, previous, strict=True))
        # ESPN scoring records can include the one- or two-point conversion
        # with their touchdown. Opposing scores cannot rise on one record.
        if min(change) < 0 or max(change) > 8 or (change[0] and change[1]):
            return None
        previous = current
    return ordered if previous == final else None


def _first_touchdown(game, player, team_only):
    plays = _ordered_scoring_plays(game)
    if plays is None:
        return None, None
    player_team = str(player.get("team_id") or "")
    if team_only and not player_team:
        return None, None
    td_plays = [play for play in plays if _is_touchdown(play)]
    if not td_plays:
        return "No touchdown", False
    for play in td_plays:
        team_id = str(play.get("team_id") or (play.get("team") or {}).get("id") or "")
        if team_only and not team_id:
            return None, None
        if team_only and team_id != player_team:
            continue
        scorer = _td_scorer(play, game.get("players") or ())
        if scorer is None:
            return None, None
        scorer_id, scorer_name = scorer
        matches = bool(
            (scorer_id and str(scorer_id) == str(player.get("id") or "")) or
            (scorer_name and identity(scorer_name) == identity(player.get("name")))
        )
        return scorer_name or str(scorer_id), matches
    return "No team touchdown", False


def _passing_rank(game, player):
    passers = []
    for row in game.get("players") or ():
        stats = row.get("stats") or {}
        attempts = box_value(stats, "pass_attempts", for_grade=True)
        yards = box_value(stats, "passing_yards", for_grade=True)
        if yards is not None and attempts:
            passers.append((row.get("id"), yards))
    target = next((yards for key, yards in passers if str(key) == str(player.get("id"))), None)
    if target is None or len(passers) < 2:
        return target, None, None
    lead = max(yards for _, yards in passers)
    tied = sum(yards == lead for _, yards in passers)
    return target, (1 / tied if target == lead else 0), tied if target == lead and tied > 1 else None


def _protected(market):
    rules = str(market.get("rules") or "").lower()
    return bool(market.get("protected")) or ("first half" in rules and "last fair" in rules)


def _prop_outcome(game, market):
    family = market.get("family")
    sport = str(game.get("sport") or "").upper()
    player = _find_player(game, market)
    if player is None:
        return None, None, None, None
    participated = _participation(player, sport)
    if participated is False:
        return "Did not play", None, "nonparticipation", None
    stats = player.get("stats") or {}
    if _first_gamebook_needed(game, market, sport) and not _first_nba_box(game, player):
        return None, None, None, None
    if family == "most_passing_yards":
        actual, win, tied = _passing_rank(game, player)
        if tied and not market.get("split_on_tie"):
            return actual, None, None, None
        special = "rank_tie" if tied else None
    elif family in {"first_td", "team_first_td"}:
        actual, win = _first_touchdown(game, player, family == "team_first_td")
        special = None
    else:
        actual = box_value(stats, family, for_grade=True)
        win = clears(actual, market) if actual is not None else None
        special = None
    if participated is not True:
        return actual, None, special, None
    if _protected(market) and win is not None and win == 0:
        if player.get("first_half_only") is True:
            return actual, None, "protected_first_half", None
        if player.get("first_half_only") is not False:
            return actual, None, None, None
    if win is None:
        return actual, None, special, None
    result = {
        side.get("key"): float(win) if is_yes(side) else float(1 - win)
        for side in market.get("sides") or () if side.get("key")
    }
    source = "official_game_book" if _first_nba_box(game, player) or game.get("nfl_official_gamebook") else "verified_game_end_stats"
    return actual, result, special, source


def _fractional_reason(official, special, market, actual, payout):
    family = market.get("family")
    reported = str(official.get("reason") or official.get("settlementType") or "").lower() if isinstance(official, dict) else ""
    if re.search(r"\b(void|lfmp|non[-_ ]?participation|fair[-_ ]?market|protected)\b", reported):
        return "fair_market_value", "VOID"
    if special in {"nonparticipation", "protected_first_half"}:
        return special, "VOID"
    if special in {"tie", "push"} and market.get("exact_rule") == "fair_market":
        return "fair_market_value", "VOID"
    if special in {"tie", "push"} and payout == Decimal("0.5"):
        return special, "PUSH"
    if family == "most_passing_yards" and (special == "rank_tie" or "tie" in reported):
        return "rank_tie", "SPLIT"
    if family in GAME_FAMILIES and payout == Decimal("0.5") and actual is None:
        return "exchange_half_payout", "SPLIT"
    return "fractional_exchange_payout", "SPLIT"


def _binary_grade(payout):
    return "WIN" if payout == 1 else "LOSS"


def _official_result(game, market, official, actual, special):
    raw = official.get("settlement", official.get("payout")) if isinstance(official, dict) else official
    price = _price(raw)
    if price is None:
        return None
    sides = {}
    candidates = [side for side in market.get("sides") or () if side.get("key")]
    if len(candidates) < 1 or len({bool(is_yes(side)) for side in candidates}) != min(2, len(candidates)):
        return None
    if game.get("status") in {"canceled", "cancelled"} and market.get("fair_market_settlement"):
        fractional_reason, fractional = "canceled_fair_market_value", "VOID"
    else:
        fractional_reason, fractional = _fractional_reason(official, special, market, actual, price)
    for side in candidates:
        payout = price if is_yes(side) else 1 - price
        grade = fractional if 0 < payout < 1 or fractional == "VOID" else _binary_grade(payout)
        sides[side["key"]] = {"grade": grade, "payout": float(payout)}
    reason = fractional_reason if 0 < price < 1 or fractional == "VOID" else "binary_exchange_settlement"
    if actual is None and game.get("status") in {"postponed", "canceled", "cancelled"}:
        actual = str(game["status"]).capitalize()
    return {"market_id": str(market.get("id")), "actual": actual, "source": "polymarket_us",
            "reason": reason, "sides": sides}


def _known_push(market, special, sport):
    if special not in {"tie", "push"}:
        return None
    field = "tie_payout" if special == "tie" else "exact_payout"
    explicit = _price(market.get(field, market.get("push_payout")))
    if explicit is not None:
        return explicit
    rules = str(market.get("rules") or "").lower()
    equality = r"\b(?:tie|tied|draw)\b" if special == "tie" else r"\b(?:push|equal(?:s|ed)?|exact(?:ly)?)\b"
    if any(re.search(equality, sentence) and re.search(r"\$0?\.50\b|\b50 cents\b", sentence)
           for sentence in re.split(r"(?<=[.!?])\s+", rules)):
        return Decimal("0.5")
    if special == "tie" and sport == "NFL" and market.get("family") == "moneyline" and market.get("winner_without_tie"):
        return Decimal("0.5")
    return None


def grade_market(game, market, official=None, *, allow_verified_box=False):
    """Grade one immutable market. Return None while settlement is unresolved.

    An authoritative exchange price is expressed in dollars on the contract's
    long side. Display grade and numeric payout are independent fields.
    """
    family = market.get("family")
    if family in GAME_FAMILIES:
        actual, values, special = _game_outcome(game, market)
        source = "verified_final_score"
    else:
        actual, values, special, source = _prop_outcome(game, market)
    if official is not None:
        settlement = _official_result(game, market, official, actual, special)
        if settlement is not None:
            return settlement
    if not allow_verified_box or not game.get("verified_final"):
        return None
    if special in {"nonparticipation", "protected_first_half"}:
        return None
    if values is None:
        push_price = _known_push(market, special, str(game.get("sport") or "").upper())
        if push_price is None:
            return None
        payouts = {side["key"]: float(push_price if is_yes(side) else 1 - push_price)
                   for side in market.get("sides") or () if side.get("key")}
        reason = "exact_binary_outcome" if market.get("exact_rule") == "no" else special
        return {"market_id": str(market.get("id")), "actual": actual, "source": source,
                "reason": reason, "sides": {
                    key: {"grade": _binary_grade(payout) if payout in (0, 1) else "PUSH", "payout": payout}
                    for key, payout in payouts.items()
                }}
    sides = {}
    for side in market.get("sides") or ():
        key = side.get("key")
        if key not in values:
            return None
        payout = values[key]
        grade = "SPLIT" if 0 < payout < 1 else _binary_grade(payout)
        sides[key] = {"grade": grade, "payout": payout}
    if not sides:
        return None
    return {"market_id": str(market.get("id")), "actual": actual, "source": source,
            "reason": special or "verified_result", "sides": sides}
