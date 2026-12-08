"""Venue roof reports and National Weather Service forecasts for football."""

from functools import lru_cache
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

from pipeline.common import SourceError, instant, now, read_json, stamp, write_json

NWS = "https://api.weather.gov"
GEOCODER = "https://geocoding-api.open-meteo.com/v1/search"
MERCEDES_BENZ_STADIUM = "Mercedes-Benz Stadium"
FALCONS_GAMEDAY = "https://www.mercedesbenzstadium.com/falcons-gameday/"
RETRACTABLE = {
    "allegiant stadium", "at&t stadium", "caesars superdome", "lucas oil stadium",
    MERCEDES_BENZ_STADIUM.lower(), "nrg stadium", "state farm stadium",
}
FIXED_INDOOR = {
    "allegiant stadium", "caesars superdome", "ford field", "u.s. bank stadium",
    "us bank stadium", "the dome at america's center", "jma wireless dome",
}
ROOF_STATES = {
    "fixed dome": "Closed", "dome": "Closed", "indoors": "Closed", "indoor": "Closed",
    "closed": "Closed", "retractable closed": "Closed", "outdoor": "Outdoor",
    "outdoors": "Outdoor", "open air": "Outdoor", "open": "Open", "retractable open": "Open",
}


def _number(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return None


def _wind(value):
    if not isinstance(value, str):
        return _number(value)
    readings = [int(number) for number in re.findall(r"\d+", value)]
    return sum(readings) / len(readings) if readings else None


def _roof(venue):
    named_state = str(venue.get("roof") or "").lower()
    if named_state in ROOF_STATES:
        return ROOF_STATES[named_state]
    name = str(venue.get("name") or "").lower()
    if name in FIXED_INDOOR:
        return "Closed"
    if name in RETRACTABLE:
        return "Unknown"
    if venue.get("indoor") is True:
        return "Closed"
    if venue.get("indoor") is False:
        return "Outdoor"
    return "Unknown"


def _falcons_event_roof(html, game):
    roof = re.search(
        r'<div class="events_feature_details_label">\s*Roof Status\s*</div>\s*'
        r'<div class="events_feature_details_dt">\s*(Open|Closed)\s*</div>',
        html, flags=re.I,
    )
    if not roof:
        return None
    kickoff = instant(game["start"])
    for block in re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S):
        try:
            event = json.loads(block)
            if (event.get("@type") == "SportsEvent"
                and event["location"]["name"].casefold() == MERCEDES_BENZ_STADIUM.casefold()
                and event["homeTeam"]["name"].casefold() == game["home"]["name"].casefold()
                and event["awayTeam"]["name"].casefold() == game["away"]["name"].casefold()
                and instant(event["startDate"]) == kickoff):
                return roof.group(1).title()
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
    return None


def _valid_interval(value, kickoff):
    start, _, duration = str(value).partition("/")
    match = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?)?", duration)
    if not match:
        return False
    days, hours, minutes = [int(x or 0) for x in match.groups()]
    elapsed = (kickoff - instant(start)).total_seconds()
    return 0 <= elapsed < (days * 1440 + hours * 60 + minutes) * 60


