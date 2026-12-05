"""Compare timestamped winner observations around a recorded availability report."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlsplit

from pipeline.common import digest, instant, stamp
from pipeline.ledger.journal import FREEZE_LEAD
from pipeline.ledger.observations import outright_moneyline, pregame_start

OUT_STATUSES = {"out", "inactive"}
MAX_EVENTS = 16


@dataclass(frozen=True)
class Report:
    player: str
    side: str
    status: str
    source: str
    published: datetime | None
    first_seen: datetime
    received: datetime

    @property
    def key(self):
        return self.side, "".join(character for character in self.player.casefold() if character.isalnum())

    @property
    def reference(self):
        return self.published or self.first_seen


def _time(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return instant(parsed) if parsed.tzinfo else None
    except (AttributeError, TypeError, ValueError, OverflowError):
        return None


def _probability(value):
    return isinstance(value, (float, int)) and not isinstance(value, bool) and 0 <= value <= 1


def _contract(row):
    identifier = row.get("market_id", row.get("id"))
    slug = row.get("slug")
    sides = row.get("sides") or {}
    if isinstance(sides, list):
        sides = {"long" if side.get("long") else "short": side.get("key") for side in sides}
    if (row.get("family") != "moneyline" or row.get("regulation_only") or not identifier or not slug
            or {sides.get("long"), sides.get("short")} != {"home", "away"}):
        return None
    return str(identifier), slug, sides["long"], sides["short"]


def _report(row, teams, observed, start):
    source = row.get("source") or ""
    link = urlsplit(source)
    player = row.get("player")
    side = teams.get(str(row.get("team_id")))
    status = str(row.get("status") or "").casefold().strip()
    received = _time(row.get("seen_at"))
    first_seen = _time(row.get("first_seen_at")) or received
    if (link.scheme != "https" or not link.netloc or not player or not side or not status
            or not received or not observed <= received < start or not first_seen <= received):
        return None
    published = _time(row.get("published_at"))
    if row.get("published_at") and (not published or published > received):
        return None
    # The NFL website adapter timestamps its two undated league sources at lookup.
    if link.hostname in {"www.nfl.com", "nfl.com"}:
        published = None
    if published and published > first_seen:
        return None
    return Report(player, side, status, source, published, first_seen, received)


def _records(game, observations, start):
    records = []
    for observation in observations:
        if (observation.get("sport") != game["sport"] or str(observation.get("game_id")) != str(game["id"])
                or observation.get("scheduled_start") != game["start"]):
            continue
        observed = _time(observation.get("observed_at"))
        if observed is not None and observed < start:
            records.append((observed, observation))
    return sorted(records, key=lambda item: (item[0], item[1].get("kind") != "news"))


def _midpoint(quote, observed):
    bid, ask = quote.get("bid"), quote.get("ask")
    quoted = _time(quote.get("quoted_at")) if quote.get("quoted_at") else observed
    source = _time(quote.get("source_at")) if quote.get("source_at") else quoted
    if (not _probability(bid) or not _probability(ask) or bid > ask
            or source is None or quoted is None or not source <= quoted <= observed):
        return None
    return source, observed, (bid + ask) / 2


def _timeline(game, frozen, records, start, cutoff):
    teams = {str(game[side]["id"]): side for side in ("home", "away")}
    prices, models, reports = defaultdict(list), defaultdict(list), []
    live_markets = game.get("markets") or []
    frozen_markets = ((frozen or {}).get("game") or {}).get("markets") or []
    known = {_contract(market) for market in [*live_markets, *frozen_markets] if outright_moneyline(market)}
    for _, row in records:
        if row.get("kind") == "news":
            known.update(_contract(quote) for quote in (row.get("markets") or {}).values())
            known.add(_contract(row.get("model") or {}))
    known.discard(None)

    with_news = {at for at, row in records if row.get("kind") == "news" and row.get("availability")}
    for observed, row in records:
        for quote in (row.get("markets") or row.get("book") or {}).values():
            contract = _contract(quote)
            if contract in known and (point := _midpoint(quote, observed)):
                prices[contract].append(point)
        if row.get("kind") == "event" and observed in with_news:
            continue
        availability = row.get("availability") or {}
        # Legacy reports rounded their clocks down to the beginning of the second.
        receipt_floor = observed if row.get("kind") == "news" else observed.replace(microsecond=0)
        seen = [report for item in availability.get("reports", ())
                if (report := _report(item, teams, receipt_floor, start)) is not None]
        reports.extend(seen)
        run = row.get("model") or {}
        contract = _contract(run)
        inputs, ready = _time(run.get("inputs_at")), _time(run.get("ready_at"))
        if contract in known and inputs and ready and observed <= inputs <= ready <= cutoff:
            applied = {report.key for report in seen if report.status in OUT_STATUSES and report.received <= inputs}
            models[contract].append((ready, run["probabilities"], applied))
    return prices, models, reports


def _out_events(reports, start):
    """A repeated OUT in later editions is still the same report event."""
    latest_status, out, superseded = {}, {}, {}
    for report in sorted(reports, key=lambda item: item.received):
        prior = latest_status.get(report.key)
        latest_status[report.key] = report
        if report.status in OUT_STATUSES:
            if prior is None or prior.status not in OUT_STATUSES:
                # A prior newer non-OUT reading contradicts an older publication clock.
                if prior and report.reference <= prior.received:
                    report = Report(report.player, report.side, report.status, report.source,
                                    None, report.received, report.received)
                out[report.key] = report
                superseded.pop(report.key, None)
        elif prior and prior.status in OUT_STATUSES:
            superseded[report.key] = report.received
    return [(report, superseded.get(key, start)) for key, report in out.items()]


def _snapshot(point):
    return {"at": stamp(point[0]), "probability": round(point[1], 6)} if point else None


def _comparison(report, end, locked, prices, models, preferred):
    reference = report.reference
    # A receipt-only report has second-resolution legacy clocks. Require a different second.
    def before(at):
        return at < reference if report.published else at.replace(microsecond=0) < reference.replace(microsecond=0)

    def after(at):
        edge = at > reference if report.published else at.replace(microsecond=0) > reference.replace(microsecond=0)
        return edge and at < end

    ranked = []
    for contract in prices.keys() | models.keys():
        if locked and preferred and contract != preferred:
            continue
        quote_before, quote_after, model_before, model_after = [], [], [], []
        for quoted, observed, midpoint in prices.get(contract, ()):
            point = quoted, midpoint if report.side == contract[2] else 1 - midpoint
            if before(observed):
                quote_before.append(point)
            elif after(quoted) and observed < end:
                quote_after.append(point)
        for ready, probabilities, applied in models.get(contract, ()):
            value = probabilities.get(report.side)
            if not _probability(value):
                continue
            if before(ready):
                model_before.append((ready, value))
            elif not locked and after(ready) and report.key in applied:
                model_after.append((ready, value))

        def points(earlier, later):
            return {"before": _snapshot(max(earlier, default=None)), "after": _snapshot(min(later, default=None))}

        model, polymarket = points(model_before, model_after), points(quote_before, quote_after)
        pairs = sum(all(points.values()) for points in (model, polymarket))
        count = sum(point is not None for points in (model, polymarket) for point in points.values())
        distances = sum(abs((instant(point["at"]) - reference).total_seconds())
                        for points in (model, polymarket) for point in points.values() if point)
        ranked.append(((pairs, count, contract == preferred, -distances, contract), model, polymarket))
    if ranked:
        quality, model, polymarket = max(ranked, key=lambda row: row[0])
        return quality[:2], model, polymarket
    return (0, 0), dict(before=None, after=None), dict(before=None, after=None)


def news_movement(game, frozen, observations):
    """Select real pregame snapshots either side of each report, with drift for the same contract only."""
    if not observations or any(not (game.get(side) or {}).get("id") for side in ("home", "away")):
        return None
    start = pregame_start(game)
    if frozen and frozen.get("scheduled_start") != game["start"]:
        frozen = None
    cutoff = min(_time((frozen or {}).get("cutoff")) or start - FREEZE_LEAD, start - FREEZE_LEAD)
    records = _records(game, observations, start)
    prices, models, reports = _timeline(game, frozen, records, start, cutoff)
    displayed = (frozen or {}).get("game") or game
    primary = next((market for market in displayed.get("markets", ()) if outright_moneyline(market)), {})
    preferred = _contract(primary)
    events = []
    for report, end in _out_events(reports, start):
        locked = bool((frozen or {}).get("status") == "FROZEN" and report.first_seen >= cutoff)
        quality, model, polymarket = _comparison(report, end, locked, prices, models, preferred)
        event_key = digest([game["sport"], str(game["id"]), game["start"], report.key, report.first_seen.isoformat()])[:16]
        events.append((quality, report.first_seen, {
            "id": event_key, "player": report.player, "team": game[report.side]["name"],
            "status": report.status.capitalize(), "source": report.source,
            "reported_at": stamp(report.published) if report.published else None,
            "seen_at": stamp(report.first_seen), "reference_at": stamp(report.reference), "forecast_locked": locked,
            "model": model, "polymarket": polymarket,
        }))
    if events:
        events.sort(key=lambda item: (item[0], item[1], item[2]["player"]), reverse=True)
        return {"cutoff": stamp(cutoff), "events": [event for _, _, event in events[:MAX_EVENTS]]}
    return None
