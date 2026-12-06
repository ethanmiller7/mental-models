"""Collect season statistics outside the pregame forecast scheduler."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import logging
from math import isfinite
from pathlib import Path
from urllib.parse import urlsplit

from pipeline.common import SPORTS, Http, day, instant, now, read_json, stamp, write_json


LOG = logging.getLogger(__name__)
STATS_SCHEMA = 1


def stats_path(state, sport):
    return state / "working" / "stats" / f"{sport.lower()}.json"


def valid_stats(data, sport):
    if (not isinstance(data, dict) or data.get("schema") != STATS_SCHEMA or data.get("sport") != sport
            or not isinstance(data.get("season"), str) or not data["season"] or not data.get("as_of")):
        return False
    try:
        instant(data["as_of"])
    except (ValueError, TypeError, OverflowError):
        return False
    sources = data.get("sources")
    if not isinstance(sources, list) or not sources or any(
        not isinstance(source, dict) or not isinstance(source.get("label"), str)
        or not isinstance(source.get("url"), str) or urlsplit(source["url"]).scheme != "https"
        for source in sources
    ):
        return False
    for key in ("teams", "players"):
        section = data.get(key)
        if not isinstance(section, dict):
            return False
        metrics, rows = section.get("metrics"), section.get("rows")
        if not isinstance(metrics, list) or not isinstance(rows, list) or not metrics or not rows:
            return False
        metric_keys = set()
        for metric in metrics:
            if (not isinstance(metric, dict) or not isinstance(metric.get("key"), str) or not metric["key"]
                    or metric["key"] in metric_keys or not isinstance(metric.get("label"), str)):
                return False
            metric_keys.add(metric["key"])
        identifiers = set()
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("name"), str) or not row["name"]:
                return False
            identifier = row.get("id")
            if type(identifier) not in (str, int) or identifier == "" or str(identifier) in identifiers:
                return False
            identifiers.add(str(identifier))
            values = row.get("stats")
            if not isinstance(values, dict) or any(
                stat not in metric_keys or type(value) not in (float, int) or not isfinite(value)
                for stat, value in values.items()
            ):
                return False
    return True


def _load_stats(sport, sources, date):
    if sport in {"NFL", "NBA"}:
        from pipeline.sources.stats_pro import collect_pro_stats

        return collect_pro_stats(sport, sources, date)
    if sport == "CFB":
        from pipeline.sources.stats_football import collect_football_stats

        return collect_football_stats(sport, sources, date)
    from pipeline.sources.stats_basketball import collect_basketball_stats

    return collect_basketball_stats(sport, sources, date)


def refresh_stats(state, sources, date, sports=SPORTS, *, load=_load_stats, clock=now):
    """Replace a sport only after its team and player data both validate."""
    state = Path(state)

    def collect(sport):
        try:
            value = load(sport, sources, date)
            bundle = {**value, "schema": STATS_SCHEMA, "sport": sport, "as_of": stamp(clock())}
            if not valid_stats(bundle, sport):
                raise ValueError("invalid season statistics")
        except (OSError, ValueError, TypeError, KeyError, RuntimeError) as error:
            LOG.warning("%s statistics unavailable: %s", sport, error)
            return valid_stats(read_json(stats_path(state, sport)), sport)
        path = stats_path(state, sport)
        prior = read_json(path, {})
        if prior and all(prior.get(key) == value for key, value in bundle.items() if key != "as_of"):
            LOG.info("%s statistics already current", sport)
        else:
            write_json(path, bundle)
            LOG.info("%s statistics collected for %d teams and %d players", sport,
                     len(bundle["teams"]["rows"]), len(bundle["players"]["rows"]))
        return True

    if not sports:
        return {}
    with ThreadPoolExecutor(max_workers=min(3, len(sports))) as pool:
        return dict(zip(sports, pool.map(collect, sports), strict=True))


def main():
    from os import getenv

    from pipeline.sources.sports import SportsSources

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, default=Path("state"))
    parser.add_argument("--date", type=date.fromisoformat, default=day(now()))
    parser.add_argument("--sports", choices=SPORTS, nargs="+", default=SPORTS)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    sources = SportsSources(Http(), args.state / "cache", {
        "working_dir": args.state / "working", "cfbd_api_key": getenv("CFBD_API_KEY"),
    })
    available = refresh_stats(args.state, sources, args.date, tuple(dict.fromkeys(args.sports)))
    if not any(available.values()):
        raise SystemExit("No validated sports statistics available")


if __name__ == "__main__":
    main()