class Weather:
    def __init__(self, client, cache_dir, config):
        self.client = client
        self.cache_dir = Path(cache_dir) / "weather"

    def _published_roof(self, game, venue):
        if (game["sport"] != "NFL"
            or venue.get("name") != MERCEDES_BENZ_STADIUM
            or (game.get("home") or {}).get("abbr") != "ATL"
            or not 0 <= (instant(game["start"]) - now()).total_seconds() <= 3 * 3600):
            return None, None
        opponent = str((game.get("away") or {}).get("name") or "")
        slug = re.sub(r"[^a-z0-9]+", "-", opponent.lower()).strip("-")
        if not slug:
            return None, None
        url = FALCONS_GAMEDAY + slug
        try:
            roof = _falcons_event_roof(self.client.get_text(url, timeout=5, retry=False), game)
        except (SourceError, OSError, ValueError):
            return None, None
        return roof, url if roof else None

    @lru_cache(maxsize=128)
    def _coordinates(self, city, state):
        key = re.sub(r"[^a-z0-9]+", "-", f"{city.lower()}-{state.lower()}")
        file = self.cache_dir / f"location-{key}.json"
        existing = read_json(file)
        if isinstance(existing, list) and len(existing) == 2:
            return existing
        payload = self.client.get_json(GEOCODER, {"name": city, "count": 25, "countryCode": "US"})
        results = [
            row for row in payload.get("results", [])
            if str(row.get("name") or "").casefold() == city.casefold()
            and str(row.get("country_code") or "").upper() == "US"
            and (not state or STATE_NAMES.get(state.upper(), state).casefold() == str(row.get("admin1") or "").casefold())
        ]
        if not results:
            return None
        place = max(results, key=lambda row: row.get("population") or 0)
        point = [place.get("latitude"), place.get("longitude")]
        if any(_number(number) is None for number in point):
            return None
        write_json(file, point)
        return point

    @lru_cache(maxsize=128)
    def _nws(self, lat, lon):
        point_url = f"{NWS}/points/{lat:.4f},{lon:.4f}"
        forecast = self.client.get_json(point_url).get("properties") or {}
        url = forecast.get("forecastHourly")
        if not url or urlsplit(url).hostname != "api.weather.gov":
            return None, None, None
        hourly = self.client.get_json(url).get("properties") or {}
        return url, forecast.get("forecastGridData"), hourly

    @lru_cache(maxsize=128)
    def _gusts(self, url):
        if not url or urlsplit(url).hostname != "api.weather.gov":
            return None
        try:
            return (self.client.get_json(url).get("properties") or {}).get("windGust")
        except (SourceError, ValueError, TypeError):
            return None

    def for_game(self, game):
        if game.get("sport") not in {"NFL", "CFB"}:
            return {}
        venue = game.get("venue") or {}
        roof = _roof(venue)
        roof_source = None
        if roof == "Unknown":
            published_roof, roof_source = self._published_roof(game, venue)
            roof = published_roof or roof
        weather = {"roof": roof, "outdoor": roof in {"Outdoor", "Open"},
                   "source": roof_source or game.get("source"), "observed_at": stamp(now())}
        if roof_source:
            weather["roof_source"] = roof_source
        if roof == "Closed":
            weather["summary"] = "Indoor game"
            return weather
        if roof == "Unknown":
            weather["summary"] = "Roof status unavailable"
            return weather
        if str(venue.get("country") or "USA").upper() not in {"USA", "US", "UNITED STATES"}:
            weather["summary"] = "U.S. weather feed does not cover this venue"
            return weather
        try:
            kickoff = instant(game["start"])
            lead = (kickoff - now()).total_seconds()
            if not -3600 <= lead <= 6 * 86400:
                return weather
            coords = [venue.get("latitude"), venue.get("longitude")]
            if any(_number(number) is None for number in coords):
                city = str(venue.get("city") or "").strip()
                state = str(venue.get("state") or "").strip()
                coords = self._coordinates(city, state) if city and state else None
            if not coords:
                weather["summary"] = "Venue location unavailable"
                return weather
            url, grid, forecast = self._nws(*coords)
            period = next((row for row in (forecast or {}).get("periods", [])
                           if instant(row["startTime"]) <= kickoff < instant(row["endTime"])), None)
            if period is None:
                weather["summary"] = "Hourly forecast unavailable"
                return weather
            temperature = _number(period.get("temperature"))
            if temperature is not None and period.get("temperatureUnit") == "C":
                temperature = temperature * 1.8 + 32
            precip = _number((period.get("probabilityOfPrecipitation") or {}).get("value"))
            weather.update({
                "source": url, "forecast_at": (forecast or {}).get("updateTime"),
                "observed_at": stamp(now()),
                "forecast_for": period["startTime"], "summary": period.get("shortForecast"),
                "temperature_f": temperature, "wind_mph": _wind(period.get("windSpeed")),
                "precip_probability": precip / 100 if precip is not None else None,
            })
            gusts = self._gusts(grid) if lead <= 3 * 3600 else None
            for row in (gusts or {}).get("values", []):
                if _valid_interval(row.get("validTime"), kickoff):
                    value = _number(row.get("value"))
                    unit = str(gusts.get("uom") or "").split(":")[-1]
                    conversion = {"km_h-1": .621371, "m_s-1": 2.23694, "mi_h-1": 1}.get(unit)
                    if value is not None and conversion is not None:
                        weather["gust_mph"] = round(value * conversion, 1)
                    break
        except (KeyError, SourceError, TypeError, ValueError, OSError):
            weather.setdefault("summary", "Hourly forecast unavailable")
        return weather


STATE_NAMES = dict(zip(
    "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split(),
    "Alabama|Alaska|Arizona|Arkansas|California|Colorado|Connecticut|Delaware|District of Columbia|Florida|Georgia|Hawaii|Idaho|Illinois|Indiana|Iowa|Kansas|Kentucky|Louisiana|Maine|Maryland|Massachusetts|Michigan|Minnesota|Mississippi|Missouri|Montana|Nebraska|Nevada|New Hampshire|New Jersey|New Mexico|New York|North Carolina|North Dakota|Ohio|Oklahoma|Oregon|Pennsylvania|Rhode Island|South Carolina|South Dakota|Tennessee|Texas|Utah|Vermont|Virginia|Washington|West Virginia|Wisconsin|Wyoming".split("|"),
    strict=True,
))
